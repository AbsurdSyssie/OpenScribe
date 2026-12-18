"""Owner-only MDT host controller acquisition and lifecycle commands."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import AuthenticatedContext, error_responses, require_api_csrf, require_full_context
from app.services.mdt_control import (
    acquire_host_controller, close_mdt_meeting, finish_mdt_discussion,
    heartbeat_host_controller, open_mdt_meeting, restore_mdt_guests,
    resume_mdt_discussion,
)
from app.services.mdt_timeline import read_mdt_selection, select_mdt_patient, undo_mdt_patient_switch


MAX_CONTROLLER_EPOCH = 9_223_372_036_854_775_807


class MDTControllerProjection(BaseModel):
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


class MDTControllerAcquired(MDTControllerProjection):
    controller_epoch: int = Field(ge=1, le=MAX_CONTROLLER_EPOCH)


class MDTSelectionProjection(BaseModel):
    meeting_id: UUID
    selection_known: bool
    selected_patient_id: UUID | None
    selected_at: datetime | None
    event_order: int | None
    revision: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH)
    undo_deadline_at: datetime | None = None
    undo_switch_revision: int | None = None
    departed_patient_id: UUID | None = None

    model_config = {"extra": "forbid"}


class MDTSelectionUndo(BaseModel):
    expected_revision: int = Field(ge=1, le=MAX_CONTROLLER_EPOCH, strict=True)

    model_config = {"extra": "forbid"}


class MDTSelectionUpdate(BaseModel):
    selected_patient_id: UUID | None
    expected_revision: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH, strict=True)

    model_config = {"extra": "forbid"}


router = APIRouter(
    prefix="/api/v1/mdt",
    dependencies=[Depends(require_api_csrf)],
)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/host-control",
    response_model=MDTControllerAcquired,
    responses=error_responses,
)
def acquire_controller(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    takeover: bool = False,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = acquire_host_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        takeover=takeover,
    )
    return MDTControllerAcquired(**result)


@router.post("/meetings/{transcript_id}/{meeting_id}/open", response_model=MDTControllerAcquired, responses=error_responses)
def open_meeting(
    transcript_id: UUID, meeting_id: UUID, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    return MDTControllerAcquired(**open_mdt_meeting(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
    ))


@router.post("/meetings/{transcript_id}/{meeting_id}/finish", response_model=MDTControllerProjection, responses=error_responses)
def finish_discussion(
    transcript_id: UUID, meeting_id: UUID, response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    return MDTControllerProjection(**finish_mdt_discussion(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    ))


@router.post("/meetings/{transcript_id}/{meeting_id}/resume-discussion", response_model=MDTControllerProjection, responses=error_responses)
def resume_discussion(
    transcript_id: UUID, meeting_id: UUID, response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    return MDTControllerProjection(**resume_mdt_discussion(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    ))


@router.post("/meetings/{transcript_id}/{meeting_id}/restore-guests", response_model=MDTControllerProjection, responses=error_responses)
def restore_guests(
    transcript_id: UUID, meeting_id: UUID, response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    return MDTControllerProjection(**restore_mdt_guests(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    ))


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/host-control/heartbeat",
    response_model=MDTControllerProjection,
    responses=error_responses,
)
def heartbeat_controller(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = heartbeat_host_controller(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    )
    return MDTControllerProjection(**result)


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/close",
    response_model=MDTControllerProjection,
    responses=error_responses,
)
def close_meeting(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = close_mdt_meeting(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch,
    )
    return MDTControllerProjection(**result)


@router.get(
    "/meetings/{transcript_id}/{meeting_id}/selection",
    response_model=MDTSelectionProjection,
    responses=error_responses,
)
def get_selection(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = read_mdt_selection(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
    )
    return MDTSelectionProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/selection",
    response_model=MDTSelectionProjection,
    responses=error_responses,
)
def update_selection(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MDTSelectionUpdate,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = select_mdt_patient(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch, selected_patient_id=payload.selected_patient_id,
        expected_revision=payload.expected_revision,
    )
    db.commit()
    return MDTSelectionProjection(**result)


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/selection/undo",
    response_model=MDTSelectionProjection,
    responses=error_responses,
)
def undo_selection(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MDTSelectionUndo,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = undo_mdt_patient_switch(
        db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch, expected_revision=payload.expected_revision,
    )
    db.commit()
    return MDTSelectionProjection(**result)
