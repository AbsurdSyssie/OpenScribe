"""Fresh authorization at the end of an owner coverage read."""
from datetime import timedelta
from uuid import UUID

from app.models import Transcript, utcnow
from app.services import mdt_recording_coverage
from tests.test_mdt_recording_coverage_api import _coverage_path, _host_capture_window


def test_owner_coverage_read_rechecks_retention_after_evidence_evaluation(
    client, db_session, make_team, make_user, monkeypatch,
):
    _owner, room, _source = _host_capture_window(client, db_session, make_team, make_user)
    original = mdt_recording_coverage._load_host_room_evaluation
    evaluated = []

    def expire_after_evidence(db, *args, **kwargs):
        result = original(db, *args, **kwargs)
        evaluated.append(True)
        root = db.get(Transcript, UUID(room["transcript_id"]))
        root.retention_expires_at = utcnow() - timedelta(seconds=1)
        db.flush()
        return result

    monkeypatch.setattr(mdt_recording_coverage, "_load_host_room_evaluation", expire_after_evidence)
    response = client.get(_coverage_path(room))
    assert evaluated == [True]
    assert response.status_code == 404
    assert "Synthetic coverage microphone" not in response.text
    assert "capture_unconfirmed" not in response.text
