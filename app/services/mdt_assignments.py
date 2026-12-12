"""Owner-only immutable revisions for assigning canonical MDT speech ranges."""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (AttemptKind, AttemptOutcome, AttemptStatus, ProviderAttempt, utcnow,
                        Transcript, TranscriptIngestionJob, TranscriptIngestionJobStatus, User)
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.models_mdt_assignments import MDTResultAssignmentRevision
from app.models_mdt_deletion import MDTContributionErasedRange
from app.models_mdt_control import MDTControlState
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.content_crypto import (
    decrypt_json_for_owner, encrypt_json_for_existing_owner,
    is_encrypted_envelope, keyed_digest_for_existing_owner,
)
from app.services.mdt_assignment_ranges import (
    AssignmentRange, NoPatientSelected, NotPatientRelated,
    reassign_text_range, validate_assignment_partition,
)
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_contribution_ranges import project_contribution_erasure
from app.services.mdt_contribution_provenance import live_to_original, original_to_live
from app.services.mdt_result_payloads import InvalidMdtResultPayload, coordinate_projection_for_result
from app.services.mdt_source_warnings import (
    bump_mdt_patient_source_revisions,
    mark_mdt_assignment_changed_snapshots,
)
from app.services.mdt_results import read_mdt_transcription_result
from app.services.mdt_rooms import _meeting_scope
from app.services.team_transfer import assert_owner_transfer_admission_open
from app.services.transcripts import transcript_is_expired

_DIGEST_PURPOSE = "mdt_patient_assignment_source_v1"


def _fail_unavailable() -> AppError:
    return AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")


def _decode(value: Any) -> tuple[AssignmentRange, ...]:
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("ranges"), list):
        raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid")
    rows: list[AssignmentRange] = []
    for item in value["ranges"]:
        if not isinstance(item, dict):
            raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid")
        kind = item.get("kind")
        label: UUID | None | str
        if kind == "needs_assignment":
            label = None
        elif kind == "no_patient_selected":
            label = NoPatientSelected.value
        elif kind == "not_patient_related":
            label = NotPatientRelated.value
        elif kind == "patient":
            try:
                label = UUID(item["patient_id"])
            except (KeyError, ValueError, TypeError) as exc:
                raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid") from exc
        else:
            raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid")
        try:
            rows.append(AssignmentRange(item["start"], item["end"], label))
        except (KeyError, TypeError) as exc:
            raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid") from exc
    return tuple(rows)


def _encode(rows: tuple[AssignmentRange, ...]) -> dict[str, object]:
    encoded = []
    for row in rows:
        if row.label is None:
            label: dict[str, str] = {"kind": "needs_assignment"}
        elif row.label == NoPatientSelected.value:
            label = {"kind": "no_patient_selected"}
        elif row.label == NotPatientRelated.value:
            label = {"kind": "not_patient_related"}
        else:
            label = {"kind": "patient", "patient_id": str(row.label)}
        encoded.append({"start": row.start, "end": row.end, **label})
    return {"version": 1, "ranges": encoded}


def _latest(db: Session, *, owner_id: UUID, result_id: UUID, text: str,
            lock: bool, initial: tuple[AssignmentRange, ...] | None = None) -> tuple[int, tuple[AssignmentRange, ...]]:
    stmt = select(MDTResultAssignmentRevision).where(
        MDTResultAssignmentRevision.result_id == result_id,
    ).order_by(MDTResultAssignmentRevision.revision.desc()).limit(1)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt.execution_options(populate_existing=True))
    if row is None:
        rows = initial if initial is not None else ((AssignmentRange(0, len(text), None),) if text else ())
        try:
            validate_assignment_partition(text, rows)
        except ValueError as exc:
            raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid") from exc
        return 0, rows
    if not is_encrypted_envelope(row.ranges_encrypted):
        raise AppError(500, "mdt_content_encryption_invalid", "Encrypted MDT content is unavailable")
    value = decrypt_json_for_owner(
        db, owner_user_id=owner_id, table="mdt_result_assignment_revisions",
        field="ranges_encrypted", record_id=row.id, stored_value=row.ranges_encrypted,
    )
    rows = _decode(value)
    try:
        validate_assignment_partition(text, rows)
    except ValueError as exc:
        raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid") from exc
    return row.revision, rows


def _initial_assignment_seed(value: object, text: str) -> tuple[AssignmentRange, ...] | None:
    if value is None:
        return None
    rows = _decode(value)
    try:
        return validate_assignment_partition(text, rows)
    except ValueError as exc:
        raise AppError(500, "mdt_assignment_invalid", "Saved MDT assignment is invalid") from exc


def _public_ranges(rows: tuple[AssignmentRange, ...]) -> list[dict[str, object]]:
    result = []
    for row in rows:
        if row.label is None:
            label: dict[str, object] = {"status": "needs_assignment", "patient_id": None}
        elif row.label == NoPatientSelected.value:
            label = {"status": "no_patient_selected", "patient_id": None}
        elif row.label == NotPatientRelated.value:
            label = {"status": "not_patient_related", "patient_id": None}
        else:
            label = {"status": "assigned", "patient_id": row.label}
        result.append({"start": row.start, "end": row.end, **label})
    return result


def _same_room_patient(db: Session, *, meeting_id: UUID, patient_id: UUID) -> bool:
    return db.scalar(select(MDTPatientAgendaEntry.id).where(
        MDTPatientAgendaEntry.id == patient_id,
        MDTPatientAgendaEntry.meeting_id == meeting_id,
    )) is not None


def _lock_result_chain(db: Session, *, result_id: UUID, root_id: UUID,
                       meeting_id: UUID) -> None:
    """Take source→receipt→job→attempt→result locks before content access."""
    hint = db.scalar(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.id == result_id,
        MDTTranscriptionResult.transcript_id == root_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    ).execution_options(populate_existing=True))
    if hint is None:
        raise _fail_unavailable()
    source = db.scalar(select(MDTSource).where(
        MDTSource.id == hint.source_id, MDTSource.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.id == hint.receipt_id,
    ).with_for_update().execution_options(populate_existing=True))
    job = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == hint.ingestion_job_id,
    ).with_for_update().execution_options(populate_existing=True))
    if source is None or receipt is None or job is None:
        raise _fail_unavailable()
    attempt = db.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
        ProviderAttempt.correlation_id == job.id,
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
        ProviderAttempt.attempt_number == job.active_attempt_number,
    ).with_for_update().execution_options(populate_existing=True))
    result = db.scalar(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.id == result_id,
    ).with_for_update().execution_options(populate_existing=True))
    if (attempt is None or result is None or source.id != result.source_id
            or receipt.id != result.receipt_id or job.id != result.ingestion_job_id
            or receipt.source_id != source.id or receipt.meeting_id != meeting_id
            or receipt.capture_epoch != result.capture_epoch or receipt.sequence_no != result.sequence_no
            or receipt.ingestion_job_id != job.id or job.transcript_id != root_id
            or job.status is not TranscriptIngestionJobStatus.completed
            or attempt.status is not AttemptStatus.settled or attempt.outcome is not AttemptOutcome.succeeded
            or attempt.team_id != job.team_id or attempt.transcript_id != root_id):
        raise _fail_unavailable()


def _scope(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
           meeting_id: UUID) -> tuple[User, Transcript, MDTMeeting]:
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if root.owner_user_id != actor_user_id or meeting.id != meeting_id or transcript_is_expired(root):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return owner, root, meeting


def read_mdt_result_assignments(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                                meeting_id: UUID, result_id: UUID) -> dict[str, object]:
    """Authorize the root before decrypting speech or assignment ranges."""
    result = read_mdt_transcription_result(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id, include_assignment_seed=True,
    )
    revision, rows = _latest(
        db, owner_id=actor_user_id, result_id=result_id, text=result["text"], lock=False,
        initial=_initial_assignment_seed(result.get("assignment_seed"), result["text"]),
    )
    text = result["text"]
    turn_ranges = [{"start": start, "end": end} for start, end in result["turn_spans"]]
    speaker_turns = [
        {**bounds, "speaker_id": turn.get("speaker_id")}
        for bounds, turn in zip(turn_ranges, result["turns"], strict=True)
    ]
    from app.services.mdt_speaker_attributions import project_mdt_speaker_attribution_detail
    speaker_attribution = project_mdt_speaker_attribution_detail(
        db, owner_user_id=actor_user_id, result=result,
        turn_ranges=turn_ranges, speaker_turns=speaker_turns,
    )
    return {"result_id": result_id, "revision": revision, "text": result["text"],
            "ranges": _public_ranges(rows), "turn_ranges": turn_ranges,
            "speaker_scope": result.get("speaker_scope"),
            **speaker_attribution}


def reassign_mdt_text_range(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                            meeting_id: UUID, result_id: UUID, controller_epoch: int,
                            start: int, end: int, new_label: UUID | None | str,
                            expected_revision: int, now=None) -> dict[str, object]:
    """Save one complete immutable range revision; caller owns transaction."""
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    owner, root, meeting = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    if meeting.status != "open":
        raise _fail_unavailable()
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None:
        raise AppError(409, "mdt_capture_state_unknown", "Capture state is unavailable")
    # Lock source→receipt→job→attempt→result before decrypting its contents.
    _lock_result_chain(db, result_id=result_id, root_id=root.id, meeting_id=meeting.id)
    result = read_mdt_transcription_result(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id, include_assignment_seed=True,
    )
    selection = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    selected_patient = selection.selected_patient_id if selection is not None else None
    selection_known = selection is not None
    if isinstance(new_label, UUID) and not _same_room_patient(
        db, meeting_id=meeting.id, patient_id=new_label,
    ):
        raise AppError(422, "mdt_patient_invalid", "Patient is not on this meeting agenda")
    revision, prior = _latest(
        db, owner_id=owner.id, result_id=result_id, text=result["text"], lock=True,
        initial=_initial_assignment_seed(result.get("assignment_seed"), result["text"]),
    )
    if control.capture_state == "recording" and not selection_known:
        raise AppError(409, "mdt_patient_workspace_locked", "Select a patient or No patient selected before editing during capture")
    if control.capture_state == "recording" and selected_patient is not None:
        if new_label not in (selected_patient, NotPatientRelated.value):
            raise AppError(409, "mdt_patient_workspace_locked", "Pause capture or select No patient selected before editing another patient")
        touched = [r for r in prior if r.start < end and r.end > start]
        if any(r.label not in (None, selected_patient, NotPatientRelated.value) for r in touched):
            raise AppError(409, "mdt_patient_workspace_locked", "Pause capture or select No patient selected before editing another patient")
        if new_label == selected_patient and any(r.label == NotPatientRelated.value for r in touched):
            raise AppError(409, "mdt_patient_workspace_locked", "Pause capture or select No patient selected before restoring excluded text")
    updated = reassign_text_range(
        result["text"], prior, start=start, end=end, new_label=new_label,
        expected_revision=expected_revision, current_revision=revision,
    )
    # Revalidate control after all source and assignment locks, immediately
    # before append, so an expired/replaced controller cannot publish a range.
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    current = now or utcnow()
    if current.tzinfo is None or root.retention_expires_at <= current:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    revision_id = uuid4()
    new_revision = revision + 1
    db.add(MDTResultAssignmentRevision(
        id=revision_id, result_id=result_id, revision=new_revision,
        ranges_encrypted=encrypt_json_for_existing_owner(
            db, owner_user_id=owner.id, table="mdt_result_assignment_revisions",
            field="ranges_encrypted", record_id=revision_id, plaintext=_encode(updated),
        ),
    ))
    db.flush()
    changed_parts = [
        (max(start, part.start), min(end, part.end), part.label)
        for part in prior
        if part.label != new_label and part.start < end and start < part.end
    ]
    affected_patients = {label for _, _, label in changed_parts if isinstance(label, UUID)}
    if changed_parts and isinstance(new_label, UUID):
        affected_patients.add(new_label)
    if affected_patients:
        bump_mdt_patient_source_revisions(db, meeting_id=meeting.id, patient_ids=affected_patients)

    if changed_parts and isinstance(new_label, UUID):
        historical_erasures = db.execute(select(
            MDTContributionErasedRange.start_offset, MDTContributionErasedRange.end_offset,
        ).where(
            MDTContributionErasedRange.transcript_id == root.id,
            MDTContributionErasedRange.meeting_id == meeting.id,
            MDTContributionErasedRange.result_id == result_id,
            MDTContributionErasedRange.source_id == result["source_id"],
        )).all()
        original_spans = project_contribution_erasure(
            result["text"], erased_ranges=[tuple(row) for row in historical_erasures],
            selections=[(left, right) for left, right, _ in changed_parts],
        ).selected_original_ranges
        for original_start, original_end in original_spans:
            mark_mdt_assignment_changed_snapshots(
                db, meeting_id=meeting.id, result_id=result_id, start=original_start,
                end=original_end, new_patient_id=new_label,
            )

    if affected_patients:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting.id, controller_epoch=controller_epoch, now=now,
        )
    return {"result_id": result_id, "revision": new_revision, "ranges": _public_ranges(updated),
            "affected_patient_ids": sorted(map(str, affected_patients))}


def extract_mdt_patient_source(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                               meeting_id: UUID, patient_id: UUID) -> dict[str, object]:
    """Return one patient's assigned speech and a stable, keyed source fence.

    The caller must retain this transaction through snapshot persistence. The
    fingerprint includes only this patient's assigned spans, so unrelated
    patient edits do not invalidate it.
    """
    owner, _root, meeting = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    if not _same_room_patient(db, meeting_id=meeting.id, patient_id=patient_id):
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is not None and control.capture_state == "recording":
        selection = db.scalar(select(MDTSelectionTimeline).where(
            MDTSelectionTimeline.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if selection is None or (selection.selected_patient_id is not None
                                 and selection.selected_patient_id != patient_id):
            raise AppError(409, "mdt_patient_workspace_locked", "Pause capture or select this patient before preparing its source")
    rows = db.scalars(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.transcript_id == transcript_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    ).order_by(MDTTranscriptionResult.source_id, MDTTranscriptionResult.capture_epoch,
               MDTTranscriptionResult.sequence_no,
               MDTTranscriptionResult.id).execution_options(populate_existing=True)).all()
    segments: list[dict[str, object]] = []
    for source_row in rows:
        _lock_result_chain(db, result_id=source_row.id, root_id=transcript_id, meeting_id=meeting_id)
        result = read_mdt_transcription_result(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, result_id=source_row.id, include_assignment_seed=True,
        )
        try:
            coordinate_map = coordinate_projection_for_result(
                result_id=source_row.id, source_id=source_row.source_id,
                text=result["text"], original_length=result["original_length"],
                erased_ranges=result["erased_ranges"],
            )
        except InvalidMdtResultPayload as exc:
            raise AppError(500, "mdt_result_invalid", "Saved transcript result is invalid") from exc
        revision, ranges = _latest(
            db, owner_id=owner.id, result_id=source_row.id, text=result["text"], lock=True,
            initial=_initial_assignment_seed(result.get("assignment_seed"), result["text"]),
        )
        selected = []
        for part in ranges:
            if part.label == patient_id:
                original_intervals = live_to_original(coordinate_map, part.start, part.end)
                for original_start, original_end in original_intervals:
                    live_intervals = original_to_live(coordinate_map, original_start, original_end)
                    if len(live_intervals) != 1 or live_intervals[0][1] - live_intervals[0][0] != original_end - original_start:
                        raise AppError(500, "mdt_result_invalid", "Saved transcript coordinate map is invalid")
                    live_start, live_end = live_intervals[0]
                    segment = {
                        "result_id": str(source_row.id), "source_id": str(source_row.source_id),
                        "capture_epoch": source_row.capture_epoch, "sequence_no": source_row.sequence_no,
                        "start": original_start, "end": original_end,
                        "text": result["text"][live_start:live_end],
                    }
                    selected.append(segment)
                    segments.append(segment)
    canonical_payload = json.dumps({"version": 1, "patient_id": str(patient_id), "segments": segments},
                                   ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    fingerprint = keyed_digest_for_existing_owner(
        db, owner_user_id=owner.id, purpose=_DIGEST_PURPOSE, value=canonical_payload,
    )
    return {"patient_id": patient_id, "segments": segments,
            "text": "\n".join(segment["text"] for segment in segments),
            "source_fingerprint": fingerprint}
