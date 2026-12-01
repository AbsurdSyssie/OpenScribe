"""Nonclinical configuration for experimental evidence links."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EvidenceLinkPolicyUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")
    team_id: UUID
    enabled: bool
    llm_config_id: UUID | None = None
    model_name: str | None = Field(default=None, min_length=1, max_length=255)


class EvidenceLinkPolicyDetail(EvidenceLinkPolicyUpsert):
    provider_available: bool = False
    release_enabled: bool = False


class EvidenceLinkCapability(BaseModel):
    enabled: bool = False
