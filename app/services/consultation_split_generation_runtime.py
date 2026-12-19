"""At-most-once runtime for the confirmed split-generation execution.

All provider input comes from encrypted confirmation snapshots.  This is kept
separate from analysis runtime because generation persists ordinary documents.
"""
from __future__ import annotations

from app.services.provider_transport_telemetry import provider_attempt_execution
from app.services.llm_execution import ExecutionBudget, require_supported_execution_context

import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (AttemptOutcome, AttemptStatus, ConsultationSplitAnalysis, ConsultationSplitBatch, ConsultationSplitBatchTopic,
    ConsultationSplitBatchStatus, ConsultationSplitExecution, ConsultationSplitExecutionKind,
    ConsultationSplitExecutionStatus, ConsultationSplitTopicDisposition, ConsultationSplitTopicOutcome,
    ConsultationSplitTopicOutcomeStatus, ProviderAttempt, ProviderFeatureType,
    ProviderUsageEvent, ProviderUsageEventType, TaskDispatchOutbox, TaskDispatchSourceKind,
    TaskDispatchState, TeamLlmConfig, Transcript, TranscriptVersion, User, utcnow)
from app.services.consultation_split_generation import (SplitGenerationTopic, parse_split_generation_partial,
    prepare_split_generation_request, prepare_split_generation_recovery_request,
    split_generation_request_snapshot, split_generation_response_json_schema)
from app.services.consultation_splits import read_split_topic_outcome_output, _require_lineage
from app.services.consultation_split_locks import lock_consultation_split_source_scope
from app.services.consultation_splits import read_split_batch_json, read_split_batch_phi_index, read_split_execution_json
from app.services.content_crypto import encrypt_json_for_existing_owner
from app.services.llm_adapters import runtime as llm_runtime
from app.services.llm_adapters.runtime import validate_provider_snapshot_for_config
from app.services.llm_adapters.types import GENERATION_OUTPUT_TOKEN_CAP, LlmProviderSnapshot
from app.services.llm_credentials import resolve_generation_credential
from app.services.llm_backup import backup_is_distinct, read_backup_provider, reserve_backup_attempt
from app.services.llm_backup_policy import can_failover, prepare_backup_request, tag_provider_failure, tag_output_validation_failure
from app.services.quotas import estimate_token_reservation
from app.services.llm_backup import effective_provider_attempt
from app.services.consultation_split_pre_submit import (
    _credential_config_identity,
    read_queued_split_phase_config,
)
from app.services.consultation_split_materialization import (
    SplitDocumentProviderMetadata,
    materialize_split_document,
    require_batch_materialization_version,
)
from app.services.provider_errors import safe_provider_error_code
from app.services.quotas import (cancel_provider_attempt, mark_provider_attempt_submitted,
    settle_provider_attempt_tokens, settle_provider_attempt_unknown_tokens,
    settle_provider_attempt_timeout_waived)
from app.services.task_outbox import cancel_pending_task_dispatch
from app.services.templates import _transcript_title_can_be_auto_filled
from app.services.transcripts import transcript_is_expired
from app.services.redaction import reidentify_text

SPLIT_GENERATION_PROVIDER_DEADLINE_SECONDS = 90
RECOVERABLE_GENERATION_RESPONSE_MAX_CHARS = 2_097_152
logger = logging.getLogger("openscribe.consultation_split")
_CONTROLLED_PROVIDER_ERROR_BY_APP_CODE = {
    # Gemini's timeout adapter intentionally omits provider details. This is a
    # finite, provider-bound application classification, not copied text.
    "llm_provider_timeout": "timeout",
}


GenerationOutcome = Literal["ready", "failed", "in_flight", "noop"]


def _record_generation_trace_outcome(db: Session, *, attempt_id: UUID, validation: str | None = None, decision: str | None = None, error_code: str | None = None, not_dispatched: bool = False) -> None:
    try:
        from app.services.generation_trace import record_outcome
        record_outcome(db, attempt_id=attempt_id, validation=validation, decision=decision, error_code=error_code, not_dispatched=not_dispatched)
    except Exception:
        pass

@dataclass(frozen=True, slots=True)
class SplitGenerationRuntimeResult:
    outcome: GenerationOutcome
    execution_id: UUID
    error_code: str | None = None

@dataclass(slots=True)
class _Work:
    owner: User; transcript: Transcript; batch: ConsultationSplitBatch; analysis: ConsultationSplitAnalysis | None
    execution: ConsultationSplitExecution; attempt: ProviderAttempt; primary_attempt: ProviderAttempt; dispatch: TaskDispatchOutbox
    topics: list[object]; outcomes: dict[UUID, ConsultationSplitTopicOutcome]
    materialization_transcript_version: TranscriptVersion | None

def _usage(value: object) -> dict[str, int | None]:
    raw = value if isinstance(value, dict) else {}
    def number(key: str) -> int | None:
        item = raw.get(key)
        return item if isinstance(item, int) and not isinstance(item, bool) and 0 <= item <= 10_000_000 else None
    result = {key: number(key) for key in ("input_tokens", "output_tokens", "total_tokens", "duration_ms", "provider_duration_ms")}
    if (
        result["total_tokens"] is not None
        and result["input_tokens"] is not None
        and result["output_tokens"] is not None
        and result["total_tokens"] < result["input_tokens"] + result["output_tokens"]
    ):
        result["total_tokens"] = None
    return result


def _provider_config_id(work: _Work) -> UUID | None:
    return work.batch.backup_llm_config_id if work.attempt.backup_of_attempt_id is not None else work.execution.llm_config_id


def _safe_http_status(value: object) -> int | None:
    """Accept only a real HTTP status for durable provider metadata."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599 else None


def _safe_provider_error(exc: AppError) -> tuple[str | None, int | None]:
    """Extract controlled provider metadata without retaining provider text."""
    details = exc.details if isinstance(exc.details, dict) else {}
    http_status = _safe_http_status(details.get("provider_http_status"))
    raw_code = details.get("provider_error_code")
    # AppError codes describe our application boundary, rather than provider
    # metadata, and may not be copied into provider_error_code.
    if raw_code is not None or http_status is not None:
        return safe_provider_error_code(raw_code, status_code=http_status), http_status
    return _CONTROLLED_PROVIDER_ERROR_BY_APP_CODE.get(exc.code), None


def _credential_ok(config: TeamLlmConfig, credential: object | None) -> bool:
    mode = config.auth_mode.value
    return ((mode in {"none", "google_adc"} and credential is None)
            or (mode == "bearer" and isinstance(credential, str) and bool(credential.strip()))
            or (mode == "google_service_account" and credential is not None))

def _lock_work(db: Session, execution_id: UUID, *, status: ConsultationSplitExecutionStatus) -> _Work | None:
    identity = db.get(ConsultationSplitExecution, execution_id)
    if identity is None:
        return None
    scope = lock_consultation_split_source_scope(db, owner_user_id=identity.owner_user_id, transcript_id=identity.transcript_id)
    if scope is None:
        return None
    owner, transcript = scope.owner, scope.transcript
    execution = db.scalar(
        select(ConsultationSplitExecution)
        .where(ConsultationSplitExecution.id == execution_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if execution is None or execution.kind is not ConsultationSplitExecutionKind.generation or execution.status is not status or execution.batch_id is None:
        return None
    batch = db.scalar(select(ConsultationSplitBatch).where(ConsultationSplitBatch.id == execution.batch_id).execution_options(populate_existing=True).with_for_update())
    analysis = db.scalar(select(ConsultationSplitAnalysis).where(ConsultationSplitAnalysis.id == batch.analysis_id).execution_options(populate_existing=True).with_for_update()) if batch and batch.analysis_id else None
    primary_attempt = db.scalar(select(ProviderAttempt).where(
        ProviderAttempt.consultation_split_execution_id == execution_id,
        ProviderAttempt.backup_of_attempt_id.is_(None),
    ).execution_options(populate_existing=True).with_for_update())
    attempt = effective_provider_attempt(db, primary=primary_attempt, lock=True) if primary_attempt is not None else None
    dispatch = db.scalar(select(TaskDispatchOutbox).where(TaskDispatchOutbox.source_kind == TaskDispatchSourceKind.consultation_split_execution, TaskDispatchOutbox.source_id == execution_id).execution_options(populate_existing=True).with_for_update())
    if not all((batch, attempt, primary_attempt, dispatch)) or attempt.attempt_kind.value != "consultation_split_generation":
        return None
    topics = db.scalars(
        select(ConsultationSplitBatchTopic)
        .where(ConsultationSplitBatchTopic.batch_id == batch.id)
        .order_by(ConsultationSplitBatchTopic.topic_order)
        .with_for_update()
    ).all()
    outcomes = db.scalars(select(ConsultationSplitTopicOutcome).where(ConsultationSplitTopicOutcome.batch_topic_id.in_([topic.id for topic in topics])).with_for_update()).all()
    try:
        _require_lineage(db, owner, batch)
    except AppError:
        return None
    if (owner.is_system_admin or owner.team_id != transcript.team_id or batch.owner_user_id != owner.id or batch.team_id != owner.team_id
        or execution.owner_user_id != owner.id or execution.team_id != owner.team_id
        or batch.transcript_id != transcript.id or (batch.analysis_id is not None and (analysis is None
            or analysis.owner_user_id != owner.id or analysis.transcript_id != transcript.id
            or analysis.retention_expires_at != transcript.retention_expires_at))
        or (batch.analysis_id is None and (analysis is not None or batch.problem_plan_id is None))
        or execution.retention_expires_at != transcript.retention_expires_at or batch.retention_expires_at != transcript.retention_expires_at
        or len(outcomes) != len(topics)
        or dispatch.dispatch_kind.value != "consultation_split_generation" or dispatch.state not in {TaskDispatchState.pending, TaskDispatchState.published}):
        return None
    materialization_version = (
        db.scalar(
            select(TranscriptVersion)
            .where(TranscriptVersion.id == batch.materialization_transcript_version_id)
            .with_for_update()
        )
        if batch.materialization_transcript_version_id is not None
        else None
    )
    return _Work(
        owner, transcript, batch, analysis, execution, attempt, primary_attempt, dispatch, topics,
        {outcome.batch_topic_id: outcome for outcome in outcomes}, materialization_version,
    )


def _has_valid_materialization_binding(db: Session, work: _Work) -> bool:
    """Require the confirmation-bound version; workers must never create one."""
    version = work.materialization_transcript_version
    try:
        require_batch_materialization_version(
            db,
            batch=work.batch, transcript_id=work.transcript.id, version=version,
        )
    except AppError:
        return False
    return (
        work.batch.retention_expires_at == work.transcript.retention_expires_at
        and work.execution.retention_expires_at == work.transcript.retention_expires_at
    )

def _terminal(db: Session, work: _Work, code: str, *, submitted: bool, usage: dict[str, int | None] | None = None,
              provider_error_code: str | None = None, provider_http_status: int | None = None,
              retain_partial_for_recovery: bool = False, timeout_waived: bool = False) -> SplitGenerationRuntimeResult:
    now = utcnow()
    if submitted:
        if timeout_waived:
            settled_attempt = settle_provider_attempt_timeout_waived(db, attempt_id=work.attempt.id)
        elif usage and usage["total_tokens"] is not None:
            settled_attempt = settle_provider_attempt_tokens(db, attempt_id=work.attempt.id, reported_total_tokens=usage["total_tokens"], reported_input_tokens=usage["input_tokens"], reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.failed)
        else:
            settled_attempt = settle_provider_attempt_unknown_tokens(db, attempt_id=work.attempt.id)
        settled_attempt.error_code = "llm_provider_timeout" if timeout_waived else code
        settled_attempt.provider_error_code = provider_error_code
        settled_attempt.provider_http_status = provider_http_status
        event_type = ProviderUsageEventType.failed
    else:
        cancel_provider_attempt(db, attempt_id=work.attempt.id, now=now)
        if work.dispatch.state is TaskDispatchState.pending: cancel_pending_task_dispatch(db, task_id=work.dispatch.task_id)
        event_type = None
    work.execution.status = ConsultationSplitExecutionStatus.failed
    work.execution.error_code = code
    work.execution.provider_error_code = provider_error_code
    work.execution.provider_http_status = provider_http_status
    work.execution.completed_at = now
    recovery = retain_partial_for_recovery or (work.execution.attempt_no > 1 and work.batch.status in {
        ConsultationSplitBatchStatus.partially_ready, ConsultationSplitBatchStatus.generating,
    })
    work.batch.status = ConsultationSplitBatchStatus.partially_ready if recovery else ConsultationSplitBatchStatus.failed
    work.batch.error_code = code; work.batch.completed_at = now
    for outcome in work.outcomes.values():
        if recovery and outcome.status is ConsultationSplitTopicOutcomeStatus.validated:
            continue
        outcome.status = ConsultationSplitTopicOutcomeStatus.failed; outcome.error_code = code
    if event_type:
        db.add(ProviderUsageEvent(team_id=work.transcript.team_id, owner_user_id=work.owner.id, transcript_id=work.transcript.id,
            consultation_split_execution_id=work.execution.id, llm_config_id=_provider_config_id(work),
            feature_type=ProviderFeatureType.consultation_split_generation, event_type=event_type, status="failed",
            provider_adapter=work.attempt.provider_adapter, model_name=work.attempt.provider_model, error_code=code,
            provider_error_code=provider_error_code, provider_http_status=provider_http_status,
            prompt_tokens=usage["input_tokens"] if usage and not timeout_waived else None,
            completion_tokens=usage["output_tokens"] if usage and not timeout_waived else None,
            total_tokens=usage["total_tokens"] if usage and not timeout_waived else None))
    db.commit()
    # A recovery has now failed terminally, so its survivor set cannot change.
    # Queue the optional checker only at this stable boundary; never let a
    # checker race an active recovery and snapshot an obsolete subset.
    if recovery and work.execution.attempt_no > 1:
        _queue_verification_after_terminal_recovery(db, work)
    return SplitGenerationRuntimeResult("failed", work.execution.id, code)


def _queue_verification_after_terminal_recovery(db: Session, work: _Work) -> None:
    """Queue optional verification after a recovery has reached a stable end."""
    scope = lock_consultation_split_source_scope(
        db, owner_user_id=work.owner.id, transcript_id=work.transcript.id,
    )
    if scope is None:
        db.rollback()
        return
    batch = db.scalar(select(ConsultationSplitBatch).where(
        ConsultationSplitBatch.id == work.batch.id,
        ConsultationSplitBatch.status == ConsultationSplitBatchStatus.partially_ready,
    ).with_for_update())
    if batch is None:
        db.rollback()
        return
    from app.services.consultation_split_verification_queue import queue_split_verification_or_mark_unchecked
    queued = queue_split_verification_or_mark_unchecked(
        db, batch=batch, target_status=ConsultationSplitBatchStatus.partially_ready,
    )
    if not queued.checked:
        batch.status = ConsultationSplitBatchStatus.partially_ready
    db.commit()
    if queued.dispatch_task_id is not None:
        from app.services.task_outbox import try_publish_task_dispatch_safely
        try_publish_task_dispatch_safely(queued.dispatch_task_id)


def _try_pre_submit_backup_generation(db: Session, *, work: _Work,
                                     credential_error: AppError) -> SplitGenerationRuntimeResult | None:
    """Replace a reserved generation attempt after a classified credential rejection."""
    if not can_failover(tag_provider_failure(credential_error)):
        return None
    execution_id = work.execution.id
    db.rollback()
    with Session(bind=db.get_bind(), future=True) as lookup:
        execution = lookup.get(ConsultationSplitExecution, execution_id)
        batch = lookup.get(ConsultationSplitBatch, execution.batch_id) if execution and execution.batch_id else None
        owner = lookup.get(User, execution.owner_user_id) if execution else None
        if execution is None or batch is None or owner is None:
            return None
        try:
            backup = read_backup_provider(lookup, source=batch)
            primary_request = read_split_execution_json(lookup, owner, execution=execution, field="request_payload_encrypted")
        except AppError:
            return None
        if backup is None or not isinstance(primary_request, dict):
            return None
        if not backup_is_distinct(primary_config_id=execution.llm_config_id,
                                  primary_model=execution.provider_model, backup_provider=backup):
            return None
        plan = read_split_batch_json(lookup, owner, batch=batch, field="confirmed_plan_encrypted") or {}
        all_topics = _topics_from_plan(plan)
        if execution.attempt_no == 1:
            schema_topics = all_topics
        else:
            rows = lookup.scalars(select(ConsultationSplitBatchTopic).where(
                ConsultationSplitBatchTopic.batch_id == batch.id).order_by(ConsultationSplitBatchTopic.topic_order)).all()
            outcomes = lookup.scalars(select(ConsultationSplitTopicOutcome).where(
                ConsultationSplitTopicOutcome.batch_topic_id.in_([row.id for row in rows]))).all()
            outcome_map = {row.batch_topic_id: row for row in outcomes}
            failed_ids = {row.topic_uuid for row in rows
                if row.disposition is ConsultationSplitTopicDisposition.separate_note
                and outcome_map.get(row.id) is not None
                and outcome_map[row.id].status in {ConsultationSplitTopicOutcomeStatus.pending, ConsultationSplitTopicOutcomeStatus.failed}}
            schema_topics = [topic for topic in all_topics if topic.topic_uuid in failed_ids]
        if not schema_topics:
            return None
        schema = split_generation_response_json_schema(schema_topics)
        config = lookup.get(TeamLlmConfig, UUID(backup.llm_config_id))
        if config is None or config.team_id != execution.team_id:
            return None
        cap = llm_runtime.request_output_token_cap(primary_request)
        if not isinstance(cap, int) or cap <= 0:
            return None
        cap = min(cap, llm_runtime.writing_output_token_cap(
            adapter_kind=backup.adapter_kind, model=backup.model,
            nominal_cap=GENERATION_OUTPUT_TOKEN_CAP,
            provider_preset=backup.provider_preset, base_url=backup.base_url,
        ))
        try:
            validate_provider_snapshot_for_config(backup.to_dict(), config=config, expected_model=backup.model)
            request = prepare_backup_request(backup, primary_request, owner.id,
                output_token_cap=cap, response_json_schema=schema)
            credential = resolve_generation_credential(config)
        except (AppError, TypeError, ValueError):
            return None
        lookup.expunge(config)
    locked = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.queued)
    if (locked is None or locked.attempt.id != locked.primary_attempt.id
        or locked.primary_attempt.status is not AttemptStatus.reserved
        or locked.primary_attempt.reservation_valid_until <= utcnow()
        or transcript_is_expired(locked.transcript)
        or not _has_valid_materialization_binding(db, locked)
        or locked.batch.status not in {ConsultationSplitBatchStatus.generation_queued, ConsultationSplitBatchStatus.partially_ready}):
        db.rollback()
        return None
    try:
        if read_split_execution_json(db, locked.owner, execution=locked.execution, field="request_payload_encrypted") != primary_request:
            db.rollback()
            return None
    except AppError:
        db.rollback()
        return None
    try:
        require_supported_execution_context()
    except AppError as exc:
        return _terminal(db, locked, exc.code, submitted=False)
    cap = llm_runtime.request_output_token_cap(request)
    if not isinstance(cap, int) or cap <= 0:
        db.rollback()
        return None
    texts = (tuple(item["content"] for item in request["messages"] if isinstance(item, dict) and isinstance(item.get("content"), str))
        if isinstance(request.get("messages"), list) else
        (llm_runtime.gemini_request_from_snapshot(request).system_message,
         llm_runtime.gemini_request_from_snapshot(request).user_message))
    now = utcnow()
    cancel_provider_attempt(db, attempt_id=locked.primary_attempt.id, now=now)
    try:
        with db.begin_nested():
            child = reserve_backup_attempt(db, primary=locked.primary_attempt, provider=backup,
                reserved_units=estimate_token_reservation(texts, max_completion_tokens=cap), now=now)
    except AppError as exc:
        _terminal(db, locked, exc.code, submitted=False)
        return SplitGenerationRuntimeResult("failed", execution_id, exc.code)
    mark_provider_attempt_submitted(db, attempt_id=child.id, now=now,
        deadline_at=now + timedelta(seconds=SPLIT_GENERATION_PROVIDER_DEADLINE_SECONDS))
    locked.execution.status = ConsultationSplitExecutionStatus.processing
    locked.execution.started_at = now
    locked.batch.status = ConsultationSplitBatchStatus.generating
    db.commit()
    _record_generation_trace_outcome(db, attempt_id=locked.primary_attempt.id, decision="backup",
        not_dispatched=True, error_code="llm_invalid_credential")
    try:
        with provider_attempt_execution(db, attempt_id=child.id, maximum_seconds=90):
            text, usage = llm_runtime.invoke_llm(snapshot=backup, credential=credential, request_body=request)
    except AppError as exc:
        _record_generation_trace_outcome(db, attempt_id=child.id, decision="terminal", error_code=exc.code)
        work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        if (work is None or work.attempt.id != child.id
            or work.attempt.status is not AttemptStatus.submitted
            or work.attempt.deadline_at is None or work.attempt.deadline_at <= utcnow()
            or transcript_is_expired(work.transcript)
            or not _has_valid_materialization_binding(db, work)):
            db.rollback()
            return SplitGenerationRuntimeResult("in_flight", execution_id)
        return _terminal(db, work, "consultation_split_provider_failed", submitted=True,
            timeout_waived=exc.code == "llm_provider_timeout")
    current = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
    if (current is None or current.attempt.id != child.id or current.attempt.status is not AttemptStatus.submitted
        or current.attempt.deadline_at is None or current.attempt.deadline_at <= utcnow()
        or transcript_is_expired(current.transcript)
        or not _has_valid_materialization_binding(db, current)):
        db.rollback()
        return SplitGenerationRuntimeResult("in_flight", execution_id)
    if not isinstance(text, str) or len(text) > RECOVERABLE_GENERATION_RESPONSE_MAX_CHARS:
        return _terminal(db, current, "consultation_split_generation_invalid_output", submitted=True, usage=_usage(usage))
    current.execution.recoverable_response_encrypted = encrypt_json_for_existing_owner(
        db, owner_user_id=current.owner.id, table="consultation_split_executions",
        field="recoverable_response_encrypted", record_id=current.execution.id,
        plaintext={"text": text, "usage": _usage(usage)})
    db.commit()
    return _finalize(db, execution_id)

def _try_backup_generation(db: Session, *, execution_id: UUID, error: AppError,
                           usage: dict[str, int | None] | None = None) -> SplitGenerationRuntimeResult | None:
    """Submit one backup from the immutable request, preserving split lineage."""
    tag_provider_failure(error)
    if not can_failover(error):
        return None
    if db.in_transaction():
        db.rollback()
    with Session(bind=db.get_bind(), future=True) as lookup:
        execution = lookup.get(ConsultationSplitExecution, execution_id)
        batch = lookup.get(ConsultationSplitBatch, execution.batch_id) if execution and execution.batch_id else None
        owner = lookup.get(User, execution.owner_user_id) if execution else None
        if execution is None or batch is None or owner is None:
            return None
        try:
            backup = read_backup_provider(lookup, source=batch)
            primary_request = read_split_execution_json(lookup, owner, execution=execution, field="request_payload_encrypted")
        except AppError:
            return None
        if backup is None or not isinstance(primary_request, dict):
            return None
        if not backup_is_distinct(primary_config_id=execution.llm_config_id,
                                  primary_model=execution.provider_model, backup_provider=backup):
            return None
        cap = llm_runtime.request_output_token_cap(primary_request)
        if not isinstance(cap, int) or cap <= 0:
            return None
        cap = min(cap, llm_runtime.writing_output_token_cap(
            adapter_kind=backup.adapter_kind, model=backup.model,
            nominal_cap=GENERATION_OUTPUT_TOKEN_CAP,
            provider_preset=backup.provider_preset, base_url=backup.base_url,
        ))
        plan = read_split_batch_json(lookup, owner, batch=batch, field="confirmed_plan_encrypted") or {}
        all_topics = _topics_from_plan(plan)
        if execution.attempt_no == 1:
            schema_topics = all_topics
        else:
            topic_rows = lookup.scalars(select(ConsultationSplitBatchTopic).where(
                ConsultationSplitBatchTopic.batch_id == batch.id).order_by(ConsultationSplitBatchTopic.topic_order)).all()
            outcomes = lookup.scalars(select(ConsultationSplitTopicOutcome).where(
                ConsultationSplitTopicOutcome.batch_topic_id.in_([row.id for row in topic_rows]))).all()
            outcome_map = {row.batch_topic_id: row for row in outcomes}
            failed_ids = {row.topic_uuid for row in topic_rows
                if row.disposition is ConsultationSplitTopicDisposition.separate_note
                and outcome_map.get(row.id) is not None
                and outcome_map[row.id].status in {ConsultationSplitTopicOutcomeStatus.pending, ConsultationSplitTopicOutcomeStatus.failed}}
            schema_topics = [topic for topic in all_topics if topic.topic_uuid in failed_ids]
        if not schema_topics:
            return None
        schema = split_generation_response_json_schema(schema_topics)
        config = lookup.get(TeamLlmConfig, UUID(backup.llm_config_id))
        if config is None or config.team_id != execution.team_id:
            return None
        try:
            validate_provider_snapshot_for_config(backup.to_dict(), config=config, expected_model=backup.model)
            request = prepare_backup_request(backup, primary_request, owner.id,
                output_token_cap=cap, response_json_schema=schema)
            credential = resolve_generation_credential(config)
        except (AppError, TypeError, ValueError):
            return None
        lookup.expunge(config)
    work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
    if (work is None or work.attempt.id != work.primary_attempt.id
        or work.primary_attempt.status is not AttemptStatus.submitted
        or transcript_is_expired(work.transcript) or not _has_valid_materialization_binding(db, work)):
        db.rollback()
        return None
    try:
        if read_split_execution_json(db, work.owner, execution=work.execution, field="request_payload_encrypted") != primary_request:
            db.rollback()
            return None
    except AppError:
        db.rollback()
        return None
    try:
        require_supported_execution_context()
    except AppError:
        db.rollback()
        return None
    provider_error_code, http_status = _safe_provider_error(error)
    timeout_waived = error.code == "llm_provider_timeout"
    if timeout_waived:
        settled = settle_provider_attempt_timeout_waived(db, attempt_id=work.primary_attempt.id)
    elif usage and usage.get("total_tokens") is not None:
        settled = settle_provider_attempt_tokens(db, attempt_id=work.primary_attempt.id,
            reported_total_tokens=usage["total_tokens"], reported_input_tokens=usage["input_tokens"],
            reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.failed)
    else:
        settled = settle_provider_attempt_unknown_tokens(db, attempt_id=work.primary_attempt.id)
    settled.error_code = error.code
    settled.provider_error_code = provider_error_code
    settled.provider_http_status = http_status
    db.add(ProviderUsageEvent(team_id=work.transcript.team_id, owner_user_id=work.owner.id,
        transcript_id=work.transcript.id, consultation_split_execution_id=work.execution.id,
        llm_config_id=work.execution.llm_config_id, feature_type=ProviderFeatureType.consultation_split_generation,
        event_type=ProviderUsageEventType.failed, status="failed", provider_adapter=work.primary_attempt.provider_adapter,
        model_name=work.primary_attempt.provider_model, error_code=error.code,
        provider_error_code=provider_error_code, provider_http_status=http_status,
        prompt_tokens=usage.get("input_tokens") if usage and not timeout_waived else None,
        completion_tokens=usage.get("output_tokens") if usage and not timeout_waived else None,
        total_tokens=usage.get("total_tokens") if usage and not timeout_waived else None))
    if isinstance(request.get("messages"), list):
        texts = tuple(item["content"] for item in request["messages"]
                      if isinstance(item, dict) and isinstance(item.get("content"), str))
    elif isinstance(request.get("contents"), list):
        parsed_request = llm_runtime.gemini_request_from_snapshot(request)
        texts = (parsed_request.system_message, parsed_request.user_message)
    else:
        db.rollback()
        return None
    try:
        with db.begin_nested():
            child = reserve_backup_attempt(db, primary=work.primary_attempt, provider=backup,
                reserved_units=estimate_token_reservation(texts,
                    max_completion_tokens=llm_runtime.request_output_token_cap(request) or cap), now=utcnow())
    except AppError as exc:
        now = utcnow()
        work.execution.status = ConsultationSplitExecutionStatus.failed
        work.execution.error_code = exc.code
        work.execution.completed_at = now
        recover = any(item.status is ConsultationSplitTopicOutcomeStatus.validated for item in work.outcomes.values())
        work.batch.status = ConsultationSplitBatchStatus.partially_ready if recover else ConsultationSplitBatchStatus.failed
        work.batch.error_code = exc.code
        work.batch.completed_at = now
        for outcome in work.outcomes.values():
            if outcome.status is not ConsultationSplitTopicOutcomeStatus.validated:
                outcome.status = ConsultationSplitTopicOutcomeStatus.failed
                outcome.error_code = exc.code
        db.commit()
        if recover and work.execution.attempt_no > 1:
            _queue_verification_after_terminal_recovery(db, work)
        return SplitGenerationRuntimeResult("failed", execution_id, exc.code)
    now = utcnow()
    # The response that caused failover belongs to the primary attempt. Clear
    # it in the same transaction that makes the backup submitted, so duplicate
    # delivery cannot finalize that stale response against the live child.
    work.execution.recoverable_response_encrypted = None
    mark_provider_attempt_submitted(db, attempt_id=child.id, now=now,
        deadline_at=now + timedelta(seconds=SPLIT_GENERATION_PROVIDER_DEADLINE_SECONDS))
    db.commit()
    _record_generation_trace_outcome(db, attempt_id=work.primary_attempt.id, decision="backup")
    try:
        with provider_attempt_execution(db, attempt_id=child.id, maximum_seconds=90):
            text, raw_usage = llm_runtime.invoke_llm(snapshot=backup, credential=credential, request_body=request)
    except AppError as exc:
        tagged = tag_provider_failure(exc)
        _record_generation_trace_outcome(db, attempt_id=child.id, decision="terminal", error_code=tagged.code)
        work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        if (work is None or work.attempt.id != child.id
            or work.attempt.status is not AttemptStatus.submitted
            or work.attempt.deadline_at is None or work.attempt.deadline_at <= utcnow()
            or transcript_is_expired(work.transcript)
            or not _has_valid_materialization_binding(db, work)):
            db.rollback()
            return SplitGenerationRuntimeResult("in_flight", execution_id)
        details = tagged.details if isinstance(tagged.details, dict) else {}
        return _terminal(db, work, "consultation_split_provider_failed", submitted=True,
            provider_error_code=_safe_provider_error(tagged)[0], provider_http_status=_safe_provider_error(tagged)[1],
            timeout_waived=tagged.code == "llm_provider_timeout")
    work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
    if (work is None or work.attempt.id != child.id
        or work.attempt.status is not AttemptStatus.submitted
        or work.attempt.deadline_at is None or work.attempt.deadline_at <= utcnow()
        or transcript_is_expired(work.transcript)
        or not _has_valid_materialization_binding(db, work)):
        db.rollback()
        return SplitGenerationRuntimeResult("in_flight", execution_id)
    if not isinstance(text, str) or len(text) > RECOVERABLE_GENERATION_RESPONSE_MAX_CHARS:
        return _terminal(db, work, "consultation_split_generation_invalid_output", submitted=True, usage=_usage(raw_usage))
    work.execution.recoverable_response_encrypted = encrypt_json_for_existing_owner(
        db, owner_user_id=work.owner.id, table="consultation_split_executions",
        field="recoverable_response_encrypted", record_id=work.execution.id,
        plaintext={"text": text, "usage": _usage(raw_usage)},
    )
    db.commit()
    return _finalize(db, execution_id)


def _prepared(db: Session, execution_id: UUID) -> tuple[_Work, LlmProviderSnapshot, dict[str, object], object] | SplitGenerationRuntimeResult | None:
    # Read the config in a separate session so vault resolution cannot occur in
    # the final database transaction.
    if db.in_transaction():
        raise AppError(500, "consultation_split_pre_submit_transaction_active", "Split generation preparation requires a clean database session")
    config = read_queued_split_phase_config(
        db, execution_id=execution_id, kind=ConsultationSplitExecutionKind.generation,
    )
    preliminary_identity = _credential_config_identity(config) if config is not None else None
    credential = None
    credential_error = None
    try:
        credential = resolve_generation_credential(config) if config else None
    except AppError as exc:
        credential_error = exc
        if (config is not None and exc.code == "business_rule_violation" and not config.vault_secret_ref
            and config.auth_mode.value not in {"none", "google_adc"}):
            credential_error = AppError(401, "llm_invalid_credential", "The LLM provider credential is not configured")
    except (TypeError, ValueError):
        credential_error = AppError(401, "llm_invalid_credential", "The LLM provider credential is invalid")
    work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.queued)
    if work is None: db.rollback(); return None
    now = utcnow()
    if transcript_is_expired(work.transcript, now=now) or work.attempt.reservation_valid_until <= now:
        return _terminal(db, work, "consultation_split_source_expired" if transcript_is_expired(work.transcript, now=now) else "consultation_split_reservation_expired", submitted=False)
    if not _has_valid_materialization_binding(db, work):
        return _terminal(db, work, "consultation_split_materialization_binding_invalid", submitted=False)
    config = db.scalar(select(TeamLlmConfig).where(TeamLlmConfig.id == work.execution.llm_config_id).with_for_update()) if work.execution.llm_config_id else None
    if config is None or config.team_id != work.transcript.team_id:
        return _terminal(db, work, "consultation_split_provider_config_invalid", submitted=False)
    if preliminary_identity is None or _credential_config_identity(config) != preliminary_identity:
        return _terminal(db, work, "consultation_split_provider_config_invalid", submitted=False)
    try:
        snapshot_data = read_split_execution_json(db, work.owner, execution=work.execution, field="provider_snapshot_encrypted")
        snapshot_data_batch = read_split_batch_json(db, work.owner, batch=work.batch, field="provider_snapshot_encrypted")
        validated = validate_provider_snapshot_for_config(snapshot_data, config=config, expected_model=work.execution.provider_model)
        if validated != snapshot_data_batch: raise AppError(422, "invalid", "invalid")
        provider = LlmProviderSnapshot(**validated)
        source = read_split_batch_json(db, work.owner, batch=work.batch, field="source_snapshot_encrypted") or {}
        clinical = read_split_batch_json(db, work.owner, batch=work.batch, field="clinical_snapshot_encrypted") or {}
        plan = read_split_batch_json(db, work.owner, batch=work.batch, field="confirmed_plan_encrypted") or {}
        options = read_split_batch_json(db, work.owner, batch=work.batch, field="note_options_snapshot_encrypted") or {}
        is_recovery = work.execution.attempt_no > 1
        if is_recovery:
            failed = [topic.topic_uuid for topic in work.topics if topic.disposition is ConsultationSplitTopicDisposition.separate_note and work.outcomes[topic.id].status is ConsultationSplitTopicOutcomeStatus.failed]
            siblings = {topic.topic_uuid: read_split_topic_outcome_output(db, work.owner, outcome=work.outcomes[topic.id])
                        for topic in work.topics if work.outcomes[topic.id].status is ConsultationSplitTopicOutcomeStatus.validated}

        def build_request(
            *, legacy_length_budget: bool = False, legacy_provider_schema: bool = False,
            legacy_nominal_cap: bool = False,
        ):
            inputs = {
                "source_snapshot": source, "clinical_snapshot": clinical,
                "confirmed_plan": plan, "note_options_snapshot": options,
                "legacy_length_budget": legacy_length_budget,
            }
            if not legacy_length_budget and not legacy_nominal_cap:
                inputs["output_token_cap_override"] = llm_runtime.writing_output_token_cap(
                    adapter_kind=provider.adapter_kind, model=provider.model,
                    nominal_cap=GENERATION_OUTPUT_TOKEN_CAP, provider_preset=provider.provider_preset,
                    base_url=provider.base_url,
                )
            elif legacy_nominal_cap:
                inputs["output_token_cap_override"] = GENERATION_OUTPUT_TOKEN_CAP
            if is_recovery:
                prepared = prepare_split_generation_recovery_request(
                    **inputs, failed_topic_uuids=failed, accepted_sibling_outputs=siblings,
                    legacy_provider_schema=legacy_provider_schema,
                )
            else:
                prepared = prepare_split_generation_request(**inputs)
            return split_generation_request_snapshot(
                prepared, adapter_kind=config.adapter_kind, model=provider.model, user_id=work.owner.id,
            )

        stored_request = read_split_execution_json(db, work.owner, execution=work.execution, field="request_payload_encrypted")
        request = build_request()
        if request != stored_request:
            # Work accepted before provider-aware clamping retains its exact
            # 30,000-token request and reservation.
            request = build_request(legacy_nominal_cap=True)
        if request != stored_request:
            # Older requests retain their note-length cap and broader recovery schema.
            request = build_request(legacy_length_budget=True)
            if request != stored_request and is_recovery:
                request = build_request(legacy_length_budget=True, legacy_provider_schema=True)
        if request != stored_request: raise AppError(422, "invalid", "invalid")
    except (AppError, UnicodeDecodeError, KeyError, TypeError):
        return _terminal(db, work, "consultation_split_provider_binding_invalid", submitted=False)
    if not _credential_ok(config, credential):
        credential_error = credential_error or AppError(401, "llm_invalid_credential", "The LLM provider credential is invalid")
        if can_failover(tag_provider_failure(credential_error)):
            result = _try_pre_submit_backup_generation(db, work=work, credential_error=credential_error)
            if result is not None:
                return result
            work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.queued)
            if work is None:
                db.rollback()
                return SplitGenerationRuntimeResult("noop", execution_id)
        return _terminal(db, work, "consultation_split_credential_unavailable", submitted=False)
    return work, provider, request, credential

def _submit(db: Session, work: _Work) -> bool:
    now = utcnow()
    allowed_batch_statuses = {ConsultationSplitBatchStatus.generation_queued, ConsultationSplitBatchStatus.partially_ready}
    if work.batch.status not in allowed_batch_statuses or work.attempt.status is not AttemptStatus.reserved: db.rollback(); return False
    try:
        require_supported_execution_context()
    except AppError as exc:
        _terminal(db, work, exc.code, submitted=False)
        return False
    mark_provider_attempt_submitted(db, attempt_id=work.attempt.id, now=now, deadline_at=now + timedelta(seconds=SPLIT_GENERATION_PROVIDER_DEADLINE_SECONDS))
    work.execution.status = ConsultationSplitExecutionStatus.processing
    work.execution.started_at = now
    work.execution.error_code = None
    work.execution.provider_error_code = None
    work.execution.provider_http_status = None
    work.batch.status = ConsultationSplitBatchStatus.generating
    db.commit(); return True

def _topics_from_plan(plan: dict[str, object]) -> list[SplitGenerationTopic]:
    result=[]
    grouped = plan.get("version") == 2
    rows = plan.get("notes", []) if grouped else plan.get("topics", [])
    for raw in rows:
        if not grouped and raw.get("disposition") != "separate_note": continue
        template=raw["template"]; sections=template["structured_sections"]
        keys=tuple(item["section_key"] for item in sections["sections"]) if template["mode"] == "structured" else ()
        result.append(SplitGenerationTopic(UUID(raw["topic_uuid"]), template["mode"], keys))
    return result


def _plan_output_notes(plan: dict[str, object]) -> list[dict[str, object]]:
    """Return immutable output-note snapshots for both plan generations."""
    rows = plan.get("notes", []) if plan.get("version") == 2 else plan.get("topics", [])
    if not isinstance(rows, list):
        raise AppError(500, "consultation_split_batch_invalid", "Split batch is unavailable")
    return [item for item in rows if isinstance(item, dict) and (plan.get("version") == 2 or item.get("disposition") == "separate_note")]

def _finalize(db: Session, execution_id: UUID) -> SplitGenerationRuntimeResult:
    work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
    if work is None: db.rollback(); return SplitGenerationRuntimeResult("noop", execution_id)
    if (
        work.attempt.status is not AttemptStatus.submitted
        or work.attempt.deadline_at is None
        or work.attempt.deadline_at <= utcnow()
        or transcript_is_expired(work.transcript)
    ):
        db.rollback()
        return SplitGenerationRuntimeResult("in_flight", execution_id)
    if not _has_valid_materialization_binding(db, work):
        return _terminal(db, work, "consultation_split_materialization_binding_invalid", submitted=True)
    parsed_response = False
    finalization_attempt_id = work.attempt.id
    try:
        response=read_split_execution_json(db, work.owner, execution=work.execution, field="recoverable_response_encrypted")
        if response is None:
            # A concurrent failover may have cleared the primary response
            # before this finalizer acquired the execution lock.
            db.rollback()
            return SplitGenerationRuntimeResult("in_flight", execution_id)
        text=response["text"]; usage=_usage(response.get("usage")); plan=read_split_batch_json(db, work.owner, batch=work.batch, field="confirmed_plan_encrypted")
        by_uuid={topic.topic_uuid: topic for topic in work.topics if topic.disposition is ConsultationSplitTopicDisposition.separate_note}
        target_uuids = {topic.topic_uuid for topic in work.topics if topic.disposition is ConsultationSplitTopicDisposition.separate_note and work.outcomes[topic.id].status in {ConsultationSplitTopicOutcomeStatus.pending, ConsultationSplitTopicOutcomeStatus.failed}}
        # A recovery request contains only failed siblings. Parse it against the
        # same target set, not the full confirmed plan: retained validated
        # siblings are immutable context and are intentionally absent from the
        # provider response.
        try:
            parsed=parse_split_generation_partial(
                text,
                topics=[topic for topic in _topics_from_plan(plan or {}) if topic.topic_uuid in target_uuids],
            )
            if target_uuids != {note.topic_uuid for note in parsed.notes} | set(parsed.failed_topic_uuids):
                raise AppError(502, "consultation_split_generation_invalid", "Split generation output was invalid")
        except AppError as parse_error:
            _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id, validation="invalid", error_code="consultation_split_generation_invalid")
            db.rollback()
            event = "consultation_split_generation_parse_failed"
            logger.warning(
                "event=%s execution_id=%s phase=%s",
                event, execution_id, "parse",
                extra={"event": event, "execution_id": str(execution_id), "phase": "parse",
                       "error_type": type(parse_error).__name__, "error_code": parse_error.code},
            )
            invalid = tag_output_validation_failure(AppError(502, "consultation_split_generation_invalid", "Split generation output was invalid"))
            backup_result = _try_backup_generation(db, execution_id=execution_id, error=invalid, usage=usage)
            if backup_result is not None:
                return backup_result
            current = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
            if current is None or current.attempt.id != finalization_attempt_id:
                db.rollback()
                return SplitGenerationRuntimeResult("in_flight", execution_id)
            # Preserve the established partial-recovery path when no backup is
            # available. The outer finalization handler treats this pure
            # parser failure as recoverable only for the first generation.
            _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id, decision="terminal")
            raise AppError(502, "consultation_split_generation_invalid", "Split generation output was invalid")
        parsed_response = True
        _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id, validation="accepted")

        # Split notes keep generic persisted document titles.  The one
        # provider-generated title belongs to the transcript and follows the
        # same auto-fill rule as ordinary note generation.  Apply it before
        # either partial recovery or final materialization is committed.
        phi_index = read_split_batch_phi_index(db, work.owner, batch=work.batch)
        if _transcript_title_can_be_auto_filled(work.transcript.title):
            work.transcript.title = reidentify_text(parsed.title, phi_index=phi_index)[:255]
            db.add(work.transcript)

        # A trustworthy envelope lets us retain independently valid work before
        # retrying missing siblings.  The accepted execution and ciphertext are
        # write-once: a retry cannot replace either value.
        for note in parsed.notes:
            topic=by_uuid[note.topic_uuid]; outcome=work.outcomes[topic.id]
            if outcome.status not in {ConsultationSplitTopicOutcomeStatus.pending, ConsultationSplitTopicOutcomeStatus.failed}: raise AppError(502, "invalid", "invalid")
            outcome.output_encrypted=encrypt_json_for_existing_owner(
                db, owner_user_id=work.owner.id, table="consultation_split_topic_outcomes",
                field="output_encrypted", record_id=outcome.id,
                plaintext={"content": note.content, "mode": note.mode},
            )
            outcome.accepted_execution_id = work.execution.id
            outcome.status=ConsultationSplitTopicOutcomeStatus.validated

        for topic_uuid in parsed.failed_topic_uuids:
            outcome = work.outcomes[by_uuid[topic_uuid].id]
            if outcome.status not in {ConsultationSplitTopicOutcomeStatus.pending, ConsultationSplitTopicOutcomeStatus.failed}:
                raise AppError(502, "invalid", "invalid")
            outcome.status = ConsultationSplitTopicOutcomeStatus.failed
            outcome.error_code = "consultation_split_generation_invalid_output"

        if parsed.failed_topic_uuids:
            # This execution did return a durable provider response, so it is
            # safely settled once.  Recovery is a separate, explicit execution
            # and never reuses this attempt or overwrites its siblings.
            settle_provider_attempt_tokens(db, attempt_id=work.attempt.id, reported_total_tokens=usage["total_tokens"] or 0, reported_input_tokens=usage["input_tokens"], reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.succeeded) if usage["total_tokens"] is not None else settle_provider_attempt_unknown_tokens(db, attempt_id=work.attempt.id, allow_timeout_waiver=False)
            now = utcnow()
            work.execution.status = ConsultationSplitExecutionStatus.completed
            work.execution.completed_at = now
            work.execution.recoverable_response_encrypted = None
            # The initial durable partial result is available for the sole
            # recovery decision. The queued recovery will move it back to
            # generating only when it has claimed its own submission.
            work.batch.status = ConsultationSplitBatchStatus.partially_ready
            work.batch.error_code = "consultation_split_generation_invalid_output"
            db.add(ProviderUsageEvent(team_id=work.transcript.team_id, owner_user_id=work.owner.id, transcript_id=work.transcript.id, consultation_split_execution_id=work.execution.id, llm_config_id=_provider_config_id(work), feature_type=ProviderFeatureType.consultation_split_generation, event_type=ProviderUsageEventType.completed, status="partially_ready", provider_adapter=work.attempt.provider_adapter, model_name=work.attempt.provider_model, prompt_tokens=usage["input_tokens"], completion_tokens=usage["output_tokens"], total_tokens=usage["total_tokens"]))
            db.commit()
            # A parsed, encrypted response is the only automatic-retry proof.
            # Do this before any optional verification. Queue construction
            # independently proves that attempt two has never existed.
            if work.execution.attempt_no == 1:
                from app.services.consultation_split_recovery import queue_automatic_split_recovery
                automatic = queue_automatic_split_recovery(
                    db, work.owner, transcript_id=work.transcript.id,
                    batch_id=work.batch.id, execution_id=work.execution.id,
                )
                if automatic is not None:
                    _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id, decision="retry")
                    return SplitGenerationRuntimeResult("ready", execution_id)
            # Either this recovery is terminal, or the automatic decision could
            # not safely create attempt two. The survivor set is now stable.
            _queue_verification_after_terminal_recovery(db, work)
            return SplitGenerationRuntimeResult("ready", execution_id)

        # All separate-note topics validated in this one transaction.  Recovery
        # retains earlier accepted ciphertext, so materialize the union rather
        # than silently omitting surviving siblings.
        if work.execution.attempt_no > 1:
            # The recovery's response has fixed the complete survivor set. Mark
            # its provider attempt and execution terminal before constructing a
            # checker snapshot, so the checker cannot coexist with an active
            # recovery for this stage.
            if usage["total_tokens"] is not None:
                settle_provider_attempt_tokens(db, attempt_id=work.attempt.id,
                    reported_total_tokens=usage["total_tokens"] or 0,
                    reported_input_tokens=usage["input_tokens"],
                    reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.succeeded)
            else:
                settle_provider_attempt_unknown_tokens(db, attempt_id=work.attempt.id, allow_timeout_waiver=False)
            now = utcnow()
            work.execution.status = ConsultationSplitExecutionStatus.completed
            work.execution.completed_at = now
            work.execution.recoverable_response_encrypted = None
            work.batch.status = ConsultationSplitBatchStatus.partially_ready
            # The checker queue performs an independent active-recovery query.
            # Flush this terminal transition first so it cannot see this same
            # execution as an active sibling on any supported session setting.
            db.flush()
        from app.services.consultation_split_verification_queue import queue_split_verification_or_mark_unchecked
        queued_verification = queue_split_verification_or_mark_unchecked(
            db, batch=work.batch, target_status=ConsultationSplitBatchStatus.ready)
        if queued_verification.checked:
            settle_provider_attempt_tokens(db, attempt_id=work.attempt.id, reported_total_tokens=usage["total_tokens"] or 0, reported_input_tokens=usage["input_tokens"], reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.succeeded) if usage["total_tokens"] is not None else settle_provider_attempt_unknown_tokens(db, attempt_id=work.attempt.id, allow_timeout_waiver=False)
            now = utcnow(); work.execution.status = ConsultationSplitExecutionStatus.completed; work.execution.completed_at = now; work.execution.recoverable_response_encrypted = None
            db.commit()
            if queued_verification.dispatch_task_id is not None:
                from app.services.task_outbox import try_publish_task_dispatch_safely
                try_publish_task_dispatch_safely(queued_verification.dispatch_task_id)
            return SplitGenerationRuntimeResult("ready", execution_id)
        complete_notes = list(parsed.notes)
        present = {note.topic_uuid for note in complete_notes}
        for topic in work.topics:
            if topic.disposition is not ConsultationSplitTopicDisposition.separate_note or topic.topic_uuid in present:
                continue
            outcome = work.outcomes[topic.id]
            if outcome.status is not ConsultationSplitTopicOutcomeStatus.validated:
                raise AppError(502, "invalid", "invalid")
            retained = read_split_topic_outcome_output(db, work.owner, outcome=outcome)
            if not isinstance(retained, dict):
                raise AppError(502, "invalid", "invalid")
            mode, content = retained.get("mode"), retained.get("content")
            if mode not in {"freeform", "structured"}:
                raise AppError(502, "invalid", "invalid")
            from app.services.consultation_split_generation import SplitGeneratedNote
            complete_notes.append(SplitGeneratedNote(topic_uuid=topic.topic_uuid, mode=mode, content=content))
        # Only now may documents be materialized. Provider output remains
        # redacted in the immutable outcome; the owner-facing document gets
        # its frozen placeholders restored at this final boundary.
        materialization_version = require_batch_materialization_version(
            db, batch=work.batch, transcript_id=work.transcript.id,
            version=work.materialization_transcript_version,
        )
        backup_snapshot = (read_backup_provider(db, source=work.batch)
            if work.attempt.backup_of_attempt_id is not None else None)
        accepted_request = read_split_execution_json(
            db, work.owner, execution=work.execution, field="request_payload_encrypted",
        )
        accepted_cap = llm_runtime.request_output_token_cap(accepted_request) if isinstance(accepted_request, dict) else None
        if not isinstance(accepted_cap, int) or accepted_cap <= 0:
            raise AppError(500, "consultation_split_provider_binding_invalid", "Consultation split content is unavailable")
        if backup_snapshot is not None:
            accepted_cap = min(accepted_cap, llm_runtime.writing_output_token_cap(
                adapter_kind=backup_snapshot.adapter_kind, model=backup_snapshot.model,
                nominal_cap=GENERATION_OUTPUT_TOKEN_CAP,
                provider_preset=backup_snapshot.provider_preset, base_url=backup_snapshot.base_url,
            ))
        provider_metadata = SplitDocumentProviderMetadata(
            _provider_config_id(work), work.attempt.provider_model,
            work.attempt.provider_adapter,
            backup_snapshot.base_url if backup_snapshot is not None else work.execution.provider_base_url,
            accepted_cap,
        )
        for note in complete_notes:
            topic=by_uuid[note.topic_uuid]; outcome=work.outcomes[topic.id]
            template=next(item["template"] for item in _plan_output_notes(plan) if UUID(item["topic_uuid"]) == note.topic_uuid)
            materialize_split_document(
                db, owner=work.owner, batch=work.batch, topic=topic,
                accepted_output={"content": note.content, "mode": note.mode},
                template_snapshot=template, phi_index=phi_index,
                materialization_version=materialization_version,
                provider_metadata=provider_metadata,
            )
            # Preserve the accepted ciphertext byte-for-byte.  Materialization
            # adds a document; it never rewrites provider output.
            outcome.status = ConsultationSplitTopicOutcomeStatus.ready
        # The schema has only pending/ready/failed.  Non-document dispositions
        # therefore reach the existing terminal ready state with encrypted,
        # metadata-only disposition evidence; they never remain pending.
        for topic in work.topics:
            if topic.disposition is ConsultationSplitTopicDisposition.separate_note:
                continue
            outcome = work.outcomes[topic.id]
            if outcome.status is ConsultationSplitTopicOutcomeStatus.ready:
                continue
            if outcome.status is not ConsultationSplitTopicOutcomeStatus.pending:
                raise AppError(502, "invalid", "invalid")
            outcome.output_encrypted = encrypt_json_for_existing_owner(
                db, owner_user_id=work.owner.id, table="consultation_split_topic_outcomes",
                field="output_encrypted", record_id=outcome.id,
                plaintext={"disposition": topic.disposition.value},
            )
            outcome.accepted_execution_id = work.execution.id
            outcome.status = ConsultationSplitTopicOutcomeStatus.ready
        if work.attempt.status is AttemptStatus.submitted:
            settle_provider_attempt_tokens(db, attempt_id=work.attempt.id, reported_total_tokens=usage["total_tokens"] or 0, reported_input_tokens=usage["input_tokens"], reported_output_tokens=usage["output_tokens"], outcome=AttemptOutcome.succeeded) if usage["total_tokens"] is not None else settle_provider_attempt_unknown_tokens(db, attempt_id=work.attempt.id, allow_timeout_waiver=False)
        now=utcnow(); work.execution.status=ConsultationSplitExecutionStatus.completed; work.execution.completed_at=now; work.execution.recoverable_response_encrypted=None; work.batch.status=ConsultationSplitBatchStatus.ready; work.batch.completed_at=now
        db.add(ProviderUsageEvent(team_id=work.transcript.team_id, owner_user_id=work.owner.id, transcript_id=work.transcript.id, consultation_split_execution_id=work.execution.id, llm_config_id=_provider_config_id(work), feature_type=ProviderFeatureType.consultation_split_generation, event_type=ProviderUsageEventType.completed, status="ready", provider_adapter=work.attempt.provider_adapter, model_name=work.attempt.provider_model, prompt_tokens=usage["input_tokens"], completion_tokens=usage["output_tokens"], total_tokens=usage["total_tokens"]))
        db.commit(); return SplitGenerationRuntimeResult("ready", execution_id)
    except Exception as finalize_error:
        event = "consultation_split_finalization_failed"
        logger.warning(
            "event=%s execution_id=%s phase=%s",
            event,
            execution_id,
            "finalize",
            extra={"event": event, "execution_id": str(execution_id), "phase": "finalize",
                   "error_type": type(finalize_error).__name__,
                   "error_code": finalize_error.code if isinstance(finalize_error, AppError) else "unexpected"},
        )
        db.rollback(); work=_lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        if work is None:
            return SplitGenerationRuntimeResult("in_flight", execution_id)
        if work.attempt.id != finalization_attempt_id:
            db.rollback()
            return SplitGenerationRuntimeResult("in_flight", execution_id)
        # A response was committed before finalization.  Unlike transport
        # failures, this is proof that retrying will not duplicate an uncertain
        # submitted request.  Consume the one automatic opportunity here too.
        recover = (
            not parsed_response
            and work.execution.attempt_no == 1
            and bool(work.execution.recoverable_response_encrypted)
        )
        result = _terminal(
            db, work, "consultation_split_generation_invalid_output", submitted=True,
            retain_partial_for_recovery=recover,
        )
        if recover:
            from app.services.consultation_split_recovery import queue_automatic_split_recovery
            automatic = queue_automatic_split_recovery(
                db, work.owner, transcript_id=work.transcript.id,
                batch_id=work.batch.id, execution_id=work.execution.id,
            )
            _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id,
                decision="retry" if automatic is not None else "terminal")
        else:
            _record_generation_trace_outcome(db, attempt_id=finalization_attempt_id, decision="terminal")
        return result

def process_consultation_split_generation_execution(db: Session, *, execution_id: UUID) -> SplitGenerationRuntimeResult:
    if db.in_transaction(): raise AppError(500, "consultation_split_runtime_transaction_active", "Split runtime requires a clean database session")
    with Session(bind=db.get_bind(), future=True) as read_db:
        state = read_db.get(ConsultationSplitExecution, execution_id)
        if state is not None:
            read_db.expunge(state)
    if state is None or state.kind is not ConsultationSplitExecutionKind.generation: return SplitGenerationRuntimeResult("noop", execution_id)
    if state.status is ConsultationSplitExecutionStatus.processing:
        return _finalize(db, execution_id) if state.recoverable_response_encrypted else SplitGenerationRuntimeResult("in_flight", execution_id)
    if state.status is not ConsultationSplitExecutionStatus.queued: return SplitGenerationRuntimeResult("ready" if state.status is ConsultationSplitExecutionStatus.completed else "failed", execution_id, state.error_code)
    prepared=_prepared(db, execution_id)
    if not isinstance(prepared, tuple): return prepared or SplitGenerationRuntimeResult("noop", execution_id)
    work, provider, request, credential=prepared
    submitted_attempt_id = work.attempt.id
    if not _submit(db, work):
        db.rollback()
        current = db.get(ConsultationSplitExecution, execution_id)
        if current is not None and current.status is ConsultationSplitExecutionStatus.failed:
            return SplitGenerationRuntimeResult("failed", execution_id, current.error_code)
        return SplitGenerationRuntimeResult("noop", execution_id)
    try:
        with provider_attempt_execution(db, attempt_id=work.attempt.id, maximum_seconds=90):
            text, raw_usage=llm_runtime.invoke_llm(snapshot=provider, credential=credential, request_body=request)
    except AppError as exc:
        tagged = tag_provider_failure(exc)
        backup_result = _try_backup_generation(db, execution_id=execution_id, error=tagged)
        if backup_result is not None:
            return backup_result
        _record_generation_trace_outcome(db, attempt_id=submitted_attempt_id, decision="terminal", error_code=tagged.code)
        provider_error_code, provider_http_status = _safe_provider_error(tagged)
        work=_lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        return _terminal(
            db, work, "consultation_split_provider_failed", submitted=True,
            provider_error_code=provider_error_code,
            provider_http_status=provider_http_status,
            timeout_waived=tagged.code == "llm_provider_timeout",
        ) if work else SplitGenerationRuntimeResult("in_flight", execution_id)
    except Exception:
        _record_generation_trace_outcome(db, attempt_id=submitted_attempt_id, decision="terminal")
        work=_lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        return _terminal(db, work, "consultation_split_provider_failed", submitted=True) if work else SplitGenerationRuntimeResult("in_flight", execution_id)
    work=_lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
    if work is None: db.rollback(); return SplitGenerationRuntimeResult("in_flight", execution_id)
    if (
        work.attempt.id != submitted_attempt_id
        or work.attempt.status is not AttemptStatus.submitted
        or work.attempt.deadline_at is None
        or work.attempt.deadline_at <= utcnow()
        or transcript_is_expired(work.transcript)
    ):
        db.rollback()
        return SplitGenerationRuntimeResult("in_flight", execution_id)
    # A returned (including empty) bounded string is a durable provider
    # outcome.  Persist it before parsing so finalization can safely consume
    # the single automatic recovery chance.  Exceptions/no response remain
    # uncertain submitted outcomes and never reach that path.
    if not isinstance(text, str) or len(text) > RECOVERABLE_GENERATION_RESPONSE_MAX_CHARS:
        _record_generation_trace_outcome(db, attempt_id=submitted_attempt_id, validation="invalid", error_code="consultation_split_generation_invalid")
        invalid = tag_output_validation_failure(AppError(502, "consultation_split_generation_invalid", "Split generation output was invalid"))
        backup_result = _try_backup_generation(db, execution_id=execution_id, error=invalid, usage=_usage(raw_usage))
        if backup_result is not None:
            return backup_result
        _record_generation_trace_outcome(db, attempt_id=submitted_attempt_id, decision="terminal")
        work = _lock_work(db, execution_id, status=ConsultationSplitExecutionStatus.processing)
        return _terminal(db, work, "consultation_split_generation_invalid_output", submitted=True, usage=_usage(raw_usage)) if work else SplitGenerationRuntimeResult("in_flight", execution_id)
    work.execution.recoverable_response_encrypted=encrypt_json_for_existing_owner(db, owner_user_id=work.owner.id, table="consultation_split_executions", field="recoverable_response_encrypted", record_id=work.execution.id, plaintext={"text": text, "usage": _usage(raw_usage)})
    db.commit(); return _finalize(db, execution_id)
