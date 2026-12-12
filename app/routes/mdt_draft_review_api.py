"""Separate host and admitted-guest views of ready patient draft versions."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.db import get_db
from app.request_limits import MDT_DRAFT_EDIT_MAX_CHARS
from app.main import AuthenticatedContext, error_responses, limiter, require_api_csrf, require_full_context
from app.routes.mdt_access_api import GUEST_COOKIE, _browser_binding, _guest_liveness, _parse_grant
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_access import AuthorizedGuest, authorize_guest
from app.services.mdt_draft_review import (
    list_ready_mdt_patient_drafts, read_ready_mdt_patient_draft, ready_mdt_patient_clipboard,
)
from app.services.mdt_draft_edit import read_mdt_draft_for_edit, update_mdt_draft_content


class MDTDraftVersion(BaseModel):
    id: UUID
    version: int
    completed_at: datetime
    edited_at: datetime | None
    removed_participant_source: bool
    source_changed: bool | None
    source_status_unknown: bool
    patient_assignment_changed: bool
    contribution_deleted: bool = False
    recording_coverage_status_unknown: bool = True
    recording_coverage_warnings: list["MDTDraftCoverageWarning"] = Field(default_factory=list, max_length=64)
    recording_coverage_warnings_truncated: bool = False


class MDTDraftCoverageWarning(BaseModel):
    evidence_id: UUID
    source_id: UUID
    source_label: str = Field(max_length=255)
    kind: Literal["recording_gap", "source_unavailable", "capture_unconfirmed", "unconfirmed_tail", "coverage_unknown"]
    interval_start: datetime | None
    interval_end: datetime | None
    confidence: Literal["certain", "unknown"]


class MDTDraftPage(BaseModel):
    items: list[MDTDraftVersion]
    next_cursor: UUID | None


class MDTDraftSection(BaseModel):
    label: str
    text: str


class MDTDraftDetail(MDTDraftVersion):
    text: str | None
    sections: list[MDTDraftSection]


class MDTClipboard(BaseModel):
    draft_id: UUID
    patient_id: UUID
    text: str


class MDTEditableSection(BaseModel):
    section_key: str
    label: str
    section_order: int
    text: str

    model_config = {"extra": "forbid"}


class MDTEditableDraft(BaseModel):
    draft_id: UUID
    updated_at: datetime
    text: str | None
    sections: list[MDTEditableSection]

    model_config = {"extra": "forbid"}


class MDTDraftSectionEdit(BaseModel):
    section_key: str = Field(min_length=1, max_length=64)
    text: str = Field(max_length=MDT_DRAFT_EDIT_MAX_CHARS)

    model_config = {"extra": "forbid"}


class MDTDraftEditRequest(BaseModel):
    expected_updated_at: datetime
    edited_output_text: str | None = Field(default=None, max_length=MDT_DRAFT_EDIT_MAX_CHARS)
    sections: list[MDTDraftSectionEdit] | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def validate_edit_content(self):
        if (self.edited_output_text is None) == (self.sections is None):
            raise ValueError("Supply either freeform text or the saved structured sections")
        if self.sections is not None and sum(len(section.text) for section in self.sections) > MDT_DRAFT_EDIT_MAX_CHARS:
            raise ValueError("Draft sections exceed the total text limit")
        return self

    model_config = {"extra": "forbid"}


router = APIRouter(prefix="/api/v1/mdt", dependencies=[Depends(require_api_csrf)])
HOST_DRAFTS = "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/drafts"
GUEST_DRAFTS = "/access" + HOST_DRAFTS


def _authorize_review_guest(db: Session, request: Request, *, transcript_id: UUID, meeting_id: UUID) -> AuthorizedGuest:
    selector, token = _parse_grant(request.cookies.get(GUEST_COOKIE), code="mdt_guest_credential_invalid")
    guest = authorize_guest(db, transcript_id=transcript_id, meeting_id=meeting_id,
                            selector=selector, token=token, browser_binding=_browser_binding(request))
    _guest_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    return guest


@router.get(HOST_DRAFTS, response_model=MDTDraftPage, responses=error_responses)
def host_draft_versions(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, response: Response,
    after: UUID | None = None, limit: int = Query(default=25, ge=1, le=50),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    page = MDTDraftPage(**list_ready_mdt_patient_drafts(
        db, owner=context.user, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id,
        after=after, limit=limit,
    ))
    db.commit()
    return page


@router.get(HOST_DRAFTS + "/{draft_id}", response_model=MDTDraftDetail, responses=error_responses)
def host_draft_detail(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    detail = MDTDraftDetail(**read_ready_mdt_patient_draft(
        db, owner=context.user, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
    ))
    db.commit()
    return detail


@router.get(HOST_DRAFTS + "/{draft_id}/edit", response_model=MDTEditableDraft, responses=error_responses)
def host_editable_draft(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    detail = MDTEditableDraft(**read_mdt_draft_for_edit(
        db, owner=context.user, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
    ))
    db.commit()
    return detail


@router.patch(HOST_DRAFTS + "/{draft_id}/edit", response_model=MDTEditableDraft, responses=error_responses)
def update_host_editable_draft(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID,
    payload: MDTDraftEditRequest, response: Response,
    controller_epoch: int = Header(alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    result = update_mdt_draft_content(
        db, owner=context.user, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
        controller_epoch=controller_epoch, expected_updated_at=payload.expected_updated_at,
        edited_output_text=payload.edited_output_text,
        sections=[section.model_dump() for section in payload.sections] if payload.sections is not None else None,
    )
    return MDTEditableDraft(**result)


@router.get(HOST_DRAFTS + "/{draft_id}/clipboard", response_model=MDTClipboard, responses=error_responses)
def host_draft_clipboard(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    content = MDTClipboard(**ready_mdt_patient_clipboard(
        db, owner=context.user, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
    ))
    db.commit()
    return content


@router.get(GUEST_DRAFTS, response_model=MDTDraftPage, responses=error_responses)
@limiter.limit("120/minute")
def guest_draft_versions(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, request: Request, response: Response,
    after: UUID | None = None, limit: int = Query(default=25, ge=1, le=50),
    db: Session = Depends(get_db),
):
    _no_store(response)
    guest = _authorize_review_guest(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    page = MDTDraftPage(**list_ready_mdt_patient_drafts(
        db, guest=guest, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id,
        after=after, limit=limit,
    ))
    db.commit()
    return page


@router.get(GUEST_DRAFTS + "/{draft_id}", response_model=MDTDraftDetail, responses=error_responses)
@limiter.limit("120/minute")
def guest_draft_detail(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID, request: Request, response: Response,
    db: Session = Depends(get_db),
):
    _no_store(response)
    guest = _authorize_review_guest(db, request, transcript_id=transcript_id, meeting_id=meeting_id)
    detail = MDTDraftDetail(**read_ready_mdt_patient_draft(
        db, guest=guest, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
    ))
    db.commit()
    return detail
