from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptKind, AttemptOutcome, AttemptStatus, GeneratedDocumentStatus, GenerationTraceEvent, HallucinationCheckStatus,
    ProviderAttempt,
    RedactionRun, Transcript,
    TemplateMode, TemplateScope, TeamRole, utcnow,
)
from app.models_mdt import MDTMeeting
from app.models_mdt_snapshots import MDTPatientSnapshotPayload, MDTPatientSnapshotSegment
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_generation import queue_mdt_patient_draft
from app.services.mdt_generation_preparation import prepare_mdt_generation_messages
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


def _session_factory(db_session):
    bind = db_session.get_bind()
    return bind.engine if hasattr(bind, "engine") else bind


def test_attributed_generation_input_uses_frozen_role_and_optional_name():
    from app.services.mdt_generation_preparation import _render_attributed_source

    source = {
        "attribution_style": "role_name",
        "segments": [{"text": "Decision made.", "attributions": [
            {"start": 0, "end": 9, "role": "Consultant", "name": "Synthetic attendee"},
            {"start": 9, "end": 14, "role": None, "name": None},
        ]}],
    }
    rendered = _render_attributed_source(source)
    assert "[Speaker role: Consultant; name: Synthetic attendee]" in rendered
    assert "[Unidentified speaker]" in rendered
    role_only = {**source, "attribution_style": "role_name", "segments": [{
        "text": "Decision made.", "attributions": [
            {"start": 0, "end": 9, "role": "Consultant", "name": None},
            {"start": 9, "end": 14, "role": None, "name": None},
        ],
    }]}
    assert "[Speaker role: Consultant]" in _render_attributed_source(role_only)
    assert "Synthetic attendee" not in _render_attributed_source(role_only)
    source["attribution_style"] = "role"
    with pytest.raises(AppError) as invalid_name:
        _render_attributed_source(source)
    assert invalid_name.value.code == "mdt_generation_source_invalid"


@pytest.mark.parametrize("mode", [TemplateMode.freeform, TemplateMode.structured])
@pytest.mark.real_db_connections
def test_preparation_redacts_only_saved_patient_source_and_builds_supported_schema(
    db_session, make_team, make_user, make_llm_config, make_llm_selection,
    make_template, monkeypatch, mode,
):
    from app.services import mdt_generation_preparation as preparation
    from app.services.redaction import reidentify_text

    monkeypatch.setattr("app.services.templates.reidentify_text", reidentify_text)

    team = make_team(name=f"MDT preparation team {uuid4()}")
    admin = make_user(email=f"mdt-preparation-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(
        email=f"mdt-preparation-owner-{uuid4()}@example.com", team=team, team_role=TeamRole.user,
    )
    config = make_llm_config(
        team=team, actor=admin, has_secret=False,
        available_models_json=["synthetic-writing-model"],
    )
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    template_kwargs = {}
    if mode is TemplateMode.structured:
        template_kwargs["config_json"] = {
            "profile": "emis", "sections": [{
                "section_key": "problem", "instruction": "Summarise the supported problem.", "section_order": 0,
            }],
        }
    template = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic patient draft", prompt_text="Use only the saved patient source.",
        mode=mode, **template_kwargs,
    )
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    full_text = "Synthetic Person attended. NONPATIENT segment."
    assigned_text = "Synthetic Person attended."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=full_text),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id,
        measured_audio_seconds=attempt.measured_audio_seconds, outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_name = "Synthetic agenda identity"
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name=patient_name,
    )["id"]
    epoch = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=utcnow(),
    )["controller_epoch"]
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=0, end=len(assigned_text), new_label=patient_id, expected_revision=0,
    )
    db_session.commit()
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", lambda _task: None)
    document = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
    )
    # Preparation deliberately opens independent sessions around redaction;
    # the queued rows must be committed for those sessions to observe them.
    db_session.commit()
    second_document = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
    )
    db_session.commit()
    second_snapshot_id = second_document.mdt_patient_source_snapshot_id
    third_document = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=epoch, template_id=template.id,
    )
    db_session.commit()
    third_snapshot_id = third_document.mdt_patient_source_snapshot_id
    captured = []

    def redact(_db, text, *, team_id, start_index):
        captured.append((text, team_id, start_index))
        return {
            "redacted_text": "[PHI-1] attended.",
            "phi_index": [{"index": 1, "type": "PERSON", "value": "Synthetic Person", "placeholder": "[PHI-1]"}],
        }

    monkeypatch.setattr(preparation, "redact_transient_text", redact)
    prepared = prepare_mdt_generation_messages(
        db_session, actor_user_id=owner.id, document_id=document.id,
    )
    assert captured == [(f"[Unidentified speaker]\n{assigned_text}", team.id, 1)]
    assert prepared.redacted_source == "[PHI-1] attended."
    assert "Synthetic Person" not in prepared.system_message + prepared.user_message
    assert patient_name not in prepared.system_message + prepared.user_message
    assert "NONPATIENT segment" not in prepared.system_message + prepared.user_message
    assert "Consultation working note:" not in prepared.user_message
    assert "Post-consultation dictation:" not in prepared.user_message
    assert "previous clinician-edited draft" not in prepared.system_message
    assert prepared.phi_index[0]["value"] == "Synthetic Person"
    assert "Synthetic Person" not in repr(prepared)
    if mode is TemplateMode.structured:
        assert prepared.response_json_schema["properties"]["content"]["type"] == "object"
    else:
        assert prepared.response_json_schema["required"] == ["title", "content"]

    def whitespace_redaction(*_args, **_kwargs):
        return {"redacted_text": "   \n", "phi_index": []}

    monkeypatch.setattr(preparation, "redact_transient_text", whitespace_redaction)
    with pytest.raises(AppError) as whitespace_error:
        prepare_mdt_generation_messages(db_session, actor_user_id=owner.id, document_id=document.id)
    assert whitespace_error.value.code == "redaction_failed"

    def failed_redaction(*_args, **_kwargs):
        raise AppError(502, "redaction_failed", "Synthetic redaction failure")

    monkeypatch.setattr(preparation, "redact_transient_text", failed_redaction)
    with pytest.raises(AppError) as redaction_error:
        prepare_mdt_generation_messages(db_session, actor_user_id=owner.id, document_id=document.id)
    assert redaction_error.value.code == "redaction_failed"

    if mode is TemplateMode.structured:
        original_snapshot = dict(document.generation_snapshot_json)
        document.generation_snapshot_json = {
            key: value for key, value in original_snapshot.items()
            if key != "submitted_template_config"
        }
        db_session.commit()
        monkeypatch.setattr(preparation, "redact_transient_text", redact)
        with pytest.raises(AppError) as config_error:
            prepare_mdt_generation_messages(db_session, actor_user_id=owner.id, document_id=document.id)
        assert config_error.value.code == "business_rule_violation"
        document.generation_snapshot_json = original_snapshot
        db_session.commit()

    def drift_attempt_during_redaction(_redaction_db, _text, *, team_id, start_index):
        bind = _session_factory(db_session)
        with Session(bind) as external:
            attempt_row = external.scalar(select(preparation.ProviderAttempt).where(
                preparation.ProviderAttempt.generated_document_id == document.id,
            ))
            attempt_row.provider_model = "different-synthetic-model"
            external.commit()
        return {
            "redacted_text": "[PHI-1] attended.",
            "phi_index": [{"index": 1, "type": "PERSON", "value": "Synthetic Person", "placeholder": "[PHI-1]"}],
        }

    monkeypatch.setattr(preparation, "redact_transient_text", drift_attempt_during_redaction)
    with pytest.raises(AppError) as claim_drift:
        prepare_mdt_generation_messages(db_session, actor_user_id=owner.id, document_id=document.id)
    assert claim_drift.value.code == "mdt_generation_claim_changed"
    db_session.expire_all()
    attempt_row = db_session.scalar(select(preparation.ProviderAttempt).where(
        preparation.ProviderAttempt.generated_document_id == document.id,
    ))
    attempt_row.provider_model = document.model_used
    db_session.commit()

    # Queued snapshots stay usable after the host changes the live assignment
    # and closes the meeting. The worker must use the frozen patient source.
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=0, end=len(assigned_text), new_label=None, expected_revision=1,
    )
    meeting = db_session.get(MDTMeeting, room["meeting_id"])
    meeting.status = "closed"
    meeting.closed_at = utcnow()
    transcript_before = db_session.get(Transcript, room["transcript_id"]).title
    db_session.commit()

    owner.generation_trace_enabled = True
    db_session.commit()
    provider_calls = []
    provider_outputs = []
    outbound_requests = []

    def mock_provider(**kwargs):
        provider_calls.append(True)
        outbound_requests.append(str(kwargs["request_body"]))
        output = provider_outputs.pop(0) if provider_outputs else None
        if output is None:
            if mode is TemplateMode.structured:
                output = '{"title":"[PHI-1] consultation","content":{"problem":"[PHI-1] attended."}}'
            else:
                output = '{"title":"[PHI-1] consultation","content":"[PHI-1] attended."}'
        return output, {"input_tokens": 12, "output_tokens": 6, "total_tokens": 18}

    monkeypatch.setattr("app.services.templates._resolve_generation_credential", lambda _config: "synthetic-key")
    monkeypatch.setattr("app.services.templates._invoke_frozen_llm", mock_provider)
    monkeypatch.setattr(
        "app.services.templates._run_hallucination_check",
        lambda _db, **kwargs: (
            kwargs["title"], kwargs["sections"], HallucinationCheckStatus.skipped_not_configured, None,
        ),
    )
    monkeypatch.setattr(preparation, "redact_transient_text", redact)
    from app.services.templates import generated_document_text, process_generated_document

    completed = process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    assert completed.title == "MDT patient draft"
    assert db_session.get(Transcript, room["transcript_id"]).title == transcript_before
    assert "Synthetic Person attended." in generated_document_text(
        db_session, document=completed, field="edited_output_text_encrypted",
    )
    assert "[PHI-1] attended." in outbound_requests[0]
    assert "Synthetic Person" not in outbound_requests[0]
    assert patient_name not in outbound_requests[0]
    assert completed.llm_request_payload_json_encrypted is None
    assert completed.redaction_run_id is None
    assert completed.hallucination_check_debug_json_encrypted is None
    assert provider_calls == [True]
    assert db_session.scalar(select(RedactionRun.id).where(
        RedactionRun.transcript_id == room["transcript_id"],
    )) is None
    assert db_session.scalar(select(GenerationTraceEvent.id).where(
        GenerationTraceEvent.transcript_id == room["transcript_id"],
    )) is None

    def delete_payload_during_redaction(_redaction_db, _text, *, team_id, start_index):
        bind = _session_factory(db_session)
        with Session(bind) as external:
            payload = external.scalar(
                select(MDTPatientSnapshotPayload)
                .join(MDTPatientSnapshotSegment,
                      MDTPatientSnapshotSegment.id == MDTPatientSnapshotPayload.segment_id)
                .where(MDTPatientSnapshotSegment.snapshot_id == second_snapshot_id)
            )
            external.delete(payload)
            external.commit()
        return {
            "redacted_text": "[PHI-1] attended.",
            "phi_index": [{"index": 1, "type": "PERSON", "value": "Synthetic Person", "placeholder": "[PHI-1]"}],
        }

    monkeypatch.setattr(preparation, "redact_transient_text", delete_payload_during_redaction)
    with pytest.raises(AppError) as source_race:
        process_generated_document(db_session, document_id=second_document.id)
    assert source_race.value.code == "mdt_snapshot_source_incomplete"
    db_session.expire_all()
    second_document = db_session.get(type(second_document), second_document.id)
    assert second_document.status is GeneratedDocumentStatus.failed
    assert provider_calls == [True]

    provider_outputs.extend([
        "Malformed response echoes Synthetic Person",
        (
            '{"title":"[PHI-1] consultation","content":{"problem":"[PHI-1] attended."}}'
            if mode is TemplateMode.structured
            else '{"title":"[PHI-1] consultation","content":"[PHI-1] attended."}'
        ),
    ])
    monkeypatch.setattr(preparation, "redact_transient_text", redact)
    retried = process_generated_document(db_session, document_id=third_document.id)
    assert retried.status is GeneratedDocumentStatus.ready
    assert retried.failed_provider_output_redacted_encrypted is None
    assert provider_calls == [True, True, True]
    assert len(outbound_requests) == 3
    assert outbound_requests[1] == outbound_requests[2]
    assert "[PHI-1] attended." in outbound_requests[2]
    assert "Synthetic Person" not in outbound_requests[2]
    assert patient_name not in outbound_requests[2]
    retry_attempts = list(db_session.scalars(select(ProviderAttempt).where(
        ProviderAttempt.generated_document_id == third_document.id,
        ProviderAttempt.attempt_kind == AttemptKind.llm_generation,
    ).order_by(ProviderAttempt.attempt_number)))
    assert [(item.attempt_number, item.status) for item in retry_attempts] == [
        (1, AttemptStatus.settled),
        (2, AttemptStatus.settled),
    ]
    assert [item.settled_units for item in retry_attempts] == [18, 18]
