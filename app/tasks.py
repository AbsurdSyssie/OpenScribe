import base64
import logging
from datetime import datetime, timezone
from uuid import UUID

from app.celery_app import celery_app
from app.db import SessionLocal
from celery.exceptions import Retry
from app.models import ConsultationSplitExecution, ConsultationSplitExecutionKind, GeneratedDocument, TemplateSuggestionJob, TranscriptIngestionJob, utcnow
from app.services.template_suggestions import process_template_suggestion
from app.services.consultation_split_runtime import process_consultation_split_analysis_execution
from app.services.consultation_split_generation_runtime import process_consultation_split_generation_execution
from app.services.consultation_split_verification_runtime import process_consultation_split_verification_execution
from app.services.consultation_split_intent_progress import progress_consultation_split_intent
from app.services.templates import GeneratedDocumentWaitingForTranscript, process_generated_document
from app.services.transcripts import delete_expired_transcripts, expire_ingestion_source_audio, process_transcript_audio_cleanup_jobs, process_transcript_ingestion_job
from app.services.telehealth_apply import reconcile_processing_telehealth_captures
from app.services.audit_retention import expire_security_audit_events
from app.services.legal_content_retention import expire_legal_document_versions
from app.services.provider_secret_cleanup import process_provider_secret_cleanup_jobs
from app.services.task_outbox import publish_pending_task_dispatches
from app.services.quota_lifecycle import process_quota_lifecycle
from app.services.team_transfer import process_team_transfers


_consultation_split_worker_logger = logging.getLogger("openscribe.tasks")
_CONSULTATION_SPLIT_WORKER_FAILURE_EVENT = "consultation_split_worker_failed"
_GENERATION_TASK_FAILURE_EVENT = "generation_task_boundary_failed"


def _log_consultation_split_worker_failure(
    *, execution_id: UUID, phase: str, reason_code: str,
) -> None:
    """Record bounded worker diagnostics without exception or content details."""
    occurred_at = datetime.now(timezone.utc).isoformat()
    execution_id_text = str(execution_id)
    _consultation_split_worker_logger.error(
        "%s execution_id=%s phase=%s reason_code=%s occurred_at=%s",
        _CONSULTATION_SPLIT_WORKER_FAILURE_EVENT,
        execution_id_text,
        phase,
        reason_code,
        occurred_at,
        extra={
            "event": _CONSULTATION_SPLIT_WORKER_FAILURE_EVENT,
            "execution_id": execution_id_text,
            "phase": phase,
            "reason_code": reason_code,
            "occurred_at": occurred_at,
        },
    )


def _stamp_worker_received(db, *, model_class, record_id: UUID) -> None:
    """Set worker_received_at once on first task execution, not on retries."""
    record = db.get(model_class, record_id)
    if record is not None and record.worker_received_at is None:
        record.worker_received_at = utcnow()
        db.add(record)
        db.commit()


def _log_generation_task_failure(*, task: str, record_id: UUID | None, phase: str, reason_code: str) -> None:
    """Log only bounded task metadata; never pass provider/database exceptions through Celery."""
    task_name = task if task in {"ingestion", "generation", "template_suggestion"} else "other"
    phase_name = phase if phase in {"decode", "parse_id", "session", "stamp", "service", "cleanup"} else "other"
    reason = reason_code if reason_code in {"unexpected_error", "invalid_task_input"} else "unexpected_error"
    record_id_text = str(record_id) if isinstance(record_id, UUID) else "none"
    occurred_at = datetime.now(timezone.utc).isoformat()
    _consultation_split_worker_logger.error(
        "%s task=%s record_id=%s phase=%s reason_code=%s occurred_at=%s",
        _GENERATION_TASK_FAILURE_EVENT,
        task_name,
        record_id_text,
        phase_name,
        reason,
        occurred_at,
        extra={
            "event": _GENERATION_TASK_FAILURE_EVENT,
            "task": task_name,
            "record_id": record_id_text,
            "phase": phase_name,
            "reason_code": reason,
            "occurred_at": occurred_at,
        },
    )


@celery_app.task(name="openscribe.process_transcript_ingestion_job", bind=True)
def process_transcript_ingestion_job_task(self, *, job_id: str, audio_b64: str | None = None, dispatch_sequence: int | None = None) -> None:
    # Celery's failure logger includes request.kwargs unless kwargsrepr is set.
    # Preserve the real payload for execution/retries/signals, but prevent the
    # legacy base64 audio argument from entering structured worker logs.
    self.request.kwargsrepr = "{'job_id': '<redacted>', 'audio_b64': '<redacted>', 'dispatch_sequence': '<redacted>'}"
    parsed_job_id: UUID | None = None
    phase = "parse_id"
    try:
        parsed_job_id = UUID(job_id)
        phase = "decode"
        legacy_audio_bytes = base64.b64decode(audio_b64.encode("ascii")) if audio_b64 else None
        phase = "session"
        with SessionLocal() as db:
            phase = "stamp"
            _stamp_worker_received(db, model_class=TranscriptIngestionJob, record_id=parsed_job_id)
            kwargs = {"job_id": parsed_job_id, "legacy_audio_bytes": legacy_audio_bytes}
            if dispatch_sequence is not None:
                kwargs["dispatch_sequence"] = dispatch_sequence
            phase = "service"
            process_transcript_ingestion_job(db, **kwargs)
            phase = "cleanup"
    except Exception:
        _log_generation_task_failure(
            task="ingestion", record_id=parsed_job_id, phase=phase,
            reason_code="invalid_task_input" if phase == "parse_id" and parsed_job_id is None else "unexpected_error",
        )
        raise RuntimeError("Transcript ingestion task failed.") from None


def enqueue_transcript_ingestion_job(*, job_id: UUID):
    return process_transcript_ingestion_job_task.delay(job_id=str(job_id))


@celery_app.task(name="openscribe.process_generated_document", bind=True, max_retries=None)
def process_generated_document_task(self, *, document_id: str) -> None:
    parsed_document_id: UUID | None = None
    phase = "parse_id"
    try:
        parsed_document_id = UUID(document_id)
        phase = "session"
        with SessionLocal() as db:
            phase = "stamp"
            _stamp_worker_received(db, model_class=GeneratedDocument, record_id=parsed_document_id)
            phase = "service"
            try:
                process_generated_document(db, document_id=parsed_document_id)
            except GeneratedDocumentWaitingForTranscript as exc:
                raise self.retry(exc=exc, countdown=exc.retry_seconds) from exc
            phase = "cleanup"
    except Retry:
        raise
    except GeneratedDocumentWaitingForTranscript:
        # Celery re-raises the supplied exception when a task is invoked
        # directly; preserve that established behavior for synchronous callers.
        raise
    except Exception:
        _log_generation_task_failure(
            task="generation", record_id=parsed_document_id, phase=phase,
            reason_code="invalid_task_input" if phase == "parse_id" and parsed_document_id is None else "unexpected_error",
        )
        raise RuntimeError("Generated document task failed.") from None


def enqueue_generated_document_job(*, document_id: UUID):
    return process_generated_document_task.delay(document_id=str(document_id))


@celery_app.task(name="openscribe.process_template_suggestion")
def process_template_suggestion_task(*, job_id: str) -> None:
    parsed_job_id: UUID | None = None
    phase = "parse_id"
    try:
        parsed_job_id = UUID(job_id)
        phase = "session"
        with SessionLocal() as db:
            phase = "stamp"
            _stamp_worker_received(db, model_class=TemplateSuggestionJob, record_id=parsed_job_id)
            phase = "service"
            process_template_suggestion(db, job_id=parsed_job_id)
            phase = "cleanup"
    except Exception:
        _log_generation_task_failure(
            task="template_suggestion", record_id=parsed_job_id, phase=phase,
            reason_code="invalid_task_input" if phase == "parse_id" and parsed_job_id is None else "unexpected_error",
        )
        raise RuntimeError("Template suggestion task failed.") from None


@celery_app.task(name="openscribe.process_consultation_split_execution")
def process_consultation_split_execution_task(*, execution_id: str) -> None:
    """Run one safe, at-most-once consultation-split execution delivery.

    The task payload remains an execution UUID only.  The service consumes
    terminal results so provider exceptions (which may carry unsafe upstream
    detail) never reach Celery's exception logging path.
    """
    try:
        parsed_execution_id = UUID(execution_id)
    except (TypeError, ValueError, AttributeError):
        return
    phase = "session"
    session_entered = False
    try:
        with SessionLocal() as db:
            session_entered = True
            phase = "lookup"
            try:
                execution = db.get(ConsultationSplitExecution, parsed_execution_id)
                if execution is None:
                    return
                execution_kind = execution.kind
                # Both split runtimes require a clean session before credential
                # resolution.  The task's routing lookup must not leak its read
                # transaction into that boundary.
                phase = "cleanup"
                db.rollback()
                if execution_kind is ConsultationSplitExecutionKind.analysis:
                    phase = "analysis"
                    process_consultation_split_analysis_execution(db, execution_id=parsed_execution_id)
                elif execution_kind is ConsultationSplitExecutionKind.generation:
                    phase = "generation"
                    process_consultation_split_generation_execution(db, execution_id=parsed_execution_id)
                elif execution_kind is ConsultationSplitExecutionKind.verification:
                    phase = "verification"
                    process_consultation_split_verification_execution(db, execution_id=parsed_execution_id)
            except Exception:
                # Log before cleanup so a failed rollback cannot erase the evidence.
                # Do not include exception data: providers may attach user content.
                reason_code = "rollback_error" if phase == "cleanup" else "unexpected_worker_error"
                _log_consultation_split_worker_failure(
                    execution_id=parsed_execution_id, phase=phase, reason_code=reason_code,
                )
                try:
                    db.rollback()
                except Exception:
                    _log_consultation_split_worker_failure(
                        execution_id=parsed_execution_id, phase="cleanup", reason_code="rollback_error",
                    )
            finally:
                phase = "cleanup"
    except Exception:
        _log_consultation_split_worker_failure(
            execution_id=parsed_execution_id,
            phase="cleanup" if session_entered else "session",
            reason_code="session_error",
        )


@celery_app.task(
    name="openscribe.process_consultation_split_intent",
    bind=True,
    max_retries=None,
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_consultation_split_intent_task(self, *, intent_id: str) -> None:
    """Advance an accepted Create using UUID-only, idempotent persisted state."""
    try:
        parsed_intent_id = UUID(intent_id)
    except (TypeError, ValueError, AttributeError):
        return
    retry_required = False
    with SessionLocal() as db:
        try:
            result = progress_consultation_split_intent(db, intent_id=parsed_intent_id)
        except Exception:
            # Never let database/provider exception text reach Celery logs.
            db.rollback()
            retry_required = True
            result = None
    if retry_required or (result is not None and result.outcome == "waiting"):
        # Each wait is bounded and backs off to one minute. The analysis
        # lifecycle owns terminalization; the task keeps the accepted intent
        # recoverable through queue congestion until analysis or root expiry.
        countdown = min(2 * (2 ** min(self.request.retries, 5)), 60)
        raise self.retry(countdown=countdown)


@celery_app.task(name="openscribe.process_task_dispatch_outbox")
def process_task_dispatch_outbox_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return publish_pending_task_dispatches(db, batch_size=batch_size)


@celery_app.task(name="openscribe.process_quota_lifecycle")
def process_quota_lifecycle_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return process_quota_lifecycle(db, batch_size=batch_size)


@celery_app.task(name="openscribe.delete_expired_transcripts")
def delete_expired_transcripts_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return delete_expired_transcripts(db, batch_size=batch_size)


@celery_app.task(name="openscribe.process_transcript_audio_cleanup_jobs")
def process_transcript_audio_cleanup_jobs_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return process_transcript_audio_cleanup_jobs(db, batch_size=batch_size)


@celery_app.task(name="openscribe.expire_ingestion_source_audio")
def expire_ingestion_source_audio_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return expire_ingestion_source_audio(db, batch_size=batch_size)


@celery_app.task(name="openscribe.reconcile_telehealth_captures")
def reconcile_telehealth_captures_task(*, batch_size: int = 50) -> int:
    with SessionLocal() as db:
        return reconcile_processing_telehealth_captures(db, batch_size=batch_size)


@celery_app.task(name="openscribe.expire_security_audit_events")
def expire_security_audit_events_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return expire_security_audit_events(db, batch_size=batch_size)


@celery_app.task(name="openscribe.expire_legal_document_versions")
def expire_legal_document_versions_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return expire_legal_document_versions(db, batch_size=batch_size)


@celery_app.task(name="openscribe.process_provider_secret_cleanup_jobs")
def process_provider_secret_cleanup_jobs_task(*, batch_size: int = 100) -> int:
    with SessionLocal() as db:
        return process_provider_secret_cleanup_jobs(db, batch_size=batch_size)


@celery_app.task(name="openscribe.process_team_transfers")
def process_team_transfers_task(*, batch_size: int = 50) -> int:
    with SessionLocal() as db:
        return process_team_transfers(db, batch_size=batch_size)


@celery_app.task(name="openscribe.reconcile_mdt_generation_intents")
def reconcile_mdt_generation_intents_task(*, batch_size: int = 50) -> int:
    from app.services.mdt_generation_automation import reconcile_due_mdt_generation_intents
    with SessionLocal() as db:
        try:
            return reconcile_due_mdt_generation_intents(db, batch_size=batch_size)
        except Exception:
            db.rollback()
            _log_generation_task_failure(
                task="generation", record_id=None, phase="service", reason_code="unexpected_error",
            )
            return 0
