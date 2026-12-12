"""Restamp living consultation scope without changing historical attribution.

The caller serializes transfers and admissions by locking the owner and commits
this work in the same transaction as the membership change.
"""
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import (
    ConsultationProblemPlan, DetectedPiiDismissal, PostConsultationDictation,
    PostConsultationDictationSegment, Transcript, TranscriptManualPiiEntity, User,
)
from app.models_team_transfer import ConsultationFormerTeam


def move_consultation_scope(
    db: Session, *, owner: User, source_team_id: UUID,
    destination_team_id: UUID, now: datetime,
) -> None:
    """Move owned roots and mutable source rows; flush only, never commit."""
    roots = db.scalars(select(Transcript).where(
        Transcript.owner_user_id == owner.id,
        Transcript.team_id == source_team_id,
    ).with_for_update()).all()
    root_ids = [root.id for root in roots]
    if not root_ids:
        return
    # MDT invitations and browser credentials are single-room admission grants.
    # Revoke them in this transfer transaction while the owner/root locks are
    # held, so a later return to the former team cannot revive old access.
    from app.models_mdt import MDTMeeting
    from app.models_mdt_access import MDTInvitation, MDTRoomCredential, MDTWaitingEntry
    from app.models_mdt_capture import MDTSource
    from app.services.mdt_capture_windows import close_capture_windows

    meetings = db.scalars(select(MDTMeeting).where(
        MDTMeeting.transcript_id.in_(root_ids),
    ).order_by(MDTMeeting.id).with_for_update()).all()
    for meeting in meetings:
        sources = db.scalars(select(MDTSource).where(
            MDTSource.meeting_id == meeting.id,
            MDTSource.source_kind == "participant",
        ).order_by(MDTSource.id).with_for_update()).all()
        for source in sources:
            close_capture_windows(
                db, meeting_id=meeting.id, source_id=source.id,
                reason="revoked", ended_at=now,
            )

    meeting_ids = select(MDTMeeting.id).where(MDTMeeting.transcript_id.in_(root_ids))
    db.execute(update(MDTInvitation).where(
        MDTInvitation.meeting_id.in_(meeting_ids),
        MDTInvitation.status == "active",
    ).values(status="revoked", revoked_at=now))
    db.execute(update(MDTRoomCredential).where(
        MDTRoomCredential.meeting_id.in_(meeting_ids),
        MDTRoomCredential.revoked_at.is_(None),
    ).values(revoked_at=now))
    db.execute(update(MDTWaitingEntry).where(
        MDTWaitingEntry.meeting_id.in_(meeting_ids),
        MDTWaitingEntry.status.in_(("waiting", "approved")),
    ).values(status="revoked", updated_at=now))

    existing = set(db.scalars(select(ConsultationFormerTeam.transcript_id).where(
        ConsultationFormerTeam.transcript_id.in_(root_ids),
        ConsultationFormerTeam.team_id == source_team_id,
    )).all())
    for root in roots:
        if root.id not in existing:
            db.add(ConsultationFormerTeam(transcript_id=root.id, team_id=source_team_id))
        root.team_id = destination_team_id
        root.last_team_transfer_at = now

    for model in (TranscriptManualPiiEntity, DetectedPiiDismissal, ConsultationProblemPlan, PostConsultationDictation):
        db.execute(update(model).where(
            model.owner_user_id == owner.id,
            model.transcript_id.in_(root_ids),
            model.team_id == source_team_id,
        ).values(team_id=destination_team_id))
    dictation_ids = select(PostConsultationDictation.id).where(
        PostConsultationDictation.owner_user_id == owner.id,
        PostConsultationDictation.transcript_id.in_(root_ids),
    )
    db.execute(update(PostConsultationDictationSegment).where(
        PostConsultationDictationSegment.owner_user_id == owner.id,
        PostConsultationDictationSegment.post_consultation_dictation_id.in_(dictation_ids),
        PostConsultationDictationSegment.team_id == source_team_id,
    ).values(team_id=destination_team_id))
    db.flush()


def provider_scope_lock_key(owner_user_id: UUID) -> int:
    """Shared key for provider I/O and the transfer's exclusive fence."""
    return int.from_bytes(sha256(b"openscribe:transfer-provider:" + owner_user_id.bytes).digest()[:8], byteorder="big", signed=True)


from contextlib import contextmanager
from sqlalchemy import text
from app.errors import AppError


@contextmanager
def provider_scope_guard(db: Session, *, owner_user_id: UUID):
    """Hold a session-level shared fence across commits and remote provider I/O."""
    key = provider_scope_lock_key(owner_user_id)
    active = db.info.setdefault("transfer_provider_guards", set())
    if key in active or db.get_bind().dialect.name != "postgresql":
        yield
        return
    bind = db.get_bind()
    engine = bind.engine if hasattr(bind, "engine") else bind
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        acquired = bool(connection.scalar(text("SELECT pg_try_advisory_lock_shared(:key)"), {"key": key}))
        if not acquired:
            raise AppError(409, "team_transfer_pending", "A team transfer is in progress")
        active.add(key)
        yield
    finally:
        active.discard(key)
        try:
            if acquired:
                released = connection.scalar(text("SELECT pg_advisory_unlock_shared(:key)"), {"key": key})
                if not released:
                    connection.invalidate()
        except Exception:
            connection.invalidate()
            raise
        finally:
            connection.close()
