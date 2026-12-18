"""Durable, content-free MDT generation intent lifecycle."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import GeneratedDocument, GeneratedDocumentStatus, TranscriptIngestionJob, TranscriptIngestionJobStatus, User, utcnow
from app.models_mdt import MDTMeeting
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_capture import MDTAudioReceipt
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_results import MDTTranscriptionResult
from app.services.mdt_ingestion import _is_verified_timing_evidence_shape, _verify_timing_evidence_fingerprint
from app.models_mdt_timeline import MDTPatientSwitchEvent


INTENT_WAIT_LIMIT = timedelta(minutes=2)


def mark_mdt_generation_intents_due(db: Session, *, meeting_id: UUID, now: datetime | None = None) -> int:
    """Finish makes unclaimed automation immediately eligible for reconciliation."""
    instant = now or utcnow()
    return db.query(MDTGenerationIntent).filter(
        MDTGenerationIntent.meeting_id == meeting_id,
        (MDTGenerationIntent.state.in_(("pending", "waiting")) | ((MDTGenerationIntent.state == "held") & (MDTGenerationIntent.reason == "source_boundary_unconfirmed"))),
    ).update({"state": "pending", "reason": None, "due_at": instant, "updated_at": instant}, synchronize_session=False)


def request_mdt_generation_now(db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
                               patient_id: UUID, controller_epoch: int,
                               expected_switch_revision: int, now: datetime | None = None) -> dict[str, object]:
    """Waive only the countdown for the exact current intent under host control."""
    from app.services.mdt_control import assert_mdt_host_controller
    from app.models_mdt import MDTMeeting
    from app.services.mdt_rooms import _meeting_scope

    meeting = db.get(MDTMeeting, meeting_id)
    if meeting is None or meeting.transcript_id != transcript_id:
        raise ValueError("MDT meeting not found")
    assert_mdt_host_controller(db, actor_user_id=actor_user_id, transcript_id=meeting.transcript_id,
                               meeting_id=meeting_id, controller_epoch=controller_epoch, now=now)
    _root, scoped = _meeting_scope(db, owner=db.get(User, actor_user_id),
                                  transcript_id=meeting.transcript_id, lock=True)
    if scoped.id != meeting_id:
        raise ValueError("MDT meeting not found")
    intent = db.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting_id,
        MDTGenerationIntent.patient_id == patient_id,
        MDTGenerationIntent.switch_revision == expected_switch_revision,
    ).with_for_update())
    if intent is None or intent.state not in {"pending", "waiting"}:
        raise ValueError("MDT generation intent is not available")
    intent.due_at = now or utcnow()
    intent.updated_at = now or utcnow()
    db.flush()
    return {"intent_id": intent.id, "state": intent.state, "due_at": intent.due_at, "reason": intent.reason}



def reconsider_mdt_generation_intents_after_retry(db: Session, *, receipt: MDTAudioReceipt, now: datetime | None = None) -> int:
    """Re-arm failed holds when this evidence-backed receipt matches any patient interval."""
    instant = now or utcnow()
    # Without a verified clock window, this receipt cannot safely be attributed
    # to a patient's interval and must not re-arm a generation hold.
    if receipt.capture_window_id is None or receipt.coverage_first_earliest_at is None or receipt.coverage_last_latest_at is None:
        return 0
    intents = list(db.scalars(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == receipt.meeting_id,
        MDTGenerationIntent.state == "held",
        MDTGenerationIntent.reason.in_(("failed_transcription", "transcription_unresolved")),
    ).with_for_update()))
    changed = 0
    for intent in intents:
        events = list(db.scalars(select(MDTPatientSwitchEvent).where(
            MDTPatientSwitchEvent.meeting_id == intent.meeting_id,
            MDTPatientSwitchEvent.undone_at.is_(None),
        ).order_by(MDTPatientSwitchEvent.event_order)))
        overlaps_patient_interval = False
        for index, event in enumerate(events):
            if event.selected_patient_id != intent.patient_id:
                continue
            interval_start = event.selected_at
            interval_end = events[index + 1].selected_at if index + 1 < len(events) else None
            window_matches = db.scalar(select(MDTCaptureWindow.id).where(
                MDTCaptureWindow.id == receipt.capture_window_id,
                MDTCaptureWindow.meeting_id == intent.meeting_id,
                MDTCaptureWindow.authorized_at <= (interval_end or instant),
                or_(MDTCaptureWindow.ended_at.is_(None), MDTCaptureWindow.ended_at >= interval_start),
            )) is not None
            if (window_matches and receipt.coverage_last_latest_at >= interval_start
                    and (interval_end is None or receipt.coverage_first_earliest_at <= interval_end)):
                overlaps_patient_interval = True
                break
        if overlaps_patient_interval:
            intent.state = "pending"
            intent.reason = None
            intent.due_at = instant
            intent.updated_at = instant
            intent.blocked_job_id = None
            changed += 1
    return changed


def list_mdt_generation_intents(db: Session, *, meeting_id: UUID, patient_id: UUID) -> list[dict[str, object]]:
    rows = db.scalars(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting_id,
        MDTGenerationIntent.patient_id == patient_id,
    ).order_by(MDTGenerationIntent.switch_revision.desc()).limit(10)).all()
    return [{"automatic_state": row.state, "automatic_due_at": row.due_at,
             "automatic_reason": row.reason, "automatic_draft_id": row.draft_id,
             "automatic_switch_revision": row.switch_revision,
             "retry_job_id": row.blocked_job_id}
            for row in rows]


def incomplete_generation_switch_revision(
    db: Session, *, meeting_id: UUID, patient_id: UUID,
) -> int | None:
    """Return a safe explicit-confirmation revision while receipts are incomplete."""
    if patient_transcription_completeness(db, meeting_id=meeting_id, patient_id=patient_id) is None:
        return None
    intent = db.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting_id,
        MDTGenerationIntent.patient_id == patient_id,
    ).order_by(MDTGenerationIntent.switch_revision.desc()).limit(1))
    if intent is not None:
        if intent.state == "held" and intent.reason in {"failed_transcription", "transcription_unresolved"}:
            return intent.switch_revision
        if intent.state == "held" and intent.reason == "draft_generation_failed":
            failed_partial = db.get(GeneratedDocument, intent.draft_id) if intent.draft_id else None
            if (failed_partial is not None
                    and failed_partial.status is GeneratedDocumentStatus.failed
                    and (failed_partial.generation_snapshot_json or {}).get("mdt_generation_warning")
                        == "partial_transcription_confirmed"):
                return intent.switch_revision
        if intent.state in {"pending", "waiting"}:
            return intent.switch_revision
    latest_patient_event = db.scalar(select(MDTPatientSwitchEvent.event_order).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
        MDTPatientSwitchEvent.selected_patient_id == patient_id,
        MDTPatientSwitchEvent.undone_at.is_(None),
    ).order_by(MDTPatientSwitchEvent.event_order.desc()).limit(1))
    if (intent is not None and intent.state in {"claimed", "completed", "cancelled"}
            and (latest_patient_event is None or latest_patient_event <= intent.switch_revision)):
        return None
    return latest_patient_event


def _set_intent(intent: MDTGenerationIntent, *, state: str, reason: str | None, now: datetime) -> None:
    intent.state, intent.reason, intent.updated_at = state, reason, now


def patient_transcription_issue(
    db: Session, *, meeting_id: UUID, patient_id: UUID,
) -> tuple[str | None, UUID | None]:
    """Return a content-free incomplete reason for any speech interval in a patient snapshot.

    A patient can be selected more than once. Generation snapshots include all
    of those intervals, so receipt status must be checked across all of them,
    rather than only the interval attached to the latest departure intent.
    Caller holds the room lock.
    """
    events = list(db.scalars(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
        MDTPatientSwitchEvent.undone_at.is_(None),
    ).order_by(MDTPatientSwitchEvent.event_order)))
    intervals: list[tuple[datetime, datetime | None]] = []
    for index, event in enumerate(events):
        if event.selected_patient_id != patient_id:
            continue
        end = events[index + 1].selected_at if index + 1 < len(events) else None
        intervals.append((event.selected_at, end))
    if not intervals:
        return None, None

    # Old or partially recorded receipts cannot be placed on the room clock.
    # An unresolved one could belong to any patient discussion, so fail
    # closed for this patient until its transcription is resolved.
    untracked = list(db.scalars(select(MDTAudioReceipt).where(
        MDTAudioReceipt.meeting_id == meeting_id,
        or_(MDTAudioReceipt.capture_window_id.is_(None),
            MDTAudioReceipt.coverage_first_earliest_at.is_(None),
            MDTAudioReceipt.coverage_last_latest_at.is_(None)),
    )))
    if untracked:
        untracked_job_ids = {row.ingestion_job_id for row in untracked if row.ingestion_job_id is not None}
        untracked_jobs = list(db.scalars(select(TranscriptIngestionJob).where(
            TranscriptIngestionJob.id.in_(untracked_job_ids),
        ))) if untracked_job_ids else []
        untracked_statuses = {job.id: job.status for job in untracked_jobs}
        if any(status is TranscriptIngestionJobStatus.failed for status in untracked_statuses.values()):
            return "failed_transcription", next(
                job.id for job in untracked_jobs if job.status is TranscriptIngestionJobStatus.failed
            )
        if (len(untracked_statuses) != len(untracked_job_ids)
                or any(status not in {TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied}
                       for status in untracked_statuses.values())
                or any(row.ingestion_job_id is None for row in untracked)):
            blocked = next((job.id for job in untracked_jobs if job.status not in {
                TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied,
            }), None)
            if blocked is None:
                blocked = next((row.ingestion_job_id for row in untracked
                                if row.ingestion_job_id is not None
                                and row.ingestion_job_id not in untracked_statuses), None)
            return "transcription_unresolved", blocked
        missing_untracked = db.scalar(select(MDTAudioReceipt).where(
            MDTAudioReceipt.id.in_([row.id for row in untracked]),
            ~select(MDTTranscriptionResult.id).where(
                MDTTranscriptionResult.receipt_id == MDTAudioReceipt.id).exists(),
        ).limit(1))
        if missing_untracked is not None:
            return "transcription_unresolved", missing_untracked.ingestion_job_id

    window_ids: set[UUID] = set()
    for start, end in intervals:
        conditions = [MDTCaptureWindow.meeting_id == meeting_id,
                      MDTCaptureWindow.authorized_at <= (end or utcnow()),
                      or_(MDTCaptureWindow.ended_at.is_(None), MDTCaptureWindow.ended_at >= start)]
        window_ids.update(db.scalars(select(MDTCaptureWindow.id).where(*conditions)))
    if not window_ids:
        return None, None

    relevant_receipts: set[UUID] = set()
    for start, end in intervals:
        conditions = [MDTAudioReceipt.meeting_id == meeting_id,
                      MDTAudioReceipt.capture_window_id.in_(window_ids),
                      or_(MDTAudioReceipt.coverage_last_latest_at.is_(None),
                          MDTAudioReceipt.coverage_last_latest_at >= start)]
        if end is not None:
            conditions.append(MDTAudioReceipt.coverage_first_earliest_at <= end)
        relevant_receipts.update(db.scalars(select(MDTAudioReceipt.id).where(*conditions)))
    if not relevant_receipts:
        return None, None
    receipts = list(db.scalars(select(MDTAudioReceipt).where(MDTAudioReceipt.id.in_(relevant_receipts))))
    job_ids = {receipt.ingestion_job_id for receipt in receipts if receipt.ingestion_job_id is not None}
    jobs = list(db.scalars(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id.in_(job_ids)))) if job_ids else []
    statuses = {job.id: job.status for job in jobs}
    if any(status is TranscriptIngestionJobStatus.failed for status in statuses.values()):
        return "failed_transcription", next(
            job.id for job in jobs if job.status is TranscriptIngestionJobStatus.failed
        )
    if (len(statuses) != len(job_ids)
            or any(status not in {TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied}
                   for status in statuses.values())
            or any(receipt.ingestion_job_id is None for receipt in receipts)):
        blocked = next((job.id for job in jobs if job.status not in {
            TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied,
        }), None)
        if blocked is None:
            blocked = next((receipt.ingestion_job_id for receipt in receipts
                            if receipt.ingestion_job_id is not None and receipt.ingestion_job_id not in statuses), None)
        return "transcription_unresolved", blocked
    missing_result = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.id.in_(relevant_receipts),
        ~select(MDTTranscriptionResult.id).where(
            MDTTranscriptionResult.receipt_id == MDTAudioReceipt.id).exists(),
    ).limit(1))
    if missing_result is not None:
        return "transcription_unresolved", missing_result.ingestion_job_id
    return None, None


def patient_transcription_completeness(db: Session, *, meeting_id: UUID, patient_id: UUID) -> str | None:
    """Compatibility projection of the patient-wide transcription state."""
    return patient_transcription_issue(db, meeting_id=meeting_id, patient_id=patient_id)[0]


def _lock_intent_with_room(db: Session, *, intent_id: UUID) -> MDTGenerationIntent | None:
    """Lock User, transcript root, meeting, then intent in canonical order."""
    hint = db.get(MDTGenerationIntent, intent_id)
    if hint is None:
        return None
    meeting = db.get(MDTMeeting, hint.meeting_id)
    if meeting is None:
        return db.scalar(select(MDTGenerationIntent).where(
            MDTGenerationIntent.id == intent_id,
        ).with_for_update())
    from app.models import Transcript
    root_hint = db.get(Transcript, meeting.transcript_id)
    if root_hint is None:
        return db.scalar(select(MDTGenerationIntent).where(
            MDTGenerationIntent.id == intent_id,
        ).with_for_update())
    owner = db.scalar(select(User).where(User.id == root_hint.owner_user_id).with_for_update()
                      .execution_options(populate_existing=True))
    if owner is None:
        return db.scalar(select(MDTGenerationIntent).where(
            MDTGenerationIntent.id == intent_id,
        ).with_for_update())
    from app.services.mdt_rooms import _meeting_scope
    _root, scoped = _meeting_scope(db, owner=owner, transcript_id=meeting.transcript_id, lock=True)
    if scoped.id != meeting.id:
        return None
    return db.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.id == intent_id,
    ).with_for_update().execution_options(populate_existing=True))


def reconcile_due_mdt_generation_intents(db: Session, *, batch_size: int = 50,
                                         now: datetime | None = None) -> int:
    """Claim safe intents after capture boundaries and transcription are proven complete."""
    instant = now or utcnow()
    claimed_ids = list(db.scalars(select(MDTGenerationIntent.id).where(
        MDTGenerationIntent.state == "claimed",
        MDTGenerationIntent.draft_id.is_not(None),
    ).order_by(MDTGenerationIntent.meeting_id, MDTGenerationIntent.id).limit(batch_size)))
    for intent_id in claimed_ids:
        db.commit()
        try:
            intent = _lock_intent_with_room(db, intent_id=intent_id)
        except AppError:
            db.rollback()
            intent = db.scalar(select(MDTGenerationIntent).where(
                MDTGenerationIntent.id == intent_id,
                MDTGenerationIntent.state == "claimed",
            ).with_for_update())
            if intent is not None:
                _set_intent(intent, state="cancelled", reason="meeting_unavailable", now=instant)
                db.commit()
            continue
        if intent is None:
            unavailable = db.scalar(select(MDTGenerationIntent).where(
                MDTGenerationIntent.id == intent_id,
                MDTGenerationIntent.state == "claimed",
            ).with_for_update())
            if unavailable is not None:
                _set_intent(unavailable, state="cancelled", reason="meeting_unavailable", now=instant)
                db.commit()
            continue
        if intent.state != "claimed" or intent.draft_id is None:
            continue
        document = db.get(GeneratedDocument, intent.draft_id)
        if document is None or document.retention_expires_at <= instant:
            _set_intent(intent, state="cancelled", reason="draft_unavailable", now=instant)
        elif document.status is GeneratedDocumentStatus.ready:
            _set_intent(intent, state="completed", reason=None, now=instant)
        elif document.status is GeneratedDocumentStatus.failed:
            _set_intent(intent, state="held", reason="draft_generation_failed", now=instant)
        db.commit()
    intent_ids = list(db.scalars(select(MDTGenerationIntent.id).where(
        MDTGenerationIntent.state.in_(("pending", "waiting")),
        MDTGenerationIntent.due_at <= instant,
    ).order_by(MDTGenerationIntent.meeting_id, MDTGenerationIntent.due_at, MDTGenerationIntent.id)
      .limit(batch_size)))
    processed = 0
    dispatch_ids: list[UUID] = []
    for intent_id in intent_ids:
        # A later per-intent failure must never roll back earlier held or
        # completed outcomes from this scheduler batch.
        db.commit()
        try:
            intent = _lock_intent_with_room(db, intent_id=intent_id)
        except AppError:
            db.rollback()
            intent = db.scalar(select(MDTGenerationIntent).where(
                MDTGenerationIntent.id == intent_id,
                MDTGenerationIntent.state.in_(("pending", "waiting")),
            ).with_for_update())
            if intent is not None:
                _set_intent(intent, state="cancelled", reason="meeting_unavailable", now=instant)
                db.commit()
            continue
        if intent is None:
            unavailable = db.scalar(select(MDTGenerationIntent).where(
                MDTGenerationIntent.id == intent_id,
                MDTGenerationIntent.state.in_(("pending", "waiting")),
            ).with_for_update())
            if unavailable is not None:
                _set_intent(unavailable, state="cancelled", reason="meeting_unavailable", now=instant)
                db.commit()
            continue
        if intent.state not in {"pending", "waiting"} or intent.due_at > instant:
            continue
        meeting = db.get(MDTMeeting, intent.meeting_id)
        if meeting is None:
            _set_intent(intent, state="cancelled", reason="meeting_unavailable", now=instant)
            processed += 1
            db.commit()
            continue
        # Resolve the exact switch event under its persisted event order.
        switch = db.scalar(select(MDTPatientSwitchEvent).where(
            MDTPatientSwitchEvent.meeting_id == intent.meeting_id,
            MDTPatientSwitchEvent.event_order == intent.capture_interval_order,
        ))
        if switch is None or switch.undone_at is not None:
            _set_intent(intent, state="cancelled", reason="switch_corrected", now=instant)
            processed += 1
            db.commit()
            continue
        patient_incomplete, blocked_job_id = patient_transcription_issue(
            db, meeting_id=intent.meeting_id, patient_id=intent.patient_id,
        )
        if patient_incomplete is not None:
            timed_out = instant - intent.created_at >= INTENT_WAIT_LIMIT
            if patient_incomplete == "failed_transcription" or timed_out:
                _set_intent(intent, state="held", reason=patient_incomplete, now=instant)
            else:
                _set_intent(intent, state="waiting", reason="transcription_pending", now=instant)
            intent.blocked_job_id = blocked_job_id
            processed += 1
            db.commit()
            continue
        previous = db.scalar(select(MDTPatientSwitchEvent).where(
            MDTPatientSwitchEvent.meeting_id == intent.meeting_id,
            MDTPatientSwitchEvent.event_order < switch.event_order,
            MDTPatientSwitchEvent.selected_patient_id == intent.patient_id,
            MDTPatientSwitchEvent.undone_at.is_(None),
        ).order_by(MDTPatientSwitchEvent.event_order.desc()).limit(1))
        interval_start = previous.selected_at if previous is not None else switch.selected_at
        windows = list(db.scalars(select(MDTCaptureWindow).where(
            MDTCaptureWindow.meeting_id == intent.meeting_id,
            MDTCaptureWindow.authorized_at <= switch.selected_at,
            (MDTCaptureWindow.ended_at.is_(None) | (MDTCaptureWindow.ended_at >= interval_start)),
        )))
        if any(window.clock_regressed or (window.ended_at is not None and window.finalization_outcome != "confirmed")
               for window in windows):
            _set_intent(intent, state="held", reason="unconfirmed_capture_tail", now=instant)
            processed += 1
            db.commit()
            continue
        boundary_waiting = False
        boundary_gap = False
        from app.models import Transcript
        root_for_proof = db.get(Transcript, meeting.transcript_id)
        if root_for_proof is None:
            _set_intent(intent, state="cancelled", reason="meeting_unavailable", now=instant)
            processed += 1
            db.commit()
            continue
        for window in windows:
            # Closed, confirmed sources prove their endpoint. An open source
            # needs a verified accepted span that has progressed through the
            # departure boundary before its transcription can be considered.
            if window.ended_at is not None and window.ended_at >= switch.selected_at:
                continue
            if window.ended_at is not None and window.ended_at < switch.selected_at:
                continue
            crossing = list(db.scalars(select(MDTAudioReceipt).where(
                MDTAudioReceipt.capture_window_id == window.id,
                MDTAudioReceipt.coverage_first_earliest_at <= switch.selected_at,
                MDTAudioReceipt.coverage_last_latest_at >= switch.selected_at,
            ).order_by(MDTAudioReceipt.sequence_no.desc()).limit(2)))
            proven = [receipt for receipt in crossing
                      if _is_verified_timing_evidence_shape(receipt.timing_evidence_json)
                      and _verify_timing_evidence_fingerprint(
                          db, owner_user_id=root_for_proof.owner_user_id, receipt=receipt)]
            if not proven:
                boundary_waiting = True
            elif any(receipt.gap_json for receipt in proven):
                boundary_gap = True
        if boundary_gap:
            _set_intent(intent, state="held", reason="recording_gap", now=instant)
            processed += 1
            db.commit()
            continue
        if boundary_waiting:
            if instant - intent.created_at >= INTENT_WAIT_LIMIT:
                _set_intent(intent, state="held", reason="source_boundary_unconfirmed", now=instant)
            else:
                _set_intent(intent, state="waiting", reason="source_boundary_unconfirmed", now=instant)
            processed += 1
            db.commit()
            continue
        receipt_ids = list(db.scalars(select(MDTAudioReceipt.ingestion_job_id).where(
            MDTAudioReceipt.meeting_id == intent.meeting_id,
            MDTAudioReceipt.capture_window_id.in_([window.id for window in windows]) if windows else False,
            MDTAudioReceipt.coverage_first_earliest_at <= switch.selected_at,
            or_(MDTAudioReceipt.coverage_last_latest_at >= interval_start,
                MDTAudioReceipt.coverage_last_latest_at.is_(None)),
        )))
        job_ids = [item for item in receipt_ids if item is not None]
        jobs = list(db.scalars(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id.in_(job_ids)))) if job_ids else []
        statuses = {job.id: job.status for job in jobs}
        failed = any(status is TranscriptIngestionJobStatus.failed for status in statuses.values())
        unresolved = any(status not in {TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied}
                         for status in statuses.values()) or len(statuses) != len(job_ids)
        if failed:
            failed_job_id = next((job.id for job in jobs if job.status is TranscriptIngestionJobStatus.failed), None)
            _set_intent(intent, state="held", reason="failed_transcription", now=instant)
            intent.blocked_job_id = failed_job_id
            processed += 1
            db.commit()
            continue
        if unresolved:
            reason = "transcription_unresolved" if instant - intent.created_at >= INTENT_WAIT_LIMIT else "transcription_pending"
            _set_intent(intent, state="held" if reason == "transcription_unresolved" else "waiting",
                        reason=reason, now=instant)
            intent.blocked_job_id = next((job.id for job in jobs if job.status not in {TranscriptIngestionJobStatus.completed, TranscriptIngestionJobStatus.applied}), None)
            processed += 1
            db.commit()
            continue
        missing_result = db.scalar(select(MDTAudioReceipt.id).where(
            MDTAudioReceipt.meeting_id == intent.meeting_id,
            MDTAudioReceipt.capture_window_id.in_([window.id for window in windows]) if windows else False,
            MDTAudioReceipt.coverage_first_earliest_at <= switch.selected_at,
            or_(MDTAudioReceipt.coverage_last_latest_at >= interval_start,
                MDTAudioReceipt.coverage_last_latest_at.is_(None)),
            ~select(MDTTranscriptionResult.id).where(MDTTranscriptionResult.receipt_id == MDTAudioReceipt.id).exists(),
        ).limit(1))
        if missing_result is not None:
            reason = "transcription_unresolved" if instant - intent.created_at >= INTENT_WAIT_LIMIT else "transcription_pending"
            _set_intent(intent, state="held" if reason == "transcription_unresolved" else "waiting", reason=reason, now=instant)
            processed += 1
            db.commit()
            continue
        # The generation queue consumes this intent atomically with snapshot,
        # quota reservation, document and outbox creation.
        intent.state = "waiting"
        intent.reason = None
        intent.updated_at = instant
        db.flush()
        from app.services.mdt_generation import queue_mdt_patient_draft
        root = db.get(Transcript, meeting.transcript_id)
        owner = db.get(User, root.owner_user_id) if root is not None else None
        if owner is None:
            _set_intent(intent, state="cancelled", reason="owner_unavailable", now=instant)
            db.commit()
        else:
            try:
                document = queue_mdt_patient_draft(
                    db, owner, transcript_id=meeting.transcript_id, meeting_id=meeting.id,
                    patient_id=intent.patient_id, controller_epoch=None,
                    automatic_intent_id=intent.id,
                )
                if document.celery_task_id:
                    dispatch_ids.append(UUID(str(document.celery_task_id)))
            except AppError as exc:
                db.rollback()
                fresh = db.scalar(select(MDTGenerationIntent).where(
                    MDTGenerationIntent.id == intent.id,
                    MDTGenerationIntent.state.in_(("pending", "waiting")),
                ).with_for_update())
                if fresh is not None:
                    if exc.code == "mdt_snapshot_source_empty":
                        _set_intent(fresh, state="cancelled", reason="no_assigned_source", now=instant)
                    elif exc.code in {"mdt_template_unavailable", "mdt_template_required"}:
                        _set_intent(fresh, state="held", reason="template_unavailable", now=instant)
                    else:
                        _set_intent(fresh, state="waiting", reason="generation_retry", now=instant)
                    db.commit()
                processed += 1
                continue
            except Exception:
                db.rollback()
                # Bounded retry with no exception details in worker logs.
                fresh = db.scalar(select(MDTGenerationIntent).where(
                    MDTGenerationIntent.id == intent.id,
                    MDTGenerationIntent.state.in_(("pending", "waiting")),
                ).with_for_update())
                if fresh is not None:
                    _set_intent(fresh, state="waiting", reason="generation_retry", now=instant)
                    db.commit()
                processed += 1
                continue
        processed += 1
    db.commit()
    from app.services.task_outbox import try_publish_task_dispatch_safely
    for dispatch_id in dispatch_ids:
        try_publish_task_dispatch_safely(dispatch_id)
    return processed
