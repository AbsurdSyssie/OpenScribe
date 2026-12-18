"""Bounded JSON contracts for the host MDT room and agenda surface."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MDTMeetingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    meeting_date: date
    require_pin: bool = True
    default_template_id: UUID | None = None
    attribution_style: Literal["role", "role_name"] = "role"

    model_config = {"extra": "forbid"}


class MDTMeetingDetail(BaseModel):
    transcript_id: UUID
    meeting_id: UUID
    name: str
    meeting_date: date
    status: str
    closed_at: datetime | None = None
    retention_expires_at: datetime
    phase: Literal["preparing", "open", "recording", "paused", "review", "closed"] = "open"
    is_new_room: bool = False
    opened_at: datetime | None = None
    review_started_at: datetime | None = None
    review_focus_patient_id: UUID | None = None
    review_focus_revision: int = Field(default=0, ge=0)
    revision: int = Field(default=0, ge=0)
    retention_warning: bool = False
    guests_suspended: bool = False


class MDTMeetingCreated(MDTMeetingDetail):
    invitation_url: str
    invitation_pin: str | None = None


class MDTMeetingList(BaseModel):
    items: list[MDTMeetingDetail]


class MDTPatientCreate(BaseModel):
    patient_name: str | None = Field(default=None, max_length=255)
    hospital_id: str | None = Field(default=None, max_length=128)
    nhs_number: str | None = Field(default=None, max_length=32)
    date_of_birth: date | None = None

    model_config = {"extra": "forbid"}


class MDTPatientUpdate(BaseModel):
    patient_name: str | None = Field(default=None, max_length=255)
    hospital_id: str | None = Field(default=None, max_length=128)
    nhs_number: str | None = Field(default=None, max_length=32)
    date_of_birth: date | None = None

    model_config = {"extra": "forbid"}


class MDTIdentifierMatchWarning(BaseModel):
    agenda_entry_id: UUID
    matched_identifiers: list[Literal["hospital_id", "nhs_number"]]


class MDTPatientAgendaEntryDetail(BaseModel):
    id: UUID
    position: int
    patient_number: int
    deferred: bool = False
    has_discussion: bool = False
    patient_name: str
    patient_name_is_fallback: bool = False
    hospital_id: str | None = None
    nhs_number: str | None = None
    date_of_birth: date | None = None
    duplicate_warnings: list[MDTIdentifierMatchWarning] = Field(default_factory=list)


class MDTPatientAgendaList(BaseModel):
    agenda_revision: int = Field(ge=0)
    items: list[MDTPatientAgendaEntryDetail]


class MDTAgendaReorder(BaseModel):
    patient_ids: list[UUID] = Field(max_length=500)
    expected_revision: int = Field(ge=0, strict=True)

    model_config = {"extra": "forbid"}


class MDTPatientDeferredUpdate(BaseModel):
    deferred: bool
    expected_revision: int = Field(ge=0, strict=True)

    model_config = {"extra": "forbid"}


class MDTPatientDeferredResponse(BaseModel):
    agenda_revision: int = Field(ge=0)
    patient: MDTPatientAgendaEntryDetail
