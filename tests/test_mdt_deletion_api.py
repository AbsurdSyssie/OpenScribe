"""The deletion HTTP boundary preserves Unicode revisions and host authority."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import AttemptOutcome
from app.routes.mdt_deletion_api import MDTContributionDeletionRequest
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_control_api import _host_setup
from tests.test_mdt_results import _accepted_receipt, _persist_args


def _selection(result_id, **overrides):
    return {"result_id": result_id, "expected_revision": 0,
            "ranges": [{"start": 1, "end": 2}], **overrides}


def test_deletion_request_requires_explicit_bounded_strict_scope():
    result_id = uuid4()
    valid = {"request_id": uuid4(), "selections": [_selection(result_id)]}
    assert MDTContributionDeletionRequest(**valid).confirm_wider_audio is False
    invalid = [
        {"selections": []},
        {"selections": [_selection(result_id, expected_revision=True)]},
        {"selections": [_selection(result_id, ranges=[{"start": True, "end": 2}])]},
        {"selections": [_selection(result_id, ranges=[{"start": 2, "end": 2}])]},
        {"selections": [_selection(result_id), _selection(result_id)]},
        {"confirm_wider_audio": "true"},
        {"delete_exclusive_source": True},
        {"selections": [], "delete_exclusive_source": True},
    ]
    for changed in invalid:
        with pytest.raises(ValidationError):
            MDTContributionDeletionRequest(**{**valid, **changed})
    exclusive = MDTContributionDeletionRequest(
        request_id=uuid4(), remove_waiting_entry_id=uuid4(), delete_exclusive_source=True,
    )
    assert exclusive.selections == []


def test_deletion_api_uses_exact_unicode_selection_and_rejects_old_revision(
    client, db_session, make_team, make_user,
):
    owner, _terms = _host_setup(client, db_session, make_team, make_user)
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="A😀BC"),
    )
    settle_provider_attempt_audio(db_session, attempt_id=attempt.id,
                                  measured_audio_seconds=attempt.measured_audio_seconds,
                                  outcome=AttemptOutcome.succeeded)
    db_session.commit()
    scope = {name: room[name] for name in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    base = f"/api/v1/mdt/meetings/{scope['transcript_id']}/{scope['meeting_id']}"
    body = {"request_id": str(uuid4()), "selections": [_selection(str(result.id))]}
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    assert client.post(f"{base}/contribution-deletions", json=body).status_code == 422
    assert client.post(f"{base}/contribution-deletions", json=body,
                       headers={**headers, "X-CSRF-Token": ""}).status_code == 403
    deleted = client.post(f"{base}/contribution-deletions", json=body, headers=headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.headers["cache-control"] == "no-store"
    assert deleted.json()["replayed"] is False
    detail = client.get(f"{base}/transcript-results/{result.id}")
    assert detail.status_code == 200
    assert detail.json()["text"] == "ABC"
    assert detail.json()["revision"] == 1
    assert detail.json()["turn_ranges"] == [{"start": 0, "end": 1}, {"start": 1, "end": 3}]
    replay = client.post(f"{base}/contribution-deletions", json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["operation_id"] == deleted.json()["operation_id"]
    stale = client.post(f"{base}/contribution-deletions", json={**body, "request_id": str(uuid4())}, headers=headers)
    assert stale.status_code == 409
    assert client.get(f"{base}/transcript-results/{result.id}").json()["text"] == "ABC"
