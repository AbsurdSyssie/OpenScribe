"""Owner-only MDT template preferences and single-patient draft queueing."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import (
    AuthenticatedContext, LLM_GENERATION_BURST_RATE_LIMIT,
    LLM_GENERATION_DAILY_RATE_LIMIT, error_responses, require_api_csrf,
    require_full_context,
)
from app.routes.mdt_control_api import MAX_CONTROLLER_EPOCH, _no_store
from app.services.mdt_generation import queue_mdt_all_patient_drafts, queue_mdt_patient_draft
from app.services.mdt_ingestion import retry_mdt_transcription_job
from app.services.mdt_generation_preferences import (
    read_mdt_generation_preferences,
    set_mdt_preparation_default_template,
    set_mdt_preparation_patient_template_selection,
    set_mdt_meeting_default_template,
    set_mdt_patient_template_selection,
)
from app.services.mdt_generation_status import list_mdt_patient_generation_statuses
from app.services.mdt_generation_automation import request_mdt_generation_now
from app.services.mdt_generation_automation import incomplete_generation_switch_revision
from app.services.task_outbox import try_publish_task_dispatch_safely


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
    reason: Literal["no_source", "no_template", "transcription_incomplete"]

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


class AutomaticGenerationIntent(BaseModel):
    automatic_state: Literal["pending", "waiting", "held", "claimed", "completed", "cancelled"]
    automatic_due_at: datetime
    automatic_reason: str | None = None
    automatic_draft_id: UUID | None = None
    automatic_switch_revision: int
    retry_job_id: UUID | None = None

    model_config = {"extra": "forbid"}


class GenerateIncompleteRequest(BaseModel):
    expected_switch_revision: int = Field(ge=1, strict=True)
    confirm_incomplete: Literal[True]

    model_config = {"extra": "forbid"}


class ClosedPatientDraftRequest(BaseModel):
    """An optional explicit confirmation for incomplete closed-room generation."""

    expected_switch_revision: int | None = Field(default=None, ge=1, strict=True)
    confirm_incomplete: Literal[True] | None = None

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def require_confirmation_pair(self):
        if (self.expected_switch_revision is None) != (self.confirm_incomplete is None):
            raise ValueError("Incomplete generation requires its switch revision and explicit confirmation")
        return self


class RetryTranscriptionResponse(BaseModel):
    meeting_id: UUID
    job_id: UUID
    status: Literal["queued"]

    model_config = {"extra": "forbid"}


class GenerateNowRequest(BaseModel):
    expected_switch_revision: int = Field(ge=1, strict=True)

    model_config = {"extra": "forbid"}


class GenerateNowResponse(BaseModel):
    meeting_id: UUID
    patient_id: UUID
    state: Literal["pending", "waiting"]
    due_at: datetime
    reason: str | None = None

    model_config = {"extra": "forbid"}


class PatientDraftGenerationStatusList(BaseModel):
    meeting_id: UUID
    patient_id: UUID
    automatic_work: list[AutomaticGenerationIntent]
    items: list[PatientDraftGenerationStatus] = Field(max_length=25)
    incomplete_generation_available: bool = False
    incomplete_switch_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def match_incomplete_availability(self):
        if self.incomplete_generation_available != (self.incomplete_switch_revision is not None):
            raise ValueError("Incomplete generation availability needs its exact switch revision")
        return self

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


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/generation-preferences/preparation/default",
    response_model=GenerationPreferencesProjection, responses=error_responses,
)
def update_preparation_default_template(
    transcript_id: UUID, meeting_id: UUID, payload: MeetingDefaultTemplateUpdate,
    response: Response, context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_mdt_preparation_default_template(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, template_id=payload.template_id,
    )
    return GenerationPreferencesProjection(**result)


@router.patch(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generation-preference/preparation",
    response_model=GenerationPreferencesProjection, responses=error_responses,
)
def update_preparation_patient_template(
    transcript_id: UUID, meeting_id: UUID, patient_id: UUID,
    payload: PatientTemplateSelectionUpdate, response: Response,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    result = set_mdt_preparation_patient_template_selection(
        db, actor_user_id=context.user.id, transcript_id=transcript_id,
        meeting_id=meeting_id, patient_id=patient_id,
        selection_mode=payload.selection_mode, template_id=payload.template_id,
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
    dispatch_id = document.celery_task_id
    db.commit()
    if dispatch_id:
        try_publish_task_dispatch_safely(dispatch_id)
    return QueuedPatientDraft(
        meeting_id=meeting_id, patient_id=patient_id,
        draft_id=document.id, status="queued",
    )


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/closed-generate",
    response_model=QueuedPatientDraft,
    status_code=202,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_closed_patient_draft(
    request: Request, transcript_id: UUID, meeting_id: UUID, patient_id: UUID,
    response: Response, payload: ClosedPatientDraftRequest = Body(default_factory=ClosedPatientDraftRequest),
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    """Explicit owner-only regeneration against the current saved assignment after closure."""
    _no_store(response)
    document = queue_mdt_patient_draft(
        db, context.user, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, controller_epoch=None, request=request,
        closed_owner_followup=True,
        confirmed_incomplete=payload.confirm_incomplete is True,
        expected_switch_revision=payload.expected_switch_revision,
    )
    dispatch_id = document.celery_task_id
    db.commit()
    if dispatch_id:
        try_publish_task_dispatch_safely(dispatch_id)
    return QueuedPatientDraft(meeting_id=meeting_id, patient_id=patient_id, draft_id=document.id, status="queued")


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
    incomplete_revision = incomplete_generation_switch_revision(
        db, meeting_id=meeting_id, patient_id=patient_id,
    )
    result["incomplete_generation_available"] = incomplete_revision is not None
    result["incomplete_switch_revision"] = incomplete_revision
    db.commit()
    return PatientDraftGenerationStatusList(**result)


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generate-now",
    response_model=GenerateNowResponse, status_code=202, responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_patient_draft_now(
    request: Request, transcript_id: UUID, meeting_id: UUID, patient_id: UUID, payload: GenerateNowRequest,
    response: Response,
    controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    try:
        result = request_mdt_generation_now(
            db, actor_user_id=context.user.id, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id,
            controller_epoch=controller_epoch, expected_switch_revision=payload.expected_switch_revision,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        from app.errors import AppError
        raise AppError(409, "mdt_generation_intent_unavailable", "Automatic generation is no longer available") from exc
    return GenerateNowResponse(
        meeting_id=meeting_id, patient_id=patient_id, state=result["state"],
        due_at=result["due_at"], reason=result["reason"],
    )


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/patients/{patient_id}/generate-incomplete",
    response_model=QueuedPatientDraft, status_code=202, responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_incomplete_patient_draft(
    request: Request, transcript_id: UUID, meeting_id: UUID, patient_id: UUID,
    payload: GenerateIncompleteRequest, response: Response, controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    document = queue_mdt_patient_draft(
        db, context.user, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, controller_epoch=controller_epoch, template_id=None,
        request=request, expected_switch_revision=payload.expected_switch_revision,
        confirmed_incomplete=True,
    )
    dispatch_id = document.celery_task_id
    db.commit()
    if dispatch_id:
        try_publish_task_dispatch_safely(dispatch_id)
    return QueuedPatientDraft(meeting_id=meeting_id, patient_id=patient_id,
                              draft_id=document.id, status="queued")


@router.post(
    "/meetings/{transcript_id}/{meeting_id}/transcription-jobs/{job_id}/retry",
    response_model=RetryTranscriptionResponse, status_code=202, responses=error_responses,
)
def retry_mdt_transcription(
    transcript_id: UUID, meeting_id: UUID, job_id: UUID, response: Response,
    controller_epoch: ControllerEpoch,
    context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db),
):
    _no_store(response)
    job = retry_mdt_transcription_job(
        db, context.user, transcript_id=transcript_id, meeting_id=meeting_id,
        job_id=job_id, controller_epoch=controller_epoch,
    )
    return RetryTranscriptionResponse(meeting_id=meeting_id, job_id=job.id, status="queued")
