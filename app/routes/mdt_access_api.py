"""Host admission actions and browser-bound MDT guest room API."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cookie_security import should_set_secure_cookie
from app.db import get_db
from app.errors import AppError
from app.main import (
    AuthenticatedContext,
    CSRF_ANON_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    _origin_allowed,
    error_responses,
    limiter,
    require_api_csrf,
    require_full_context,
)
from app.models import Transcript, User
from app.models_mdt import MDTMeeting
from app.models_mdt_access import MDTInvitation, MDTRoomCredential, MDTWaitingEntry
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH
from app.schemas.mdt_access import (
    MDTGuestAgendaEntry,
    MDTGuestJoinRequest,
    MDTGuestMeeting,
    MDTGuestPrejoinRequest,
    MDTGuestPrejoinResponse,
    MDTGuestRoomProjection,
    MDTGuestWaitingStatus,
    MDTInvitationCreate,
    MDTInvitationCreated,
    MDTParticipantStatus,
    MDTParticipantRenameRequest,
    MDTParticipantRosterEntry,
    MDTParticipantRosterPage,
    MDTWaitingEntryDetail,
    MDTWaitingEntryList,
)
from app.services.csrf import verify_csrf_token
from app.services.mdt_access import (
    approve_waiting_entry,
    authorize_guest,
    authorize_waiting,
    create_invitation,
    read_active_invitation,
    enter_waiting_room,
    leave_room,
    list_waiting_entries,
    list_participant_roster,
    redeem_approval,
    rename_participant,
    revoke_invitation,
    revoke_participant,
    verify_invitation_prejoin,
)
from app.services.mdt_control import (
    assert_mdt_host_controller,
    enforce_mdt_room_liveness,
)
from app.services.mdt_rooms import (
    list_mdt_agenda,
    read_mdt_meeting,
)
from app.services.mdt_timeline import read_mdt_selection


router = APIRouter(
    prefix="/api/v1/mdt",
    dependencies=[Depends(require_api_csrf)],
)

WAITING_COOKIE = "openscribe_mdt_waiting"
GUEST_COOKIE = "openscribe_mdt_guest"
BROWSER_COOKIE = "openscribe_mdt_browser"
COOKIE_SAMESITE = "lax"


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


def _set_admission_cookie(
    request: Request,
    response: Response,
    *,
    name: str,
    value: str,
    expires_at: datetime,
    path: str,
) -> None:
    secure = should_set_secure_cookie(
        request_url=str(request.url),
        forwarded_proto=request.headers.get("x-forwarded-proto"),
    )
    lifetime = max(1, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
    response.set_cookie(
        key=name,
        value=value,
        max_age=lifetime,
        httponly=True,
        secure=secure,
        samesite=COOKIE_SAMESITE,
        path=path,
    )


def _clear_admission_cookie(request: Request, response: Response, *, name: str, path: str) -> None:
    secure = should_set_secure_cookie(
        request_url=str(request.url),
        forwarded_proto=request.headers.get("x-forwarded-proto"),
    )
    response.delete_cookie(name, path=path, secure=secure, httponly=True, samesite=COOKIE_SAMESITE)


def _room_cookie_path(transcript_id: UUID, meeting_id: UUID) -> str:
    return f"/api/v1/mdt/access/meetings/{transcript_id}/{meeting_id}"


def _parse_grant(value: str | None, *, code: str) -> tuple[str, str]:
    if not value or len(value) > 160 or value.count(".") != 1:
        raise AppError(401, code, "Room access is invalid or expired")
    selector, token = value.split(".", 1)
    if not selector or not token:
        raise AppError(401, code, "Room access is invalid or expired")
    return selector, token


def _invitation_authorization(value: str | None) -> tuple[str, str]:
    scheme, _, grant = (value or "").partition(" ")
    if scheme != "MDTInvite" or not grant:
        raise AppError(401, "mdt_invitation_invalid", "Invitation is invalid or expired")
    return _parse_grant(grant, code="mdt_invitation_invalid")


def _browser_binding(request: Request) -> str:
    value = request.cookies.get(BROWSER_COOKIE)
    if not value or len(value) > 128:
        raise AppError(401, "mdt_browser_binding_invalid", "Browser binding is invalid")
    return value


def _reject_live_room_grant_replacement(
    request: Request,
    db: Session,
    *,
    transcript_id: UUID,
    meeting_id: UUID,
) -> None:
    browser = request.cookies.get(BROWSER_COOKIE) or ""
    checks = (
        (WAITING_COOKIE, authorize_waiting, "mdt_waiting_credential_invalid"),
        (GUEST_COOKIE, authorize_guest, "mdt_guest_credential_invalid"),
    )
    for cookie_name, authorize, invalid_code in checks:
        raw = request.cookies.get(cookie_name)
        if not raw:
            continue
        selector, token = _parse_grant(raw, code=invalid_code)
        try:
            authorize(
                db, transcript_id=transcript_id, meeting_id=meeting_id,
                selector=selector, token=token, browser_binding=browser,
            )
        except AppError as exc:
            if exc.code in {invalid_code, "mdt_browser_binding_invalid"}:
                continue
            raise
        raise AppError(409, "mdt_guest_already_in_room", "Leave the current room before joining another admission")


def _require_guest_csrf(request: Request, csrf_header: str | None = Header(default=None, alias="X-CSRF-Token")) -> None:
    if not _origin_allowed(request):
        raise AppError(403, "forbidden", "Cross-origin request rejected")
    if not csrf_header or not verify_csrf_token(
        submitted_token=csrf_header,
        raw_session_token=request.cookies.get(SESSION_COOKIE_NAME),
        anon_nonce=request.cookies.get(CSRF_ANON_COOKIE_NAME),
    ):
        raise AppError(403, "forbidden", "CSRF verification failed")


def _require_active_controller(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    controller_epoch: int | None,
) -> None:
    if controller_epoch is None:
        db.commit()
        raise AppError(409, "mdt_controller_stale", "Reconnect the host controller before managing admission")
    assert_mdt_host_controller(
        db,
        actor_user_id=actor_user_id,
        transcript_id=transcript_id,
        meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    )


def _guest_liveness(db: Session, *, transcript_id: UUID, meeting_id: UUID) -> dict[str, object]:
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return live


@router.post(
    "/meetings/{transcript_id}/invitations",
    response_model=MDTInvitationCreated,
    status_code=201,
    responses=error_responses,
)
@limiter.limit("12/minute")
def host_create_invitation(
    transcript_id: UUID,
    payload: MDTInvitationCreate,
    request: Request,
    response: Response,
    controller_epoch: int | None = Header(default=None, alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if live.get("phase") != "preparing":
        _require_active_controller(
            db, actor_user_id=context.user.id, transcript_id=transcript_id,
            meeting_id=meeting["meeting_id"], controller_epoch=controller_epoch,
        )
        if not live.get("host_connected"):
            db.commit()
            raise AppError(409, "mdt_host_not_connected", "Reconnect the host controller before rotating an invitation")
    grant = create_invitation(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], expires_at=payload.expires_at,
        require_pin=payload.require_pin,
    )
    fragment = urlencode({
        "transcript_id": str(transcript_id),
        "meeting_id": str(meeting["meeting_id"]),
        "invite": f"{grant.selector}.{grant.token}",
    })
    invitation_url = f"/mdt/join#{fragment}"
    response.headers["Location"] = invitation_url
    db.commit()
    return MDTInvitationCreated(
        invitation_id=grant.invitation_id, expires_at=grant.expires_at,
        invitation_url=invitation_url, pin=grant.pin,
    )


@router.get("/meetings/{transcript_id}/invitations/active", responses=error_responses)
def host_read_active_invitation(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    """Explicit owner-only redisplay of the current reusable link and PIN."""
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    projection = read_active_invitation(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"],
    )
    invitation_url = f"/mdt/join#{urlencode({
        'transcript_id': str(transcript_id),
        'meeting_id': str(meeting['meeting_id']),
        'invite': f'{projection.selector}.{projection.token}',
    })}"
    db.commit()
    return {"invitation_id": projection.invitation_id, "expires_at": projection.expires_at,
            "invitation_url": invitation_url, "pin": projection.pin}


@router.delete(
    "/meetings/{transcript_id}/invitations/{invitation_id}",
    status_code=204,
    responses=error_responses,
)
def host_revoke_invitation(
    transcript_id: UUID,
    invitation_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    revoke_invitation(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], invitation_id=invitation_id,
    )
    db.commit()
    response.status_code = 204
    return response


@router.get(
    "/meetings/{transcript_id}/waiting",
    response_model=MDTWaitingEntryList,
    responses=error_responses,
)
def host_list_waiting(
    transcript_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    rows = list_waiting_entries(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"],
    )
    db.commit()
    return MDTWaitingEntryList(items=[MDTWaitingEntryDetail(
        waiting_entry_id=row.waiting_entry_id, display_name=row.display_name,
        role_id=row.role_id, role=row.role, optional_name=row.optional_name, created_at=row.created_at,
    ) for row in rows])


@router.get(
    "/meetings/{transcript_id}/participants",
    response_model=MDTParticipantRosterPage,
    responses=error_responses,
)
def host_list_participants(
    transcript_id: UUID,
    response: Response,
    after: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    page = list_participant_roster(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], after=after, limit=limit,
    )
    db.commit()
    return MDTParticipantRosterPage(
        items=[MDTParticipantRosterEntry(
            participant_id=row.participant_id, display_name=row.display_name,
            state=row.state, created_at=row.created_at, role_id=row.role_id,
            role=row.role, optional_name=row.optional_name,
        ) for row in page.items],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/meetings/{transcript_id}/waiting/{waiting_entry_id}/approve",
    response_model=MDTParticipantStatus,
    responses=error_responses,
)
@limiter.limit("12/minute")
def host_approve_waiting(
    transcript_id: UUID,
    waiting_entry_id: UUID,
    request: Request,
    response: Response,
    controller_epoch: int | None = Header(default=None, alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    _require_active_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], controller_epoch=controller_epoch,
    )
    if not live.get("host_connected"):
        db.commit()
        raise AppError(409, "mdt_host_not_connected", "Reconnect the host controller before admitting a participant")
    approve_waiting_entry(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], waiting_entry_id=waiting_entry_id,
    )
    db.commit()
    return MDTParticipantStatus(waiting_entry_id=waiting_entry_id, status="approved")


@router.delete(
    "/meetings/{transcript_id}/participants/{waiting_entry_id}",
    status_code=204,
    responses=error_responses,
)
def host_revoke_participant(
    transcript_id: UUID,
    waiting_entry_id: UUID,
    response: Response,
    controller_epoch: int | None = Header(default=None, alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    _require_active_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], controller_epoch=controller_epoch,
    )
    if not live.get("host_connected"):
        db.commit()
        raise AppError(409, "mdt_host_not_connected", "Reconnect the host controller before managing participants")
    revoke_participant(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], waiting_entry_id=waiting_entry_id,
    )
    db.commit()
    response.status_code = 204
    return response


@router.patch(
    "/meetings/{transcript_id}/participants/{participant_id}",
    response_model=MDTParticipantRosterEntry,
    responses=error_responses,
)
def host_rename_participant(
    transcript_id: UUID,
    participant_id: UUID,
    payload: MDTParticipantRenameRequest,
    response: Response,
    controller_epoch: int | None = Header(default=None, alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    meeting = read_mdt_meeting(db, context.user, transcript_id=transcript_id)
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting["meeting_id"])
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    _require_active_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], controller_epoch=controller_epoch,
    )
    if not live.get("host_connected"):
        db.commit()
        raise AppError(409, "mdt_host_not_connected", "Reconnect the host controller before managing participants")
    row = rename_participant(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting["meeting_id"], participant_id=participant_id,
        display_name=payload.display_name,
    )
    db.commit()
    return MDTParticipantRosterEntry(
        participant_id=row.participant_id, display_name=row.display_name,
        state=row.state, created_at=row.created_at, role_id=row.role_id,
        role=row.role, optional_name=row.optional_name,
    )


@router.get("/access/bootstrap", responses=error_responses)
@limiter.limit("120/minute")
def guest_bootstrap(request: Request, response: Response):
    _no_store(response)
    response.headers["X-CSRF-Token"] = getattr(request.state, "csrf_token", "")
    return {"ready": True}


@router.post(
    "/access/meetings/{transcript_id}/{meeting_id}/prejoin",
    response_model=MDTGuestPrejoinResponse,
    responses=error_responses,
)
@limiter.limit("5/minute")
def guest_prejoin(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MDTGuestPrejoinRequest,
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None, alias="Authorization"),
    _: None = Depends(_require_guest_csrf),
    db: Session = Depends(get_db),
):
    _no_store(response)
    invite_selector, invite_token = _invitation_authorization(authorization)
    details = verify_invitation_prejoin(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        invitation_selector=invite_selector, invitation_token=invite_token,
        pin=payload.pin,
    )
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if live.get("guests_suspended") or (
        live.get("phase") != "preparing" and not live.get("host_connected")
    ):
        db.commit()
        return MDTGuestPrejoinResponse(status="waiting_for_host")
    db.commit()
    return MDTGuestPrejoinResponse(status="ready", **details)


@router.post(
    "/access/meetings/{transcript_id}/{meeting_id}/join",
    response_model=MDTGuestWaitingStatus,
    responses=error_responses,
)
@limiter.limit("5/minute")
def guest_join(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MDTGuestJoinRequest,
    request: Request,
    response: Response,
    authorization: str | None = Header(default=None, alias="Authorization"),
    _: None = Depends(_require_guest_csrf),
    db: Session = Depends(get_db),
):
    _no_store(response)
    invite_selector, invite_token = _invitation_authorization(authorization)
    invitation_meeting_id = db.scalar(select(MDTInvitation.meeting_id).where(
        MDTInvitation.selector == invite_selector))
    invitation_meeting = db.get(MDTMeeting, invitation_meeting_id) if invitation_meeting_id else None
    if invitation_meeting is None or invitation_meeting.id != meeting_id or invitation_meeting.transcript_id != transcript_id:
        raise AppError(404, "mdt_invitation_invalid", "Invitation is invalid or expired")
    _reject_live_room_grant_replacement(
        request, db, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    browser_binding = secrets.token_urlsafe(32)
    waiting = enter_waiting_room(
        db, invitation_selector=invite_selector, invitation_token=invite_token,
        browser_binding=browser_binding, display_name=payload.display_name,
        role_id=payload.role_id, pin=payload.pin,
    )
    live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.rollback()
        # Repeat the lazy close in a clean transaction, committing only the
        # control transition and leaving the one-use invitation unconsumed.
        live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        if live.get("room_status") == "open":
            db.rollback()
        else:
            db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    cookie_path = _room_cookie_path(transcript_id, meeting_id)
    response.set_cookie(
        WAITING_COOKIE, f"{waiting.selector}.{waiting.token}",
        max_age=max(1, int((waiting.expires_at - datetime.now(timezone.utc)).total_seconds())),
        httponly=True,
        secure=should_set_secure_cookie(request_url=str(request.url), forwarded_proto=request.headers.get("x-forwarded-proto")),
        samesite=COOKIE_SAMESITE,
        path=cookie_path,
    )
    _set_admission_cookie(
        request, response, name=BROWSER_COOKIE, value=browser_binding,
        expires_at=waiting.expires_at, path=cookie_path,
    )
    # A kicked participant may still have a stale guest cookie scoped to this
    # room. Clear it when issuing a new waiting grant so leave acts on the new
    # admission rather than the revoked credential.
    _clear_admission_cookie(request, response, name=GUEST_COOKIE, path=cookie_path)
    db.commit()
    return MDTGuestWaitingStatus(status="waiting")


@router.get(
    "/access/meetings/{transcript_id}/{meeting_id}/waiting",
    response_model=MDTGuestWaitingStatus,
    responses=error_responses,
)
@limiter.limit("600/minute")
def guest_waiting_status(
    transcript_id: UUID,
    meeting_id: UUID,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    selector, token = _parse_grant(request.cookies.get(WAITING_COOKIE), code="mdt_waiting_credential_invalid")
    waiting = authorize_waiting(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        selector=selector, token=token, browser_binding=_browser_binding(request),
    )
    live = _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    entry = db.get(MDTWaitingEntry, waiting.waiting_entry_id)
    if entry is None or entry.status not in {"waiting", "approved"}:
        raise AppError(404, "mdt_waiting_credential_invalid", "Waiting-room access is invalid or expired")
    result = MDTGuestWaitingStatus(status=entry.status)
    if live.get("guests_suspended") or (
        live.get("phase") != "preparing" and not live.get("host_connected")
    ):
        result = MDTGuestWaitingStatus(status="waiting_for_host")
    db.commit()
    return result


@router.post(
    "/access/meetings/{transcript_id}/{meeting_id}/redeem",
    response_model=MDTGuestWaitingStatus,
    responses=error_responses,
)
@limiter.limit("60/minute")
def guest_redeem_approval(
    transcript_id: UUID,
    meeting_id: UUID,
    request: Request,
    response: Response,
    _: None = Depends(_require_guest_csrf),
    db: Session = Depends(get_db),
):
    _no_store(response)
    selector, token = _parse_grant(request.cookies.get(WAITING_COOKIE), code="mdt_waiting_credential_invalid")
    browser_binding = _browser_binding(request)
    authorize_waiting(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        selector=selector, token=token, browser_binding=browser_binding,
    )
    _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    guest = redeem_approval(db, selector=selector, token=token, browser_binding=browser_binding)
    cookie_path = _room_cookie_path(transcript_id, meeting_id)
    _set_admission_cookie(
        request, response, name=GUEST_COOKIE, value=f"{guest.selector}.{guest.token}",
        expires_at=guest.expires_at, path=cookie_path,
    )
    _set_admission_cookie(
        request, response, name=BROWSER_COOKIE, value=browser_binding,
        expires_at=guest.expires_at, path=cookie_path,
    )
    _clear_admission_cookie(request, response, name=WAITING_COOKIE, path=cookie_path)
    db.commit()
    return MDTGuestWaitingStatus(status="approved")


@router.get(
    "/access/meetings/{transcript_id}/{meeting_id}",
    response_model=MDTGuestRoomProjection,
    responses=error_responses,
)
@limiter.limit("600/minute")
def guest_room_projection(
    transcript_id: UUID,
    meeting_id: UUID,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    selector, token = _parse_grant(request.cookies.get(GUEST_COOKIE), code="mdt_guest_credential_invalid")
    authorize_guest(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        selector=selector, token=token, browser_binding=_browser_binding(request),
    )
    live = _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    owner = db.get(User, owner_id) if owner_id else None
    if owner is None:
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    agenda = list_mdt_agenda(db, owner, transcript_id=transcript_id)
    selection = read_mdt_selection(db, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id)
    meeting = db.get(MDTMeeting, meeting_id)
    result = MDTGuestRoomProjection(
        meeting=MDTGuestMeeting(meeting_id=meeting_id),
        agenda=[MDTGuestAgendaEntry(
            id=item["id"], position=item["position"], patient_name=item["patient_name"],
            hospital_id=item["hospital_id"], nhs_number=item["nhs_number"],
            date_of_birth=item["date_of_birth"],
        ) for item in agenda],
        room_status="open",
        phase=live["phase"],
        capture_state=live["capture_state"],
        host_connected=bool(live["host_connected"]),
        selection_known=selection["selection_known"],
        selected_patient_id=selection["selected_patient_id"],
        review_focus_patient_id=meeting.review_focus_patient_id if meeting else None,
        review_focus_revision=meeting.review_focus_revision if meeting else 0,
    )
    db.commit()
    return result


@router.post("/access/meetings/{transcript_id}/{meeting_id}/leave", status_code=204, responses=error_responses)
@limiter.limit("60/minute")
def guest_leave(
    transcript_id: UUID,
    meeting_id: UUID,
    request: Request,
    response: Response,
    _: None = Depends(_require_guest_csrf),
    db: Session = Depends(get_db),
):
    _no_store(response)
    grant = request.cookies.get(GUEST_COOKIE) or request.cookies.get(WAITING_COOKIE)
    if grant:
        selector, token = _parse_grant(grant, code="mdt_room_credential_invalid")
        scoped = db.scalar(select(MDTRoomCredential.id).join(
            MDTMeeting, MDTMeeting.id == MDTRoomCredential.meeting_id,
        ).where(
            MDTRoomCredential.selector == selector,
            MDTMeeting.transcript_id == transcript_id,
            MDTMeeting.id == meeting_id,
        ))
        if scoped is None:
            raise AppError(404, "mdt_room_credential_invalid", "Room access is invalid or expired")
        try:
            leave_room(db, selector=selector, token=token, browser_binding=_browser_binding(request))
        except AppError as exc:
            # A closed/expired room already denies all access; cookie removal is still safe.
            if exc.code not in {"mdt_room_not_found", "mdt_room_credential_invalid"}:
                raise
    cookie_path = _room_cookie_path(transcript_id, meeting_id)
    _clear_admission_cookie(request, response, name=GUEST_COOKIE, path=cookie_path)
    _clear_admission_cookie(request, response, name=WAITING_COOKIE, path=cookie_path)
    _clear_admission_cookie(request, response, name=BROWSER_COOKIE, path=cookie_path)
    db.commit()
    response.status_code = 204
    return response
