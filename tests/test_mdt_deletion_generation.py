"""Deletion fences provider admission, while admitted drafts can finish."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptOutcome, AttemptStatus,
    GeneratedDocumentStatus, HallucinationCheckStatus, ProviderAttempt,
    TeamLlmConfig, TeamRole, TemplateMode, TemplateScope, Transcript, utcnow,
)
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionSnapshotWarning
from app.models_mdt_snapshots import MDTPatientSnapshotPayload, MDTPatientSnapshotSegment
from app.services import templates
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_generation import queue_mdt_patient_draft
from app.services.mdt_generation_fences import (
    mdt_generation_execution_budget, mdt_generation_submission_allowed,
)
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


@pytest.fixture
def deletion_draft(db_session, make_team, make_user, make_llm_config,
                   make_llm_selection, make_template, monkeypatch, request):
    mode = getattr(request, "param", TemplateMode.freeform)
    team = make_team(name=f"Synthetic deletion generation {uuid4()}")
    admin = make_user(email=f"deletion-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(email=f"deletion-owner-{uuid4()}@example.com", team=team, team_role=TeamRole.user)
    config = make_llm_config(team=team, actor=admin, has_secret=False,
                             available_models_json=["synthetic-writing-model"])
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    kwargs = {"config_json": {"profile": "emis", "sections": [{
        "section_key": "problem", "instruction": "Summarise the supported problem.", "section_order": 0,
    }]}} if mode is TemplateMode.structured else {}
    template = make_template(scope=TemplateScope.user, owner=owner, actor=owner,
                             name="Synthetic draft", prompt_text="Use the saved patient source.",
                             mode=mode, **kwargs)
    room, source, receipt, job, audio_attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic Person attended."),
    )
    settle_provider_attempt_audio(db_session, attempt_id=audio_attempt.id,
                                  measured_audio_seconds=audio_attempt.measured_audio_seconds,
                                  outcome=AttemptOutcome.succeeded)
    db_session.commit()
    patient_id = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                  patient_name="Synthetic agenda identity")["id"]
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id,
                                    transcript_id=room["transcript_id"], meeting_id=room["meeting_id"])["controller_epoch"]
    reassign_mdt_text_range(db_session, actor_user_id=owner.id,
                            transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
                            result_id=result.id, controller_epoch=epoch, start=0, end=26,
                            new_label=patient_id, expected_revision=0)
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", lambda _task: None)
    document = queue_mdt_patient_draft(db_session, owner, transcript_id=room["transcript_id"],
                                      meeting_id=room["meeting_id"], patient_id=patient_id,
                                      controller_epoch=epoch, template_id=template.id)
    db_session.commit()
    monkeypatch.setattr(templates, "_resolve_generation_credential", lambda _config: "synthetic-key")
    from app.services.redaction import reidentify_text
    monkeypatch.setattr(templates, "reidentify_text", reidentify_text)
    monkeypatch.setattr("app.services.mdt_generation_preparation.redact_transient_text", lambda *_a, **_k: {
        "redacted_text": "[PHI-1] attended.", "phi_index": [{"index": 1, "type": "PERSON",
            "value": "Synthetic Person", "placeholder": "[PHI-1]"}],
    })
    return document, room, mode


def _erase_private_snapshot(db, document, room):
    # Simulate the atomic deletion service's generation-facing contract under
    # its canonical locks. The source codec has separate integration tests.
    assert mdt_generation_submission_allowed(db, document=document)
    operation = MDTContributionDeletion(id=uuid4(), transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], request_id=uuid4(), selection_digest="a" * 64)
    db.add(operation)
    db.flush()
    db.add(MDTContributionSnapshotWarning(operation_id=operation.id,
        snapshot_id=document.mdt_patient_source_snapshot_id,
        transcript_id=room["transcript_id"], meeting_id=room["meeting_id"]))
    db.execute(delete(MDTPatientSnapshotPayload).where(MDTPatientSnapshotPayload.segment_id.in_(
        select(MDTPatientSnapshotSegment.id).where(
            MDTPatientSnapshotSegment.snapshot_id == document.mdt_patient_source_snapshot_id))))
    db.commit()


def _engine(db):
    bind = db.get_bind()
    return bind.engine if hasattr(bind, "engine") else bind


@pytest.mark.real_db_connections
@pytest.mark.parametrize("deletion_draft", [TemplateMode.freeform, TemplateMode.structured], indirect=True)
def test_admitted_response_survives_committed_erasure_without_another_call(db_session, deletion_draft, monkeypatch):
    document, room, mode = deletion_draft
    calls = []

    def provider(**kwargs):
        calls.append(kwargs["request_body"])
        with Session(_engine(db_session)) as deleting:
            _erase_private_snapshot(deleting, document, room)
        if mode is TemplateMode.structured:
            return '{"title":"Draft","content":{"problem":"[PHI-1] attended."}}', {"total_tokens": 10}
        return '{"title":"Draft","content":"[PHI-1] attended."}', {"total_tokens": 10}

    monkeypatch.setattr(templates, "_invoke_frozen_llm", provider)
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    assert len(calls) == 1
    assert "Synthetic Person attended." in templates.generated_document_text(
        db_session, document=completed, field="edited_output_text_encrypted")
    if mode is TemplateMode.structured:
        assert completed.hallucination_check_status is HallucinationCheckStatus.not_applicable
    assert completed.llm_request_payload_json_encrypted is None
    assert completed.hallucination_check_debug_json_encrypted is None
    assert completed.failed_provider_output_redacted_encrypted is None
    assert db_session.scalar(select(MDTPatientSnapshotPayload.segment_id).join(
        MDTPatientSnapshotSegment, MDTPatientSnapshotSegment.id == MDTPatientSnapshotPayload.segment_id,
    ).where(MDTPatientSnapshotSegment.snapshot_id == document.mdt_patient_source_snapshot_id)) is None


@pytest.mark.real_db_connections
def test_erasure_before_claim_cancels_unsubmitted_generation(db_session, deletion_draft, monkeypatch):
    document, room, _ = deletion_draft
    _erase_private_snapshot(db_session, document, room)
    monkeypatch.setattr(templates, "_invoke_frozen_llm", lambda **_kw: pytest.fail("erased input submitted"))
    with pytest.raises(AppError):
        templates.process_generated_document(db_session, document_id=document.id)
    db_session.refresh(document)
    assert document.status is GeneratedDocumentStatus.failed
    attempt = templates._main_generation_attempt(db_session, document_id=document.id)
    assert attempt.status is AttemptStatus.cancelled


@pytest.mark.real_db_connections
def test_invalid_admitted_response_after_erasure_never_retries(db_session, deletion_draft, monkeypatch):
    document, room, _ = deletion_draft
    calls = []

    def provider(**_kwargs):
        calls.append(True)
        with Session(_engine(db_session)) as deleting:
            _erase_private_snapshot(deleting, document, room)
        return "Synthetic malformed JSON", {"total_tokens": 10}

    monkeypatch.setattr(templates, "_invoke_frozen_llm", provider)
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.failed
    assert calls == [True]
    assert completed.failed_provider_output_redacted_encrypted is None
    attempts = db_session.scalars(select(ProviderAttempt).where(
        ProviderAttempt.generated_document_id == document.id)).all()
    assert len(attempts) == 1 and attempts[0].status is AttemptStatus.settled


@pytest.mark.real_db_connections
@pytest.mark.parametrize("deletion_draft", [TemplateMode.structured], indirect=True)
@pytest.mark.parametrize("checker_output", ['{"status":"unchanged","edits":[]}', 'Synthetic invalid checker JSON'])
def test_admitted_checker_can_finish_but_cannot_retry_after_erasure(
    db_session, deletion_draft, monkeypatch, checker_output,
):
    from app.services.llm_checker_selection import FrozenCheckerSelection

    document, room, _ = deletion_draft
    config = db_session.get(TeamLlmConfig, document.llm_config_id)
    monkeypatch.setattr(templates, "read_hallucination_check_selection", lambda *_a, **_k:
        FrozenCheckerSelection("configured", config, "synthetic-writing-model"))
    calls = []

    def provider(**_kwargs):
        calls.append(True)
        if len(calls) == 1:
            return '{"title":"Draft","content":{"problem":"[PHI-1] attended."}}', {"total_tokens": 10}
        assert len(calls) == 2, "checker retry or backup submitted after erasure"
        with Session(_engine(db_session)) as deleting:
            _erase_private_snapshot(deleting, document, room)
        return checker_output, {"total_tokens": 10}

    monkeypatch.setattr(templates, "_invoke_frozen_llm", provider)
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    assert calls == [True, True]
    expected = (HallucinationCheckStatus.checked_unchanged if checker_output.startswith("{")
                else HallucinationCheckStatus.not_applicable)
    assert completed.hallucination_check_status is expected


@pytest.mark.real_db_connections
def test_admission_retains_root_lock_until_commit(db_session, deletion_draft):
    document, _, _ = deletion_draft
    assert mdt_generation_submission_allowed(db_session, document=document)
    with Session(_engine(db_session)) as competing:
        with pytest.raises(OperationalError) as blocked:
            competing.scalar(select(Transcript.id).where(
                Transcript.id == document.transcript_id).with_for_update(nowait=True))
        assert getattr(blocked.value.orig, "pgcode", None) == "55P03" or getattr(blocked.value.orig, "sqlstate", None) == "55P03"
    db_session.rollback()


@pytest.mark.real_db_connections
def test_all_additional_call_paths_reject_committed_warning(db_session, deletion_draft, monkeypatch):
    document, room, _ = deletion_draft
    _erase_private_snapshot(db_session, document, room)
    before = db_session.scalar(select(func.count(ProviderAttempt.id)))
    monkeypatch.setattr(templates, "_invoke_frozen_llm", lambda **_kw: pytest.fail("new provider call after erasure"))
    error = AppError(502, "llm_generation_invalid_json", "Synthetic invalid output")
    primary = SimpleNamespace(id=uuid4(), backup_of_attempt_id=None, attempt_number=1,
                               status=AttemptStatus.submitted)
    backup = SimpleNamespace(id=uuid4(), backup_of_attempt_id=uuid4(), repair_of_attempt_id=None,
                              status=AttemptStatus.submitted)
    shared = dict(db=db_session, document=document, config=None, adapter_kind=None,
                  base_url="", provider_config={}, credential=None, request_body={})
    assert templates._retry_generated_note_after_invalid_json(**shared, primary_attempt=primary,
        primary_error=error, primary_usage=None) is None
    assert templates._repair_backup_generated_note(**shared, backup_attempt=backup, error=error,
        usage=None, malformed="{", response_json_schema={}) is None
    assert templates._try_backup_generated_document(db_session, document=document,
        primary_config=None, primary_request={}, primary_attempt_id=primary.id, primary_exc=error) is None
    assert templates._try_backup_hallucination_check(db_session, document=document,
        primary_config=None, primary_model="synthetic", primary_attempt=primary,
        request_body={}, primary_exc=error, primary_usage=None, log_context=None,
        edit_cap=1, overall_deadline=utcnow() + timedelta(seconds=30)) is None
    result = templates._run_hallucination_check(db_session, document=document,
        transcript_text="", working_note_text="", dictation_text="", title="Draft",
        sections=[], note_generation_options={})
    assert result == ("Draft", [], HallucinationCheckStatus.not_applicable, None)
    assert db_session.scalar(select(func.count(ProviderAttempt.id))) == before


@pytest.mark.real_db_connections
def test_execution_budget_keeps_admitted_call_within_root_expiry(db_session, deletion_draft):
    document, room, _ = deletion_draft
    _erase_private_snapshot(db_session, document, room)
    root = db_session.get(Transcript, document.transcript_id)
    root.retention_expires_at = utcnow() + timedelta(seconds=2)
    db_session.flush()
    budget = mdt_generation_execution_budget(db_session, document=document, maximum_seconds=90)
    assert 0 < budget.remaining() <= 2
    # Erasure blocks another admission, not execution of an admitted call.
    assert not mdt_generation_submission_allowed(db_session, document=document)


@pytest.mark.real_db_connections
@pytest.mark.parametrize("delete_during_first_call", [True, False])
def test_http_transport_retries_have_a_separate_deletion_admission(
    db_session, deletion_draft, monkeypatch, delete_during_first_call,
):
    from app.models import GeneratedDocument
    from app.services.llm_execution import bounded_request

    document, room, _ = deletion_draft
    calls = []
    monkeypatch.setattr("app.services.llm_execution.time.sleep", lambda _seconds: None)

    def transport(_budget):
        calls.append(True)
        if len(calls) == 1:
            if delete_during_first_call:
                with Session(_engine(db_session)) as deleting:
                    _erase_private_snapshot(deleting, document, room)
            raise AppError(502, "llm_provider_failed", "Synthetic temporary capacity", {
                "provider_http_status": 429, "temporary_capacity": True,
            })
        assert len(calls) == 2
        with Session(_engine(db_session)) as deleting:
            saved = deleting.get(GeneratedDocument, document.id)
            admission = saved.generation_snapshot_json["mdt_transport_admission"]
            assert admission["request_ordinal"] == 2
            assert set(admission) == {"attempt_id", "request_ordinal", "admitted_at", "deadline_at"}
            _erase_private_snapshot(deleting, saved, room)
        return '{"title":"Draft","content":"[PHI-1] attended."}', {"total_tokens": 10}

    monkeypatch.setattr(templates, "_invoke_frozen_llm", lambda **_kw: bounded_request(transport))
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert len(calls) == (1 if delete_during_first_call else 2)
    assert completed.status is (
        GeneratedDocumentStatus.failed if delete_during_first_call else GeneratedDocumentStatus.ready
    )
    if not delete_during_first_call:
        assert "Synthetic Person attended." in templates.generated_document_text(
            db_session, document=completed, field="edited_output_text_encrypted",
        )
