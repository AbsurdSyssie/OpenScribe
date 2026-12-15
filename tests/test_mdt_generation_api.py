"""Contracts for owner-only MDT template preferences and draft queueing."""
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from app.models import AttemptOutcome, GeneratedDocument, GeneratedDocumentStatus, TemplateMode, TemplateScope, utcnow
from app.routes.mdt_generation_api import (
    GeneratePatientDraftRequest,
    MeetingDefaultTemplateUpdate,
    PatientTemplateSelectionUpdate,
    QueuedPatientDraft,
)
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_generation_preferences import (
    set_mdt_meeting_default_template,
    set_mdt_patient_template_selection,
)
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_public_generate_body_cannot_override_template_or_patient_scope():
    GeneratePatientDraftRequest.model_validate({})
    with pytest.raises(ValidationError):
        GeneratePatientDraftRequest.model_validate({"template_id": str(uuid4())})
    with pytest.raises(ValidationError):
        GeneratePatientDraftRequest.model_validate({"patient_id": str(uuid4())})
    with pytest.raises(ValidationError):
        MeetingDefaultTemplateUpdate.model_validate({})
    with pytest.raises(ValidationError):
        PatientTemplateSelectionUpdate.model_validate({"selection_mode": "inherit"})
    assert MeetingDefaultTemplateUpdate.model_validate({"template_id": None}).template_id is None
    assert PatientTemplateSelectionUpdate.model_validate({
        "selection_mode": "inherit", "template_id": None,
    }).selection_mode == "inherit"
    with pytest.raises(ValidationError):
        QueuedPatientDraft.model_validate({
            "meeting_id": uuid4(), "patient_id": uuid4(), "draft_id": uuid4(),
            "status": "queued", "patient_name": "Synthetic patient",
        })


def test_http_generate_binds_effective_patient_override_and_checks_owner_and_controller(
    client, db_session, make_team, make_user, make_llm_config, make_llm_selection,
    make_template, monkeypatch,
):
    team = make_team(name=f"MDT preference queue team {uuid4()}")
    admin = make_user(email=f"mdt-preference-queue-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(email=f"mdt-preference-queue-owner-{uuid4()}@example.com", team=team,
                      mfa_required=False, mfa_enabled=False)
    config = make_llm_config(
        team=team, actor=admin, has_secret=False,
        available_models_json=["synthetic-writing-model"],
    )
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    meeting_default = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic meeting default", prompt_text="Meeting default instruction.",
        mode=TemplateMode.freeform,
    )
    patient_override = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic patient override", prompt_text="Patient override instruction.",
        mode=TemplateMode.freeform,
    )
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    source_text = "Synthetic assigned patient source."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=source_text),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"],
        patient_name="Synthetic patient",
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
    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        template_id=meeting_default.id,
    )
    set_mdt_patient_template_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], patient_id=patient_id, controller_epoch=epoch,
        selection_mode="selected", template_id=patient_override.id,
    )
    dispatched = []
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", dispatched.append)

    credentials = {"email": owner.email, "password": "password-1"}
    assert client.post("/api/v1/auth/login", json=credentials).status_code == 200
    base = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}"
    target = f"{base}/patients/{patient_id}/generate"
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    assert client.get(f"{base}/generation-preferences").status_code == 200
    assert client.patch(f"{base}/generation-preferences", headers=headers, json={"template_id": str(meeting_default.id)}).status_code == 200
    assert client.patch(f"{base}/patients/{patient_id}/generation-preference", headers=headers,
                        json={"selection_mode": "selected", "template_id": str(patient_override.id)}).status_code == 200
    assert client.post(target, headers=headers, json={"template_id": str(meeting_default.id)}).status_code == 422
    assert client.post(target, headers=headers, content=b" " * 1025).status_code == 413
    assert client.post(target, headers={"X-MDT-Controller-Epoch": str(epoch + 1)}, json={}).status_code == 409

    queued = client.post(target, headers=headers, json={})
    assert queued.status_code == 202
    assert queued.headers["cache-control"] == "no-store"
    data = queued.json()
    assert set(data) == {"meeting_id", "patient_id", "draft_id", "status"}
    assert data["meeting_id"] == str(room["meeting_id"]) and data["patient_id"] == str(patient_id)
    assert data["status"] == "queued"
    jobs_url = f"{base}/patients/{patient_id}/generations"
    jobs = client.get(jobs_url)
    assert jobs.status_code == 200 and jobs.headers["cache-control"] == "no-store"
    assert jobs.json()["patient_id"] == str(patient_id)
    assert [{key: value for key, value in row.items() if key != "created_at"} for row in jobs.json()["items"]] == [
        {"draft_id": data["draft_id"], "status": "queued", "failure_category": None},
    ]
    document = db_session.get(GeneratedDocument, UUID(data["draft_id"]))
    assert document is not None

    assert document.template_version_id == patient_override.versions[-1].id
    assert document.source_template_name == patient_override.name
    assert document.mdt_patient_source_snapshot_id is not None
    assert len(dispatched) == 1

    document.status = GeneratedDocumentStatus.failed
    document.provider_http_status = 401
    document.error_message = "Synthetic provider detail that must stay private."
    db_session.commit()
    failed = client.get(jobs_url)
    assert failed.status_code == 200
    assert failed.json()["items"][0]["failure_category"] == "configuration"
    assert "Synthetic provider detail" not in failed.text

    other = make_user(email=f"mdt-preference-queue-other-{uuid4()}@example.com", team=team,
                      mfa_required=False, mfa_enabled=False)
    assert client.post("/api/v1/auth/login", json={"email": other.email, "password": "password-1"}).status_code == 200
    assert client.get(f"{base}/generation-preferences").status_code == 404
    assert client.get(jobs_url).status_code == 404
    assert client.post(target, headers=headers, json={}).status_code == 404
    assert len(dispatched) == 1
