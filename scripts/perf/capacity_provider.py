#!/usr/bin/env python3
"""Loopback-only OpenAI-compatible provider for disposable capacity runs."""
from __future__ import annotations

import hashlib
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock


MAX_BODY_BYTES = 2 * 1024 * 1024
_pending_retries: set[str] = set()
_lock = Lock()
_stats = {"requests": 0, "injected_429": 0, "injected_504": 0, "successes": 0}


def _fraction() -> float:
    try:
        value = float(os.getenv("CAPACITY_PROVIDER_RETRY_FRACTION", "0"))
    except ValueError:
        raise SystemExit("CAPACITY_PROVIDER_RETRY_FRACTION must be between 0 and 1") from None
    if not 0 <= value <= 1:
        raise SystemExit("CAPACITY_PROVIDER_RETRY_FRACTION must be between 0 and 1")
    return value


def _delay() -> float:
    try:
        value = int(os.getenv("CAPACITY_PROVIDER_DELAY_MS", "50"))
    except ValueError:
        raise SystemExit("CAPACITY_PROVIDER_DELAY_MS must be a non-negative integer") from None
    if value < 0 or value > 120_000:
        raise SystemExit("CAPACITY_PROVIDER_DELAY_MS must be between 0 and 120000")
    return value / 1000


def _failure_status() -> int:
    try:
        status = int(os.getenv("CAPACITY_PROVIDER_FAILURE_STATUS", "429"))
    except ValueError:
        raise SystemExit("CAPACITY_PROVIDER_FAILURE_STATUS must be 429 or 504") from None
    if status not in {429, 504}:
        raise SystemExit("CAPACITY_PROVIDER_FAILURE_STATUS must be 429 or 504")
    return status


def _inject_failure(fingerprint: str, fraction: float, failure_status: int) -> bool:
    with _lock:
        _stats["requests"] += 1
        if fingerprint in _pending_retries:
            # The application replays the same frozen request after a retryable 429.
            _pending_retries.remove(fingerprint)
            return False
        sample = hashlib.sha256(f"{fingerprint}:{_stats['requests']}".encode()).digest()
        selected = int.from_bytes(sample[:8], "big") < fraction * (1 << 64)
        if selected and failure_status == 429:
            _pending_retries.add(fingerprint)
        return selected


class Handler(BaseHTTPRequestHandler):
    server_version = "OpenScribeCapacityProvider/1"

    def log_message(self, _format: str, *args: object) -> None:
        # BaseHTTPRequestHandler's default log includes request paths and client data.
        return

    def _json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        elif self.path == "/stats":
            with _lock:
                snapshot = dict(_stats)
            self._json(200, snapshot)
        else:
            self._json(404, {"error": {"message": "not found", "type": "not_found"}})

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self._json(404, {"error": {"message": "not found", "type": "not_found"}})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY_BYTES:
                raise ValueError
            raw = self.rfile.read(length)
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": {"message": "invalid request", "type": "invalid_request_error"}})
            return

        fingerprint = hashlib.sha256(raw).hexdigest()
        failure_status = _failure_status()
        if _inject_failure(fingerprint, _fraction(), failure_status):
            time.sleep(_delay())
            with _lock:
                _stats[f"injected_{failure_status}"] += 1
            if failure_status == 429:
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Retry-After", "0")
                # The OpenAI SDK unwraps the outer `error` object into APIStatusError.body.
                # Keep one nested `error` field so the app adapter recognizes the
                # structured rate-limit code and enters its established retry path.
                body = json.dumps({"error": {
                    "message": "synthetic temporary capacity",
                    "code": "rate_limit_exceeded",
                    "error": {"message": "synthetic temporary capacity",
                              "type": "rate_limit_error",
                              "code": "rate_limit_exceeded"},
                }}).encode()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json(504, {"error": {"message": "synthetic upstream timeout",
                                             "type": "server_error", "code": "synthetic_timeout"}})
            return

        time.sleep(_delay())
        with _lock:
            _stats["successes"] += 1
        result = {
            "title": "Synthetic follow-up",
            "content": {
                "problem": "Mild headache since yesterday.",
                "history": "No weakness, confusion, fever, injury, or vision changes.",
                "tasks": "Discussed hydration, suitable simple analgesia, and urgent review for new neurological symptoms or worsening pain.",
            },
        }
        completion = {
            "id": "cap_" + fingerprint[:24], "object": "chat.completion",
            "created": int(time.time()), "model": str(request.get("model", "capacity-synthetic")),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(result)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
        }
        self._json(200, completion)


def main() -> None:
    _fraction()
    _delay()
    _failure_status()
    try:
        port = int(os.getenv("CAPACITY_PROVIDER_PORT", "9100"))
    except ValueError:
        raise SystemExit("CAPACITY_PROVIDER_PORT must be a valid port") from None
    if not 1 <= port <= 65535:
        raise SystemExit("CAPACITY_PROVIDER_PORT must be a valid port")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
