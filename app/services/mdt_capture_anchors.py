"""Caller-transaction-owned MDT source clock challenge persistence.

Every operation uses the ordinary MDT source capture gate, which locks and
checks the owner/root/meeting/control/source scope, current capture epoch,
retention, host lease or same-transaction guest admission, and both mute flags.
The caller commits an issued challenge before returning its opaque ID to a
client. No operation commits or rolls back the caller's transaction.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models_mdt_clock import MDTClockChallenge
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_capture import MDT_MAX_SAMPLE_OFFSET, assert_mdt_source_capture_allowed
from app.services.mdt_capture_clock import (
    MAX_ANCHOR_AGE,
    MAX_CLOCK_ANCHORS,
    MAX_HANDSHAKE_RTT,
    MDTClockAnchor,
    validate_mdt_clock_anchor_chain,
)
from app.services.mdt_source_connections import assert_mdt_source_connection


def _now(value: datetime | None) -> datetime:
    result = value if value is not None else datetime.now(timezone.utc)
    if not isinstance(result, datetime) or result.tzinfo is None or result.utcoffset() is None:
        raise AppError(422, "mdt_clock_invalid", "Capture clock verification failed")
    return result.astimezone(timezone.utc)


def _source_gate(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None, controller_epoch: int | None,
    guest: AuthorizedGuest | None, now: datetime | None,
    source_generation_id: UUID | None = None,
) -> int | None:
    if source_generation_id is not None:
        connection = assert_mdt_source_connection(
            db, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=source_id, capture_epoch=capture_epoch,
            generation_id=source_generation_id, actor_user_id=actor_user_id,
            controller_epoch=controller_epoch, guest=guest, now=now,
        )
        return connection.first_timeline_frame
    assert_mdt_source_capture_allowed(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest, now=now,
    )
    return None


def _identity(
    *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None, controller_epoch: int | None,
    guest: AuthorizedGuest | None, source_generation_id: UUID | None,
) -> dict[str, object]:
    return {
        "transcript_id": transcript_id,
        "meeting_id": meeting_id,
        "source_id": source_id,
        "capture_epoch": capture_epoch,
        "actor_user_id": actor_user_id,
        "controller_epoch": controller_epoch,
        "guest": guest,
        "source_generation_id": source_generation_id,
    }


def issue_mdt_clock_challenge(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    source_generation_id: UUID | None = None,
    now: datetime | None = None,
) -> UUID:
    """Persist a new single-use challenge after pruning stale scope rows.

    Caller must commit before exposing the returned ID. Challenge rows are
    capped at `MAX_CLOCK_ANCHORS` per source and active epoch.
    """
    identity = _identity(
        transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest,
        source_generation_id=source_generation_id,
    )
    _source_gate(db, **identity, now=now)
    prune_now = _now(now)
    calibration_cutoff = prune_now - MAX_ANCHOR_AGE
    challenge_cutoff = prune_now - MAX_HANDSHAKE_RTT
    high_water_id = db.scalar(select(MDTClockChallenge.challenge_id).where(
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
        MDTClockChallenge.acknowledged_at.is_not(None),
        MDTClockChallenge.frame.is_not(None),
    ).order_by(MDTClockChallenge.frame.desc()).limit(1))
    prune_conditions = [
        MDTClockChallenge.capture_epoch != capture_epoch,
        and_(
            MDTClockChallenge.acknowledged_at.is_(None),
            MDTClockChallenge.issued_at <= challenge_cutoff,
        ),
        and_(
            MDTClockChallenge.acknowledged_at.is_not(None),
            MDTClockChallenge.acknowledged_at <= calibration_cutoff,
            MDTClockChallenge.challenge_id != high_water_id,
        ),
    ]
    if source_generation_id is not None:
        prune_conditions.append(and_(
            MDTClockChallenge.acknowledged_at.is_(None),
            or_(
                MDTClockChallenge.source_generation_id.is_(None),
                MDTClockChallenge.source_generation_id != source_generation_id,
            ),
        ))
    db.execute(delete(MDTClockChallenge).where(
        MDTClockChallenge.source_id == source_id,
        or_(*prune_conditions),
    ))
    count_conditions = [
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
    ]
    if source_generation_id is not None:
        count_conditions.append(MDTClockChallenge.source_generation_id == source_generation_id)
    current_count = int(db.scalar(select(func.count()).select_from(MDTClockChallenge).where(
        *count_conditions,
    )) or 0)
    if current_count >= MAX_CLOCK_ANCHORS:
        raise AppError(409, "mdt_clock_anchor_limit", "Clock calibration is temporarily unavailable")

    issued_at = _now(now)
    # Recheck state, lease, retention and mute immediately before creating the
    # row. This uses the same canonical locks retained by the caller.
    _source_gate(db, **identity, now=issued_at)
    row = MDTClockChallenge(
        challenge_id=uuid4(), source_id=source_id, meeting_id=meeting_id,
        capture_epoch=capture_epoch, source_generation_id=source_generation_id,
        issued_at=issued_at,
        acknowledged_at=None, frame=None,
    )
    db.add(row)
    db.flush()
    return row.challenge_id


def acknowledge_mdt_clock_challenge(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, challenge_id: UUID, frame: int,
    actor_user_id: UUID | None = None, controller_epoch: int | None = None,
    guest: AuthorizedGuest | None = None, source_generation_id: UUID | None = None,
    now: datetime | None = None,
) -> MDTClockAnchor:
    """Bind one challenge to a strictly increasing epoch-local frame sample."""
    if (
        not isinstance(challenge_id, UUID)
        or type(frame) is not int or not 0 <= frame <= MDT_MAX_SAMPLE_OFFSET
    ):
        raise AppError(422, "mdt_clock_invalid", "Capture clock verification failed")
    identity = _identity(
        transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest,
        source_generation_id=source_generation_id,
    )
    first_frame = _source_gate(db, **identity, now=now)
    if first_frame is not None and frame < first_frame:
        raise AppError(409, "mdt_clock_frame_conflict", "Capture clock position precedes this microphone connection")
    row = db.scalar(select(MDTClockChallenge).where(
        MDTClockChallenge.challenge_id == challenge_id,
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.meeting_id == meeting_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise AppError(404, "mdt_clock_challenge_not_found", "Clock challenge was not found")
    if row.source_generation_id != source_generation_id:
        raise AppError(409, "mdt_clock_generation_stale", "Clock challenge belongs to an old source connection")
    if row.acknowledged_at is not None or row.frame is not None:
        raise AppError(409, "mdt_clock_challenge_consumed", "Clock challenge has already been used")

    current = _now(now)
    if current < row.issued_at or current - row.issued_at > MAX_HANDSHAKE_RTT:
        raise AppError(409, "mdt_clock_challenge_expired", "Clock challenge has expired")
    prior_frames = db.scalars(select(MDTClockChallenge.frame).where(
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
        MDTClockChallenge.acknowledged_at.is_not(None),
        MDTClockChallenge.frame.is_not(None),
    ).order_by(MDTClockChallenge.frame.asc())).all()
    if prior_frames and frame <= prior_frames[-1]:
        raise AppError(409, "mdt_clock_frame_conflict", "Capture clock position conflicts with prior data")

    # Validate the prospective chain before any candidate is marked acknowledged.
    # Freshen and recheck the live scope after these reads, immediately before
    # mutation and flush.
    calibration_conditions = [
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
        MDTClockChallenge.acknowledged_at.is_not(None),
        MDTClockChallenge.frame.is_not(None),
        MDTClockChallenge.acknowledged_at >= current - MAX_ANCHOR_AGE,
        MDTClockChallenge.issued_at >= current - MAX_ANCHOR_AGE,
    ]
    if source_generation_id is not None:
        calibration_conditions.append(MDTClockChallenge.source_generation_id == source_generation_id)
    existing_rows = db.scalars(select(MDTClockChallenge).where(
        *calibration_conditions,
    ).order_by(MDTClockChallenge.frame.asc())).all()
    current = _now(now)
    if current < row.issued_at or current - row.issued_at > MAX_HANDSHAKE_RTT:
        raise AppError(409, "mdt_clock_challenge_expired", "Clock challenge has expired")
    _source_gate(db, **identity, now=current)
    candidate = MDTClockAnchor(
        source_id=source_id, capture_epoch=capture_epoch, challenge_id=challenge_id,
        issued_at=row.issued_at, acknowledged_at=current, frame=frame,
    )
    anchors = tuple(MDTClockAnchor(
        source_id=item.source_id, capture_epoch=item.capture_epoch,
        challenge_id=item.challenge_id, issued_at=item.issued_at,
        acknowledged_at=item.acknowledged_at, frame=item.frame,
    ) for item in existing_rows) + (candidate,)
    validate_mdt_clock_anchor_chain(
        source_id=source_id, capture_epoch=capture_epoch, anchors=anchors, now=current,
    )
    fresh_current = _now(now)
    if fresh_current < row.issued_at or fresh_current - row.issued_at > MAX_HANDSHAKE_RTT:
        raise AppError(409, "mdt_clock_challenge_expired", "Clock challenge has expired")
    _source_gate(db, **identity, now=fresh_current)
    fresh_rows = tuple(
        item for item in existing_rows
        if item.acknowledged_at >= fresh_current - MAX_ANCHOR_AGE
        and item.issued_at >= fresh_current - MAX_ANCHOR_AGE
    )
    candidate = MDTClockAnchor(
        source_id=source_id, capture_epoch=capture_epoch, challenge_id=challenge_id,
        issued_at=row.issued_at, acknowledged_at=fresh_current, frame=frame,
    )
    validate_mdt_clock_anchor_chain(
        source_id=source_id, capture_epoch=capture_epoch,
        anchors=tuple(MDTClockAnchor(
            source_id=item.source_id, capture_epoch=item.capture_epoch,
            challenge_id=item.challenge_id, issued_at=item.issued_at,
            acknowledged_at=item.acknowledged_at, frame=item.frame,
        ) for item in fresh_rows) + (candidate,),
        now=fresh_current,
    )
    row.acknowledged_at = fresh_current
    row.frame = frame
    db.flush()
    return candidate


def load_mdt_clock_anchors(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    source_generation_id: UUID | None = None,
    now: datetime | None = None,
) -> tuple[MDTClockAnchor, ...]:
    """Load a bounded, source-isolated set of fresh anchors in this transaction."""
    identity = _identity(
        transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        capture_epoch=capture_epoch, actor_user_id=actor_user_id,
        controller_epoch=controller_epoch, guest=guest,
        source_generation_id=source_generation_id,
    )
    _source_gate(db, **identity, now=now)
    current = _now(now)
    _source_gate(db, **identity, now=current)
    anchor_conditions = [
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.meeting_id == meeting_id,
        MDTClockChallenge.capture_epoch == capture_epoch,
        MDTClockChallenge.issued_at >= current - MAX_ANCHOR_AGE,
        MDTClockChallenge.issued_at <= current,
        MDTClockChallenge.acknowledged_at.is_not(None),
        MDTClockChallenge.acknowledged_at >= current - MAX_ANCHOR_AGE,
        MDTClockChallenge.acknowledged_at <= current,
        MDTClockChallenge.frame.is_not(None),
    ]
    if source_generation_id is not None:
        anchor_conditions.append(MDTClockChallenge.source_generation_id == source_generation_id)
    rows = db.scalars(select(MDTClockChallenge).where(
        *anchor_conditions,
    ).order_by(MDTClockChallenge.frame.asc()).limit(MAX_CLOCK_ANCHORS + 1)).all()
    if len(rows) > MAX_CLOCK_ANCHORS:
        raise AppError(409, "mdt_clock_anchor_limit", "Clock calibration is temporarily unavailable")
    anchors = tuple(MDTClockAnchor(
        source_id=row.source_id, capture_epoch=row.capture_epoch,
        challenge_id=row.challenge_id, issued_at=row.issued_at,
        acknowledged_at=row.acknowledged_at, frame=row.frame,
    ) for row in rows)
    if anchors:
        validate_mdt_clock_anchor_chain(
            source_id=source_id, capture_epoch=capture_epoch, anchors=anchors, now=current,
        )
    return anchors
