"""Bounded, content-free capture-window lifecycle helpers.

Helpers only flush; the caller owns the transaction and must already hold the
canonical meeting/source lifecycle locks.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models_mdt_capture import MDTAudioReceipt
from app.models_mdt_coverage import MDTCaptureWindow

MAX_CAPTURE_WINDOWS_PER_MEETING = 4096


def _now(value: datetime | None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise AppError(422, "mdt_capture_completion_invalid", "Capture completion is invalid")
    return current.astimezone(timezone.utc)


def _tail_positions_match(window: MDTCaptureWindow, receipt: MDTAudioReceipt, *,
                          receipt_id: UUID, sequence_no: int,
                          sample_end: int, final_frame: int) -> bool:
    receipt_last_frame = max((span.get("timeline_end_frame") for span in receipt.timing_spans_json
                              if isinstance(span, dict) and type(span.get("timeline_end_frame")) is int), default=None)
    persisted = (receipt.id, receipt.sequence_no, receipt.first_sample_offset + receipt.sample_count, receipt_last_frame)
    expected = (window.last_receipt_id, window.last_sequence_no, window.last_sample_end, window.last_frame)
    supplied = (receipt_id, sequence_no, sample_end, final_frame)
    return all(value is not None for value in expected) and expected == persisted == supplied


def close_capture_windows(
    db: Session, *, meeting_id: UUID, source_id: UUID | None = None,
    reason: str, ended_at: datetime, observed_at: datetime | None = None,
) -> int:
    if reason not in {"reconnected", "paused", "stopped", "completed", "closed", "host_disconnected", "muted", "revoked", "lease_expired", "source_removed"}:
        raise ValueError("invalid capture-window terminal reason")
    observed = observed_at or datetime.now(timezone.utc)
    query = select(MDTCaptureWindow).where(
        MDTCaptureWindow.meeting_id == meeting_id,
        MDTCaptureWindow.ended_at.is_(None),
        MDTCaptureWindow.terminal_reason.is_(None),
    )
    if source_id is not None:
        query = query.where(MDTCaptureWindow.source_id == source_id)
    rows = db.scalars(query.with_for_update().execution_options(populate_existing=True)).all()
    for row in rows:
        row.ended_at = ended_at
        row.terminal_reason = reason
        row.clock_regressed = ended_at < row.authorized_at
        row.end_observed_at = observed
        if row.finalization_outcome != "confirmed":
            row.finalization_outcome = "incomplete"
    if rows:
        db.flush()
    return len(rows)


def bind_accepted_receipt(
    db: Session, *, window: MDTCaptureWindow, receipt: MDTAudioReceipt,
) -> None:
    if window.ended_at is not None or window.terminal_reason is not None or window.clock_regressed or receipt.capture_epoch != window.capture_epoch:
        raise AppError(409, "mdt_capture_window_ended", "Capture window is no longer accepting audio")
    frames = [span.get("timeline_end_frame") for span in receipt.timing_spans_json if isinstance(span, dict) and type(span.get("timeline_end_frame")) is int]
    first_frame = min((span.get("timeline_start_frame") for span in receipt.timing_spans_json if isinstance(span, dict) and type(span.get("timeline_start_frame")) is int), default=None)
    last_frame = max(frames, default=None)
    if window.first_receipt_id is None:
        window.first_receipt_id = receipt.id
        window.first_sequence_no = receipt.sequence_no
        window.first_sample_offset = receipt.first_sample_offset
        window.first_frame = first_frame
    window.last_receipt_id = receipt.id
    window.last_sequence_no = receipt.sequence_no
    window.last_sample_end = receipt.first_sample_offset + receipt.sample_count
    window.last_frame = last_frame
    receipt.capture_window_id = window.id
    db.flush()


def window_for_generation(db: Session, *, generation_id: UUID, source_id: UUID, meeting_id: UUID) -> MDTCaptureWindow | None:
    return db.scalar(select(MDTCaptureWindow).where(
        MDTCaptureWindow.id == generation_id,
        MDTCaptureWindow.source_id == source_id,
        MDTCaptureWindow.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))


def complete_capture_window(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, generation_id: UUID, last_receipt_id: UUID,
    sequence_no: int, source_sample_end: int, final_frame: int,
    actor_user_id: UUID | None = None, controller_epoch: int | None = None,
    guest: object | None = None, now: datetime | None = None,
) -> dict[str, object]:
    """Confirm only the exact accepted tail while current capture auth is live."""
    from app.services.mdt_capture import assert_mdt_source_capture_allowed
    from app.models_mdt_capture import MDTAudioReceipt
    from app.models_mdt_source_connection import MDTSourceConnection

    assert_mdt_source_capture_allowed(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=now,
    )
    current = _now(now)
    assert_mdt_source_capture_allowed(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=current,
    )
    connection = db.scalar(select(MDTSourceConnection).where(
        MDTSourceConnection.source_id == source_id,
        MDTSourceConnection.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    window = window_for_generation(db, generation_id=generation_id, source_id=source_id, meeting_id=meeting_id)
    if (window is None or window.transcript_id != transcript_id or window.capture_epoch != capture_epoch
            or connection is None or connection.generation_id != generation_id
            or connection.capture_epoch != capture_epoch):
        raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
    confirmed = window.finalization_outcome == "confirmed"
    if (window.ended_at is not None or window.terminal_reason is not None or window.clock_regressed) and not confirmed:
        raise AppError(409, "mdt_capture_window_ended", "Capture window is no longer accepting completion")
    if window.last_receipt_id is None:
        raise AppError(409, "mdt_capture_completion_empty", "Capture has no accepted audio to confirm")
    receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.id == window.last_receipt_id,
        MDTAudioReceipt.capture_window_id == window.id,
        MDTAudioReceipt.source_id == source_id,
        MDTAudioReceipt.meeting_id == meeting_id,
        MDTAudioReceipt.capture_epoch == capture_epoch,
        MDTAudioReceipt.sequence_no == window.last_sequence_no,
    ).with_for_update().execution_options(populate_existing=True))
    if receipt is None:
        raise AppError(409, "mdt_capture_completion_stale", "Capture completion does not match the accepted audio tail")
    if not _tail_positions_match(
        window, receipt, receipt_id=last_receipt_id, sequence_no=sequence_no,
        sample_end=source_sample_end, final_frame=final_frame,
    ):
        raise AppError(409, "mdt_capture_completion_stale", "Capture completion does not match the accepted audio tail")
    current = _now(now)
    if current < window.authorized_at or current < receipt.created_at:
        raise AppError(409, "mdt_clock_regression", "Capture completion clock moved backwards")
    assert_mdt_source_capture_allowed(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=current,
    )
    if confirmed:
        return {"source_generation_id": window.id, "finalization_outcome": "confirmed", "duplicate": True}
    window.ended_at = current
    window.end_observed_at = current
    window.terminal_reason = "completed"
    window.finalization_outcome = "confirmed"
    window.finalized_at = current
    db.flush()
    return {"source_generation_id": window.id, "finalization_outcome": "confirmed", "duplicate": False}


def create_capture_window(db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int, authorized_at: datetime) -> MDTCaptureWindow:
    ensure_window_capacity(db, meeting_id=meeting_id)
    row = MDTCaptureWindow(
        id=uuid4(), transcript_id=transcript_id, meeting_id=meeting_id,
        source_id=source_id, capture_epoch=capture_epoch, authorized_at=authorized_at,
    )
    db.add(row)
    db.flush()
    return row


def ensure_window_capacity(db: Session, *, meeting_id: UUID) -> None:
    count = db.scalar(select(func.count()).select_from(MDTCaptureWindow).where(MDTCaptureWindow.meeting_id == meeting_id)) or 0
    if count >= MAX_CAPTURE_WINDOWS_PER_MEETING:
        raise AppError(409, "mdt_capture_window_limit", "Meeting capture history has reached its limit")
