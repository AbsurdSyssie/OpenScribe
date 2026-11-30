from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import Transcript, TranscriptStatus, TranscriptVersion, utcnow
from app.schemas.transcripts import TranscriptDraftUpdate, TranscriptStart
from app.services.structured_transcripts import append_transcript_turns
from app.services.transcripts import (
    delete_transcripts,
    save_transcript_draft,
    set_transcript_draft_text,
    start_transcript,
    transcript_version_text,
)


def test_draft_api_preserves_exact_text_and_versions_and_can_clear(client, db_session, make_user, monkeypatch):
    owner = make_user(password="password-1", mfa_required=False, mfa_enabled=False)
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    started = client.post("/api/v1/transcripts/start", json={})
    assert started.status_code == 201
    assert started.json()["source_revision"] == 0
    transcript_id = UUID(started.json()["id"])
    endpoint = f"/api/v1/transcripts/{transcript_id}/draft"

    def unexpected_redaction(*args, **kwargs):
        pytest.fail("Draft save must not run preview redaction")

    monkeypatch.setattr("app.services.transcripts.ensure_redaction_run_for_transcript_version", unexpected_redaction)
    original = "  Synthetic consultation.\n"
    payload = {"text": original, "expected_revision": 0, "operation_id": str(uuid4())}
    first = client.patch(endpoint, json=payload)
    assert first.status_code == 200
    assert first.json()["text"] == original
    assert first.json()["revision"] == 1
    assert first.headers["cache-control"] == "no-store"
    assert client.patch(endpoint, json=payload).json() == first.json()
    assert client.patch(endpoint, json={**payload, "text": "Changed retry"}).status_code == 409
    stale = client.patch(endpoint, json={**payload, "operation_id": str(uuid4())})
    assert stale.status_code == 409
    assert stale.json()["error"]["details"] == {"current_revision": 1}

    no_op = client.patch(endpoint, json={**payload, "expected_revision": 1, "operation_id": str(uuid4())})
    assert no_op.json() == first.json()
    db_session.expire_all()
    saved_root = db_session.get(Transcript, transcript_id)
    assert saved_root is not None and saved_root.current_draft_has_content is True
    cleared = client.patch(endpoint, json={"text": "", "expected_revision": 1, "operation_id": str(uuid4())})
    assert cleared.status_code == 200
    assert cleared.json()["revision"] == 2
    assert cleared.json()["text"] == ""
    detail = client.get(f"/api/v1/transcripts/{transcript_id}")
    assert detail.json()["source_revision"] == 2
    assert detail.json()["source_version_id"] == cleared.json()["version_id"]
    assert detail.json()["current_draft_text"] == ""

    versions = db_session.scalars(
        select(TranscriptVersion).where(TranscriptVersion.transcript_id == transcript_id).order_by(TranscriptVersion.version_no)
    ).all()
    assert [transcript_version_text(db_session, transcript_version=version) for version in versions] == [original, ""]
    assert all(version.content_digest for version in versions)
    assert versions[0].has_content is True
    assert versions[1].has_content is False
    db_session.expire_all()
    root = db_session.get(Transcript, transcript_id)
    assert root is not None
    assert root.source_revision == 2
    assert root.current_draft_has_content is False
    assert original not in versions[0].text_encrypted


def test_generation_rejects_a_transcript_revision_superseded_in_another_tab(client, make_user):
    owner = make_user(password="password-1", mfa_required=False, mfa_enabled=False)
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    started = client.post("/api/v1/transcripts/start", json={"operation_id": str(uuid4())})
    assert started.status_code == 201
    root = started.json()
    endpoint = f"/api/v1/transcripts/{root['id']}"
    response = client.patch(f"{endpoint}/draft", json={
        "text": "Synthetic source changed elsewhere", "expected_revision": root["source_revision"],
        "operation_id": str(uuid4()),
    })
    assert response.status_code == 200

    generation = client.post(f"{endpoint}/generate-output", json={
        "template_id": str(uuid4()), "expected_source_revision": root["source_revision"],
    })
    assert generation.status_code == 409
    assert generation.json()["error"]["code"] == "transcript_revision_conflict"


def test_initial_draft_root_is_owner_scoped_and_idempotent(db_session, make_user):
    owner = make_user()
    another_owner = make_user(email="draft-start-second-owner@example.com", team=owner.team)
    payload = TranscriptStart(operation_id=uuid4())
    root = start_transcript(db_session, owner, payload)
    retry = start_transcript(db_session, owner, payload)
    another = start_transcript(db_session, another_owner, payload)
    assert retry.id == root.id
    assert another.id != root.id
    assert root.source_revision == 0 and root.first_content_at is None
    assert db_session.scalar(select(TranscriptVersion).where(TranscriptVersion.transcript_id == root.id)) is None


def test_initial_draft_failure_leaves_empty_allocation(db_session, make_user, monkeypatch):
    owner = make_user()
    root = start_transcript(db_session, owner, TranscriptStart(operation_id=uuid4()))
    payload = TranscriptDraftUpdate(operation_id=uuid4(), expected_revision=0, text="Synthetic initial draft")

    def fail_version(*args, **kwargs):
        raise AppError(500, "synthetic_version_failure", "Version could not be written")

    monkeypatch.setattr("app.services.transcripts._create_transcript_version_from_text", fail_version)
    with pytest.raises(AppError, match="Version could not be written"):
        save_transcript_draft(db_session, owner, transcript_id=root.id, payload=payload)
    db_session.rollback()
    assert root.source_revision == 0 and root.current_draft_text_encrypted is None


def test_retry_after_first_save_and_deletion_cannot_restore_text(client, db_session, make_user):
    owner = make_user(password="password-1", mfa_required=False, mfa_enabled=False)
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    start_payload = {"operation_id": str(uuid4())}
    draft_payload = {"expected_revision": 0, "operation_id": str(uuid4()), "text": "Synthetic deleted text"}
    start_path = "/api/v1/transcripts/start"
    first = client.post(start_path, json=start_payload).json()
    endpoint = f"/api/v1/transcripts/{first['id']}/draft"
    assert client.patch(endpoint, json=draft_payload).status_code == 200
    delete_transcripts(db_session, owner, transcript_ids=[UUID(first["id"])])

    assert client.patch(endpoint, json=draft_payload).status_code == 404
    assert client.post(start_path, json={**start_payload, "current_draft_text_encrypted": draft_payload["text"]}).status_code == 422
    allocation = client.post(start_path, json=start_payload)
    assert allocation.status_code == 201
    assert allocation.json()["current_draft_text"] is None
    assert db_session.scalar(select(TranscriptVersion)) is None


def test_non_draft_source_changes_advance_revision_and_retry_keeps_ack(db_session, make_user):
    owner = make_user()
    transcript = start_transcript(db_session, owner, TranscriptStart())
    payload = TranscriptDraftUpdate(text="Synthetic edited draft", expected_revision=0, operation_id=uuid4())
    accepted = save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=payload)
    set_transcript_draft_text(db_session, transcript=transcript, plaintext="Synthetic capture appended")
    db_session.commit()
    assert transcript.source_revision == 2
    retry = save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=payload)
    assert retry == accepted
    append_transcript_turns(
        db_session, transcript=transcript, scope_id=uuid4(),
        turns=[{"speaker_id": "0", "text": "Synthetic structured capture"}],
    )
    db_session.commit()
    assert transcript.source_revision == 3
    with pytest.raises(AppError) as blocked:
        save_transcript_draft(
            db_session, owner, transcript_id=transcript.id,
            payload=TranscriptDraftUpdate(text="Flat overwrite", expected_revision=3, operation_id=uuid4()),
        )
    assert blocked.value.details == {"code": "structured_transcript_requires_turn_edits"}


def test_draft_rejects_capture_other_owners_and_expiry(db_session, make_user):
    owner = make_user()
    another_owner = make_user(email="draft-write-second-owner@example.com", team=owner.team)
    transcript = start_transcript(db_session, owner, TranscriptStart())
    transcript.status = TranscriptStatus.recording
    db_session.commit()
    payload = TranscriptDraftUpdate(text="Synthetic edit", expected_revision=0, operation_id=uuid4())
    with pytest.raises(AppError) as blocked:
        save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=payload)
    assert blocked.value.details == {"code": "transcript_not_ready"}
    with pytest.raises(AppError) as forbidden:
        save_transcript_draft(db_session, another_owner, transcript_id=transcript.id, payload=payload)
    assert forbidden.value.status_code == 403
    transcript.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(AppError) as expired:
        save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=payload)
    assert expired.value.status_code == 404
    assert db_session.get(Transcript, transcript.id).source_revision == 0
