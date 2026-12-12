"""Owner-scoped leases for browser audio capture that is not server-managed."""
from __future__ import annotations

from datetime import timedelta
from typing import get_args
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    CaptureActivityLease,
    TelehealthCaptureSession,
    TranscriptStreamSession,
    TranscriptStreamStatus,
    User,
    utcnow,
)
from app.schemas.capture_activity import CaptureActivitySource

CAPTURE_LEASE_SECONDS = 45
MAX_CAPTURE_LEASE_SECONDS = 60
LOCAL_CAPTURE_SOURCES = frozenset(get_args(CaptureActivitySource))


def _lock_owner(db: Session, owner_user_id: UUID) -> User:
    owner = db.scalar(
        select(User).where(User.id == owner_user_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if owner is None:
        raise AppError(404, "not_found", "Account not found.")
    return owner


def _assert_admission_open(db: Session, owner_user_id: UUID) -> None:
    from app.services.team_transfer import assert_owner_transfer_admission_open

    assert_owner_transfer_admission_open(db, owner_user_id=owner_user_id)


def begin_capture_activity(
    db: Session,
    *,
    owner_user_id: UUID,
    transcript_id: UUID,
    source: str,
    lease_seconds: int = CAPTURE_LEASE_SECONDS,
) -> CaptureActivityLease:
    """Admit local capture while serialized with transfer and account deletion."""
    if source not in LOCAL_CAPTURE_SOURCES:
        raise AppError(422, "validation_error", "Invalid capture source.")
    if type(lease_seconds) is not int or not 5 <= lease_seconds <= MAX_CAPTURE_LEASE_SECONDS:
        raise AppError(422, "validation_error", "Invalid capture lease duration.")
    owner = _lock_owner(db, owner_user_id)
    _assert_admission_open(db, owner_user_id=owner.id)
    now = utcnow()
    db.execute(delete(CaptureActivityLease).where(
        CaptureActivityLease.owner_user_id == owner.id,
        CaptureActivityLease.lease_expires_at <= now,
    ))
    from app.services.transcripts import get_active_owner_transcript

    get_active_owner_transcript(db, owner, transcript_id=transcript_id)
    assert_no_active_capture(db, owner_user_id=owner.id)
    lease = CaptureActivityLease(
        id=uuid4(), owner_user_id=owner.id, transcript_id=transcript_id, source=source,
        lease_expires_at=now + timedelta(seconds=lease_seconds), created_at=now, updated_at=now,
    )
    db.add(lease)
    db.commit()
    return lease


def _lock_owned_lease(db: Session, *, owner_user_id: UUID, lease_id: UUID) -> CaptureActivityLease:
    lease = db.scalar(
        select(CaptureActivityLease)
        .where(CaptureActivityLease.id == lease_id, CaptureActivityLease.owner_user_id == owner_user_id)
        .with_for_update()
    )
    if lease is None:
        raise AppError(404, "not_found", "Capture activity not found.")
    return lease


def renew_capture_activity(
    db: Session, *, owner_user_id: UUID, lease_id: UUID,
    lease_seconds: int = CAPTURE_LEASE_SECONDS,
) -> CaptureActivityLease:
    if type(lease_seconds) is not int or not 5 <= lease_seconds <= MAX_CAPTURE_LEASE_SECONDS:
        raise AppError(422, "validation_error", "Invalid capture lease duration.")
    _lock_owner(db, owner_user_id)
    _assert_admission_open(db, owner_user_id=owner_user_id)
    lease = _lock_owned_lease(db, owner_user_id=owner_user_id, lease_id=lease_id)
    now = utcnow()
    if lease.lease_expires_at <= now:
        raise AppError(409, "capture_lease_expired", "Capture activity has expired.")
    lease.lease_expires_at = now + timedelta(seconds=lease_seconds)
    lease.updated_at = now
    db.commit()
    return lease


def release_capture_activity(db: Session, *, owner_user_id: UUID, lease_id: UUID) -> None:
    _lock_owner(db, owner_user_id)
    lease = _lock_owned_lease(db, owner_user_id=owner_user_id, lease_id=lease_id)
    db.delete(lease)
    db.commit()


def assert_no_active_capture(
    db: Session, *, owner_user_id: UUID, exclude_mdt_meeting_id: UUID | None = None,
) -> None:
    """Reject while audio is being captured; caller must hold the owner row lock."""
    now = utcnow()
    local_lease = db.scalar(
        select(CaptureActivityLease.id).where(
            CaptureActivityLease.owner_user_id == owner_user_id,
            CaptureActivityLease.lease_expires_at > now,
        ).limit(1)
    )
    if local_lease is not None:
        raise AppError(409, "active_capture", "Stop audio capture before moving or deleting this account.")
    stream = db.scalar(
        select(TranscriptStreamSession.id).where(
            TranscriptStreamSession.owner_user_id == owner_user_id,
            TranscriptStreamSession.status == TranscriptStreamStatus.active,
            TranscriptStreamSession.lease_expires_at > now,
        ).limit(1)
    )
    if stream is not None:
        raise AppError(409, "active_capture", "Stop audio capture before moving or deleting this account.")
    telehealth = db.scalar(
        select(TelehealthCaptureSession.id).where(
            TelehealthCaptureSession.owner_user_id == owner_user_id,
            TelehealthCaptureSession.status == "active",
        ).limit(1)
    )
    if telehealth is not None:
        raise AppError(409, "active_capture", "Stop audio capture before moving or deleting this account.")

    # MDT control state is operational metadata under the same transcript root.
    # Import the model directly (not the MDT service) to avoid a service cycle.
    from app.models_mdt_control import MDTControlState
    from app.models_mdt import MDTMeeting

    from app.models import Transcript

    mdt_scope = [
        Transcript.owner_user_id == owner_user_id,
        Transcript.retention_expires_at > now,
        MDTMeeting.status == "open",
        MDTControlState.capture_state == "recording",
        MDTControlState.host_lease_expires_at > now,
    ]
    if exclude_mdt_meeting_id is not None:
        mdt_scope.append(MDTMeeting.id != exclude_mdt_meeting_id)
    mdt_capture = db.scalar(
        select(MDTControlState.id)
        .join(MDTMeeting, MDTMeeting.id == MDTControlState.meeting_id)
        .join(Transcript, Transcript.id == MDTMeeting.transcript_id)
        .where(*mdt_scope)
        .limit(1)
    )
    if mdt_capture is not None:
        raise AppError(409, "active_capture", "Stop audio capture before moving or deleting this account.")
