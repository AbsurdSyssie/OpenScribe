"""Contracts for one-transaction host Generate all requests."""
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.models import (
    AttemptOutcome, GeneratedDocument, TemplateMode, TemplateScope,
    TranscriptIngestionJobStatus, utcnow,
)
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_timeline import MDTPatientSwitchEvent
from app.routes.mdt_generation_api import GenerateAllPatientsResponse
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_generation_preferences import set_mdt_patient_template_selection
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_timeline import select_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_generate_all_response_is_content_free_and_rejects_unknown_fields():
    GenerateAllPatientsResponse.model_validate({
        "meeting_id": str(uuid4()), "queued": [], "skipped": [],
    })
    with pytest.raises(ValidationError):
        GenerateAllPatientsResponse.model_validate({
            "meeting_id": str(uuid4()), "queued": [], "skipped": [],
            "patient_name": "Synthetic Patient",
        })
    with pytest.raises(ValidationError):
        GenerateAllPatientsResponse.model_validate({
            "meeting_id": str(uuid4()), "queued": [],
            "skipped": [{"patient_id": str(uuid4()), "reason": "provider_error"}],
        })


def test_generate_all_queues_separate_jobs_and_returns_safe_skip_reasons(
    client, db_session, make_team, make_user, make_llm_config, make_llm_selection,
    make_template, monkeypatch,
):
    team = make_team(name=f"MDT Generate all team {uuid4()}")
    admin = make_user(email=f"mdt-generate-all-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(email=f"mdt-generate-all-owner-{uuid4()}@example.com", team=team,
                      mfa_required=False, mfa_enabled=False)
    config = make_llm_config(
        team=team, actor=admin, has_secret=False,
        available_models_json=["synthetic-writing-model"],
    )
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    template = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic batch template", prompt_text="Synthetic batch prompt.",
        mode=TemplateMode.freeform,
    )
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    source_text = "Synthetic patient A. Synthetic patient B."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=source_text),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    _retry_room, _retry_source, _retry_receipt, failed_job, _failed_attempt = _accepted_receipt(
        db_session, owner, room=room, source=source, sequence_no=1,
    )
    failed_job.status = TranscriptIngestionJobStatus.failed
    patient_with_source = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient A",
    )["id"]
    patient_with_second_source = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient B",
    )["id"]
    patient_without_template = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient C",
    )["id"]
    patient_without_source = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient D",
    )["id"]
    base = utcnow()
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=base,
    )["controller_epoch"]
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        selected_patient_id=patient_with_source, expected_revision=0,
        now=base,
    )
    departed = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        selected_patient_id=patient_without_source, expected_revision=1,
        now=base + timedelta(milliseconds=1),
    )
    db_session.commit()
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, action="start",
    )
    paused = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, action="pause",
    )
    assert paused["capture_state"] == "paused"
    window_id = uuid4()
    window_start = base + timedelta(milliseconds=1, microseconds=100)
    window_end = utcnow()
    db_session.add(MDTCaptureWindow(
        id=window_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source.id, capture_epoch=_retry_receipt.capture_epoch,
        authorized_at=window_start, ended_at=window_end, end_observed_at=window_end,
        terminal_reason="paused", finalization_outcome="incomplete", clock_regressed=False,
    ))
    db_session.flush()
    _retry_receipt.capture_window_id = window_id
    _retry_receipt.coverage_first_earliest_at = base + timedelta(milliseconds=1, microseconds=200)
    _retry_receipt.coverage_last_latest_at = window_end - timedelta(milliseconds=1)
    failed_job.status = TranscriptIngestionJobStatus.failed
    db_session.flush()
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=0, end=len(source_text), new_label=patient_with_source, expected_revision=0,
    )
    second_start = source_text.index("Synthetic patient B")
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=second_start, end=len(source_text), new_label=patient_with_second_source,
        expected_revision=1,
    )
    db_session.commit()
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_with_source,
        controller_epoch=epoch, selection_mode="selected", template_id=template.id,
    )
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_with_second_source,
        controller_epoch=epoch, selection_mode="selected", template_id=template.id,
    )
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_without_source,
        controller_epoch=epoch, selection_mode="selected", template_id=template.id,
    )
    instant = utcnow()
    db_session.add(MDTGenerationIntent(
        id=uuid4(), meeting_id=room["meeting_id"], patient_id=patient_without_source,
        switch_revision=departed["revision"], capture_interval_order=departed["event_order"], due_at=instant,
        state="held", reason="failed_transcription", created_at=instant, updated_at=instant,
    ))
    db_session.commit()

    dispatched = []
    # Publication is best effort only after the durable batch transaction.
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", dispatched.append)

    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/generate-all"
    response = client.post(path, headers={"X-MDT-Controller-Epoch": str(epoch)}, json={})
    assert response.status_code == 202
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["meeting_id"] == str(room["meeting_id"])
    assert [row["patient_id"] for row in data["queued"]] == [
        str(patient_with_source), str(patient_with_second_source),
    ]
    assert all(row["status"] == "queued" for row in data["queued"])
    assert data["skipped"] == [
        {"patient_id": str(patient_without_template), "reason": "no_template"},
        {"patient_id": str(patient_without_source), "reason": "transcription_incomplete"},
    ]
    assert len(dispatched) == 2
    draft = db_session.get(GeneratedDocument, UUID(data["queued"][0]["draft_id"]))
    assert draft is not None and draft.template_version_id == template.versions[-1].id
    assert draft.mdt_patient_source_snapshot_id is not None

    # A second batch that fails while staging its second quota/outbox item must
    # roll back the first item's snapshot, document, usage row and reservation.
    import app.services.mdt_generation as generation
    original_flush = generation._flush_generated_document_with_quota
    calls = 0

    def fail_second_flush(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic second-item failure")
        return original_flush(*args, **kwargs)

    monkeypatch.setattr(generation, "_flush_generated_document_with_quota", fail_second_flush)
    with pytest.raises(RuntimeError, match="synthetic second-item failure"):
        generation.queue_mdt_all_patient_drafts(
            db_session, owner, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch,
        )
    db_session.expire_all()
    assert db_session.query(GeneratedDocument).filter(
        GeneratedDocument.owner_user_id == owner.id,
        GeneratedDocument.transcript_id == room["transcript_id"],
    ).count() == 2
    assert len(dispatched) == 2

    # The failed receipt is in the first A interval. The latest A interval is
    # after it, but A's click-time snapshot still contains the earlier speech.
    first_selection = db_session.query(MDTPatientSwitchEvent).filter_by(
        meeting_id=room["meeting_id"], selected_patient_id=patient_with_source,
    ).one()
    d_selection = db_session.query(MDTPatientSwitchEvent).filter_by(
        meeting_id=room["meeting_id"], selected_patient_id=patient_without_source,
    ).one()
    first_selection.selected_at = utcnow() - timedelta(seconds=10)
    last = first_selection.selected_at + timedelta(seconds=2)
    d_selection.selected_at = first_selection.selected_at + timedelta(seconds=1)
    db_session.add_all([
        MDTPatientSwitchEvent(id=uuid4(), meeting_id=room["meeting_id"],
                              selected_patient_id=patient_with_second_source,
                              selected_at=last, event_order=3),
        MDTPatientSwitchEvent(id=uuid4(), meeting_id=room["meeting_id"],
                              selected_patient_id=patient_with_source,
                              selected_at=last + timedelta(seconds=1), event_order=4),
        MDTPatientSwitchEvent(id=uuid4(), meeting_id=room["meeting_id"], selected_patient_id=None,
                              selected_at=last + timedelta(seconds=2), event_order=5),
    ])
    job.status = TranscriptIngestionJobStatus.failed
    db_session.commit()
    from app.services.mdt_generation_automation import patient_transcription_completeness
    assert patient_transcription_completeness(
        db_session, meeting_id=room["meeting_id"], patient_id=patient_with_source,
    ) == "failed_transcription"
    assert patient_transcription_completeness(
        db_session, meeting_id=room["meeting_id"], patient_id=patient_with_second_source,
    ) == "failed_transcription"
    batch = generation.queue_mdt_all_patient_drafts(
        db_session, owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
    )
    assert {row["patient_id"]: row["reason"] for row in batch["skipped"]}.get(patient_with_source) == "transcription_incomplete"
    assert patient_with_source not in {row["patient_id"] for row in batch["queued"]}


def test_generate_all_is_rejected_during_patient_selected_recording(
    client, db_session, make_team, make_user,
):
    team = make_team(name=f"MDT Generate all phase team {uuid4()}")
    owner = make_user(email=f"mdt-generate-all-phase-{uuid4()}@example.com", team=team,
                      mfa_required=False, mfa_enabled=False)
    room, _source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic active patient",
    )["id"]
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        selected_patient_id=patient_id, expected_revision=0,
    )
    db_session.commit()
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, action="start",
    )
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/generate-all"
    response = client.post(path, headers={"X-MDT-Controller-Epoch": str(epoch)}, json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mdt_patient_scope_conflict"
