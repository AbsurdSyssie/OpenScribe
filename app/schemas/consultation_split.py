"""Safe owner-facing consultation split analysis responses."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from .templates import GeneratedDocumentDetail, GenerationFailurePresentation


ConsultationSplitPublicStatus = Literal[
    "queued",
    "processing",
    "ready",
    "not_required",
    "failed",
    "stale",
    "incomplete",
]


class ConsultationSplitTopicDetail(BaseModel):
    """The only proposal fields safe for the owner API."""

    model_config = ConfigDict(extra="forbid")

    topic_uuid: UUID
    title: str = Field(min_length=1, max_length=255)
    is_primary: bool
    disposition: Literal["separate_note", "include_in_primary", "exclude_from_notes"]
    template_id: UUID | None = None


class ConsultationSplitAnalysisDetail(BaseModel):
    """Content-safe analysis lifecycle state."""

    model_config = ConfigDict(extra="forbid")

    analysis_id: UUID | None = None
    status: ConsultationSplitPublicStatus
    error_code: str | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None
    failure_presentation: GenerationFailurePresentation | None = None
    active_retry_presentation: GenerationFailurePresentation | None = None
    active_since: datetime | None = None
    manual_review_requested: bool = False
    topics: list[ConsultationSplitTopicDetail] = Field(default_factory=list, max_length=6)


class ConsultationSplitIntentStartRequest(BaseModel):
    """One owner Generate intent, keyed for safe replay."""

    model_config = ConfigDict(extra="forbid")

    client_idempotency_key: UUID
    selected_template_id: UUID
    manual_review_requested: StrictBool = False
    retry_failed_analysis: StrictBool = False
    expected_source_revision: int | None = Field(default=None, ge=0)


class ConsultationSplitIntentStartResponse(BaseModel):
    """Safe result of starting or replaying one split Generate intent."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID | None = None
    intent_status: Literal["analysis_pending", "bypassed", "confirmed", "failed"] | None = None
    intent_error_code: str | None = None
    idempotency_replayed: bool
    manual_review_requested: bool = False
    analysis: ConsultationSplitAnalysisDetail


class ConsultationSplitIntentWorkspaceDetail(BaseModel):
    """Owner-safe active intent metadata used to restore split review."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID
    analysis_id: UUID
    status: Literal["analysis_pending", "failed"]
    manual_review_requested: bool = False
    error_code: str | None = None


class ConsultationSplitIntentContinueAsOneNoteResponse(BaseModel):
    """Safe replay-aware result of consuming one saved split intent."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID
    idempotency_replayed: bool
    document: GeneratedDocumentDetail | None = None
    consumed_document_deleted: bool


class ConsultationSplitBatchRegenerateRequest(BaseModel):
    """Durable replay key for a fresh generation from a confirmed batch."""

    model_config = ConfigDict(extra="forbid")

    client_idempotency_key: UUID


class ConsultationSplitBatchRegenerateResponse(BaseModel):
    """Content-safe result of queuing a regenerated split batch."""

    model_config = ConfigDict(extra="forbid")

    batch_id: UUID
    execution_id: UUID
    idempotency_replayed: bool


ConsultationSplitDraftPublicStatus = Literal["active", "stale", "confirmed", "bypassed"]
ConsultationSplitDraftDisposition = Literal[
    "separate_note",
    "include_in_primary",
    "exclude_from_notes",
]


class ConsultationSplitDraftTopicDetail(BaseModel):
    """Owner-only editable draft topic; titles are decrypted only for this response."""

    model_config = ConfigDict(extra="forbid")

    topic_uuid: UUID
    title: str = Field(min_length=1, max_length=255)
    order: int = Field(ge=0, le=5)
    is_primary: bool
    disposition: ConsultationSplitDraftDisposition
    template_id: UUID | None = None
    template_version_id: UUID | None = None


class ConsultationSplitDraftDetail(BaseModel):
    """The safe review-draft projection; no source or provider metadata."""

    model_config = ConfigDict(extra="forbid")

    draft_id: UUID
    analysis_id: UUID
    status: ConsultationSplitDraftPublicStatus
    created_at: datetime
    updated_at: datetime
    topics: list[ConsultationSplitDraftTopicDetail] = Field(default_factory=list, max_length=6)


class ConsultationSplitDraftTopicReplace(BaseModel):
    """One complete replacement topic; omitted UUID creates a clinician topic."""

    model_config = ConfigDict(extra="forbid")

    topic_uuid: UUID | None = None
    title: str = Field(min_length=1, max_length=255)
    is_primary: bool
    disposition: ConsultationSplitDraftDisposition
    template_id: UUID | None = None


class ConsultationSplitDraftReplace(BaseModel):
    """Optimistic, full-list review-draft replacement request."""

    model_config = ConfigDict(extra="forbid")

    expected_updated_at: datetime
    topics: list[ConsultationSplitDraftTopicReplace] = Field(default_factory=list, max_length=6)


class ConsultationSplitDraftConfirmRequest(BaseModel):
    """Idempotently bind one browser-owned intent to the current draft."""

    model_config = ConfigDict(extra="forbid")

    intent_id: UUID
    expected_updated_at: datetime


class ConsultationSplitDraftConfirmResponse(BaseModel):
    """Content-safe acknowledgement of immutable split-batch persistence."""

    model_config = ConfigDict(extra="forbid")

    batch_id: UUID
    status: Literal["generation_queued"]
    separate_note_count: int = Field(ge=2, le=6)
    topic_count: int = Field(ge=2, le=6)
    created_at: datetime
    updated_at: datetime
    idempotency_replayed: bool


class ConsultationProblemPlanTile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uuid: UUID
    is_primary: StrictBool
    template_id: UUID | None = None
    template_version_id: UUID | None = None


class ConsultationProblemPlanProblem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uuid: UUID
    title: str = Field(min_length=1, max_length=255)
    origin: Literal["manual", "suggested"]
    ignored: StrictBool
    group_id: UUID | None = None
    restore_group_id: UUID | None = None

    @field_validator("title")
    @classmethod
    def reject_blank_title(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Problem title must not be blank")
        return value


class ConsultationProblemPlanProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_id: UUID | None = None
    revision: int = Field(ge=0)
    manual_override: StrictBool
    tiles: list[ConsultationProblemPlanTile] = Field(default_factory=list, max_length=6)
    problems: list[ConsultationProblemPlanProblem] = Field(default_factory=list, max_length=6)
    suggestion: "ConsultationProblemPlanSuggestion | None" = None


class ConsultationProblemPlanSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent_id: UUID
    analysis_id: UUID
    status: Literal["queued", "processing", "ready", "failed"]
    error_code: str | None = Field(default=None, max_length=128)


class ConsultationProblemPlanReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    operation_id: UUID
    tiles: list[ConsultationProblemPlanTile] = Field(max_length=6)
    problems: list[ConsultationProblemPlanProblem] = Field(max_length=6)


class ConsultationProblemSuggestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_idempotency_key: UUID
    expected_revision: int = Field(ge=0)
    selected_template_id: UUID
    retry_failed_analysis: StrictBool = False
    expected_source_revision: int | None = Field(default=None, ge=0)


class ConsultationProblemPlanCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_idempotency_key: UUID
    expected_revision: int = Field(ge=0)
    expected_source_revision: int | None = Field(default=None, ge=0)


class ConsultationProblemPlanCreateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID
    status: Literal["generation_queued"]
    separate_note_count: int = Field(ge=1, le=6)
    topic_count: int = Field(ge=1, le=6)
    created_at: datetime
    updated_at: datetime
    idempotency_replayed: bool


class ConsultationSplitKeepAvailableResponse(BaseModel):
    """Content-safe acknowledgement of a clinician's partial acceptance."""

    model_config = ConfigDict(extra="forbid")

    batch_id: UUID
    status: Literal["completed_partial"]
    document_ids: list[UUID] = Field(default_factory=list, max_length=6)


class ConsultationSplitRetryMissingResponse(BaseModel):
    """Safe acknowledgement of one targeted recovery execution."""

    model_config = ConfigDict(extra="forbid")

    batch_id: UUID
    execution_id: UUID
    idempotency_replayed: bool


class ConsultationSplitBatchDetail(BaseModel):
    """Owner-safe batch state with frozen tile labels; never includes note output."""
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID
    status: Literal["generation_queued", "generating", "verifying", "ready", "partially_ready", "completed_partial", "failed"]
    failed_topic_count: int = Field(ge=0, le=6)
    validated_topic_count: int = Field(ge=0, le=6)
    primary_failed: bool
    can_retry_missing: bool
    can_keep_available: bool
    active_execution_id: UUID | None = None
    active_since: datetime | None = None
    # Frozen labels and UUIDs from this submitted batch, independent of the
    # editable living plan that may have changed while work was in flight.
    submitted_tiles: list["ConsultationSplitSubmittedTile"] = Field(default_factory=list, max_length=6)
    # This is metadata only.  It lets the workspace select a useful note after
    # a completed partial decision without exposing any topic or provider data.
    preferred_document_id: UUID | None = None
    # Metadata-only mapping associates materialized notes with immutable split
    # topics without relying on clinician-editable document titles.
    materialized_document_ids_by_topic_uuid: dict[UUID, UUID] = Field(default_factory=dict, max_length=6)
    # A ready outcome whose materialized child is absent is the durable signal
    # that the owner independently deleted that note. Topic UUIDs let the
    # browser omit only those slots without exposing titles or output.
    deleted_topic_uuids: list[UUID] = Field(default_factory=list, max_length=6)
    verification_status: Literal["pending", "verifying", "verified", "unchecked"] = "pending"
    verification_correction_count: int | None = Field(default=None, ge=0)
    failure_presentation: GenerationFailurePresentation | None = None
    active_retry_presentation: GenerationFailurePresentation | None = None
    checker_unavailable: bool = False
    checker_failure_presentation: GenerationFailurePresentation | None = None


class ConsultationSplitSubmittedTile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic_uuid: UUID
    title: str = Field(min_length=1, max_length=255)
    order: int = Field(ge=0, le=5)
    is_primary: StrictBool
