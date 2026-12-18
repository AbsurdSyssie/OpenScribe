import enum
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import BigInteger, Boolean, Date, JSON, CheckConstraint, DateTime, Enum, Float, ForeignKey, ForeignKeyConstraint, Index, Integer, LargeBinary, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .quota_policy import (
    DEFAULT_DAILY_AUDIO_SECONDS_LIMIT,
    DEFAULT_DAILY_TOKEN_LIMIT,
    DEFAULT_MONTHLY_AUDIO_SECONDS_LIMIT,
    DEFAULT_MONTHLY_TOKEN_LIMIT,
    MAX_DAILY_AUDIO_SECONDS,
    MAX_DAILY_TOKENS,
    MAX_MONTHLY_AUDIO_SECONDS,
    MAX_MONTHLY_TOKENS,
)


class TeamRole(str, enum.Enum):
    leader = "leader"
    user = "user"


class TeamStatus(str, enum.Enum):
    active = "active"
    suspended = "suspended"


class UserStatus(str, enum.Enum):
    active = "active"
    suspended = "suspended"
    locked = "locked"
    disabled = "disabled"


class UserOnboardingState(str, enum.Enum):
    pending_password_change = "pending_password_change"
    pending_totp_enrollment = "pending_totp_enrollment"
    pending_recovery_codes = "pending_recovery_codes"
    complete = "complete"


class TranscriptStatus(str, enum.Enum):
    recording = "recording"
    transcribing = "transcribing"
    ready = "ready"
    failed = "failed"


class TranscriptIngestionMode(str, enum.Enum):
    whole_file = "whole_file"
    live_chunked = "live_chunked"


class TranscriptWorkingNoteMode(str, enum.Enum):
    freeform = "freeform"
    structured = "structured"


class TranscriptIngestionJobKind(str, enum.Enum):
    live_chunk = "live_chunk"
    audio_file = "audio_file"


class TranscriptIngestionJobStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    completed = "completed"
    applied = "applied"
    failed = "failed"


class TranscriptStreamStatus(str, enum.Enum):
    active = "active"
    finalizing = "finalizing"
    completed = "completed"
    failed = "failed"
    recovering = "recovering"
    discarded = "discarded"


class TranscriptStreamWindowStatus(str, enum.Enum):
    active = "active"
    committed = "committed"
    failed = "failed"
    recovering = "recovering"
    discarded = "discarded"


class TranscriptStreamDeliveryStatus(str, enum.Enum):
    authorized = "authorized"
    sent = "sent"
    ambiguous = "ambiguous"


class AccountRequestStatus(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    reviewed = "reviewed"
    withdrawn = "withdrawn"


class SessionAuthLevel(str, enum.Enum):
    onboarding = "onboarding"
    pending_mfa = "pending_mfa"
    full = "full"


class SessionStatus(str, enum.Enum):
    active = "active"
    revoked = "revoked"
    expired = "expired"


class LegalDocumentKind(str, enum.Enum):
    privacy = "privacy"
    cookie_storage = "cookie_storage"
    terms = "terms"
    accessibility = "accessibility"


class LegalDocumentVersionState(str, enum.Enum):
    draft = "draft"
    published = "published"
    superseded = "superseded"


class SecurityAuditHoldReason(str, enum.Enum):
    incident = "incident"
    contractual_investigation = "contractual_investigation"
    legal_hold = "legal_hold"
    legal_duty = "legal_duty"
    dispute = "dispute"


class MfaMethodType(str, enum.Enum):
    totp = "totp"


class SttAuthMode(str, enum.Enum):
    bearer = "bearer"
    none = "none"


class SttAdapterKind(str, enum.Enum):
    generic_rest = "generic_rest"
    openai_cloud = "openai_cloud"
    openai_compatible_rest = "openai_compatible_rest"
    elevenlabs_speech_to_text = "elevenlabs_speech_to_text"


class SttProviderPreset(str, enum.Enum):
    openai = "openai"
    deepgram = "deepgram"
    elevenlabs = "elevenlabs"
    custom_openai_compatible = "custom_openai_compatible"
    custom_rest_openapi = "custom_rest_openapi"


class SttConfigSetupStatus(str, enum.Enum):
    pending_model_selection = "pending_model_selection"
    ready = "ready"


class ProviderCredentialStatus(str, enum.Enum):
    unknown = "unknown"
    pending_inspection = "pending_inspection"
    verified = "verified"
    partial = "partial"
    degraded = "degraded"
    invalid = "invalid"


class ProviderSecretCleanupKind(str, enum.Enum):
    stt = "stt"
    llm = "llm"
    deidentification = "deidentification"


class SttSelectionPurpose(str, enum.Enum):
    conversation = "conversation"
    post_consultation_dictation = "post_consultation_dictation"


class LlmAuthMode(str, enum.Enum):
    none = "none"
    bearer = "bearer"
    google_adc = "google_adc"
    google_service_account = "google_service_account"


class LlmAdapterKind(str, enum.Enum):
    # Historical name: used for OpenAI-compatible chat protocol adapters,
    # including OpenAI, OpenRouter, xAI, Groq, Mistral, DeepSeek, Together AI,
    # and custom OpenAI-compatible endpoints.
    openai_chat = "openai_chat"
    bedrock_chat = "bedrock_chat"
    ollama_chat = "ollama_chat"
    gemini_enterprise = "gemini_enterprise"


class LlmProviderPreset(str, enum.Enum):
    openai = "openai"
    openrouter = "openrouter"
    xai = "xai"
    groq = "groq"
    mistral = "mistral"
    deepseek = "deepseek"
    together = "together"
    ollama = "ollama"
    bedrock_http_gateway = "bedrock_http_gateway"
    custom_openai_compatible = "custom_openai_compatible"
    gemini_enterprise = "gemini_enterprise"


class LlmConfigSetupStatus(str, enum.Enum):
    pending_model_selection = "pending_model_selection"
    ready = "ready"


class DeidentificationAuthMode(str, enum.Enum):
    none = "none"
    bearer = "bearer"


class DeidentificationAdapterKind(str, enum.Enum):
    native_presidio = "native_presidio"
    generic_rest = "generic_rest"


class TemplateScope(str, enum.Enum):
    team = "team"
    user = "user"


class TemplateMode(str, enum.Enum):
    freeform = "freeform"
    structured = "structured"


class RedactionRunStatus(str, enum.Enum):
    succeeded = "succeeded"
    failed = "failed"


class GeneratedDocumentGeneratorType(str, enum.Enum):
    template = "template"
    followup = "followup"
    quick_action = "quick_action"


class GeneratedDocumentStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    ready = "ready"
    failed = "failed"


class TemplateSuggestionStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class HallucinationCheckStatus(str, enum.Enum):
    not_applicable = "not_applicable"
    skipped_not_configured = "skipped_not_configured"
    skipped_config_invalid = "skipped_config_invalid"
    skipped_quota = "skipped_quota"
    failed_provider = "failed_provider"
    failed_invalid_response = "failed_invalid_response"
    checked_unchanged = "checked_unchanged"
    checked_corrected = "checked_corrected"


class ConsultationSplitAnalysisStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    ready = "ready"
    not_required = "not_required"
    failed = "failed"
    stale = "stale"


class ConsultationSplitIntentStatus(str, enum.Enum):
    analysis_pending = "analysis_pending"
    # This is a logical terminal state for a one-note decision. It does not
    # report ordinary generation/provider success.
    bypassed = "bypassed"
    # Confirmation creates the immutable, provider-free split batch.  It is
    # distinct from generation completion, which is a later workflow stage.
    confirmed = "confirmed"
    # Server-owned continuation reached a safe terminal failure before either
    # one-note consumption or clinician confirmation.
    failed = "failed"


class ConsultationSplitDraftStatus(str, enum.Enum):
    active = "active"
    stale = "stale"
    confirmed = "confirmed"
    bypassed = "bypassed"


class ConsultationSplitTopicDisposition(str, enum.Enum):
    separate_note = "separate_note"
    include_in_primary = "include_in_primary"
    exclude_from_notes = "exclude_from_notes"


class ConsultationSplitBatchStatus(str, enum.Enum):
    generation_queued = "generation_queued"
    generating = "generating"
    verifying = "verifying"
    ready = "ready"
    partially_ready = "partially_ready"
    completed_partial = "completed_partial"
    failed = "failed"


class ConsultationSplitVerificationStatus(str, enum.Enum):
    pending = "pending"
    verifying = "verifying"
    verified = "verified"
    unchecked = "unchecked"


class ConsultationSplitTopicOutcomeStatus(str, enum.Enum):
    pending = "pending"
    ready = "ready"
    # `ready` was used by the initial all-or-nothing implementation.  New
    # provider output is only *validated* until the whole batch is
    # materialized (or the clinician keeps the available subset).
    validated = "validated"
    failed = "failed"


class ConsultationSplitExecutionKind(str, enum.Enum):
    analysis = "analysis"
    generation = "generation"
    verification = "verification"


class ConsultationSplitExecutionStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class ProviderFeatureType(str, enum.Enum):
    llm_generation = "llm_generation"
    consultation_split_analysis = "consultation_split_analysis"
    consultation_split_generation = "consultation_split_generation"
    consultation_split_verification = "consultation_split_verification"


class ProviderUsageEventType(str, enum.Enum):
    queued = "queued"
    started = "started"
    completed = "completed"
    failed = "failed"
    enqueue_failed = "enqueue_failed"


class QuotaResource(str, enum.Enum):
    tokens = "tokens"
    audio_seconds = "audio_seconds"


class QuotaPeriod(str, enum.Enum):
    daily = "daily"
    monthly = "monthly"


class UserQuotaPolicyEventType(str, enum.Enum):
    grant = "grant"
    reset = "reset"
    limit_change = "limit_change"


class UserQuotaReasonCode(str, enum.Enum):
    policy_change = "policy_change"
    temporary_allowance = "temporary_allowance"
    failed_job_correction = "failed_job_correction"
    administrative_correction = "administrative_correction"
    other = "other"


class AttemptKind(str, enum.Enum):
    llm_generation = "llm_generation"
    llm_hallucination_check = "llm_hallucination_check"
    llm_template_suggestion = "llm_template_suggestion"
    consultation_split_analysis = "consultation_split_analysis"
    consultation_split_generation = "consultation_split_generation"
    consultation_split_verification = "consultation_split_verification"
    stt_conversation = "stt_conversation"
    stt_post_consultation_dictation = "stt_post_consultation_dictation"
    stt_prompt_context = "stt_prompt_context"
    stt_provider_test = "stt_provider_test"
    stt_deepgram_live_stream = "stt_deepgram_live_stream"


class AttemptStatus(str, enum.Enum):
    reserved = "reserved"
    submitted = "submitted"
    settled = "settled"
    cancelled = "cancelled"


class AttemptOutcome(str, enum.Enum):
    succeeded = "succeeded"
    failed = "failed"
    unknown = "unknown"
    cancelled = "cancelled"


class ProviderSettlementBasis(str, enum.Enum):
    reported = "reported"
    measured = "measured"
    conservative_unknown = "conservative_unknown"
    timeout_waived = "timeout_waived"
    stream_authorized = "stream_authorized"
    stream_measured = "stream_measured"


class TaskDispatchKind(str, enum.Enum):
    generation = "generation"
    ingestion = "ingestion"
    template_suggestion = "template_suggestion"
    consultation_split_analysis = "consultation_split_analysis"
    consultation_split_generation = "consultation_split_generation"
    consultation_split_verification = "consultation_split_verification"
    consultation_split_intent = "consultation_split_intent"


class TaskDispatchState(str, enum.Enum):
    pending = "pending"
    published = "published"
    cancelled = "cancelled"
    failed = "failed"


class TaskDispatchSourceKind(str, enum.Enum):
    generated_document = "generated_document"
    transcript_ingestion_job = "transcript_ingestion_job"
    template_suggestion_job = "template_suggestion_job"
    consultation_split_execution = "consultation_split_execution"
    consultation_split_intent = "consultation_split_intent"


class AuthEmailTokenPurpose(str, enum.Enum):
    account_activation = "account_activation"
    password_reset = "password_reset"
    manager_password_reset = "manager_password_reset"
    manager_account_recovery = "manager_account_recovery"


class UserRecoveryMode(str, enum.Enum):
    manager_password_reset = "manager_password_reset"
    manager_account_recovery = "manager_account_recovery"
    break_glass_password_reset = "break_glass_password_reset"
    break_glass_account_recovery = "break_glass_account_recovery"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint(f"default_daily_token_limit BETWEEN 0 AND {MAX_DAILY_TOKENS}", name="ck_teams_default_daily_token_limit_range"),
        CheckConstraint(f"default_monthly_token_limit BETWEEN 0 AND {MAX_MONTHLY_TOKENS}", name="ck_teams_default_monthly_token_limit_range"),
        CheckConstraint(f"default_daily_audio_seconds_limit BETWEEN 0 AND {MAX_DAILY_AUDIO_SECONDS}", name="ck_teams_default_daily_audio_seconds_limit_range"),
        CheckConstraint(f"default_monthly_audio_seconds_limit BETWEEN 0 AND {MAX_MONTHLY_AUDIO_SECONDS}", name="ck_teams_default_monthly_audio_seconds_limit_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    name_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    status: Mapped[TeamStatus] = mapped_column(Enum(TeamStatus), default=TeamStatus.active, nullable=False)
    default_retention_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    default_daily_token_limit: Mapped[int] = mapped_column(Integer, default=DEFAULT_DAILY_TOKEN_LIMIT, server_default=text(str(DEFAULT_DAILY_TOKEN_LIMIT)), nullable=False)
    default_monthly_token_limit: Mapped[int] = mapped_column(Integer, default=DEFAULT_MONTHLY_TOKEN_LIMIT, server_default=text(str(DEFAULT_MONTHLY_TOKEN_LIMIT)), nullable=False)
    default_daily_audio_seconds_limit: Mapped[int] = mapped_column(Integer, default=DEFAULT_DAILY_AUDIO_SECONDS_LIMIT, server_default=text(str(DEFAULT_DAILY_AUDIO_SECONDS_LIMIT)), nullable=False)
    default_monthly_audio_seconds_limit: Mapped[int] = mapped_column(Integer, default=DEFAULT_MONTHLY_AUDIO_SECONDS_LIMIT, server_default=text(str(DEFAULT_MONTHLY_AUDIO_SECONDS_LIMIT)), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    users: Mapped[list["User"]] = relationship(back_populates="team")
    transcripts: Mapped[list["Transcript"]] = relationship(back_populates="team")
    post_consultation_dictations: Mapped[list["PostConsultationDictation"]] = relationship(back_populates="team")
    post_consultation_dictation_segments: Mapped[list["PostConsultationDictationSegment"]] = relationship(back_populates="team")
    stt_configs: Mapped[list["TeamSttConfig"]] = relationship(back_populates="team")
    stt_selections: Mapped[list["TeamSttSelection"]] = relationship(back_populates="team", cascade="all, delete-orphan")
    llm_configs: Mapped[list["TeamLlmConfig"]] = relationship(back_populates="team")
    llm_selection: Mapped["TeamLlmSelection | None"] = relationship(back_populates="team", uselist=False, cascade="all, delete-orphan")
    llm_backup_selection: Mapped["TeamLlmBackupSelection | None"] = relationship(back_populates="team", uselist=False, cascade="all, delete-orphan")
    hallucination_check_selection: Mapped["TeamHallucinationCheckSelection | None"] = relationship(
        back_populates="team",
        uselist=False,
        cascade="all, delete-orphan",
    )
    deidentification_provider_assignments: Mapped[list["TeamDeidentificationProviderAssignment"]] = relationship(
        back_populates="team",
        cascade="all, delete-orphan",
    )
    deidentification_selection: Mapped["TeamDeidentificationSelection | None"] = relationship(
        back_populates="team",
        uselist=False,
        cascade="all, delete-orphan",
    )
    clinical_nlp_selection: Mapped["TeamClinicalNlpSelection | None"] = relationship(
        back_populates="team",
        uselist=False,
        cascade="all, delete-orphan",
    )
    clinical_entity_runs: Mapped[list["ClinicalEntityRun"]] = relationship(back_populates="team")
    templates: Mapped[list["PromptTemplate"]] = relationship(back_populates="team")
    quick_actions: Mapped[list["QuickAction"]] = relationship(back_populates="team")
    provider_usage_events: Mapped[list["ProviderUsageEvent"]] = relationship(back_populates="team")
    provider_attempts: Mapped[list["ProviderAttempt"]] = relationship(back_populates="team", passive_deletes=True)
    consultation_split_analyses: Mapped[list["ConsultationSplitAnalysis"]] = relationship(back_populates="team")
    consultation_split_intents: Mapped[list["ConsultationSplitIntent"]] = relationship(back_populates="team")
    consultation_split_drafts: Mapped[list["ConsultationSplitDraft"]] = relationship(back_populates="team")
    consultation_split_draft_topics: Mapped[list["ConsultationSplitDraftTopic"]] = relationship(back_populates="team")
    consultation_split_batches: Mapped[list["ConsultationSplitBatch"]] = relationship(back_populates="team")
    consultation_split_batch_topics: Mapped[list["ConsultationSplitBatchTopic"]] = relationship(back_populates="team")
    consultation_split_topic_outcomes: Mapped[list["ConsultationSplitTopicOutcome"]] = relationship(back_populates="team")
    consultation_split_executions: Mapped[list["ConsultationSplitExecution"]] = relationship(back_populates="team")
    consultation_problem_plans: Mapped[list["ConsultationProblemPlan"]] = relationship(back_populates="team")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("daily_token_limit IS NULL OR daily_token_limit >= 0", name="ck_users_daily_token_limit_nonnegative"),
        CheckConstraint("monthly_token_limit IS NULL OR monthly_token_limit >= 0", name="ck_users_monthly_token_limit_nonnegative"),
        CheckConstraint("daily_audio_seconds_limit IS NULL OR daily_audio_seconds_limit >= 0", name="ck_users_daily_audio_seconds_limit_nonnegative"),
        CheckConstraint("monthly_audio_seconds_limit IS NULL OR monthly_audio_seconds_limit >= 0", name="ck_users_monthly_audio_seconds_limit_nonnegative"),
        Index("uq_users_email_lower", text("lower(email)"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=True)
    team_role: Mapped[TeamRole | None] = mapped_column(Enum(TeamRole), nullable=True)
    is_system_admin: Mapped[bool] = mapped_column(default=False, nullable=False)
    status: Mapped[UserStatus] = mapped_column(Enum(UserStatus), default=UserStatus.active, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(default=False, nullable=False)
    onboarding_state: Mapped[UserOnboardingState] = mapped_column(
        Enum(UserOnboardingState),
        default=UserOnboardingState.complete,
        nullable=False,
    )
    generation_trace_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    example_consultation_pending: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mfa_required: Mapped[bool] = mapped_column(default=True, nullable=False)
    mfa_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    temporary_password_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovery_mode: Mapped[UserRecoveryMode | None] = mapped_column(Enum(UserRecoveryMode), nullable=True)
    recovery_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovery_started_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    daily_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monthly_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    daily_audio_seconds_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monthly_audio_seconds_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)

    team: Mapped[Team | None] = relationship(back_populates="users")
    recovery_started_by: Mapped["User | None"] = relationship(
        foreign_keys=[recovery_started_by_user_id],
        remote_side=[id],
    )
    transcripts: Mapped[list["Transcript"]] = relationship(back_populates="owner")
    post_consultation_dictations: Mapped[list["PostConsultationDictation"]] = relationship(back_populates="owner")
    post_consultation_dictation_segments: Mapped[list["PostConsultationDictationSegment"]] = relationship(back_populates="owner")
    created_account_requests: Mapped[list["AccountRequest"]] = relationship(
        back_populates="linked_user",
        foreign_keys="AccountRequest.linked_user_id",
    )
    reviewed_account_requests: Mapped[list["AccountRequest"]] = relationship(
        back_populates="reviewed_by",
        foreign_keys="AccountRequest.reviewed_by_user_id",
    )
    sessions: Mapped[list["UserSession"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    oidc_identities: Mapped[list["UserOidcIdentity"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    oidc_authorization_requests: Mapped[list["OidcAuthorizationRequest"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    auth_email_tokens: Mapped[list["AuthEmailToken"]] = relationship(
        back_populates="user",
        foreign_keys="AuthEmailToken.user_id",
        cascade="all, delete-orphan",
    )
    created_auth_email_tokens: Mapped[list["AuthEmailToken"]] = relationship(
        back_populates="created_by",
        foreign_keys="AuthEmailToken.created_by_user_id",
    )
    trusted_devices: Mapped[list["UserTrustedDevice"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    mfa_methods: Mapped[list["UserMfaMethod"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    recovery_codes: Mapped[list["UserRecoveryCode"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    llm_preference: Mapped["UserLlmPreference | None"] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )
    app_preferences: Mapped["UserAppPreference | None"] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )
    owned_templates: Mapped[list["PromptTemplate"]] = relationship(
        back_populates="owner",
        foreign_keys="PromptTemplate.owner_user_id",
    )
    created_templates: Mapped[list["PromptTemplate"]] = relationship(
        back_populates="created_by",
        foreign_keys="PromptTemplate.created_by_user_id",
    )
    owned_quick_actions: Mapped[list["QuickAction"]] = relationship(
        back_populates="owner",
        foreign_keys="QuickAction.owner_user_id",
    )
    created_quick_actions: Mapped[list["QuickAction"]] = relationship(
        back_populates="created_by",
        foreign_keys="QuickAction.created_by_user_id",
    )
    generated_documents: Mapped[list["GeneratedDocument"]] = relationship(back_populates="owner")
    manual_pii_entities: Mapped[list["TranscriptManualPiiEntity"]] = relationship(back_populates="owner")
    provider_usage_events: Mapped[list["ProviderUsageEvent"]] = relationship(back_populates="owner")
    encryption_keys: Mapped[list["UserEncryptionKey"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    clinical_entity_runs: Mapped[list["ClinicalEntityRun"]] = relationship(back_populates="owner")
    smart_phrases: Mapped[list["SmartPhrase"]] = relationship(back_populates="owner", cascade="all, delete-orphan")
    quota_policy_events: Mapped[list["UserQuotaPolicyEvent"]] = relationship(
        back_populates="target_user",
        foreign_keys="UserQuotaPolicyEvent.target_user_id",
        cascade="all, delete-orphan",
    )
    provider_attempts: Mapped[list["ProviderAttempt"]] = relationship(back_populates="owner", passive_deletes=True)
    consultation_split_analyses: Mapped[list["ConsultationSplitAnalysis"]] = relationship(back_populates="owner")
    consultation_split_intents: Mapped[list["ConsultationSplitIntent"]] = relationship(back_populates="owner")
    consultation_split_drafts: Mapped[list["ConsultationSplitDraft"]] = relationship(back_populates="owner")
    consultation_split_draft_topics: Mapped[list["ConsultationSplitDraftTopic"]] = relationship(back_populates="owner")
    consultation_split_batches: Mapped[list["ConsultationSplitBatch"]] = relationship(back_populates="owner")
    consultation_split_batch_topics: Mapped[list["ConsultationSplitBatchTopic"]] = relationship(back_populates="owner")
    consultation_split_topic_outcomes: Mapped[list["ConsultationSplitTopicOutcome"]] = relationship(back_populates="owner")
    consultation_split_executions: Mapped[list["ConsultationSplitExecution"]] = relationship(back_populates="owner")
    consultation_problem_plans: Mapped[list["ConsultationProblemPlan"]] = relationship(back_populates="owner")


class SecurityAuditEvent(Base):
    __tablename__ = "security_audit_events"
    __table_args__ = (
        Index("ix_security_audit_events_created_at", "created_at"),
        Index("ix_security_audit_events_actor_created", "actor_user_id", "created_at"),
        Index("ix_security_audit_events_target_created", "target_user_id", "created_at"),
        Index("ix_security_audit_events_action_created", "action", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    request_ip: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    actor: Mapped["User | None"] = relationship(foreign_keys=[actor_user_id])
    target: Mapped["User | None"] = relationship(foreign_keys=[target_user_id])
    team: Mapped["Team | None"] = relationship()
    holds: Mapped[list["SecurityAuditEventHold"]] = relationship(back_populates="event", cascade="all, delete-orphan")


class SecurityAuditEventHold(Base):
    __tablename__ = "security_audit_event_holds"
    __table_args__ = (
        CheckConstraint("approved_at >= created_at", name="ck_security_audit_event_holds_approval_order"),
        CheckConstraint("review_at > approved_at", name="ck_security_audit_event_holds_review_order"),
        CheckConstraint("expires_at > approved_at", name="ck_security_audit_event_holds_expiry_order"),
        CheckConstraint("expires_at <= approved_at + INTERVAL '90 days'", name="ck_security_audit_event_holds_max_duration"),
        CheckConstraint("review_at <= expires_at", name="ck_security_audit_event_holds_review_before_expiry"),
        CheckConstraint("renewal_count >= 0", name="ck_security_audit_event_holds_renewal_nonnegative"),
        CheckConstraint("released_at IS NULL OR released_at >= created_at", name="ck_security_audit_event_holds_release_order"),
        CheckConstraint(
            "released_at IS NOT NULL OR owner_user_id IS NOT NULL",
            name="ck_security_audit_event_holds_active_owner",
        ),
        Index(
            "uq_security_audit_event_holds_unreleased",
            "security_audit_event_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
        Index("ix_security_audit_event_holds_expiry", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    security_audit_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("security_audit_events.id", ondelete="CASCADE"), nullable=False)
    reason: Mapped[SecurityAuditHoldReason] = mapped_column(Enum(SecurityAuditHoldReason), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    review_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    renewal_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    released_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    event: Mapped[SecurityAuditEvent] = relationship(back_populates="holds")
    owner: Mapped["User | None"] = relationship(foreign_keys=[owner_user_id])
    released_by: Mapped["User | None"] = relationship(foreign_keys=[released_by_user_id])


class OperatorLegalProfile(Base):
    __tablename__ = "operator_legal_profiles"
    __table_args__ = (
        CheckConstraint("singleton_key IS TRUE", name="ck_operator_legal_profiles_singleton"),
        CheckConstraint("revision > 0", name="ck_operator_legal_profiles_revision_positive"),
    )

    singleton_key: Mapped[bool] = mapped_column(Boolean, primary_key=True, default=True)
    legal_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    public_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    privacy_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    complaints_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    security_contact: Mapped[str | None] = mapped_column(String(254), nullable=True)
    postal_address: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    cookie_banner_summary: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class LegalDocumentRoot(Base):
    __tablename__ = "legal_document_roots"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[LegalDocumentKind] = mapped_column(Enum(LegalDocumentKind), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    versions: Mapped[list["LegalDocumentVersion"]] = relationship(back_populates="root")


class LegalDocumentVersion(Base):
    __tablename__ = "legal_document_versions"
    __table_args__ = (
        UniqueConstraint("document_root_id", "version_no", name="uq_legal_document_versions_root_version"),
        CheckConstraint("version_no > 0", name="ck_legal_document_versions_version_positive"),
        CheckConstraint("revision > 0", name="ck_legal_document_versions_revision_positive"),
        CheckConstraint(
            "(state = 'draft' AND published_at IS NULL AND superseded_at IS NULL) OR "
            "(state = 'published' AND published_at IS NOT NULL AND superseded_at IS NULL) OR "
            "(state = 'superseded' AND published_at IS NOT NULL AND superseded_at IS NOT NULL)",
            name="ck_legal_document_versions_state_timestamps",
        ),
        Index(
            "uq_legal_document_versions_one_published",
            "document_root_id",
            unique=True,
            postgresql_where=text("state = 'published'"),
        ),
        Index(
            "ix_legal_document_versions_superseded_retention",
            "superseded_at",
            postgresql_where=text("state = 'superseded'"),
        ),
        Index(
            "ix_legal_document_versions_draft_retention",
            "updated_at",
            postgresql_where=text("state = 'draft'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_root_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_document_roots.id", ondelete="RESTRICT"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[LegalDocumentVersionState] = mapped_column(Enum(LegalDocumentVersionState), nullable=False)
    effective_on: Mapped[date] = mapped_column(Date, nullable=False)
    blocks_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    published_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    superseded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    root: Mapped[LegalDocumentRoot] = relationship(back_populates="versions")
    author: Mapped["User | None"] = relationship(foreign_keys=[author_user_id])
    published_by: Mapped["User | None"] = relationship(foreign_keys=[published_by_user_id])
    superseded_by: Mapped["User | None"] = relationship(foreign_keys=[superseded_by_user_id])
    holds: Mapped[list["LegalDocumentVersionHold"]] = relationship(
        back_populates="version",
        passive_deletes=True,
    )


class LegalDocumentVersionHold(Base):
    __tablename__ = "legal_document_version_holds"
    __table_args__ = (
        CheckConstraint("char_length(btrim(reason)) BETWEEN 1 AND 500", name="ck_legal_document_version_holds_reason_length"),
        CheckConstraint("released_at IS NULL OR released_at >= created_at", name="ck_legal_document_version_holds_release_order"),
        Index(
            "uq_legal_document_version_holds_active",
            "legal_document_version_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    legal_document_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("legal_document_versions.id", ondelete="CASCADE"), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    released_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    version: Mapped[LegalDocumentVersion] = relationship(back_populates="holds")
    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_user_id])
    released_by: Mapped["User | None"] = relationship(foreign_keys=[released_by_user_id])


class SmartPhrase(Base):
    __tablename__ = "smart_phrases"
    __table_args__ = (
        CheckConstraint("trigger ~ '^[A-Z0-9_]{1,64}$'", name="ck_smart_phrases_trigger_format"),
        CheckConstraint("char_length(expansion_text) BETWEEN 1 AND 2000", name="ck_smart_phrases_expansion_length"),
        CheckConstraint("description IS NULL OR char_length(description) <= 255", name="ck_smart_phrases_description_length"),
        Index("uq_smart_phrases_owner_trigger_lower", "owner_user_id", text("lower(trigger)"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    trigger: Mapped[str] = mapped_column(String(64), nullable=False)
    expansion_text: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    times_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[User] = relationship(back_populates="smart_phrases")


class UserEncryptionKey(Base):
    __tablename__ = "user_encryption_keys"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_user_encryption_keys_user"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    dek_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    wrapped_dek: Mapped[str] = mapped_column(Text, nullable=False)
    kek_mount: Mapped[str] = mapped_column(String(64), nullable=False)
    kek_key_name: Mapped[str] = mapped_column(String(255), nullable=False)
    kek_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="encryption_keys")


class AccountRequest(Base):
    __tablename__ = "account_requests"
    __table_args__ = (
        Index(
            "uq_account_requests_pending_email_team",
            "requested_email",
            "requested_team_name_key",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    requested_name: Mapped[str] = mapped_column(String(255), nullable=False)
    requested_email: Mapped[str] = mapped_column(String(320), nullable=False)
    requested_team_name: Mapped[str] = mapped_column(String(255), nullable=False)
    requested_team_name_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[AccountRequestStatus] = mapped_column(
        Enum(AccountRequestStatus),
        default=AccountRequestStatus.pending,
        nullable=False,
    )
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    linked_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    reviewed_by: Mapped[User | None] = relationship(
        back_populates="reviewed_account_requests",
        foreign_keys=[reviewed_by_user_id],
    )
    linked_user: Mapped[User | None] = relationship(
        back_populates="created_account_requests",
        foreign_keys=[linked_user_id],
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    session_token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    auth_level: Mapped[SessionAuthLevel] = mapped_column(Enum(SessionAuthLevel), nullable=False)
    status: Mapped[SessionStatus] = mapped_column(Enum(SessionStatus), default=SessionStatus.active, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    # NULL means an existing session has not resolved the Scribe Terms rollout;
    # zero pins that no Terms publication existed; positive values pin a version.
    scribe_terms_version_no: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")


class ScribeTermsAcceptance(Base):
    __tablename__ = "scribe_terms_acceptances"
    __table_args__ = (
        UniqueConstraint("user_id", "version_no", name="uq_scribe_terms_acceptances_user_version"),
        CheckConstraint("version_no > 0", name="ck_scribe_terms_acceptances_version_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class UserOidcIdentity(Base):
    __tablename__ = "user_oidc_identities"
    __table_args__ = (
        UniqueConstraint(
            "issuer_hash",
            "subject_hash",
            name="uq_user_oidc_identities_issuer_subject_hash",
        ),
        UniqueConstraint("user_id", "provider_key", name="uq_user_oidc_identities_user_provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider_key: Mapped[str] = mapped_column(String(64), nullable=False)
    issuer: Mapped[str] = mapped_column(String(2048), nullable=False)
    issuer_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_hash: Mapped[str] = mapped_column(String(96), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="oidc_identities")


class OidcAuthorizationRequest(Base):
    __tablename__ = "oidc_authorization_requests"
    __table_args__ = (
        UniqueConstraint("state_hash", name="uq_oidc_authorization_requests_state_hash"),
        CheckConstraint("purpose IN ('login', 'link')", name="ck_oidc_authorization_requests_purpose"),
        CheckConstraint(
            "(purpose = 'login' AND user_id IS NULL AND user_session_id IS NULL) OR "
            "(purpose = 'link' AND user_id IS NOT NULL AND user_session_id IS NOT NULL)",
            name="ck_oidc_authorization_requests_binding",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider_key: Mapped[str] = mapped_column(String(64), nullable=False)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    code_verifier_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_sessions.id", ondelete="CASCADE"),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User | None] = relationship(back_populates="oidc_authorization_requests")


class AuthEmailToken(Base):
    __tablename__ = "auth_email_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_auth_email_tokens_token_hash"),
        Index("ix_auth_email_tokens_user_purpose", "user_id", "purpose"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    purpose: Mapped[AuthEmailTokenPurpose] = mapped_column(Enum(AuthEmailTokenPurpose), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User] = relationship(back_populates="auth_email_tokens", foreign_keys=[user_id])
    created_by: Mapped[User | None] = relationship(back_populates="created_auth_email_tokens", foreign_keys=[created_by_user_id])


class UserTrustedDevice(Base):
    __tablename__ = "user_trusted_devices"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    device_token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_mfa_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User] = relationship(back_populates="trusted_devices")


class UserMfaMethod(Base):
    __tablename__ = "user_mfa_methods"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    method_type: Mapped[MfaMethodType] = mapped_column(Enum(MfaMethodType), nullable=False)
    secret: Mapped[str] = mapped_column(Text, nullable=False)
    is_primary: Mapped[bool] = mapped_column(default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=False, nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User] = relationship(back_populates="mfa_methods")


class UserRecoveryCode(Base):
    __tablename__ = "user_recovery_codes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="recovery_codes")


class TeamSttConfig(Base):
    __tablename__ = "team_stt_configs"
    __table_args__ = (
        Index("uq_team_stt_configs_team_label_lower", "team_id", text("lower(btrim(label))"), unique=True, postgresql_where=text("revision_of_config_id IS NULL")),
        Index("uq_team_stt_configs_pending_revision", "revision_of_config_id", unique=True, postgresql_where=text("revision_of_config_id IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    revision_of_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_stt_configs.id", ondelete="CASCADE"), nullable=True)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_preset: Mapped[str] = mapped_column(String(64), default=SttProviderPreset.custom_rest_openapi.value, server_default=SttProviderPreset.custom_rest_openapi.value, nullable=False)
    adapter_kind: Mapped[SttAdapterKind] = mapped_column(Enum(SttAdapterKind), default=SttAdapterKind.generic_rest, nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    transcribe_path: Mapped[str] = mapped_column(String(255), nullable=False)
    auth_mode: Mapped[SttAuthMode] = mapped_column(Enum(SttAuthMode), default=SttAuthMode.bearer, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    model_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    available_models_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    file_field_name: Mapped[str] = mapped_column(String(255), default="file", nullable=False)
    language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    language_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    response_text_path: Mapped[str] = mapped_column(String(255), default="text", nullable=False)
    segments_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    segment_text_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    segment_start_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    segment_end_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    segment_speaker_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    diarization_live_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    diarization_batch_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    diarization_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    diarization_on_value: Mapped[str] = mapped_column(String(64), default="true", server_default="true", nullable=False)
    diarization_off_value: Mapped[str] = mapped_column(String(64), default="false", server_default="false", nullable=False)
    extra_form_fields_json: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    vault_secret_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    credential_status: Mapped[ProviderCredentialStatus] = mapped_column(
        Enum(ProviderCredentialStatus),
        default=ProviderCredentialStatus.unknown,
        server_default=ProviderCredentialStatus.unknown.value,
        nullable=False,
    )
    credential_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    inspection_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default=text("'{}'"), nullable=False)
    setup_status: Mapped[SttConfigSetupStatus] = mapped_column(String(64), default=SttConfigSetupStatus.ready, server_default=SttConfigSetupStatus.ready.value, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="stt_configs")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])
    updated_by: Mapped[User] = relationship(foreign_keys=[updated_by_user_id])
    selections: Mapped[list["TeamSttSelection"]] = relationship(back_populates="config")


class TeamSttSelection(Base):
    __tablename__ = "team_stt_selections"
    __table_args__ = (UniqueConstraint("team_id", "purpose", name="uq_team_stt_selections_team_purpose"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    purpose: Mapped[SttSelectionPurpose] = mapped_column(
        Enum(SttSelectionPurpose),
        default=SttSelectionPurpose.conversation,
        nullable=False,
    )
    stt_config_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("team_stt_configs.id"), nullable=False)
    model_name_override: Mapped[str | None] = mapped_column(String(255), nullable=True)
    language_override: Mapped[str | None] = mapped_column(String(32), nullable=True)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="stt_selections")
    config: Mapped[TeamSttConfig] = relationship(back_populates="selections")
    selected_by: Mapped[User] = relationship(foreign_keys=[selected_by_user_id])


class TeamLlmConfig(Base):
    __tablename__ = "team_llm_configs"
    __table_args__ = (
        Index("uq_team_llm_configs_team_label_lower", "team_id", text("lower(btrim(label))"), unique=True, postgresql_where=text("revision_of_config_id IS NULL")),
        Index("uq_team_llm_configs_pending_revision", "revision_of_config_id", unique=True, postgresql_where=text("revision_of_config_id IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    revision_of_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="CASCADE"), nullable=True)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_preset: Mapped[str] = mapped_column(String(64), default=LlmProviderPreset.openai.value, nullable=False)
    adapter_kind: Mapped[LlmAdapterKind] = mapped_column(Enum(LlmAdapterKind), default=LlmAdapterKind.openai_chat, nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    auth_mode: Mapped[LlmAuthMode] = mapped_column(Enum(LlmAuthMode), default=LlmAuthMode.bearer, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    available_models_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    inspection_metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    provider_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    setup_status: Mapped[LlmConfigSetupStatus] = mapped_column(
        String(64),
        default=LlmConfigSetupStatus.ready,
        nullable=False,
    )
    vault_secret_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="llm_configs")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])
    updated_by: Mapped[User] = relationship(foreign_keys=[updated_by_user_id])
    selections: Mapped[list["TeamLlmSelection"]] = relationship(back_populates="config")
    model_policy: Mapped["TeamLlmProviderModelPolicy | None"] = relationship(
        back_populates="config", uselist=False, cascade="all, delete-orphan"
    )
    backup_selections: Mapped[list["TeamLlmBackupSelection"]] = relationship(back_populates="config")
    hallucination_check_selections: Mapped[list["TeamHallucinationCheckSelection"]] = relationship(back_populates="config")
    consultation_split_executions: Mapped[list["ConsultationSplitExecution"]] = relationship(
        back_populates="llm_config", foreign_keys="ConsultationSplitExecution.llm_config_id"
    )


class TeamLlmProviderModelPolicy(Base):
    """Team-wide model allowance and writing default for one provider root."""
    __tablename__ = "team_llm_provider_model_policies"
    __table_args__ = (
        UniqueConstraint("team_id", "llm_config_id", name="uq_team_llm_provider_model_policies_team_config"),
        CheckConstraint(
            "default_model_name IS NULL OR length(btrim(default_model_name)) > 0",
            name="ck_team_llm_provider_model_policies_default_nonempty",
        ),
    )

    llm_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="CASCADE"), primary_key=True
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True
    )
    enabled_models_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    default_model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    config: Mapped[TeamLlmConfig] = relationship(back_populates="model_policy")
    team: Mapped[Team] = relationship()
    updated_by: Mapped[User] = relationship(foreign_keys=[updated_by_user_id])


class TeamLlmSelection(Base):
    __tablename__ = "team_llm_selections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), unique=True, nullable=False)
    llm_config_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id"), nullable=False)
    allowed_models_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    model_name_override: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="llm_selection")
    config: Mapped[TeamLlmConfig] = relationship(back_populates="selections")
    selected_by: Mapped[User] = relationship(foreign_keys=[selected_by_user_id])


class TeamLlmBackupSelection(Base):
    """System-admin-owned team failover selection, separate from primary authority."""
    __tablename__ = "team_llm_backup_selections"
    __table_args__ = (CheckConstraint(
        "(llm_config_id IS NULL AND model_name IS NULL) OR "
        "(llm_config_id IS NOT NULL AND model_name IS NOT NULL AND length(btrim(model_name)) > 0)",
        name="ck_team_llm_backup_selections_shape",
    ),)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="RESTRICT"), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    team: Mapped[Team] = relationship(back_populates="llm_backup_selection")
    config: Mapped[TeamLlmConfig | None] = relationship(back_populates="backup_selections")


class TeamHallucinationCheckSelection(Base):
    __tablename__ = "team_hallucination_check_selections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), unique=True, nullable=False)
    llm_config_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="CASCADE"), nullable=False)
    model_name_override: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="hallucination_check_selection")
    config: Mapped[TeamLlmConfig] = relationship(back_populates="hallucination_check_selections")
    selected_by: Mapped[User] = relationship(foreign_keys=[selected_by_user_id])


class DeidentificationProvider(Base):
    __tablename__ = "deidentification_providers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    adapter_kind: Mapped[DeidentificationAdapterKind] = mapped_column(
        Enum(DeidentificationAdapterKind),
        default=DeidentificationAdapterKind.native_presidio,
        nullable=False,
    )
    base_url: Mapped[str] = mapped_column(String(2048), default="", nullable=False)
    detect_path: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    auth_mode: Mapped[DeidentificationAuthMode] = mapped_column(
        Enum(DeidentificationAuthMode),
        default=DeidentificationAuthMode.none,
        nullable=False,
    )
    request_text_field: Mapped[str] = mapped_column(String(255), default="text", nullable=False)
    request_language_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    extra_headers_json: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    extra_body_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    response_entities_path: Mapped[str] = mapped_column(String(255), default="entities", nullable=False)
    response_start_field: Mapped[str] = mapped_column(String(255), default="start", nullable=False)
    response_end_field: Mapped[str] = mapped_column(String(255), default="end", nullable=False)
    response_type_field: Mapped[str] = mapped_column(String(255), default="entity_type", nullable=False)
    response_score_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    response_model_version_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    entity_type_map_json: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    clinical_detection_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    clinical_detection_allow_unredacted: Mapped[bool] = mapped_column(default=False, nullable=False)
    vault_secret_ref: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    is_builtin: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    assignments: Mapped[list["TeamDeidentificationProviderAssignment"]] = relationship(
        back_populates="provider",
        cascade="all, delete-orphan",
    )
    selections: Mapped[list["TeamDeidentificationSelection"]] = relationship(
        back_populates="provider",
        cascade="all, delete-orphan",
    )
    clinical_nlp_selections: Mapped[list["TeamClinicalNlpSelection"]] = relationship(
        back_populates="provider",
        cascade="all, delete-orphan",
    )
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_user_id])
    updated_by: Mapped[User | None] = relationship(foreign_keys=[updated_by_user_id])


class TeamDeidentificationProviderAssignment(Base):
    __tablename__ = "team_deidentification_provider_assignments"
    __table_args__ = (
        UniqueConstraint("team_id", "provider_id", name="uq_team_deidentification_provider_assignment"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("deidentification_providers.id"), nullable=False)
    assigned_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="deidentification_provider_assignments")
    provider: Mapped[DeidentificationProvider] = relationship(back_populates="assignments")
    assigned_by: Mapped[User] = relationship(foreign_keys=[assigned_by_user_id])


class TeamDeidentificationSelection(Base):
    __tablename__ = "team_deidentification_selections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), unique=True, nullable=False)
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("deidentification_providers.id"), nullable=False)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="deidentification_selection")
    provider: Mapped[DeidentificationProvider] = relationship(back_populates="selections")
    selected_by: Mapped[User] = relationship(foreign_keys=[selected_by_user_id])


class TeamClinicalNlpSelection(Base):
    __tablename__ = "team_clinical_nlp_selections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), unique=True, nullable=False)
    provider_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("deidentification_providers.id"), nullable=False)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="clinical_nlp_selection")
    provider: Mapped[DeidentificationProvider] = relationship(back_populates="clinical_nlp_selections")
    selected_by: Mapped[User] = relationship(foreign_keys=[selected_by_user_id])


class ClinicalEntityRun(Base):
    __tablename__ = "clinical_entity_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id"), nullable=False)
    transcript_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_versions.id"), nullable=True)
    redaction_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("redaction_runs.id"), nullable=True)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    provider_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("deidentification_providers.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[RedactionRunStatus] = mapped_column(Enum(RedactionRunStatus), default=RedactionRunStatus.succeeded, nullable=False)
    source_text_redacted: Mapped[bool] = mapped_column(default=True, nullable=False)
    api_provider: Mapped[str | None] = mapped_column(String(255), nullable=True)
    api_model_or_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    entity_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    transcript: Mapped["Transcript"] = relationship(back_populates="clinical_entity_runs")
    transcript_version: Mapped["TranscriptVersion | None"] = relationship(back_populates="clinical_entity_runs")
    redaction_run: Mapped["RedactionRun | None"] = relationship()
    owner: Mapped[User] = relationship(back_populates="clinical_entity_runs")
    team: Mapped[Team] = relationship(back_populates="clinical_entity_runs")
    provider: Mapped[DeidentificationProvider | None] = relationship()
    entities: Mapped[list["ClinicalEntity"]] = relationship(back_populates="run", cascade="all, delete-orphan")


class ClinicalEntity(Base):
    __tablename__ = "clinical_entities"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    clinical_entity_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("clinical_entity_runs.id"), nullable=False)
    entity_order: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(255), nullable=False)
    value_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    run: Mapped[ClinicalEntityRun] = relationship(back_populates="entities")


class UserLlmPreference(Base):
    __tablename__ = "user_llm_preferences"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), unique=True, nullable=False)
    preferred_model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User] = relationship(back_populates="llm_preference")


class UserAppPreference(Base):
    __tablename__ = "user_app_preferences"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), unique=True, nullable=False)
    preferences_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    user: Mapped[User] = relationship(back_populates="app_preferences")


class PromptTemplate(Base):
    __tablename__ = "templates"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'user' AND owner_user_id IS NOT NULL AND team_id IS NULL) "
            "OR (scope = 'team' AND team_id IS NOT NULL AND owner_user_id IS NULL)",
            name="ck_templates_scope_owner_team",
        ),
        Index(
            "uq_templates_team_name_lower",
            "team_id",
            text("lower(btrim(name))"),
            unique=True,
            postgresql_where=text("scope = 'team'"),
        ),
        Index(
            "uq_templates_owner_name_lower",
            "owner_user_id",
            text("lower(btrim(name))"),
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    scope: Mapped[TemplateScope] = mapped_column(Enum(TemplateScope), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[User | None] = relationship(back_populates="owned_templates", foreign_keys=[owner_user_id])
    team: Mapped[Team | None] = relationship(back_populates="templates")
    created_by: Mapped[User] = relationship(back_populates="created_templates", foreign_keys=[created_by_user_id])
    versions: Mapped[list["PromptTemplateVersion"]] = relationship(back_populates="template", cascade="all, delete-orphan")


class PromptTemplateVersion(Base):
    __tablename__ = "template_versions"
    __table_args__ = (UniqueConstraint("template_id", "version_no", name="uq_template_version_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("templates.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[TemplateMode] = mapped_column(Enum(TemplateMode), default=TemplateMode.freeform, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    template: Mapped[PromptTemplate] = relationship(back_populates="versions")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])


class DefaultPromptTemplate(Base):
    __tablename__ = "default_templates"
    __table_args__ = (Index("uq_default_templates_name_lower", text("lower(btrim(name))"), unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])
    versions: Mapped[list["DefaultPromptTemplateVersion"]] = relationship(back_populates="template", cascade="all, delete-orphan")


class DefaultPromptTemplateVersion(Base):
    __tablename__ = "default_template_versions"
    __table_args__ = (UniqueConstraint("default_template_id", "version_no", name="uq_default_template_version_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    default_template_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("default_templates.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[TemplateMode] = mapped_column(Enum(TemplateMode), default=TemplateMode.freeform, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    template: Mapped[DefaultPromptTemplate] = relationship(back_populates="versions")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])


class QuickAction(Base):
    __tablename__ = "quick_actions"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'user' AND owner_user_id IS NOT NULL AND team_id IS NULL) "
            "OR (scope = 'team' AND team_id IS NOT NULL AND owner_user_id IS NULL)",
            name="ck_quick_actions_scope_owner_team",
        ),
        Index(
            "uq_quick_actions_team_name_lower",
            "team_id",
            text("lower(btrim(name))"),
            unique=True,
            postgresql_where=text("scope = 'team'"),
        ),
        Index(
            "uq_quick_actions_owner_name_lower",
            "owner_user_id",
            text("lower(btrim(name))"),
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    scope: Mapped[TemplateScope] = mapped_column(Enum(TemplateScope), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[User | None] = relationship(back_populates="owned_quick_actions", foreign_keys=[owner_user_id])
    team: Mapped[Team | None] = relationship(back_populates="quick_actions")
    created_by: Mapped[User] = relationship(back_populates="created_quick_actions", foreign_keys=[created_by_user_id])
    versions: Mapped[list["QuickActionVersion"]] = relationship(back_populates="quick_action", cascade="all, delete-orphan")


class QuickActionVersion(Base):
    __tablename__ = "quick_action_versions"
    __table_args__ = (UniqueConstraint("quick_action_id", "version_no", name="uq_quick_action_version_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    quick_action_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("quick_actions.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[TemplateMode] = mapped_column(Enum(TemplateMode), default=TemplateMode.freeform, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    quick_action: Mapped[QuickAction] = relationship(back_populates="versions")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])


class DefaultQuickAction(Base):
    __tablename__ = "default_quick_actions"
    __table_args__ = (Index("uq_default_quick_actions_name_lower", text("lower(btrim(name))"), unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])
    versions: Mapped[list["DefaultQuickActionVersion"]] = relationship(back_populates="quick_action", cascade="all, delete-orphan")


class DefaultQuickActionVersion(Base):
    __tablename__ = "default_quick_action_versions"
    __table_args__ = (UniqueConstraint("default_quick_action_id", "version_no", name="uq_default_quick_action_version_number"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    default_quick_action_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("default_quick_actions.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[TemplateMode] = mapped_column(Enum(TemplateMode), default=TemplateMode.freeform, nullable=False)
    prompt_text: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    quick_action: Mapped[DefaultQuickAction] = relationship(back_populates="versions")
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_user_id])


class Transcript(Base):
    __tablename__ = "transcripts"
    __table_args__ = (
        CheckConstraint("working_note_revision >= 0", name="ck_transcripts_working_note_revision_nonnegative"),
        CheckConstraint("track_first_content_at OR first_content_at IS NULL", name="ck_transcripts_first_content_tracking"),
        Index(
            "ix_transcripts_owner_sidebar_timestamp",
            "owner_user_id",
            text("coalesce(first_content_at, created_at) DESC"),
            text("id DESC"),
        ),
        Index(
            "uq_transcripts_owner_example",
            "owner_user_id",
            unique=True,
            postgresql_where=text("is_example IS TRUE"),
            sqlite_where=text("is_example IS TRUE"),
        ),
        UniqueConstraint("owner_user_id", "draft_start_operation_id", name="uq_transcripts_owner_draft_start"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # MDT roots are served only through MDT room services. Keep this marker on
    # the retention root so ordinary consultation readers can exclude them.
    is_mdt: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    multiple_problems: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_example: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    current_draft_text_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_draft_has_content: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # NULL: legacy
    current_draft_turns_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    draft_start_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    draft_last_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    draft_last_ack_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_context_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    working_note_mode: Mapped[TranscriptWorkingNoteMode | None] = mapped_column(Enum(TranscriptWorkingNoteMode), nullable=True)
    freeform_working_note_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    working_note_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    working_note_revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default=text("0"))
    working_note_last_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    ingestion_mode: Mapped[TranscriptIngestionMode] = mapped_column(
        Enum(TranscriptIngestionMode),
        default=TranscriptIngestionMode.whole_file,
        nullable=False,
    )
    status: Mapped[TranscriptStatus] = mapped_column(
        Enum(TranscriptStatus), default=TranscriptStatus.recording, nullable=False
    )
    next_live_chunk_sequence_no_applied: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    last_team_transfer_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retention_days_applied: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    track_first_content_at: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), nullable=False)
    first_content_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    owner: Mapped[User] = relationship(back_populates="transcripts")
    team: Mapped[Team] = relationship(back_populates="transcripts")
    versions: Mapped[list["TranscriptVersion"]] = relationship(
        back_populates="transcript", cascade="all, delete-orphan"
    )
    redaction_runs: Mapped[list["RedactionRun"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
    )
    clinical_entity_runs: Mapped[list["ClinicalEntityRun"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
    )
    manual_pii_entities: Mapped[list["TranscriptManualPiiEntity"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
        order_by="TranscriptManualPiiEntity.created_at.asc()",
    )
    ingestion_jobs: Mapped[list["TranscriptIngestionJob"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
    )
    capture_settings: Mapped[list["TranscriptCaptureSettings"]] = relationship(
        back_populates="transcript", cascade="all, delete-orphan"
    )
    generated_documents: Mapped[list["GeneratedDocument"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
    )
    template_suggestion_jobs: Mapped[list["TemplateSuggestionJob"]] = relationship(
        back_populates="transcript", cascade="all, delete-orphan"
    )
    post_consultation_dictation: Mapped["PostConsultationDictation | None"] = relationship(
        back_populates="transcript",
        uselist=False,
        cascade="all, delete-orphan",
    )
    consultation_split_analyses: Mapped[list["ConsultationSplitAnalysis"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_intents: Mapped[list["ConsultationSplitIntent"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_drafts: Mapped[list["ConsultationSplitDraft"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_draft_topics: Mapped[list["ConsultationSplitDraftTopic"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_batches: Mapped[list["ConsultationSplitBatch"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_problem_plan: Mapped["ConsultationProblemPlan | None"] = relationship(
        back_populates="transcript", uselist=False, passive_deletes="all"
    )
    consultation_split_batch_topics: Mapped[list["ConsultationSplitBatchTopic"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_topic_outcomes: Mapped[list["ConsultationSplitTopicOutcome"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    consultation_split_executions: Mapped[list["ConsultationSplitExecution"]] = relationship(
        back_populates="transcript",
        passive_deletes="all",
    )
    transcript_stream_sessions: Mapped[list["TranscriptStreamSession"]] = relationship(
        back_populates="transcript",
        cascade="all, delete-orphan",
    )


class TranscriptStreamSession(Base):
    """Owner-bound metadata for one live Deepgram relay session."""

    __tablename__ = "transcript_stream_sessions"
    __table_args__ = (
        CheckConstraint("char_length(failure_code) <= 128 OR failure_code IS NULL", name="ck_transcript_stream_sessions_failure_code_length"),
        CheckConstraint("purpose IN ('conversation', 'post_consultation_dictation')", name="ck_transcript_stream_sessions_purpose"),
        CheckConstraint("connection_fence > 0", name="ck_transcript_stream_sessions_connection_fence_positive"),
        CheckConstraint("next_source_sample_offset >= 0", name="ck_transcript_stream_sessions_next_offset_nonnegative"),
        CheckConstraint("received_sample_count >= 0", name="ck_transcript_stream_sessions_received_samples_nonnegative"),
        CheckConstraint("authorized_sample_count >= 0", name="ck_transcript_stream_sessions_authorized_samples_nonnegative"),
        CheckConstraint("window_forwarded_sample_count >= 0 AND window_forwarded_sample_count <= 480000", name="ck_transcript_stream_sessions_window_samples_range"),
        CheckConstraint("window_no >= 0", name="ck_transcript_stream_sessions_window_no_nonnegative"),
        CheckConstraint("jsonb_typeof(selection_snapshot_json) = 'object'", name="ck_transcript_stream_sessions_snapshot_object"),
        Index(
            "uq_transcript_stream_sessions_open_transcript",
            "transcript_id",
            unique=True,
            postgresql_where=text("status IN ('active', 'finalizing', 'failed', 'recovering')"),
        ),
        Index("ix_transcript_stream_sessions_owner_state", "owner_user_id", "status", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), nullable=False)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False, default="conversation", server_default="conversation")
    selection_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    stt_diarisation_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    status: Mapped[TranscriptStreamStatus] = mapped_column(Enum(TranscriptStreamStatus), nullable=False, default=TranscriptStreamStatus.active)
    connection_fence: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fence_token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, default=uuid.uuid4)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_source_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    received_sample_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    authorized_sample_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    window_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_forwarded_sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active_provider_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    failure_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    transcript: Mapped[Transcript] = relationship(back_populates="transcript_stream_sessions")
    windows: Mapped[list["TranscriptStreamWindow"]] = relationship(cascade="all, delete-orphan", order_by="TranscriptStreamWindow.window_no")
    deliveries: Mapped[list["TranscriptStreamDelivery"]] = relationship(cascade="all, delete-orphan")


class TranscriptCaptureSettings(Base):
    """Content-free diarisation settings frozen once per microphone recording."""

    __tablename__ = "transcript_capture_settings"
    __table_args__ = (
        Index("ix_transcript_capture_settings_transcript_created", "transcript_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    stt_config_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    stt_contract_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    stt_diarisation_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    stt_diarization_batch_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    stt_diarization_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_diarization_on_value: Mapped[str] = mapped_column(String(64), default="true", server_default="true", nullable=False)
    stt_diarization_off_value: Mapped[str] = mapped_column(String(64), default="false", server_default="false", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    transcript: Mapped[Transcript] = relationship(back_populates="capture_settings")


class TranscriptStreamWindow(Base):
    """A <=30-second finalized text checkpoint and optional failed recovery link."""

    __tablename__ = "transcript_stream_windows"
    __table_args__ = (
        CheckConstraint("window_no >= 0", name="ck_transcript_stream_windows_window_no_nonnegative"),
        CheckConstraint("source_start_sample_offset >= 0", name="ck_transcript_stream_windows_start_nonnegative"),
        CheckConstraint("source_end_sample_offset >= source_start_sample_offset", name="ck_transcript_stream_windows_offsets_ordered"),
        CheckConstraint("forwarded_sample_count >= 0 AND forwarded_sample_count <= 480000", name="ck_transcript_stream_windows_forwarded_samples_range"),
        CheckConstraint("final_segment_count >= 0", name="ck_transcript_stream_windows_final_segment_count_nonnegative"),
        CheckConstraint("text_digest IS NULL OR text_digest ~ '^[0-9a-f]{64}$'", name="ck_transcript_stream_windows_digest_canonical"),
        CheckConstraint("recovery_audio_expires_at IS NULL OR recovery_audio_stored_at IS NOT NULL", name="ck_transcript_stream_windows_recovery_expiry_shape"),
        UniqueConstraint("session_id", "window_no", name="uq_transcript_stream_windows_session_window"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_stream_sessions.id", ondelete="CASCADE"), nullable=False)
    window_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source_start_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_end_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    forwarded_sample_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    status: Mapped[TranscriptStreamWindowStatus] = mapped_column(Enum(TranscriptStreamWindowStatus), nullable=False, default=TranscriptStreamWindowStatus.active)
    final_segment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    turns_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recovery_audio_vault_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    recovery_audio_size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recovery_audio_stored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovery_audio_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    session: Mapped[TranscriptStreamSession] = relationship(back_populates="windows")


class TranscriptStreamDelivery(Base):
    """Durable idempotency/dispatch claim for a single forwarded PCM interval."""

    __tablename__ = "transcript_stream_deliveries"
    __table_args__ = (
        CheckConstraint("source_sample_offset >= 0", name="ck_transcript_stream_deliveries_offset_nonnegative"),
        CheckConstraint("sample_count BETWEEN 1 AND 16000", name="ck_transcript_stream_deliveries_sample_count_range"),
        CheckConstraint("window_no >= 0", name="ck_transcript_stream_deliveries_window_nonnegative"),
        CheckConstraint("provider_sample_start >= 0 AND provider_sample_end > provider_sample_start", name="ck_transcript_stream_deliveries_provider_offsets_ordered"),
        CheckConstraint("pcm_digest ~ '^[0-9a-f]{64}$'", name="ck_transcript_stream_deliveries_pcm_digest_canonical"),
        UniqueConstraint("session_id", "source_sample_offset", name="uq_transcript_stream_deliveries_session_source_offset"),
        Index("ix_transcript_stream_deliveries_session_window", "session_id", "window_no", "source_sample_offset"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_stream_sessions.id", ondelete="CASCADE"), nullable=False)
    window_no: Mapped[int] = mapped_column(Integer, nullable=False)
    source_sample_offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False)
    pcm_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_sample_start: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider_sample_end: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider_attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_attempts.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[TranscriptStreamDeliveryStatus] = mapped_column(Enum(TranscriptStreamDeliveryStatus), nullable=False, default=TranscriptStreamDeliveryStatus.authorized)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    session: Mapped[TranscriptStreamSession] = relationship(back_populates="deliveries")


class PostConsultationDictation(Base):
    __tablename__ = "post_consultation_dictations"
    __table_args__ = (UniqueConstraint("transcript_id", name="uq_post_consultation_dictations_transcript"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transcripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    combined_edited_text_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_combined_text_user_edited: Mapped[bool] = mapped_column(default=False, nullable=False)
    latest_appended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    transcript: Mapped[Transcript] = relationship(back_populates="post_consultation_dictation")
    owner: Mapped[User] = relationship(back_populates="post_consultation_dictations")
    team: Mapped[Team] = relationship(back_populates="post_consultation_dictations")
    segments: Mapped[list["PostConsultationDictationSegment"]] = relationship(
        back_populates="dictation",
        cascade="all, delete-orphan",
        order_by="PostConsultationDictationSegment.sequence_no.asc()",
    )


class PostConsultationDictationSegment(Base):
    __tablename__ = "post_consultation_dictation_segments"
    __table_args__ = (
        UniqueConstraint(
            "post_consultation_dictation_id",
            "sequence_no",
            name="uq_post_consultation_dictation_segments_sequence",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    post_consultation_dictation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("post_consultation_dictations.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    asr_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    dictation: Mapped[PostConsultationDictation] = relationship(back_populates="segments")
    owner: Mapped[User] = relationship(back_populates="post_consultation_dictation_segments")
    team: Mapped[Team] = relationship(back_populates="post_consultation_dictation_segments")


class TranscriptVersion(Base):
    __tablename__ = "transcript_versions"
    __table_args__ = (
        UniqueConstraint("transcript_id", "version_no", name="uq_transcript_version_number"),
        UniqueConstraint("id", "transcript_id", name="uq_transcript_versions_id_root"),
        Index("ix_transcript_versions_transcript_content_digest", "transcript_id", "content_digest", "version_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    # Owner-keyed HMAC of the trimmed transcript text; NULL for legacy versions.
    content_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    has_content: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # NULL: legacy
    structured_turns_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_turns_schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    transcript: Mapped[Transcript] = relationship(back_populates="versions")
    redaction_runs: Mapped[list["RedactionRun"]] = relationship(
        back_populates="transcript_version",
        cascade="all, delete-orphan",
    )
    detected_pii_dismissals: Mapped[list["DetectedPiiDismissal"]] = relationship(
        back_populates="transcript_version",
        cascade="all, delete-orphan",
    )
    clinical_entity_runs: Mapped[list["ClinicalEntityRun"]] = relationship(
        back_populates="transcript_version",
        cascade="all, delete-orphan",
    )
    materialization_split_batches: Mapped[list["ConsultationSplitBatch"]] = relationship(
        back_populates="materialization_transcript_version",
        foreign_keys="ConsultationSplitBatch.materialization_transcript_version_id",
        passive_deletes="all",
    )


class RedactionRun(Base):
    __tablename__ = "redaction_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id"), nullable=False)
    transcript_version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_versions.id"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    status: Mapped[RedactionRunStatus] = mapped_column(
        Enum(RedactionRunStatus),
        default=RedactionRunStatus.succeeded,
        nullable=False,
    )
    redacted_text_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    mapping_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    api_provider: Mapped[str] = mapped_column(String(64), nullable=False)
    api_model_or_version: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    transcript: Mapped[Transcript] = relationship(back_populates="redaction_runs")
    transcript_version: Mapped[TranscriptVersion] = relationship(back_populates="redaction_runs")
    entities: Mapped[list["RedactionEntity"]] = relationship(
        back_populates="redaction_run",
        cascade="all, delete-orphan",
    )
    generated_documents: Mapped[list["GeneratedDocument"]] = relationship(back_populates="redaction_run")


class RedactionEntity(Base):
    __tablename__ = "redaction_entities"
    __table_args__ = (
        UniqueConstraint("redaction_run_id", "entity_order", name="uq_redaction_entity_order"),
        UniqueConstraint("redaction_run_id", "placeholder", name="uq_redaction_entity_placeholder"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    redaction_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("redaction_runs.id"), nullable=False)
    entity_order: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(255), nullable=False)
    placeholder: Mapped[str] = mapped_column(String(64), nullable=False)
    original_value_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    redaction_run: Mapped[RedactionRun] = relationship(back_populates="entities")


class DetectedPiiDismissal(Base):
    """An owner decision to unredact one detected source occurrence.

    The decision stores an encrypted copy of the exact source occurrence and
    immutable source coordinates.  It therefore survives a rerun for the same
    transcript version only when the detector still identifies that exact
    occurrence; it cannot silently apply to a new transcript version.
    """

    __tablename__ = "detected_pii_dismissals"
    __table_args__ = (
        UniqueConstraint(
            "transcript_version_id",
            "source_start_index",
            "source_end_index",
            name="uq_detected_pii_dismissal_source_span",
        ),
        CheckConstraint("source_start_index >= 0", name="ck_detected_pii_dismissal_start_nonnegative"),
        CheckConstraint("source_end_index > source_start_index", name="ck_detected_pii_dismissal_span_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False
    )
    transcript_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcript_versions.id", ondelete="CASCADE"), nullable=False
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    source_start_index: Mapped[int] = mapped_column(Integer, nullable=False)
    source_end_index: Mapped[int] = mapped_column(Integer, nullable=False)
    source_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    transcript_version: Mapped[TranscriptVersion] = relationship(back_populates="detected_pii_dismissals")


class TranscriptManualPiiEntity(Base):
    __tablename__ = "transcript_manual_pii_entities"
    __table_args__ = (
        UniqueConstraint("transcript_id", "entity_type", "normalized_value_hash", name="uq_transcript_manual_pii_entity_value"),
        CheckConstraint("occurrence_count > 0", name="ck_transcript_manual_pii_occurrence_count_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transcripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(255), nullable=False)
    original_value_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    transcript: Mapped[Transcript] = relationship(back_populates="manual_pii_entities")
    owner: Mapped[User] = relationship(back_populates="manual_pii_entities")
    team: Mapped[Team] = relationship()


class TemplateSuggestionJob(Base):
    __tablename__ = "template_suggestion_jobs"
    __table_args__ = (
        Index("ix_template_suggestion_jobs_transcript", "transcript_id"),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL AND completed_at IS NULL) OR "
            "(status = 'processing' AND started_at IS NOT NULL AND completed_at IS NULL) OR "
            "(status IN ('completed', 'failed') AND completed_at IS NOT NULL)",
            name="ck_template_suggestion_jobs_state_timestamps",
        ),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_template_suggestion_jobs_error_code_length"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    backup_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True)
    backup_provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_request_payload_json_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False
    )
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    status: Mapped[TemplateSuggestionStatus] = mapped_column(Enum(TemplateSuggestionStatus), nullable=False)
    excerpt_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    excerpt_turns_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidates_snapshot_json: Mapped[list] = mapped_column(JSON, nullable=False)
    selected_template_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    suggestion_result_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id"), nullable=True)
    model_used: Mapped[str | None] = mapped_column(String(255), nullable=True)
    llm_adapter_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    llm_provider_config_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    worker_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    transcript: Mapped[Transcript] = relationship(back_populates="template_suggestion_jobs")


class TranscriptIngestionJob(Base):
    __tablename__ = "transcript_ingestion_jobs"
    __table_args__ = (
        UniqueConstraint("transcript_id", "chunk_sequence_no", name="uq_transcript_ingestion_job_chunk_sequence"),
        UniqueConstraint("transcript_id", "request_idempotency_key", name="uq_transcript_ingestion_jobs_request_idempotency"),
        CheckConstraint("active_attempt_number >= 1", name="ck_transcript_ingestion_jobs_active_attempt_positive"),
        CheckConstraint("automatic_retry_count >= 0", name="ck_transcript_ingestion_jobs_automatic_retry_nonnegative"),
        CheckConstraint(
            "(source_audio_blob IS NULL AND source_audio_vault_ref IS NULL) OR source_audio_expires_at IS NOT NULL",
            name="ck_transcript_ingestion_jobs_source_expiry",
        ),
        CheckConstraint(
            "source_audio_expired_at IS NULL OR source_audio_expires_at IS NOT NULL",
            name="ck_transcript_ingestion_jobs_expired_has_deadline",
        ),
        Index(
            "ix_transcript_ingestion_jobs_source_audio_expiry",
            "source_audio_expires_at",
            postgresql_where=text("source_audio_vault_ref IS NOT NULL OR source_audio_blob IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_stream_window_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("transcript_stream_windows.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    capture_settings_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(
            "transcript_capture_settings.id", ondelete="SET NULL",
            name="fk_transcript_ingestion_jobs_capture_settings_id",
        ), nullable=True,
    )
    job_kind: Mapped[TranscriptIngestionJobKind] = mapped_column(Enum(TranscriptIngestionJobKind), nullable=False)
    chunk_sequence_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    request_idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    active_attempt_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    automatic_retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stt_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    stt_provider_preset: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stt_adapter_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stt_base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    stt_transcribe_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_model_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stt_language_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_file_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_response_text_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_segments_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_segment_text_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_segment_start_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_segment_end_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_segment_speaker_field: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_extra_form_fields_json: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    stt_diarisation_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    stt_diarization_batch_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    stt_diarization_field_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stt_diarization_on_value: Mapped[str] = mapped_column(String(64), default="true", server_default="true", nullable=False)
    stt_diarization_off_value: Mapped[str] = mapped_column(String(64), default="false", server_default="false", nullable=False)
    status: Mapped[TranscriptIngestionJobStatus] = mapped_column(
        Enum(TranscriptIngestionJobStatus),
        default=TranscriptIngestionJobStatus.queued,
        nullable=False,
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_audio_blob: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    source_audio_vault_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_audio_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_audio_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_audio_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_audio_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    declared_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    result_text_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_turns_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    worker_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    transcript: Mapped[Transcript] = relationship(back_populates="ingestion_jobs")


class TranscriptAudioCleanupJob(Base):
    __tablename__ = "transcript_audio_cleanup_jobs"
    __table_args__ = (
        UniqueConstraint("secret_ref", name="uq_transcript_audio_cleanup_job_secret_ref"),
        CheckConstraint("attempt_count >= 0", name="ck_transcript_audio_cleanup_attempt_count_nonnegative"),
        Index("ix_transcript_audio_cleanup_jobs_next_attempt_at", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    secret_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class ProviderSecretCleanupJob(Base):
    """Durable, FK-free cleanup intent for a retired Vault provider secret."""

    __tablename__ = "provider_secret_cleanup_jobs"
    __table_args__ = (
        UniqueConstraint("secret_ref", name="uq_provider_secret_cleanup_job_secret_ref"),
        CheckConstraint("attempt_count >= 0", name="ck_provider_secret_cleanup_attempt_count_nonnegative"),
        Index("ix_provider_secret_cleanup_jobs_next_attempt_at", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    secret_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    kind: Mapped[ProviderSecretCleanupKind] = mapped_column(Enum(ProviderSecretCleanupKind), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class ConsultationSplitAnalysis(Base):
    """Source-bound split proposal; runtime lifecycle rules are added in Slice 2B."""

    __tablename__ = "consultation_split_analyses"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "transcript_id", "source_fingerprint", name="uq_consultation_split_analyses_owner_source"),
        CheckConstraint("source_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_consultation_split_analyses_source_fingerprint_canonical"),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_consultation_split_analyses_error_code_length"),
        Index("ix_consultation_split_analyses_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_analyses_retention", "retention_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    backup_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True)
    backup_provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    transcript_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_versions.id"), nullable=True)
    redaction_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("redaction_runs.id"), nullable=True)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidate_template_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposal_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[ConsultationSplitAnalysisStatus] = mapped_column(
        Enum(ConsultationSplitAnalysisStatus),
        default=ConsultationSplitAnalysisStatus.queued,
        nullable=False,
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    owner: Mapped[User] = relationship(back_populates="consultation_split_analyses")
    team: Mapped[Team] = relationship(back_populates="consultation_split_analyses")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_analyses")
    transcript_version: Mapped[TranscriptVersion | None] = relationship(foreign_keys=[transcript_version_id])
    redaction_run: Mapped[RedactionRun | None] = relationship(foreign_keys=[redaction_run_id])
    # A logical Generate action can be created before its reusable analysis is
    # available.  If that analysis is removed independently, preserve the
    # intent's idempotency and encrypted selection snapshot under its
    # transcript root rather than deleting the intent with it.
    intents: Mapped[list["ConsultationSplitIntent"]] = relationship(
        back_populates="analysis",
        passive_deletes=True,
    )
    drafts: Mapped[list["ConsultationSplitDraft"]] = relationship(back_populates="analysis", cascade="all, delete-orphan")
    # A confirmed batch is immutable provenance.  It is rooted directly at the
    # transcript, not owned by a disposable analysis row.
    batches: Mapped[list["ConsultationSplitBatch"]] = relationship(back_populates="analysis")
    executions: Mapped[list["ConsultationSplitExecution"]] = relationship(back_populates="analysis", cascade="all, delete-orphan")


class ConsultationSplitIntent(Base):
    """One durable owner Generate action and its optional one-note consumption.

    The encrypted snapshot carries the selected template/version and ordinary
    generation configuration.  It intentionally has no live template or
    template-version foreign key: later template deletion must not erase the
    selected-at-submit snapshot.
    """

    __tablename__ = "consultation_split_intents"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id",
            "client_idempotency_key",
            name="uq_consultation_split_intents_owner_idempotency_key",
        ),
        CheckConstraint(
            "problem_plan_id IS NULL OR (intent_kind = 'problem_suggestion' AND problem_plan_revision IS NOT NULL AND problem_plan_revision >= 0) OR (intent_kind = 'problem_plan_create' AND problem_plan_revision IS NOT NULL AND problem_plan_revision >= 1)",
            name="ck_consultation_split_intents_plan_revision",
        ),
        CheckConstraint("intent_kind IN ('legacy_generate', 'problem_suggestion', 'problem_plan_create')", name="ck_consultation_split_intents_kind"),
        Index("ix_consultation_split_intents_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_intents_retention", "retention_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_consultation_split_intents_owner_user"),
        nullable=False,
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("teams.id", name="fk_consultation_split_intents_team"),
        nullable=False,
    )
    transcript_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transcripts.id", ondelete="CASCADE", name="fk_consultation_split_intents_transcript"),
        nullable=False,
    )
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "consultation_split_analyses.id",
            ondelete="SET NULL",
            name="fk_consultation_split_intents_analysis",
        ),
        nullable=True,
    )
    problem_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("consultation_problem_plans.id", ondelete="SET NULL", name="fk_consultation_split_intents_problem_plan"),
        nullable=True,
    )
    problem_plan_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    intent_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="legacy_generate")
    generated_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "generated_documents.id",
            ondelete="SET NULL",
            name="fk_consultation_split_intents_generated_document",
        ),
        nullable=True,
        unique=True,
    )
    client_idempotency_key: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    manual_review_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    generation_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[ConsultationSplitIntentStatus] = mapped_column(
        Enum(ConsultationSplitIntentStatus, name="consultationsplitintentstatus"),
        default=ConsultationSplitIntentStatus.analysis_pending,
        nullable=False,
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[User] = relationship(back_populates="consultation_split_intents")
    team: Mapped[Team] = relationship(back_populates="consultation_split_intents")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_intents")
    analysis: Mapped[ConsultationSplitAnalysis | None] = relationship(back_populates="intents")
    generated_document: Mapped["GeneratedDocument | None"] = relationship(
        back_populates="consultation_split_intent",
    )
    batch: Mapped["ConsultationSplitBatch | None"] = relationship(back_populates="intent", uselist=False)


class ConsultationSplitDraft(Base):
    __tablename__ = "consultation_split_drafts"
    __table_args__ = (
        # A source-bound analysis owns one durable review draft.  Terminal and
        # stale drafts remain provenance, so this is deliberately not a
        # partial ``active``-only constraint.
        UniqueConstraint("analysis_id", name="uq_consultation_split_drafts_analysis"),
        CheckConstraint("source_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_consultation_split_drafts_source_fingerprint_canonical"),
        Index("ix_consultation_split_drafts_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_drafts_retention", "retention_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    analysis_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_analyses.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ConsultationSplitDraftStatus] = mapped_column(
        Enum(ConsultationSplitDraftStatus),
        default=ConsultationSplitDraftStatus.active,
        nullable=False,
    )
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    analysis: Mapped[ConsultationSplitAnalysis] = relationship(back_populates="drafts")
    owner: Mapped[User] = relationship(back_populates="consultation_split_drafts")
    team: Mapped[Team] = relationship(back_populates="consultation_split_drafts")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_drafts")
    topics: Mapped[list["ConsultationSplitDraftTopic"]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="ConsultationSplitDraftTopic.topic_order.asc()",
    )


class ConsultationSplitDraftTopic(Base):
    __tablename__ = "consultation_split_draft_topics"
    __table_args__ = (
        UniqueConstraint("draft_id", "topic_uuid", name="uq_consultation_split_draft_topics_topic"),
        UniqueConstraint("draft_id", "topic_order", name="uq_consultation_split_draft_topics_order"),
        CheckConstraint("topic_order BETWEEN 0 AND 5", name="ck_consultation_split_draft_topics_order_range"),
        CheckConstraint(
            "is_primary IS FALSE OR disposition = 'separate_note'",
            name="ck_consultation_split_draft_topics_primary_disposition",
        ),
        Index(
            "uq_consultation_split_draft_topics_one_primary",
            "draft_id",
            unique=True,
            postgresql_where=text("is_primary IS TRUE"),
        ),
        Index("ix_consultation_split_draft_topics_transcript", "transcript_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    draft_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_drafts.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    topic_uuid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    topic_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    disposition: Mapped[ConsultationSplitTopicDisposition] = mapped_column(Enum(ConsultationSplitTopicDisposition), nullable=False)
    template_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("templates.id", ondelete="SET NULL"), nullable=True)
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("template_versions.id", ondelete="SET NULL"), nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    draft: Mapped[ConsultationSplitDraft] = relationship(back_populates="topics")
    owner: Mapped[User] = relationship(back_populates="consultation_split_draft_topics")
    team: Mapped[Team] = relationship(back_populates="consultation_split_draft_topics")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_draft_topics")
    template: Mapped[PromptTemplate | None] = relationship(foreign_keys=[template_id])
    template_version: Mapped[PromptTemplateVersion | None] = relationship(foreign_keys=[template_version_id])


class ConsultationProblemPlan(Base):
    """One owner-encrypted, source-independent living problem plan per root."""

    __tablename__ = "consultation_problem_plans"
    __table_args__ = (
        UniqueConstraint("transcript_id", name="uq_consultation_problem_plans_transcript"),
        CheckConstraint("revision >= 0", name="ck_consultation_problem_plans_revision_nonnegative"),
        CheckConstraint("last_operation_base_revision IS NULL OR last_operation_base_revision >= 0", name="ck_consultation_problem_plans_operation_base_revision"),
        CheckConstraint("suggestion_status IS NULL OR suggestion_status IN ('queued', 'processing', 'ready', 'failed')", name="ck_consultation_problem_plans_suggestion_status"),
        Index("ix_consultation_problem_plans_retention", "retention_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", name="fk_consultation_problem_plans_owner_user"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", name="fk_consultation_problem_plans_team"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE", name="fk_consultation_problem_plans_transcript"), nullable=False)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    manual_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    plan_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    last_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    last_operation_base_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_operation_receipt_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggestion_intent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_intents.id", ondelete="SET NULL", name="fk_consultation_problem_plans_suggestion_intent", use_alter=True), nullable=True)
    suggestion_analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_analyses.id", ondelete="SET NULL", name="fk_consultation_problem_plans_suggestion_analysis"), nullable=True)
    suggestion_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    suggestion_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    suggestion_base_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    owner: Mapped[User] = relationship(back_populates="consultation_problem_plans")
    team: Mapped[Team] = relationship(back_populates="consultation_problem_plans")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_problem_plan")
    batches: Mapped[list["ConsultationSplitBatch"]] = relationship(back_populates="problem_plan")


class ConsultationSplitBatch(Base):
    __tablename__ = "consultation_split_batches"
    __table_args__ = (
        UniqueConstraint("intent_id", name="uq_consultation_split_batches_intent"),
        CheckConstraint(
            "(analysis_id IS NOT NULL AND problem_plan_id IS NULL) OR (analysis_id IS NULL AND problem_plan_id IS NOT NULL)",
            name="ck_consultation_split_batches_one_lineage",
        ),
        CheckConstraint(
            "(problem_plan_id IS NULL AND problem_plan_revision IS NULL) OR (problem_plan_id IS NOT NULL AND problem_plan_revision IS NOT NULL AND problem_plan_revision >= 1)",
            name="ck_consultation_split_batches_plan_revision",
        ),
        CheckConstraint("source_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_consultation_split_batches_source_fingerprint_canonical"),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_consultation_split_batches_error_code_length"),
        Index("ix_consultation_split_batches_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_batches_retention", "retention_expires_at"),
        Index("ix_split_batches_checker_selection_config", "hallucination_check_selection_config_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    backup_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True)
    backup_provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_check_selection_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_check_selection_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="RESTRICT"), nullable=True
    )

    intent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        # This edge completes a transcript-owned provenance cycle through the
        # optional one-note document link. It remains a real RESTRICT FK; the
        # DDL hint only lets SQLAlchemy order metadata teardown safely.
        ForeignKey(
            "consultation_split_intents.id",
            name="fk_consultation_split_batches_intent",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        nullable=True,
    )
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_analyses.id", ondelete="RESTRICT", name="fk_consultation_split_batches_analysis"), nullable=True)
    problem_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("consultation_problem_plans.id", ondelete="CASCADE", name="fk_consultation_split_batches_problem_plan"), nullable=True
    )
    problem_plan_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    # Confirmation binds even source-only batches to an immutable, possibly
    # empty current-draft version. This supplies the non-null document lineage
    # without claiming that analysis used transcript text or a redaction run.
    materialization_transcript_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transcript_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmed_plan_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    clinical_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    source_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    template_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    pii_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    provider_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    note_options_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[ConsultationSplitBatchStatus] = mapped_column(
        Enum(ConsultationSplitBatchStatus),
        default=ConsultationSplitBatchStatus.generation_queued,
        nullable=False,
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_status: Mapped[ConsultationSplitVerificationStatus] = mapped_column(
        Enum(ConsultationSplitVerificationStatus),
        default=ConsultationSplitVerificationStatus.pending,
        nullable=False,
    )
    # These values are deliberately safe lifecycle metadata, never provider
    # reasoning, response text, patch details, or source content.
    verification_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_correction_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    analysis: Mapped[ConsultationSplitAnalysis | None] = relationship(back_populates="batches")
    problem_plan: Mapped["ConsultationProblemPlan | None"] = relationship(back_populates="batches")
    intent: Mapped[ConsultationSplitIntent | None] = relationship(back_populates="batch")
    owner: Mapped[User] = relationship(back_populates="consultation_split_batches")
    team: Mapped[Team] = relationship(back_populates="consultation_split_batches")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_batches")
    materialization_transcript_version: Mapped[TranscriptVersion | None] = relationship(
        back_populates="materialization_split_batches",
        foreign_keys=[materialization_transcript_version_id],
    )
    topics: Mapped[list["ConsultationSplitBatchTopic"]] = relationship(
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="ConsultationSplitBatchTopic.topic_order.asc()",
    )
    executions: Mapped[list["ConsultationSplitExecution"]] = relationship(back_populates="batch", cascade="all, delete-orphan")


class ConsultationSplitBatchTopic(Base):
    __tablename__ = "consultation_split_batch_topics"
    __table_args__ = (
        UniqueConstraint("batch_id", "topic_uuid", name="uq_consultation_split_batch_topics_topic"),
        UniqueConstraint("batch_id", "topic_order", name="uq_consultation_split_batch_topics_order"),
        UniqueConstraint("id", "topic_uuid", name="uq_consultation_split_batch_topics_membership"),
        CheckConstraint("topic_order BETWEEN 0 AND 5", name="ck_consultation_split_batch_topics_order_range"),
        CheckConstraint(
            "is_primary IS FALSE OR disposition = 'separate_note'",
            name="ck_consultation_split_batch_topics_primary_disposition",
        ),
        Index(
            "uq_consultation_split_batch_topics_one_primary",
            "batch_id",
            unique=True,
            postgresql_where=text("is_primary IS TRUE"),
        ),
        Index("ix_consultation_split_batch_topics_transcript", "transcript_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_batches.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    topic_uuid: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    title_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    topic_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    disposition: Mapped[ConsultationSplitTopicDisposition] = mapped_column(Enum(ConsultationSplitTopicDisposition), nullable=False)
    template_snapshot_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    batch: Mapped[ConsultationSplitBatch] = relationship(back_populates="topics")
    owner: Mapped[User] = relationship(back_populates="consultation_split_batch_topics")
    team: Mapped[Team] = relationship(back_populates="consultation_split_batch_topics")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_batch_topics")
    outcome: Mapped["ConsultationSplitTopicOutcome | None"] = relationship(
        back_populates="batch_topic",
        uselist=False,
        cascade="all, delete-orphan",
    )
    generated_documents: Mapped[list["GeneratedDocument"]] = relationship(
        back_populates="consultation_split_batch_topic"
    )


class ConsultationSplitTopicOutcome(Base):
    __tablename__ = "consultation_split_topic_outcomes"
    __table_args__ = (
        UniqueConstraint("batch_topic_id", name="uq_consultation_split_topic_outcomes_batch_topic"),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_consultation_split_topic_outcomes_error_code_length"),
        Index("ix_consultation_split_topic_outcomes_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_topic_outcomes_retention", "retention_expires_at"),
        Index("ix_consultation_split_topic_outcomes_accepted_execution", "accepted_execution_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch_topic_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_batch_topics.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[ConsultationSplitTopicOutcomeStatus] = mapped_column(
        Enum(ConsultationSplitTopicOutcomeStatus),
        default=ConsultationSplitTopicOutcomeStatus.pending,
        nullable=False,
    )
    output_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The accepted provider output is immutable.  A bundled checker writes a
    # separate owner-encrypted candidate only after its exact patch validates.
    verified_output_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepted_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("consultation_split_executions.id", ondelete="SET NULL"),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    batch_topic: Mapped[ConsultationSplitBatchTopic] = relationship(back_populates="outcome")
    owner: Mapped[User] = relationship(back_populates="consultation_split_topic_outcomes")
    team: Mapped[Team] = relationship(back_populates="consultation_split_topic_outcomes")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_topic_outcomes")
    accepted_execution: Mapped["ConsultationSplitExecution | None"] = relationship(
        foreign_keys=[accepted_execution_id]
    )


class ConsultationSplitExecution(Base):
    __tablename__ = "consultation_split_executions"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'analysis' AND analysis_id IS NOT NULL AND batch_id IS NULL) OR "
            "(kind IN ('generation', 'verification') AND analysis_id IS NULL AND batch_id IS NOT NULL)",
            name="ck_consultation_split_executions_kind_parent",
        ),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_consultation_split_executions_error_code_length"),
        CheckConstraint("provider_error_code IS NULL OR char_length(provider_error_code) <= 128", name="ck_consultation_split_executions_provider_error_code_length"),
        CheckConstraint("provider_http_status IS NULL OR provider_http_status BETWEEN 100 AND 599", name="ck_consultation_split_executions_provider_http_status_range"),
        CheckConstraint("attempt_no >= 1", name="ck_consultation_split_executions_attempt_no_positive"),
        CheckConstraint("input_token_count IS NULL OR input_token_count >= 0", name="ck_consultation_split_executions_input_token_count_nonnegative"),
        CheckConstraint("output_token_count IS NULL OR output_token_count >= 0", name="ck_consultation_split_executions_output_token_count_nonnegative"),
        CheckConstraint("total_token_count IS NULL OR total_token_count >= 0", name="ck_consultation_split_executions_total_token_count_nonnegative"),
        Index(
            "uq_consultation_split_executions_analysis_kind_attempt",
            "analysis_id",
            "kind",
            "attempt_no",
            unique=True,
            postgresql_where=text("analysis_id IS NOT NULL"),
        ),
        Index(
            "uq_consultation_split_executions_batch_kind_attempt",
            "batch_id",
            "kind",
            "attempt_no",
            unique=True,
            postgresql_where=text("batch_id IS NOT NULL"),
        ),
        Index("ix_consultation_split_executions_transcript_status", "transcript_id", "status"),
        Index("ix_consultation_split_executions_retention", "retention_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    backup_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True)
    backup_provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

    analysis_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_analyses.id", ondelete="CASCADE"), nullable=True)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("consultation_split_batches.id", ondelete="CASCADE"), nullable=True)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    # Passive rows predate the provider-config retention boundary.  Production
    # queueing requires this value, while terminal rows may be detached when a
    # config is deleted so they do not retain a live configuration reference.
    llm_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[ConsultationSplitExecutionKind] = mapped_column(Enum(ConsultationSplitExecutionKind), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[ConsultationSplitExecutionStatus] = mapped_column(
        Enum(ConsultationSplitExecutionStatus),
        default=ConsultationSplitExecutionStatus.queued,
        nullable=False,
    )
    provider_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    provider_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_payload_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    recoverable_response_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_token_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_token_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_token_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    analysis: Mapped[ConsultationSplitAnalysis | None] = relationship(back_populates="executions")
    batch: Mapped[ConsultationSplitBatch | None] = relationship(back_populates="executions")
    owner: Mapped[User] = relationship(back_populates="consultation_split_executions")
    team: Mapped[Team] = relationship(back_populates="consultation_split_executions")
    transcript: Mapped[Transcript] = relationship(back_populates="consultation_split_executions")
    llm_config: Mapped[TeamLlmConfig | None] = relationship(back_populates="consultation_split_executions", foreign_keys=[llm_config_id])
    provider_attempt: Mapped["ProviderAttempt | None"] = relationship(
        primaryjoin="and_(ConsultationSplitExecution.id == ProviderAttempt.consultation_split_execution_id, ProviderAttempt.backup_of_attempt_id.is_(None))",
        back_populates="consultation_split_execution", uselist=False,
    )
    provider_usage_events: Mapped[list["ProviderUsageEvent"]] = relationship(
        back_populates="consultation_split_execution",
    )


class GeneratedDocument(Base):
    __tablename__ = "generated_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["consultation_split_batch_topic_id", "consultation_split_topic_uuid"],
            ["consultation_split_batch_topics.id", "consultation_split_batch_topics.topic_uuid"],
            name="fk_generated_documents_consultation_split_batch_topic",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["transcript_version_id", "transcript_id"],
            ["transcript_versions.id", "transcript_versions.transcript_id"],
            name="fk_generated_documents_transcript_version_root",
        ),
        ForeignKeyConstraint(
            ["mdt_patient_source_snapshot_id", "transcript_id"],
            ["mdt_patient_source_snapshots.id", "mdt_patient_source_snapshots.transcript_id"],
            name="fk_generated_documents_mdt_snapshot_root",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "regeneration_lineage_id",
            "regeneration_revision_no",
            name="uq_generated_documents_regeneration_lineage_revision",
        ),
        Index("ix_generated_documents_checker_selection_config", "hallucination_check_selection_config_id"),
        Index("ix_generated_documents_mdt_patient_source_snapshot", "mdt_patient_source_snapshot_id"),
        CheckConstraint(
            "(consultation_split_batch_topic_id IS NULL) = (consultation_split_topic_uuid IS NULL)",
            name="ck_generated_documents_consultation_split_membership",
        ),
        CheckConstraint(
            "(transcript_version_id IS NOT NULL AND mdt_patient_source_snapshot_id IS NULL) OR "
            "(transcript_version_id IS NULL AND mdt_patient_source_snapshot_id IS NOT NULL)",
            name="ck_generated_documents_exactly_one_source",
        ),
        CheckConstraint(
            "regeneration_revision_no >= 1",
            name="ck_generated_documents_regeneration_revision_positive",
        ),
        CheckConstraint(
            "mdt_content_revision >= 1 AND "
            "(mdt_reviewed_revision IS NULL OR mdt_reviewed_revision <= mdt_content_revision) AND "
            "(mdt_copied_revision IS NULL OR mdt_copied_revision <= mdt_content_revision)",
            name="ck_generated_documents_mdt_review_revisions",
        ),
        Index("ix_generated_documents_regeneration_parent", "parent_generated_document_id"),
        Index("ix_generated_documents_regeneration_lineage", "regeneration_lineage_id"),
        Index(
            "ix_generated_documents_consultation_split_batch_topic",
            "consultation_split_batch_topic_id",
        ),
        Index(
            "uq_generated_documents_active_regeneration_lineage",
            "regeneration_lineage_id",
            unique=True,
            postgresql_where=text(
                "regeneration_lineage_id IS NOT NULL "
                "AND status IN ('queued', 'processing')"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    backup_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="SET NULL"), nullable=True)
    backup_provider_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_check_selection_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_check_selection_config_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("team_llm_configs.id", ondelete="RESTRICT"), nullable=True
    )

    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id"), nullable=False)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id"), nullable=False)
    transcript_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_versions.id"), nullable=True)
    mdt_patient_source_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # MDT review markers point to an exact content revision. Copy/review event
    # timestamps and history are intentionally not retained.
    mdt_content_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    mdt_reviewed_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mdt_copied_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    redaction_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("redaction_runs.id"), nullable=True)
    consultation_split_batch_topic_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    consultation_split_topic_uuid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    parent_generated_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "generated_documents.id",
            name="fk_generated_documents_regeneration_parent",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    # New roots use their own ID. Legacy documents gain a lineage only when a
    # clinician requests a revision, so migration never rewrites content rows.
    regeneration_lineage_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    regeneration_revision_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    generator_type: Mapped[GeneratedDocumentGeneratorType] = mapped_column(
        Enum(GeneratedDocumentGeneratorType),
        default=GeneratedDocumentGeneratorType.template,
        nullable=False,
    )
    template_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("template_versions.id"), nullable=True)
    quick_action_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("quick_action_versions.id"), nullable=True)
    llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_template_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_quick_action_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    follow_up_prompt_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_snapshot_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_context_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    generation_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    working_note_mode_snapshot: Mapped[TranscriptWorkingNoteMode | None] = mapped_column(Enum(TranscriptWorkingNoteMode), nullable=True)
    dictation_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_steering_text_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    regeneration_source_output_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    freeform_working_note_snapshot_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_working_note_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    structured_section_definitions_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[GeneratedDocumentStatus] = mapped_column(
        Enum(GeneratedDocumentStatus),
        default=GeneratedDocumentStatus.queued,
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    document_mode: Mapped[TemplateMode] = mapped_column(Enum(TemplateMode), default=TemplateMode.freeform, nullable=False)
    original_output_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    edited_output_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    failed_provider_output_redacted_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_request_payload_json_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_check_debug_json_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_edited: Mapped[bool] = mapped_column(default=False, nullable=False)
    retention_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    model_used: Mapped[str | None] = mapped_column(String(255), nullable=True)
    llm_adapter_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_base_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    llm_provider_config_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    input_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Numeric(12, 6), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hallucination_check_status: Mapped[HallucinationCheckStatus] = mapped_column(
        Enum(HallucinationCheckStatus),
        default=HallucinationCheckStatus.not_applicable,
        nullable=False,
    )
    hallucination_check_llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    hallucination_check_model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    hallucination_check_provider_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    hallucination_check_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    hallucination_check_applied_edit_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    worker_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validated_draft_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    owner: Mapped[User] = relationship(back_populates="generated_documents")
    transcript: Mapped[Transcript] = relationship(back_populates="generated_documents")
    transcript_version: Mapped[TranscriptVersion | None] = relationship(foreign_keys=[transcript_version_id])
    redaction_run: Mapped[RedactionRun | None] = relationship(back_populates="generated_documents")
    template_version: Mapped[PromptTemplateVersion | None] = relationship(foreign_keys=[template_version_id])
    quick_action_version: Mapped[QuickActionVersion | None] = relationship(foreign_keys=[quick_action_version_id])
    consultation_split_batch_topic: Mapped[ConsultationSplitBatchTopic | None] = relationship(
        back_populates="generated_documents",
        foreign_keys=[consultation_split_batch_topic_id, consultation_split_topic_uuid],
    )
    parent_generated_document: Mapped["GeneratedDocument | None"] = relationship(
        remote_side=[id],
        foreign_keys=[parent_generated_document_id],
        back_populates="regenerated_documents",
    )
    regenerated_documents: Mapped[list["GeneratedDocument"]] = relationship(
        foreign_keys=[parent_generated_document_id],
        back_populates="parent_generated_document",
    )
    consultation_split_intent: Mapped[ConsultationSplitIntent | None] = relationship(
        back_populates="generated_document",
        uselist=False,
        passive_deletes=True,
    )
    provider_usage_events: Mapped[list["ProviderUsageEvent"]] = relationship(back_populates="generated_document")
    sections: Mapped[list["GeneratedDocumentSection"]] = relationship(
        back_populates="generated_document",
        cascade="all, delete-orphan",
        order_by="GeneratedDocumentSection.section_order.asc()",
    )


class GeneratedDocumentSection(Base):
    __tablename__ = "generated_document_sections"
    __table_args__ = (
        UniqueConstraint("generated_document_id", "section_key", name="uq_generated_document_sections_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    generated_document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("generated_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    section_key: Mapped[str] = mapped_column(String(64), nullable=False)
    section_label: Mapped[str] = mapped_column(String(255), nullable=False)
    section_order: Mapped[int] = mapped_column(Integer, nullable=False)
    original_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    edited_text_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    is_edited: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    generated_document: Mapped[GeneratedDocument] = relationship(back_populates="sections")


class ProviderUsageEvent(Base):
    __tablename__ = "provider_usage_events"
    __table_args__ = (
        Index("ix_provider_usage_events_split_execution", "consultation_split_execution_id"),
        Index(
            "uq_provider_usage_events_split_execution_completed",
            "consultation_split_execution_id",
            unique=True,
            postgresql_where=text(
                "consultation_split_execution_id IS NOT NULL AND event_type = 'completed'"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    generated_document_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("generated_documents.id", ondelete="SET NULL"),
        nullable=True,
    )
    consultation_split_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("consultation_split_executions.id", ondelete="SET NULL"),
        nullable=True,
    )
    transcript_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    llm_config_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    feature_type: Mapped[ProviderFeatureType] = mapped_column(Enum(ProviderFeatureType), nullable=False)
    event_type: Mapped[ProviderUsageEventType] = mapped_column(Enum(ProviderUsageEventType), nullable=False)
    provider_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Numeric(12, 6), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_error_code: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    team: Mapped[Team | None] = relationship(back_populates="provider_usage_events")
    owner: Mapped[User | None] = relationship(back_populates="provider_usage_events")
    generated_document: Mapped[GeneratedDocument | None] = relationship(back_populates="provider_usage_events")
    consultation_split_execution: Mapped[ConsultationSplitExecution | None] = relationship(
        back_populates="provider_usage_events",
    )


class UserQuotaPolicyEvent(Base):
    __tablename__ = "user_quota_policy_events"
    __table_args__ = (
        CheckConstraint("char_length(btrim(reason)) BETWEEN 1 AND 500", name="ck_user_quota_policy_events_reason_length"),
        CheckConstraint("expires_at IS NULL OR expires_at > effective_at", name="ck_user_quota_policy_events_expiry_after_effective"),
        CheckConstraint(
            "((event_type = 'grant' AND amount > 0 AND previous_limit IS NULL AND new_limit IS NULL) OR "
            "(event_type = 'reset' AND amount IS NULL AND previous_limit IS NULL AND new_limit IS NULL AND expires_at IS NULL) OR "
            "(event_type = 'limit_change' AND amount IS NULL AND expires_at IS NULL "
            "AND (previous_limit IS NULL OR previous_limit >= 0) "
            "AND (new_limit IS NULL OR new_limit >= 0) "
            "AND previous_limit IS DISTINCT FROM new_limit)) IS TRUE",
            name="ck_user_quota_policy_events_event_shape",
        ),
        CheckConstraint(
            "((event_type = 'grant' AND revoked_at IS NOT NULL AND revoker_user_id_snapshot IS NOT NULL "
            "AND revocation_operation_id IS NOT NULL AND revocation_reason_code IS NOT NULL "
            "AND char_length(btrim(revocation_reason)) BETWEEN 1 AND 500) OR "
            "(revoker_user_id IS NULL AND revoker_user_id_snapshot IS NULL AND revocation_operation_id IS NULL "
            "AND revoked_at IS NULL AND revocation_reason_code IS NULL AND revocation_reason IS NULL)) IS TRUE",
            name="ck_user_quota_policy_events_revocation_shape",
        ),
        UniqueConstraint(
            "operation_id",
            "target_user_id",
            "resource",
            "period",
            "event_type",
            name="uq_uqpe_operation_target_resource_period_type",
        ),
        Index("ix_user_quota_policy_events_target_created", "target_user_id", "created_at"),
        Index("ix_user_quota_policy_events_lookup", "target_user_id", "resource", "period", "effective_at"),
        Index(
            "ix_user_quota_policy_events_active_grant",
            "target_user_id",
            "resource",
            "period",
            "effective_at",
            "expires_at",
            postgresql_where=text("event_type = 'grant' AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    operation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_user_id_snapshot: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    revoker_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoker_user_id_snapshot: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    revocation_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True, nullable=True)
    event_type: Mapped[UserQuotaPolicyEventType] = mapped_column(Enum(UserQuotaPolicyEventType), nullable=False)
    resource: Mapped[QuotaResource] = mapped_column(Enum(QuotaResource), nullable=False)
    period: Mapped[QuotaPeriod] = mapped_column(Enum(QuotaPeriod), nullable=False)
    reason_code: Mapped[UserQuotaReasonCode] = mapped_column(Enum(UserQuotaReasonCode), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    previous_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    new_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revocation_reason_code: Mapped[UserQuotaReasonCode | None] = mapped_column(Enum(UserQuotaReasonCode), nullable=True)
    revocation_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    target_user: Mapped[User] = relationship(back_populates="quota_policy_events", foreign_keys=[target_user_id])
    actor: Mapped[User | None] = relationship(foreign_keys=[actor_user_id])
    revoker: Mapped[User | None] = relationship(foreign_keys=[revoker_user_id])


from app.provider_transport_schema import TRANSPORT_EVENTS_CONSTRAINT


class ProviderAttempt(Base):
    __tablename__ = "provider_attempts"
    __table_args__ = (
        CheckConstraint(TRANSPORT_EVENTS_CONSTRAINT, name="ck_provider_attempts_transport_events"),
        CheckConstraint("attempt_number >= 1", name="ck_provider_attempts_attempt_number_positive"),
        CheckConstraint("reserved_units > 0", name="ck_provider_attempts_reserved_units_positive"),
        CheckConstraint("settled_units IS NULL OR settled_units >= 0", name="ck_provider_attempts_settled_units_nonnegative"),
        CheckConstraint("reported_input_tokens IS NULL OR reported_input_tokens >= 0", name="ck_provider_attempts_reported_input_tokens_nonnegative"),
        CheckConstraint("reported_output_tokens IS NULL OR reported_output_tokens >= 0", name="ck_provider_attempts_reported_output_tokens_nonnegative"),
        CheckConstraint("reported_total_tokens IS NULL OR reported_total_tokens >= 0", name="ck_provider_attempts_reported_total_tokens_nonnegative"),
        CheckConstraint("stream_received_samples IS NULL OR stream_received_samples >= 0", name="ck_provider_attempts_stream_received_samples_nonnegative"),
        CheckConstraint("stream_authorized_samples IS NULL OR stream_authorized_samples > 0", name="ck_provider_attempts_stream_authorized_samples_positive"),
        CheckConstraint("measured_audio_seconds IS NULL OR measured_audio_seconds > 0", name="ck_provider_attempts_measured_audio_seconds_positive"),
        CheckConstraint("provider_http_status IS NULL OR provider_http_status BETWEEN 100 AND 599", name="ck_provider_attempts_provider_http_status_range"),
        CheckConstraint("error_code IS NULL OR char_length(error_code) <= 128", name="ck_provider_attempts_error_code_length"),
        CheckConstraint("provider_error_code IS NULL OR char_length(provider_error_code) <= 128", name="ck_provider_attempts_provider_error_code_length"),
        CheckConstraint(
            "((status = 'reserved' AND submitted_at IS NULL AND deadline_at IS NULL AND settled_at IS NULL "
            "AND cancelled_at IS NULL AND outcome IS NULL AND settlement_basis IS NULL AND settled_units IS NULL) OR "
            "(status = 'submitted' AND submitted_at IS NOT NULL AND deadline_at IS NOT NULL AND settled_at IS NULL "
            "AND cancelled_at IS NULL AND outcome IS NULL AND settlement_basis IS NULL AND settled_units IS NULL) OR "
            "(status = 'settled' AND submitted_at IS NOT NULL AND deadline_at IS NOT NULL AND settled_at IS NOT NULL "
            "AND cancelled_at IS NULL AND outcome IN ('succeeded', 'failed', 'unknown') "
            "AND settled_units IS NOT NULL AND settlement_basis IS NOT NULL) OR "
            "(status = 'cancelled' AND submitted_at IS NULL AND deadline_at IS NULL AND settled_at IS NULL "
            "AND cancelled_at IS NOT NULL AND outcome = 'cancelled' AND settlement_basis IS NULL AND settled_units IS NULL)) IS TRUE",
            name="ck_provider_attempts_state_shape",
        ),
        CheckConstraint(
            "reservation_valid_until > authorized_at",
            name="ck_provider_attempts_reservation_valid_after_authorized",
        ),
        CheckConstraint(
            "((settlement_basis = 'reported' AND resource = 'tokens' AND reported_total_tokens = settled_units) OR "
            "(settlement_basis = 'measured' AND resource = 'audio_seconds' AND measured_audio_seconds > 0) OR "
            "(settlement_basis = 'conservative_unknown' AND resource = 'tokens' AND reported_total_tokens IS NULL "
            "AND settled_units = reserved_units AND outcome = 'unknown') OR "
            "(settlement_basis = 'timeout_waived' AND resource = 'tokens' AND attempt_kind IN "
            "('llm_generation', 'llm_hallucination_check', 'llm_template_suggestion', "
            "'consultation_split_analysis', 'consultation_split_generation', 'consultation_split_verification') "
            "AND settled_units = 0 AND outcome = 'unknown') OR "
            "(settlement_basis = 'stream_authorized' AND resource = 'audio_seconds' "
            "AND attempt_kind = 'stt_deepgram_live_stream' AND measured_audio_seconds IS NULL "
            "AND settled_units = reserved_units AND outcome = 'unknown') OR "
            "(settlement_basis = 'stream_measured' AND resource = 'audio_seconds' "
            "AND attempt_kind = 'stt_deepgram_live_stream' AND measured_audio_seconds IS NULL "
            "AND stream_authorized_samples IS NOT NULL AND settled_units = ((stream_authorized_samples + 15999) / 16000) "
            "AND outcome = 'succeeded') OR settlement_basis IS NULL) IS TRUE",
            name="ck_provider_attempts_settlement_basis_shape",
        ),
        CheckConstraint(
            "((resource = 'tokens' AND measured_audio_seconds IS NULL) OR "
            "(resource = 'audio_seconds' AND reported_input_tokens IS NULL "
            "AND reported_output_tokens IS NULL AND reported_total_tokens IS NULL AND "
            "((attempt_kind = 'stt_deepgram_live_stream' AND measured_audio_seconds IS NULL "
            "AND stream_received_samples IS NOT NULL AND stream_authorized_samples IS NOT NULL "
            "AND reserved_units = ((stream_authorized_samples + 15999) / 16000)) OR "
            "(attempt_kind <> 'stt_deepgram_live_stream' AND measured_audio_seconds > 0 "
            "AND stream_received_samples IS NULL AND stream_authorized_samples IS NULL)))) IS TRUE",
            name="ck_provider_attempts_resource_payload_shape",
        ),
        CheckConstraint(
            "consultation_split_execution_id IS NULL OR "
            "(generated_document_id IS NULL AND transcript_ingestion_job_id IS NULL)",
            name="ck_provider_attempts_split_execution_source_shape",
        ),
        CheckConstraint(
            "((attempt_kind = 'stt_deepgram_live_stream' AND resource = 'audio_seconds' "
            "AND transcript_ingestion_job_id IS NULL AND generated_document_id IS NULL "
            "AND consultation_split_execution_id IS NULL) OR "
            "(attempt_kind <> 'stt_deepgram_live_stream' AND transcript_stream_session_id IS NULL "
            "AND stream_received_samples IS NULL AND stream_authorized_samples IS NULL)) IS TRUE",
            name="ck_provider_attempts_stream_source_shape",
        ),
        UniqueConstraint("correlation_id", "attempt_number", name="uq_provider_attempts_correlation_attempt"),
        UniqueConstraint("backup_of_attempt_id", name="uq_provider_attempts_backup_of"),
        UniqueConstraint("repair_of_attempt_id", name="uq_provider_attempts_repair_of"),
        CheckConstraint("repair_of_attempt_id IS NULL OR (backup_of_attempt_id IS NULL AND resource = 'tokens' AND attempt_kind = 'llm_generation' AND attempt_number = 1 AND correlation_id = repair_of_attempt_id AND id <> repair_of_attempt_id AND consultation_split_execution_id IS NULL AND transcript_ingestion_job_id IS NULL AND transcript_stream_session_id IS NULL)", name="ck_provider_attempts_repair_identity"),
        CheckConstraint("backup_of_attempt_id IS NULL OR (resource = 'tokens' AND attempt_number = 1 AND correlation_id = backup_of_attempt_id AND id <> backup_of_attempt_id)", name="ck_provider_attempts_backup_identity"),
        Index("uq_provider_attempts_split_execution", "consultation_split_execution_id", unique=True, postgresql_where=text("backup_of_attempt_id IS NULL")),
        Index("ix_provider_attempts_owner_resource_authorized", "owner_user_id", "resource", "authorized_at"),
        Index("ix_provider_attempts_active_reservations", "owner_user_id", "resource", "reservation_valid_until", postgresql_where=text("status = 'reserved'")),
        Index("ix_provider_attempts_submitted_deadline", "deadline_at", postgresql_where=text("status = 'submitted'")),
        Index("ix_provider_attempts_split_execution_status", "consultation_split_execution_id", "status"),
        Index("ix_provider_attempts_stream_session_status", "transcript_stream_session_id", "status"),
        Index("ix_provider_attempts_team_resource_settled", "team_id", "resource", "settled_at", postgresql_where=text("status = 'settled'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("teams.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    transcript_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="SET NULL"), nullable=True)
    transcript_ingestion_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_ingestion_jobs.id", ondelete="SET NULL"), nullable=True)
    transcript_stream_session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("transcript_stream_sessions.id", ondelete="SET NULL"), nullable=True)
    generated_document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("generated_documents.id", ondelete="SET NULL"), nullable=True)
    consultation_split_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("consultation_split_executions.id", ondelete="SET NULL"),
        nullable=True,
    )
    backup_of_attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_attempts.id", ondelete="CASCADE"), nullable=True)
    repair_of_attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_attempts.id", ondelete="CASCADE"), nullable=True)
    correlation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_kind: Mapped[AttemptKind] = mapped_column(Enum(AttemptKind), nullable=False)
    resource: Mapped[QuotaResource] = mapped_column(Enum(QuotaResource), nullable=False)
    status: Mapped[AttemptStatus] = mapped_column(Enum(AttemptStatus), nullable=False)
    outcome: Mapped[AttemptOutcome | None] = mapped_column(Enum(AttemptOutcome), nullable=True)
    settlement_basis: Mapped[ProviderSettlementBasis | None] = mapped_column(Enum(ProviderSettlementBasis), nullable=True)
    reserved_units: Mapped[int] = mapped_column(Integer, nullable=False)
    settled_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reported_input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reported_output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reported_total_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    measured_audio_seconds: Mapped[float | None] = mapped_column(Numeric(12, 3), nullable=True)
    stream_received_samples: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stream_authorized_samples: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transport_events_json: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    authorized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reservation_valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    team: Mapped[Team] = relationship(back_populates="provider_attempts")
    owner: Mapped[User | None] = relationship(back_populates="provider_attempts")
    transcript: Mapped[Transcript | None] = relationship()
    transcript_ingestion_job: Mapped[TranscriptIngestionJob | None] = relationship()
    generated_document: Mapped[GeneratedDocument | None] = relationship()
    consultation_split_execution: Mapped[ConsultationSplitExecution | None] = relationship(
        back_populates="provider_attempt",
    )



class GenerationTraceEvent(Base):
    """Bounded owner-encrypted provider content, rooted in a consultation."""
    __tablename__ = "generation_trace_events"
    __table_args__ = (Index("ix_generation_trace_events_expiry", "expires_at"),
                      Index("ix_generation_trace_events_root_time", "transcript_id", "captured_at"),
                      CheckConstraint("state IN ('pending', 'complete', 'incomplete')", name="ck_generation_trace_state"),
                      CheckConstraint("expires_at > captured_at AND expires_at <= captured_at + interval '24 hours'", name="ck_generation_trace_lifetime"),
                      CheckConstraint("request_ordinal BETWEEN 1 AND 4", name="ck_generation_trace_ordinal"),
                      CheckConstraint("workflow IN ('llm_generation', 'llm_hallucination_check', 'llm_template_suggestion', 'consultation_split_analysis', 'consultation_split_generation', 'consultation_split_verification')", name='ck_generation_trace_workflow'),
                      CheckConstraint("outcome IS NULL OR outcome IN ('success', 'rate_limited', 'timeout', 'connection_error', 'provider_error', 'not_dispatched')", name='ck_generation_trace_outcome'),
                      CheckConstraint("validation IS NULL OR validation IN ('accepted', 'invalid')", name='ck_generation_trace_validation'),
                      CheckConstraint("decision IS NULL OR decision IN ('retry', 'backup', 'repair', 'terminal')", name='ck_generation_trace_decision'),
                      CheckConstraint("reason IS NULL OR reason IN ('event_limit', 'size_limit', 'key_unavailable', 'credential_safety', 'validation_not_captured', 'partial_response')", name='ck_generation_trace_reason'),
                      CheckConstraint('(http_status IS NULL OR http_status BETWEEN 100 AND 599) AND (retry_wait_ms IS NULL OR retry_wait_ms BETWEEN 0 AND 30000)', name='ck_generation_trace_transport'))

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("transcripts.id", ondelete="CASCADE"), nullable=False)
    owner_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("provider_attempts.id", ondelete="SET NULL"), nullable=True)
    generated_document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("generated_documents.id", ondelete="SET NULL"), nullable=True)
    workflow: Mapped[str] = mapped_column(String(64), nullable=False)
    request_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    validation: Mapped[str | None] = mapped_column(String(16), nullable=True)
    trace_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_wait_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_adapter: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)

class TaskDispatchOutbox(Base):
    __tablename__ = "task_dispatch_outbox"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="ck_task_dispatch_outbox_attempt_count_nonnegative"),
        CheckConstraint("last_error_code IS NULL OR char_length(last_error_code) <= 128", name="ck_task_dispatch_outbox_last_error_code_length"),
        CheckConstraint(
            "(state = 'pending' AND published_at IS NULL AND cancelled_at IS NULL AND failed_at IS NULL) OR "
            "(state = 'published' AND published_at IS NOT NULL AND cancelled_at IS NULL AND failed_at IS NULL) OR "
            "(state = 'cancelled' AND published_at IS NULL AND cancelled_at IS NOT NULL AND failed_at IS NULL) OR "
            "(state = 'failed' AND published_at IS NULL AND cancelled_at IS NULL AND failed_at IS NOT NULL)",
            name="ck_task_dispatch_outbox_state_timestamps",
        ),
        UniqueConstraint("dispatch_kind", "source_kind", "source_id", "dispatch_sequence", name="uq_task_dispatch_outbox_dispatch_source"),
        Index("ix_task_dispatch_outbox_pending_retry", "state", "next_attempt_at"),
        Index("ix_task_dispatch_outbox_source", "source_kind", "source_id"),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    dispatch_kind: Mapped[TaskDispatchKind] = mapped_column(Enum(TaskDispatchKind), nullable=False)
    state: Mapped[TaskDispatchState] = mapped_column(Enum(TaskDispatchState), nullable=False)
    source_kind: Mapped[TaskDispatchSourceKind] = mapped_column(Enum(TaskDispatchSourceKind), nullable=False)
    source_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    dispatch_sequence: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


def transcript_expiry(days: int) -> datetime:
    return utcnow() + timedelta(days=days)


# Register owner-scoped telehealth metadata with the shared SQLAlchemy Base.
# Keep these new capture tables independent of legacy ingestion-job ordering.
from .models_telehealth import TelehealthCaptureSession, TelehealthCapturePart  # noqa: E402,F401
from .models_mdt_roles import MDTLocalAttendee, MDTMeetingRole, MDTTeamRoles  # noqa: E402,F401
from .models_mdt import MDTMeeting, MDTPatientAgendaEntry  # noqa: E402,F401
from .models_mdt_coverage import MDTCaptureWindow  # noqa: E402,F401
from .models_mdt_access import MDTInvitation, MDTRoomCredential, MDTWaitingEntry  # noqa: E402,F401
from .models_mdt_control import MDTControlState  # noqa: E402,F401
from .models_mdt_capture import MDTAudioReceipt, MDTSource, MDTSourceRosterEntry  # noqa: E402,F401
from .models_mdt_timeline import MDTPatientSwitchEvent, MDTSelectionTimeline  # noqa: E402,F401
from .models_mdt_results import MDTTranscriptionResult  # noqa: E402,F401
from .models_mdt_speaker_attribution import MDTResultSpeakerAttribution  # noqa: E402,F401
from .models_mdt_assignments import MDTResultAssignmentRevision  # noqa: E402,F401
from .models_mdt_snapshots import MDTPatientSourceSnapshot, MDTPatientSnapshotSegment, MDTPatientSnapshotPayload  # noqa: E402,F401
from .models_mdt_coverage_warnings import MDTPatientCoverageWarning  # noqa: E402,F401
from .models_mdt_clock import MDTClockChallenge  # noqa: E402,F401
from .models_mdt_source_connection import MDTSourceConnection  # noqa: E402,F401
from .models_mdt_generation_preferences import MDTMeetingTemplatePreference, MDTPatientTemplatePreference  # noqa: E402,F401
from .models_mdt_deletion import (  # noqa: E402,F401
    MDTContributionAudioCleanupLink, MDTContributionDeletion, MDTContributionErasedAudioRange,
    MDTContributionErasedRange, MDTContributionSnapshotWarning,
)
from .models_team_transfer import TeamTransferRequest, ConsultationFormerTeam, CaptureActivityLease  # noqa: E402,F401
from .models_mdt_automation import MDTGenerationIntent  # noqa: E402,F401
