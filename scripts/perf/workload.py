#!/usr/bin/env python3
"""Synthetic-only HTTP workload driver for an isolated OpenScribe perf stack.

The driver deliberately emits timings and sanitized status codes only. It never
prints response bodies, cookies, request payloads, or stream event contents.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import secrets
import select
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int((len(ordered) - 1) * fraction))], 3)


def _summary(values: list[float], errors: int) -> dict[str, object]:
    return {
        "count": len(values),
        "errors": errors,
        "latency_ms": {
            "min": round(min(values), 3) if values else None,
            "p50": _percentile(values, 0.50),
            "p95": _percentile(values, 0.95),
            "max": round(max(values), 3) if values else None,
        },
    }


def _http(opener, base_url: str, path: str, *, method: str = "GET", payload: dict | None = None,
          timeout: float = 15.0, accept: str | None = None, csrf: bool = False):
    headers = {"Accept": accept or "application/json, text/html;q=0.9, */*;q=0.8"}
    if csrf:
        jar = next((handler.cookiejar for handler in opener.handlers
                    if isinstance(handler, HTTPCookieProcessor)), None)
        token = next((cookie.value for cookie in jar if cookie.name == "openscribe_csrf"), None) if jar else None
        if not token:
            raise RuntimeError("csrf_cookie_missing")
        headers["X-CSRF-Token"] = token
        origin_parts = urlsplit(base_url)
        headers["Origin"] = urlunsplit((origin_parts.scheme, origin_parts.netloc, "", "", ""))
        headers["Referer"] = base_url + "/workspace"
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    req = Request(base_url + path, data=body, headers=headers, method=method)
    return opener.open(req, timeout=timeout)


_KNOWN_CONTRACT_ERRORS = {
    "login_contract_mismatch",
    "login_csrf_token_missing",
    "login_redirect_mismatch",
    "workspace_stream_endpoint_missing",
    "workspace_stream_endpoint_malformed",
    "workspace_stream_endpoint_invalid",
    "workspace_event_type_mismatch",
    "workspace_event_payload_invalid",
    "workspace_event_transcript_mismatch",
    "workspace_event_transcript_invalid",
    "workspace_transcript_not_selected",
    "stream_closed",
    "csrf_cookie_missing",
    "change_not_observed_on_all_streams",
}


def _status_error(exc: Exception, stage: str = "request") -> str:
    if isinstance(exc, HTTPError):
        return f"http_{exc.code}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(exc, URLError):
        reason = exc.reason
        return "timeout" if isinstance(reason, TimeoutError) else "connection_error"
    if isinstance(exc, RuntimeError):
        message = str(exc)
        if re.fullmatch(r"http_[1-5][0-9]{2}", message):
            return message
        if message in _KNOWN_CONTRACT_ERRORS:
            return message
    if isinstance(exc, json.JSONDecodeError):
        return f"{stage}_invalid_json"
    if isinstance(exc, UnicodeDecodeError):
        return f"{stage}_invalid_encoding"
    return f"{stage}_error"


def _login(opener, base_url: str, email: str, password: str) -> float:
    started = time.perf_counter()
    with _http(opener, base_url, "/api/v1/auth/login", method="POST",
               payload={"email": email, "password": password}) as response:
        if response.status != 200:
            raise RuntimeError(f"http_{response.status}")
        result = json.loads(response.read())
        if result.get("authenticated") is not True or result.get("auth_level") != "full" or result.get("redirect_to") != "/workspace":
            raise RuntimeError("login_contract_mismatch")
    return (time.perf_counter() - started) * 1000


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _prepare_browser_login(base_url: str) -> tuple[object, str]:
    """Fetch the CSRF form state before the measured login interval."""
    jar = CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar), _NoRedirect())
    with _http(opener, base_url, "/login") as response:
        page = response.read().decode("utf-8", errors="replace")
        if response.status != 200:
            raise RuntimeError(f"http_{response.status}")
    match = re.search(r'<input[^>]+name="_csrf_token"[^>]+value="([^"]+)"', page)
    if not match:
        raise RuntimeError("login_csrf_token_missing")
    return opener, html.unescape(match.group(1))


def _browser_login_submit(opener, base_url: str, email: str, password: str, token: str) -> tuple[float, str]:
    """Submit the browser login form and capture its redirect response."""
    form = urlencode({"email": email, "password": password, "_csrf_token": token}).encode("utf-8")
    origin = urlunsplit((urlsplit(base_url).scheme, urlsplit(base_url).netloc, "", "", ""))
    request = Request(base_url + "/login", data=form, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "text/html",
        "Origin": origin,
        "Referer": base_url + "/login",
    }, method="POST")
    started = time.perf_counter()
    location = ""
    try:
        response = opener.open(request, timeout=15.0)
    except HTTPError as response:
        if response.code != 303:
            response.close()
            raise RuntimeError(f"http_{response.code}")
        location = response.headers.get("Location", "")
        response.close()
    else:
        with response:
            if response.status != 303:
                raise RuntimeError(f"http_{response.status}")
            location = response.headers.get("Location", "")
    elapsed_ms = (time.perf_counter() - started) * 1000
    if urlsplit(location).path != "/workspace":
        raise RuntimeError("login_redirect_mismatch")
    return elapsed_ms, location


def _browser_stream_path(opener, base_url: str, args: argparse.Namespace) -> tuple[str, str | None]:
    """Read the stream URL selected by the rendered browser workspace shell."""
    with _http(opener, base_url, "/workspace") as response:
        page = response.read().decode("utf-8", errors="replace")
        if response.status != 200:
            raise RuntimeError(f"http_{response.status}")
    marker = 'data-workspace-stream-endpoint="'
    start = page.find(marker)
    if start < 0:
        raise RuntimeError("workspace_stream_endpoint_missing")
    start += len(marker)
    end = page.find('"', start)
    if end < 0:
        raise RuntimeError("workspace_stream_endpoint_malformed")
    path = html.unescape(page[start:end])
    parsed = urlsplit(args.stream_path or path)
    if parsed.scheme or parsed.netloc or parsed.path != "/api/v1/transcribe/workspace/stream":
        raise RuntimeError("workspace_stream_endpoint_invalid")
    query = parse_qs(parsed.query)
    rendered_active_id = _html_data_attribute(page, "data-active-transcript-id")
    selected_from_url = query.get("transcript_id", [None])[0]
    if _is_uuid(rendered_active_id):
        if selected_from_url and selected_from_url != rendered_active_id:
            raise RuntimeError("workspace_event_transcript_mismatch")
        if not selected_from_url:
            query["transcript_id"] = [rendered_active_id]
    if args.transcript_id:
        query["transcript_id"] = [args.transcript_id]
    # The candidate browser adds compact document hydration and current
    # selections to both workspace and stream requests. These parameters are
    # accepted by the candidate server and ignored by the baseline server.
    query["compact_documents"] = ["true"]
    note_id = args.selected_note_document_id or _html_data_attribute(page, "data-latest-generated-id")
    followup_id = args.selected_followup_document_id or _html_data_attribute(page, "data-latest-followup-id")
    if _is_uuid(note_id):
        query["selected_note_document_id"] = [note_id]
    if _is_uuid(followup_id):
        query["selected_followup_document_id"] = [followup_id]
    selected = query.get("transcript_id", [None])[0]
    if not _is_uuid(selected):
        raise RuntimeError("workspace_transcript_not_selected")
    return urlunsplit(("", "", parsed.path, urlencode(query, doseq=True), "")), selected


def _html_data_attribute(page: str, name: str) -> str | None:
    import re
    match = re.search(r"\b" + re.escape(name) + r'="([^"]*)"', page)
    return html.unescape(match.group(1)) if match else None


def _is_uuid(value: str | None) -> bool:
    import re
    return bool(value and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value, re.I))


def _open_workspace_stream(opener, base_url: str, *, once: bool, timeout: float, path: str):
    parsed = urlsplit(path)
    query = parse_qs(parsed.query)
    if once:
        query["once"] = ["true"]
    query_string = urlencode(query, doseq=True)
    endpoint = urlunsplit(("", "", parsed.path, query_string, ""))
    return _http(opener, base_url, endpoint,
                 timeout=timeout, accept="text/event-stream")


def _read_event(response) -> bytes:
    """Read one SSE event while retaining its bytes only in memory for hashing."""
    rows: list[bytes] = []
    saw_data = False
    while True:
        line = response.readline()
        if not line:
            if saw_data:
                return b"".join(rows)
            raise RuntimeError("stream_closed")
        if line in (b"\n", b"\r\n"):
            if saw_data:
                return b"".join(rows)
            rows.clear()
            continue
        if line.startswith(b"data:"):
            saw_data = True
        rows.append(line)


def _validate_workspace_event(event: bytes, selected_transcript_id: str | None = None) -> None:
    lines = event.decode("utf-8").splitlines()
    if "event: workspace" not in lines:
        raise RuntimeError("workspace_event_type_mismatch")
    data = "\n".join(line[5:].strip() for line in lines if line.startswith("data:"))
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise RuntimeError("workspace_event_payload_invalid")
    active = payload.get("active_transcript")
    if selected_transcript_id and (not isinstance(active, dict) or str(active.get("id")) != selected_transcript_id):
        raise RuntimeError("workspace_event_transcript_mismatch")
    if active is not None and not isinstance(active, dict):
        raise RuntimeError("workspace_event_transcript_invalid")


def _logged_in_opener():
    return build_opener(HTTPCookieProcessor(CookieJar()))


def _wait_for_go(args: argparse.Namespace) -> None:
    if args.ready_file:
        with open(args.ready_file, "w", encoding="utf-8") as handle:
            handle.write("ready\n")
    if args.go_file:
        deadline = time.monotonic() + args.timeout_seconds * 6
        while not os.path.exists(args.go_file):
            if time.monotonic() >= deadline:
                raise TimeoutError("barrier_timeout")
            time.sleep(0.05)


def _warmup(args: argparse.Namespace) -> None:
    if args.warmup_seconds > 0:
        time.sleep(args.warmup_seconds)


def _event_has_quick_action_id(event: bytes, expected_id: str) -> bool:
    try:
        data = "\n".join(line[5:].strip() for line in event.decode("utf-8").splitlines()
                           if line.startswith("data:"))
        payload = json.loads(data)
        if not any(line == "event: workspace" for line in event.decode("utf-8").splitlines()):
            return False
        return any(str(item.get("id")) == expected_id
                   for item in payload.get("available_quick_actions", []))
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        return False


def _wait_for_sse_id(response, expected_id: str, deadline: float) -> bool:
    sock = response.fp.raw._sock
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            # Keep one absolute deadline. A buffered reader becomes unusable
            # after a socket timeout, so a timeout ends this stream check.
            sock.settimeout(remaining)
            if _event_has_quick_action_id(_read_event(response), expected_id):
                return True
        except (socket.timeout, TimeoutError, OSError, RuntimeError, ValueError):
            return False


def _monitor_stream(response, duration_seconds: float) -> tuple[bool, int]:
    """Consume readable SSE bytes and detect closure throughout the interval."""
    sock = response.fp.raw._sock
    deadline = time.monotonic() + duration_seconds
    chunks = 0
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            readable, _, exceptional = select.select([sock], [], [sock], min(0.5, remaining))
            if exceptional:
                return False, chunks
            if not readable:
                continue
            # read1 consumes only currently available bytes, including SSE
            # updates and keepalives, without waiting to fill the buffer.
            chunk = response.fp.read1(65536)
            if not chunk:
                return False, chunks
            chunks += 1
        except (OSError, ValueError, socket.timeout):
            return False, chunks
    return True, chunks


def run(args: argparse.Namespace) -> dict[str, object]:
    base = args.base_url.rstrip("/")
    started_at = datetime.now(timezone.utc).isoformat()
    values: list[float] = []
    errors = 0
    error_codes: set[str] = set()
    extra: dict[str, object] = {}
    email = os.getenv("PERF_SYNTHETIC_EMAIL", "")
    password = os.getenv("PERF_SYNTHETIC_PASSWORD", "")

    if args.scenario in {"login-workspace", "visible-idle-streams", "shared-change"} and not (email and password):
        raise SystemExit("PERF_SYNTHETIC_EMAIL and PERF_SYNTHETIC_PASSWORD are required")
    if args.scenario == "shared-change" and os.getenv("PERF_SYNTHETIC_TARGET") != "true":
        raise SystemExit("shared-change requires PERF_SYNTHETIC_TARGET=true for an isolated synthetic stack")
    if args.scenario == "shared-change" and not (os.getenv("PERF_SYNTHETIC_LEADER_EMAIL") and os.getenv("PERF_SYNTHETIC_LEADER_PASSWORD")):
        raise SystemExit("PERF_SYNTHETIC_LEADER_EMAIL and PERF_SYNTHETIC_LEADER_PASSWORD are required")

    if args.scenario == "idle":
        _warmup(args)
        _wait_for_go(args)
        time.sleep(args.duration_seconds)
    elif args.scenario == "login-workspace":
        _warmup(args)
        try:
            opener, csrf_token = _prepare_browser_login(base)
        except Exception as exc:
            errors += 1
            error_codes.add(_status_error(exc, "csrf_setup"))
            opener = None
            csrf_token = ""
        _wait_for_go(args)
        if opener is not None:
            stage = "login_post"
            try:
                started_total = time.perf_counter()
                login_ms, redirect_to = _browser_login_submit(opener, base, email, password, csrf_token)
                extra["login_ms"] = round(login_ms, 3)
                extra["login_redirect_to"] = redirect_to
                stage = "workspace_html"
                started = time.perf_counter()
                stream_path, selected_transcript_id = _browser_stream_path(opener, base, args)
                workspace_ms = (time.perf_counter() - started) * 1000
                extra["workspace_html_ms"] = round(workspace_ms, 3)
                extra["active_transcript_selected"] = selected_transcript_id is not None
                stage = "first_event"
                started = time.perf_counter()
                with _open_workspace_stream(opener, base, once=True, timeout=args.timeout_seconds, path=stream_path) as response:
                    event = _read_event(response)
                    _validate_workspace_event(event, selected_transcript_id)
                first_event_ms = (time.perf_counter() - started) * 1000
                extra["first_event_latency_ms"] = round(first_event_ms, 3)
                end_to_end_ms = (time.perf_counter() - started_total) * 1000
                extra["end_to_end_ms"] = round(end_to_end_ms, 3)
                values.append(end_to_end_ms)
            except Exception as exc:
                errors += 1
                error_codes.add(_status_error(exc, stage))
    elif args.scenario == "visible-idle-streams":
        latencies: list[float] = []
        opener = _logged_in_opener()
        try:
            _login(opener, base, email, password)
        except Exception as exc:
            errors += 1
            error_codes.add(_status_error(exc, "stream_setup_login"))

        _warmup(args)
        responses = []
        if errors == 0:
            stream_path, selected_transcript_id = _browser_stream_path(opener, base, args)
            for _ in range(args.concurrency):
                started = time.perf_counter()
                try:
                    response = _open_workspace_stream(opener, base, once=False,
                                                      timeout=args.timeout_seconds, path=stream_path)
                    _validate_workspace_event(_read_event(response), selected_transcript_id)
                    responses.append(response)
                    latencies.append((time.perf_counter() - started) * 1000)
                except Exception as exc:
                    errors += 1
                    error_codes.add(_status_error(exc, "stream_setup"))
        _wait_for_go(args)
        stream_results: list[tuple[bool, int]] = [(False, 0)] * len(responses)
        monitor_threads = []
        for index, response in enumerate(responses):
            thread = threading.Thread(
                target=lambda i=index, r=response: stream_results.__setitem__(i, _monitor_stream(r, args.duration_seconds)),
                daemon=True,
            )
            monitor_threads.append(thread)
            thread.start()
        for thread in monitor_threads:
            thread.join(args.duration_seconds + 1)
        connected = sum(1 for item in stream_results if item[0])
        liveness_chunks = sum(item[1] for item in stream_results)
        if connected != len(responses):
            errors += len(responses) - connected
            error_codes.add("stream_disconnected_during_interval")
        for response in responses:
            try:
                response.close()
            except Exception:
                pass
        extra["streams_opened"] = len(responses)
        extra["streams_connected_through_interval"] = connected
        extra["stream_liveness_chunks"] = liveness_chunks
        extra["stream_setup_first_event_ms"] = _summary(latencies, 0)
    elif args.scenario == "shared-change":
        opener = _logged_in_opener()
        leader_opener = _logged_in_opener()
        responses = []
        try:
            _login(opener, base, email, password)
            _login(leader_opener, base, os.environ["PERF_SYNTHETIC_LEADER_EMAIL"],
                   os.environ["PERF_SYNTHETIC_LEADER_PASSWORD"])
            stream_path, selected_transcript_id = _browser_stream_path(opener, base, args)
            for _ in range(args.concurrency):
                response = _open_workspace_stream(opener, base, once=False,
                                                  timeout=args.timeout_seconds, path=stream_path)
                _validate_workspace_event(_read_event(response), selected_transcript_id)
                responses.append(response)
            _warmup(args)
            _wait_for_go(args)
            started = time.perf_counter()
            with _http(leader_opener, base, "/api/v1/quick-actions/team", method="POST",
                       payload={"scope": "team", "name": "Perf synthetic " + secrets.token_hex(6),
                                "description": "Synthetic performance fixture", "prompt_text": "Synthetic perf fixture only.",
                                "is_active": True}, timeout=args.timeout_seconds, csrf=True) as created:
                quick_action = json.loads(created.read())
            quick_action_id = str(quick_action["id"])
            mutation_ms = (time.perf_counter() - started) * 1000
            values.append(mutation_ms)
            found = [False] * len(responses)
            threads = []
            def watch(index: int, response):
                found[index] = _wait_for_sse_id(response, quick_action_id,
                                                 time.monotonic() + args.duration_seconds)
            for index, response in enumerate(responses):
                thread = threading.Thread(target=watch, args=(index, response), daemon=True)
                threads.append(thread)
                thread.start()
            for thread in threads:
                thread.join(args.duration_seconds + 1)
            observed = sum(found)
            extra["change_latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            extra["streams_observing_change"] = observed
            extra["streams_expected"] = args.concurrency
            if observed != args.concurrency:
                errors += 1
                error_codes.add("change_not_observed_on_all_streams")
            for response in responses:
                response.close()
        except Exception as exc:
            errors += 1
            error_codes.add(_status_error(exc, "shared_change"))

    result: dict[str, object] = {
        "scenario": args.scenario,
        "base_url": base,
        "started_at_utc": started_at,
        "duration_seconds": args.duration_seconds,
        "concurrency": args.concurrency,
        "requests": _summary(values, errors),
        "status": "ok" if errors == 0 else "error",
        "error_codes": sorted(error_codes),
    }
    result.update(extra)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Run synthetic-only OpenScribe perf workload scenarios.")
    parser.add_argument("--base-url", required=True, help="URL of isolated local synthetic stack")
    parser.add_argument("--scenario", required=True,
                        choices=("idle", "login-workspace", "visible-idle-streams", "shared-change"))
    parser.add_argument("--duration-seconds", type=float, default=10.0)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--timeout-seconds", type=float, default=20.0)
    parser.add_argument("--output-json", help="Optional path for the machine-readable result")
    parser.add_argument("--ready-file", help="Write this file when workload setup is complete")
    parser.add_argument("--go-file", help="Wait until this file exists before the measured interval")
    parser.add_argument("--warmup-seconds", type=float, default=3.0)
    parser.add_argument("--selected-note-document-id")
    parser.add_argument("--selected-followup-document-id")
    parser.add_argument("--transcript-id", help="Explicit synthetic transcript ID for active-workspace measurement")
    parser.add_argument("--stream-path", help="Optional relative browser stream endpoint from the workspace shell")
    args = parser.parse_args()
    parts = urlsplit(args.base_url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        parser.error("--base-url must be an absolute HTTP(S) URL")
    if parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("perf workload may target localhost only")
    if parts.username or parts.password or parts.query or parts.fragment:
        parser.error("--base-url must not contain userinfo, query parameters, or fragments")
    if args.duration_seconds <= 0 or args.concurrency < 1 or args.timeout_seconds <= 0 or args.warmup_seconds < 0:
        parser.error("duration, concurrency, interval, and timeout must be positive")
    try:
        result = run(args)
    except SystemExit:
        raise
    except Exception:
        # Avoid exception messages: some libraries include request data in them.
        result = {
            "scenario": args.scenario,
            "base_url": args.base_url.rstrip("/"),
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": args.duration_seconds,
            "concurrency": args.concurrency,
            "requests": _summary([], 1),
            "status": "error",
            "error_codes": ["workload_error"],
        }
    encoded = json.dumps(result, sort_keys=True)
    if args.output_json:
        with open(args.output_json, "w", encoding="utf-8") as handle:
            handle.write(encoded + "\n")
    print(encoded)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
