"""Bounded request and response shapes for MDT role settings."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class MDTTeamRoleLibrary(BaseModel):
    labels: list[str] = Field(min_length=1, max_length=32)
    revision: int = Field(ge=0)

    model_config = {"extra": "forbid"}


class MDTTeamRoleLibraryUpdate(BaseModel):
    labels: list[str] = Field(min_length=1, max_length=32)
    expected_revision: int = Field(ge=0, strict=True)

    model_config = {"extra": "forbid"}


class MDTMeetingRoleCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)

    @field_validator("label")
    @classmethod
    def label_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Role label is required")
        return value.strip()

    model_config = {"extra": "forbid"}


class MDTMeetingRoleProjection(BaseModel):
    id: UUID
    label: str = Field(min_length=1, max_length=80)
    enabled: bool

    model_config = {"extra": "forbid"}


class MDTMeetingRolesProjection(BaseModel):
    attribution_style: Literal["role", "role_name"]
    roles: list[MDTMeetingRoleProjection]

    model_config = {"extra": "forbid"}


class MDTMeetingRoleEnabledUpdate(BaseModel):
    enabled: bool

    model_config = {"extra": "forbid"}


class MDTAttributionStyleUpdate(BaseModel):
    attribution_style: Literal["role", "role_name"]

    model_config = {"extra": "forbid"}


class MDTLocalAttendeeCreate(BaseModel):
    role_id: UUID
    name: str | None = Field(default=None, max_length=120)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            return None
        return value.strip() if value is not None else None

    model_config = {"extra": "forbid"}


class MDTLocalAttendeeProjection(BaseModel):
    id: UUID
    role_id: UUID
    role: str = Field(min_length=1, max_length=80)
    name: str | None = Field(default=None, max_length=120)

    model_config = {"extra": "forbid"}


class MDTLocalAttendeeList(BaseModel):
    items: list[MDTLocalAttendeeProjection]

    model_config = {"extra": "forbid"}
