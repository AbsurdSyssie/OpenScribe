"""MDT capture controls and source metadata APIs; audio transport is separate."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, StrictBool, StrictStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import AppError
from app.main import (
    AuthenticatedContext, error_responses, limiter, require_api_csrf,
    require_full_context,
)
from app.models import Transcript
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_roles import MDTMeetingRole
from app.routes.mdt_access_api import (
    GUEST_COOKIE, _browser_binding, _guest_liveness,
    _no_store, _parse_grant, _require_guest_csrf,
)
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH
from app.services.mdt_access import AuthorizedGuest, authorize_guest
from app.services.mdt_capture import (
    MDT_MAX_LABEL_LENGTH,
    MDT_MAX_SAMPLE_OFFSET,
    MDT_MAX_SEQUENCE_NO,
    MDT_MAX_SOURCE_ROSTER,
    MDTRosterInput,
    create_mdt_source,
    append_mdt_source_roster_entry,
    set_mdt_source_mute,
)
from app.services.mdt_control import assert_mdt_host_controller, transition_capture
from app.services.mdt_source_projection import list_mdt_source_projection, read_mdt_source_resume
from app.services.mdt_source_settings import require_mdt_diarization_provider, set_mdt_source_diarization
from app.services.mdt_rooms import _decrypt


class CaptureTransitionRequest(BaseModel):
    action: Literal["start", "pause", "resume", "stop"]
    expected_selection_revision: int | None = Field(default=None, ge=0, le=MAX_CONTROLLER_EPOCH, strict=True)

    model_config = {"extra": "forbid"}


class CaptureProjection(BaseModel):
    meeting_id: UUID
    room_status: Literal["open", "closed"]
    closed_at: datetime | None = None
    capture_state: Literal["idle", "recording", "paused", "stopped"]
    capture_epoch: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH)
    host_lease_expires_at: datetime | None = None
    host_last_seen_at: datetime | None = None
    host_disconnected_at: datetime | None = None
    phase: Literal["preparing", "open", "recording", "paused", "review", "closed"]
    is_new_room: bool
    opened_at: datetime | None = None
    review_started_at: datetime | None = None
    guests_suspended: bool
    revision: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH)

    model_config = {"extra": "forbid"}


class SourceRosterLink(BaseModel):
    display_name: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]
    waiting_entry_id: UUID | None = None

    model_config = {"extra": "forbid"}


class SourceRosterAppendRequest(BaseModel):
    display_name: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]
    waiting_entry_id: UUID | None = None

    model_config = {"extra": "forbid"}


class HostSourceCreate(BaseModel):
    source_label: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]
    roster: list[SourceRosterLink] = Field(default_factory=list, max_length=MDT_MAX_SOURCE_ROSTER)
    diarization_enabled: StrictBool = False

    model_config = {"extra": "forbid"}


SharedName = Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]


class GuestSourceCreate(BaseModel):
    source_label: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]
    participant_muted: StrictBool = False
    shared_names: list[SharedName] = Field(default_factory=list, max_length=MDT_MAX_SOURCE_ROSTER - 1)

    model_config = {"extra": "forbid"}


class HostSourceMuteRequest(BaseModel):
    host_muted: StrictBool

    model_config = {"extra": "forbid"}


class GuestSourceMuteRequest(BaseModel):
    participant_muted: StrictBool

    model_config = {"extra": "forbid"}


class SourceDiarizationRequest(BaseModel):
    diarization_enabled: StrictBool

    model_config = {"extra": "forbid"}


class SourceDiarizationProjection(SourceDiarizationRequest):
    source_id: UUID


class SourceCreated(BaseModel):
    source_id: UUID
    meeting_id: UUID
    source_kind: Literal["host", "participant"]
    host_muted: bool
    participant_muted: bool
    diarization_enabled: bool = False

    model_config = {"extra": "forbid"}


class SourceRosterProjection(BaseModel):
    source_id: UUID
    source_kind: Literal["host", "participant"]
    owner_waiting_entry_id: UUID | None = None
    shared_microphone: bool = False
    label: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]
    participant_name: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)] | None = None
    host_muted: bool
    participant_muted: bool
    diarization_enabled: bool = False
    roster: list[Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]] = Field(
        max_length=MDT_MAX_SOURCE_ROSTER,
    )

    model_config = {"extra": "forbid"}


class HostSourceList(BaseModel):
    items: list[SourceRosterProjection] = Field(max_length=16)

    model_config = {"extra": "forbid"}


class SourceResumeProjection(BaseModel):
    source_id: UUID | None
    host_muted: bool
    participant_muted: bool
    capture_state: Literal["idle", "recording", "paused", "stopped"]
    capture_epoch: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH)
    next_sequence_no: int = Field(ge=0, le=MDT_MAX_SEQUENCE_NO)
    next_sample_offset: int = Field(ge=0, le=MDT_MAX_SAMPLE_OFFSET)

    model_config = {"extra": "forbid"}


class SourceMuteProjection(BaseModel):
    source_id: UUID
    host_muted: bool
    participant_muted: bool

    model_config = {"extra": "forbid"}


class SourceRosterAppendProjection(BaseModel):
    roster_entry_id: UUID
    display_name: Annotated[StrictStr, Field(min_length=1, max_length=MDT_MAX_LABEL_LENGTH)]

    model_config = {"extra": "forbid"}


router = APIRouter(
    prefix="/api/v1/mdt",
    dependencies=[Depends(require_api_csrf)],
)


def _guest_authorization(
    db: Session,
    request: Request,
    *,
    transcript_id: UUID,
    meeting_id: UUID,
) -> AuthorizedGuest:
    selector, token = _parse_grant(
        request.cookies.get(GUEST_COOKIE), code="mdt_guest_credential_invalid",
    )
    return authorize_guest(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        selector=selector, token=token, browser_binding=_browser_binding(request),
    )


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/capture",
    response_model=CaptureProjection,
    responses=error_responses,
)
def host_transition_capture(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: CaptureTransitionRequest,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = transition_capture(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, action=payload.action,
        expected_selection_revision=payload.expected_selection_revision,
        require_selection_ack=True,
    )
    return CaptureProjection(**result)


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/sources",
    response_model=SourceCreated,
    status_code=201,
    responses=error_responses,
)
def host_register_source(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: HostSourceCreate,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    if payload.diarization_enabled:
        try:
            # Authorize and lock the canonical owner/room/control scope before
            # resolving team provider capability. Unsupported opt-in must not
            # create a source or expose team configuration to an unauthorized caller.
            assert_mdt_host_controller(
                db, actor_user_id=context.user.id, transcript_id=transcript_id,
                meeting_id=meeting_id, controller_epoch=controller_epoch,
            )
            root = db.get(Transcript, transcript_id)
            if root is None:
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            require_mdt_diarization_provider(db, team_id=root.team_id)
        except Exception:
            db.rollback()
            raise
    result = create_mdt_source(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_label=payload.source_label, source_kind="host",
        actor_user_id=context.user.id, controller_epoch=controller_epoch,
        roster=tuple(MDTRosterInput(item.display_name, item.waiting_entry_id) for item in payload.roster),
        diarization_enabled=payload.diarization_enabled,
    )
    return SourceCreated(**result)


@router.get(
    "/meetings/{transcript_id}/{meeting_id}/sources",
    response_model=HostSourceList,
    responses=error_responses,
)
def host_list_sources(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    assert_mdt_host_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch,
    )
    items = list_mdt_source_projection(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    db.commit()
    return HostSourceList(items=[SourceRosterProjection(**item) for item in items])


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/roster",
    response_model=SourceRosterAppendProjection,
    responses=error_responses,
)
def host_append_source_roster_entry(
    transcript_id: UUID,
    meeting_id: UUID,
    source_id: UUID,
    payload: SourceRosterAppendRequest,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = append_mdt_source_roster_entry(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_id=source_id, actor_user_id=context.user.id,
        controller_epoch=controller_epoch, display_name=payload.display_name,
        waiting_entry_id=payload.waiting_entry_id,
    )
    projection = SourceRosterAppendProjection(**result)
    db.commit()
    return projection


@router.get(
    "/meetings/{transcript_id}/{meeting_id}/sources/self/resume",
    response_model=SourceResumeProjection,
    responses=error_responses,
)
def host_source_resume(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    assert_mdt_host_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch,
    )
    result = read_mdt_source_resume(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    db.commit()
    return SourceResumeProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/mute",
    response_model=SourceMuteProjection,
    responses=error_responses,
)
def host_mute_source(
    transcript_id: UUID,
    meeting_id: UUID,
    source_id: UUID,
    payload: HostSourceMuteRequest,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_mdt_source_mute(
        db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
        host_muted=payload.host_muted, actor_user_id=context.user.id,
        controller_epoch=controller_epoch,
    )
    return SourceMuteProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/diarization",
    response_model=SourceDiarizationProjection,
    responses=error_responses,
)
def host_set_source_diarization(
    transcript_id: UUID,
    meeting_id: UUID,
    source_id: UUID,
    payload: SourceDiarizationRequest,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    return SourceDiarizationProjection(**set_mdt_source_diarization(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, source_id=source_id, controller_epoch=controller_epoch,
        enabled=payload.diarization_enabled,
    ))


@router.post(
    "/access/meetings/{transcript_id}/{meeting_id}/sources",
    response_model=SourceCreated,
    status_code=201,
    responses=error_responses,
    dependencies=[Depends(_require_guest_csrf)],
)
@limiter.limit("30/minute")
def guest_register_source(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: GuestSourceCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    guest = _guest_authorization(
        db, request, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    live = _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    entry = db.scalar(select(MDTWaitingEntry).where(
        MDTWaitingEntry.id == guest.waiting_entry_id,
        MDTWaitingEntry.meeting_id == meeting_id,
        MDTWaitingEntry.status == "approved",
    ))
    if entry is None:
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    owner_id = db.scalar(select(Transcript.owner_user_id).where(Transcript.id == transcript_id))
    role = db.scalar(select(MDTMeetingRole).where(
        MDTMeetingRole.id == entry.role_id,
        MDTMeetingRole.meeting_id == meeting_id,
    )) if entry.role_id is not None else None
    role_label = _decrypt(
        db, owner_id=owner_id, table="mdt_meeting_roles", field="label_encrypted",
        record_id=role.id, stored=role.label_encrypted,
    ) if role is not None else None
    optional_name = _decrypt(
        db, owner_id=owner_id, table="mdt_waiting_entries", field="display_name",
        record_id=entry.id, stored=entry.display_name_encrypted,
    )
    participant_label = " · ".join(value for value in (role_label, optional_name) if value)
    if not participant_label:
        db.commit()
        raise AppError(500, "mdt_source_invalid", "Saved participant details are unavailable")
    result = create_mdt_source(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_label=payload.source_label, source_kind="participant", guest=guest,
        participant_muted=payload.participant_muted,
        roster=(MDTRosterInput(participant_label, guest.waiting_entry_id), *(
            MDTRosterInput(name) for name in payload.shared_names
        )),
    )
    return SourceCreated(**result)


@router.get(
    "/access/meetings/{transcript_id}/{meeting_id}/sources/self/resume",
    response_model=SourceResumeProjection,
    responses=error_responses,
)
@limiter.limit("600/minute")
def guest_source_resume(
    transcript_id: UUID,
    meeting_id: UUID,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    guest = _guest_authorization(
        db, request, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    live = _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # SessionLocal disables autoflush; persist a lease-expiry pause before the
    # later state projection refreshes the locked control row from SQL.
    db.flush()
    result = read_mdt_source_resume(
        db, guest=guest, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    db.commit()
    return SourceResumeProjection(**result)


@router.patch(
    "/access/meetings/{transcript_id}/{meeting_id}/sources/self/mute",
    response_model=SourceMuteProjection,
    responses=error_responses,
    dependencies=[Depends(_require_guest_csrf)],
)
@limiter.limit("60/minute")
def guest_self_mute(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: GuestSourceMuteRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    guest = _guest_authorization(
        db, request, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    live = _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    if live.get("room_status") != "open":
        db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # The source lookup locks and refreshes control state below. Flush the
    # lazy disconnect pause first so it cannot read the old recording value.
    db.flush()
    own = read_mdt_source_resume(
        db, guest=guest, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    if own["source_id"] is None:
        raise AppError(404, "mdt_source_not_found", "Capture source was not found")
    result = set_mdt_source_mute(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        source_id=own["source_id"], participant_muted=payload.participant_muted, guest=guest,
    )
    return SourceMuteProjection(**result)
