"""Owner-only MDT template preferences and single-patient draft queueing."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import (
    AuthenticatedContext, LLM_GENERATION_BURST_RATE_LIMIT,
    LLM_GENERATION_DAILY_RATE_LIMIT, error_responses, require_api_csrf,
    require_full_context,
)
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_generation import queue_mdt_all_patient_drafts, queue_mdt_patient_draft
from app.services.mdt_generation_preferences import (
    read_mdt_generation_preferences,
    set_mdt_meeting_default_template,
    set_mdt_patient_template_selection,
)
from app.services.mdt_generation_status import list_mdt_patient_generation_statuses


class PatientTemplatePreference(BaseModel):
    patient_id: UUID
    selection_mode: Literal["inherit", "selected"]
    template_id: UUID | None
    effective_template_id: UUID | None

    model_config = {"extra": "forbid"}


class GenerationPreferencesProjection(BaseModel):
    meeting_id: UUID
    default_template_id: UUID | None
    patients: list[PatientTemplatePreference]

    model_config = {"extra": "forbid"}


class MeetingDefaultTemplateUpdate(BaseModel):
    # Required nullable field: null explicitly clears the meeting default.
    template_id: UUID | None

    model_config = {"extra": "forbid"}


class PatientTemplateSelectionUpdate(BaseModel):
    selection_mode: Literal["inherit", "selected"]
    template_id: UUID | None

    model_config = {"extra": "forbid"}


class GeneratePatientDraftRequest(BaseModel):
    """The public route intentionally accepts no template or scope fields."""

    model_config = {"extra": "forbid"}


class GeneratedAllPatientItem(BaseModel):
    patient_id: UUID
    draft_id: UUID
    status: Literal["queued"]

    model_config = {"extra": "forbid"}


class SkippedGenerateAllPatientItem(BaseModel):
    patient_id: UUID
    reason: Literal["no_source", "no_template"]

    model_config = {"extra": "forbid"}


class GenerateAllPatientsResponse(BaseModel):
    meeting_id: UUID
    queued: list[GeneratedAllPatientItem]
    skipped: list[SkippedGenerateAllPatientItem]

    model_config = {"extra": "forbid"}


class QueuedPatientDraft(BaseModel):
    meeting_id: UUID
    patient_id: UUID
    draft_id: UUID
    status: Literal["queued"]

    model_config = {"extra": "forbid"}


class PatientDraftGenerationStatus(BaseModel):
    draft_id: UUID
    status: Literal["queued", "processing", "ready", "failed"]
    created_at: datetime
    failure_category: Literal["configuration", "temporary", "input_or_validation", "unknown"] | None = None

    model_config = {"extra": "forbid"}


class PatientDraftGenerationStatusList(BaseModel):
    meeting_id: UUID
    patient_id: UUID
    items: list[PatientDraftGenerationStatus] = Field(max_length=25)

    model_config = {"extra": "forbid"}


ControllerEpoch = Annotated[
    int, Header(alias="X-MDT-Controller-Epoch", ge=1, le=MAX_CONTROLLER_EPOCH),
]

router = APIRouter(
    prefix="/api/v1/mdt",
    dependencies=[Depends(require_api_csrf)],
)


@router.get(
    "/meetings/{transcript_id}/{meeting_id}/generation-preferences",
    response_model=GenerationPreferencesProjection,
    responses=error_responses,
)
def get_generation_preferences(
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = read_mdt_generation_preferences(
        db, actor_user_id=context.user.id,
        transcript_id=transcript_id, meeting_id=meeting_id,
    )
    return GenerationPreferencesProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/generation-preferences",
    response_model=GenerationPreferencesProjection,
    responses=error_responses,
)
def update_meeting_default_template(
    transcript_id: UUID,
    meeting_id: UUID,
    payload: MeetingDefaultTemplateUpdate,
    response: Response,
    controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_mdt_meeting_default_template(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch,
        template_id=payload.template_id,
    )
    return GenerationPreferencesProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generation-preference",
    response_model=GenerationPreferencesProjection,
    responses=error_responses,
)
def update_patient_template_selection(
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
    payload: PatientTemplateSelectionUpdate,
    response: Response,
    controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_mdt_patient_template_selection(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id,
        controller_epoch=controller_epoch, selection_mode=payload.selection_mode,
        template_id=payload.template_id,
    )
    return GenerationPreferencesProjection(**result)


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generate",
    response_model=QueuedPatientDraft,
    status_code=202,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_patient_draft(
    request: Request,
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
    response: Response,
    controller_epoch: ControllerEpoch,
    payload: GeneratePatientDraftRequest = Body(default_factory=GeneratePatientDraftRequest),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    # Set headers directly as well as through the response model. The response
    # contains no patient text, template prompt or provider configuration.
    _no_store(response)
    document = queue_mdt_patient_draft(
        db, context.user, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, controller_epoch=controller_epoch,
        template_id=None, request=request,
    )
    return QueuedPatientDraft(
        meeting_id=meeting_id, patient_id=patient_id,
        draft_id=document.id, status="queued",
    )


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/generate-all",
    response_model=GenerateAllPatientsResponse,
    status_code=202,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_all_patient_drafts(
    request: Request,
    transcript_id: UUID,
    meeting_id: UUID,
    response: Response,
    controller_epoch: ControllerEpoch,
    payload: GeneratePatientDraftRequest = Body(default_factory=GeneratePatientDraftRequest),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = queue_mdt_all_patient_drafts(
        db, context.user, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch,
        request=request,
    )
    return GenerateAllPatientsResponse(**result)


@router.get(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generations",
    response_model=PatientDraftGenerationStatusList,
    responses=error_responses,
)
def list_patient_draft_generation_statuses(
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = list_mdt_patient_generation_statuses(
        db, owner=context.user, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id,
    )
    db.commit()
    return PatientDraftGenerationStatusList(**result)
