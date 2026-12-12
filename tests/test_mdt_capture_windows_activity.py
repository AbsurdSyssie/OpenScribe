"""Terminal capture evidence also fences the optional activity projection."""
from datetime import datetime, timezone
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models_mdt import MDTMeeting
from app.models_mdt_coverage import MDTCaptureWindow
from app.services.mdt_capture_windows import close_capture_windows
from tests.test_mdt_speech_activity_api import _cache, _start_host_capture


@pytest.mark.parametrize("window_state", ["terminal", "missing_tracked", "missing_legacy"])
def test_activity_masks_terminal_or_missing_tracked_window_but_preserves_live_legacy(
    client, db_session, make_team, make_user, monkeypatch, window_state,
):
    cache = _cache(monkeypatch)
    (_owner, _transcript_id, meeting_id, _host_epoch, headers, room_path,
     source_path, source, capture, connection) = _start_host_capture(
        client, db_session, make_team, make_user,
    )
    scope = {"capture_epoch": capture["capture_epoch"],
             "source_generation_id": connection["generation_id"]}
    lease = client.post(f"{source_path}/speech-activity/begin", headers=headers, json=scope).json()
    assert lease["status"] == "ready"
    update = {**scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 1, "active": True}
    assert client.post(f"{source_path}/speech-activity/publish", headers=headers, json=update).json() == {"status": "stored"}
    assert client.get(f"{room_path}/speech-activity").json()["sources"][0]["active"] is True

    if window_state == "terminal":
        close_capture_windows(
            db_session, meeting_id=meeting_id, source_id=UUID(source["source_id"]),
            reason="stopped", ended_at=datetime.now(timezone.utc),
        )
    else:
        window = db_session.get(MDTCaptureWindow, UUID(connection["generation_id"]))
        assert window is not None
        db_session.delete(window)
        if window_state == "missing_legacy":
            meeting = db_session.scalar(select(MDTMeeting).where(MDTMeeting.id == meeting_id))
            meeting.capture_coverage_version = None
    db_session.commit()
    reads_before = cache._redis.eval_calls
    configs_before = cache._redis.config_calls
    response = client.get(f"{room_path}/speech-activity")
    assert response.status_code == 200
    row = response.json()["sources"][0]
    if window_state == "missing_legacy":
        assert row["status"] == "fresh" and row["active"] is True
        assert client.post(f"{source_path}/speech-activity/publish", headers=headers,
                           json={**update, "sequence": 2}).json() == {"status": "stored"}
    else:
        assert row["status"] == "unavailable" and row["active"] is None
        assert row["valid_for_ms"] == 0
        assert cache._redis.eval_calls == reads_before and cache._redis.config_calls == configs_before
        assert client.post(f"{source_path}/speech-activity/publish", headers=headers,
                           json={**update, "sequence": 2}).status_code == 409
        assert cache._redis.eval_calls == reads_before and cache._redis.config_calls == configs_before
