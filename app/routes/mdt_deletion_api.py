"""Host-only, explicitly selected MDT contribution erasure."""
from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field, StrictBool, StrictInt, model_validator
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import AuthenticatedContext, error_responses, require_api_csrf, require_full_context
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_contribution_deletion import delete_mdt_contribution


class MDTDeletionRange(BaseModel):
    start: Annotated[StrictInt, Field(ge=0, le=8_388_608)]
    end: Annotated[StrictInt, Field(ge=1, le=8_388_608)]

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def ordered_range(self) -> MDTDeletionRange:
        if self.end <= self.start:
            raise ValueError("Select a nonempty range")
        return self


class MDTDeletionSelection(BaseModel):
    result_id: UUID
    expected_revision: Annotated[StrictInt, Field(ge=0, le=MAX_CONTROLLER_EPOCH)]
    ranges: list[MDTDeletionRange] = Field(min_length=1, max_length=100)

    model_config = {"extra": "forbid"}


class MDTContributionDeletionRequest(BaseModel):
    request_id: UUID
    selections: list[MDTDeletionSelection] = Field(default_factory=list, max_length=50)
    remove_waiting_entry_id: UUID | None = None
    delete_exclusive_source: StrictBool = False
    confirm_wider_audio: StrictBool = False

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def explicit_scope(self) -> MDTContributionDeletionRequest:
        if self.delete_exclusive_source:
            if self.remove_waiting_entry_id is None or self.selections:
                raise ValueError("Exclusive source deletion requires one participant and no text selections")
        elif not self.selections:
            raise ValueError("Select the contribution to delete")
        ids = [item.result_id for item in self.selections]
        if len(ids) != len(set(ids)):
            raise ValueError("Use one selection entry for each transcript result")
        return self


class MDTDeletedResultRevision(BaseModel):
    result_id: UUID
    revision: int = Field(ge=1)


class MDTContributionDeletionResponse(BaseModel):
    operation_id: UUID
    replayed: bool
    result_revisions: list[MDTDeletedResultRevision]
    warning_count: int = Field(ge=0)
    cleanup_pending: bool


router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/contribution-deletions",
    response_model=MDTContributionDeletionResponse,
    responses=error_responses,
)
def host_delete_contribution(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MDTContributionDeletionRequest,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = delete_mdt_contribution(
            db, actor_user_id=context.user.id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch,
            request_id=payload.request_id,
            selections=[{
                "result_id": item.result_id, "expected_revision": item.expected_revision,
                "ranges": [(span.start, span.end) for span in item.ranges],
            } for item in payload.selections],
            remove_waiting_entry_id=payload.remove_waiting_entry_id,
            delete_exclusive_source=payload.delete_exclusive_source,
            confirm_wider_audio=payload.confirm_wider_audio,
        )
        reply = MDTContributionDeletionResponse(**result)
        db.commit()
        return reply
    except Exception:
        db.rollback()
        raise
