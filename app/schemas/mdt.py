"""Bounded JSON contracts for the host MDT room and agenda surface."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class MDTMeetingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    meeting_date: date

    model_config = {"extra": "forbid"}


class MDTMeetingDetail(BaseModel):
    transcript_id: UUID
    meeting_id: UUID
    name: str
    meeting_date: date
    status: str
    closed_at: datetime | None = None
    retention_expires_at: datetime


class MDTMeetingList(BaseModel):
    items: list[MDTMeetingDetail]


class MDTPatientCreate(BaseModel):
    patient_name: str = Field(min_length=1, max_length=255)
    hospital_id: str | None = Field(default=None, max_length=128)
    nhs_number: str | None = Field(default=None, max_length=32)
    date_of_birth: date | None = None

    @field_validator("patient_name")
    @classmethod
    def patient_name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Patient name is required")
        return value

    model_config = {"extra": "forbid"}


class MDTPatientUpdate(BaseModel):
    patient_name: str | None = Field(default=None, min_length=1, max_length=255)
    hospital_id: str | None = Field(default=None, max_length=128)
    nhs_number: str | None = Field(default=None, max_length=32)
    date_of_birth: date | None = None

    @field_validator("patient_name")
    @classmethod
    def patient_name_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Patient name is required")
        return value

    model_config = {"extra": "forbid"}


class MDTIdentifierMatchWarning(BaseModel):
    agenda_entry_id: UUID
    matched_identifiers: list[Literal["hospital_id", "nhs_number"]]


class MDTPatientAgendaEntryDetail(BaseModel):
    id: UUID
    position: int
    patient_name: str
    hospital_id: str | None = None
    nhs_number: str | None = None
    date_of_birth: date | None = None
    duplicate_warnings: list[MDTIdentifierMatchWarning] = Field(default_factory=list)


class MDTPatientAgendaList(BaseModel):
    items: list[MDTPatientAgendaEntryDetail]
