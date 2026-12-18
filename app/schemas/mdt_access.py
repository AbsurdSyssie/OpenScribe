"""Bounded request and allowlisted response shapes for MDT admission HTTP APIs."""
from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class MDTInvitationCreate(BaseModel):
    expires_at: datetime | None = None
    require_pin: bool = True

    model_config = {"extra": "forbid"}


class MDTInvitationCreated(BaseModel):
    invitation_id: UUID
    expires_at: datetime
    invitation_url: str
    pin: str | None = Field(default=None, pattern=r"^[0-9]{6}$")

    model_config = {"extra": "forbid"}


class MDTWaitingEntryDetail(BaseModel):
    waiting_entry_id: UUID
    display_name: str = Field(max_length=256)
    role_id: UUID | None = None
    role: str | None = None
    optional_name: str | None = None
    created_at: datetime


class MDTWaitingEntryList(BaseModel):
    items: list[MDTWaitingEntryDetail]


class MDTParticipantStatus(BaseModel):
    waiting_entry_id: UUID
    status: Literal["waiting", "approved", "revoked", "left"]


class MDTParticipantRosterEntry(BaseModel):
    participant_id: UUID
    display_name: str = Field(min_length=1, max_length=256)
    state: Literal["waiting", "approved", "admitted", "left", "revoked", "expired"]
    created_at: datetime
    role_id: UUID | None = None
    role: str | None = None
    optional_name: str | None = None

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
    role_id: UUID | None = None
    display_name: str | None = Field(default=None, max_length=120)
    pin: str | None = Field(default=None, pattern=r"^[0-9]{6}$")

    @field_validator("display_name")
    @classmethod
    def display_name_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value.strip() if value is not None else None

    model_config = {"extra": "forbid"}


class MDTGuestWaitingStatus(BaseModel):
    status: Literal["waiting", "approved", "waiting_for_host"]


class MDTGuestPrejoinRequest(BaseModel):
    pin: str | None = Field(default=None, pattern=r"^[0-9]{6}$")

    model_config = {"extra": "forbid"}


class MDTGuestRoleOption(BaseModel):
    id: UUID
    label: str = Field(min_length=1, max_length=120)

    model_config = {"extra": "forbid"}


class MDTGuestPrejoinResponse(BaseModel):
    status: Literal["ready", "waiting_for_host"]
    meeting_id: UUID | None = None
    meeting_name: str | None = Field(default=None, max_length=120)
    meeting_date: date | None = None
    roles: list[MDTGuestRoleOption] = Field(default_factory=list)

    model_config = {"extra": "forbid"}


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
    phase: Literal["preparing", "open", "recording", "paused", "review", "closed"]
    capture_state: Literal["idle", "recording", "paused", "stopped"]
    host_connected: bool
    selection_known: bool
    selected_patient_id: UUID | None
    review_focus_patient_id: UUID | None = None
    review_focus_revision: int = Field(default=0, ge=0)

    model_config = {"extra": "forbid"}
