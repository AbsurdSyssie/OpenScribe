from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.errors import AppError
from app.models import RedactionRun, Transcript, TranscriptStatus, TranscriptVersion, User, utcnow
from app.schemas.transcripts import TranscriptDraftUpdate, TranscriptStart
from app.services.redaction import (
    DeidentificationDetectionResult,
    Span,
    ensure_redaction_run_for_transcript_version,
    preview_flat_transcript_redaction,
)
from app.services.transcripts import current_saved_transcript_version, save_transcript_draft, set_transcript_draft_text, start_transcript
from app.web.transcribe_workspace import transcript_pii_entities_response, transcript_redaction_status_response


def _seed_flat_draft(db, owner, text):
    transcript = Transcript(
        owner_user_id=owner.id,
        team_id=owner.team_id,
        status=TranscriptStatus.ready,
        retention_days_applied=30,
        retention_expires_at=utcnow() + timedelta(days=30),
    )
    db.add(transcript)
    db.flush()
    set_transcript_draft_text(db, transcript=transcript, plaintext=text)
    db.commit()
    return transcript


def test_flat_transcript_preview_uses_exact_revision_and_does_not_reuse_old_review(db_session, make_user, monkeypatch):
    owner = make_user()
    original = "  Sample Person arrived.\n"
    transcript = _seed_flat_draft(db_session, owner, original)
    transcript_id, first_revision = transcript.id, transcript.source_revision
    scanned = []

    def detect(db, *, provider, text, **kwargs):
        scanned.append(text)
        name_start = text.index("Sample Person")
        return DeidentificationDetectionResult(
            spans=[Span(name_start, name_start + len("Sample Person"), "PERSON", 0.99)],
            api_provider=provider.label,
        )

    monkeypatch.setattr("app.services.redaction._detect_phi", detect)
    for _ in range(2):
        transcript = preview_flat_transcript_redaction(
            db_session, actor=owner, transcript_id=transcript_id, expected_revision=first_revision,
        )
    assert scanned == [original]
    assert transcript_redaction_status_response(db_session, transcript)["status"] == "succeeded"
    first_entity, = transcript_pii_entities_response(db_session, transcript, include_values=True)
    assert first_entity.value == "Sample Person"
    assert first_entity.start_index == 2

    edit = save_transcript_draft(
        db_session, owner, transcript_id=transcript_id,
        payload=TranscriptDraftUpdate(text="A new synthetic draft.", expected_revision=first_revision, operation_id=uuid4()),
    )
    restored = save_transcript_draft(
        db_session, owner, transcript_id=transcript_id,
        payload=TranscriptDraftUpdate(text=original, expected_revision=edit.revision, operation_id=uuid4()),
    )
    assert restored.revision > first_revision
    assert transcript_redaction_status_response(db_session, transcript)["status"] == "not_run"
    assert transcript_pii_entities_response(db_session, transcript) == []
    with pytest.raises(AppError) as exc:
        preview_flat_transcript_redaction(
            db_session, actor=owner, transcript_id=transcript_id, expected_revision=first_revision,
        )
    assert exc.value.code == "transcript_revision_conflict"
    assert scanned == [original]


def test_flat_transcript_preview_rechecks_revision_after_waiting(db_session, make_user, monkeypatch):
    owner = make_user()
    transcript = _seed_flat_draft(db_session, owner, "Synthetic draft ready for review.")
    transcript_id, revision = transcript.id, transcript.source_revision
    execute = db_session.execute

    def update_after_wait(statement, *args, **kwargs):
        result = execute(statement, *args, **kwargs)
        if "pg_advisory_xact_lock" in str(statement):
            execute(
                update(Transcript).where(Transcript.id == transcript_id).values(source_revision=revision + 1),
                execution_options={"synchronize_session": False},
            )
        return result

    def unexpected_provider(*args, **kwargs):
        pytest.fail("A superseded draft reached the redaction provider")

    monkeypatch.setattr(db_session, "execute", update_after_wait)
    monkeypatch.setattr("app.services.redaction._detect_phi", unexpected_provider)
    with pytest.raises(AppError) as exc:
        preview_flat_transcript_redaction(
            db_session, actor=owner, transcript_id=transcript_id, expected_revision=revision,
        )
    assert exc.value.code == "transcript_revision_conflict"
    assert db_session.scalar(select(RedactionRun).where(RedactionRun.transcript_id == transcript_id)) is None


@pytest.mark.parametrize("cached", [False, True])
def test_generation_redaction_checks_expiry_after_waiting(db_session, make_user, monkeypatch, cached):
    from app.services import redaction

    owner = make_user()
    transcript = start_transcript(db_session, owner, TranscriptStart(operation_id=uuid4()))
    ack = save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=TranscriptDraftUpdate(
        text="Synthetic source before wait", expected_revision=0, operation_id=uuid4(),
    ))
    version = db_session.get(TranscriptVersion, ack.version_id)
    existing = None
    if cached:
        monkeypatch.setattr(redaction, "_detect_phi", lambda _db, *, provider, **kwargs: (
            DeidentificationDetectionResult(spans=[], api_provider=provider.label)
        ))
        existing = ensure_redaction_run_for_transcript_version(db_session, transcript_version=version)
    lookups = iter((None, existing))
    monkeypatch.setattr(redaction, "_successful_redaction_for_version", lambda *_: next(lookups))

    execute = db_session.execute

    def expire_after_wait(statement, *args, **kwargs):
        result = execute(statement, *args, **kwargs)
        if "pg_advisory_xact_lock" in str(statement):
            execute(update(Transcript).where(Transcript.id == transcript.id).values(
                retention_expires_at=utcnow() - timedelta(seconds=1),
            ), execution_options={"synchronize_session": False})
        return result

    def unexpected_provider(*args, **kwargs):
        pytest.fail("Expired source reached a detector")

    monkeypatch.setattr(db_session, "execute", expire_after_wait)
    monkeypatch.setattr(redaction, "_detect_phi", unexpected_provider)
    monkeypatch.setattr("app.services.clinical_nlp.ensure_optional_clinical_entity_run_for_transcript_version", unexpected_provider)
    with pytest.raises(AppError) as exc:
        ensure_redaction_run_for_transcript_version(db_session, transcript_version=version, serialize_flat_redaction=True)
    assert exc.value.status_code == 404


@pytest.mark.real_db_connections
def test_flat_transcript_preview_and_generation_share_one_in_flight_scan(db_session, make_user, monkeypatch):
    owner = make_user()
    draft = "Synthetic source for both requests."
    transcript = start_transcript(db_session, owner, TranscriptStart(operation_id=uuid4()))
    save_transcript_draft(db_session, owner, transcript_id=transcript.id, payload=TranscriptDraftUpdate(
        text=draft, expected_revision=0, operation_id=uuid4(),
    ))
    owner_id, transcript_id, revision = owner.id, transcript.id, transcript.source_revision
    version_id = current_saved_transcript_version(db_session, transcript=transcript, draft_text=draft).id
    session_factory = sessionmaker(bind=db_session.get_bind(), autoflush=False)
    detector_entered, generation_lock_started, release_detector = Event(), Event(), Event()
    scans = []

    def detect(db, *, provider, text, **kwargs):
        scans.append(text)
        detector_entered.set()
        assert release_detector.wait(10)
        return DeidentificationDetectionResult(spans=[], api_provider=provider.label)

    original_execute = Session.execute

    def track_generation_lock(session, statement, *args, **kwargs):
        if session.info.get("generation") and "pg_advisory_xact_lock" in str(statement):
            generation_lock_started.set()
        return original_execute(session, statement, *args, **kwargs)

    monkeypatch.setattr("app.services.redaction._detect_phi", detect)
    monkeypatch.setattr(Session, "execute", track_generation_lock)

    def preview():
        with session_factory() as session:
            preview_flat_transcript_redaction(
                session, actor=session.get(User, owner_id), transcript_id=transcript_id, expected_revision=revision,
            )

    def generation():
        with session_factory(info={"generation": True}) as session:
            return ensure_redaction_run_for_transcript_version(
                session, transcript_version=session.get(TranscriptVersion, version_id), serialize_flat_redaction=True,
            ).id

    with ThreadPoolExecutor(max_workers=2) as executor:
        preview_result = executor.submit(preview)
        try:
            assert detector_entered.wait(5)
            generation_result = executor.submit(generation)
            assert generation_lock_started.wait(5)
        finally:
            release_detector.set()
        preview_result.result(timeout=10)
        generation_run_id = generation_result.result(timeout=10)

    assert scans == [draft]
    assert db_session.scalars(select(RedactionRun.id).where(RedactionRun.transcript_id == transcript_id)).all() == [generation_run_id]
