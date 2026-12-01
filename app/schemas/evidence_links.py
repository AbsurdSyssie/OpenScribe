"""Nonclinical configuration for experimental evidence links."""
from uuid import UUID
from typing import Literal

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


class EvidenceLinkCheckpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checkpoint: Literal["minute_1", "minute_5", "complete"]


class EvidenceReferenceDetail(BaseModel):
    code: str
    topic: str
    url: str


class EvidenceLinkConsultationDetail(BaseModel):
    enabled: bool = False
    checkpoints: dict[str, str] = Field(default_factory=dict)
    result_checkpoint: str | None = None
    outcome: Literal["matched", "no_meaningful_content", "no_matching_reference"] | None = None
    references: list[EvidenceReferenceDetail] = Field(default_factory=list)
