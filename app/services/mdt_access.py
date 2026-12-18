"""Bounded, meeting-scoped invitation and participant admission primitives."""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Transcript, User
from app.models_mdt import MDTMeeting
from app.models_mdt_access import MDTInvitation, MDTWaitingEntry, MDTRoomCredential
from app.models_mdt_capture import MDTSource
from app.services.mdt_capture_windows import close_capture_windows
from app.services.content_crypto import (
    encrypt_text_for_owner,
    keyed_digest_for_owner,
    keyed_digest_for_existing_owner,
)
from app.services.mdt_rooms import _decrypt as _decrypt_mdt, _meeting_scope

INVITATION_MAX_TTL = timedelta(days=36500)
ROOM_CREDENTIAL_MAX_TTL = timedelta(hours=12)
MDT_MAX_PARTICIPANT_PAGE_SIZE = 100
TOKEN_BYTES = 32
SELECTOR_BYTES = 16


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _opaque() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def _selector() -> str:
    return secrets.token_urlsafe(SELECTOR_BYTES)


def _validate_browser_binding(value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise AppError(401, "mdt_browser_binding_invalid", "Browser binding is invalid")


def _cap_expiry(requested: datetime | None, *, root_expiry: datetime, now: datetime, maximum: timedelta) -> datetime:
    limit = min(root_expiry, now + maximum)
    expiry = requested or limit
    if expiry.tzinfo is None or expiry <= now or expiry > limit:
        raise AppError(422, "mdt_access_expiry_invalid", "Access expiry is outside the permitted window")
    return expiry


def _lock_room(db: Session, *, transcript_id: UUID, meeting_id: UUID,
               now: datetime | None) -> tuple[Transcript, MDTMeeting, datetime]:
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    owner = db.get(User, owner_id) if owner_id else None
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # Reuse M1's canonical owner→root→meeting scope and team/expiry checks.
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    # Use wall-clock time after lock acquisition, while preserving deterministic test clocks.
    now = now or _now()
    db.refresh(root)
    db.refresh(meeting)
    if meeting.id != meeting_id or meeting.status != "open" or root.retention_expires_at <= now:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return root, meeting, now


def _digest(db: Session, owner_id: UUID, purpose: str, value: str, *, existing: bool = False) -> str:
    fn = keyed_digest_for_existing_owner if existing else keyed_digest_for_owner
    return fn(db, owner_user_id=owner_id, purpose=purpose, value=value)


def _assert_transfer_open(db: Session, owner_user_id: UUID) -> None:
    from app.services.team_transfer import assert_owner_transfer_admission_open

    assert_owner_transfer_admission_open(db, owner_user_id=owner_user_id)


@dataclass(frozen=True)
class InvitationGrant:
    invitation_id: UUID
    selector: str
    token: str = field(repr=False)
    expires_at: datetime
    pin: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class InvitationProjection:
    invitation_id: UUID
    selector: str
    token: str = field(repr=False)
    expires_at: datetime
    pin: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class WaitingGrant:
    waiting_entry_id: UUID
    selector: str
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class WaitingProjection:
    waiting_entry_id: UUID
    display_name: str
    created_at: datetime
    role_id: UUID | None = None
    role: str | None = None
    optional_name: str | None = None


@dataclass(frozen=True)
class ParticipantProjection:
    participant_id: UUID
    display_name: str
    state: str
    created_at: datetime
    role_id: UUID | None = None
    role: str | None = None
    optional_name: str | None = None


@dataclass(frozen=True)
class ParticipantRosterPage:
    items: list[ParticipantProjection]
    next_cursor: UUID | None


@dataclass(frozen=True)
class GuestGrant:
    waiting_entry_id: UUID
    selector: str
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class AuthorizedGuest:
    meeting_id: UUID
    waiting_entry_id: UUID
    expires_at: datetime


@dataclass(frozen=True)
class AuthorizedWaiting:
    meeting_id: UUID
    waiting_entry_id: UUID
    expires_at: datetime


def _create_invitation(db: Session, *, owner_id: UUID, root: Transcript, meeting: MDTMeeting,
                       expires_at: datetime | None, require_pin: bool,
                       now: datetime) -> InvitationGrant:
    if type(require_pin) is not bool:
        raise AppError(422, "mdt_invitation_pin_invalid", "PIN setting is invalid")
    expiry = _cap_expiry(expires_at, root_expiry=root.retention_expires_at, now=now,
                         maximum=INVITATION_MAX_TTL)
    # The room row is locked by callers, so rotation and the active-link
    # uniqueness rule serialize across workers.
    active = db.scalars(select(MDTInvitation).where(
        MDTInvitation.meeting_id == meeting.id, MDTInvitation.status == "active",
    ).with_for_update().execution_options(populate_existing=True)).all()
    for old in active:
        old.status, old.revoked_at = "revoked", now
    selector, token, row_id = _selector(), _opaque(), uuid4()
    pin = f"{secrets.randbelow(1_000_000):06d}" if require_pin else None
    row = MDTInvitation(
        id=row_id, meeting_id=meeting.id, team_id_at_issue=root.team_id,
        selector=selector, token_digest=_digest(db, owner_id, "mdt-invitation", token),
        token_encrypted=encrypt_text_for_owner(
            db, owner_user_id=owner_id, table="mdt_invitations", field="token_encrypted",
            record_id=row_id, plaintext=token,
        ),
        require_pin=require_pin,
        pin_digest=_digest(db, owner_id, "mdt-invitation-pin", pin) if pin else None,
        pin_encrypted=(encrypt_text_for_owner(
            db, owner_user_id=owner_id, table="mdt_invitations", field="pin_encrypted",
            record_id=row_id, plaintext=pin,
        ) if pin else None),
        status="active", expires_at=expiry, created_at=now,
    )
    db.add(row)
    db.flush()
    return InvitationGrant(row_id, selector, token, expiry, pin)


def create_initial_invitation(db: Session, *, owner_id: UUID, meeting: MDTMeeting,
                              root: Transcript, require_pin: bool = True,
                              now: datetime | None = None) -> InvitationGrant:
    """Create the reusable advance link during room setup."""
    current = now or _now()
    if meeting.transcript_id != root.id or root.owner_user_id != owner_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return _create_invitation(db, owner_id=owner_id, root=root, meeting=meeting,
                              expires_at=None, require_pin=require_pin, now=current)


def create_invitation(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                      meeting_id: UUID, expires_at: datetime | None = None,
                      require_pin: bool = False,
                      now: datetime | None = None) -> InvitationGrant:
    root, meeting, now = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    _assert_transfer_open(db, root.owner_user_id)
    return _create_invitation(db, owner_id=root.owner_user_id, root=root, meeting=meeting,
                              expires_at=expires_at, require_pin=require_pin, now=now)


def read_active_invitation(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                           meeting_id: UUID, now: datetime | None = None) -> InvitationProjection:
    root, meeting, current = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    row = db.scalar(select(MDTInvitation).where(
        MDTInvitation.meeting_id == meeting.id, MDTInvitation.status == "active",
        MDTInvitation.expires_at > current,
    ).with_for_update().execution_options(populate_existing=True))
    if row is None or not row.token_encrypted:
        raise AppError(404, "mdt_invitation_not_found", "No active invitation is available")
    token = _decrypt_mdt(db, owner_id=actor_user_id, table="mdt_invitations",
                         field="token_encrypted", record_id=row.id, stored=row.token_encrypted)
    pin = (_decrypt_mdt(db, owner_id=actor_user_id, table="mdt_invitations",
                        field="pin_encrypted", record_id=row.id, stored=row.pin_encrypted)
           if row.require_pin and row.pin_encrypted else None)
    if not token or (row.require_pin and not pin):
        raise AppError(500, "mdt_invitation_unavailable", "Invitation details are unavailable")
    return InvitationProjection(row.id, row.selector, token, row.expires_at, pin)


def revoke_invitation(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                      meeting_id: UUID, invitation_id: UUID,
                      now: datetime | None = None) -> None:
    root, meeting, now = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    invitation = db.scalar(select(MDTInvitation).where(
        MDTInvitation.id == invitation_id, MDTInvitation.meeting_id == meeting.id
    ).with_for_update().execution_options(populate_existing=True))
    if invitation is None:
        return
    if invitation.status == "active":
        invitation.status, invitation.revoked_at = "revoked", now
        db.flush()


def reconcile_invitation_expiry(db: Session, *, meeting_id: UUID,
                                root_expiry: datetime, now: datetime | None = None) -> None:
    """Cap active links and credentials to the current transcript root."""
    current = now or _now()
    invitation = db.scalar(select(MDTInvitation).where(
        MDTInvitation.meeting_id == meeting_id, MDTInvitation.status == "active",
    ).with_for_update().execution_options(populate_existing=True))
    if invitation is not None and invitation.expires_at > root_expiry:
        invitation.expires_at = root_expiry
    credentials = db.scalars(select(MDTRoomCredential).where(
        MDTRoomCredential.meeting_id == meeting_id, MDTRoomCredential.revoked_at.is_(None),
        MDTRoomCredential.expires_at > root_expiry,
    ).with_for_update().execution_options(populate_existing=True)).all()
    for credential in credentials:
        credential.expires_at = root_expiry
        if root_expiry <= current:
            credential.revoked_at = current
    db.flush()


def enter_waiting_room(db: Session, *, invitation_selector: str, invitation_token: str,
                       browser_binding: str, display_name: str | None = None,
                       role_id: UUID | None = None, pin: str | None = None,
                       now: datetime | None = None) -> WaitingGrant:
    _validate_browser_binding(browser_binding)
    invitation_hint = db.scalar(select(MDTInvitation).where(MDTInvitation.selector == invitation_selector))
    if invitation_hint is None:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    meeting_hint = db.get(MDTMeeting, invitation_hint.meeting_id)
    if meeting_hint is None:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    root, meeting, now = _lock_room(db, transcript_id=meeting_hint.transcript_id,
                                    meeting_id=invitation_hint.meeting_id, now=now)
    _assert_transfer_open(db, root.owner_user_id)
    invitation = db.scalar(select(MDTInvitation).where(MDTInvitation.id == invitation_hint.id)
                           .with_for_update().execution_options(populate_existing=True))
    if invitation is None:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    presented = _digest(db, root.owner_user_id, "mdt-invitation", invitation_token, existing=True)
    if (invitation.status != "active" or invitation.expires_at <= now
            or invitation.team_id_at_issue != root.team_id
            or invitation.expires_at > root.retention_expires_at
            or not secrets.compare_digest(presented, invitation.token_digest)):
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    _verify_invitation_pin(db, owner_id=root.owner_user_id, invitation=invitation, pin=pin)
    from app.models_mdt_roles import MDTMeetingRole
    has_any_roles = db.scalar(select(MDTMeetingRole.id).where(
        MDTMeetingRole.meeting_id == meeting.id,
    ).limit(1)) is not None
    has_enabled_roles = db.scalar(select(MDTMeetingRole.id).where(
        MDTMeetingRole.meeting_id == meeting.id, MDTMeetingRole.enabled.is_(True),
    ).limit(1)) is not None
    if has_any_roles and not has_enabled_roles:
        raise AppError(409, "mdt_role_unavailable", "The host has not enabled a meeting role")
    if has_any_roles:
        role = db.scalar(select(MDTMeetingRole).where(
            MDTMeetingRole.meeting_id == meeting.id, MDTMeetingRole.id == role_id,
            MDTMeetingRole.enabled.is_(True),
        )) if role_id else None
        if role is None:
            raise AppError(422, "mdt_role_invalid", "Choose a meeting role")
    elif role_id is not None:
        raise AppError(422, "mdt_role_invalid", "Choose a meeting role")
    label = display_name.strip() if isinstance(display_name, str) else ""
    if len(label) > 120:
        raise AppError(422, "mdt_display_name_invalid", "Name must be 120 characters or fewer")
    if not has_any_roles and not label:
        raise AppError(422, "mdt_display_name_invalid", "Name is required for this meeting")
    entry_id = uuid4()
    entry = MDTWaitingEntry(id=entry_id, meeting_id=meeting.id,
                            role_id=role_id,
                            display_name_encrypted=(encrypt_text_for_owner(
                                db, owner_user_id=root.owner_user_id, table="mdt_waiting_entries",
                                field="display_name", record_id=entry_id, plaintext=label)
                                if label else None),
                            status="waiting", created_at=now, updated_at=now)
    db.add(entry)
    db.flush()
    # Grants issued before reusable invitations were introduced remain
    # single-use; only newly issued owner-encrypted links are reusable.
    if invitation.token_encrypted is None:
        invitation.status, invitation.revoked_at = "revoked", now
    selector, token = _selector(), _opaque()
    expiry = min(root.retention_expires_at, now + ROOM_CREDENTIAL_MAX_TTL)
    credential = MDTRoomCredential(
        id=uuid4(), meeting_id=meeting.id, team_id_at_issue=root.team_id,
        waiting_entry_id=entry_id, kind="waiting", selector=selector,
        token_digest=_digest(db, root.owner_user_id, "mdt-room-credential", token),
        browser_digest=_digest(db, root.owner_user_id, "mdt-browser-binding", browser_binding),
        expires_at=expiry, created_at=now)
    db.add(credential)
    db.flush()
    return WaitingGrant(entry_id, selector, token, expiry)


def _verify_invitation_pin(db: Session, *, owner_id: UUID, invitation: MDTInvitation,
                           pin: str | None) -> None:
    if not invitation.require_pin:
        return
    if not isinstance(pin, str) or len(pin) != 6 or not pin.isdigit() or not invitation.pin_digest:
        raise AppError(403, "mdt_invitation_pin_invalid", "Invitation PIN is invalid")
    presented = _digest(db, owner_id, "mdt-invitation-pin", pin, existing=True)
    if not secrets.compare_digest(presented, invitation.pin_digest):
        raise AppError(403, "mdt_invitation_pin_invalid", "Invitation PIN is invalid")


def verify_invitation_prejoin(db: Session, *, transcript_id: UUID, meeting_id: UUID,
                              invitation_selector: str, invitation_token: str,
                              pin: str | None = None, now: datetime | None = None) -> dict[str, object]:
    """Verify an invite before showing only non-clinical meeting details."""
    hint = db.scalar(select(MDTInvitation).where(MDTInvitation.selector == invitation_selector))
    meeting_hint = db.get(MDTMeeting, hint.meeting_id) if hint else None
    if hint is None or meeting_hint is None:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    root, meeting, current = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if meeting_hint.id != meeting.id:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    invitation = db.scalar(select(MDTInvitation).where(MDTInvitation.id == hint.id)
                            .with_for_update().execution_options(populate_existing=True))
    token_digest = _digest(db, root.owner_user_id, "mdt-invitation", invitation_token, existing=True)
    if (invitation is None or invitation.status != "active" or invitation.expires_at <= current
            or invitation.team_id_at_issue != root.team_id
            or invitation.expires_at > root.retention_expires_at
            or not secrets.compare_digest(token_digest, invitation.token_digest)):
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    _verify_invitation_pin(db, owner_id=root.owner_user_id, invitation=invitation, pin=pin)
    from app.services.mdt_roles import list_roles
    roles = list_roles(db, owner_id=root.owner_user_id, meeting_id=meeting.id)
    all_roles = list_roles(db, owner_id=root.owner_user_id, meeting_id=meeting.id, include_disabled=True)
    if all_roles and not roles:
        raise AppError(409, "mdt_role_unavailable", "The host has not enabled a meeting role")
    return {
        "meeting_id": meeting.id,
        "meeting_name": _decrypt_mdt(db, owner_id=root.owner_user_id, table="mdt_meetings",
            field="name_encrypted", record_id=meeting.id, stored=meeting.name_encrypted),
        "meeting_date": _decrypt_mdt(db, owner_id=root.owner_user_id, table="mdt_meetings",
            field="date_encrypted", record_id=meeting.id, stored=meeting.date_encrypted),
        "roles": roles,
    }


def list_waiting_entries(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                         meeting_id: UUID, now: datetime | None = None) -> list[WaitingProjection]:
    root, meeting, _now_after_lock = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    rows = db.scalars(select(MDTWaitingEntry).where(
        MDTWaitingEntry.meeting_id == meeting.id, MDTWaitingEntry.status == "waiting"
    ).order_by(MDTWaitingEntry.created_at, MDTWaitingEntry.id)).all()
    from app.services.mdt_roles import list_roles
    roles = {role["id"]: role["label"] for role in list_roles(
        db, owner_id=root.owner_user_id, meeting_id=meeting.id, include_disabled=True,
    )}
    result = []
    for row in rows:
        name = _decrypt_mdt(db, owner_id=root.owner_user_id, table="mdt_waiting_entries",
                            field="display_name", record_id=row.id,
                            stored=row.display_name_encrypted) or ""
        role = roles.get(row.role_id)
        result.append(WaitingProjection(
            row.id, name or "Participant", row.created_at,
            role_id=row.role_id, role=role, optional_name=name or None,
        ))
    return result


def _credential_is_live(credential: MDTRoomCredential, *, current_team_id: UUID,
                        retention_expires_at: datetime, now: datetime) -> bool:
    return (
        credential.revoked_at is None
        and credential.expires_at > now
        and credential.expires_at <= retention_expires_at
        and credential.team_id_at_issue == current_team_id
    )


def _participant_state(entry: MDTWaitingEntry, credentials: list[MDTRoomCredential], *,
                       current_team_id: UUID, retention_expires_at: datetime,
                       now: datetime) -> str:
    if entry.status in {"left", "revoked"}:
        return entry.status
    live_kinds = {
        credential.kind for credential in credentials
        if _credential_is_live(
            credential, current_team_id=current_team_id,
            retention_expires_at=retention_expires_at, now=now,
        )
    }
    if entry.status == "approved":
        if "guest" in live_kinds:
            return "admitted"
        if "waiting" in live_kinds:
            return "approved"
        return "expired"
    if entry.status == "waiting" and "waiting" in live_kinds:
        return "waiting"
    return "expired"


def list_participant_roster(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    after: UUID | None = None,
    limit: int = 50,
    now: datetime | None = None,
) -> ParticipantRosterPage:
    """Return a bounded owner-only roster page with live authorization state.

    ``admitted`` is emitted only when the row is approved and has a current,
    unrevoked guest credential. Names remain owner-encrypted at rest. This is
    the meeting people list; it does not establish who spoke on a source.
    """
    if type(limit) is not int or not 1 <= limit <= MDT_MAX_PARTICIPANT_PAGE_SIZE:
        raise AppError(422, "mdt_participant_page_invalid", "Participant page size is invalid")
    root, meeting, current = _lock_room(
        db, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
    )
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    statement = select(MDTWaitingEntry).where(MDTWaitingEntry.meeting_id == meeting.id)
    if after is not None:
        anchor = db.scalar(select(MDTWaitingEntry).where(
            MDTWaitingEntry.id == after, MDTWaitingEntry.meeting_id == meeting.id,
        ))
        if anchor is None:
            raise AppError(422, "mdt_participant_cursor_invalid", "Participant cursor is invalid")
        statement = statement.where(or_(
            MDTWaitingEntry.created_at > anchor.created_at,
            and_(MDTWaitingEntry.created_at == anchor.created_at, MDTWaitingEntry.id > anchor.id),
        ))
    rows = db.scalars(statement.order_by(
        MDTWaitingEntry.created_at, MDTWaitingEntry.id,
    ).limit(limit + 1)).all()
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    credential_groups: dict[UUID, list[MDTRoomCredential]] = {}
    if page_rows:
        credentials = db.scalars(select(MDTRoomCredential).where(
            MDTRoomCredential.meeting_id == meeting.id,
            MDTRoomCredential.waiting_entry_id.in_([row.id for row in page_rows]),
        )).all()
        for credential in credentials:
            credential_groups.setdefault(credential.waiting_entry_id, []).append(credential)
    from app.services.mdt_roles import list_roles
    roles = {role["id"]: role["label"] for role in list_roles(
        db, owner_id=root.owner_user_id, meeting_id=meeting.id, include_disabled=True,
    )}
    items = []
    for row in page_rows:
        name = _decrypt_mdt(db, owner_id=root.owner_user_id, table="mdt_waiting_entries",
                            field="display_name", record_id=row.id,
                            stored=row.display_name_encrypted) or ""
        role = roles.get(row.role_id)
        items.append(ParticipantProjection(
            participant_id=row.id,
            display_name=name or "Participant",
            state=_participant_state(
                row, credential_groups.get(row.id, []), current_team_id=root.team_id,
                retention_expires_at=root.retention_expires_at, now=current,
            ),
            created_at=row.created_at, role_id=row.role_id, role=role,
            optional_name=name or None,
        ))
    return ParticipantRosterPage(
        items=items,
        next_cursor=page_rows[-1].id if has_more and page_rows else None,
    )


def rename_participant(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    participant_id: UUID,
    display_name: str,
    now: datetime | None = None,
) -> ParticipantProjection:
    """Rename an active pending/admitted attendee under the owner key."""
    label = display_name.strip() if isinstance(display_name, str) else ""
    if not label or len(label) > 120:
        raise AppError(422, "mdt_display_name_invalid", "Display name must contain 1 to 120 characters")
    root, meeting, current = _lock_room(
        db, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
    )
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == participant_id,
        MDTWaitingEntry.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    if entry is None:
        raise AppError(404, "mdt_participant_not_found", "Participant was not found")
    credentials = db.scalars(select(MDTRoomCredential).where(
        MDTRoomCredential.waiting_entry_id == entry.id,
        MDTRoomCredential.meeting_id == meeting.id,
    )).all()
    state = _participant_state(
        entry, credentials, current_team_id=root.team_id,
        retention_expires_at=root.retention_expires_at, now=current,
    )
    if state not in {"waiting", "approved", "admitted"}:
        raise AppError(409, "mdt_participant_inactive", "Participant is no longer active in this meeting")
    entry.display_name_encrypted = encrypt_text_for_owner(
        db, owner_user_id=root.owner_user_id, table="mdt_waiting_entries",
        field="display_name", record_id=entry.id, plaintext=label,
    )
    entry.updated_at = current
    db.flush()
    from app.services.mdt_roles import list_roles
    roles = {item["id"]: item["label"] for item in list_roles(
        db, owner_id=root.owner_user_id, meeting_id=meeting.id, include_disabled=True,
    )}
    role = roles.get(entry.role_id)
    return ParticipantProjection(
        entry.id, label or "Participant", state,
        entry.created_at, role_id=entry.role_id, role=role, optional_name=label or None,
    )


def approve_waiting_entry(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                          meeting_id: UUID, waiting_entry_id: UUID,
                          now: datetime | None = None) -> None:
    root, meeting, now = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if meeting.is_new_room or meeting.opened_at is None:
        raise AppError(409, "mdt_meeting_not_open", "Open the meeting before admitting participants")
    _assert_transfer_open(db, root.owner_user_id)
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == waiting_entry_id, MDTWaitingEntry.meeting_id == meeting.id
    ).with_for_update().execution_options(populate_existing=True))
    if entry is None or entry.status != "waiting":
        raise AppError(404, "mdt_waiting_entry_not_found", "Waiting participant was not found")
    waiting = db.scalars(select(MDTRoomCredential).where(
        MDTRoomCredential.waiting_entry_id == entry.id, MDTRoomCredential.meeting_id == meeting.id,
        MDTRoomCredential.kind == "waiting",
        MDTRoomCredential.revoked_at.is_(None)
    ).with_for_update().execution_options(populate_existing=True)).all()
    if not waiting or waiting[0].expires_at <= now or waiting[0].team_id_at_issue != root.team_id:
        raise AppError(409, "mdt_waiting_grant_expired", "Waiting participant must rejoin with a fresh invitation")
    entry.status, entry.updated_at = "approved", now
    db.flush()
    return None


def redeem_approval(db: Session, *, selector: str, token: str, browser_binding: str,
                    now: datetime | None = None) -> GuestGrant:
    """Exchange an approved waiting grant once for a separate guest grant."""
    _validate_browser_binding(browser_binding)
    hint = db.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == selector))
    if hint is None or hint.kind != "waiting":
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    meeting_hint = db.get(MDTMeeting, hint.meeting_id)
    if meeting_hint is None:
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    root, meeting, now = _lock_room(db, transcript_id=meeting_hint.transcript_id, meeting_id=hint.meeting_id, now=now)
    _assert_transfer_open(db, root.owner_user_id)
    from app.services.mdt_control import enforce_mdt_room_liveness
    live = enforce_mdt_room_liveness(db, transcript_id=meeting.transcript_id, meeting_id=meeting.id, now=now)
    if live.get("phase") == "preparing":
        db.commit()
        raise AppError(409, "mdt_meeting_not_open", "Wait for the host to open the meeting")
    if not live.get("host_connected") or live.get("guests_suspended"):
        db.commit()
        raise AppError(409, "mdt_guest_suspended", "Wait for the host to restore access")
    credential = db.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.id == hint.id).with_for_update().execution_options(populate_existing=True))
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == credential.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting.id).with_for_update().execution_options(populate_existing=True))
    token_digest = _digest(db, root.owner_user_id, "mdt-room-credential", token, existing=True)
    browser_digest = _digest(db, root.owner_user_id, "mdt-browser-binding", browser_binding, existing=True)
    if (credential.revoked_at is not None or credential.expires_at <= now
            or credential.expires_at > root.retention_expires_at or entry is None
            or entry.status != "approved" or credential.team_id_at_issue != root.team_id
            or not secrets.compare_digest(token_digest, credential.token_digest)
            or not secrets.compare_digest(browser_digest, credential.browser_digest)):
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    credential.revoked_at = now
    selector, guest_token = _selector(), _opaque()
    expiry = min(root.retention_expires_at, now + ROOM_CREDENTIAL_MAX_TTL)
    db.add(MDTRoomCredential(
        id=uuid4(), meeting_id=meeting.id, team_id_at_issue=root.team_id,
        waiting_entry_id=entry.id, kind="guest", selector=selector,
        token_digest=_digest(db, root.owner_user_id, "mdt-room-credential", guest_token),
        browser_digest=credential.browser_digest, expires_at=expiry, created_at=now))
    db.flush()
    return GuestGrant(entry.id, selector, guest_token, expiry)


def authorize_guest(db: Session, *, transcript_id: UUID, meeting_id: UUID,
                    selector: str, token: str, browser_binding: str,
                    now: datetime | None = None) -> AuthorizedGuest:
    """Validate a stable guest grant for a room request; this does not rotate it."""
    _validate_browser_binding(browser_binding)
    hint = db.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == selector))
    if hint is None or hint.kind != "guest" or hint.meeting_id != meeting_id:
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    meeting_hint = db.get(MDTMeeting, hint.meeting_id)
    if meeting_hint is None:
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    if meeting_hint.transcript_id != transcript_id:
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    root, meeting, now = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    credential = db.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.id == hint.id).with_for_update().execution_options(populate_existing=True))
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == credential.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting.id).with_for_update().execution_options(populate_existing=True))
    token_digest = _digest(db, root.owner_user_id, "mdt-room-credential", token, existing=True)
    browser_digest = _digest(db, root.owner_user_id, "mdt-browser-binding", browser_binding, existing=True)
    if (credential.revoked_at is not None or credential.expires_at <= now
            or credential.expires_at > root.retention_expires_at
            or credential.team_id_at_issue != root.team_id
            or entry is None or entry.status != "approved"
            or not secrets.compare_digest(token_digest, credential.token_digest)
            or not secrets.compare_digest(browser_digest, credential.browser_digest)):
        raise AppError(404, "mdt_guest_credential_invalid", "Guest access is invalid or expired")
    # Every room/draft/activity/capture/transport request rechecks the durable
    # host lease. A guest credential alone cannot survive host loss.
    from app.services.mdt_control import enforce_mdt_room_liveness
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("phase") == "preparing":
        db.commit()
        raise AppError(409, "mdt_meeting_not_open", "Wait for the host to open the meeting")
    if not live.get("host_connected") or live.get("guests_suspended"):
        db.commit()
        raise AppError(409, "mdt_guest_suspended", "Wait for the host to restore access")
    return AuthorizedGuest(meeting.id, entry.id, credential.expires_at)


def authorize_waiting(db: Session, *, transcript_id: UUID, meeting_id: UUID,
                      selector: str, token: str,
                      browser_binding: str, now: datetime | None = None) -> AuthorizedWaiting:
    """Validate a stable waiting-room grant for its original browser."""
    _validate_browser_binding(browser_binding)
    hint = db.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == selector))
    if hint is None or hint.kind != "waiting" or hint.meeting_id != meeting_id:
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    meeting_hint = db.get(MDTMeeting, hint.meeting_id)
    if meeting_hint is None:
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    if meeting_hint.transcript_id != transcript_id:
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    root, _meeting, now = _lock_room(db, transcript_id=transcript_id,
                                     meeting_id=meeting_id, now=now)
    credential = db.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.id == hint.id).with_for_update().execution_options(populate_existing=True))
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == credential.waiting_entry_id,
        MDTWaitingEntry.meeting_id == _meeting.id).with_for_update().execution_options(populate_existing=True))
    token_digest = _digest(db, root.owner_user_id, "mdt-room-credential", token, existing=True)
    browser_digest = _digest(db, root.owner_user_id, "mdt-browser-binding", browser_binding, existing=True)
    if (credential.revoked_at is not None or credential.expires_at <= now
            or credential.expires_at > root.retention_expires_at
            or credential.team_id_at_issue != root.team_id
            or entry is None or entry.status not in {"waiting", "approved"}
            or not secrets.compare_digest(token_digest, credential.token_digest)
            or not secrets.compare_digest(browser_digest, credential.browser_digest)):
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    return AuthorizedWaiting(_meeting.id, entry.id, credential.expires_at)


def leave_room(db: Session, *, selector: str, token: str, browser_binding: str,
               now: datetime | None = None) -> None:
    """Revoke the presented browser's waiting/admitted grant and mark it left."""
    _validate_browser_binding(browser_binding)
    hint = db.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == selector))
    if hint is None:
        raise AppError(404, "mdt_room_credential_invalid", "Room access is invalid or expired")
    meeting_hint = db.get(MDTMeeting, hint.meeting_id)
    if meeting_hint is None:
        raise AppError(404, "mdt_room_credential_invalid", "Room access is invalid or expired")
    root, meeting, now = _lock_room(db, transcript_id=meeting_hint.transcript_id,
                                    meeting_id=hint.meeting_id, now=now)
    credential = db.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.id == hint.id).with_for_update().execution_options(populate_existing=True))
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == credential.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting.id).with_for_update().execution_options(populate_existing=True))
    token_digest = _digest(db, root.owner_user_id, "mdt-room-credential", token, existing=True)
    browser_digest = _digest(db, root.owner_user_id, "mdt-browser-binding", browser_binding, existing=True)
    if (credential.revoked_at is not None or credential.expires_at <= now
            or not secrets.compare_digest(token_digest, credential.token_digest)
            or credential.team_id_at_issue != root.team_id
            or not secrets.compare_digest(browser_digest, credential.browser_digest)
            or entry is None or entry.status not in {"waiting", "approved"}):
        raise AppError(404, "mdt_room_credential_invalid", "Room access is invalid or expired")
    for sibling in db.scalars(select(MDTRoomCredential).where(
        MDTRoomCredential.waiting_entry_id == entry.id,
        MDTRoomCredential.meeting_id == meeting.id,
        MDTRoomCredential.revoked_at.is_(None)).with_for_update().execution_options(populate_existing=True)).all():
        sibling.revoked_at = now
    entry.status, entry.updated_at = "left", now
    owned_source_ids = db.scalars(select(MDTSource.id).where(
        MDTSource.meeting_id == meeting.id,
        MDTSource.owner_waiting_entry_id == entry.id,
    ).order_by(MDTSource.id).with_for_update()).all()
    for source_id in owned_source_ids:
        close_capture_windows(db, meeting_id=meeting.id, source_id=source_id, reason="revoked", ended_at=now)
    db.flush()


def revoke_participant(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                       meeting_id: UUID, waiting_entry_id: UUID,
                       now: datetime | None = None) -> None:
    root, meeting, now = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=now)
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == waiting_entry_id, MDTWaitingEntry.meeting_id == meeting.id
    ).with_for_update().execution_options(populate_existing=True))
    if entry is None or entry.status in {"revoked", "left"}:
        return
    entry.status, entry.updated_at = "revoked", now
    for credential in db.scalars(select(MDTRoomCredential).where(
        MDTRoomCredential.waiting_entry_id == entry.id,
        MDTRoomCredential.meeting_id == meeting.id,
        MDTRoomCredential.revoked_at.is_(None)).with_for_update().execution_options(populate_existing=True)).all():
        credential.revoked_at = now
    owned_source_ids = db.scalars(select(MDTSource.id).where(
        MDTSource.meeting_id == meeting.id,
        MDTSource.owner_waiting_entry_id == entry.id,
    ).order_by(MDTSource.id).with_for_update()).all()
    for source_id in owned_source_ids:
        close_capture_windows(db, meeting_id=meeting.id, source_id=source_id, reason="revoked", ended_at=now)
    db.flush()
