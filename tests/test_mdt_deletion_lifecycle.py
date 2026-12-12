"""The real deletion transaction preserves drafts and fences exact sources."""
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptOutcome, AttemptStatus, GeneratedDocumentStatus, PromptTemplateVersion,
    ProviderAttempt, TaskDispatchKind, TaskDispatchOutbox, TaskDispatchState, User,
    Transcript, TranscriptAudioCleanupJob,
)
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_capture import MDTSource, MDTSourceRosterEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_deletion import MDTContributionAudioCleanupLink, MDTContributionDeletion
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import (
    MDTPatientSnapshotPayload, MDTPatientSnapshotSegment, MDTPatientSourceSnapshot,
)
from app.services import templates
from app.services.content_crypto import encrypt_text_for_existing_owner
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_contribution_deletion import delete_mdt_contribution
from app.services.mdt_draft_review import read_ready_mdt_patient_draft
from app.services.mdt_generation import queue_mdt_patient_draft
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_snapshots import read_mdt_patient_source_snapshot
from app.services.mdt_results import read_mdt_transcription_result
from app.services.transcripts import queue_transcript_audio_cleanup
from tests.test_mdt_access import _admit_guest
from tests.test_mdt_deletion_generation import deletion_draft, _engine


def _scope(db, document, room):
    owner = db.get(User, document.owner_user_id)
    snapshot = db.get(MDTPatientSourceSnapshot, document.mdt_patient_source_snapshot_id)
    segment = db.scalar(select(MDTPatientSnapshotSegment).where(
        MDTPatientSnapshotSegment.snapshot_id == snapshot.id,
    ))
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    return owner, snapshot.patient_id, segment.result_id, control.controller_epoch


@pytest.mark.real_db_connections
def test_deletion_cancels_only_affected_queued_work_and_keeps_completed_draft(
    db_session, deletion_draft, monkeypatch,
):
    document, room, _ = deletion_draft
    owner, patient_a, result_id, epoch = _scope(db_session, document, room)
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    template_id = db_session.get(PromptTemplateVersion, document.template_version_id).template_id
    monkeypatch.setattr(templates, "_invoke_frozen_llm", lambda **_kw: (
        '{"title":"Draft","content":"[PHI-1] attended."}', {"total_tokens": 10},
    ))
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    saved_text = templates.generated_document_text(
        db_session, document=completed, field="original_output_text_encrypted",
    )
    patient_b = add_mdt_patient(
        db_session, owner, transcript_id=scope["transcript_id"], patient_name="Synthetic second patient",
    )["id"]
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, **scope, result_id=result_id,
        controller_epoch=epoch, expected_revision=1, start=17, end=26, new_label=patient_b,
    )
    queued_a = queue_mdt_patient_draft(
        db_session, owner, **scope, patient_id=patient_a,
        controller_epoch=epoch, template_id=template_id,
    )
    queued_b = queue_mdt_patient_draft(
        db_session, owner, **scope, patient_id=patient_b,
        controller_epoch=epoch, template_id=template_id,
    )
    db_session.commit()
    revision_b = db_session.get(MDTPatientAgendaEntry, patient_b).source_change_revision

    deleted = delete_mdt_contribution(
        db_session, actor_user_id=owner.id, **scope, controller_epoch=epoch,
        request_id=uuid4(), selections=[{
            "result_id": result_id, "expected_revision": 2, "ranges": [(0, 9)],
        }],
    )
    assert deleted["warning_count"] == 2
    db_session.commit()
    db_session.refresh(queued_a)
    db_session.refresh(queued_b)
    assert queued_a.status is GeneratedDocumentStatus.failed
    assert queued_b.status is GeneratedDocumentStatus.queued
    for queued, expected in ((queued_a, AttemptStatus.cancelled), (queued_b, AttemptStatus.reserved)):
        attempt = db_session.scalar(select(ProviderAttempt).where(
            ProviderAttempt.generated_document_id == queued.id,
        ))
        assert attempt.status is expected
    dispatch_a = db_session.scalar(select(TaskDispatchOutbox).where(
        TaskDispatchOutbox.dispatch_kind == TaskDispatchKind.generation,
        TaskDispatchOutbox.source_id == queued_a.id,
    ))
    assert dispatch_a.state is TaskDispatchState.cancelled
    assert db_session.get(MDTPatientAgendaEntry, patient_b).source_change_revision == revision_b

    affected_snapshots = [completed.mdt_patient_source_snapshot_id, queued_a.mdt_patient_source_snapshot_id]
    assert db_session.scalar(select(MDTPatientSnapshotPayload.segment_id).join(
        MDTPatientSnapshotSegment, MDTPatientSnapshotSegment.id == MDTPatientSnapshotPayload.segment_id,
    ).where(MDTPatientSnapshotSegment.snapshot_id.in_(affected_snapshots))) is None
    for snapshot_id in affected_snapshots:
        with pytest.raises(AppError) as erased:
            read_mdt_patient_source_snapshot(
                db_session, actor_user_id=owner.id, **scope, snapshot_id=snapshot_id,
            )
        assert erased.value.code == "mdt_snapshot_source_deleted"
    assert read_mdt_patient_source_snapshot(
        db_session, actor_user_id=owner.id, **scope,
        snapshot_id=queued_b.mdt_patient_source_snapshot_id,
    )["text"] == "attended."
    visible = read_ready_mdt_patient_draft(
        db_session, owner=owner, **scope, patient_id=patient_a, draft_id=completed.id,
    )
    assert visible["text"] == saved_text
    assert visible["contribution_deleted"] is True


@pytest.mark.real_db_connections
@pytest.mark.parametrize("known_shared", [False, True])
def test_participant_removal_deletes_only_explicitly_selected_or_asserted_exclusive_speech(
    db_session, deletion_draft, known_shared,
):
    document, room, _ = deletion_draft
    owner, _patient_id, result_id, epoch = _scope(db_session, document, room)
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    waiting, _grant = _admit_guest(
        db_session, owner, room, display_name="Synthetic microphone owner",
        browser="synthetic-deletion-shared-browser",
    )
    result = db_session.get(MDTTranscriptionResult, result_id)
    source = db_session.get(MDTSource, result.source_id)
    source.source_kind = "participant"
    source.owner_waiting_entry_id = waiting.waiting_entry_id
    if known_shared:
        member_id = uuid4()
        db_session.add(MDTSourceRosterEntry(
            id=member_id, source_id=source.id, meeting_id=room["meeting_id"],
            waiting_entry_id=None, position=0,
            display_name_encrypted=encrypt_text_for_existing_owner(
                db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
                field="display_name_encrypted", record_id=member_id,
                plaintext="Synthetic additional declared speaker",
            ),
        ))
    db_session.commit()
    args = dict(
        actor_user_id=owner.id, **scope, controller_epoch=epoch,
        request_id=uuid4(), remove_waiting_entry_id=waiting.waiting_entry_id,
    )
    if known_shared:
        with pytest.raises(AppError) as denied:
            delete_mdt_contribution(db_session, **args, selections=[], delete_exclusive_source=True)
        assert denied.value.code == "mdt_deletion_source_not_exclusive"
        db_session.rollback()
        assert db_session.get(MDTWaitingEntry, waiting.waiting_entry_id).status == "approved"
        assert read_mdt_transcription_result(
            db_session, actor_user_id=owner.id, **scope, result_id=result_id,
        )["text"] == "Synthetic Person attended."
        deleted = delete_mdt_contribution(db_session, **args, selections=[{
            "result_id": result_id, "expected_revision": 1, "ranges": [(0, 9)],
        }])
    else:
        deleted = delete_mdt_contribution(db_session, **args, selections=[], delete_exclusive_source=True)
    assert deleted["warning_count"] == 1
    db_session.commit()
    assert db_session.get(MDTWaitingEntry, waiting.waiting_entry_id).status == "revoked"
    assert read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, **scope, result_id=result_id,
    )["text"] == (" Person attended." if known_shared else "")


@pytest.mark.real_db_connections
def test_root_cascade_removes_cleanup_receipt_links_but_preserves_external_cleanup(
    db_session, deletion_draft,
):
    _document, room, _ = deletion_draft
    operation = MDTContributionDeletion(
        id=uuid4(), transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="a" * 64,
    )
    db_session.add(operation)
    cleanup_id = queue_transcript_audio_cleanup(
        db_session, secret_refs=[f"synthetic-cleanup-only/{uuid4()}"],
    )[0]
    db_session.flush()
    db_session.add(MDTContributionAudioCleanupLink(operation_id=operation.id, cleanup_job_id=cleanup_id))
    operation_id = operation.id
    db_session.commit()
    # Match the root lifecycle's ORM cascade for ordinary ingestion jobs and
    # generated documents before the database cascades its MDT descendants.
    db_session.delete(db_session.get(Transcript, room["transcript_id"]))
    db_session.commit()
    assert db_session.scalar(select(MDTContributionDeletion.id).where(
        MDTContributionDeletion.id == operation_id,
    )) is None
    assert db_session.scalar(select(MDTContributionAudioCleanupLink.operation_id).where(
        MDTContributionAudioCleanupLink.operation_id == operation_id,
    )) is None
    assert db_session.get(TranscriptAudioCleanupJob, cleanup_id) is not None


@pytest.mark.real_db_connections
@pytest.mark.parametrize("invalid_source", ["plaintext", "failed_attempt"])
def test_deletion_reuses_normal_result_validation_before_decrypting(
    db_session, deletion_draft, monkeypatch, invalid_source,
):
    document, room, _ = deletion_draft
    owner, _patient_id, result_id, epoch = _scope(db_session, document, room)
    result = db_session.get(MDTTranscriptionResult, result_id)
    if invalid_source == "plaintext":
        result.transcript_text_encrypted = "Synthetic invalid plaintext storage"
    else:
        attempt = db_session.scalar(select(ProviderAttempt).where(
            ProviderAttempt.transcript_ingestion_job_id == result.ingestion_job_id,
        ))
        attempt.outcome = AttemptOutcome.failed
    db_session.commit()
    monkeypatch.setattr("app.services.mdt_contribution_deletion.decrypt_text_for_owner", lambda *_a, **_k:
                        pytest.fail("invalid source was decrypted by the deletion path"))
    request_id = uuid4()
    with pytest.raises(AppError) as denied:
        delete_mdt_contribution(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch, request_id=request_id,
            selections=[{"result_id": result_id, "expected_revision": 1, "ranges": [(0, 9)]}],
        )
    assert denied.value.code == (
        "mdt_content_encryption_invalid" if invalid_source == "plaintext" else "mdt_result_unavailable"
    )
    assert db_session.scalar(select(MDTContributionDeletion.id).where(
        MDTContributionDeletion.request_id == request_id,
    )) is None


@pytest.mark.real_db_connections
def test_real_deletion_during_admitted_provider_call_allows_only_its_response(
    db_session, deletion_draft, monkeypatch,
):
    document, room, _ = deletion_draft
    owner, patient_id, result_id, epoch = _scope(db_session, document, room)
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    calls = []

    def provider(**_kwargs):
        calls.append(True)
        with Session(_engine(db_session)) as deleting:
            result = delete_mdt_contribution(
                deleting, actor_user_id=owner.id, **scope, controller_epoch=epoch,
                request_id=uuid4(), selections=[{
                    "result_id": result_id, "expected_revision": 1, "ranges": [(0, 9)],
                }],
            )
            assert result["warning_count"] == 1
            deleting.commit()
        return '{"title":"Draft","content":"[PHI-1] attended."}', {"total_tokens": 10}

    monkeypatch.setattr(templates, "_invoke_frozen_llm", provider)
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    assert calls == [True]
    visible = read_ready_mdt_patient_draft(
        db_session, owner=owner, **scope, patient_id=patient_id, draft_id=completed.id,
    )
    assert visible["text"] == "Synthetic Person attended."
    assert visible["contribution_deleted"] is True


@pytest.mark.real_db_connections
def test_deletion_preserves_admitted_preflight_backup_after_primary_cancellation(
    db_session, deletion_draft, make_llm_config, monkeypatch,
):
    from app.models import TeamLlmBackupSelection
    from app.services.llm_backup import freeze_backup_selection

    document, room, _ = deletion_draft
    owner, patient_id, result_id, epoch = _scope(db_session, document, room)
    primary_config_id = document.llm_config_id
    backup = make_llm_config(
        team=owner.team, has_secret=False, label="Synthetic preflight backup",
        model_name="synthetic-backup-model", available_models_json=["synthetic-backup-model"],
    )
    db_session.add(TeamLlmBackupSelection(
        team_id=owner.team_id, llm_config_id=backup.id, model_name="synthetic-backup-model",
    ))
    db_session.flush()
    freeze_backup_selection(db_session, source=document, owner_user_id=owner.id, team_id=owner.team_id)
    db_session.commit()
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    calls = []

    def credential(config):
        if config.id == primary_config_id:
            raise AppError(401, "llm_invalid_credential", "Synthetic primary credential failure")
        return "synthetic-backup-key"

    def provider(**kwargs):
        calls.append(kwargs["config"].id)
        assert calls == [backup.id]
        with Session(_engine(db_session)) as deleting:
            primary = templates._main_generation_attempt(deleting, document_id=document.id)
            child = deleting.scalar(select(ProviderAttempt).where(
                ProviderAttempt.backup_of_attempt_id == primary.id,
            ))
            assert primary.status is AttemptStatus.cancelled
            assert child.status is AttemptStatus.submitted
            deleted = delete_mdt_contribution(
                deleting, actor_user_id=owner.id, **scope, controller_epoch=epoch,
                request_id=uuid4(), selections=[{
                    "result_id": result_id, "expected_revision": 1, "ranges": [(0, 9)],
                }],
            )
            assert deleted["warning_count"] == 1
            deleting.commit()
            saved = deleting.get(type(document), document.id)
            assert saved.status is GeneratedDocumentStatus.processing
            deleting.refresh(child)
            assert child.status is AttemptStatus.submitted
        return '{"title":"Draft","content":"[PHI-1] attended."}', {"total_tokens": 10}

    monkeypatch.setattr(templates, "_resolve_generation_credential", credential)
    monkeypatch.setattr(templates, "_invoke_frozen_llm", provider)
    completed = templates.process_generated_document(db_session, document_id=document.id)
    assert completed.status is GeneratedDocumentStatus.ready
    assert calls == [backup.id]
    visible = read_ready_mdt_patient_draft(
        db_session, owner=owner, **scope, patient_id=patient_id, draft_id=completed.id,
    )
    assert visible["text"] == "Synthetic Person attended."
    assert visible["contribution_deleted"] is True
