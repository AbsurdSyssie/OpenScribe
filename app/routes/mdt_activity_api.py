"""Authenticated MDT speech-activity transport and viewer polling."""
from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import AuthenticatedContext, error_responses, limiter, require_api_csrf, require_full_context
from app.routes.mdt_access_api import _require_guest_csrf, _no_store
from app.routes.mdt_capture_api import _guest_authorization, _guest_liveness
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_speech_activity import (
    begin_mdt_speech_activity_publisher,
    end_mdt_speech_activity_publisher,
    publish_mdt_speech_activity,
    read_mdt_speech_activity_projection,
)

router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])
HOST_SOURCE = "/meetings/{transcript_id}/{meeting_id}/sources/{source_id}"
GUEST_SOURCE = "/access" + HOST_SOURCE
SAFE_SEQUENCE_MAX = 9_007_199_254_740_991

ControllerEpoch = Annotated[int, Header(alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH)]


class ActivityScopeRequest(BaseModel):
    capture_epoch: int = Field(ge=1, le=MAX_CONTROLLER_EPOCH, strict=True)
    source_generation_id: UUID

    model_config = {"extra": "forbid"}


class ActivityPublishRequest(ActivityScopeRequest):
    publisher_nonce: UUID
    sequence: int = Field(ge=1, le=SAFE_SEQUENCE_MAX, strict=True)
    active: StrictBool


class ActivityEndRequest(ActivityScopeRequest):
    publisher_nonce: UUID


class ActivityBeginResponse(BaseModel):
    status: Literal["ready", "unavailable"]
    publisher_nonce: UUID | None
    valid_until_ms: int | None

    model_config = {"extra": "forbid"}


class ActivityWriteResponse(BaseModel):
    status: Literal["stored", "stale", "missing", "expired", "ended", "unavailable"]

    model_config = {"extra": "forbid"}


class ActivitySourceResponse(BaseModel):
    source_id: UUID
    source_generation_id: UUID | None
    source_label: str
    roster_names: list[str]
    host_muted: bool
    participant_muted: bool
    status: Literal["fresh", "unavailable"]
    active: bool | None
    valid_for_ms: int = Field(ge=0, le=3_000)

    model_config = {"extra": "forbid"}


class ActivityProjectionResponse(BaseModel):
    enabled: bool
    capture_epoch: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH)
    capture_state: Literal["idle", "recording", "paused", "stopped"]
    sources: list[ActivitySourceResponse] = Field(max_length=16)

    model_config = {"extra": "forbid"}


def _write_scope(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    payload: ActivityScopeRequest, actor_user_id: UUID | None,
    controller_epoch: int | None, guest: AuthorizedGuest | None,
) -> dict[str, object]:
    return {
        "db": db, "transcript_id": transcript_id, "meeting_id": meeting_id,
        "source_id": source_id, "capture_epoch": payload.capture_epoch,
        "source_generation_id": payload.source_generation_id,
        "actor_user_id": actor_user_id, "controller_epoch": controller_epoch,
        "guest": guest,
    }


@router.post(HOST_SOURCE + "/speech-activity/begin", response_model=ActivityBeginResponse, responses=error_responses)
@limiter.limit("240/minute")
def host_begin_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityScopeRequest,
    request: Request, response: Response, controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = begin_mdt_speech_activity_publisher(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=context.user.id,
                           controller_epoch=controller_epoch, guest=None),
        )
        db.commit()
        return ActivityBeginResponse(**result)
    except Exception:
        db.rollback()
        raise


@router.post(GUEST_SOURCE + "/speech-activity/begin", response_model=ActivityBeginResponse, responses=error_responses)
@limiter.limit("240/minute")
def guest_begin_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityScopeRequest,
    request: Request, response: Response, _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
        result = begin_mdt_speech_activity_publisher(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=None,
                           controller_epoch=None, guest=guest),
        )
        db.commit()
        return ActivityBeginResponse(**result)
    except Exception:
        db.rollback()
        raise


@router.post(HOST_SOURCE + "/speech-activity/publish", response_model=ActivityWriteResponse, responses=error_responses)
# One-second refreshes from sixteen sources need 960 requests/minute per client IP.
@limiter.limit("1200/minute")
def host_publish_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityPublishRequest,
    request: Request, response: Response, controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = publish_mdt_speech_activity(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=context.user.id,
                           controller_epoch=controller_epoch, guest=None),
            publisher_nonce=payload.publisher_nonce, sequence=payload.sequence, active=payload.active,
        )
        db.commit()
        return ActivityWriteResponse(**result)
    except Exception:
        db.rollback()
        raise


@router.post(GUEST_SOURCE + "/speech-activity/publish", response_model=ActivityWriteResponse, responses=error_responses)
@limiter.limit("1200/minute")
def guest_publish_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityPublishRequest,
    request: Request, response: Response, _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
        result = publish_mdt_speech_activity(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=None,
                           controller_epoch=None, guest=guest),
            publisher_nonce=payload.publisher_nonce, sequence=payload.sequence, active=payload.active,
        )
        db.commit()
        return ActivityWriteResponse(**result)
    except Exception:
        db.rollback()
        raise


@router.post(HOST_SOURCE + "/speech-activity/end", response_model=ActivityWriteResponse, responses=error_responses)
@limiter.limit("240/minute")
def host_end_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityEndRequest,
    request: Request, response: Response, controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = end_mdt_speech_activity_publisher(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=context.user.id,
                           controller_epoch=controller_epoch, guest=None),
            publisher_nonce=payload.publisher_nonce,
        )
        db.commit()
        return ActivityWriteResponse(**result)
    except Exception:
        db.rollback()
        raise


@router.post(GUEST_SOURCE + "/speech-activity/end", response_model=ActivityWriteResponse, responses=error_responses)
@limiter.limit("240/minute")
def guest_end_activity(
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, payload: ActivityEndRequest,
    request: Request, response: Response, _: None = Depends(_require_guest_csrf), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
        result = end_mdt_speech_activity_publisher(
            **_write_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                           source_id=source_id, payload=payload, actor_user_id=None,
                           controller_epoch=None, guest=guest),
            publisher_nonce=payload.publisher_nonce,
        )
        db.commit()
        return ActivityWriteResponse(**result)
    except Exception:
        db.rollback()
        raise


def _activity_projection(
    db: Session, *, transcript_id: UUID, meeting_id: UUID,
    actor_user_id: UUID | None = None, guest: AuthorizedGuest | None = None,
) -> ActivityProjectionResponse:
    result = read_mdt_speech_activity_projection(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        actor_user_id=actor_user_id, guest=guest,
    )
    return ActivityProjectionResponse(**result)


@router.get("/meetings/{transcript_id}/{meeting_id}/speech-activity", response_model=ActivityProjectionResponse, responses=error_responses)
# Polls are separate from room/clinical state and allow sixteen viewers at one-second intervals.
@limiter.limit("1200/minute")
def host_read_activity(
    transcript_id: UUID, meeting_id: UUID, request: Request, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = _activity_projection(db, transcript_id=transcript_id, meeting_id=meeting_id,
                                      actor_user_id=context.user.id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.get("/access/meetings/{transcript_id}/{meeting_id}/speech-activity", response_model=ActivityProjectionResponse, responses=error_responses)
@limiter.limit("1200/minute")
def guest_read_activity(
    transcript_id: UUID, meeting_id: UUID, request: Request, response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        guest = _guest_authorization(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
        _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        db.flush()
        result = _activity_projection(db, transcript_id=transcript_id, meeting_id=meeting_id,
                                      guest=guest)
        # Preserve the guest denial and durable closure if liveness changed
        # during the projection, including the empty newly-closed response.
        _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
