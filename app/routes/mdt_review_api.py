"""Owner-only transcript review and character-range assignment for MDT."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import AppError
from app.main import AuthenticatedContext, error_responses, require_api_csrf, require_full_context
from app.models_mdt_results import MDTTranscriptionResult
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_assignment_ranges import InvalidTextSelection, StaleAssignmentRevision
from app.services.mdt_assignments import read_mdt_result_assignments, reassign_mdt_text_range
from app.services.mdt_rooms import _meeting_scope


class MDTResultListItem(BaseModel):
    result_id: UUID
    source_id: UUID
    capture_epoch: int
    sequence_no: int
    available_at: datetime


class MDTResultList(BaseModel):
    items: list[MDTResultListItem]
    next_cursor: UUID | None


AssignmentStatus = Literal["assigned", "needs_assignment", "no_patient_selected", "not_patient_related"]


class MDTCharacterRange(BaseModel):
    start: int
    end: int


class MDTAssignmentRange(MDTCharacterRange):
    status: AssignmentStatus
    patient_id: UUID | None


class MDTAssignmentRevision(BaseModel):
    result_id: UUID
    revision: int
    ranges: list[MDTAssignmentRange]


class MDTSpeakerScope(BaseModel):
    kind: Literal["receipt"]
    source_id: UUID
    receipt_id: UUID
    capture_epoch: int = Field(ge=1)


class MDTSpeakerTurn(MDTCharacterRange):
    speaker_id: str | None = Field(max_length=64)


class MDTAssignmentDetail(MDTAssignmentRevision):
    text: str
    turn_ranges: list[MDTCharacterRange]
    speaker_scope: MDTSpeakerScope | None = None
    speaker_turns: list[MDTSpeakerTurn] = Field(default_factory=list)


class MDTAssignmentSaved(MDTAssignmentRevision):
    affected_patient_ids: list[UUID]


class MDTAssignmentEdit(BaseModel):
    expected_revision: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH, strict=True)
    start: int = Field(ge=0, le=MAX_CONTROLLER_EPOCH, strict=True)
    end: int = Field(gt=0, le=MAX_CONTROLLER_EPOCH, strict=True)
    status: Literal["assigned", "needs_assignment", "not_patient_related"]
    patient_id: UUID | None = None

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_selection(self) -> MDTAssignmentEdit:
        if self.end <= self.start:
            raise ValueError("Select a nonempty range")
        if (self.status == "assigned") != (self.patient_id is not None):
            raise ValueError("An assigned range requires a patient from the agenda")
        return self

    def assignment_label(self) -> UUID | str | None:
        if self.status == "assigned":
            return self.patient_id
        if self.status == "needs_assignment":
            return None
        return self.status


router = APIRouter(
    prefix="/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results",
    dependencies=[Depends(require_api_csrf)],
)


@router.get("", response_model=MDTResultList, responses=error_responses)
def list_results(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    after: UUID | None = None,
    source_id: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=50),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    root, meeting = _meeting_scope(db, owner=context.user, transcript_id=transcript_id, lock=True)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    result = MDTTranscriptionResult
    scope = (result.transcript_id == root.id, result.meeting_id == meeting.id)
    if source_id is not None:
        scope += (result.source_id == source_id,)
    page = select(
        result.id.label("result_id"), result.source_id, result.capture_epoch,
        result.sequence_no, result.created_at.label("available_at"),
    ).where(*scope)
    if after is not None:
        cursor = db.execute(select(result.created_at, result.id).where(*scope, result.id == after)).one_or_none()
        if cursor is None:
            raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
        page = page.where(tuple_(result.created_at, result.id) > tuple_(cursor.created_at, cursor.id))
    rows = db.execute(page.order_by(result.created_at, result.id).limit(limit + 1)).mappings().all()
    return MDTResultList(
        items=[MDTResultListItem(**row) for row in rows[:limit]],
        next_cursor=rows[limit - 1]["result_id"] if len(rows) > limit else None,
    )


@router.get("/{result_id}", response_model=MDTAssignmentDetail, responses=error_responses)
def get_result(
    transcript_id: UUID,
    meeting_id: UUID,
    result_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = read_mdt_result_assignments(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id,
    )
    return MDTAssignmentDetail(**result)


@router.patch("/{result_id}/assignment", response_model=MDTAssignmentSaved, responses=error_responses)
def edit_assignment(
    transcript_id: UUID,
    meeting_id: UUID,
    result_id: UUID,
    payload: MDTAssignmentEdit,
    response: Response,
    controller_epoch: int = Header(..., alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = reassign_mdt_text_range(
            db, actor_user_id=context.user.id, transcript_id=transcript_id,
            meeting_id=meeting_id, result_id=result_id, controller_epoch=controller_epoch,
            start=payload.start, end=payload.end, new_label=payload.assignment_label(),
            expected_revision=payload.expected_revision,
        )
    except StaleAssignmentRevision as exc:
        raise AppError(409, "mdt_assignment_stale", "The speech assignment changed. Reload the text and try again") from exc
    except InvalidTextSelection as exc:
        raise AppError(422, "mdt_assignment_range_invalid", "Select a valid character range") from exc
    response_body = MDTAssignmentSaved(**result)
    db.commit()
    return response_body
