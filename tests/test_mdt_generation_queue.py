from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.errors import AppError
from app.models import (
    AttemptOutcome, GeneratedDocument, GeneratedDocumentStatus, ProviderAttempt,
    TaskDispatchOutbox, TeamRole, TemplateMode, TemplateScope, Transcript, TranscriptVersion,
    TranscriptIngestionJobStatus, utcnow,
)
from app.models_mdt_snapshots import MDTPatientSourceSnapshot, MDTPatientSnapshotPayload
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_timeline import MDTPatientSwitchEvent
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_generation import queue_mdt_patient_draft
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_manual_generation_checks_failed_receipts_across_revisited_patient_intervals(
    db_session, make_team, make_user,
):
    team = make_team(name=f"MDT incomplete intervals {uuid4()}")
    owner = make_user(email=f"mdt-incomplete-intervals-{uuid4()}@example.com", team=team)
    room, _source, receipt, job, _attempt = _accepted_receipt(db_session, owner)
    patient_a = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A",
    )["id"]
    patient_b = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B",
    )["id"]
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    start = utcnow() - timedelta(seconds=10)
    events = [(patient_a, start), (patient_b, start + timedelta(seconds=2)),
              (patient_a, start + timedelta(seconds=4)), (None, start + timedelta(seconds=6))]
    for order, (patient_id, selected_at) in enumerate(events, start=1):
        db_session.add(MDTPatientSwitchEvent(
            id=uuid4(), meeting_id=room["meeting_id"], selected_patient_id=patient_id,
            selected_at=selected_at, event_order=order,
        ))
    job.status = TranscriptIngestionJobStatus.failed
    db_session.commit()

    with pytest.raises(AppError) as incomplete:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], patient_id=patient_a,
            controller_epoch=epoch,
        )
    assert incomplete.value.code == "mdt_transcription_incomplete"


def test_host_mdt_queue_binds_exact_snapshot_and_never_uses_ordinary_sources(
    db_session, make_team, make_user, make_llm_config, make_llm_selection,
    make_template, make_generated_document, monkeypatch,
):
    from app.services import templates

    team = make_team(name=f"MDT queue team {uuid4()}")
    admin = make_user(email=f"mdt-queue-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(
        email=f"mdt-queue-owner-{uuid4()}@example.com", team=team, team_role=TeamRole.user,
    )
    config = make_llm_config(
        team=team, actor=admin, has_secret=False,
        available_models_json=["synthetic-writing-model"],
    )
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    template = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic MDT template", prompt_text="Use only the saved patient source.",
        mode=TemplateMode.freeform,
    )
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    source_text = "Synthetic patient-only source."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=source_text),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )["id"]
    empty_patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic empty patient",
    )["id"]
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=0, end=len(source_text), new_label=patient_id, expected_revision=0,
    )
    db_session.commit()

    reservations: list[list[str]] = []
    real_estimator = templates.estimate_token_reservation

    def capture_reservation(strings, **kwargs):
        reservations.append(list(strings))
        return real_estimator(strings, **kwargs)

    monkeypatch.setattr(templates, "estimate_token_reservation", capture_reservation)
    published = []
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", published.append)
    document = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
    )
    assert document.status is GeneratedDocumentStatus.queued
    assert document.transcript_version_id is None
    assert document.mdt_patient_source_snapshot_id is not None
    assert document.title == "MDT patient draft"
    assert document.retention_expires_at > utcnow() - timedelta(seconds=1)
    assert len(published) == 1
    assert reservations == [[source_text, "Use only the saved patient source."]]

    db_session.commit()
    instant = utcnow()
    document.status = GeneratedDocumentStatus.ready
    _retry_room, _retry_source, _retry_receipt, failed_retry_job, _retry_attempt = _accepted_receipt(
        db_session, owner, room=room, source=source, sequence_no=1,
    )
    failed_retry_job.status = TranscriptIngestionJobStatus.failed
    db_session.add_all([
        MDTPatientSwitchEvent(
            id=uuid4(), meeting_id=room["meeting_id"], selected_patient_id=patient_id,
            selected_at=instant - timedelta(seconds=10), event_order=1,
        ),
        MDTPatientSwitchEvent(
            id=uuid4(), meeting_id=room["meeting_id"], selected_patient_id=None,
            selected_at=instant - timedelta(seconds=8), event_order=2,
        ),
    ])
    db_session.add(MDTGenerationIntent(
        id=uuid4(), meeting_id=room["meeting_id"], patient_id=patient_id,
        switch_revision=999, capture_interval_order=999, due_at=instant,
        state="held", reason="failed_transcription", created_at=instant, updated_at=instant,
    ))
    db_session.commit()
    with pytest.raises(AppError) as incomplete:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
        )
    assert incomplete.value.code == "mdt_transcription_incomplete"
    partial = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
        expected_switch_revision=999, confirmed_incomplete=True,
    )
    assert partial.id != document.id
    assert partial.generation_snapshot_json["mdt_generation_warning"] == "partial_transcription_confirmed"
    failed_retry_job.status = TranscriptIngestionJobStatus.processing
    db_session.flush()
    assert failed_retry_job.status is TranscriptIngestionJobStatus.processing
    assert failed_retry_job.completed_at is None
    assert _retry_attempt.status.value == "submitted"
    persist_mdt_transcription_result(
        db_session,
        **_persist_args(
            room, source, _retry_receipt, failed_retry_job,
            result="Synthetic retry transcript resolving the failed receipt.",
        ),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=_retry_attempt.id,
        measured_audio_seconds=_retry_attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    recovered = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
    )
    assert recovered.generation_snapshot_json.get("mdt_generation_warning") is None
    assert document.mdt_patient_source_snapshot_id is not None
    assert db_session.scalar(select(ProviderAttempt.id).where(
        ProviderAttempt.generated_document_id == document.id,
    )) is not None
    assert db_session.scalar(select(TaskDispatchOutbox.task_id).where(
        TaskDispatchOutbox.source_id == document.id,
    )) is not None
    payloads = db_session.scalars(select(MDTPatientSnapshotPayload)).all()
    assert len(payloads) == 3
    assert all(source_text not in payload.payload_encrypted for payload in payloads)

    transcript = db_session.get(Transcript, room["transcript_id"])
    version_id = uuid4()
    from app.services.content_crypto import encrypt_text_for_owner
    version = TranscriptVersion(
        id=version_id, transcript_id=transcript.id, version_no=1,
        text_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="transcript_versions",
            field="text_encrypted", record_id=version_id, plaintext="Synthetic ordinary-version misuse.",
        ),
        created_at=utcnow(),
    )
    db_session.add(version)
    db_session.commit()
    ordinary_misuse = make_generated_document(
        owner=owner, transcript=transcript, transcript_version=version,
        title="Synthetic ordinary source misuse",
    )
    ordinary_misuse.status = GeneratedDocumentStatus.queued
    db_session.commit()
    with pytest.raises(AppError) as root_fence:
        templates._process_generated_document_impl(db_session, document_id=ordinary_misuse.id)
    assert root_fence.value.code == "mdt_generation_worker_unavailable"

    published.clear()
    before_snapshots = db_session.scalar(select(func.count()).select_from(MDTPatientSourceSnapshot))
    before_documents = db_session.scalar(select(func.count()).select_from(GeneratedDocument))
    with pytest.raises(AppError) as empty_source:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=empty_patient_id, controller_epoch=epoch, template_id=template.id,
        )
    assert empty_source.value.code == "mdt_snapshot_source_empty"
    assert published == []
    assert db_session.scalar(select(func.count()).select_from(MDTPatientSourceSnapshot)) == before_snapshots
    assert db_session.scalar(select(func.count()).select_from(GeneratedDocument)) == before_documents
