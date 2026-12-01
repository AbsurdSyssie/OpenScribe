from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models import TranscriptIngestionJobKind, TranscriptIngestionJobStatus, TranscriptIngestionMode, TranscriptStatus, TranscriptWorkingNoteMode

MAX_TRANSCRIPT_TURN_CHARS = 8_000_000

EMIS_WORKING_NOTE_SECTION_KEYS = (
    "problem",
    "history",
    "family_history",
    "social_history",
    "examination",
    "comment",
    "tasks",
    "investigations",
)


class TranscriptCreate(BaseModel):
    owner_user_id: UUID
    team_id: UUID
    title: str | None = Field(default=None, max_length=255)
    current_draft_text_encrypted: str | None = None
    structured_context_json: dict | None = None
    ingestion_mode: TranscriptIngestionMode = TranscriptIngestionMode.whole_file


class TranscriptStart(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    current_draft_text_encrypted: str | None = None
    structured_context_json: dict | None = None
    ingestion_mode: TranscriptIngestionMode = TranscriptIngestionMode.whole_file
    operation_id: UUID | None = None

    @model_validator(mode="after")
    def validate_empty_allocation(self) -> "TranscriptStart":
        if self.operation_id is not None and (self.current_draft_text_encrypted is not None or self.structured_context_json is not None):
            raise ValueError("Save content separately after allocating a consultation")
        return self


class TranscriptCommit(BaseModel):
    text_encrypted: str = Field(min_length=1)


class TranscriptDraftUpdate(BaseModel):
    text: str = Field(max_length=MAX_TRANSCRIPT_TURN_CHARS)
    expected_revision: int = Field(ge=0, strict=True)
    operation_id: UUID

    model_config = {"extra": "forbid"}


class TranscriptDraftAck(BaseModel):
    revision: int
    text: str
    version_id: UUID | None


class TranscriptRedactionPreview(BaseModel):
    expected_revision: int = Field(ge=0, strict=True)

    model_config = {"extra": "forbid"}


class TranscriptTurnTextUpdate(BaseModel):
    expected_version_id: UUID
    text: str = Field(max_length=MAX_TRANSCRIPT_TURN_CHARS)

    model_config = {"extra": "forbid"}


class TranscriptTurnCreate(BaseModel):
    expected_version_id: UUID
    text: str = Field(max_length=MAX_TRANSCRIPT_TURN_CHARS)
    after_turn_id: UUID | None = None

    model_config = {"extra": "forbid"}


class TranscriptTurnDelete(BaseModel):
    expected_version_id: UUID

    model_config = {"extra": "forbid"}


class TranscriptCaptureSettingsDetail(BaseModel):
    capture_settings_id: UUID
    diarisation_enabled: bool
    connection_type: Literal["batch"] = "batch"


class TranscriptUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    ingestion_mode: TranscriptIngestionMode | None = None
    structured_context_json: dict | None = None
    multiple_problems: bool | None = None
    expected_updated_at: datetime | None = None


class TranscriptListItem(BaseModel):
    id: UUID
    owner_user_id: UUID
    team_id: UUID
    title: str | None
    is_example: bool = False
    ingestion_mode: TranscriptIngestionMode
    status: TranscriptStatus
    has_transcript_content: bool = False
    has_saved_content: bool = False
    working_note_mode: TranscriptWorkingNoteMode | None = None
    has_working_note: bool = False
    latest_successful_ingestion_completed_at: datetime | None = None
    retention_days_applied: int
    retention_expires_at: datetime
    created_at: datetime
    first_content_at: datetime | None = None

    model_config = {"from_attributes": True}


class TranscriptListPage(BaseModel):
    items: list[TranscriptListItem]
    next_cursor: str | None = None
    has_more: bool = False


class TranscriptTurnView(BaseModel):
    id: UUID
    scope_id: UUID
    speaker_id: str | None = None
    speaker_label: str
    speaker_text_prefix: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    text: str
    edited: bool = False
    source_warning: bool = False
    start_index: int
    end_index: int


class TranscriptDetail(TranscriptListItem):
    multiple_problems: bool = False
    current_draft_text: str | None = None
    source_revision: int = 0
    source_version_id: UUID | None = None
    structured_revision_id: UUID | None = None
    structured_turns: list[TranscriptTurnView] | None = None
    structured_editable: bool = False
    structured_context_json: dict | None = None
    next_live_chunk_sequence_no_upload: int | None = None
    latest_ingestion_job_status: TranscriptIngestionJobStatus | None = None
    latest_ingestion_error_code: str | None = None
    latest_ingestion_error_message: str | None = None
    latest_ingestion_automatic_retry_count: int = 0
    latest_ingestion_next_retry_at: datetime | None = None
    latest_ingestion_retry_available: bool = False
    latest_ingestion_retry_expired: bool = False
    latest_ingestion_retry_job_id: UUID | None = None
    latest_ingestion_retry_automatic_count: int | None = None
    latest_ingestion_retry_next_at: datetime | None = None


class StructuredWorkingNotePayload(BaseModel):
    profile: str = "emis"
    sections: dict[str, list[str] | str] = Field(default_factory=dict)

    @field_validator("profile")
    @classmethod
    def validate_profile(cls, value: str) -> str:
        if value != "emis":
            raise ValueError("Structured working note profile must be emis")
        return value


class WorkingNoteUpdate(BaseModel):
    mode: TranscriptWorkingNoteMode
    expected_updated_at: datetime | None = None
    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    operation_id: UUID | None = None
    freeform_text: str | None = Field(default=None, max_length=20000)
    structured_note: StructuredWorkingNotePayload | None = None

    @model_validator(mode="after")
    def validate_matching_content(self) -> "WorkingNoteUpdate":
        if (self.expected_revision is None) != (self.operation_id is None):
            raise ValueError("expected_revision and operation_id must be provided together")
        if self.mode is TranscriptWorkingNoteMode.freeform:
            if self.structured_note is not None:
                raise ValueError("Freeform working note cannot include structured content")
            if self.freeform_text is None or not self.freeform_text.strip():
                raise ValueError("Freeform working note text is required")
        if self.mode is TranscriptWorkingNoteMode.structured:
            if self.freeform_text is not None:
                raise ValueError("Structured working note cannot include freeform text")
            if self.structured_note is None:
                raise ValueError("Structured working note content is required")
        return self


class WorkingNoteClear(BaseModel):
    expected_updated_at: datetime | None = None
    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    operation_id: UUID | None = None

    @model_validator(mode="after")
    def validate_revision_operation_pair(self) -> "WorkingNoteClear":
        if (self.expected_revision is None) != (self.operation_id is None):
            raise ValueError("expected_revision and operation_id must be provided together")
        return self


class WorkingNoteDetail(BaseModel):
    transcript_id: UUID
    revision: int = Field(ge=0)
    mode: TranscriptWorkingNoteMode | None = None
    freeform_text: str = ""
    structured_note: dict | None = None
    updated_at: datetime | None = None


class TranscriptPiiEntitySummary(BaseModel):
    id: UUID | None = None
    entity_type: str
    placeholder: str
    occurrence_count: int
    source: str = "detected"
    has_value: bool = True
    dismissed: bool = False
    start_index: int | None = None
    end_index: int | None = None


class TranscriptPiiEntityDetail(TranscriptPiiEntitySummary):
    value: str


class RedactedTranscriptCopyResponse(BaseModel):
    text: str


class DetectedPiiDismissalResponse(BaseModel):
    entity_id: UUID
    dismissed: bool


class TranscriptManualPiiEntityCreate(BaseModel):
    entity_type: str = Field(default="PII", min_length=1, max_length=255)
    value: str = Field(min_length=1, max_length=4096)
    occurrence_count: int = Field(default=1, ge=1, le=999)


class TranscriptIngestionJobDetail(BaseModel):
    id: UUID
    transcript_id: UUID
    job_kind: TranscriptIngestionJobKind
    chunk_sequence_no: int | None
    source_filename: str
    status: TranscriptIngestionJobStatus
    active_attempt_number: int
    automatic_retry_count: int
    next_retry_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TranscriptIngestionAccepted(BaseModel):
    transcript: TranscriptDetail
    job: TranscriptIngestionJobDetail
