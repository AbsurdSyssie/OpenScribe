from datetime import date, timedelta
from uuid import uuid4

from app.models import Transcript, TranscriptIngestionJobStatus, utcnow
from app.models_mdt_automation import MDTGenerationIntent
from app.services.mdt_generation_automation import (
    patient_transcription_completeness, reconcile_due_mdt_generation_intents,
)
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.telehealth_audio import TelehealthSourceSpan
from tests.test_mdt_ingestion import _accept
from tests.test_mdt_recording_coverage_cutoff import _select, _setup_window


def test_due_generation_intent_for_expired_room_is_terminally_skipped(db_session, make_user):
    owner = make_user(email=f"mdt-expired-intent-{uuid4()}@example.com")
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic expired room", meeting_date=date(2026, 12, 17),
    )
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )["id"]
    transcript = db_session.get(Transcript, room["transcript_id"])
    instant = utcnow()
    transcript.retention_expires_at = instant - timedelta(seconds=1)
    db_session.add(MDTGenerationIntent(
        id=uuid4(), meeting_id=room["meeting_id"], patient_id=patient_id,
        switch_revision=1, capture_interval_order=1,
        due_at=instant - timedelta(seconds=1), state="pending", reason=None,
        created_at=instant - timedelta(minutes=1), updated_at=instant - timedelta(minutes=1),
    ))
    db_session.commit()

    reconcile_due_mdt_generation_intents(db_session, now=instant)

    intent = db_session.query(MDTGenerationIntent).filter_by(meeting_id=room["meeting_id"]).one()
    assert intent.state == "cancelled"
    assert intent.reason == "meeting_unavailable"


def test_automatic_generation_holds_failed_receipt_from_earlier_revisited_interval(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "generation-revisited-auto",
    )
    patient_a, patient_b = room["_test_patient_ids"]
    receipt, job, _duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x20\x00" * 8_000,
        spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=12),
    )
    for patient_id, selected_at, revision in (
        (patient_a, now + timedelta(seconds=8, milliseconds=100), 2),
        (patient_b, now + timedelta(seconds=9), 3),
        (patient_a, now + timedelta(seconds=9, milliseconds=200), 4),
        (None, now + timedelta(seconds=9, milliseconds=400), 5),
    ):
        _select(db_session, owner, room, started, patient_id, selected_at, revision=revision - 1)
    job.status = TranscriptIngestionJobStatus.failed
    instant = now + timedelta(seconds=40)
    intent = db_session.query(MDTGenerationIntent).filter_by(
        meeting_id=room["meeting_id"], patient_id=patient_a,
    ).order_by(MDTGenerationIntent.switch_revision.desc()).first()
    intent.due_at = instant - timedelta(seconds=1)
    db_session.commit()

    assert receipt.capture_window_id is not None
    assert patient_transcription_completeness(
        db_session, meeting_id=room["meeting_id"], patient_id=patient_a,
    ) == "failed_transcription"
    assert patient_transcription_completeness(
        db_session, meeting_id=room["meeting_id"], patient_id=patient_b,
    ) is None

    reconcile_due_mdt_generation_intents(db_session, now=instant)

    db_session.refresh(intent)
    assert intent.state == "held"
    assert intent.reason == "failed_transcription"
