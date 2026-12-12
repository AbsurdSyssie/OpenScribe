"""Bounded request and allowlisted response shapes for MDT admission HTTP APIs."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class MDTInvitationCreate(BaseModel):
    expires_at: datetime | None = None

    model_config = {"extra": "forbid"}


class MDTInvitationCreated(BaseModel):
    invitation_id: UUID
    expires_at: datetime


class MDTWaitingEntryDetail(BaseModel):
    waiting_entry_id: UUID
    display_name: str = Field(max_length=120)
    created_at: datetime


class MDTWaitingEntryList(BaseModel):
    items: list[MDTWaitingEntryDetail]


class MDTParticipantStatus(BaseModel):
    waiting_entry_id: UUID
    status: Literal["waiting", "approved", "revoked", "left"]


class MDTParticipantRosterEntry(BaseModel):
    participant_id: UUID
    display_name: str = Field(min_length=1, max_length=120)
    state: Literal["waiting", "approved", "admitted", "left", "revoked", "expired"]
    created_at: datetime

    model_config = {"extra": "forbid"}


class MDTParticipantRosterPage(BaseModel):
    items: list[MDTParticipantRosterEntry]
    next_cursor: UUID | None = None

    model_config = {"extra": "forbid"}


class MDTParticipantRenameRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)

    @field_validator("display_name")
    @classmethod
    def display_name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Display name is required")
        return value

    model_config = {"extra": "forbid"}


class MDTGuestJoinRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)

    @field_validator("display_name")
    @classmethod
    def display_name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Display name is required")
        return value

    model_config = {"extra": "forbid"}


class MDTGuestWaitingStatus(BaseModel):
    status: Literal["waiting", "approved"]


class MDTGuestMeeting(BaseModel):
    meeting_id: UUID


class MDTGuestAgendaEntry(BaseModel):
    id: UUID
    position: int
    patient_name: str
    hospital_id: str | None = None
    nhs_number: str | None = None
    date_of_birth: date | None = None


class MDTGuestRoomProjection(BaseModel):
    meeting: MDTGuestMeeting
    agenda: list[MDTGuestAgendaEntry]
    room_status: Literal["open"]
    capture_state: Literal["idle", "recording", "paused", "stopped"]
    host_connected: bool
    selection_known: bool
    selected_patient_id: UUID | None

    model_config = {"extra": "forbid"}
