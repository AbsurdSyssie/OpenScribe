"""Atomic host-owned MDT contribution erasure and receipt fences."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Sequence
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptKind, AttemptStatus, GeneratedDocument, GeneratedDocumentStatus,
    ProviderAttempt, TaskDispatchOutbox, Transcript,
    TranscriptAudioCleanupJob, TranscriptIngestionJob, TranscriptIngestionJobStatus,
    TaskDispatchKind, TaskDispatchSourceKind, TaskDispatchState, User, utcnow,
)
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_assignments import MDTResultAssignmentRevision
from app.models_mdt_capture import MDTAudioReceipt, MDTSource, MDTSourceRosterEntry
from app.models_mdt_deletion import (
    MDTContributionAudioCleanupLink, MDTContributionDeletion, MDTContributionErasedAudioRange,
    MDTContributionErasedRange, MDTContributionSnapshotWarning,
)
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import (
    MDTPatientSnapshotPayload, MDTPatientSnapshotSegment,
    MDTPatientSourceSnapshot,
)
from app.services.content_crypto import (
    decrypt_json_for_owner, decrypt_text_for_owner,
    encrypt_json_for_existing_owner, encrypt_text_for_existing_owner,
)
from app.services.mdt_assignments import (
    _decode as _decode_assignments,
    _encode as _encode_assignments,
    _initial_assignment_seed,
    _latest,
)
from app.services.mdt_contribution_erasure import erase_mdt_contribution
from app.services.mdt_contribution_provenance import affected_snapshot_ids_for_result_erasure
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_result_payloads import (
    InvalidMdtResultPayload, decode_result_payload, encode_erased_result,
)
from app.services.mdt_source_warnings import bump_mdt_patient_source_revisions
from app.services.mdt_rooms import _meeting_scope
from app.services.quotas import cancel_provider_attempt
from app.services.task_outbox import cancel_pending_task_dispatch
from app.services.transcripts import queue_transcript_audio_cleanup
from app.services.vault import transcript_ingestion_source_audio_ref
from app.services.transcripts import transcript_is_expired
from app.models_mdt_control import MDTControlState
from app.models import Team

MAX_DELETION_RESULTS = 50
MAX_DELETION_RANGES_PER_RESULT = 100
MAX_DELETION_RANGES_TOTAL = 1000
MAX_AUDIO_CONFIRMATION_PARTS = 100


@dataclass(frozen=True, slots=True)
class _Selection:
    result_id: UUID
    expected_revision: int
    ranges: tuple[tuple[int, int], ...]


def _fail(code: str, message: str, status: int = 409, details=None) -> AppError:
    return AppError(status, code, message, details)


def _normalize_ranges(value: object) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= MAX_DELETION_RANGES_PER_RESULT:
        raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
    rows: list[tuple[int, int]] = []
    for span in value:
        if (not isinstance(span, (list, tuple)) or len(span) != 2
                or type(span[0]) is not int or type(span[1]) is not int
                or span[0] < 0 or span[1] <= span[0] or span[1] > 8_388_608):
            raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
        rows.append((span[0], span[1]))
    rows.sort()
    merged: list[tuple[int, int]] = []
    for start, end in rows:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _normalize_selections(values: object) -> tuple[_Selection, ...]:
    if not isinstance(values, (list, tuple)) or len(values) > MAX_DELETION_RESULTS:
        raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
    normalized: list[_Selection] = []
    seen: set[UUID] = set()
    for item in values:
        if not isinstance(item, dict) or set(item) != {"result_id", "expected_revision", "ranges"}:
            raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
        result_id = item["result_id"]
        revision = item["expected_revision"]
        if not isinstance(result_id, UUID) or type(revision) is not int or revision < 0 or result_id in seen:
            raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
        ranges = _normalize_ranges(item["ranges"])
        if sum(len(row.ranges) for row in normalized) + len(ranges) > MAX_DELETION_RANGES_TOTAL:
            raise AppError(413, "mdt_deletion_selection_too_large", "Contribution selection is too large")
        seen.add(result_id)
        normalized.append(_Selection(result_id, revision, ranges))
    return tuple(sorted(normalized, key=lambda item: str(item.result_id)))


def _selection_digest(
    selections: Sequence[_Selection], *, remove_waiting_entry_id: UUID | None,
    delete_exclusive_source: bool, confirm_wider_audio: bool,
) -> str:
    payload = {
        "version": 1,
        "selections": [{"result_id": str(row.result_id), "expected_revision": row.expected_revision,
                        "ranges": [list(span) for span in row.ranges]} for row in selections],
        "remove_waiting_entry_id": str(remove_waiting_entry_id) if remove_waiting_entry_id else None,
        "delete_exclusive_source": delete_exclusive_source,
        "confirm_wider_audio": confirm_wider_audio,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _current_revision(db: Session, *, result_id: UUID) -> int:
    return int(db.scalar(select(func.max(MDTResultAssignmentRevision.revision)).where(
        MDTResultAssignmentRevision.result_id == result_id,
    )) or 0)


def _replay_result(db: Session, *, operation: MDTContributionDeletion) -> dict[str, object]:
    rows = db.execute(select(
        MDTContributionErasedRange.result_id,
        func.max(MDTContributionErasedRange.created_at),
    ).where(
        MDTContributionErasedRange.operation_id == operation.id,
    ).group_by(MDTContributionErasedRange.result_id).order_by(MDTContributionErasedRange.result_id)).all()
    revisions = [{"result_id": row.result_id, "revision": _current_revision(db, result_id=row.result_id)}
                 for row in rows]
    warning_count = int(db.scalar(select(func.count(MDTContributionSnapshotWarning.id)).where(
        MDTContributionSnapshotWarning.operation_id == operation.id,
    )) or 0)
    cleanup_pending = db.scalar(select(MDTContributionAudioCleanupLink.cleanup_job_id).where(
        MDTContributionAudioCleanupLink.operation_id == operation.id,
    ).limit(1)) is not None
    return {"operation_id": operation.id, "replayed": True,
            "result_revisions": revisions, "warning_count": warning_count,
            "cleanup_pending": cleanup_pending}


def receipt_has_contribution_erasure(db: Session, receipt_id: UUID) -> bool:
    """Return whether a receipt is durably fenced from reuse or publication."""
    return db.scalar(select(MDTContributionErasedAudioRange.id).where(
        MDTContributionErasedAudioRange.receipt_id == receipt_id,
    ).limit(1)) is not None


def _audio_confirmation_error(receipts: Sequence[MDTAudioReceipt], *, truncated: bool = False) -> AppError:
    affected = [{"receipt_id": str(row.id), "source_id": str(row.source_id),
                 "capture_epoch": row.capture_epoch, "sequence_no": row.sequence_no,
                 "sample_count": row.sample_count, "sample_rate": row.timeline_sample_rate}
                for row in receipts[:MAX_AUDIO_CONFIRMATION_PARTS]]
    details: dict[str, object] = {"affected_audio_parts": affected}
    if truncated:
        details["additional_part_count"] = max(0, len(receipts) - len(affected))
    return _fail(
        "mdt_deletion_audio_confirmation_required",
        "Deleting the selected speech also removes the wider retained audio parts shown",
        details=details,
    )


def _cancel_queued_generation(db: Session, *, snapshots: Sequence[MDTPatientSourceSnapshot]) -> None:
    if not snapshots:
        return
    snapshot_ids = [row.id for row in snapshots]
    documents = list(db.scalars(select(GeneratedDocument).where(
        GeneratedDocument.mdt_patient_source_snapshot_id.in_(snapshot_ids),
        GeneratedDocument.status.in_((GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing)),
    ).order_by(GeneratedDocument.id).with_for_update().execution_options(populate_existing=True)))
    if not documents:
        return
    from app.services.llm_backup import effective_provider_attempt
    from app.services.templates import _main_generation_attempt

    now = utcnow()
    for document in documents:
        # The first primary may be cancelled by preflight failover or settled
        # before a submitted retry/backup/repair. Follow the same authoritative
        # attempt chain as result publication so deletion preserves that call.
        primary = _main_generation_attempt(db, document_id=document.id, lock=True, refresh=True)
        attempt = effective_provider_attempt(db, primary=primary, lock=True) if primary is not None else None
        was_reserved = attempt is not None and attempt.status is AttemptStatus.reserved
        if was_reserved:
            cancel_provider_attempt(db, attempt_id=attempt.id, now=now)
        unsubmitted = attempt is None or attempt.status in {AttemptStatus.reserved, AttemptStatus.cancelled}
        if unsubmitted:
            _cancel_source_dispatch(
                db, source_id=document.id, dispatch_kind=TaskDispatchKind.generation,
                source_kind=TaskDispatchSourceKind.generated_document,
            )
            document.status = GeneratedDocumentStatus.failed
            document.error_code = "mdt_source_deleted"
            document.error_message = "Saved meeting source was removed before generation started."
            document.completed_at = now
            db.add(document)


def _cancel_source_dispatch(
    db: Session, *, source_id: UUID, dispatch_kind: TaskDispatchKind,
    source_kind: TaskDispatchSourceKind,
) -> None:
    """Cancel pending outbox rows by durable source identity, not celery task ID."""
    task_ids = list(db.scalars(select(TaskDispatchOutbox.task_id).where(
        TaskDispatchOutbox.dispatch_kind == dispatch_kind,
        TaskDispatchOutbox.source_kind == source_kind,
        TaskDispatchOutbox.source_id == source_id,
        TaskDispatchOutbox.state == TaskDispatchState.pending,
    ).order_by(TaskDispatchOutbox.task_id).with_for_update()))
    for task_id in task_ids:
        cancel_pending_task_dispatch(db, task_id=task_id)


def _lock_sources_receipts_jobs_attempts_results(
    db: Session, *, transcript_id: UUID, meeting_id: UUID,
    source_ids: Sequence[UUID], result_ids: Sequence[UUID], all_receipts: bool,
):
    sources = list(db.scalars(select(MDTSource).where(
        MDTSource.id.in_(source_ids), MDTSource.meeting_id == meeting_id,
    ).order_by(MDTSource.id).with_for_update().execution_options(populate_existing=True))) if source_ids else []
    if len(sources) != len(set(source_ids)):
        raise _fail("mdt_deletion_source_unavailable", "Capture source is unavailable", 404)
    if all_receipts:
        result_ids = list(db.scalars(select(MDTTranscriptionResult.id).where(
            MDTTranscriptionResult.source_id.in_(source_ids),
            MDTTranscriptionResult.transcript_id == transcript_id,
            MDTTranscriptionResult.meeting_id == meeting_id,
        ).order_by(MDTTranscriptionResult.id)))
        receipt_stmt = select(MDTAudioReceipt).where(
            MDTAudioReceipt.source_id.in_(source_ids), MDTAudioReceipt.meeting_id == meeting_id,
        )
    else:
        receipt_stmt = select(MDTAudioReceipt).where(
            MDTAudioReceipt.id.in_(select(MDTTranscriptionResult.receipt_id).where(
                MDTTranscriptionResult.id.in_(result_ids),
                MDTTranscriptionResult.transcript_id == transcript_id,
                MDTTranscriptionResult.meeting_id == meeting_id,
            )),
        )
    receipts = list(db.scalars(receipt_stmt.order_by(MDTAudioReceipt.id).with_for_update()
                               .execution_options(populate_existing=True)))
    jobs = list(db.scalars(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id.in_([row.ingestion_job_id for row in receipts if row.ingestion_job_id is not None]),
    ).order_by(TranscriptIngestionJob.id).with_for_update().execution_options(populate_existing=True))) if receipts else []
    attempts = list(db.scalars(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id.in_([row.id for row in jobs]),
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
        ProviderAttempt.correlation_id.in_([row.id for row in jobs]),
        ProviderAttempt.attempt_number.in_([row.active_attempt_number for row in jobs]),
    ).order_by(ProviderAttempt.id).with_for_update().execution_options(populate_existing=True))) if jobs else []
    results = list(db.scalars(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.id.in_(result_ids),
        MDTTranscriptionResult.transcript_id == transcript_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    ).order_by(MDTTranscriptionResult.id).with_for_update().execution_options(populate_existing=True))) if result_ids else []
    return sources, receipts, jobs, attempts, results, result_ids


def delete_mdt_contribution(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    controller_epoch: int,
    request_id: UUID,
    selections: Sequence[dict[str, object]],
    remove_waiting_entry_id: UUID | None = None,
    delete_exclusive_source: bool = False,
    confirm_wider_audio: bool = False,
    now=None,
) -> dict[str, object]:
    """Apply one idempotent host contribution deletion without committing.

    The caller owns commit/rollback. Every text edit, warning, source fence,
    quota/outbox transition, and durable audio cleanup enqueue shares that
    transaction.
    """
    if (not isinstance(actor_user_id, UUID) or not isinstance(transcript_id, UUID)
            or not isinstance(meeting_id, UUID) or type(controller_epoch) is not int
            or controller_epoch < 1 or not isinstance(request_id, UUID)
            or type(delete_exclusive_source) is not bool or type(confirm_wider_audio) is not bool
            or (remove_waiting_entry_id is not None and not isinstance(remove_waiting_entry_id, UUID))):
        raise AppError(422, "mdt_deletion_request_invalid", "Contribution deletion request is invalid")
    normalized = _normalize_selections(selections)
    if delete_exclusive_source:
        if remove_waiting_entry_id is None or normalized:
            raise AppError(422, "mdt_deletion_request_invalid", "Exclusive source deletion needs one participant and no selected ranges")
    elif not normalized:
        raise AppError(422, "mdt_deletion_request_invalid", "Select speech ranges to delete")

    identity = db.get(Transcript, transcript_id)
    owner = db.get(User, identity.owner_user_id) if identity is not None else None
    if owner is None:
        raise _fail("mdt_room_not_found", "Meeting was not found", 404)
    if owner.team_id is not None:
        db.scalar(select(Team.id).where(Team.id == owner.team_id).with_for_update(read=True, key_share=True))
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    current = now or utcnow()
    if (root.owner_user_id != actor_user_id or meeting.id != meeting_id
            or meeting.status != "open" or transcript_is_expired(root, now=current)):
        raise _fail("mdt_room_not_found", "Meeting was not found", 404)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None:
        raise _fail("mdt_capture_state_unknown", "Capture state is unavailable")
    from app.services.team_transfer import assert_owner_transfer_admission_open
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)

    digest = _selection_digest(
        normalized, remove_waiting_entry_id=remove_waiting_entry_id,
        delete_exclusive_source=delete_exclusive_source,
        confirm_wider_audio=confirm_wider_audio,
    )
    previous = db.scalar(select(MDTContributionDeletion).where(
        MDTContributionDeletion.meeting_id == meeting_id,
        MDTContributionDeletion.request_id == request_id,
    ).with_for_update().execution_options(populate_existing=True))
    if previous is not None:
        if previous.transcript_id != transcript_id or previous.selection_digest != digest:
            raise _fail("mdt_deletion_request_conflict", "Request ID was already used for another deletion")
        return _replay_result(db, operation=previous)

    source_id_for_target: UUID | None = None
    target_source: MDTSource | None = None
    if remove_waiting_entry_id is not None:
        candidate_ids = sorted(set(db.scalars(select(MDTSource.id).outerjoin(
            MDTSourceRosterEntry, (MDTSourceRosterEntry.source_id == MDTSource.id)
            & (MDTSourceRosterEntry.meeting_id == MDTSource.meeting_id),
        ).where(
            MDTSource.meeting_id == meeting_id,
            or_(MDTSource.owner_waiting_entry_id == remove_waiting_entry_id,
                MDTSourceRosterEntry.waiting_entry_id == remove_waiting_entry_id),
        ))), key=str)
        if len(candidate_ids) != 1:
            raise _fail("mdt_deletion_source_unavailable", "Participant source is unavailable", 404)
        source_id_for_target = candidate_ids[0]

    result_hints = []
    if normalized:
        result_hints = list(db.execute(select(
            MDTTranscriptionResult.id, MDTTranscriptionResult.source_id,
            MDTTranscriptionResult.receipt_id,
        ).where(
            MDTTranscriptionResult.id.in_([row.result_id for row in normalized]),
            MDTTranscriptionResult.transcript_id == transcript_id,
            MDTTranscriptionResult.meeting_id == meeting_id,
        )).all())
        if len(result_hints) != len(normalized):
            raise _fail("mdt_result_unavailable", "Transcription result is unavailable", 404)
    if delete_exclusive_source:
        if source_id_for_target is None:
            raise _fail("mdt_deletion_source_unavailable", "Participant source is unavailable", 404)
        source_id_list = [source_id_for_target]
        all_receipts = True
        result_ids = []
    else:
        source_ids = {row.source_id for row in result_hints}
        if source_id_for_target is not None:
            if source_ids != {source_id_for_target}:
                raise AppError(422, "mdt_deletion_source_mismatch", "Selected speech must belong to the participant source")
            source_ids.add(source_id_for_target)
        source_id_list = sorted(source_ids, key=str)
        all_receipts = False
        result_ids = [row.result_id for row in normalized]
    sources, receipts, jobs, attempts, result_rows, result_ids = _lock_sources_receipts_jobs_attempts_results(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_ids=source_id_list, result_ids=result_ids, all_receipts=all_receipts,
    )
    sources_by_id = {row.id: row for row in sources}
    if delete_exclusive_source:
        target_source = sources_by_id.get(source_id_for_target)
        if (target_source is None or target_source.source_kind != "participant"
                or target_source.owner_waiting_entry_id != remove_waiting_entry_id):
            raise _fail("mdt_deletion_source_not_exclusive", "Participant source cannot be deleted as an exclusive source", 409)
        roster = list(db.scalars(select(MDTSourceRosterEntry).where(
            MDTSourceRosterEntry.source_id == target_source.id,
            MDTSourceRosterEntry.meeting_id == meeting_id,
        ).order_by(MDTSourceRosterEntry.id).with_for_update().execution_options(populate_existing=True)))
        if any(row.waiting_entry_id != remove_waiting_entry_id for row in roster):
            raise _fail("mdt_deletion_source_not_exclusive", "Participant source has additional declared attendees", 409)
        result_ids = [row.id for row in result_rows]
    if remove_waiting_entry_id is not None:
        entry = db.scalar(select(MDTWaitingEntry).where(
            MDTWaitingEntry.id == remove_waiting_entry_id,
            MDTWaitingEntry.meeting_id == meeting_id,
        ).with_for_update().execution_options(populate_existing=True))
        if entry is None:
            raise _fail("mdt_participant_not_found", "Participant was not found", 404)

    jobs_by_id = {row.id: row for row in jobs}
    attempts_by_job = {row.transcript_ingestion_job_id: row for row in attempts}
    receipts_by_id = {row.id: row for row in receipts}
    result_by_id = {row.id: row for row in result_rows}
    for result_id in result_ids:
        result = result_by_id.get(result_id)
        if result is None:
            raise _fail("mdt_result_unavailable", "Transcription result is unavailable", 404)
        from app.services.mdt_results import _readable_result_binding
        _readable_result_binding(
            db, actor_user_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting_id, result_id=result.id,
        )

    # Vault cleanup addresses whole receipt objects. If any affected object is
    # still retained, require an explicit retry before widening text deletion
    # to the receipt's complete audio.
    retained_receipts: list[MDTAudioReceipt] = []
    for receipt in receipts:
        job = jobs_by_id.get(receipt.ingestion_job_id) if receipt.ingestion_job_id else None
        if job is not None and (job.source_audio_vault_ref or job.source_audio_blob is not None):
            retained_receipts.append(receipt)
    if retained_receipts and not confirm_wider_audio:
        raise _audio_confirmation_error(
            retained_receipts, truncated=len(retained_receipts) > MAX_AUDIO_CONFIRMATION_PARTS,
        )

    selections_by_result = {row.result_id: row for row in normalized}
    if delete_exclusive_source:
        selections_by_result = {}
    prepared: list[dict[str, object]] = []
    touched_snapshot_ids: set[UUID] = set()
    affected_patients: set[UUID] = set()
    for result_id in sorted(result_ids, key=str):
        row = result_by_id[result_id]
        selection = selections_by_result.get(result_id)
        result_text = decrypt_text_for_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="transcript_text_encrypted", record_id=row.id,
            stored_value=row.transcript_text_encrypted,
        )
        raw_payload = decrypt_json_for_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="turns_encrypted", record_id=row.id, stored_value=row.turns_encrypted,
        )
        erased_rows = list(db.scalars(select(MDTContributionErasedRange).where(
            MDTContributionErasedRange.result_id == row.id,
            MDTContributionErasedRange.transcript_id == transcript_id,
            MDTContributionErasedRange.meeting_id == meeting_id,
            MDTContributionErasedRange.source_id == row.source_id,
        ).order_by(MDTContributionErasedRange.start_offset, MDTContributionErasedRange.end_offset,
                   MDTContributionErasedRange.id).with_for_update().execution_options(populate_existing=True)))
        try:
            decoded = decode_result_payload(
                result_text, raw_payload,
                tuple((item.start_offset, item.end_offset) for item in erased_rows),
            )
        except (InvalidMdtResultPayload, TypeError, ValueError) as exc:
            raise AppError(500, "mdt_result_invalid", "Encrypted MDT result is invalid") from exc
        assignment_revision, assignments = _latest(
            db, owner_id=owner.id, result_id=row.id, text=result_text, lock=True,
            initial=_initial_assignment_seed(decoded.provisional_ranges, result_text),
        )
        selection_ranges = ((0, len(result_text)),) if delete_exclusive_source and result_text else (
            selection.ranges if selection is not None else ()
        )
        if selection is not None and assignment_revision != selection.expected_revision:
            raise _fail("mdt_assignment_stale", "The speech assignment changed. Reload the text and try again", 409)
        if not selection_ranges:
            # An already fully erased result still receives the audio receipt
            # fence during exclusive source deletion; no text mutation occurs.
            continue
        if any(end > len(result_text) for _start, end in selection_ranges):
            raise AppError(422, "mdt_deletion_selection_invalid", "Contribution selection is invalid")
        try:
            projected = erase_mdt_contribution(
                result_text, list(decoded.turns), decoded.provisional_ranges,
                assignments, erased_ranges=decoded.erased_ranges,
                selections=selection_ranges,
                current_turn_spans=decoded.turn_spans if decoded.version == 2 else None,
            )
        except (ValueError, TypeError) as exc:
            raise AppError(500, "mdt_result_invalid", "Encrypted MDT result is invalid") from exc
        # The helper's selected offsets are original canonical coordinates.
        affected = affected_snapshot_ids_for_result_erasure(
            db, transcript_id=transcript_id, meeting_id=meeting_id,
            result_id=row.id, erased_ranges=projected.projection.selected_original_ranges,
        )
        touched_snapshot_ids.update(affected)
        selected_current = selection_ranges
        for assignment in assignments:
            if isinstance(assignment.label, UUID) and any(
                start < assignment.end and end > assignment.start
                for start, end in selected_current
            ):
                affected_patients.add(assignment.label)
        prepared.append({
            "row": row, "projection": projected, "original_length": decoded.original_length,
            "assignment_revision": assignment_revision, "selected_ranges": selection_ranges,
        })

    if not prepared and not delete_exclusive_source:
        raise AppError(422, "mdt_deletion_selection_invalid", "Selected ranges do not contain live speech")

    # Capture the content-free warning scope and payload rows before erasure.
    snapshots = list(db.scalars(select(MDTPatientSourceSnapshot).where(
        MDTPatientSourceSnapshot.id.in_(sorted(touched_snapshot_ids, key=str)),
        MDTPatientSourceSnapshot.transcript_id == transcript_id,
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
    ).order_by(MDTPatientSourceSnapshot.id).with_for_update().execution_options(populate_existing=True))) if touched_snapshot_ids else []
    snapshot_ids = {row.id for row in snapshots}
    if snapshot_ids != touched_snapshot_ids:
        raise _fail("mdt_snapshot_unavailable", "Affected patient source is unavailable")
    segments = list(db.scalars(select(MDTPatientSnapshotSegment).where(
        MDTPatientSnapshotSegment.snapshot_id.in_(sorted(snapshot_ids, key=str)),
    ).order_by(MDTPatientSnapshotSegment.id).with_for_update().execution_options(populate_existing=True))) if snapshot_ids else []
    payloads = list(db.scalars(select(MDTPatientSnapshotPayload).where(
        MDTPatientSnapshotPayload.segment_id.in_([row.id for row in segments]),
    ).order_by(MDTPatientSnapshotPayload.segment_id).with_for_update().execution_options(populate_existing=True))) if segments else []
    affected_patients.update(row.patient_id for row in snapshots)

    # A durable deletion operation precedes its dependent provenance/warning rows.
    operation = MDTContributionDeletion(
        id=uuid4(), transcript_id=transcript_id, meeting_id=meeting_id,
        request_id=request_id, selection_digest=digest, created_at=current,
    )
    db.add(operation)
    db.flush()
    warning_count = 0
    for snapshot in snapshots:
        db.add(MDTContributionSnapshotWarning(
            id=uuid4(), operation_id=operation.id, snapshot_id=snapshot.id,
            transcript_id=transcript_id, meeting_id=meeting_id, created_at=current,
        ))
        warning_count += 1
    db.flush()
    for payload in payloads:
        db.delete(payload)

    _cancel_queued_generation(db, snapshots=snapshots)
    if affected_patients:
        bump_mdt_patient_source_revisions(
            db, meeting_id=meeting_id, patient_ids=affected_patients,
        )

    from app.services.mdt_speaker_attributions import reconcile_mdt_speaker_attribution_after_erasure

    result_revisions: list[dict[str, object]] = []
    for item in prepared:
        row = item["row"]
        projected = item["projection"]
        assert isinstance(row, MDTTranscriptionResult)
        new_payload = encode_erased_result(projected, original_length=int(item["original_length"]))
        row.transcript_text_encrypted = encrypt_text_for_existing_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="transcript_text_encrypted", record_id=row.id, plaintext=projected.text,
        )
        row.turns_encrypted = encrypt_json_for_existing_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="turns_encrypted", record_id=row.id, plaintext=new_payload,
        )
        db.add(row)
        for start, end in projected.projection.selected_original_ranges:
            db.add(MDTContributionErasedRange(
                id=uuid4(), operation_id=operation.id, transcript_id=transcript_id,
                meeting_id=meeting_id, result_id=row.id, source_id=row.source_id,
                start_offset=start, end_offset=end, created_at=current,
            ))
        reconcile_mdt_speaker_attribution_after_erasure(
            db, owner_user_id=owner.id, result_id=row.id,
            surviving_speaker_ids={
                turn["speaker_id"] for turn in projected.turns if turn.get("speaker_id") is not None
            },
            erased_original_ranges=projected.projection.erased_original_ranges,
            has_surviving_text_or_turns=bool(projected.text or projected.turns),
        )
        old_revision = int(item["assignment_revision"])
        db.execute(delete(MDTResultAssignmentRevision).where(
            MDTResultAssignmentRevision.result_id == row.id,
        ))
        revision_id = uuid4()
        db.add(MDTResultAssignmentRevision(
            id=revision_id, result_id=row.id, revision=old_revision + 1,
            ranges_encrypted=encrypt_json_for_existing_owner(
                db, owner_user_id=owner.id, table="mdt_result_assignment_revisions",
                field="ranges_encrypted", record_id=revision_id,
                plaintext=_encode_assignments(projected.assignment_ranges),
            ),
        ))
        result_revisions.append({"result_id": row.id, "revision": old_revision + 1})

    # Full receipt fences prevent duplicate/retry workers from reconstructing
    # deleted source audio. Partial text deletion fences its containing receipt
    # because the existing Vault API only addresses whole receipt objects.
    fenced_receipts: dict[UUID, MDTAudioReceipt] = {}
    if delete_exclusive_source:
        fenced_receipts = {row.id: row for row in receipts}
    else:
        selected_receipt_ids = {item["row"].receipt_id for item in prepared}
        fenced_receipts = {key: row for key, row in receipts_by_id.items() if key in selected_receipt_ids}
    cleanup_refs: set[str] = set()
    jobs_for_cleanup: set[UUID] = set()
    for receipt in fenced_receipts.values():
        db.add(MDTContributionErasedAudioRange(
            id=uuid4(), operation_id=operation.id, transcript_id=transcript_id,
            meeting_id=meeting_id, receipt_id=receipt.id, source_id=receipt.source_id,
            start_sample_offset=0, end_sample_offset=receipt.sample_count, created_at=current,
        ))
        job = jobs_by_id.get(receipt.ingestion_job_id) if receipt.ingestion_job_id else None
        if job is None:
            continue
        attempt = attempts_by_job.get(job.id)
        if job.status is TranscriptIngestionJobStatus.queued:
            if attempt is not None and attempt.status is AttemptStatus.reserved:
                cancel_provider_attempt(db, attempt_id=attempt.id, now=current)
            _cancel_source_dispatch(
                db, source_id=job.id, dispatch_kind=TaskDispatchKind.ingestion,
                source_kind=TaskDispatchSourceKind.transcript_ingestion_job,
            )
            job.status = TranscriptIngestionJobStatus.failed
            job.error_code = "mdt_contribution_deleted"
            job.error_message = "Meeting source was removed before transcription started."
            job.completed_at = current
            db.add(job)
        if job.source_audio_vault_ref:
            cleanup_refs.add(job.source_audio_vault_ref)
            job.source_audio_vault_ref = None
        elif job.source_audio_blob is not None:
            cleanup_refs.add(transcript_ingestion_source_audio_ref(job.id))
        job.source_audio_blob = None
        jobs_for_cleanup.add(job.id)
        db.add(job)

    cleanup_job_ids: set[UUID] = set()
    if cleanup_refs:
        cleanup_job_ids.update(queue_transcript_audio_cleanup(db, secret_refs=sorted(cleanup_refs)))
    canonical_cleanup_refs = {
        transcript_ingestion_source_audio_ref(job_id) for job_id in jobs_for_cleanup
    }
    if canonical_cleanup_refs:
        cleanup_job_ids.update(db.scalars(select(TranscriptAudioCleanupJob.id).where(
            TranscriptAudioCleanupJob.secret_ref.in_(sorted(canonical_cleanup_refs)),
        )))
    remaining_cleanup_job_ids = set(db.scalars(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.id.in_(sorted(cleanup_job_ids, key=str)),
    ).order_by(TranscriptAudioCleanupJob.id).with_for_update(read=True, key_share=True))) if cleanup_job_ids else set()
    for cleanup_job_id in sorted(remaining_cleanup_job_ids, key=str):
        db.add(MDTContributionAudioCleanupLink(
            operation_id=operation.id, cleanup_job_id=cleanup_job_id,
        ))
    if remove_waiting_entry_id is not None:
        from app.services.mdt_access import revoke_participant
        revoke_participant(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, waiting_entry_id=remove_waiting_entry_id, now=current,
        )

    # Encryption and cleanup-row locks can outlast the controller lease or root.
    # Revalidate the commit boundary without extending either lifetime.
    commit_time = now or utcnow()
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=commit_time,
    )
    if transcript_is_expired(root, now=commit_time):
        raise _fail("mdt_room_not_found", "Meeting was not found", 404)
    db.flush()
    cleanup_pending = bool(remaining_cleanup_job_ids)
    return {
        "operation_id": operation.id, "replayed": False,
        "result_revisions": result_revisions,
        "warning_count": warning_count,
        "cleanup_pending": cleanup_pending,
    }
