#!/usr/bin/env python3
"""Open-loop synthetic note-generation workload for isolated local stacks."""
from __future__ import annotations

import concurrent.futures
import json
import math
import re
import statistics
import time
from collections import deque
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, build_opener

try:
    from .workload import _NoRedirect, _http, _login
except ImportError:
    from workload import _NoRedirect, _http, _login


_TERMINAL = {"ready", "failed"}
_SAMPLE_LIMIT = 50_000
_REQUEST_TIMEOUT = 5.0


def _utc(epoch: float | None = None) -> str:
    return datetime.fromtimestamp(epoch or time.time(), timezone.utc).isoformat()


def _local_url(base_url: str) -> str:
    parts = urlsplit(base_url)
    if (parts.scheme not in {"http", "https"} or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError("base_url_must_be_loopback")
    return base_url.rstrip("/")


def _parse_time(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


def _percentiles(values: deque[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "max": None}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "p50": round(statistics.quantiles(ordered, n=100)[49], 4) if len(ordered) > 1 else round(ordered[0], 4),
        "p95": round(ordered[min(len(ordered) - 1, math.ceil(len(ordered) * .95) - 1)], 4),
        "max": round(ordered[-1], 4),
    }


def _safe_failure_code(value: object, fallback: str = "request_error") -> str:
    if isinstance(value, str) and len(value) <= 64 and re.fullmatch(r"[A-Za-z0-9_]+", value):
        return value
    return fallback


def _request(client: dict, method: str, path: str, payload: dict | None = None) -> object:
    # The response can contain clinical output. It exists only in this local
    # variable while metadata is extracted, and is never logged or returned.
    with _http(client["opener"], client["base_url"], path, method=method, payload=payload,
               timeout=_REQUEST_TIMEOUT, csrf=method != "GET") as response:
        raw = response.read()
    return json.loads(raw)


def prepare_users(base_url: str, fixtures: dict, password: str, *, users: int) -> list[dict]:
    """Create authenticated, proxy-isolated clients before the measured stage."""
    base = _local_url(base_url)
    rows = fixtures.get("users")
    if not isinstance(rows, list) or users < 1 or users > len(rows):
        raise ValueError("users_outside_fixture_range")
    prepared = []
    for index, row in enumerate(rows[:users]):
        if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("email", "transcript_id", "template_id")):
            raise ValueError("fixture_user_fields_missing")
        # Suppresses environment proxy configuration for direct loopback traffic.
        opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(), _NoRedirect())
        # Reserved benchmarking addresses give synthetic clinicians distinct
        # login rate-limit identities in the disposable trusted-proxy stack.
        identity = index + 1
        opener.addheaders = [("X-Forwarded-For", f"198.18.{(identity - 1) // 254}.{(identity - 1) % 254 + 1}")]
        client = {"opener": opener, "base_url": base,
                  "transcript_id": row["transcript_id"], "template_id": row["template_id"],
                  "handle": str(row.get("handle", "clinician"))}
        _login(opener, base, row["email"], password)
        prepared.append(client)
    return prepared


def run_stage(clients: list[dict], *, actions_per_minute_per_user: float,
              duration_seconds: float, drain_seconds: float,
              poll_interval_seconds: float = 0.5, max_in_flight: int = 64) -> dict:
    """Schedule fixed-rate arrivals and drain accepted documents to a deadline.

    The sum of submitting and active documents is bounded by ``max_in_flight``;
    arrivals beyond that bound are explicitly counted as capacity drops. Polling
    runs in a separate bounded pool so slow status reads cannot delay arrivals.
    """
    users = len(clients)
    if not users or users > 256 or any(_local_url(client.get("base_url", "")) != client["base_url"] for client in clients):
        raise ValueError("prepared_clients_invalid")
    if actions_per_minute_per_user <= 0 or duration_seconds <= 0 or drain_seconds < 0 or poll_interval_seconds <= 0:
        raise ValueError("invalid_rate_or_duration")
    if max_in_flight < 1 or max_in_flight > 256:
        raise ValueError("max_in_flight_out_of_range")

    rate = users * actions_per_minute_per_user / 60.0
    interval = 1.0 / rate
    expected_arrivals = math.ceil(duration_seconds / interval)
    start_mono, start_epoch = time.monotonic(), time.time()
    stage_started = _utc(start_epoch)
    cutoff_mono = start_mono + duration_seconds
    drain_deadline = cutoff_mono + drain_seconds
    next_arrival = start_mono
    next_poll = start_mono
    scheduled = submitted = accepted = queued_observed = failed = dropped = dropped_late = succeeded = 0
    succeeded_during_arrival = 0
    dispatch_samples: deque[float] = deque(maxlen=_SAMPLE_LIMIT)
    draft_samples: deque[float] = deque(maxlen=_SAMPLE_LIMIT)
    submit_futures: dict[concurrent.futures.Future, tuple[int, float]] = {}
    poll_futures: dict[concurrent.futures.Future, int] = {}
    active: dict[str, dict] = {}
    failed_codes: dict[str, int] = {}
    backlog_at_cutoff: int | None = None
    backlog_at_midpoint: int | None = None
    midpoint_mono = start_mono + duration_seconds / 2

    def submit(index: int):
        client = clients[index % users]
        result = _request(client, "POST", f"/api/v1/transcripts/{client['transcript_id']}/generate-output",
                          {"template_id": client["template_id"]})
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise RuntimeError("response_contract")
        return result["id"], _parse_time(result.get("created_at")), result.get("status")

    def poll_user(user_index: int):
        client = clients[user_index]
        result = _request(client, "GET", f"/api/v1/transcripts/{client['transcript_id']}/generated-documents")
        if not isinstance(result, list):
            raise RuntimeError("response_contract")
        metadata = []
        for row in result:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                # Explicitly copy only safe status metadata from the response.
                metadata.append((row["id"], row.get("status"), _parse_time(row.get("created_at")),
                                _parse_time(row.get("started_at")), _parse_time(row.get("completed_at")),
                                row.get("error_code")))
        return metadata

    submit_pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_in_flight)
    poll_pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(users, 32))
    try:
        while True:
            now = time.monotonic()
            if backlog_at_cutoff is None and now >= cutoff_mono:
                backlog_at_cutoff = len(active) + len(submit_futures)
                missed = max(0, expected_arrivals - scheduled)
                scheduled += missed
                dropped_late += missed

            if now < cutoff_mono and now >= next_arrival:
                index = scheduled
                scheduled += 1
                scheduled_for = next_arrival
                next_arrival += interval
                if now - scheduled_for > min(0.1, interval * 0.5):
                    dropped_late += 1
                elif len(active) + len(submit_futures) >= max_in_flight:
                    dropped += 1
                else:
                    submit_futures[submit_pool.submit(submit, index)] = (index % users, now)
                    submitted += 1

            for future in [item for item in submit_futures if item.done()]:
                user_index, _arrival = submit_futures.pop(future)
                try:
                    doc_id, created, status = future.result()
                    accepted += 1
                    active[doc_id] = {"user_index": user_index, "created": created,
                                      "queued_observed": status == "queued", "dispatch_sampled": False}
                    if status == "queued":
                        queued_observed += 1
                except Exception as exc:
                    failed += 1
                    code = f"http_{exc.code}" if isinstance(exc, HTTPError) else "request_error"
                    failed_codes[code] = failed_codes.get(code, 0) + 1

            for future in [item for item in poll_futures if item.done()]:
                user_index = poll_futures.pop(future)
                try:
                    for doc_id, status, created, started, completed, error_code in future.result():
                        info = active.get(doc_id)
                        if info is None:
                            continue
                        if info["created"] is None:
                            info["created"] = created
                        if status == "queued" and not info["queued_observed"]:
                            info["queued_observed"] = True
                            queued_observed += 1
                        if not info["dispatch_sampled"] and info["created"] is not None and started is not None:
                            dispatch_samples.append(max(0.0, started - info["created"]))
                            info["dispatch_sampled"] = True
                        if status in _TERMINAL:
                            if status == "ready":
                                succeeded += 1
                                if completed is not None and completed <= start_epoch + duration_seconds:
                                    succeeded_during_arrival += 1
                                if info["created"] is not None and completed is not None:
                                    draft_samples.append(max(0.0, completed - info["created"]))
                            else:
                                failed += 1
                                safe_code = _safe_failure_code(error_code, "generation_failed")
                                failed_codes[safe_code] = failed_codes.get(safe_code, 0) + 1
                            active.pop(doc_id, None)
                except Exception:
                    failed_codes["poll_error"] = failed_codes.get("poll_error", 0) + 1

            now = time.monotonic()
            if backlog_at_midpoint is None and now >= midpoint_mono:
                backlog_at_midpoint = len(active) + len(submit_futures)
            if now >= next_poll and active and now < drain_deadline:
                owners = {info["user_index"] for info in active.values()}
                for owner in owners:
                    if owner not in poll_futures.values():
                        poll_futures[poll_pool.submit(poll_user, owner)] = owner
                next_poll = now + poll_interval_seconds

            if now >= drain_deadline or (now >= cutoff_mono and not active and not submit_futures and not poll_futures):
                break

            wake = next_arrival if now < cutoff_mono else drain_deadline
            if next_poll > now and active:
                wake = min(wake, next_poll)
            # Completion polling remains responsive without busy-spinning.
            time.sleep(min(0.02, max(0.001, wake - time.monotonic())))
    finally:
        # Every HTTP request has a five-second timeout; do not let an overloaded
        # service extend the explicitly bounded drain interval.
        submit_pool.shutdown(wait=False, cancel_futures=True)
        poll_pool.shutdown(wait=False, cancel_futures=True)

    ended = time.monotonic()
    if backlog_at_cutoff is None:
        backlog_at_cutoff = len(active) + len(submit_futures)
    if backlog_at_midpoint is None:
        backlog_at_midpoint = len(active) + len(submit_futures)
    unfinished = len(active) + len(submit_futures)
    return {
        "status": "ok" if failed == 0 and unfinished == 0 and dropped == 0 and dropped_late == 0 else "error",
        "users": users, "actions_per_minute_per_user": actions_per_minute_per_user,
        "scheduled": scheduled, "submitted": submitted, "accepted": accepted,
        "queued_observed": queued_observed, "succeeded": succeeded, "failed": failed,
        "unfinished": unfinished,
        "dropped_capacity": dropped, "dropped_late": dropped_late,
        "succeeded_during_arrival": succeeded_during_arrival,
        "successes_per_second_during_arrival": round(succeeded_during_arrival / duration_seconds, 4),
        "backlog_at_midpoint": backlog_at_midpoint,
        "backlog_at_arrival_cutoff": backlog_at_cutoff,
        "backlog_growth_midpoint_to_cutoff": backlog_at_cutoff - backlog_at_midpoint,
        "drain_completed": unfinished == 0,
        "stage_started_at_utc": stage_started,
        "arrival_cutoff_at_utc": _utc(start_epoch + duration_seconds),
        "stage_ended_at_utc": _utc(), "duration_seconds": duration_seconds,
        "elapsed_seconds": round(ended - start_mono, 4),
        "dispatch_delay_seconds": _percentiles(dispatch_samples),
        "time_to_draft_seconds": _percentiles(draft_samples),
        "failure_codes": failed_codes,
    }
