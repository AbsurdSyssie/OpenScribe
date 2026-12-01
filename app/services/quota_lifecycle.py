"""Bounded metadata-only cleanup for quota attempts and dispatch intent.

Direct helpers flush only.  ``process_quota_lifecycle`` is the worker entry
point and is deliberately the only function in this module that commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from math import ceil
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from app.services.consultation_split_locks import lock_consultation_split_source_scope
from app.services.quotas import provider_attempt_timeout_waiver_applies

from app.models import (
    AttemptOutcome,
    AttemptKind,
    AttemptStatus,
    GeneratedDocument,
    GeneratedDocumentStatus,
    ProviderFeatureType,
    ProviderUsageEvent,
    ProviderUsageEventType,
    ConsultationSplitAnalysis,
    ConsultationSplitAnalysisStatus,
    ConsultationSplitBatch,
    ConsultationSplitBatchTopic,
    ConsultationSplitBatchStatus,
    ConsultationSplitExecution,
    ConsultationSplitExecutionKind,
    ConsultationSplitExecutionStatus,
    ConsultationSplitIntent,
    ConsultationSplitIntentStatus,
    ConsultationSplitTopicOutcome,
    ConsultationSplitTopicOutcomeStatus,
    ProviderAttempt,
    HallucinationCheckStatus,
    TemplateMode,
    ProviderSettlementBasis,
    QuotaResource,
    TaskDispatchOutbox,
    TaskDispatchSourceKind,
    TaskDispatchState,
    TemplateSuggestionJob,
    TemplateSuggestionStatus,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobStatus,
    TranscriptStatus,
    User,
)


QUOTA_RESERVATION_EXPIRED = "quota_reservation_expired"
PROVIDER_ATTEMPT_OUTCOME_UNKNOWN = "provider_attempt_outcome_unknown"
TASK_DISPATCH_FAILED = "task_dispatch_failed"


@dataclass(frozen=True, slots=True)
class AttemptTerminalization:
    cancelled: int = 0
    settled_unknown: int = 0
    settled_reported: int = 0


def _utc(now: datetime | None) -> datetime:
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("quota lifecycle timestamps must be timezone-aware")
    return now.astimezone(UTC)


def _validated_main_checkpoint(
    db: Session, attempt: ProviderAttempt, now: datetime,
) -> tuple[bool, int | None, int | None, int | None]:
    """Return owner-safe metadata for a live validated draft tied to this exact attempt."""
    if (
        attempt.resource is not QuotaResource.tokens
        or attempt.attempt_kind is not AttemptKind.llm_generation
        or attempt.generated_document_id is None
        or attempt.owner_user_id is None
        or attempt.transcript_id is None
    ):
        return False, None, None, None
    document = db.get(GeneratedDocument, attempt.generated_document_id)
    if (
        document is None
        or document.status not in {GeneratedDocumentStatus.processing, GeneratedDocumentStatus.ready}
        or document.validated_draft_at is None
        or document.document_mode is not TemplateMode.structured
        or not document.original_output_text_encrypted
        or not document.edited_output_text_encrypted
        or not document.sections
        or not all(section.original_text_encrypted and section.edited_text_encrypted for section in document.sections)
        or document.owner_user_id != attempt.owner_user_id
        or document.transcript_id != attempt.transcript_id
    ):
        return False, None, None, None
    root = db.get(Transcript, attempt.transcript_id)
    if root is None or root.owner_user_id != attempt.owner_user_id or root.retention_expires_at <= now:
        return False, None, None, None

    backup_parent = db.get(ProviderAttempt, attempt.repair_of_attempt_id) if attempt.repair_of_attempt_id else attempt
    if backup_parent is None:
        return False, None, None, None
    primary_id = backup_parent.backup_of_attempt_id or backup_parent.id
    primary = db.get(ProviderAttempt, primary_id)
    if (
        primary is None
        or primary.attempt_kind is not AttemptKind.llm_generation
        or primary.generated_document_id != document.id
        or primary.correlation_id != document.id
    ):
        return False, None, None, None
    latest_primary = db.scalar(
        select(ProviderAttempt).where(
            ProviderAttempt.correlation_id == document.id,
            ProviderAttempt.attempt_kind == AttemptKind.llm_generation,
            ProviderAttempt.backup_of_attempt_id.is_(None),
        ).order_by(ProviderAttempt.attempt_number.desc()).limit(1)
    )
    if latest_primary is None or latest_primary.id != primary.id:
        return False, None, None, None
    backup = db.scalar(select(ProviderAttempt).where(ProviderAttempt.backup_of_attempt_id == primary.id))
    repair = db.scalar(select(ProviderAttempt).where(ProviderAttempt.repair_of_attempt_id == backup.id)) if backup else None
    effective = repair or backup or primary
    if (
        attempt.id != effective.id
        or effective.provider_model is None
        or effective.provider_adapter is None
        or document.model_used != effective.provider_model
        or document.llm_adapter_kind != effective.provider_adapter
    ):
        return False, None, None, None
    return True, document.input_token_count, document.output_token_count, document.total_token_count


def _record_checkpoint_completion_event(
    db: Session, attempt: ProviderAttempt, now: datetime,
) -> None:
    document = db.get(GeneratedDocument, attempt.generated_document_id)
    if document is None:
        return
    existing = db.scalar(
        select(ProviderUsageEvent.id).where(
            ProviderUsageEvent.generated_document_id == document.id,
            ProviderUsageEvent.feature_type == ProviderFeatureType.llm_generation,
            ProviderUsageEvent.event_type == ProviderUsageEventType.completed,
            ProviderUsageEvent.status == GeneratedDocumentStatus.ready.value,
        ).limit(1)
    )
    if existing is not None:
        return
    db.add(ProviderUsageEvent(
        team_id=attempt.team_id,
        owner_user_id=attempt.owner_user_id,
        generated_document_id=document.id,
        transcript_id=document.transcript_id,
        llm_config_id=(document.backup_llm_config_id if attempt.backup_of_attempt_id is not None or attempt.repair_of_attempt_id is not None else document.llm_config_id),
        feature_type=ProviderFeatureType.llm_generation,
        event_type=ProviderUsageEventType.completed,
        provider_adapter=attempt.provider_adapter,
        model_name=attempt.provider_model,
        status=GeneratedDocumentStatus.ready.value,
        prompt_tokens=document.input_token_count,
        completion_tokens=document.output_token_count,
        total_tokens=document.total_token_count,
        estimated_cost_usd=document.estimated_cost_usd,
        duration_ms=document.duration_ms,
        provider_duration_ms=document.provider_duration_ms,
        created_at=now,
    ))


def _terminalize_locked_attempts(
    db: Session, attempts: list[ProviderAttempt], now: datetime,
) -> AttemptTerminalization:
    cancelled = settled_unknown = settled_reported = 0
    for attempt in attempts:
        if attempt.status is AttemptStatus.reserved:
            attempt.status = AttemptStatus.cancelled
            attempt.outcome = AttemptOutcome.cancelled
            attempt.cancelled_at = now
            cancelled += 1
        elif attempt.status is AttemptStatus.submitted:
            checkpointed, input_tokens, output_tokens, total_tokens = _validated_main_checkpoint(db, attempt, now)
            timeout_waived = (
                attempt.resource is QuotaResource.tokens
                and not checkpointed
                and provider_attempt_timeout_waiver_applies(attempt, now=now)
            )
            attempt.status = AttemptStatus.settled
            attempt.settled_at = now
            if attempt.resource is QuotaResource.tokens:
                if checkpointed and total_tokens is not None:
                    attempt.outcome = AttemptOutcome.succeeded
                    attempt.settlement_basis = ProviderSettlementBasis.reported
                    attempt.settled_units = total_tokens
                    attempt.reported_input_tokens = input_tokens
                    attempt.reported_output_tokens = output_tokens
                    attempt.reported_total_tokens = total_tokens
                    _record_checkpoint_completion_event(db, attempt, now)
                    settled_reported += 1
                elif timeout_waived:
                    attempt.outcome = AttemptOutcome.unknown
                    attempt.settlement_basis = ProviderSettlementBasis.timeout_waived
                    attempt.settled_units = 0
                    if attempt.error_code is None:
                        attempt.error_code = "llm_provider_timeout"
                    settled_unknown += 1
                else:
                    attempt.outcome = AttemptOutcome.unknown
                    attempt.settlement_basis = ProviderSettlementBasis.conservative_unknown
                    attempt.settled_units = attempt.reserved_units
                    if checkpointed:
                        _record_checkpoint_completion_event(db, attempt, now)
                    settled_unknown += 1
            elif attempt.attempt_kind is AttemptKind.stt_deepgram_live_stream:
                attempt.outcome = AttemptOutcome.unknown
                attempt.settlement_basis = ProviderSettlementBasis.stream_authorized
                attempt.settled_units = attempt.reserved_units
                settled_unknown += 1
            else:
                # Schema/reservation validation requires this server measurement.
                if attempt.measured_audio_seconds is None:
                    raise RuntimeError("submitted audio attempt is missing measured_audio_seconds")
                attempt.outcome = AttemptOutcome.unknown
                attempt.settlement_basis = ProviderSettlementBasis.measured
                attempt.settled_units = ceil(Decimal(str(attempt.measured_audio_seconds)))
                settled_unknown += 1
    return AttemptTerminalization(cancelled, settled_unknown, settled_reported)


def _lock_attempts(db: Session, where) -> list[ProviderAttempt]:
    return db.scalars(
        select(ProviderAttempt).where(where).order_by(ProviderAttempt.id).with_for_update()
    ).all()


def terminalize_attempts_for_transcripts(
    db: Session, transcript_ids: list[UUID] | tuple[UUID, ...], now: datetime
) -> AttemptTerminalization:
    """Terminalize all active attempt kinds for transcript roots. No commit."""
    ids = tuple(sorted(set(transcript_ids), key=str))
    if not ids:
        return AttemptTerminalization()
    now = _utc(now)
    identities = db.execute(
        select(Transcript.id, Transcript.owner_user_id).where(Transcript.id.in_(ids))
    ).all()
    owner_ids = tuple(sorted({item.owner_user_id for item in identities}, key=str))
    if owner_ids:
        db.scalars(select(User).where(User.id.in_(owner_ids)).order_by(User.id).with_for_update()).all()
    db.scalars(select(Transcript).where(Transcript.id.in_(ids)).order_by(Transcript.id).with_for_update()).all()
    result = _terminalize_locked_attempts(db, _lock_attempts(db, ProviderAttempt.transcript_id.in_(ids)), now)
    db.flush()
    return result


def terminalize_attempts_for_owner(db: Session, owner_user_id: UUID, now: datetime) -> AttemptTerminalization:
    """Terminalize active owner attempts before owner FK is nulled. No commit."""
    now = _utc(now)
    db.scalar(select(User).where(User.id == owner_user_id).with_for_update())
    result = _terminalize_locked_attempts(db, _lock_attempts(db, ProviderAttempt.owner_user_id == owner_user_id), now)
    db.flush()
    return result


def terminalize_attempts_for_generated_document(
    db: Session, document_id: UUID, now: datetime
) -> AttemptTerminalization:
    """Terminalize active document attempts before document deletion. No commit."""
    now = _utc(now)
    identity = db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == document_id))
    if identity is None:
        return AttemptTerminalization()
    db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    db.scalar(select(Transcript).where(Transcript.id == identity.transcript_id).with_for_update())
    db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == document_id).with_for_update())
    result = _terminalize_locked_attempts(
        db,
        _lock_attempts(db, ProviderAttempt.generated_document_id == document_id), now
    )
    db.flush()
    return result


def cancel_pending_dispatches_for_sources(
    db: Session,
    *,
    generated_document_ids: tuple[UUID, ...] | list[UUID] = (),
    ingestion_job_ids: tuple[UUID, ...] | list[UUID] = (),
    template_suggestion_job_ids: tuple[UUID, ...] | list[UUID] = (),
    consultation_split_execution_ids: tuple[UUID, ...] | list[UUID] = (),
    now: datetime | None = None,
) -> int:
    """Cancel pending source dispatches only. Published dispatches are immutable."""
    now = _utc(now)
    document_ids = tuple(set(generated_document_ids))
    job_ids = tuple(set(ingestion_job_ids))
    suggestion_ids = tuple(set(template_suggestion_job_ids))
    execution_ids = tuple(set(consultation_split_execution_ids))
    if not document_ids and not job_ids and not suggestion_ids and not execution_ids:
        return 0
    clauses = []
    if document_ids:
        clauses.append((TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.generated_document) & (TaskDispatchOutbox.source_id.in_(document_ids)))
    if job_ids:
        clauses.append((TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.transcript_ingestion_job) & (TaskDispatchOutbox.source_id.in_(job_ids)))
    if suggestion_ids:
        clauses.append((TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.template_suggestion_job) & (TaskDispatchOutbox.source_id.in_(suggestion_ids)))
    if execution_ids:
        clauses.append((TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_execution) & (TaskDispatchOutbox.source_id.in_(execution_ids)))
    from sqlalchemy import or_
    dispatches = db.scalars(
        select(TaskDispatchOutbox).where(TaskDispatchOutbox.state == TaskDispatchState.pending, or_(*clauses))
        .order_by(TaskDispatchOutbox.task_id).with_for_update()
    ).all()
    for dispatch in dispatches:
        dispatch.state = TaskDispatchState.cancelled
        dispatch.cancelled_at = now
    db.flush()
    return len(dispatches)


def delete_dispatches_for_sources(
    db: Session,
    *,
    generated_document_ids: tuple[UUID, ...] | list[UUID] = (),
    ingestion_job_ids: tuple[UUID, ...] | list[UUID] = (),
    template_suggestion_job_ids: tuple[UUID, ...] | list[UUID] = (),
    consultation_split_execution_ids: tuple[UUID, ...] | list[UUID] = (),
    consultation_split_intent_ids: tuple[UUID, ...] | list[UUID] = (),
) -> int:
    """Delete polymorphic dispatch metadata before its source is hard-deleted."""
    document_ids = tuple(set(generated_document_ids))
    job_ids = tuple(set(ingestion_job_ids))
    suggestion_ids = tuple(set(template_suggestion_job_ids))
    execution_ids = tuple(set(consultation_split_execution_ids))
    intent_ids = tuple(set(consultation_split_intent_ids))
    if not document_ids and not job_ids and not suggestion_ids and not execution_ids and not intent_ids:
        return 0
    clauses = []
    if document_ids:
        clauses.append(
            (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.generated_document)
            & TaskDispatchOutbox.source_id.in_(document_ids)
        )
    if job_ids:
        clauses.append(
            (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.transcript_ingestion_job)
            & TaskDispatchOutbox.source_id.in_(job_ids)
        )
    if suggestion_ids:
        clauses.append(
            (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.template_suggestion_job)
            & TaskDispatchOutbox.source_id.in_(suggestion_ids)
        )
    if execution_ids:
        clauses.append(
            (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_execution)
            & TaskDispatchOutbox.source_id.in_(execution_ids)
        )
    if intent_ids:
        clauses.append(
            (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_intent)
            & TaskDispatchOutbox.source_id.in_(intent_ids)
        )
    from sqlalchemy import or_

    dispatches = db.scalars(
        select(TaskDispatchOutbox).where(or_(*clauses)).order_by(TaskDispatchOutbox.task_id).with_for_update()
    ).all()
    for dispatch in dispatches:
        db.delete(dispatch)
    db.flush()
    return len(dispatches)


def _fail_document(db: Session, document_id: UUID, error_code: str, now: datetime) -> bool:
    identity = db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == document_id))
    if identity is None:
        return False
    # Keep normal owned lifecycle order: User -> Transcript -> source.
    db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    root = db.scalar(select(Transcript).where(Transcript.id == identity.transcript_id).with_for_update())
    document = db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == document_id).with_for_update())
    permitted = {GeneratedDocumentStatus.queued}
    if error_code in {PROVIDER_ATTEMPT_OUTCOME_UNKNOWN, "team_transfer_cancelled"}:
        permitted.add(GeneratedDocumentStatus.processing)
    if document is None or document.status not in permitted:
        return False
    checkpoint = (document.document_mode is TemplateMode.structured and document.validated_draft_at is not None
        and document.original_output_text_encrypted and document.edited_output_text_encrypted
        and bool(document.sections) and all(section.original_text_encrypted and section.edited_text_encrypted for section in document.sections))
    if checkpoint and root is not None and root.retention_expires_at > now and error_code in {
        PROVIDER_ATTEMPT_OUTCOME_UNKNOWN, "team_transfer_cancelled",
    }:
        document.status = GeneratedDocumentStatus.ready
        document.error_code = None
        document.error_message = None
        document.completed_at = now
        checker_attempted = document.hallucination_check_llm_config_id is not None or db.scalar(
            select(ProviderAttempt.id).where(
                ProviderAttempt.generated_document_id == document.id,
                ProviderAttempt.attempt_kind == AttemptKind.llm_hallucination_check,
            ).limit(1)
        ) is not None
        if checker_attempted and document.hallucination_check_status not in {
            HallucinationCheckStatus.checked_unchanged, HallucinationCheckStatus.checked_corrected,
            HallucinationCheckStatus.skipped_not_configured, HallucinationCheckStatus.skipped_config_invalid,
            HallucinationCheckStatus.skipped_quota,
        }:
            document.hallucination_check_status = HallucinationCheckStatus.failed_provider
            document.hallucination_check_completed_at = now
        cancel_pending_dispatches_for_sources(db, generated_document_ids=(document_id,), now=now)
        return True
    document.status = GeneratedDocumentStatus.failed
    document.error_code = error_code
    document.error_message = None
    document.completed_at = now
    cancel_pending_dispatches_for_sources(db, generated_document_ids=(document_id,), now=now)
    return True


def _fail_ingestion_job(db: Session, job_id: UUID, error_code: str, now: datetime) -> bool:
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is None:
        return False
    db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    transcript = db.scalar(select(Transcript).where(Transcript.id == identity.transcript_id).with_for_update())
    job = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id).with_for_update())
    permitted = {TranscriptIngestionJobStatus.queued}
    if error_code in {PROVIDER_ATTEMPT_OUTCOME_UNKNOWN, "team_transfer_cancelled"}:
        permitted.add(TranscriptIngestionJobStatus.processing)
    if job is None or job.status not in permitted:
        return False
    job.status = TranscriptIngestionJobStatus.failed
    job.error_code = error_code
    job.error_message = None
    job.completed_at = now
    if transcript is not None and transcript.status is TranscriptStatus.transcribing:
        transcript.status = TranscriptStatus.failed
    cancel_pending_dispatches_for_sources(db, ingestion_job_ids=(job_id,), now=now)
    return True


def _fail_split_execution(db: Session, execution_id: UUID, error_code: str, now: datetime) -> bool:
    """Fail one split execution without reading encrypted execution content.

    Verification is deliberately fail-open: it records its own failure but
    leaves an otherwise valid batch state untouched.
    """
    identity = db.scalar(
        select(ConsultationSplitExecution).where(ConsultationSplitExecution.id == execution_id)
    )
    if identity is None:
        return False
    owner = db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    transcript = db.scalar(select(Transcript).where(Transcript.id == identity.transcript_id).with_for_update())
    execution = db.scalar(
        select(ConsultationSplitExecution)
        .where(ConsultationSplitExecution.id == execution_id)
        .with_for_update()
    )
    if owner is None or transcript is None or execution is None:
        return False
    if execution.status not in {
        ConsultationSplitExecutionStatus.queued,
        ConsultationSplitExecutionStatus.processing,
    }:
        return False
    if execution.kind is ConsultationSplitExecutionKind.verification and execution.batch_id is not None:
        # The attempt was already cancelled/settled by quota lifecycle.  This
        # path does not call a provider; it makes immutable accepted outputs
        # available as clinician-review drafts and records bounded state.
        from app.services.consultation_split_verification_runtime import fail_open_verification_execution
        return fail_open_verification_execution(
            db, execution_id=execution_id, reason=error_code, terminalized_at=now,
        )
    execution.status = ConsultationSplitExecutionStatus.failed
    execution.error_code = error_code
    execution.completed_at = now
    if execution.kind is ConsultationSplitExecutionKind.analysis and execution.analysis_id is not None:
        analysis = db.scalar(
            select(ConsultationSplitAnalysis)
            .where(ConsultationSplitAnalysis.id == execution.analysis_id)
            .with_for_update()
        )
        if analysis is not None and analysis.status in {
            ConsultationSplitAnalysisStatus.queued,
            ConsultationSplitAnalysisStatus.processing,
        }:
            analysis.status = ConsultationSplitAnalysisStatus.failed
            analysis.error_code = error_code
            analysis.completed_at = now
    elif execution.kind is ConsultationSplitExecutionKind.generation and execution.batch_id is not None:
        batch = db.scalar(
            select(ConsultationSplitBatch)
            .where(ConsultationSplitBatch.id == execution.batch_id)
            .with_for_update()
        )
        if batch is not None and batch.status in {
            ConsultationSplitBatchStatus.generation_queued,
            ConsultationSplitBatchStatus.generating,
        }:
            topics = db.scalars(
                select(ConsultationSplitBatchTopic)
                .where(ConsultationSplitBatchTopic.batch_id == batch.id)
                .order_by(ConsultationSplitBatchTopic.topic_order)
                .with_for_update()
            ).all()
            outcomes = db.scalars(
                select(ConsultationSplitTopicOutcome)
                .where(ConsultationSplitTopicOutcome.batch_topic_id.in_([topic.id for topic in topics]))
                .with_for_update()
            ).all()
            # A recovery operates only on already-failed topics.  If a prior
            # durable response left validated siblings, a cleanup failure must
            # not discard them or close the clinician's Keep/retry choices.
            recovery_with_survivors = (
                execution.attempt_no > 1
                and any(outcome.status is ConsultationSplitTopicOutcomeStatus.validated for outcome in outcomes)
            )
            batch.status = (
                ConsultationSplitBatchStatus.partially_ready
                if recovery_with_survivors
                else ConsultationSplitBatchStatus.failed
            )
            batch.error_code = error_code
            batch.completed_at = now
            if not recovery_with_survivors:
                for outcome in outcomes:
                    if outcome.status is ConsultationSplitTopicOutcomeStatus.pending:
                        outcome.status = ConsultationSplitTopicOutcomeStatus.failed
                        outcome.error_code = error_code
    cancel_pending_dispatches_for_sources(
        db,
        consultation_split_execution_ids=(execution.id,),
        now=now,
    )
    return True


def _reconcile_sources(db: Session, attempts: list[ProviderAttempt], now: datetime) -> int:
    changed = 0
    for attempt in attempts:
        error = QUOTA_RESERVATION_EXPIRED if attempt.status is AttemptStatus.cancelled else PROVIDER_ATTEMPT_OUTCOME_UNKNOWN
        if attempt.generated_document_id is not None and attempt.attempt_kind is AttemptKind.llm_hallucination_check:
            document = db.get(GeneratedDocument, attempt.generated_document_id)
            if document is not None and document.status is GeneratedDocumentStatus.processing:
                document.hallucination_check_status = HallucinationCheckStatus.failed_provider
                document.hallucination_check_completed_at = now
                # A checkpoint is a validated encrypted draft; failing checking
                # cannot invalidate it. Main attempt remains conservatively live.
                changed += _fail_document(db, document.id, PROVIDER_ATTEMPT_OUTCOME_UNKNOWN, now)
        elif attempt.generated_document_id is not None:
            changed += _fail_document(db, attempt.generated_document_id, error, now)
        if attempt.transcript_ingestion_job_id is not None:
            changed += _fail_ingestion_job(db, attempt.transcript_ingestion_job_id, error, now)
        if attempt.consultation_split_execution_id is not None:
            changed += _fail_split_execution(
                db, attempt.consultation_split_execution_id, error, now
            )
        if attempt.attempt_kind is AttemptKind.llm_template_suggestion:
            primary = db.get(ProviderAttempt, attempt.backup_of_attempt_id) if attempt.backup_of_attempt_id else attempt
            job_id = primary.correlation_id if primary is not None else None
            job = db.scalar(select(TemplateSuggestionJob).where(TemplateSuggestionJob.id == job_id).with_for_update())
            if job is not None and job.status in {TemplateSuggestionStatus.queued, TemplateSuggestionStatus.processing}:
                job.status = TemplateSuggestionStatus.failed
                job.error_code = error
                job.completed_at = now
                cancel_pending_dispatches_for_sources(db, template_suggestion_job_ids=(job.id,), now=now)
                changed += 1
    return changed


def process_quota_lifecycle(db: Session, batch_size: int = 100, now: datetime | None = None) -> int:
    """Commit one bounded cleanup batch; never reads or writes content payloads."""
    if batch_size <= 0:
        return 0
    now = _utc(now)
    # Read candidates without content columns, then lock ownership/source parents
    # before claiming attempts.  This preserves the normal User -> Transcript ->
    # source -> attempt order while SKIP LOCKED prevents competing workers from
    # processing an attempt twice.
    candidate_rows = db.execute(
        select(
            ProviderAttempt.id,
            ProviderAttempt.owner_user_id,
            ProviderAttempt.transcript_id,
            ProviderAttempt.generated_document_id,
            ProviderAttempt.transcript_ingestion_job_id,
            ProviderAttempt.consultation_split_execution_id,
        ).where(
            (ProviderAttempt.status == AttemptStatus.reserved) & (ProviderAttempt.reservation_valid_until <= now)
            | (ProviderAttempt.status == AttemptStatus.submitted) & (ProviderAttempt.deadline_at <= now)
        ).order_by(ProviderAttempt.reservation_valid_until, ProviderAttempt.deadline_at, ProviderAttempt.id).limit(batch_size)
    ).all()
    owner_ids = tuple(sorted({row.owner_user_id for row in candidate_rows if row.owner_user_id is not None}, key=str))
    transcript_ids = tuple(sorted({row.transcript_id for row in candidate_rows if row.transcript_id is not None}, key=str))
    document_ids = tuple(sorted({row.generated_document_id for row in candidate_rows if row.generated_document_id is not None}, key=str))
    job_ids = tuple(sorted({row.transcript_ingestion_job_id for row in candidate_rows if row.transcript_ingestion_job_id is not None}, key=str))
    execution_ids = tuple(sorted({row.consultation_split_execution_id for row in candidate_rows if row.consultation_split_execution_id is not None}, key=str))
    if owner_ids:
        db.scalars(select(User).where(User.id.in_(owner_ids)).order_by(User.id).with_for_update()).all()
    if transcript_ids:
        db.scalars(select(Transcript).where(Transcript.id.in_(transcript_ids)).order_by(Transcript.id).with_for_update()).all()
    if document_ids:
        db.scalars(select(GeneratedDocument).where(GeneratedDocument.id.in_(document_ids)).order_by(GeneratedDocument.id).with_for_update()).all()
    if job_ids:
        db.scalars(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id.in_(job_ids)).order_by(TranscriptIngestionJob.id).with_for_update()).all()
    if execution_ids:
        db.scalars(
            select(ConsultationSplitExecution)
            .where(ConsultationSplitExecution.id.in_(execution_ids))
            .order_by(ConsultationSplitExecution.id)
            .with_for_update()
        ).all()
    candidate_ids = tuple(row.id for row in candidate_rows)
    expired = [] if not candidate_ids else db.scalars(
        select(ProviderAttempt).where(
            ProviderAttempt.id.in_(candidate_ids),
            (ProviderAttempt.status == AttemptStatus.reserved) & (ProviderAttempt.reservation_valid_until <= now)
            | (ProviderAttempt.status == AttemptStatus.submitted) & (ProviderAttempt.deadline_at <= now),
        ).order_by(ProviderAttempt.reservation_valid_until, ProviderAttempt.deadline_at, ProviderAttempt.id)
        .limit(batch_size).with_for_update(skip_locked=True)
    ).all()
    terminal = _terminalize_locked_attempts(db, expired, now)
    # Source reconciliation may lock an execution with populate_existing=True.
    # Persist the terminal attempt state first so that refresh cannot restore a
    # reservation (or submitted attempt) and discard this transaction's update.
    db.flush()
    changed = terminal.cancelled + terminal.settled_unknown + terminal.settled_reported + _reconcile_sources(db, expired, now)
    remaining = batch_size - len(expired)
    if remaining:
        failed_documents = db.scalars(
            select(TaskDispatchOutbox)
            .join(
                GeneratedDocument,
                (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.generated_document)
                & (TaskDispatchOutbox.source_id == GeneratedDocument.id),
            )
            .where(
                TaskDispatchOutbox.state == TaskDispatchState.failed,
                GeneratedDocument.status == GeneratedDocumentStatus.queued,
            )
            .order_by(TaskDispatchOutbox.failed_at, TaskDispatchOutbox.task_id)
            .limit(remaining)
        ).all()
        remaining -= len(failed_documents)
        failed_ingestion = [] if not remaining else db.scalars(
            select(TaskDispatchOutbox)
            .join(
                TranscriptIngestionJob,
                (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.transcript_ingestion_job)
                & (TaskDispatchOutbox.source_id == TranscriptIngestionJob.id),
            )
            .where(
                TaskDispatchOutbox.state == TaskDispatchState.failed,
                TranscriptIngestionJob.status == TranscriptIngestionJobStatus.queued,
            )
            .order_by(TaskDispatchOutbox.failed_at, TaskDispatchOutbox.task_id)
            .limit(remaining)
        ).all()
        remaining -= len(failed_ingestion)
        failed_split_executions = [] if not remaining else db.scalars(
            select(TaskDispatchOutbox)
            .join(
                ConsultationSplitExecution,
                (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_execution)
                & (TaskDispatchOutbox.source_id == ConsultationSplitExecution.id),
            )
            .where(
                TaskDispatchOutbox.state == TaskDispatchState.failed,
                ConsultationSplitExecution.status == ConsultationSplitExecutionStatus.queued,
            )
            .order_by(TaskDispatchOutbox.failed_at, TaskDispatchOutbox.task_id)
            .limit(remaining)
        ).all()
        remaining -= len(failed_split_executions)
        failed_split_intents = [] if not remaining else db.scalars(
            select(TaskDispatchOutbox)
            .join(
                ConsultationSplitIntent,
                (TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_intent)
                & (TaskDispatchOutbox.source_id == ConsultationSplitIntent.id),
            )
            .join(Transcript, Transcript.id == ConsultationSplitIntent.transcript_id)
            .where(
                TaskDispatchOutbox.state == TaskDispatchState.failed,
                ConsultationSplitIntent.status == ConsultationSplitIntentStatus.analysis_pending,
                Transcript.retention_expires_at > now,
            )
            .order_by(TaskDispatchOutbox.failed_at, TaskDispatchOutbox.task_id)
            .limit(remaining)
        ).all()
        for dispatch in failed_split_intents:
            identity = db.get(ConsultationSplitIntent, dispatch.source_id)
            if identity is None:
                continue
            scope = lock_consultation_split_source_scope(
                db, owner_user_id=identity.owner_user_id, transcript_id=identity.transcript_id,
            )
            if scope is None or scope.transcript.retention_expires_at <= now:
                continue
            intent = db.scalar(select(ConsultationSplitIntent).where(
                ConsultationSplitIntent.id == identity.id,
                ConsultationSplitIntent.status == ConsultationSplitIntentStatus.analysis_pending,
            ).with_for_update().execution_options(populate_existing=True))
            if intent is None:
                continue
            dispatch = db.scalar(select(TaskDispatchOutbox).where(
                TaskDispatchOutbox.task_id == dispatch.task_id,
                TaskDispatchOutbox.state == TaskDispatchState.failed,
            ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if dispatch is None:
                continue
            # Publication failure must not strand an accepted Create. Reset
            # only this metadata-only intent dispatch; the normal publisher's
            # bounded backoff and failure threshold still apply per cycle.
            dispatch.state = TaskDispatchState.pending
            dispatch.attempt_count = 0
            dispatch.last_error_code = None
            dispatch.next_attempt_at = now
            dispatch.failed_at = None
            changed += 1
        failed = [*failed_documents, *failed_ingestion, *failed_split_executions]
        for dispatch in failed:
            if dispatch.source_kind is TaskDispatchSourceKind.generated_document:
                source = db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == dispatch.source_id))
                if source is not None and source.status is GeneratedDocumentStatus.queued:
                    db.scalar(select(User).where(User.id == source.owner_user_id).with_for_update())
                    db.scalar(select(Transcript).where(Transcript.id == source.transcript_id).with_for_update())
                    source = db.scalar(select(GeneratedDocument).where(GeneratedDocument.id == source.id).with_for_update())
                    attempts = _lock_attempts(db, (ProviderAttempt.generated_document_id == source.id) & (ProviderAttempt.status == AttemptStatus.reserved))
                    changed += _terminalize_locked_attempts(db, attempts, now).cancelled
                    changed += _fail_document(db, source.id, TASK_DISPATCH_FAILED, now)
            elif dispatch.source_kind is TaskDispatchSourceKind.transcript_ingestion_job:
                source = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == dispatch.source_id))
                if source is not None and source.status is TranscriptIngestionJobStatus.queued:
                    db.scalar(select(User).where(User.id == source.owner_user_id).with_for_update())
                    db.scalar(select(Transcript).where(Transcript.id == source.transcript_id).with_for_update())
                    source = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == source.id).with_for_update())
                    attempts = _lock_attempts(db, (ProviderAttempt.transcript_ingestion_job_id == source.id) & (ProviderAttempt.status == AttemptStatus.reserved))
                    changed += _terminalize_locked_attempts(db, attempts, now).cancelled
                    changed += _fail_ingestion_job(db, source.id, TASK_DISPATCH_FAILED, now)
            elif dispatch.source_kind is TaskDispatchSourceKind.consultation_split_execution:
                source = db.scalar(
                    select(ConsultationSplitExecution).where(
                        ConsultationSplitExecution.id == dispatch.source_id
                    )
                )
                if source is not None and source.status is ConsultationSplitExecutionStatus.queued:
                    db.scalar(select(User).where(User.id == source.owner_user_id).with_for_update())
                    db.scalar(select(Transcript).where(Transcript.id == source.transcript_id).with_for_update())
                    source = db.scalar(
                        select(ConsultationSplitExecution)
                        .where(ConsultationSplitExecution.id == source.id)
                        .with_for_update()
                    )
                    if source is not None:
                        attempts = _lock_attempts(
                            db,
                            (ProviderAttempt.consultation_split_execution_id == source.id)
                            & (ProviderAttempt.status == AttemptStatus.reserved),
                        )
                        changed += _terminalize_locked_attempts(db, attempts, now).cancelled
                        # Verification fail-open reacquires this attempt with
                        # populate_existing=True. Persist cancellation first so
                        # that refresh cannot restore the reserved database
                        # value over the lifecycle transition.
                        db.flush()
                        changed += _fail_split_execution(db, source.id, TASK_DISPATCH_FAILED, now)
    from app.services.transcript_streaming import reconcile_expired_stream_sessions
    changed += reconcile_expired_stream_sessions(db, batch_size=max(1, batch_size - changed), now=now)
    db.flush()
    db.commit()
    return changed
