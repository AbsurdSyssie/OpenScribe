from __future__ import annotations

import threading
from datetime import datetime, timezone
from unittest.mock import patch

from scripts.perf import capacity_workload as workload


def test_prepare_users_keeps_login_outside_stage_and_disables_proxies():
    fixtures = {"users": [{"email": "synthetic@example.invalid", "transcript_id": "t-1", "template_id": "p-1"}]}
    with patch.object(workload, "_login") as login:
        clients = workload.prepare_users("http://127.0.0.1:8123", fixtures, "synthetic-password", users=1)

    assert clients[0]["base_url"] == "http://127.0.0.1:8123"
    assert clients[0]["transcript_id"] == "t-1"
    assert clients[0]["template_id"] == "p-1"
    # The explicitly empty proxy handler suppresses urllib's environment proxy.
    assert "ProxyHandler" not in {type(handler).__name__ for handler in clients[0]["opener"].handlers}
    assert "_NoRedirect" in {type(handler).__name__ for handler in clients[0]["opener"].handlers}
    assert clients[0]["opener"].addheaders == [("X-Forwarded-For", "198.18.0.1")]
    login.assert_called_once()


def test_stage_uses_fixed_arrivals_and_reports_public_lifecycle_timings():
    clients = [{"base_url": "http://127.0.0.1:8123", "transcript_id": "t-1",
                "template_id": "p-1", "opener": object()}]
    lock = threading.Lock()
    documents = {}

    def timestamp():
        return datetime.now(timezone.utc).isoformat()

    def fake_request(_client, method, _path, _payload=None):
        with lock:
            if method == "POST":
                doc_id = f"doc-{len(documents) + 1}"
                created = timestamp()
                documents[doc_id] = {"created_at": created, "started_at": timestamp(), "completed_at": timestamp()}
                return {"id": doc_id, "created_at": created, "status": "queued"}
            return [{"id": doc_id, **metadata, "status": "ready"} for doc_id, metadata in documents.items()]

    with patch.object(workload, "_request", side_effect=fake_request):
        result = workload.run_stage(clients, actions_per_minute_per_user=300,
                                    duration_seconds=0.25, drain_seconds=0.5,
                                    poll_interval_seconds=0.01, max_in_flight=8)

    assert result["scheduled"] == 2
    assert result["submitted"] == result["accepted"] == result["succeeded"] == 2
    assert result["failed"] == result["unfinished"] == 0
    assert result["backlog_at_midpoint"] >= 0
    assert result["backlog_at_arrival_cutoff"] >= 0
    assert result["dispatch_delay_seconds"]["count"] == 2
    assert result["dispatch_delay_seconds"]["p95"] is not None
    assert result["time_to_draft_seconds"]["count"] == 2
    assert result["time_to_draft_seconds"]["p95"] is not None
    assert result["succeeded_during_arrival"] == 2
