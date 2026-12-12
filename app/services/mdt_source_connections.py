"""Caller-transaction-owned source transport generation lifecycle.

This module creates no audio and exposes no bearer credentials. A generation
UUID is meaningful only with the exact source, room, capture epoch, and live
authorization supplied again to ``assert_mdt_source_connection``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_clock import MDTClockChallenge
from app.models_mdt_control import MDTControlState
from app.models_mdt_source_connection import MDTSourceConnection
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_capture import MDT_MAX_SAMPLE_OFFSET, assert_mdt_source_capture_allowed
from app.services.mdt_capture_windows import close_capture_windows, create_capture_window, ensure_window_capacity
from app.services.mdt_capture_windows import window_for_generation
from app.models_mdt import MDTMeeting


def _now(value: datetime | None) -> datetime:
    result = value if value is not None else datetime.now(timezone.utc)
    if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
        raise AppError(422, "mdt_source_generation_invalid", "Capture source connection is invalid")
    return result.astimezone(timezone.utc)


def _source_gate(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None, controller_epoch: int | None,
    guest: AuthorizedGuest | None, now: datetime | None,
) -> None:
    assert_mdt_source_capture_allowed(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=now,
    )


def _projection(row: MDTSourceConnection) -> dict[str, object]:
    return {
        "source_id": row.source_id,
        "meeting_id": row.meeting_id,
        "generation_id": row.generation_id,
        "capture_epoch": row.capture_epoch,
        "activated_at": row.activated_at,
        "first_timeline_frame": row.first_timeline_frame,
        "next_sequence_no": row.next_sequence_no,
        "next_sample_offset": row.next_sample_offset,
    }


def open_mdt_source_connection(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Replace this source's active generation while the capture gate is live.

    Caller owns commit/rollback. Sequence numbers are local to the global
    capture epoch; durable source sample offsets continue across epochs. The
    frame floor is epoch-local and prevents overlap with accepted ranges and
    acknowledged clock high-water marks.
    """
    if type(capture_epoch) is not int or capture_epoch < 1:
        raise AppError(409, "mdt_capture_not_accepting", "MDT capture is not accepting data")
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=now,
    )
    # The gate retained canonical root/room/control/source locks. Sample the
    # activation time only now, and account for all locked lifecycle barriers.
    current = _now(now)
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=current,
    )
    source = db.scalar(select(MDTSource).where(
        MDTSource.id == source_id,
        MDTSource.meeting_id == meeting_id,
    ))
    state = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ))
    if source is None or state is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    barriers = [value for value in (source.updated_at, state.updated_at, state.recording_started_at) if value is not None]
    if barriers and current < max(_now(value) for value in barriers):
        raise AppError(409, "mdt_clock_regression", "Capture source clock moved backwards")

    row = db.scalar(select(MDTSourceConnection).where(
        MDTSourceConnection.source_id == source_id,
        MDTSourceConnection.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    # The row lock may have waited behind replacement/control work. Recheck
    # authorization and its lease using a fresh clock after acquiring it.
    current = _now(now)
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=current,
    )
    if current < max(_now(value) for value in barriers):
        raise AppError(409, "mdt_clock_regression", "Capture source clock moved backwards")
    if row is not None and current < row.activated_at:
        raise AppError(409, "mdt_clock_regression", "Capture source clock moved backwards")

    latest_epoch_receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.source_id == source_id,
        MDTAudioReceipt.capture_epoch == capture_epoch,
    ).order_by(MDTAudioReceipt.sequence_no.desc()).limit(1))
    last_spans = (
        latest_epoch_receipt.timing_spans_json
        if latest_epoch_receipt is not None and isinstance(latest_epoch_receipt.timing_spans_json, list)
        else []
    )
    timeline_end = max((
        span.get("timeline_end_frame", 0)
        for span in last_spans
        if isinstance(span, dict) and type(span.get("timeline_end_frame")) is int
    ), default=0)
    high_water = db.scalar(select(MDTClockChallenge.frame).where(
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.meeting_id == meeting_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
        MDTClockChallenge.acknowledged_at.is_not(None),
        MDTClockChallenge.frame.is_not(None),
    ).order_by(MDTClockChallenge.frame.desc()).limit(1))
    first_frame = max(timeline_end, int(high_water) + 1 if high_water is not None else 0)
    if first_frame > MDT_MAX_SAMPLE_OFFSET:
        raise AppError(409, "mdt_capture_range_invalid", "Capture source clock is unavailable")

    last_source_receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.source_id == source_id,
    ).order_by(
        MDTAudioReceipt.capture_epoch.desc(),
        MDTAudioReceipt.sequence_no.desc(),
    ).limit(1))
    next_sample_offset = (
        last_source_receipt.first_sample_offset + last_source_receipt.sample_count
        if last_source_receipt is not None else 0
    )
    if next_sample_offset > MDT_MAX_SAMPLE_OFFSET:
        raise AppError(409, "mdt_capture_range_invalid", "Capture source clock is unavailable")
    next_sequence_no = latest_epoch_receipt.sequence_no + 1 if latest_epoch_receipt is not None else 0
    if next_sequence_no > 100_000:
        raise AppError(409, "mdt_capture_range_invalid", "Capture source clock is unavailable")

    generation_id = uuid4()
    # Preserve every prior generation as bounded content-free history. The
    # gate above holds the same room/source locks used by receipt acceptance.
    meeting = db.scalar(select(MDTMeeting).where(MDTMeeting.id == meeting_id))
    if meeting is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    ensure_window_capacity(db, meeting_id=meeting_id)
    close_capture_windows(
        db, meeting_id=meeting_id, source_id=source_id, reason="reconnected",
        ended_at=current, observed_at=current,
    )
    window = create_capture_window(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_id=source_id, capture_epoch=capture_epoch, authorized_at=current,
    )
    generation_id = window.id
    previous_activation = row.activated_at if row is not None else None
    if row is None:
        row = MDTSourceConnection(source_id=source_id, meeting_id=meeting_id)
        db.add(row)
    row.generation_id = generation_id
    row.capture_epoch = capture_epoch
    row.activated_at = current
    row.previous_activated_at = previous_activation
    row.first_timeline_frame = first_frame
    row.next_sequence_no = next_sequence_no
    row.next_sample_offset = next_sample_offset
    db.flush()
    final_now = _now(now)
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=final_now,
    )
    if final_now < current or final_now < row.activated_at:
        raise AppError(409, "mdt_clock_regression", "Capture source clock moved backwards")
    return _projection(row)


def assert_mdt_source_connection(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, generation_id: UUID, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    now: datetime | None = None,
) -> MDTSourceConnection:
    """Recheck live authorization and fence any replaced/stale generation.

    Intended for later transport acceptance and clock-challenge issuance. It
    neither commits nor rolls back the caller transaction.
    """
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=now,
    )
    current = _now(now)
    _source_gate(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=current,
    )
    row = db.scalar(select(MDTSourceConnection).where(
        MDTSourceConnection.source_id == source_id,
        MDTSourceConnection.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if (row is None or row.generation_id != generation_id
            or row.capture_epoch != capture_epoch or current < row.activated_at):
        raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
    window = window_for_generation(db, generation_id=generation_id, source_id=source_id, meeting_id=meeting_id)
    if window is None:
        meeting = db.scalar(select(MDTMeeting).where(MDTMeeting.id == meeting_id))
        if meeting is None or meeting.capture_coverage_version is not None:
            raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
        # Pre-upgrade meetings remain explicitly unknown. Preserve an existing
        # generation without inventing its missing historical boundary.
        return row
    if window.ended_at is not None or window.terminal_reason is not None or window.clock_regressed:
        raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
    return row
