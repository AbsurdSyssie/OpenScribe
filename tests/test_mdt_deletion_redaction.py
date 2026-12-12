"""Transient redaction has its own bounded admission before generation."""
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import AttemptStatus, GeneratedDocument, GeneratedDocumentStatus, Transcript, utcnow
from app.services import mdt_generation_preparation as preparation
from app.services import templates
from tests.test_mdt_deletion_generation import deletion_draft, _engine, _erase_private_snapshot


@pytest.mark.real_db_connections
def test_redaction_admission_is_committed_without_holding_root_during_provider_call(
    db_session, deletion_draft, monkeypatch,
):
    document, room, _ = deletion_draft
    calls = []

    def redact(_db, text, **_kwargs):
        calls.append(text)
        with Session(_engine(db_session)) as deleting:
            root = deleting.scalar(select(Transcript).where(
                Transcript.id == room["transcript_id"],
            ).with_for_update(nowait=True))
            saved = deleting.get(GeneratedDocument, document.id)
            admission = saved.generation_snapshot_json["mdt_redaction_admission"]
            assert set(admission) == {"id", "attempt_id", "snapshot_id", "admitted_at", "deadline_at"}
            admitted_at = datetime.fromisoformat(admission["admitted_at"])
            deadline = datetime.fromisoformat(admission["deadline_at"])
            assert admitted_at < deadline <= admitted_at + timedelta(seconds=20)
            assert deadline <= root.retention_expires_at
            assert "Synthetic Person" not in str(admission)
            _erase_private_snapshot(deleting, saved, room)
        return {"redacted_text": "Synthetic redacted input", "phi_index": []}

    monkeypatch.setattr(preparation, "redact_transient_text", redact)
    monkeypatch.setattr(templates, "_invoke_frozen_llm", lambda **_kw: pytest.fail("deleted input submitted"))
    with pytest.raises(AppError) as failure:
        templates.process_generated_document(db_session, document_id=document.id)
    assert failure.value.code == "mdt_snapshot_source_deleted"
    assert len(calls) == 1
    db_session.refresh(document)
    assert document.status is GeneratedDocumentStatus.failed
    assert templates._main_generation_attempt(db_session, document_id=document.id).status is AttemptStatus.cancelled


@pytest.mark.real_db_connections
def test_deleted_snapshot_cannot_start_or_resume_redaction(db_session, deletion_draft, monkeypatch):
    document, room, _ = deletion_draft
    prepared = preparation.prepare_mdt_generation_messages(
        db_session, actor_user_id=document.owner_user_id, document_id=document.id,
    )
    assert prepared.snapshot_id == document.mdt_patient_source_snapshot_id
    db_session.refresh(document)
    original_admission = document.generation_snapshot_json["mdt_redaction_admission"]
    _erase_private_snapshot(db_session, document, room)
    monkeypatch.setattr(preparation, "redact_transient_text", lambda *_a, **_k:
                        pytest.fail("a replacement worker resumed erased input"))
    with pytest.raises(AppError) as failure:
        preparation.prepare_mdt_generation_messages(
            db_session, actor_user_id=document.owner_user_id, document_id=document.id,
        )
    assert failure.value.code == "mdt_snapshot_source_deleted"
    db_session.refresh(document)
    assert document.generation_snapshot_json["mdt_redaction_admission"] == original_admission


@pytest.mark.real_db_connections
def test_expired_redaction_admission_never_dispatches(db_session, deletion_draft, monkeypatch):
    document, _, _ = deletion_draft
    load = preparation._load_fenced_source

    def expired(*args, **kwargs):
        fence = load(*args, **kwargs)
        return replace(fence, redaction_deadline=utcnow() - timedelta(seconds=1))

    monkeypatch.setattr(preparation, "_load_fenced_source", expired)
    monkeypatch.setattr(preparation, "redact_transient_text", lambda *_a, **_k:
                        pytest.fail("expired admission dispatched"))
    with pytest.raises(AppError) as failure:
        preparation.prepare_mdt_generation_messages(
            db_session, actor_user_id=document.owner_user_id, document_id=document.id,
        )
    assert failure.value.code == "redaction_provider_timeout"
