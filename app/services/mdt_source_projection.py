"""Owner- and guest-scoped MDT source metadata projections."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Transcript, User
from app.models_mdt import MDTMeeting
from app.models_mdt_capture import MDTAudioReceipt, MDTSource, MDTSourceRosterEntry
from app.models_mdt_access import MDTRoomCredential, MDTWaitingEntry
from app.models_mdt_roles import MDTMeetingRole
from app.models_mdt_control import MDTControlState
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_capture import MDT_MAX_SAMPLE_OFFSET, MDT_MAX_SEQUENCE_NO
from app.services.mdt_rooms import _decrypt, _meeting_scope


def _room(db: Session, *, transcript_id: UUID, meeting_id: UUID,
          now: datetime | None = None) -> tuple[Transcript, MDTMeeting, datetime]:
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    owner = db.get(User, owner_id) if owner_id else None
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    current = now or datetime.now(timezone.utc)
    if meeting.id != meeting_id or meeting.status != "open" or root.retention_expires_at <= current:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return root, meeting, current


def list_mdt_source_projection(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID,
    meeting_id: UUID, now: datetime | None = None,
) -> list[dict[str, object]]:
    """Return bounded owner-readable labels after canonical scope/retention checks."""
    root, meeting, _current = _room(
        db, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
    )
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    live_owner_credential = select(MDTRoomCredential.id).join(
        MDTWaitingEntry,
        and_(MDTWaitingEntry.id == MDTRoomCredential.waiting_entry_id,
             MDTWaitingEntry.meeting_id == MDTRoomCredential.meeting_id),
    ).where(
        MDTRoomCredential.meeting_id == MDTSource.meeting_id,
        MDTRoomCredential.waiting_entry_id == MDTSource.owner_waiting_entry_id,
        MDTRoomCredential.kind == "guest",
        MDTRoomCredential.revoked_at.is_(None),
        MDTRoomCredential.expires_at > _current,
        MDTRoomCredential.expires_at <= root.retention_expires_at,
        MDTRoomCredential.team_id_at_issue == root.team_id,
        MDTWaitingEntry.status == "approved",
    ).exists()
    sources = db.scalars(select(MDTSource).where(
        MDTSource.meeting_id == meeting.id,
        or_(
            MDTSource.source_kind == "host",
            and_(MDTSource.source_kind == "participant", live_owner_credential),
        ),
    ).order_by(MDTSource.created_at, MDTSource.id).limit(17).with_for_update()
      .execution_options(populate_existing=True)).all()
    if len(sources) > 16:
        raise AppError(500, "mdt_source_invalid", "Saved capture sources are invalid")
    participant_ids = [source.owner_waiting_entry_id for source in sources if source.owner_waiting_entry_id is not None]
    participant_rows = db.execute(select(
        MDTWaitingEntry.id, MDTWaitingEntry.display_name_encrypted, MDTWaitingEntry.role_id,
    ).where(
        MDTWaitingEntry.meeting_id == meeting.id, MDTWaitingEntry.id.in_(participant_ids),
        MDTWaitingEntry.status == "approved",
    )).all() if participant_ids else []
    participants = {entry_id: (display_name, role_id)
                    for entry_id, display_name, role_id in participant_rows}
    role_ids = {role_id for _name, role_id in participants.values() if role_id is not None}
    role_rows = db.execute(select(MDTMeetingRole.id, MDTMeetingRole.label_encrypted).where(
        MDTMeetingRole.meeting_id == meeting.id, MDTMeetingRole.id.in_(role_ids),
    )).all() if role_ids else []
    roles = {role_id: _decrypt(
        db, owner_id=root.owner_user_id, table="mdt_meeting_roles",
        field="label_encrypted", record_id=role_id, stored=encrypted_label,
    ) for role_id, encrypted_label in role_rows}
    rows: list[dict[str, object]] = []
    for source in sources:
        members = db.scalars(select(MDTSourceRosterEntry).where(
            MDTSourceRosterEntry.source_id == source.id,
            MDTSourceRosterEntry.meeting_id == meeting.id,
        ).order_by(MDTSourceRosterEntry.position, MDTSourceRosterEntry.id).limit(65)
          .with_for_update().execution_options(populate_existing=True)).all()
        if len(members) > 64:
            raise AppError(500, "mdt_source_invalid", "Saved capture source details are invalid")
        label = _decrypt(
            db, owner_id=root.owner_user_id, table="mdt_sources", field="label_encrypted",
            record_id=source.id, stored=source.label_encrypted,
        )
        names = [_decrypt(
            db, owner_id=root.owner_user_id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=member.id,
            stored=member.display_name_encrypted,
        ) for member in members]
        participant_name = None
        if source.owner_waiting_entry_id is not None:
            encrypted_name, role_id = participants.get(source.owner_waiting_entry_id, (None, None))
            optional_name = _decrypt(
                db, owner_id=root.owner_user_id, table="mdt_waiting_entries", field="display_name",
                record_id=source.owner_waiting_entry_id, stored=encrypted_name,
            )
            role = roles.get(role_id) if role_id is not None else None
            participant_name = " · ".join(value for value in (role, optional_name) if value) or None
        if not label or any(name is None for name in names) or (source.source_kind == "participant" and not participant_name):
            raise AppError(500, "mdt_source_invalid", "Saved capture source details are unavailable")
        rows.append({
            "source_id": source.id,
            "source_kind": source.source_kind,
            "owner_waiting_entry_id": source.owner_waiting_entry_id,
            "shared_microphone": any(
                source.owner_waiting_entry_id is None
                or member.waiting_entry_id != source.owner_waiting_entry_id
                for member in members
            ),
            "label": label,
            "participant_name": participant_name,
            "host_muted": source.host_muted,
            "participant_muted": source.participant_muted,
            "diarization_enabled": source.diarization_enabled,
            "roster": names,
        })
    return rows


def read_mdt_source_resume(
    db: Session, *, transcript_id: UUID, meeting_id: UUID,
    actor_user_id: UUID | None = None, guest: AuthorizedGuest | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Return only the caller's own source plus content-free capture offsets.

    Host controller authorization and guest-cookie authorization are performed
    by the route before calling this projection. No controller epoch or other
    guest/source identity is exposed.
    """
    root, meeting, current = _room(
        db, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
    )
    if (actor_user_id is None) == (guest is None):
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    if guest is not None:
        if guest.meeting_id != meeting.id or guest.expires_at <= current:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        source_scope = (MDTSource.source_kind == "participant",
                        MDTSource.owner_waiting_entry_id == guest.waiting_entry_id)
    else:
        if actor_user_id != root.owner_user_id:
            raise AppError(404, "mdt_source_not_found", "Capture source was not found")
        source_scope = (MDTSource.source_kind == "host", MDTSource.owner_waiting_entry_id.is_(None))

    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None:
        raise AppError(409, "mdt_capture_state_unknown", "Capture state is unavailable")
    source = db.scalar(select(MDTSource).where(
        MDTSource.meeting_id == meeting.id, *source_scope,
    ).with_for_update().execution_options(populate_existing=True))
    latest = None
    if source is not None:
        latest = db.scalar(select(MDTAudioReceipt).where(
            MDTAudioReceipt.meeting_id == meeting.id,
            MDTAudioReceipt.source_id == source.id,
        ).order_by(MDTAudioReceipt.capture_epoch.desc(), MDTAudioReceipt.sequence_no.desc())
          .limit(1).with_for_update().execution_options(populate_existing=True))
    if latest is not None and latest.capture_epoch > control.capture_epoch:
        raise AppError(500, "mdt_capture_state_invalid", "Saved capture state is invalid")
    latest_offset = latest.first_sample_offset + latest.sample_count if latest is not None else 0
    next_sequence = (
        latest.sequence_no + 1
        if latest is not None and latest.capture_epoch == control.capture_epoch else 0
    )
    if next_sequence > MDT_MAX_SEQUENCE_NO or latest_offset > MDT_MAX_SAMPLE_OFFSET:
        raise AppError(409, "mdt_capture_resume_exhausted", "Capture source has reached its resumable range limit")
    return {
        "source_id": source.id if source is not None else None,
        "host_muted": source.host_muted if source is not None else False,
        "participant_muted": source.participant_muted if source is not None else False,
        "capture_state": control.capture_state,
        "capture_epoch": control.capture_epoch,
        "next_sequence_no": next_sequence,
        "next_sample_offset": latest_offset,
    }
