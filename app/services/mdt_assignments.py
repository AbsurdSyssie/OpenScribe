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
from app.models_mdt_automation import MDTGenerationIntent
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
                            meeting_id: UUID, result_id: UUID, controller_epoch: int | None,
                            start: int, end: int, new_label: UUID | None | str,
                            expected_revision: int, now=None,
                            closed_owner: bool = False) -> dict[str, object]:
    """Save one complete immutable range revision; caller owns transaction."""
    if type(closed_owner) is not bool or (closed_owner and controller_epoch is not None):
        raise AppError(422, "mdt_assignment_invalid", "Assignment request is invalid")
    if not closed_owner:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
    owner, root, meeting = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    if meeting.status != ("closed" if closed_owner else "open"):
        raise _fail_unavailable()
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None and not closed_owner:
        raise AppError(409, "mdt_capture_state_unknown", "Capture state is unavailable")
    if closed_owner and control is not None and control.capture_state != "stopped":
        raise _fail_unavailable()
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
    if not closed_owner and control.capture_state == "recording" and not selection_known:
        raise AppError(409, "mdt_patient_workspace_locked", "Select a patient or No patient selected before editing during capture")
    if not closed_owner and control.capture_state == "recording" and selected_patient is not None:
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
    if not closed_owner:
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

    if affected_patients and not closed_owner:
        assert_mdt_host_controller(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting.id, controller_epoch=controller_epoch, now=now,
        )
    if closed_owner:
        _fresh_owner, fresh_root, fresh_meeting = _scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
        )
        if (fresh_meeting.status != "closed" or fresh_meeting.id != meeting_id
                or transcript_is_expired(fresh_root, now=now or utcnow())):
            raise AppError(409, "mdt_closed_owner_scope_stale", "Closed meeting access has expired or changed")
        assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    return {"result_id": result_id, "revision": new_revision, "ranges": _public_ranges(updated),
            "affected_patient_ids": sorted(map(str, affected_patients))}


def extract_mdt_patient_source(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                               meeting_id: UUID, patient_id: UUID,
                               automatic_intent_id: UUID | None = None,
                               allow_incomplete: bool = False) -> dict[str, object]:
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
    attribution_style = meeting.attribution_style
    if attribution_style not in {"role", "role_name"}:
        raise AppError(500, "mdt_attribution_style_invalid", "Saved meeting attribution setting is invalid")
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    intent = None
    if automatic_intent_id is not None:
        intent = db.scalar(select(MDTGenerationIntent).where(
            MDTGenerationIntent.id == automatic_intent_id,
            MDTGenerationIntent.meeting_id == meeting_id,
            MDTGenerationIntent.patient_id == patient_id,
            (MDTGenerationIntent.state.in_(("pending", "waiting"))
             | ((MDTGenerationIntent.state == "held") & allow_incomplete)),
        ).with_for_update())
        if intent is None or (intent.due_at > utcnow() and not allow_incomplete):
            raise AppError(409, "mdt_generation_intent_stale", "Automatic generation intent is no longer available")
    if control is not None and control.capture_state == "recording" and intent is None:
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
        turn_ranges = [{"start": start, "end": end} for start, end in result["turn_spans"]]
        speaker_turns = [
            {**bounds, "speaker_id": turn.get("speaker_id")}
            for bounds, turn in zip(turn_ranges, result["turns"], strict=True)
        ]
        from app.services.mdt_speaker_attributions import project_mdt_speaker_attribution_detail
        attribution_detail = project_mdt_speaker_attribution_detail(
            db, owner_user_id=owner.id, result=result,
            turn_ranges=turn_ranges, speaker_turns=speaker_turns,
        )
        attributed_turns = []
        for turn in attribution_detail["speaker_turns"]:
            original_turn = live_to_original(coordinate_map, turn["start"], turn["end"])
            if len(original_turn) != 1:
                raise AppError(500, "mdt_result_invalid", "Saved transcript turn crosses an erased gap")
            turn_start, turn_end = original_turn[0]
            attributed_turns.append((turn_start, turn_end, turn.get("effective_role"), turn.get("effective_name")))
        attributed_turns.sort(key=lambda row: (row[0], row[1]))
        attribution_revision = attribution_detail["attribution_revision"]

        def segment_attributions(segment_start: int, segment_end: int) -> list[dict[str, object]]:
            spans: list[dict[str, object]] = []
            cursor = segment_start
            for turn_start, turn_end, role, name in attributed_turns:
                left, right = max(segment_start, turn_start), min(segment_end, turn_end)
                if left >= right:
                    continue
                if left > cursor:
                    spans.append({"start": cursor - segment_start, "end": left - segment_start,
                                  "role": None, "name": None})
                if left < cursor:
                    raise AppError(500, "mdt_result_invalid", "Saved transcript speaker turns overlap")
                valid_role = role if isinstance(role, str) and role else None
                valid_name = name if attribution_style == "role_name" and valid_role is not None and isinstance(name, str) and name else None
                spans.append({"start": left - segment_start, "end": right - segment_start,
                              "role": valid_role, "name": valid_name})
                cursor = right
            if cursor < segment_end:
                spans.append({"start": cursor - segment_start, "end": segment_end - segment_start,
                              "role": None, "name": None})
            return spans

        for part in ranges:
            if part.label == patient_id:
                original_intervals = live_to_original(coordinate_map, part.start, part.end)
                for original_start, original_end in original_intervals:
                    live_intervals = original_to_live(coordinate_map, original_start, original_end)
                    if len(live_intervals) != 1 or live_intervals[0][1] - live_intervals[0][0] != original_end - original_start:
                        raise AppError(500, "mdt_result_invalid", "Saved transcript coordinate map is invalid")
                    live_start, live_end = live_intervals[0]
                    segment_text = result["text"][live_start:live_end]
                    segment = {
                        "result_id": str(source_row.id), "source_id": str(source_row.source_id),
                        "capture_epoch": source_row.capture_epoch, "sequence_no": source_row.sequence_no,
                        "start": original_start, "end": original_end,
                        "text": segment_text,
                        "attribution_revision": attribution_revision,
                        "attributions": segment_attributions(original_start, original_end),
                    }
                    segments.append(segment)
    canonical_payload = json.dumps({"version": 2, "patient_id": str(patient_id),
                                    "attribution_style": attribution_style, "segments": segments},
                                   ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    fingerprint = keyed_digest_for_existing_owner(
        db, owner_user_id=owner.id, purpose=_DIGEST_PURPOSE, value=canonical_payload,
    )
    return {"patient_id": patient_id, "segments": segments,
            "attribution_style": attribution_style,
            "text": "\n".join(segment["text"] for segment in segments),
            "source_fingerprint": fingerprint}


def reconcile_mdt_provisional_assignments_after_undo(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    switch_at, undone_at,
) -> int:
    """Reproject saved provisional ranges through corrected timeline history.

    Only offsets that still equal the immutable provisional seed are changed;
    explicit host assignment edits and erasures remain untouched.
    """
    owner, root, meeting = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    rows = list(db.scalars(select(MDTTranscriptionResult).join(
        MDTAudioReceipt, MDTAudioReceipt.id == MDTTranscriptionResult.receipt_id,
    ).where(
        MDTTranscriptionResult.meeting_id == meeting_id,
        MDTAudioReceipt.coverage_first_earliest_at < undone_at,
        MDTAudioReceipt.coverage_last_latest_at > switch_at,
    ).order_by(MDTTranscriptionResult.source_id, MDTTranscriptionResult.capture_epoch,
               MDTTranscriptionResult.sequence_no)))
    changed_count = 0
    from app.services.mdt_result_timing import map_provider_turns
    from app.services.mdt_results import _selection_snapshot
    for hint in rows:
        _lock_result_chain(db, result_id=hint.id, root_id=root.id, meeting_id=meeting.id)
        receipt = db.scalar(select(MDTAudioReceipt).where(
            MDTAudioReceipt.id == hint.receipt_id,
        ).with_for_update())
        if receipt is None:
            continue
        result = read_mdt_transcription_result(
            db, actor_user_id=owner.id, transcript_id=root.id, meeting_id=meeting.id,
            result_id=hint.id, include_assignment_seed=True,
        )
        text = result.get("text")
        turns = result.get("turns")
        if not isinstance(text, str) or not isinstance(turns, list):
            continue
        original_seed = _initial_assignment_seed(result.get("assignment_seed"), text)
        if original_seed is None:
            continue
        evidence = receipt.timing_evidence_json if isinstance(receipt.timing_evidence_json, dict) else {}
        selection_revision = evidence.get("selection_revision")
        timeline_events, timeline_valid = _selection_snapshot(
            db, meeting_id=meeting.id, selection_revision=selection_revision,
        )
        projected_turns, new_seed = map_provider_turns(
            source_id=hint.source_id, capture_epoch=hint.capture_epoch,
            sample_count=receipt.sample_count, timing_spans=receipt.timing_spans_json,
            timing_evidence=evidence, turns=turns, timeline_events=timeline_events,
            timeline_valid=timeline_valid, now=undone_at,
        )
        del projected_turns
        revision, current = _latest(
            db, owner_id=owner.id, result_id=hint.id, text=text, lock=True,
            initial=original_seed,
        )
        if len(new_seed) == 0 or len(current) == 0:
            continue
        points = sorted({0, len(text), *(r.start for r in original_seed), *(r.end for r in original_seed),
                         *(r.start for r in current), *(r.end for r in current),
                         *(r.start for r in new_seed), *(r.end for r in new_seed)})
        merged: list[AssignmentRange] = []
        def labels_at(parts):
            index = 0
            def at(start):
                nonlocal index
                while index + 1 < len(parts) and parts[index].end <= start:
                    index += 1
                return parts[index].label if index < len(parts) and parts[index].start <= start < parts[index].end else None
            return at
        old_at, current_at, new_at = labels_at(original_seed), labels_at(current), labels_at(new_seed)
        for start, end in zip(points, points[1:]):
            if end <= start:
                continue
            old_label = old_at(start)
            current_label = current_at(start)
            new_label = new_at(start)
            label = new_label if current_label == old_label else current_label
            if merged and merged[-1].end == start and merged[-1].label == label:
                merged[-1] = AssignmentRange(merged[-1].start, end, label)
            else:
                merged.append(AssignmentRange(start, end, label))
        updated = validate_assignment_partition(text, tuple(merged))
        if updated == current:
            continue
        row_id = uuid4()
        db.add(MDTResultAssignmentRevision(
            id=row_id, result_id=hint.id, revision=revision + 1,
            ranges_encrypted=encrypt_json_for_existing_owner(
                db, owner_user_id=owner.id, table="mdt_result_assignment_revisions",
                field="ranges_encrypted", record_id=row_id, plaintext=_encode(updated),
            ),
        ))
        old_labels = {part.label for part in current if isinstance(part.label, UUID)}
        new_labels = {part.label for part in updated if isinstance(part.label, UUID)}
        affected = old_labels | new_labels
        if affected:
            bump_mdt_patient_source_revisions(db, meeting_id=meeting.id, patient_ids=affected)
        current_at, updated_at = labels_at(current), labels_at(updated)
        for start, end in zip(points, points[1:]):
            old_label = current_at(start)
            new_label = updated_at(start)
            if old_label != new_label and isinstance(new_label, UUID):
                mark_mdt_assignment_changed_snapshots(
                    db, meeting_id=meeting.id, result_id=hint.id, start=start,
                    end=end, new_patient_id=new_label,
                )
        changed_count += 1
    return changed_count
