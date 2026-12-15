import logging
import os
import hashlib
import json
from math import ceil
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, func, not_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    GeneratedDocument,
    ConsultationSplitAnalysis,
    ConsultationSplitBatch,
    ConsultationSplitExecution,
    ConsultationSplitIntent,
    Transcript,
    TranscriptCaptureSettings,
    TranscriptAudioCleanupJob,
    TelehealthCapturePart,
    TelehealthCaptureSession,
    TranscriptIngestionJob,
    TranscriptIngestionJobKind,
    TranscriptIngestionJobStatus,
    TranscriptIngestionMode,
    TranscriptManualPiiEntity,
    TemplateSuggestionJob,
    TranscriptStatus,
    TranscriptStreamSession,
    TranscriptStreamStatus,
    TranscriptStreamWindow,
    TranscriptStreamWindowStatus,
    TranscriptVersion,
    TranscriptWorkingNoteMode,
    User,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    ProviderAttempt,
    QuotaResource,
    RedactionRun,
    RedactionRunStatus,
    TaskDispatchKind,
    TaskDispatchState,
    transcript_expiry,
    utcnow,
)
from app.schemas.transcripts import (
    EMIS_WORKING_NOTE_SECTION_KEYS,
    TranscriptCreate,
    TranscriptDraftAck,
    TranscriptDraftUpdate,
    TranscriptStart,
    WorkingNoteUpdate,
)
from app.services.audio import (
    WHOLE_FILE_MAX_DURATION_SECONDS,
    enforce_whole_file_duration_limit,
    inspect_audio_duration_seconds,
    normalize_audio_to_wav_16k_mono,
)
from app.services.consultation_split_locks import lock_consultation_split_source_scope
from app.services.telehealth_partial import job_is_not_accepted_partial
from app.services.content_crypto import (
    decrypt_json_for_owner,
    decrypt_text_for_owner,
    encrypt_json_for_owner,
    encrypt_text_for_owner,
    keyed_digest_for_existing_owner,
    keyed_digest_for_owner,
)
from app.services.redaction import (
    current_redaction_scope_filters,
    effective_redaction_text_and_phi_index,
    ensure_redaction_run_for_transcript_version,
    next_placeholder_index,
)
from app.services.redaction_primitives import (
    apply_manual_pii_redaction,
    manual_pii_entities_for_transcript,
    manual_pii_protections_from_entities,
)
from app.services.quotas import (
    cancel_provider_attempt,
    mark_provider_attempt_submitted,
    reserve_provider_attempt,
    settle_provider_attempt_audio,
)
from app.services.security_audit import record_security_event
from app.services.preferences import diarization_preference_enabled
from app.services.structured_transcripts import append_transcript_turns, canonical_transcript_projection, load_current_turns, store_turns_on_version
from app.services.stt import STT_TRANSCRIPTION_TIMEOUT_SECONDS, ensure_stt_config_credential_ready, resolve_selected_team_stt, resolve_stt_snapshot_bearer_token, transcribe_with_stt_snapshot, stt_config_supports_diarization
from app.services.task_outbox import (
    add_pending_task_dispatch,
    find_waiting_generation_dispatches_for_transcript,
    try_publish_task_dispatch_safely,
    try_wake_published_generation_task_dispatch_safely,
)
from app.services.transcript_first_content import mark_first_content_saved
from app.services.quota_lifecycle import delete_dispatches_for_sources, terminalize_attempts_for_transcripts
from app.services.vault import (
    delete_transcript_ingestion_source_audio,
    read_transcript_ingestion_source_audio,
    write_transcript_ingestion_source_audio,
)

LIVE_CHUNK_HOURLY_DURATION_LIMIT_SECONDS = float(os.getenv("LIVE_CHUNK_HOURLY_DURATION_LIMIT_SECONDS", "3600"))
LIVE_CHUNK_PROCESSING_STALE_AFTER_SECONDS = float(os.getenv("LIVE_CHUNK_PROCESSING_STALE_AFTER_SECONDS", "600"))
WHOLE_FILE_HOURLY_UPLOAD_BYTES = int(os.getenv("WHOLE_FILE_HOURLY_UPLOAD_BYTES", str(200 * 1024 * 1024)))
WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS = float(os.getenv("WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS", str(4 * 60 * 60)))
INGESTION_RESERVATION_VALIDITY_SECONDS = int(os.getenv("INGESTION_RESERVATION_VALIDITY_SECONDS", "900"))
INGESTION_PROVIDER_DEADLINE_SECONDS = max(
    int(os.getenv("INGESTION_PROVIDER_DEADLINE_SECONDS", str(int(STT_TRANSCRIPTION_TIMEOUT_SECONDS) + 300))),
    int(STT_TRANSCRIPTION_TIMEOUT_SECONDS) + 300,
)
INGESTION_SOURCE_AUDIO_MAX_AGE = timedelta(hours=24)
INGESTION_AUTOMATIC_RETRY_LIMIT = 2
INGESTION_RETRY_BASE_SECONDS = 5
retry_audio_logger = logging.getLogger("openscribe.retry_audio")
transcript_ingestion_logger = logging.getLogger("openscribe.transcript_ingestion")
transcript_redaction_logger = logging.getLogger("openscribe.transcript_redaction")
transcript_retention_logger = logging.getLogger("openscribe.transcript_retention")

_INGESTION_DIAGNOSTIC_ERROR_CODES = frozenset({
    "audio_duration_probe_failed",
    "audio_normalization_failed",
    "business_rule_violation",
    "ingestion_attempt_conflict",
    "ingestion_attempt_missing",
    "ingestion_failed",
    "ingestion_source_deleted",
    "ingestion_source_expired",
    "ingestion_source_unavailable",
    "stt_config_secret_missing",
    "stt_request_failed",
    "stt_timeout",
    "stt_unavailable",
    "validation_error",
})


def _safe_ingestion_diagnostic_error_code(code: object) -> str:
    return code if isinstance(code, str) and code in _INGESTION_DIAGNOSTIC_ERROR_CODES else "ingestion_failed"


def _log_ingestion_failure(*, job_id: UUID, stage: str, error_code: str, action: str) -> None:
    """Log bounded ingestion lifecycle metadata without exception details."""
    event = "transcript_ingestion_failure"
    safe_error_code = _safe_ingestion_diagnostic_error_code(error_code)
    occurred_at = utcnow().isoformat()
    transcript_ingestion_logger.warning(
        "event=%s job_id=%s stage=%s error_code=%s action=%s occurred_at=%s",
        event,
        job_id,
        stage,
        safe_error_code,
        action,
        occurred_at,
        extra={
            "event": event,
            "job_id": str(job_id),
            "stage": stage,
            "error_code": safe_error_code,
            "action": action,
            "occurred_at": occurred_at,
        },
    )


def active_transcript_condition(*, now: datetime | None = None):
    return Transcript.retention_expires_at > (now or utcnow())


def transcript_is_expired(transcript: Transcript, *, now: datetime | None = None) -> bool:
    expires_at = transcript.retention_expires_at
    comparison_now = now or utcnow()
    if expires_at.tzinfo is None and comparison_now.tzinfo is not None:
        comparison_now = comparison_now.replace(tzinfo=None)
    return expires_at <= comparison_now


def ingestion_retry_source_expired(
    job: TranscriptIngestionJob,
    *,
    now: datetime | None = None,
) -> bool:
    if job.source_audio_expired_at is not None:
        return True
    if job.source_audio_expires_at is None:
        return False
    comparison_now = now or utcnow()
    expires_at = job.source_audio_expires_at
    if expires_at.tzinfo is None and comparison_now.tzinfo is not None:
        comparison_now = comparison_now.replace(tzinfo=None)
    return expires_at <= comparison_now


def _retry_source_available(job: TranscriptIngestionJob, *, now: datetime | None = None) -> bool:
    return bool(job.source_audio_blob or job.source_audio_vault_ref) and not ingestion_retry_source_expired(job, now=now)


def _read_retry_source_audio(job: TranscriptIngestionJob) -> bytes:
    if ingestion_retry_source_expired(job):
        raise AppError(
            409,
            "ingestion_retry_expired",
            "The failed upload has expired. Upload the audio file again.",
        )
    if job.source_audio_blob:
        return job.source_audio_blob
    if job.source_audio_vault_ref:
        try:
            return read_transcript_ingestion_source_audio(secret_ref=job.source_audio_vault_ref)
        except AppError as exc:
            if exc.code == "vault_read_failed":
                raise AppError(
                    409,
                    "ingestion_retry_unavailable",
                    "The failed upload is no longer available to retry. Upload the audio file again.",
                ) from exc
            raise
    raise AppError(409, "ingestion_retry_unavailable", "The failed upload is no longer available to retry. Upload the audio file again.")


def _read_queued_source_audio(db: Session, job: TranscriptIngestionJob, *, legacy_audio_bytes: bytes | None = None) -> bytes:
    if not job.source_audio_vault_ref:
        if legacy_audio_bytes is not None:
            source_audio_vault_ref = write_transcript_ingestion_source_audio(job_id=job.id, audio_bytes=legacy_audio_bytes)
            job.source_audio_vault_ref = source_audio_vault_ref
            job.source_audio_expires_at = utcnow() + INGESTION_SOURCE_AUDIO_MAX_AGE
            db.add(job)
            try:
                db.commit()
            except Exception:
                db.rollback()
                queue_orphan_transcript_audio_after_rollback(db, secret_ref=source_audio_vault_ref)
                raise
            db.refresh(job)
            return legacy_audio_bytes
        raise AppError(
            409,
            "ingestion_source_unavailable",
            "Queued audio is no longer available. Upload the audio file again.",
            {"job_id": str(job.id), "transcript_id": str(job.transcript_id)},
        )
    try:
        return read_transcript_ingestion_source_audio(secret_ref=job.source_audio_vault_ref)
    except AppError as exc:
        if exc.code == "vault_read_failed":
            raise AppError(
                409,
                "ingestion_source_unavailable",
                "Queued audio is no longer available. Upload the audio file again.",
                {"job_id": str(job.id), "transcript_id": str(job.transcript_id)},
            ) from exc
        raise


def clear_ingestion_retry_source(
    db: Session,
    *,
    job_id: UUID,
    clear_storage: bool,
    clear_accounting: bool,
    delete_backing_secret: bool = False,
) -> TranscriptIngestionJob:
    job = db.get(TranscriptIngestionJob, job_id)
    if job is None:
        raise AppError(404, "not_found", "Transcript ingestion job not found", {"resource": "transcript_ingestion_job", "job_id": str(job_id)})
    source_audio_vault_ref = job.source_audio_vault_ref
    if clear_storage:
        job.source_audio_blob = None
        job.source_audio_vault_ref = None
    if clear_accounting:
        job.source_audio_size_bytes = None
        job.source_audio_duration_seconds = None
    db.add(job)
    cleanup_job_ids = (
        queue_transcript_audio_cleanup(db, secret_refs=[source_audio_vault_ref])
        if clear_storage and delete_backing_secret and source_audio_vault_ref
        else []
    )
    db.commit()
    db.refresh(job)
    if cleanup_job_ids:
        process_transcript_audio_cleanup_jobs(db, job_ids=cleanup_job_ids)
    return job


TRANSCRIPT_AUDIO_CLEANUP_RETRY_BASE_SECONDS = 10
TRANSCRIPT_AUDIO_CLEANUP_RETRY_MAX_SECONDS = 60 * 60
TRANSCRIPT_AUDIO_CLEANUP_COMPENSATION_ENQUEUE_ATTEMPTS = 2


def _transcript_audio_cleanup_insert(db: Session):
    """Return an INSERT supporting unique-ref conflict suppression for this DB."""
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        return postgresql_insert(TranscriptAudioCleanupJob)
    if dialect_name == "sqlite":
        return sqlite_insert(TranscriptAudioCleanupJob)
    raise AppError(500, "transcript_audio_cleanup_enqueue_unsupported", "Transcript audio cleanup enqueue is not supported by this database")


def queue_transcript_audio_cleanup(
    db: Session,
    *,
    secret_refs: list[str] | tuple[str, ...] | set[str],
) -> list[UUID]:
    """Queue audio refs within caller transaction before their final DB reference disappears."""
    refs = sorted({ref for ref in secret_refs if ref})
    if not refs:
        return []
    insert = _transcript_audio_cleanup_insert(db)
    for secret_ref in refs:
        db.execute(
            insert.values(
                id=uuid4(),
                secret_ref=secret_ref,
                next_attempt_at=utcnow(),
            ).on_conflict_do_nothing(index_elements=["secret_ref"])
        )
    jobs_by_ref = {
        job.secret_ref: job
        for job in db.scalars(select(TranscriptAudioCleanupJob).where(TranscriptAudioCleanupJob.secret_ref.in_(refs)))
    }
    if len(jobs_by_ref) != len(refs):
        raise AppError(500, "transcript_audio_cleanup_enqueue_failed", "Transcript audio cleanup could not be durably queued")
    return [jobs_by_ref[secret_ref].id for secret_ref in refs]


def queue_orphan_transcript_audio_after_rollback(db: Session, *, secret_ref: str) -> None:
    """Compensate a Vault audio write after its owning ingestion transaction rolls back."""
    if not secret_ref:
        return
    enqueue_error_code = "database_error"
    for attempt in range(1, TRANSCRIPT_AUDIO_CLEANUP_COMPENSATION_ENQUEUE_ATTEMPTS + 1):
        try:
            queue_transcript_audio_cleanup(db, secret_refs=[secret_ref])
            db.commit()
            return
        except Exception as exc:
            enqueue_error_code = exc.code if isinstance(exc, AppError) else "database_error"
            try:
                db.rollback()
            except Exception:
                enqueue_error_code = "database_rollback_error"
            retry_audio_logger.warning(
                "transcript_audio_orphan_enqueue_retry_failed",
                extra={"attempt": attempt, "error_code": enqueue_error_code},
            )

    # Ref was written by a transaction already rolled back. Vault helper checks
    # the exact transcript-ingestion ref shape before deletion.
    try:
        delete_transcript_ingestion_source_audio(secret_ref=secret_ref)
    except Exception as exc:
        delete_error_code = exc.code if isinstance(exc, AppError) else "vault_delete_error"
        retry_audio_logger.error(
            "transcript_audio_orphan_compensation_failed",
            extra={"enqueue_error_code": enqueue_error_code, "delete_error_code": delete_error_code},
        )
        raise AppError(
            502,
            "transcript_audio_cleanup_compensation_failed",
            "Transcript audio cleanup could not be durably queued or deleted",
        ) from exc


def queue_retry_source_cleanup_for_transcripts(db: Session, *, transcript_ids: list[UUID]) -> list[UUID]:
    if not transcript_ids:
        return []
    vault_refs = {
        secret_ref
        for secret_ref in db.scalars(
            select(TranscriptIngestionJob.source_audio_vault_ref).where(
                TranscriptIngestionJob.transcript_id.in_(transcript_ids),
                TranscriptIngestionJob.source_audio_vault_ref.is_not(None),
            )
        )
        if secret_ref
    }
    vault_refs.update(
        ref for ref in db.scalars(
            select(TranscriptStreamWindow.recovery_audio_vault_ref)
            .join(TranscriptStreamSession, TranscriptStreamSession.id == TranscriptStreamWindow.session_id)
            .where(TranscriptStreamSession.transcript_id.in_(transcript_ids),
                   TranscriptStreamWindow.recovery_audio_vault_ref.is_not(None))
        ) if ref
    )
    # Telehealth holds staged but not-yet-transcribed audio in separate owner-
    # scoped capture-part rows. The transcript root remains its deletion and
    # retention root: schedule cleanup in the SAME transaction as root deletion.
    vault_refs.update(
        ref for ref in db.scalars(
            select(TelehealthCapturePart.source_audio_vault_ref).where(
                TelehealthCapturePart.transcript_id.in_(transcript_ids),
                TelehealthCapturePart.source_audio_vault_ref.is_not(None),
            )
        ) if ref
    )
    if not vault_refs:
        return []
    return queue_transcript_audio_cleanup(db, secret_refs=vault_refs)


def _is_live_transcript_ingestion_source_audio_ref(db: Session, *, secret_ref: str) -> bool:
    """Return whether an ingestion job still owns this retry-audio ref."""
    return db.scalar(
        select(TranscriptIngestionJob.id)
        .where(TranscriptIngestionJob.source_audio_vault_ref == secret_ref)
        .limit(1)
    ) is not None or db.scalar(
        select(TranscriptStreamWindow.id).where(
            TranscriptStreamWindow.recovery_audio_vault_ref == secret_ref,
        ).limit(1)
    ) is not None or db.scalar(
        select(TelehealthCapturePart.id).where(
            TelehealthCapturePart.source_audio_vault_ref == secret_ref,
        ).limit(1)
    ) is not None


def process_transcript_audio_cleanup_jobs(
    db: Session,
    *,
    job_ids: list[UUID] | None = None,
    batch_size: int = 100,
    now: datetime | None = None,
) -> int:
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    comparison_now = now or utcnow()
    stmt = (
        select(TranscriptAudioCleanupJob)
        .where(TranscriptAudioCleanupJob.next_attempt_at <= comparison_now)
        .order_by(TranscriptAudioCleanupJob.next_attempt_at.asc(), TranscriptAudioCleanupJob.id.asc())
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    if job_ids is not None:
        if not job_ids:
            return 0
        stmt = stmt.where(TranscriptAudioCleanupJob.id.in_(job_ids))
    cleanup_jobs = list(db.scalars(stmt))
    deleted_count = 0
    for cleanup_job in cleanup_jobs:
        if _is_live_transcript_ingestion_source_audio_ref(db, secret_ref=cleanup_job.secret_ref):
            # A rollback/commit outcome can be ambiguous. The ref is still
            # retry source data, so discard stale cleanup intent rather than
            # risking deletion of owner content.
            db.delete(cleanup_job)
            continue
        try:
            delete_transcript_ingestion_source_audio(secret_ref=cleanup_job.secret_ref)
        except AppError as exc:
            retry_delay_seconds = min(
                TRANSCRIPT_AUDIO_CLEANUP_RETRY_BASE_SECONDS * (2 ** min(cleanup_job.attempt_count, 8)),
                TRANSCRIPT_AUDIO_CLEANUP_RETRY_MAX_SECONDS,
            )
            cleanup_job.attempt_count += 1
            cleanup_job.last_error_code = exc.code
            cleanup_job.next_attempt_at = comparison_now + timedelta(seconds=retry_delay_seconds)
            db.add(cleanup_job)
            retry_audio_logger.warning(
                "retry_audio_delete_failed",
                extra={
                    "cleanup_job_id": str(cleanup_job.id),
                    "attempt_count": cleanup_job.attempt_count,
                    "error_code": exc.code,
                },
            )
        else:
            db.delete(cleanup_job)
            deleted_count += 1
    db.commit()
    return deleted_count


def expire_ingestion_source_audio(
    db: Session,
    *,
    batch_size: int = 100,
    now: datetime | None = None,
) -> int:
    """Make source audio unavailable at its original deadline and queue Vault deletion."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    comparison_now = now or utcnow()
    candidate_ids = list(
        db.scalars(
            select(TranscriptIngestionJob.id)
            .where(
                TranscriptIngestionJob.source_audio_expires_at.is_not(None),
                TranscriptIngestionJob.source_audio_expires_at <= comparison_now,
                (
                    TranscriptIngestionJob.source_audio_vault_ref.is_not(None)
                    | TranscriptIngestionJob.source_audio_blob.is_not(None)
                ),
            )
            .order_by(TranscriptIngestionJob.source_audio_expires_at.asc(), TranscriptIngestionJob.id.asc())
            .limit(batch_size)
        )
    )
    expired_count = 0
    for job_id in candidate_ids:
        identity = db.get(TranscriptIngestionJob, job_id)
        if identity is None:
            db.rollback()
            continue
        owner = db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
        if owner is None:
            db.rollback()
            continue
        locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
        if locked is None:
            continue
        job, transcript = locked
        if not ingestion_retry_source_expired(job, now=comparison_now):
            db.rollback()
            continue
        if not job.source_audio_vault_ref and not job.source_audio_blob:
            db.rollback()
            continue
        _expire_locked_ingestion_source(
            db,
            job=job,
            transcript=transcript,
            comparison_now=comparison_now,
        )
        expired_count += 1
    # Stage expiry uses short per-part owner/root locks and transaction commits.
    # Run it BEFORE stream expiry: the existing stream expiry routine flushes
    # outstanding recovery-window changes in the caller's transaction.
    # A staged expiry snapshot rollback must not undo those stream changes.
    from app.services.telehealth_retention import expire_telehealth_staged_audio
    expired_count += expire_telehealth_staged_audio(
        db, batch_size=max(1, batch_size - expired_count), now=comparison_now,
    )
    from app.services.transcript_streaming import expire_stream_recovery_audio
    expired_count += expire_stream_recovery_audio(db, batch_size=max(1, batch_size - expired_count), now=comparison_now)
    return expired_count


def _expire_locked_ingestion_source(
    db: Session,
    *,
    job: TranscriptIngestionJob,
    transcript: Transcript,
    comparison_now: datetime,
) -> TranscriptIngestionJob:
    """Expire one already owner/root/job-locked source and finish cleanup durably."""
    secret_ref = job.source_audio_vault_ref
    cleanup_job_ids: list[UUID] = []
    if job.status in {TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing}:
        attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
        if attempt is not None:
            if attempt.status is AttemptStatus.reserved:
                cancel_provider_attempt(db, attempt_id=attempt.id, now=comparison_now)
            elif attempt.status is AttemptStatus.submitted:
                settle_provider_attempt_audio(
                    db,
                    attempt_id=attempt.id,
                    measured_audio_seconds=attempt.measured_audio_seconds,
                    outcome=AttemptOutcome.unknown,
                    now=comparison_now,
                )
        delete_dispatches_for_sources(db, ingestion_job_ids=[job.id])
        _mark_telehealth_ingestion_part_failed(
            db,
            job=job,
            failure_code="source_audio_expired",
            now=comparison_now,
        )
        job.status = TranscriptIngestionJobStatus.failed
        job.error_code = "ingestion_source_expired"
        job.error_message = "Uploaded audio expired before transcription completed"
        job.completed_at = comparison_now

    job.source_audio_blob = None
    job.source_audio_vault_ref = None
    job.source_audio_expired_at = comparison_now
    if job.transcript_stream_window_id is not None:
        window = db.get(TranscriptStreamWindow, job.transcript_stream_window_id)
        if window is not None:
            session = db.get(TranscriptStreamSession, window.session_id)
            window.status = TranscriptStreamWindowStatus.failed
            if session is not None:
                session.status = TranscriptStreamStatus.failed
                session.failure_code = "stream_recovery_failed"
                session.updated_at = comparison_now
                db.add(session)
            db.add(window)
    db.add(job)
    if secret_ref:
        cleanup_job_ids = queue_transcript_audio_cleanup(db, secret_refs=[secret_ref])
    db.flush()
    transcript.status = _resolved_transcript_status(db, transcript=transcript)
    db.add(transcript)
    db.commit()
    if cleanup_job_ids:
        process_transcript_audio_cleanup_jobs(db, job_ids=cleanup_job_ids)
    db.refresh(job)
    return job


def _create_transcript_row(
    db: Session,
    *,
    owner: User,
    title: str | None,
    current_draft_text_encrypted: str | None,
    structured_context_json: dict | None,
    ingestion_mode: TranscriptIngestionMode,
    commit: bool = True,
    is_example: bool = False,
    transcript_id: UUID | None = None,
    is_mdt_root: bool = False,
) -> Transcript:
    # Serialize ordinary consultation creation with first-run example creation.
    owner = db.scalar(
        select(User).where(User.id == owner.id).with_for_update().execution_options(populate_existing=True)
    ) or owner
    if owner.is_system_admin or owner.team_id is None:
        raise AppError(403, "forbidden", "System-admin accounts cannot own transcript content")
    from app.services.team_transfer import assert_owner_transfer_admission_open
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    if owner.team is None:
        raise AppError(404, "not_found", "Team not found", {"resource": "team", "team_id": str(owner.team_id)})

    retention_days = owner.team.default_retention_days
    transcript_id = transcript_id or uuid4()
    normalized_structured_context = normalize_structured_working_note(structured_context_json)
    if structured_context_json is not None and normalized_structured_context is None:
        raise AppError(
            422,
            "validation_error",
            "Structured working note must use EMIS profile with at least one non-empty section",
        )
    transcript = Transcript(
        id=transcript_id,
        owner_user_id=owner.id,
        team_id=owner.team_id,
        title=title,
        is_mdt=is_mdt_root,
        is_example=is_example,
        current_draft_has_content=bool((current_draft_text_encrypted or "").strip()),
        current_draft_text_encrypted=(
            encrypt_text_for_owner(
                db,
                owner_user_id=owner.id,
                table="transcripts",
                field="current_draft_text_encrypted",
                record_id=transcript_id,
                plaintext=current_draft_text_encrypted,
            )
            if current_draft_text_encrypted
            else None
        ),
        structured_context_json=(
            encrypt_json_for_owner(
                db,
                owner_user_id=owner.id,
                table="transcripts",
                field="structured_context_json",
                record_id=transcript_id,
                plaintext=normalized_structured_context,
            )
            if normalized_structured_context is not None
            else None
        ),
        working_note_mode=TranscriptWorkingNoteMode.structured if normalized_structured_context is not None else None,
        working_note_updated_at=utcnow() if normalized_structured_context is not None else None,
        working_note_revision=1 if normalized_structured_context is not None else 0,
        ingestion_mode=ingestion_mode,
        status=TranscriptStatus.ready,
        next_live_chunk_sequence_no_applied=1,
        retention_days_applied=retention_days,
        retention_expires_at=transcript_expiry(retention_days),
    )
    if (current_draft_text_encrypted or "").strip() or normalized_structured_context is not None:
        transcript.created_at = transcript.first_content_at = utcnow()
    db.add(transcript)
    if not is_example and not is_mdt_root:
        owner.example_consultation_pending = False
        db.add(owner)
    if commit:
        db.commit()
        db.refresh(transcript)
    else:
        db.flush()
    return transcript


def open_empty_workspace_consultation(
    db: Session, owner: User, *, ingestion_mode: TranscriptIngestionMode
) -> Transcript | None:
    """Open the owner's first available consultation, serializing concurrent startup requests."""
    owner = db.scalar(
        select(User).where(User.id == owner.id).with_for_update().execution_options(populate_existing=True)
    )
    if owner is None or owner.is_system_admin or owner.team_id is None:
        raise AppError(403, "forbidden", "A user team is required to create a consultation")
    existing = _latest_owner_transcript(db, owner)
    if existing is not None or owner.example_consultation_pending:
        return existing
    return _create_transcript_row(
        db,
        owner=owner,
        title="Untitled session",
        current_draft_text_encrypted=None,
        structured_context_json=None,
        ingestion_mode=ingestion_mode,
    )


def start_transcript(
    db: Session,
    owner: User,
    payload: TranscriptStart,
    *,
    commit: bool = True,
    is_example: bool = False,
    transcript_id: UUID | None = None,
) -> Transcript:
    if payload.operation_id is not None:
        # Keep lookup, eligibility and empty root allocation in the
        # same owner-serialized transaction. Reconciliation can commit, so
        # check meaningful content directly while holding the owner lock.
        owner = db.scalar(
            select(User).where(User.id == owner.id).with_for_update().execution_options(populate_existing=True)
        ) or owner
        existing = db.scalar(select(Transcript).where(
            Transcript.owner_user_id == owner.id,
            Transcript.draft_start_operation_id == payload.operation_id,
            Transcript.is_mdt.is_(False),
        ))
        if existing is not None:
            if transcript_is_expired(existing):
                raise AppError(404, "not_found", "Transcript not found")
            return existing
        latest = _latest_owner_transcript(db, owner)
        if latest is not None and not _transcript_has_meaningful_content(db, latest):
            raise AppError(409, "business_rule_violation", "Finish or delete the current empty session before creating a new one")
        transcript = _create_transcript_row(
            db,
            owner=owner,
            title=payload.title,
            current_draft_text_encrypted=None,
            structured_context_json=payload.structured_context_json,
            ingestion_mode=payload.ingestion_mode,
            commit=False,
            is_example=is_example,
            transcript_id=transcript_id,
        )
        transcript.draft_start_operation_id = payload.operation_id
        if commit:
            db.commit()
            db.refresh(transcript)
        else:
            db.flush()
        return transcript

    allowed, message = can_create_new_session(db, owner)
    if not allowed:
        raise AppError(409, "business_rule_violation", message or "Cannot create a new transcript session")
    return _create_transcript_row(
        db,
        owner=owner,
        title=payload.title,
        current_draft_text_encrypted=payload.current_draft_text_encrypted,
        structured_context_json=payload.structured_context_json,
        ingestion_mode=payload.ingestion_mode,
        commit=commit,
        is_example=is_example,
        transcript_id=transcript_id,
    )


def create_transcript_from_payload(db: Session, actor: User, payload: TranscriptCreate) -> Transcript:
    owner = db.get(User, payload.owner_user_id)
    if not owner:
        raise AppError(404, "not_found", "Owner user not found", {"resource": "user", "user_id": str(payload.owner_user_id)})
    if actor.id != payload.owner_user_id:
        raise AppError(403, "forbidden", "Transcript access is restricted to the owning user")
    if owner.team_id != payload.team_id:
        raise AppError(
            422,
            "business_rule_violation",
            "Owner user does not belong to the provided team",
            {"owner_user_id": str(payload.owner_user_id), "team_id": str(payload.team_id)},
        )
    allowed, message = can_create_new_session(db, owner)
    if not allowed:
        raise AppError(409, "business_rule_violation", message or "Cannot create a new transcript session")
    return _create_transcript_row(
        db,
        owner=owner,
        title=payload.title,
        current_draft_text_encrypted=payload.current_draft_text_encrypted,
        structured_context_json=payload.structured_context_json,
        ingestion_mode=payload.ingestion_mode,
    )


def _append_chunk_text(existing_text: str | None, chunk_text: str) -> str:
    normalized_chunk = chunk_text.strip()
    if not existing_text:
        return normalized_chunk
    if not normalized_chunk:
        return existing_text
    return f"{existing_text.rstrip()}\n{normalized_chunk}"


_TRANSCRIPT_VERSION_CONTENT_DIGEST_PURPOSE = "transcript_versions.content_digest.v1"


def _transcript_version_content_digest(
    db: Session, *, owner_user_id: UUID, transcript_id: UUID, plaintext: str,
) -> str:
    # A transcript-specific purpose avoids correlating identical text across consultations.
    return keyed_digest_for_owner(
        db, owner_user_id=owner_user_id,
        purpose=f"{_TRANSCRIPT_VERSION_CONTENT_DIGEST_PURPOSE}:{transcript_id}",
        value=plaintext.strip(),
    )


def current_pii_transcript_version(
    db: Session,
    *,
    transcript: Transcript,
    plaintext: str | None = None,
) -> TranscriptVersion | None:
    """Resolve the newest saved version that matches the current PII source.

    New versions are matched by an owner-keyed digest. Legacy versions retain
    the previous exact-match behavior so returning to an older saved revision
    does not hide a still-current redaction review.
    """
    from app.services.structured_transcripts import load_current_turns, turns_for_version

    current_text = transcript_draft_text(db, transcript=transcript) if plaintext is None else plaintext
    current_text = current_text or ""
    current_turns = (
        load_current_turns(db, transcript=transcript)
        if transcript.current_draft_turns_encrypted is not None
        else None
    )

    def version_matches(version: TranscriptVersion) -> bool:
        # For flat text the HMAC proves equality. Structured drafts require
        # exact projection and turn equality to prevent a false-current result
        # for identical text with different speaker/turn metadata.
        if version.content_digest is not None and current_turns is None:
            return True
        version_text = transcript_version_text(db, transcript_version=version) or ""
        if current_turns is not None:
            return version_text == current_text and turns_for_version(db, version=version) == current_turns
        return version_text.strip() == current_text.strip()

    versions = (
        select(TranscriptVersion)
        .where(TranscriptVersion.transcript_id == transcript.id)
        .order_by(TranscriptVersion.version_no.desc())
    )
    digest_version_id = db.scalar(
        select(TranscriptVersion.id)
        .where(
            TranscriptVersion.transcript_id == transcript.id,
            TranscriptVersion.content_digest.is_not(None),
        )
        .limit(1)
    )
    digest_match = None
    if digest_version_id is not None:
        # This is a read path: never create owner-key state merely to check
        # whether legacy content matches a saved PII review.
        digest = keyed_digest_for_existing_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            purpose=f"{_TRANSCRIPT_VERSION_CONTENT_DIGEST_PURPOSE}:{transcript.id}",
            value=current_text.strip(),
        )
        digest_candidates = db.scalars(
            versions.where(TranscriptVersion.content_digest == digest)
        )
        digest_match = next((version for version in digest_candidates if version_matches(version)), None)

    legacy_versions = versions.where(TranscriptVersion.content_digest.is_(None))
    if digest_match is not None:
        # Only a newer legacy version can outrank the verified digest match.
        legacy_versions = legacy_versions.where(TranscriptVersion.version_no > digest_match.version_no)
    legacy_candidates = db.scalars(legacy_versions)
    return next((version for version in legacy_candidates if version_matches(version)), digest_match)


def _create_transcript_version_from_text(
    db: Session,
    *,
    transcript: Transcript,
    owner_user_id: UUID,
    plaintext: str,
) -> TranscriptVersion:
    current_max = db.scalar(select(func.max(TranscriptVersion.version_no)).where(TranscriptVersion.transcript_id == transcript.id))
    version_id = uuid4()
    version = TranscriptVersion(
        id=version_id,
        transcript_id=transcript.id,
        version_no=(current_max or 0) + 1,
        has_content=bool(plaintext.strip()),
        content_digest=_transcript_version_content_digest(
            db, owner_user_id=owner_user_id, transcript_id=transcript.id, plaintext=plaintext,
        ),
        text_encrypted=encrypt_text_for_owner(
            db,
            owner_user_id=owner_user_id,
            table="transcript_versions",
            field="text_encrypted",
            record_id=version_id,
            plaintext=plaintext,
        ),
    )
    db.add(version)
    return version


def _latest_matching_transcript_version(
    db: Session,
    *,
    transcript: Transcript,
    plaintext: str,
) -> TranscriptVersion | None:
    from app.services.structured_transcripts import load_current_turns, turns_for_version

    current_turns = load_current_turns(db, transcript=transcript)
    versions = db.scalars(
        select(TranscriptVersion)
        .where(TranscriptVersion.transcript_id == transcript.id)
        .order_by(TranscriptVersion.version_no.desc(), TranscriptVersion.created_at.desc(), TranscriptVersion.id.desc())
    )
    for version in versions:
        existing_text = (
            decrypt_text_for_owner(
                db,
                owner_user_id=transcript.owner_user_id,
                table="transcript_versions",
                field="text_encrypted",
                record_id=version.id,
                stored_value=version.text_encrypted,
            )
            or ""
        )
        if current_turns is not None:
            if existing_text == plaintext and turns_for_version(db, version=version) == current_turns:
                return version
        elif existing_text.strip() == plaintext.strip():
            return version
    return None


def _attempt_preview_redaction(db: Session, *, transcript_version: TranscriptVersion) -> None:
    try:
        ensure_redaction_run_for_transcript_version(db, transcript_version=transcript_version, serialize_flat_redaction=True)
    except AppError as exc:
        transcript_redaction_logger.warning(
            "preview_redaction_failed",
            extra={
                "transcript_id": str(transcript_version.transcript_id),
                "transcript_version_id": str(transcript_version.id),
                "error_code": exc.code,
            },
        )


def _preview_redact_current_draft_if_ready(db: Session, *, transcript: Transcript) -> None:
    if transcript.status is not TranscriptStatus.ready:
        return
    scope = lock_consultation_split_source_scope(
        db,
        owner_user_id=transcript.owner_user_id,
        transcript_id=transcript.id,
    )
    if scope is None:
        return
    transcript = scope.transcript
    from app.services.structured_transcripts import load_current_turns
    if load_current_turns(db, transcript=transcript) is not None:
        current_draft = transcript_draft_text(db, transcript=transcript) or ""
        version = snapshot_current_transcript_version(
            db, transcript=transcript, allow_empty=True, mark_transcript_ready=False,
        )
    else:
        current_draft = transcript_draft_text(db, transcript=transcript) or ""
        if not current_draft.strip():
            return
        version = current_saved_transcript_version(db, transcript=transcript, draft_text=current_draft)
        if version is None:
            version = _create_transcript_version_from_text(
                db,
                transcript=transcript,
                owner_user_id=transcript.owner_user_id,
                plaintext=current_draft,
            )
    db.add(transcript)
    db.commit()
    if not current_draft.strip():
        return
    _attempt_preview_redaction(db, transcript_version=version)


def transcript_draft_text(db: Session, *, transcript: Transcript) -> str | None:
    return decrypt_text_for_owner(
        db,
        owner_user_id=transcript.owner_user_id,
        table="transcripts",
        field="current_draft_text_encrypted",
        record_id=transcript.id,
        stored_value=transcript.current_draft_text_encrypted,
    )


def current_saved_transcript_version(
    db: Session, *, transcript: Transcript, draft_text: str | None,
) -> TranscriptVersion | None:
    """Return the latest immutable flat version if it represents this draft."""
    if draft_text is None:
        return None
    version = db.scalar(
        select(TranscriptVersion)
        .where(TranscriptVersion.transcript_id == transcript.id)
        .order_by(TranscriptVersion.version_no.desc())
        .limit(1)
    )
    if (
        version is not None
        and version.structured_turns_encrypted is None
        and transcript_version_text(db, transcript_version=version) == draft_text
    ):
        return version
    return None


def transcript_structured_context(db: Session, *, transcript: Transcript) -> dict | None:
    value = decrypt_json_for_owner(
        db,
        owner_user_id=transcript.owner_user_id,
        table="transcripts",
        field="structured_context_json",
        record_id=transcript.id,
        stored_value=transcript.structured_context_json,
    )
    if value is None:
        return None
    if not isinstance(value, dict):
        raise AppError(500, "content_crypto_invalid", "Transcript structured context is invalid")
    return value


def freeform_working_note_text(db: Session, *, transcript: Transcript) -> str:
    return (
        decrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcripts",
            field="freeform_working_note_encrypted",
            record_id=transcript.id,
            stored_value=transcript.freeform_working_note_encrypted,
        )
        or ""
    )


def set_freeform_working_note_text(db: Session, *, transcript: Transcript, plaintext: str | None) -> None:
    transcript.freeform_working_note_encrypted = (
        encrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcripts",
            field="freeform_working_note_encrypted",
            record_id=transcript.id,
            plaintext=plaintext,
        )
        if plaintext is not None
        else None
    )
    if plaintext and plaintext.strip():
        mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=transcript.owner_user_id)


def _normalize_working_note_line(value: object) -> str:
    return str(value).strip() if isinstance(value, str) else ""


def normalize_structured_working_note(raw_value: dict | None) -> dict | None:
    if not isinstance(raw_value, dict):
        return None
    profile = raw_value.get("profile")
    sections = raw_value.get("sections")
    if profile != "emis" or not isinstance(sections, dict):
        return None
    unsupported_section_keys = sorted(set(sections) - set(EMIS_WORKING_NOTE_SECTION_KEYS))
    if unsupported_section_keys:
        raise AppError(
            422,
            "validation_error",
            "Structured working note contains unsupported section keys",
            {"section_keys": unsupported_section_keys},
        )
    normalized_sections: dict[str, list[str]] = {}
    total_chars = 0
    for section_key in EMIS_WORKING_NOTE_SECTION_KEYS:
        raw_section_value = sections.get(section_key)
        if isinstance(raw_section_value, list):
            lines = [_normalize_working_note_line(item) for item in raw_section_value]
        elif isinstance(raw_section_value, str):
            lines = [_normalize_working_note_line(raw_section_value)]
        else:
            lines = []
        clean_lines = [line for line in lines if line]
        section_chars = sum(len(line) for line in clean_lines)
        if section_chars > 4000:
            raise AppError(422, "validation_error", "Structured working note section is too long", {"section_key": section_key})
        total_chars += section_chars
        if clean_lines:
            normalized_sections[section_key] = clean_lines
    if total_chars > 20000:
        raise AppError(422, "validation_error", "Structured working note is too long")
    if not normalized_sections:
        return None
    return {"profile": "emis", "sections": normalized_sections}


def transcript_has_working_note(db: Session, *, transcript: Transcript) -> bool:
    return transcript_working_note_mode(db, transcript=transcript) is not None


def transcript_working_note_mode(db: Session, *, transcript: Transcript) -> TranscriptWorkingNoteMode | None:
    if transcript.working_note_mode is TranscriptWorkingNoteMode.freeform:
        return TranscriptWorkingNoteMode.freeform if freeform_working_note_text(db, transcript=transcript).strip() else None
    return (
        TranscriptWorkingNoteMode.structured
        if normalize_structured_working_note(transcript_structured_context(db, transcript=transcript)) is not None
        else None
    )


def working_note_detail(db: Session, actor: User, *, transcript_id: UUID) -> dict:
    transcript = _get_owner_transcript_for_ingestion(db, actor, transcript_id=transcript_id)
    return _working_note_detail_for_transcript(db, transcript=transcript)


def _working_note_detail_for_transcript(db: Session, *, transcript: Transcript) -> dict:
    structured_note = normalize_structured_working_note(transcript_structured_context(db, transcript=transcript))
    freeform_text = ""
    if transcript.working_note_mode is TranscriptWorkingNoteMode.freeform:
        freeform_text = freeform_working_note_text(db, transcript=transcript)
        mode = TranscriptWorkingNoteMode.freeform if freeform_text.strip() else None
    else:
        mode = TranscriptWorkingNoteMode.structured if structured_note is not None else None
    return {
        "transcript_id": transcript.id,
        "revision": transcript.working_note_revision,
        "mode": mode,
        "freeform_text": freeform_text if mode is TranscriptWorkingNoteMode.freeform else "",
        "structured_note": structured_note if mode is TranscriptWorkingNoteMode.structured else None,
        "updated_at": transcript.working_note_updated_at if mode is not None else None,
    }


def _assert_working_note_update_current(transcript: Transcript, expected_updated_at: datetime | None) -> None:
    if transcript.working_note_updated_at is None:
        if expected_updated_at is not None:
            raise AppError(409, "conflict", "Working note changed elsewhere. Reload before saving again.")
        return
    if expected_updated_at is None:
        raise AppError(409, "conflict", "Working note changed elsewhere. Reload before saving again.")
    normalized_expected = expected_updated_at
    if normalized_expected.tzinfo is None:
        normalized_expected = normalized_expected.replace(tzinfo=timezone.utc)
    if transcript.working_note_updated_at != normalized_expected:
        raise AppError(409, "conflict", "Working note changed elsewhere. Reload before saving again.")


def _working_note_conflict() -> AppError:
    return AppError(409, "conflict", "Working note changed elsewhere. Reload before saving again.")


def _working_note_operation_matches(
    db: Session,
    *,
    transcript: Transcript,
    operation_type: str,
    payload: WorkingNoteUpdate | None = None,
) -> bool:
    """Compare a latest-operation replay against the current decrypted note."""
    current_mode = transcript_working_note_mode(db, transcript=transcript)
    if operation_type == "clear":
        return current_mode is None
    assert payload is not None
    if payload.mode is TranscriptWorkingNoteMode.freeform:
        return (
            current_mode is TranscriptWorkingNoteMode.freeform
            and freeform_working_note_text(db, transcript=transcript) == (payload.freeform_text or "").strip()
        )
    expected = normalize_structured_working_note(
        payload.structured_note.model_dump() if payload.structured_note else None
    )
    current = normalize_structured_working_note(transcript_structured_context(db, transcript=transcript))
    return current_mode is TranscriptWorkingNoteMode.structured and current == expected


def _check_revision_or_replay(
    db: Session,
    *,
    transcript: Transcript,
    expected_revision: int | None,
    operation_id: UUID | None,
    operation_type: str,
    payload: WorkingNoteUpdate | None = None,
) -> bool:
    """Return True for an exact latest replay; otherwise validate the base revision."""
    if (expected_revision is None) != (operation_id is None):
        raise AppError(422, "validation_error", "expected_revision and operation_id must be provided together")
    if expected_revision is None:
        return False
    if type(expected_revision) is not int or expected_revision < 0 or not isinstance(operation_id, UUID):
        raise AppError(422, "validation_error", "Working note revision operation is invalid")
    if transcript.working_note_last_operation_id == operation_id:
        if (
            expected_revision + 1 != transcript.working_note_revision
            or not _working_note_operation_matches(
                db,
                transcript=transcript,
                operation_type=operation_type,
                payload=payload,
            )
        ):
            raise _working_note_conflict()
        return True
    if expected_revision != transcript.working_note_revision:
        raise _working_note_conflict()
    return False


def _save_working_note_with_detail(
    db: Session,
    actor: User,
    *,
    transcript_id: UUID,
    payload: WorkingNoteUpdate,
) -> tuple[Transcript, dict]:
    transcript = _lock_split_source_writer_transcript(db, actor, transcript_id=transcript_id)
    replay = _check_revision_or_replay(
        db,
        transcript=transcript,
        expected_revision=payload.expected_revision,
        operation_id=payload.operation_id,
        operation_type="save",
        payload=payload,
    )
    if replay:
        # Snapshot the acknowledged state before commit releases the source-writer lock.
        detail = _working_note_detail_for_transcript(db, transcript=transcript)
        db.commit()
        return transcript, detail
    if payload.expected_revision is None:
        _assert_working_note_update_current(transcript, payload.expected_updated_at)
    if transcript.working_note_mode is not None and transcript.working_note_mode is not payload.mode and transcript_has_working_note(db, transcript=transcript):
        raise AppError(
            409,
            "business_rule_violation",
            "Clear the working note before switching mode.",
            {"code": "working_note_mode_locked", "working_note_mode": transcript.working_note_mode.value},
        )
    if payload.mode is TranscriptWorkingNoteMode.freeform:
        clean_text = (payload.freeform_text or "").strip()
        if not clean_text:
            raise AppError(422, "validation_error", "Clear the working note instead of saving empty text")
        transcript.working_note_mode = TranscriptWorkingNoteMode.freeform
        set_freeform_working_note_text(db, transcript=transcript, plaintext=clean_text)
        set_transcript_structured_context(db, transcript=transcript, plaintext=None)
    else:
        structured_note = normalize_structured_working_note(payload.structured_note.model_dump() if payload.structured_note else None)
        if structured_note is None:
            raise AppError(422, "validation_error", "Clear the working note instead of saving empty sections")
        transcript.working_note_mode = TranscriptWorkingNoteMode.structured
        set_freeform_working_note_text(db, transcript=transcript, plaintext=None)
        set_transcript_structured_context(db, transcript=transcript, plaintext=structured_note)
    transcript.working_note_updated_at = utcnow()
    transcript.working_note_revision += 1
    transcript.working_note_last_operation_id = payload.operation_id
    # The API acknowledgment must describe this mutation even if another
    # writer commits immediately after this transaction releases its lock.
    detail = _working_note_detail_for_transcript(db, transcript=transcript)
    db.add(transcript)
    db.commit()
    return transcript, detail


def save_working_note(db: Session, actor: User, *, transcript_id: UUID, payload: WorkingNoteUpdate) -> Transcript:
    transcript, _detail = _save_working_note_with_detail(
        db,
        actor,
        transcript_id=transcript_id,
        payload=payload,
    )
    db.refresh(transcript)
    return transcript


def save_working_note_detail(db: Session, actor: User, *, transcript_id: UUID, payload: WorkingNoteUpdate) -> dict:
    """Save or replay a Working note and return its locked-state acknowledgment."""
    _transcript, detail = _save_working_note_with_detail(
        db,
        actor,
        transcript_id=transcript_id,
        payload=payload,
    )
    return detail


def clear_working_note(
    db: Session,
    actor: User,
    *,
    transcript_id: UUID,
    expected_updated_at: datetime | None = None,
    expected_revision: int | None = None,
    operation_id: UUID | None = None,
) -> int:
    transcript = _lock_split_source_writer_transcript(db, actor, transcript_id=transcript_id)
    replay = _check_revision_or_replay(
        db,
        transcript=transcript,
        expected_revision=expected_revision,
        operation_id=operation_id,
        operation_type="clear",
    )
    if replay:
        acknowledged_revision = transcript.working_note_revision
        db.commit()
        return acknowledged_revision
    if expected_revision is None:
        _assert_working_note_update_current(transcript, expected_updated_at)
    transcript.working_note_mode = None
    set_freeform_working_note_text(db, transcript=transcript, plaintext=None)
    set_transcript_structured_context(db, transcript=transcript, plaintext=None)
    transcript.working_note_updated_at = None
    transcript.working_note_revision += 1
    transcript.working_note_last_operation_id = operation_id
    acknowledged_revision = transcript.working_note_revision
    db.add(transcript)
    db.commit()
    return acknowledged_revision


def set_transcript_draft_text(db: Session, *, transcript: Transcript, plaintext: str | None) -> None:
    transcript.current_draft_has_content = bool((plaintext or "").strip())
    transcript.current_draft_text_encrypted = (
        encrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcripts",
            field="current_draft_text_encrypted",
            record_id=transcript.id,
            plaintext=plaintext,
        )
        if plaintext is not None
        else None
    )
    transcript.source_revision += 1
    if plaintext and plaintext.strip():
        mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=transcript.owner_user_id)


def set_transcript_structured_context(db: Session, *, transcript: Transcript, plaintext: dict | None) -> None:
    transcript.structured_context_json = (
        encrypt_json_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcripts",
            field="structured_context_json",
            record_id=transcript.id,
            plaintext=plaintext,
        )
        if plaintext is not None
        else None
    )
    if plaintext is not None:
        mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=transcript.owner_user_id)


def transcript_version_text(db: Session, *, transcript_version: TranscriptVersion) -> str:
    return (
        decrypt_text_for_owner(
            db,
            owner_user_id=transcript_version.transcript.owner_user_id,
            table="transcript_versions",
            field="text_encrypted",
            record_id=transcript_version.id,
            stored_value=transcript_version.text_encrypted,
        )
        or ""
    )


def job_result_text(db: Session, *, transcript: Transcript, job: TranscriptIngestionJob) -> str | None:
    return decrypt_text_for_owner(
        db,
        owner_user_id=transcript.owner_user_id,
        table="transcript_ingestion_jobs",
        field="result_text_encrypted",
        record_id=job.id,
        stored_value=job.result_text_encrypted,
    )


def latest_ingestion_job_for_transcript(db: Session, *, transcript_id: UUID) -> TranscriptIngestionJob | None:
    return db.scalar(
        select(TranscriptIngestionJob)
        .where(
            TranscriptIngestionJob.transcript_id == transcript_id,
            job_is_not_accepted_partial(),
        )
        .order_by(TranscriptIngestionJob.created_at.desc(), TranscriptIngestionJob.id.desc())
        .limit(1)
    )


def latest_successful_ingestion_completed_at(db: Session, *, transcript_id: UUID) -> datetime | None:
    return db.scalar(
        select(TranscriptIngestionJob.completed_at)
        .where(
            TranscriptIngestionJob.transcript_id == transcript_id,
            TranscriptIngestionJob.status.in_(
                [TranscriptIngestionJobStatus.applied, TranscriptIngestionJobStatus.completed]
            ),
            TranscriptIngestionJob.completed_at.is_not(None),
        )
        .order_by(TranscriptIngestionJob.completed_at.desc(), TranscriptIngestionJob.id.desc())
        .limit(1)
    )


def latest_successful_ingestion_completed_at_by_transcript_id(
    db: Session,
    *,
    transcript_ids: list[UUID],
) -> dict[UUID, datetime]:
    """Return latest successful completion timestamps for the selected transcript IDs."""
    if not transcript_ids:
        return {}
    rows = db.execute(
        select(
            TranscriptIngestionJob.transcript_id,
            func.max(TranscriptIngestionJob.completed_at),
        )
        .where(
            TranscriptIngestionJob.transcript_id.in_(transcript_ids),
            TranscriptIngestionJob.status.in_(
                [TranscriptIngestionJobStatus.applied, TranscriptIngestionJobStatus.completed]
            ),
            TranscriptIngestionJob.completed_at.is_not(None),
        )
        .group_by(TranscriptIngestionJob.transcript_id)
    )
    return {transcript_id: completed_at for transcript_id, completed_at in rows}


def _has_pending_ingestion_jobs(db: Session, *, transcript_id: UUID) -> bool:
    return db.scalar(
        select(TranscriptIngestionJob.id)
        .where(
            TranscriptIngestionJob.transcript_id == transcript_id,
            TranscriptIngestionJob.status.in_(
                [
                    TranscriptIngestionJobStatus.queued,
                    TranscriptIngestionJobStatus.processing,
                    TranscriptIngestionJobStatus.completed,
                ]
            ),
            job_is_not_accepted_partial(),
        )
        .limit(1)
    ) is not None


def _has_blocking_live_chunk_failure(db: Session, *, transcript: Transcript) -> bool:
    if transcript.ingestion_mode is not TranscriptIngestionMode.live_chunked:
        return False
    return db.scalar(
        select(TranscriptIngestionJob.id)
        .where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.job_kind == TranscriptIngestionJobKind.live_chunk,
            TranscriptIngestionJob.chunk_sequence_no == transcript.next_live_chunk_sequence_no_applied,
            TranscriptIngestionJob.status == TranscriptIngestionJobStatus.failed,
        )
        .limit(1)
    ) is not None


def _resolved_transcript_status(db: Session, *, transcript: Transcript) -> TranscriptStatus:
    if transcript.status is TranscriptStatus.recording:
        return TranscriptStatus.recording
    if _has_blocking_live_chunk_failure(db, transcript=transcript):
        return TranscriptStatus.failed
    stream = db.scalar(select(TranscriptStreamSession.status).where(
        TranscriptStreamSession.transcript_id == transcript.id,
        TranscriptStreamSession.purpose == "conversation",
        TranscriptStreamSession.status.in_((TranscriptStreamStatus.active, TranscriptStreamStatus.finalizing,
                                             TranscriptStreamStatus.recovering)),
    ).order_by(TranscriptStreamSession.created_at.desc()).limit(1))
    if stream is not None:
        return TranscriptStatus.transcribing
    failed_stream = db.scalar(select(TranscriptStreamSession.id).where(
        TranscriptStreamSession.transcript_id == transcript.id,
        TranscriptStreamSession.purpose == "conversation",
        TranscriptStreamSession.status == TranscriptStreamStatus.failed,
    ).limit(1))
    if failed_stream is not None:
        return TranscriptStatus.failed
    failed_telehealth = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.transcript_id == transcript.id,
        TelehealthCaptureSession.status.in_(("interrupted", "failed")),
    ).limit(1))
    if failed_telehealth is not None:
        return TranscriptStatus.failed
    if _has_pending_ingestion_jobs(db, transcript_id=transcript.id):
        return TranscriptStatus.transcribing
    active_telehealth = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.transcript_id == transcript.id,
        TelehealthCaptureSession.status.in_(("active", "stopping", "ready", "processing")),
    ).limit(1))
    if active_telehealth is not None:
        return TranscriptStatus.transcribing
    latest_job = latest_ingestion_job_for_transcript(db, transcript_id=transcript.id)
    if latest_job is not None and latest_job.status is TranscriptIngestionJobStatus.failed:
        return TranscriptStatus.failed
    return TranscriptStatus.ready


def ingestion_usage_totals_for_owner(
    db: Session,
    *,
    owner_user_id: UUID,
    since: datetime,
    job_kinds: tuple[TranscriptIngestionJobKind, ...],
    duration_column,
    exclude_job_ids: tuple[UUID, ...] = (),
) -> tuple[int, float]:
    statement = (
        select(
            func.coalesce(func.sum(TranscriptIngestionJob.source_audio_size_bytes), 0),
            func.coalesce(func.sum(duration_column), 0.0),
        )
        .select_from(TranscriptIngestionJob)
        .join(Transcript, Transcript.id == TranscriptIngestionJob.transcript_id)
        .where(
            Transcript.owner_user_id == owner_user_id,
            TranscriptIngestionJob.job_kind.in_(job_kinds),
            TranscriptIngestionJob.created_at >= since,
        )
    )
    if exclude_job_ids:
        statement = statement.where(TranscriptIngestionJob.id.not_in(exclude_job_ids))
    total_bytes, total_duration = db.execute(statement).one()
    return int(total_bytes or 0), float(total_duration or 0.0)


def next_live_chunk_sequence_no_for_transcript(db: Session, *, transcript_id: UUID) -> int:
    max_sequence = db.scalar(
        select(TranscriptIngestionJob.chunk_sequence_no)
        .where(
            TranscriptIngestionJob.transcript_id == transcript_id,
            TranscriptIngestionJob.job_kind == TranscriptIngestionJobKind.live_chunk,
            TranscriptIngestionJob.chunk_sequence_no.is_not(None),
        )
        .order_by(TranscriptIngestionJob.chunk_sequence_no.desc())
        .limit(1)
    )
    return (max_sequence or 0) + 1


def _latest_owner_transcript(db: Session, owner: User) -> Transcript | None:
    return db.scalar(
        select(Transcript)
        .where(Transcript.owner_user_id == owner.id, Transcript.is_mdt.is_(False), active_transcript_condition())
        .order_by(Transcript.created_at.desc())
        .limit(1)
    )


def _transcript_has_meaningful_content(db: Session, transcript: Transcript) -> bool:
    current_draft = transcript_draft_text(db, transcript=transcript)
    if current_draft and current_draft.strip():
        return True
    if transcript_has_working_note(db, transcript=transcript):
        return True
    # Import locally because dictation ownership lookup intentionally reuses
    # transcript services.  Dictation is distinct from transcript text for UI
    # presentation, but saved dictation keeps this retention root in use.
    from app.services.dictations import dictation_has_retained_content

    dictation = transcript.post_consultation_dictation
    if dictation is not None and dictation_has_retained_content(db, dictation=dictation):
        return True
    if db.scalar(select(TranscriptVersion.id).where(TranscriptVersion.transcript_id == transcript.id).limit(1)) is not None:
        return True
    if db.scalar(select(TranscriptIngestionJob.id).where(TranscriptIngestionJob.transcript_id == transcript.id).limit(1)) is not None:
        return True
    return False


def can_create_new_session(db: Session, owner: User) -> tuple[bool, str | None]:
    latest = _latest_owner_transcript(db, owner)
    if latest is None:
        # Serialize starts from an empty workspace with its automatic startup.
        # Reconciliation can commit, so inspect any newly visible root directly.
        db.scalar(select(User.id).where(User.id == owner.id).with_for_update())
        latest = _latest_owner_transcript(db, owner)
    else:
        latest = reconcile_transcript_status(db, transcript=latest)
    if latest is None or _transcript_has_meaningful_content(db, latest):
        return True, None
    return False, "Finish or delete the current empty session before creating a new one"


def can_switch_transcript_ingestion_mode(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    target_mode: TranscriptIngestionMode,
) -> tuple[Transcript, bool, str | None]:
    transcript = _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    if transcript.ingestion_mode is target_mode:
        return transcript, True, None
    if transcript.status is TranscriptStatus.recording:
        return transcript, False, "Stop the active recording before switching input mode"
    if db.scalar(select(TranscriptStreamSession.id).where(
        TranscriptStreamSession.transcript_id == transcript.id,
        TranscriptStreamSession.purpose == "conversation",
        TranscriptStreamSession.status.in_((TranscriptStreamStatus.active, TranscriptStreamStatus.finalizing,
                                            TranscriptStreamStatus.failed, TranscriptStreamStatus.recovering)),
    ).limit(1)) is not None:
        return transcript, False, "Resolve live transcription before switching input mode"
    if _has_pending_ingestion_jobs(db, transcript_id=transcript.id):
        return transcript, False, "Wait for the current session transcription to finish before switching input mode"
    unresolved_telehealth = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.transcript_id == transcript.id,
        TelehealthCaptureSession.status.in_(("active", "stopping", "ready", "interrupted", "processing", "failed")),
    ).limit(1))
    if unresolved_telehealth is not None:
        return transcript, False, "Resolve the telehealth capture before switching input mode"
    return transcript, True, None


def _get_owner_transcript_for_ingestion(db: Session, owner: User, *, transcript_id: UUID) -> Transcript:
    transcript = db.get(Transcript, transcript_id)
    if not transcript:
        raise AppError(404, "not_found", "Transcript not found", {"resource": "transcript", "transcript_id": str(transcript_id)})
    if transcript.owner_user_id != owner.id:
        raise AppError(403, "forbidden", "Transcript access is restricted to the owning user")
    if transcript.is_mdt or transcript_is_expired(transcript):
        raise AppError(404, "not_found", "Transcript not found", {"resource": "transcript", "transcript_id": str(transcript_id)})
    return transcript


def assert_no_unresolved_stream_session(db: Session, *, transcript_id: UUID) -> None:
    stream_id = db.scalar(
        select(TranscriptStreamSession.id).where(
            TranscriptStreamSession.transcript_id == transcript_id,
            TranscriptStreamSession.purpose == "conversation",
            TranscriptStreamSession.status.in_(
                (TranscriptStreamStatus.active, TranscriptStreamStatus.finalizing,
                 TranscriptStreamStatus.failed, TranscriptStreamStatus.recovering)
            ),
        ).limit(1)
    )
    if stream_id is not None:
        raise AppError(409, "stream_session_unresolved", "Resolve live transcription before continuing")
    # Protect all existing call sites (file uploads, snapshot generation,
    # consultation split and new recorder starts) from publishing stale notes
    # while a two-source capture is still recording, unsealed, interrupted,
    # transcribing or awaiting explicit failure recovery. This must be a
    # SERVER-SIDE barrier; disabling a browser button is not sufficient.
    capture_id = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.transcript_id == transcript_id,
        TelehealthCaptureSession.status.in_((
            "active", "stopping", "ready", "interrupted", "processing", "failed",
        )),
    ).limit(1))
    if capture_id is not None:
        raise AppError(
            409, "telehealth_capture_unresolved",
            "Resolve the Telehealth recording before continuing.",
        )


def get_active_owner_transcript(db: Session, owner: User, *, transcript_id: UUID) -> Transcript:
    return _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)


def redacted_transcript_copy_text(
    db: Session, owner: User, *, transcript_id: UUID, expected_revision: int | None = None,
) -> str:
    """Return the current saved transcript's redacted text for owner clipboard use.

    This deliberately reads an already persisted successful redaction boundary;
    copying never starts provider work or falls back to the unredacted draft.
    """
    if expected_revision is not None:
        transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
        assert_current_transcript_source_revision(transcript, expected_revision)
        assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    else:
        transcript = get_active_owner_transcript(db, owner, transcript_id=transcript_id)
    if transcript.status is not TranscriptStatus.ready:
        raise AppError(409, "redacted_transcript_unavailable", "A current redacted transcript is not available yet")
    current_text = transcript_draft_text(db, transcript=transcript) or ""
    if not current_text.strip():
        raise AppError(409, "redacted_transcript_unavailable", "A non-empty redacted transcript is not available yet")

    transcript_version = (
        current_saved_transcript_version(db, transcript=transcript, draft_text=current_text)
        if transcript.source_revision > 0 and transcript.current_draft_turns_encrypted is None
        else _latest_matching_transcript_version(db, transcript=transcript, plaintext=current_text)
    )
    if transcript_version is None:
        raise AppError(409, "redacted_transcript_unavailable", "A current redacted transcript is not available yet")

    redaction_run = db.scalar(
        select(RedactionRun)
        .where(
            RedactionRun.transcript_id == transcript.id,
            RedactionRun.transcript_version_id == transcript_version.id,
            RedactionRun.owner_user_id == owner.id,
            *current_redaction_scope_filters(transcript),
        )
        .order_by(RedactionRun.created_at.desc(), RedactionRun.id.desc())
        .limit(1)
    )
    if (
        redaction_run is None
        or redaction_run.status is not RedactionRunStatus.succeeded
        or not redaction_run.redacted_text_encrypted
    ):
        raise AppError(409, "redacted_transcript_unavailable", "A current redacted transcript is not available yet")

    effective_redaction = effective_redaction_text_and_phi_index(db, run=redaction_run)
    redacted_text = effective_redaction.redacted_text.strip()
    if not redacted_text:
        raise AppError(409, "redacted_transcript_unavailable", "A non-empty redacted transcript is not available yet")

    protections = manual_pii_protections_from_entities(
        db,
        entities=manual_pii_entities_for_transcript(
            db,
            transcript_id=transcript.id,
            owner_user_id=owner.id,
        ),
        value_reader=manual_pii_entity_value,
    )
    redacted_text, _, _ = apply_manual_pii_redaction(
        transcript_text=redacted_text,
        dictation_text="",
        start_index=next_placeholder_index(redaction_run),
        protections=protections,
    )
    if not redacted_text.strip():
        raise AppError(409, "redacted_transcript_unavailable", "A non-empty redacted transcript is not available yet")
    return redacted_text


def _lock_split_source_writer_transcript(db: Session, owner: User, *, transcript_id: UUID) -> Transcript:
    """Re-check access, then use the runtime's owner/root/dictation order.

    Source-content writers use this lock so related source snapshots and
    Working note revisions are serialized with consultation split analysis.
    Title and capture-state-only changes retain their existing lighter paths.
    """
    _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    scope = lock_consultation_split_source_scope(
        db,
        owner_user_id=owner.id,
        transcript_id=transcript_id,
    )
    if scope is None:
        raise AppError(
            404,
            "not_found",
            "Transcript not found",
            {"resource": "transcript", "transcript_id": str(transcript_id)},
        )
    if transcript_is_expired(scope.transcript):
        raise AppError(
            404,
            "not_found",
            "Transcript not found",
            {"resource": "transcript", "transcript_id": str(transcript_id)},
        )
    from app.services.team_transfer import assert_owner_transfer_admission_open

    assert_owner_transfer_admission_open(db, owner_user_id=scope.owner.id)
    return scope.transcript


def create_transcript_capture_settings(
    db: Session, owner: User, *, transcript_id: UUID,
) -> TranscriptCaptureSettings:
    """Freeze effective batch diarisation policy for one microphone capture."""
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    if transcript_is_expired(transcript):
        raise AppError(404, "not_found", "Transcript not found", {"resource": "transcript", "transcript_id": str(transcript_id)})
    if transcript.ingestion_mode is not TranscriptIngestionMode.whole_file:
        raise AppError(409, "business_rule_violation", "Capture settings are available for whole-file recording", {"ingestion_mode": transcript.ingestion_mode.value})
    if transcript.status not in {TranscriptStatus.recording, TranscriptStatus.ready}:
        raise AppError(409, "business_rule_violation", "Transcript is not ready to start a recording", {"transcript_id": str(transcript.id)})
    assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    _, config, _model_name, _language = resolve_selected_team_stt(db, team_id=transcript.team_id)
    supported = stt_config_supports_diarization(config, connection_type="batch")
    capture_settings = TranscriptCaptureSettings(
        transcript_id=transcript.id,
        owner_user_id=owner.id,
        stt_config_id=config.id,
        stt_contract_fingerprint=_stt_capture_config_fingerprint(config),
        stt_diarisation_enabled=bool(diarization_preference_enabled(db, owner) and supported),
        stt_diarization_batch_enabled=bool(getattr(config, "diarization_batch_enabled", False)),
        stt_diarization_field_name=getattr(config, "diarization_field_name", None),
        stt_diarization_on_value=getattr(config, "diarization_on_value", "true"),
        stt_diarization_off_value=getattr(config, "diarization_off_value", "false"),
    )
    db.add(capture_settings)
    db.commit()
    db.refresh(capture_settings)
    return capture_settings


def _stt_capture_config_contract(config) -> dict[str, object]:
    """Project only non-secret provider contract fields that affect turn parsing."""
    return {
        "provider_preset": getattr(config, "provider_preset", None),
        "adapter_kind": getattr(getattr(config, "adapter_kind", None), "value", getattr(config, "adapter_kind", None)),
        "base_url": getattr(config, "base_url", None),
        "transcribe_path": getattr(config, "transcribe_path", None),
        "model_name": getattr(config, "model_name", None),
        "model_field_name": getattr(config, "model_field_name", None),
        "file_field_name": getattr(config, "file_field_name", None),
        "response_text_path": getattr(config, "response_text_path", None),
        "segments_path": getattr(config, "segments_path", None),
        "segment_text_field": getattr(config, "segment_text_field", None),
        "segment_start_field": getattr(config, "segment_start_field", None),
        "segment_end_field": getattr(config, "segment_end_field", None),
        "segment_speaker_field": getattr(config, "segment_speaker_field", None),
        "diarization_field_name": getattr(config, "diarization_field_name", None),
        "diarization_on_value": getattr(config, "diarization_on_value", "true"),
        "diarization_off_value": getattr(config, "diarization_off_value", "false"),
        "extra_form_field_names": sorted((getattr(config, "extra_form_fields_json", None) or {}).keys()),
    }


def _stt_capture_config_fingerprint(config) -> str:
    """Hash only non-secret provider contract fields that affect turn parsing."""
    contract = _stt_capture_config_contract(config)
    encoded = json.dumps(contract, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _stt_retry_diarization_contract_matches_config(config, *, job: TranscriptIngestionJob, resolved_model_name: str | None) -> bool:
    """Keep a captured diarisation choice only for its matching provider contract.

    Retries use the team's current provider selection.  The failed job has no
    separate contract fingerprint, so compare its frozen non-secret request
    and response fields with the current config before carrying forward the
    captured preference.  The resolved model is compared with the model that
    the retry would submit (rather than the config's default) so a selected
    model override does not spuriously invalidate an unchanged capture.
    """
    if job.stt_config_id != getattr(config, "id", None) or job.stt_model_name != resolved_model_name:
        return False
    current = _stt_capture_config_contract(config)
    # Model identity is compared separately above using the effective model
    # selected for both executions, since config.model_name may be unset when
    # the original request used a team/user selection override.
    current.pop("model_name", None)
    current["model_field_name"] = getattr(config, "model_field_name", None) or "model"
    frozen = {
        "provider_preset": job.stt_provider_preset,
        "adapter_kind": job.stt_adapter_kind,
        "base_url": job.stt_base_url,
        "transcribe_path": job.stt_transcribe_path,
        "model_field_name": job.stt_model_field_name,
        "file_field_name": job.stt_file_field_name,
        "response_text_path": job.stt_response_text_path,
        "segments_path": job.stt_segments_path,
        "segment_text_field": job.stt_segment_text_field,
        "segment_start_field": job.stt_segment_start_field,
        "segment_end_field": job.stt_segment_end_field,
        "segment_speaker_field": job.stt_segment_speaker_field,
        "diarization_field_name": job.stt_diarization_field_name,
        "diarization_on_value": job.stt_diarization_on_value,
        "diarization_off_value": job.stt_diarization_off_value,
        "extra_form_field_names": sorted((job.stt_extra_form_fields_json or {}).keys()),
    }
    return current == frozen


def snapshot_current_transcript_version(
    db: Session,
    *,
    transcript: Transcript,
    allow_empty: bool = False,
    mark_transcript_ready: bool = True,
) -> TranscriptVersion:
    """Return the immutable version matching the current saved transcript draft."""
    scope = lock_consultation_split_source_scope(
        db,
        owner_user_id=transcript.owner_user_id,
        transcript_id=transcript.id,
    )
    if scope is None:
        raise AppError(404, "not_found", "Transcript not found", {"resource": "transcript", "transcript_id": str(transcript.id)})
    transcript = scope.transcript
    assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    current_text = (
        decrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcripts",
            field="current_draft_text_encrypted",
            record_id=transcript.id,
            stored_value=transcript.current_draft_text_encrypted,
        )
        or ""
    )
    from app.services.structured_transcripts import (
        canonical_transcript_projection,
        load_current_turns,
        store_turns_on_version,
        turns_for_version,
    )
    structured_turns = load_current_turns(db, transcript=transcript)
    if structured_turns is not None:
        projection = canonical_transcript_projection(structured_turns)
        if projection != current_text:
            raise AppError(409, "transcript_version_mismatch", "Structured transcript does not match its saved text")
        has_clinical_text = any(
            turn.get("text", "").strip() and not turn.get("source_warning")
            for turn in structured_turns
        )
        if not has_clinical_text and (not allow_empty or projection.strip()):
            raise AppError(422, "business_rule_violation", "Transcript draft is empty", {"field": "current_draft_text_encrypted"})
        existing_versions = db.scalars(
            select(TranscriptVersion)
            .where(TranscriptVersion.transcript_id == transcript.id)
            .order_by(TranscriptVersion.version_no.desc(), TranscriptVersion.created_at.desc(), TranscriptVersion.id.desc())
        )
        for existing_version in existing_versions:
            existing_turns = turns_for_version(db, version=existing_version)
            if existing_turns is None or existing_turns != structured_turns:
                continue
            existing_text = decrypt_text_for_owner(
                db, owner_user_id=transcript.owner_user_id, table="transcript_versions",
                field="text_encrypted", record_id=existing_version.id,
                stored_value=existing_version.text_encrypted,
            )
            if existing_text == projection:
                if existing_version.content_digest is None:
                    existing_version.content_digest = _transcript_version_content_digest(
                        db, owner_user_id=transcript.owner_user_id, transcript_id=transcript.id,
                        plaintext=projection,
                    )
                    db.add(existing_version)
                if mark_transcript_ready:
                    transcript.status = TranscriptStatus.ready
                    db.add(transcript)
                    db.flush()
                return existing_version
        version = _create_transcript_version_from_text(
            db, transcript=transcript, owner_user_id=transcript.owner_user_id, plaintext=projection,
        )
        store_turns_on_version(db, version=version, owner_user_id=transcript.owner_user_id, turns=structured_turns)
        if mark_transcript_ready:
            transcript.status = TranscriptStatus.ready
            db.add(transcript)
        db.flush()
        return version
    current_text = current_text.strip()
    if not current_text and not allow_empty:
        raise AppError(422, "business_rule_violation", "Transcript draft is empty", {"field": "current_draft_text_encrypted"})
    existing_versions = db.scalars(
        select(TranscriptVersion)
        .where(TranscriptVersion.transcript_id == transcript.id)
        .order_by(TranscriptVersion.version_no.desc(), TranscriptVersion.created_at.desc(), TranscriptVersion.id.desc())
    )
    for existing_version in existing_versions:
        existing_text = (
            decrypt_text_for_owner(
                db,
                owner_user_id=transcript.owner_user_id,
                table="transcript_versions",
                field="text_encrypted",
                record_id=existing_version.id,
                stored_value=existing_version.text_encrypted,
            )
            or ""
        ).strip()
        if existing_text == current_text:
            if existing_version.content_digest is None:
                existing_version.content_digest = _transcript_version_content_digest(
                    db, owner_user_id=transcript.owner_user_id, transcript_id=transcript.id,
                    plaintext=current_text,
                )
                db.add(existing_version)
            if mark_transcript_ready:
                transcript.status = TranscriptStatus.ready
                db.add(transcript)
                db.flush()
            return existing_version
    version_id = uuid4()
    current_max = db.scalar(select(func.max(TranscriptVersion.version_no)).where(TranscriptVersion.transcript_id == transcript.id))
    version = TranscriptVersion(
        id=version_id,
        transcript_id=transcript.id,
        version_no=(current_max or 0) + 1,
        has_content=bool(current_text.strip()),
        content_digest=_transcript_version_content_digest(
            db, owner_user_id=transcript.owner_user_id, transcript_id=transcript.id,
            plaintext=current_text,
        ),
        text_encrypted=encrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcript_versions",
            field="text_encrypted",
            record_id=version_id,
            plaintext=current_text,
        ),
    )
    if mark_transcript_ready:
        transcript.status = TranscriptStatus.ready
    db.add(version)
    if mark_transcript_ready:
        db.add(transcript)
    db.flush()
    return version


def _normalize_manual_pii_type(value: str | None) -> str:
    normalized = " ".join((value or "PII").strip().split())
    return normalized[:255] or "PII"


def _normalize_manual_pii_value(value: str) -> str:
    return " ".join(value.strip().split())


def _manual_pii_value_hash(db: Session, *, owner_user_id: UUID, value: str) -> str:
    normalized = _normalize_manual_pii_value(value).lower()
    return keyed_digest_for_owner(
        db,
        owner_user_id=owner_user_id,
        purpose="transcript_manual_pii_entities.normalized_value_hash",
        value=normalized,
    )


def _legacy_manual_pii_value_hash(value: str) -> str:
    normalized = _normalize_manual_pii_value(value).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def manual_pii_entity_value(db: Session, *, entity: TranscriptManualPiiEntity) -> str:
    return (
        decrypt_text_for_owner(
            db,
            owner_user_id=entity.owner_user_id,
            table="transcript_manual_pii_entities",
            field="original_value_encrypted",
            record_id=entity.id,
            stored_value=entity.original_value_encrypted,
        )
        or ""
    )


def create_manual_pii_entity(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    entity_type: str,
    value: str,
    occurrence_count: int = 1,
) -> TranscriptManualPiiEntity:
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    normalized_type = _normalize_manual_pii_type(entity_type)
    normalized_value = _normalize_manual_pii_value(value)
    if not normalized_value:
        raise AppError(422, "business_rule_violation", "PII value is required", {"field": "value"})
    normalized_hash = _manual_pii_value_hash(db, owner_user_id=owner.id, value=normalized_value)
    legacy_normalized_hash = _legacy_manual_pii_value_hash(normalized_value)
    existing = db.scalar(
        select(TranscriptManualPiiEntity)
        .where(
            TranscriptManualPiiEntity.transcript_id == transcript.id,
            TranscriptManualPiiEntity.entity_type == normalized_type,
            TranscriptManualPiiEntity.normalized_value_hash.in_([normalized_hash, legacy_normalized_hash]),
        )
        .limit(1)
    )
    if existing is not None:
        existing.normalized_value_hash = normalized_hash
        existing.occurrence_count = max(existing.occurrence_count, occurrence_count)
        db.add(existing)
        db.commit()
        db.refresh(existing)
        return existing

    entity_id = uuid4()
    entity = TranscriptManualPiiEntity(
        id=entity_id,
        transcript_id=transcript.id,
        owner_user_id=transcript.owner_user_id,
        team_id=transcript.team_id,
        entity_type=normalized_type,
        original_value_encrypted=encrypt_text_for_owner(
            db,
            owner_user_id=owner.id,
            table="transcript_manual_pii_entities",
            field="original_value_encrypted",
            record_id=entity_id,
            plaintext=normalized_value,
        ),
        normalized_value_hash=normalized_hash,
        occurrence_count=occurrence_count,
    )
    db.add(entity)
    db.commit()
    db.refresh(entity)
    return entity


def delete_manual_pii_entity(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    entity_id: UUID,
) -> None:
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    entity = db.get(TranscriptManualPiiEntity, entity_id)
    if entity is None or entity.transcript_id != transcript.id:
        raise AppError(404, "not_found", "Manual PII entity not found", {"resource": "transcript_manual_pii_entity", "entity_id": str(entity_id)})
    if entity.owner_user_id != owner.id:
        raise AppError(403, "forbidden", "Transcript access is restricted to the owning user")
    db.delete(entity)
    db.commit()


def _enforce_live_chunk_hourly_duration_budget(
    db: Session,
    *,
    owner: User,
    duration_seconds: float,
) -> None:
    from app.services.transcript_streaming import enforce_live_stt_hourly_audio_limit, PCM_SAMPLE_RATE

    enforce_live_stt_hourly_audio_limit(
        db, owner_user_id=owner.id, requested_sample_count=ceil(duration_seconds * PCM_SAMPLE_RATE),
        limit_seconds=LIVE_CHUNK_HOURLY_DURATION_LIMIT_SECONDS, now=utcnow(),
    )


def _enforce_whole_file_hourly_usage_budget(
    db: Session,
    *,
    owner: User,
    source_audio_size_bytes: int,
    source_audio_duration_seconds: float,
    exclude_job_ids: tuple[UUID, ...] = (),
) -> None:
    if WHOLE_FILE_HOURLY_UPLOAD_BYTES <= 0 and WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS <= 0:
        return
    used_bytes, used_duration_seconds = ingestion_usage_totals_for_owner(
        db,
        owner_user_id=owner.id,
        since=utcnow() - timedelta(hours=1),
        job_kinds=(TranscriptIngestionJobKind.audio_file,),
        duration_column=TranscriptIngestionJob.source_audio_duration_seconds,
        exclude_job_ids=exclude_job_ids,
    )
    projected_bytes = used_bytes + source_audio_size_bytes
    projected_duration_seconds = used_duration_seconds + source_audio_duration_seconds
    if WHOLE_FILE_HOURLY_UPLOAD_BYTES > 0 and projected_bytes > WHOLE_FILE_HOURLY_UPLOAD_BYTES:
        raise AppError(
            429,
            "rate_limited",
            "Whole-file hourly upload size limit exceeded",
            {
                "window": "1 hour",
                "max_bytes": WHOLE_FILE_HOURLY_UPLOAD_BYTES,
                "used_bytes": used_bytes,
                "requested_bytes": source_audio_size_bytes,
            },
        )
    if WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS > 0 and projected_duration_seconds > WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS:
        raise AppError(
            429,
            "rate_limited",
            "Whole-file hourly audio limit exceeded",
            {
                "window": "1 hour",
                "max_seconds": WHOLE_FILE_HOURLY_DURATION_LIMIT_SECONDS,
                "used_seconds": round(used_duration_seconds, 2),
                "requested_seconds": round(source_audio_duration_seconds, 2),
            },
        )


def update_transcript_title(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    title: str | None,
) -> Transcript:
    transcript = _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    normalized_title = (title or "").strip() or None
    transcript.title = normalized_title
    db.add(transcript)
    db.commit()
    db.refresh(transcript)
    return transcript


def update_transcript(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    title: str | None,
    ingestion_mode: TranscriptIngestionMode | None,
    structured_context_json: dict | None,
    multiple_problems: bool | None = None,
    expected_updated_at: datetime | None = None,
) -> Transcript:
    transcript = (
        _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
        if structured_context_json is not None or ingestion_mode is not None
        else _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    )
    if title is not None:
        transcript.title = (title or "").strip() or None
    if ingestion_mode is not None and ingestion_mode is not transcript.ingestion_mode:
        _, allowed, message = can_switch_transcript_ingestion_mode(
            db,
            owner,
            transcript_id=transcript_id,
            target_mode=ingestion_mode,
        )
        if not allowed:
            raise AppError(409, "business_rule_violation", message or "Cannot switch transcript input mode")
        transcript.ingestion_mode = ingestion_mode
    if structured_context_json is not None:
        normalized_structured_context = normalize_structured_working_note(structured_context_json)
        if normalized_structured_context is None:
            raise AppError(
                422,
                "validation_error",
                "Structured working note must use EMIS profile with at least one non-empty section",
            )
        _assert_working_note_update_current(transcript, expected_updated_at)
        if transcript.working_note_mode is TranscriptWorkingNoteMode.freeform and transcript_has_working_note(db, transcript=transcript):
            raise AppError(409, "business_rule_violation", "Clear the working note before switching mode.", {"code": "working_note_mode_locked", "working_note_mode": transcript.working_note_mode.value})
        transcript.working_note_mode = TranscriptWorkingNoteMode.structured
        transcript.working_note_updated_at = utcnow()
        transcript.working_note_revision += 1
        transcript.working_note_last_operation_id = None
        set_freeform_working_note_text(db, transcript=transcript, plaintext=None)
        set_transcript_structured_context(db, transcript=transcript, plaintext=normalized_structured_context)
    # The source-writer lock refreshes the transcript from the database with
    # populate_existing=True. Apply this non-source marker after that refresh
    # so a combined PATCH does not discard the marker before commit.
    if multiple_problems is not None:
        transcript.multiple_problems = multiple_problems
    db.add(transcript)
    db.commit()
    db.refresh(transcript)
    return transcript


def assert_current_transcript_source_revision(transcript: Transcript, expected_revision: int | None) -> None:
    if expected_revision is not None and transcript.source_revision != expected_revision:
        raise AppError(
            409, "transcript_revision_conflict", "Transcript changed; reload before editing",
            {"current_revision": transcript.source_revision},
        )


def save_transcript_draft(
    db: Session, owner: User, *, transcript_id: UUID, payload: TranscriptDraftUpdate,
) -> TranscriptDraftAck:
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    ack_fields = dict(owner_user_id=owner.id, table="transcripts", field="draft_last_ack_encrypted", record_id=transcript.id)
    if transcript.draft_last_operation_id == payload.operation_id:
        saved_ack = decrypt_json_for_owner(db, stored_value=transcript.draft_last_ack_encrypted, **ack_fields)
        if saved_ack["expected_revision"] != payload.expected_revision:
            raise AppError(409, "transcript_operation_conflict", "Transcript operation was already used")
        version_id = saved_ack["version_id"]
        if version_id is not None:
            version = db.scalar(select(TranscriptVersion).where(
                TranscriptVersion.transcript_id == transcript.id,
                TranscriptVersion.id == UUID(version_id),
            ))
            if version is None:
                raise AppError(500, "draft_ack_unavailable", "Saved transcript acknowledgment is unavailable")
            text = transcript_version_text(db, transcript_version=version)
        else:
            text = saved_ack["text"]
        if text != payload.text:
            raise AppError(409, "transcript_operation_conflict", "Transcript operation was already used")
        return TranscriptDraftAck(revision=saved_ack["revision"], version_id=version_id, text=text)
    assert_current_transcript_source_revision(transcript, payload.expected_revision)
    assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    if transcript.status is not TranscriptStatus.ready or _resolved_transcript_status(db, transcript=transcript) is not TranscriptStatus.ready:
        raise AppError(409, "business_rule_violation", "Transcript editing is available after transcription finishes", {"code": "transcript_not_ready"})
    if transcript.current_draft_turns_encrypted is not None:
        raise AppError(
            409, "business_rule_violation", "Structured speaker turns must be edited one turn at a time",
            {"code": "structured_transcript_requires_turn_edits"},
        )

    draft_text = transcript_draft_text(db, transcript=transcript)
    if payload.text == (draft_text or ""):
        version = current_saved_transcript_version(db, transcript=transcript, draft_text=draft_text)
    else:
        set_transcript_draft_text(db, transcript=transcript, plaintext=payload.text)
        version = _create_transcript_version_from_text(
            db, transcript=transcript, owner_user_id=owner.id, plaintext=payload.text,
        )
    ack = TranscriptDraftAck(
        revision=transcript.source_revision, text=payload.text, version_id=version.id if version else None,
    )
    ack_metadata = {
        "expected_revision": payload.expected_revision,
        "revision": ack.revision,
        "version_id": str(version.id) if version else None,
    }
    if version is None:
        # A versionless legacy draft can still acknowledge a no-op without
        # minting a version. Keep its frozen text encrypted on the root.
        ack_metadata["text"] = ack.text
    transcript.draft_last_operation_id = payload.operation_id
    transcript.draft_last_ack_encrypted = encrypt_json_for_owner(
        db, plaintext=ack_metadata, **ack_fields,
    )
    db.commit()
    return ack


def commit_transcript_text(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    plaintext: str,
    commit: bool = True,
    preview_redaction: bool = True,
) -> Transcript:
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    from app.services.structured_transcripts import (
        _refresh_partial_source_warnings,
        _encrypt_current_turns,
        _normalize_turn,
        canonical_transcript_projection,
        load_current_turns,
        store_turns_on_version,
    )
    current_turns = load_current_turns(db, transcript=transcript)
    if current_turns is not None and any(turn.get("text", "").strip() for turn in current_turns):
        raise AppError(
            409,
            "business_rule_violation",
            "Structured speaker turns must be edited one turn at a time",
            {"code": "structured_transcript_requires_turn_edits"},
        )
    if current_turns is not None:
        scope_id = uuid4()
        turns = _refresh_partial_source_warnings(db, transcript=transcript, turns=[
            _normalize_turn({"scope_id": scope_id, "speaker_id": None, "text": plaintext})
        ])
        projection = canonical_transcript_projection(turns)
        _encrypt_current_turns(db, transcript=transcript, turns=turns)
        version = _create_transcript_version_from_text(
            db, transcript=transcript, owner_user_id=owner.id, plaintext=projection,
        )
        store_turns_on_version(db, version=version, owner_user_id=owner.id, turns=turns)
    else:
        version = _create_transcript_version_from_text(
            db,
            transcript=transcript,
            owner_user_id=owner.id,
            plaintext=plaintext,
        )
        set_transcript_draft_text(db, transcript=transcript, plaintext=plaintext)
    transcript.status = TranscriptStatus.ready
    db.add(transcript)
    if commit:
        db.commit()
        if preview_redaction:
            _attempt_preview_redaction(db, transcript_version=version)
        db.refresh(transcript)
    else:
        db.flush()
    return transcript


def delete_transcripts(
    db: Session,
    owner: User,
    *,
    transcript_ids: list[UUID],
) -> int:
    unique_ids: list[UUID] = []
    for transcript_id in transcript_ids:
        if transcript_id not in unique_ids:
            unique_ids.append(transcript_id)

    if not unique_ids:
        raise AppError(422, "business_rule_violation", "Select at least one transcript to delete")

    # Lock the owner/transcript roots BEFORE enumerating Vault refs. A
    # concurrent telehealth source-part upload holds this same owner/root
    # scope until its Vault reference is committed. Without the lock the
    # delete could miss a just-accepted staged part and orphan its secret.
    # Sort root locks to avoid a multi-consultation delete deadlock.
    transcripts_by_id = {
        transcript_id: _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
        for transcript_id in sorted(unique_ids)
    }
    transcripts = [transcripts_by_id[transcript_id] for transcript_id in unique_ids]
    return delete_locked_transcript_roots(db, owner=owner, transcripts=transcripts)


def delete_locked_transcript_roots(db: Session, *, owner: User, transcripts: list[Transcript]) -> int:
    """Shared root deletion mechanics; callers must hold owner/root locks."""
    deleting_transcript_ids = [transcript.id for transcript in transcripts]
    cleanup_job_ids = queue_retry_source_cleanup_for_transcripts(db, transcript_ids=deleting_transcript_ids)
    terminalize_attempts_for_transcripts(db, deleting_transcript_ids, utcnow())
    delete_dispatches_for_sources(
        db,
        generated_document_ids=list(db.scalars(select(GeneratedDocument.id).where(GeneratedDocument.transcript_id.in_(deleting_transcript_ids)))),
        ingestion_job_ids=list(db.scalars(select(TranscriptIngestionJob.id).where(TranscriptIngestionJob.transcript_id.in_(deleting_transcript_ids)))),
        template_suggestion_job_ids=list(db.scalars(select(TemplateSuggestionJob.id).where(TemplateSuggestionJob.transcript_id.in_(deleting_transcript_ids)))),
        consultation_split_execution_ids=list(db.scalars(select(ConsultationSplitExecution.id).where(ConsultationSplitExecution.transcript_id.in_(deleting_transcript_ids)))),
        consultation_split_intent_ids=list(db.scalars(select(ConsultationSplitIntent.id).where(ConsultationSplitIntent.transcript_id.in_(deleting_transcript_ids)))),
    )
    deleted_count = len(transcripts)
    deleted_ids = [str(transcript.id) for transcript in transcripts]
    # SQLAlchemy deletes transcript versions before it delegates the transcript
    # root's database cascades. Split analyses retain a version reference for
    # provenance while the root exists, so detach that now-terminal reference
    # immediately before deleting the root.
    db.execute(
        update(ConsultationSplitAnalysis)
        .where(ConsultationSplitAnalysis.transcript_id.in_(deleting_transcript_ids))
        .values(transcript_version_id=None, redaction_run_id=None)
    )
    db.execute(
        update(ConsultationSplitBatch)
        .where(ConsultationSplitBatch.transcript_id.in_(deleting_transcript_ids))
        .values(materialization_transcript_version_id=None)
    )
    for transcript in transcripts:
        db.delete(transcript)
    db.commit()
    process_transcript_audio_cleanup_jobs(db, job_ids=cleanup_job_ids)
    record_security_event(
        db,
        action="transcript_root_deleted",
        actor=owner,
        team_id=owner.team_id,
        details={"category": "transcript", "outcome": "success", "object_type": "transcript", "object_ids": deleted_ids, "deleted_count": deleted_count},
    )
    return deleted_count


def delete_expired_transcripts(
    db: Session,
    *,
    now: datetime | None = None,
    batch_size: int = 100,
) -> int:
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    comparison_now = now or utcnow()
    from app.models import GenerationTraceEvent
    expired_trace_ids = select(GenerationTraceEvent.id).where(GenerationTraceEvent.expires_at <= comparison_now).order_by(GenerationTraceEvent.expires_at).limit(batch_size)
    db.execute(delete(GenerationTraceEvent).where(GenerationTraceEvent.id.in_(expired_trace_ids)))
    db.commit()
    transcripts = list(
        db.scalars(
            select(Transcript)
            .where(Transcript.retention_expires_at <= comparison_now)
            .order_by(Transcript.retention_expires_at.asc(), Transcript.id.asc())
            .limit(batch_size)
        )
    )
    if not transcripts:
        return 0

    # Revalidate and lock the owner/root rows before scanning live Vault
    # references. This serializes expiry with in-flight telehealth part
    # acceptance, preventing a just-staged part from escaping root cleanup.
    candidate_ids = [transcript.id for transcript in transcripts]
    owner_ids = sorted({transcript.owner_user_id for transcript in transcripts})
    list(db.scalars(
        select(User).where(User.id.in_(owner_ids)).order_by(User.id.asc()).with_for_update()
    ))
    transcripts = list(db.scalars(
        select(Transcript)
        .where(Transcript.id.in_(candidate_ids), Transcript.retention_expires_at <= comparison_now)
        .order_by(Transcript.id.asc())
        .execution_options(populate_existing=True)
        .with_for_update()
    ))
    if not transcripts:
        db.rollback()
        return 0
    transcript_ids = [transcript.id for transcript in transcripts]
    cleanup_job_ids = queue_retry_source_cleanup_for_transcripts(db, transcript_ids=transcript_ids)
    terminalize_attempts_for_transcripts(db, transcript_ids, comparison_now)
    delete_dispatches_for_sources(
        db,
        generated_document_ids=list(db.scalars(select(GeneratedDocument.id).where(GeneratedDocument.transcript_id.in_(transcript_ids)))),
        ingestion_job_ids=list(db.scalars(select(TranscriptIngestionJob.id).where(TranscriptIngestionJob.transcript_id.in_(transcript_ids)))),
        template_suggestion_job_ids=list(db.scalars(select(TemplateSuggestionJob.id).where(TemplateSuggestionJob.transcript_id.in_(transcript_ids)))),
        consultation_split_execution_ids=list(db.scalars(select(ConsultationSplitExecution.id).where(ConsultationSplitExecution.transcript_id.in_(transcript_ids)))),
        consultation_split_intent_ids=list(db.scalars(select(ConsultationSplitIntent.id).where(ConsultationSplitIntent.transcript_id.in_(transcript_ids)))),
    )
    db.execute(
        update(ConsultationSplitAnalysis)
        .where(ConsultationSplitAnalysis.transcript_id.in_(transcript_ids))
        .values(transcript_version_id=None, redaction_run_id=None)
    )
    db.execute(
        update(ConsultationSplitBatch)
        .where(ConsultationSplitBatch.transcript_id.in_(transcript_ids))
        .values(materialization_transcript_version_id=None)
    )
    for transcript in transcripts:
        db.delete(transcript)
    db.commit()
    process_transcript_audio_cleanup_jobs(db, job_ids=cleanup_job_ids)
    transcript_retention_logger.info(
        "expired_transcript_roots_deleted",
        extra={"deleted_count": len(transcripts)},
    )
    return len(transcripts)


def _queue_ingestion_attempt_and_dispatch(
    db: Session, *, job: TranscriptIngestionJob, transcript: Transcript, measured_duration_seconds: float,
) -> None:
    """Create immutable audio reservation and deterministic dispatch with job."""
    now = utcnow()
    attempt = reserve_provider_attempt(
        db,
        team_id=transcript.team_id,
        owner_user_id=transcript.owner_user_id,
        resource=QuotaResource.audio_seconds,
        attempt_kind=AttemptKind.stt_conversation,
        correlation_id=job.id,
        attempt_number=job.active_attempt_number,
        reserved_units=ceil(measured_duration_seconds),
        reservation_valid_until=now + timedelta(seconds=INGESTION_RESERVATION_VALIDITY_SECONDS),
        authorized_at=now,
        transcript_id=transcript.id,
        transcript_ingestion_job_id=job.id,
        provider_adapter=job.stt_adapter_kind,
        provider_model=job.stt_model_name,
        measured_audio_seconds=measured_duration_seconds,
    )
    dispatch = add_pending_task_dispatch(
        db, dispatch_kind=TaskDispatchKind.ingestion, source_id=job.id,
        dispatch_sequence=job.active_attempt_number, next_attempt_at=job.next_retry_at,
    )
    job.celery_task_id = str(dispatch.task_id)
    db.add(attempt)
    db.add(job)


def queue_audio_chunk_ingestion(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    filename: str,
    source_audio_bytes: bytes,
    chunk_sequence_no: int,
    declared_duration_seconds: float | None,
    request_idempotency_key: str | None = None,
    _stream_recovery_window_id: UUID | None = None,
) -> tuple[Transcript, TranscriptIngestionJob]:
    # Preserve the established 403 owner-scope response, then reacquire the
    # canonical owner -> root lock before checking the stream barrier/admitting
    # an upload so stream start and ordinary chunk admission cannot race.
    _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    scope = lock_consultation_split_source_scope(
        db, owner_user_id=owner.id, transcript_id=transcript_id,
    )
    if scope is None or scope.owner.is_system_admin or scope.owner.team_id is None:
        raise AppError(404, "not_found", "Transcript not found")
    owner = scope.owner
    transcript = scope.transcript
    if transcript.team_id != scope.owner.team_id or transcript_is_expired(transcript):
        raise AppError(404, "not_found", "Transcript not found")
    stream_window = None
    stream_session = None
    stream_recovery_deadline = None
    if _stream_recovery_window_id is None:
        from app.services.team_transfer import assert_owner_transfer_admission_open
        assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    else:
        stream_window = db.scalar(select(TranscriptStreamWindow).where(
            TranscriptStreamWindow.id == _stream_recovery_window_id,
        ).with_for_update())
        stream_session = None if stream_window is None else db.scalar(select(TranscriptStreamSession).where(
            TranscriptStreamSession.id == stream_window.session_id,
            TranscriptStreamSession.transcript_id == transcript.id,
            TranscriptStreamSession.owner_user_id == owner.id,
        ).with_for_update())
        if (stream_window is None or stream_session is None
                or stream_window.status not in {TranscriptStreamWindowStatus.failed, TranscriptStreamWindowStatus.recovering}
                or stream_session.status not in {TranscriptStreamStatus.failed, TranscriptStreamStatus.recovering}):
            raise AppError(409, "stream_recovery_unavailable", "Stream recovery is no longer available")
        if chunk_sequence_no != transcript.next_live_chunk_sequence_no_applied:
            raise AppError(409, "stream_recovery_order_conflict", "Stream recovery order conflicts with transcript state")
        from app.services.transcript_streaming import FAILED_AUDIO_MAX_AGE
        stream_recovery_deadline = min(
            stream_window.recovery_audio_expires_at or (stream_window.created_at + FAILED_AUDIO_MAX_AGE),
            transcript.retention_expires_at,
        )
        if stream_recovery_deadline <= utcnow():
            raise AppError(410, "stream_recovery_expired", "Stored recovery audio has expired")
    if transcript.ingestion_mode is not TranscriptIngestionMode.live_chunked:
        raise AppError(
            409,
            "business_rule_violation",
            "Transcript ingestion mode does not accept live audio chunks",
            {"ingestion_mode": transcript.ingestion_mode.value},
        )
    if request_idempotency_key:
        existing_request = db.scalar(select(TranscriptIngestionJob).where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.request_idempotency_key == request_idempotency_key,
        ))
        if existing_request is not None:
            if (
                existing_request.job_kind is not TranscriptIngestionJobKind.live_chunk
                or existing_request.chunk_sequence_no != chunk_sequence_no
                or existing_request.source_audio_size_bytes != len(source_audio_bytes)
            ):
                raise AppError(409, "idempotency_conflict", "Upload request conflicts with an existing audio job")
            return transcript, existing_request
    existing = db.scalar(
        select(TranscriptIngestionJob).where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.chunk_sequence_no == chunk_sequence_no,
        )
    )
    if existing is not None:
        raise AppError(
            409,
            "conflict",
            "Chunk sequence number has already been submitted",
            {"transcript_id": str(transcript.id), "chunk_sequence_no": chunk_sequence_no},
        )
    _, config, resolved_model_name, resolved_language = resolve_selected_team_stt(db, team_id=transcript.team_id)
    ensure_stt_config_credential_ready(team_id=transcript.team_id, config=config)
    if stream_window is not None and stream_session is not None:
        expected = stream_session.selection_snapshot_json
        current_options = dict(config.extra_form_fields_json or {})
        current = {
            "config_id": str(config.id), "provider_preset": config.provider_preset,
            "adapter_kind": config.adapter_kind.value, "base_url": config.base_url,
            "model_name": resolved_model_name, "language": resolved_language,
            "mip_opt_out": True, "extra_query_params": dict(sorted(current_options.items())),
        }
        if expected != current:
            raise AppError(409, "stream_recovery_selection_changed", "Selected transcription options changed; recovery cannot continue")
    try:
        measured_duration_seconds = inspect_audio_duration_seconds(
            audio_bytes=source_audio_bytes,
            source_filename=filename,
        )
    except AppError as exc:
        if exc.code not in {"audio_duration_probe_failed", "audio_normalization_failed"}:
            raise
        raise AppError(422, "business_rule_violation", "Audio duration could not be inspected", {"field": "audio"}) from exc

    if measured_duration_seconds > 30:
        raise AppError(
            422,
            "business_rule_violation",
            "Audio duration exceeds the current maximum",
            {"field": "audio", "max_seconds": 30, "duration_seconds": round(measured_duration_seconds, 3)},
        )

    if stream_window is None:
        _enforce_live_chunk_hourly_duration_budget(db, owner=owner, duration_seconds=measured_duration_seconds)
    elif abs(measured_duration_seconds - stream_window.forwarded_sample_count / 16_000) > 0.1:
        raise AppError(422, "stream_recovery_duration_mismatch", "Recovery audio does not match the failed interval")
    job_id = uuid4()
    source_audio_vault_ref = None
    try:
        source_audio_vault_ref = write_transcript_ingestion_source_audio(job_id=job_id, audio_bytes=source_audio_bytes)
    except Exception:
        raise

    source_audio_stored_at = utcnow()
    job = TranscriptIngestionJob(
        id=job_id,
        transcript_id=transcript.id,
        owner_user_id=transcript.owner_user_id,
        team_id=transcript.team_id,
        job_kind=TranscriptIngestionJobKind.live_chunk,
        chunk_sequence_no=chunk_sequence_no,
        source_filename=filename,
        request_idempotency_key=request_idempotency_key,
        source_audio_blob=None,
        source_audio_vault_ref=source_audio_vault_ref,
        source_audio_size_bytes=len(source_audio_bytes),
        source_audio_expires_at=min(
            source_audio_stored_at + INGESTION_SOURCE_AUDIO_MAX_AGE,
            transcript.retention_expires_at,
            *([stream_recovery_deadline] if stream_recovery_deadline is not None else []),
        ),
        declared_duration_seconds=measured_duration_seconds,
        stt_config_id=config.id,
        stt_provider_preset=config.provider_preset,
        stt_adapter_kind=config.adapter_kind.value,
        stt_base_url=config.base_url,
        stt_transcribe_path=config.transcribe_path,
        stt_model_name=resolved_model_name,
        stt_model_field_name=config.model_field_name or "model",
        stt_language=resolved_language,
        stt_language_field_name=config.language_field_name or "language",
        stt_file_field_name=config.file_field_name,
        stt_response_text_path=config.response_text_path,
        stt_segments_path=config.segments_path,
        stt_segment_text_field=config.segment_text_field,
        stt_segment_start_field=config.segment_start_field,
        stt_segment_end_field=config.segment_end_field,
        stt_segment_speaker_field=config.segment_speaker_field,
        stt_extra_form_fields_json=dict(config.extra_form_fields_json or {}),
        status=TranscriptIngestionJobStatus.queued,
        transcript_stream_window_id=None if stream_window is None else stream_window.id,
    )
    if stream_window is not None and stream_session is not None:
        if stream_window.recovery_audio_vault_ref:
            queue_transcript_audio_cleanup(db, secret_refs=[stream_window.recovery_audio_vault_ref])
        stream_window.status = TranscriptStreamWindowStatus.recovering
        stream_session.status = TranscriptStreamStatus.recovering
        stream_window.recovery_audio_vault_ref = None
        stream_window.recovery_audio_size_bytes = None
        stream_window.recovery_audio_expires_at = None
        db.add(stream_window)
        db.add(stream_session)
    transcript.status = TranscriptStatus.transcribing
    db.add(job)
    db.add(transcript)
    try:
        db.flush()
        _queue_ingestion_attempt_and_dispatch(
            db, job=job, transcript=transcript, measured_duration_seconds=measured_duration_seconds,
        )
        mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=owner.id)
        db.commit()
    except Exception:
        db.rollback()
        if source_audio_vault_ref is not None:
            queue_orphan_transcript_audio_after_rollback(db, secret_ref=source_audio_vault_ref)
        raise

    if job.celery_task_id:
        try_publish_task_dispatch_safely(job.celery_task_id)
    db.refresh(transcript)
    db.refresh(job)
    record_security_event(
        db,
        action="audio_ingestion_queued",
        actor=owner,
        target=owner,
        team_id=transcript.team_id,
        details={
            "category": "upload",
            "outcome": "success",
            "object_type": "transcript_ingestion_job",
            "object_id": str(job.id),
            "transcript_id": str(transcript.id),
            "job_kind": job.job_kind.value,
            "source_audio_size_bytes": job.source_audio_size_bytes,
            "duration_seconds": round(measured_duration_seconds, 3),
        },
    )
    return transcript, job


def queue_audio_file_ingestion(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
    filename: str,
    source_audio_blob: bytes,
    source_audio_duration_seconds: float | None = None,
    source_audio_vault_ref: str | None = None,
    source_audio_expires_at: datetime | None = None,
    exclude_job_ids: tuple[UUID, ...] = (),
    request_idempotency_key: str | None = None,
    capture_settings_id: UUID | None = None,
    _diarisation_snapshot_job: TranscriptIngestionJob | None = None,
) -> tuple[Transcript, TranscriptIngestionJob]:
    transcript = _lock_split_source_writer_transcript(db, owner, transcript_id=transcript_id)
    if transcript.ingestion_mode is not TranscriptIngestionMode.whole_file:
        raise AppError(
            409,
            "business_rule_violation",
            "Transcript ingestion mode does not accept file ingestion",
            {"ingestion_mode": transcript.ingestion_mode.value},
        )
    # Exact idempotent replays only return an already admitted job, so preserve
    # replay behavior even if a capture started after the original request.
    if request_idempotency_key:
        existing_request = db.scalar(select(TranscriptIngestionJob).where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.request_idempotency_key == request_idempotency_key,
        ))
        if existing_request is not None:
            if (
                existing_request.job_kind is not TranscriptIngestionJobKind.audio_file
                or existing_request.source_audio_size_bytes != len(source_audio_blob)
            ):
                raise AppError(409, "idempotency_conflict", "Upload request conflicts with an existing audio job")
            return transcript, existing_request

    # Replays are safe under the lock and return only the already admitted job.
    # New jobs must pass the unresolved-capture barrier before credentials,
    # quota checks, or Vault writes.
    assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    existing_in_progress = db.scalar(
        select(TranscriptIngestionJob).where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.job_kind == TranscriptIngestionJobKind.audio_file,
            TranscriptIngestionJob.status.in_(
                [TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing]
            ),
            job_is_not_accepted_partial(),
        )
    )
    if existing_in_progress is not None:
        raise AppError(
            409,
            "conflict",
            "A file transcription job is already in progress for this session",
            {"transcript_id": str(transcript.id)},
        )
    capture_settings = None
    if capture_settings_id is not None:
        capture_settings = db.scalar(select(TranscriptCaptureSettings).where(
            TranscriptCaptureSettings.id == capture_settings_id,
            TranscriptCaptureSettings.transcript_id == transcript.id,
            TranscriptCaptureSettings.owner_user_id == owner.id,
        ))
        if capture_settings is None:
            raise AppError(404, "not_found", "Capture settings not found", {"resource": "transcript_capture_settings"})
    _, config, resolved_model_name, resolved_language = resolve_selected_team_stt(db, team_id=transcript.team_id)
    ensure_stt_config_credential_ready(team_id=transcript.team_id, config=config)
    if _diarisation_snapshot_job is not None:
        if _stt_retry_diarization_contract_matches_config(
            config,
            job=_diarisation_snapshot_job,
            resolved_model_name=resolved_model_name,
        ):
            # Preference and availability are frozen at the original capture.
            # They remain authoritative while its provider contract matches,
            # even if the user or administrator changed the setting since then.
            diarization_batch_enabled = _diarisation_snapshot_job.stt_diarization_batch_enabled
            stt_diarisation_enabled = _diarisation_snapshot_job.stt_diarisation_enabled
            diarization_field_name = _diarisation_snapshot_job.stt_diarization_field_name
            diarization_on_value = _diarisation_snapshot_job.stt_diarization_on_value
            diarization_off_value = _diarisation_snapshot_job.stt_diarization_off_value
        else:
            # Retry still uses the team's current provider, but never sends a
            # previous provider's request option or attribution contract to it.
            diarization_batch_enabled = bool(getattr(config, "diarization_batch_enabled", False))
            stt_diarisation_enabled = False
            diarization_field_name = getattr(config, "diarization_field_name", None)
            diarization_on_value = getattr(config, "diarization_on_value", "true")
            diarization_off_value = getattr(config, "diarization_off_value", "false")
    elif (
        capture_settings is not None
        and capture_settings.stt_config_id == config.id
        and capture_settings.stt_contract_fingerprint == _stt_capture_config_fingerprint(config)
    ):
        # A microphone's preference and eligibility are frozen at capture start.
        # Provider execution itself remains selected at upload time; a config
        # switch disables diarisation instead of reusing incompatible options.
        diarization_batch_enabled = capture_settings.stt_diarization_batch_enabled
        stt_diarisation_enabled = capture_settings.stt_diarisation_enabled
        diarization_field_name = capture_settings.stt_diarization_field_name
        diarization_on_value = capture_settings.stt_diarization_on_value
        diarization_off_value = capture_settings.stt_diarization_off_value
    else:
        diarization_batch_enabled = bool(getattr(config, "diarization_batch_enabled", False))
        stt_diarisation_enabled = bool(capture_settings_id is None and diarization_preference_enabled(db, owner)
                                       and stt_config_supports_diarization(config, connection_type="batch"))
        diarization_field_name = getattr(config, "diarization_field_name", None)
        diarization_on_value = getattr(config, "diarization_on_value", "true")
        diarization_off_value = getattr(config, "diarization_off_value", "false")
    # Quota and hourly-duration enforcement must use server inspection, never
    # caller or retry-row declarations. inspect() includes normalization fallback.
    try:
        resolved_source_audio_duration_seconds = inspect_audio_duration_seconds(
            audio_bytes=source_audio_blob, source_filename=filename,
        )
    except AppError as exc:
        if exc.code not in {"audio_duration_probe_failed", "audio_normalization_failed"}:
            raise
        raise AppError(422, "business_rule_violation", "Audio duration could not be inspected", {"field": "audio"}) from exc
    if resolved_source_audio_duration_seconds > WHOLE_FILE_MAX_DURATION_SECONDS:
        raise AppError(
            422, "business_rule_violation", "Audio duration exceeds the current maximum",
            {"field": "audio", "max_duration_seconds": WHOLE_FILE_MAX_DURATION_SECONDS,
             "duration_seconds": round(resolved_source_audio_duration_seconds, 3)},
        )
    _enforce_whole_file_hourly_usage_budget(
        db, owner=owner, source_audio_size_bytes=len(source_audio_blob),
        source_audio_duration_seconds=resolved_source_audio_duration_seconds,
        exclude_job_ids=exclude_job_ids,
    )

    job_id = uuid4()
    persisted_source_audio_vault_ref = source_audio_vault_ref
    if persisted_source_audio_vault_ref is None:
        persisted_source_audio_vault_ref = write_transcript_ingestion_source_audio(job_id=job_id, audio_bytes=source_audio_blob)
        source_audio_expires_at = utcnow() + INGESTION_SOURCE_AUDIO_MAX_AGE
    elif source_audio_expires_at is None:
        raise AppError(409, "ingestion_retry_unavailable", "The failed upload is no longer available to retry. Upload the audio file again.")

    job = TranscriptIngestionJob(
        id=job_id,
        transcript_id=transcript.id,
        owner_user_id=transcript.owner_user_id,
        team_id=transcript.team_id,
        job_kind=TranscriptIngestionJobKind.audio_file,
        chunk_sequence_no=None,
        source_filename=filename,
        request_idempotency_key=request_idempotency_key,
        capture_settings_id=(
            capture_settings.id if capture_settings is not None
            else (_diarisation_snapshot_job.capture_settings_id if _diarisation_snapshot_job is not None else None)
        ),
        source_audio_blob=None,
        source_audio_vault_ref=persisted_source_audio_vault_ref,
        source_audio_size_bytes=len(source_audio_blob),
        source_audio_duration_seconds=resolved_source_audio_duration_seconds,
        source_audio_expires_at=source_audio_expires_at,
        stt_config_id=config.id,
        stt_provider_preset=config.provider_preset,
        stt_adapter_kind=config.adapter_kind.value,
        stt_base_url=config.base_url,
        stt_transcribe_path=config.transcribe_path,
        stt_model_name=resolved_model_name,
        stt_model_field_name=config.model_field_name or "model",
        stt_language=resolved_language,
        stt_language_field_name=config.language_field_name or "language",
        stt_file_field_name=config.file_field_name,
        stt_response_text_path=config.response_text_path,
        stt_segments_path=config.segments_path,
        stt_segment_text_field=config.segment_text_field,
        stt_segment_start_field=config.segment_start_field,
        stt_segment_end_field=config.segment_end_field,
        stt_segment_speaker_field=config.segment_speaker_field,
        stt_extra_form_fields_json=dict(config.extra_form_fields_json or {}),
        stt_diarisation_enabled=stt_diarisation_enabled,
        stt_diarization_batch_enabled=diarization_batch_enabled,
        stt_diarization_field_name=diarization_field_name,
        stt_diarization_on_value=diarization_on_value,
        stt_diarization_off_value=diarization_off_value,
        status=TranscriptIngestionJobStatus.queued,
    )
    transcript.status = TranscriptStatus.transcribing
    db.add(job)
    db.add(transcript)
    try:
        db.flush()
        _queue_ingestion_attempt_and_dispatch(
            db, job=job, transcript=transcript,
            measured_duration_seconds=resolved_source_audio_duration_seconds,
        )
        if source_audio_vault_ref is None:
            mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=owner.id)
        db.commit()
    except Exception:
        db.rollback()
        if source_audio_vault_ref is None and persisted_source_audio_vault_ref is not None:
            queue_orphan_transcript_audio_after_rollback(db, secret_ref=persisted_source_audio_vault_ref)
        raise

    if job.celery_task_id:
        try_publish_task_dispatch_safely(job.celery_task_id)
    db.refresh(transcript)
    db.refresh(job)
    record_security_event(
        db,
        action="audio_ingestion_queued",
        actor=owner,
        target=owner,
        team_id=transcript.team_id,
        details={
            "category": "upload",
            "outcome": "success",
            "object_type": "transcript_ingestion_job",
            "object_id": str(job.id),
            "transcript_id": str(transcript.id),
            "job_kind": job.job_kind.value,
            "source_audio_size_bytes": job.source_audio_size_bytes,
            "duration_seconds": round(resolved_source_audio_duration_seconds, 3) if resolved_source_audio_duration_seconds is not None else None,
        },
    )
    return transcript, job


def retry_audio_file_ingestion(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
) -> tuple[Transcript, TranscriptIngestionJob, bytes, TranscriptIngestionJob]:
    transcript = _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    latest_job = latest_ingestion_job_for_transcript(db, transcript_id=transcript.id)
    if latest_job is None or latest_job.job_kind is not TranscriptIngestionJobKind.audio_file:
        raise AppError(409, "ingestion_retry_unavailable", "There is no failed uploaded audio available to retry for this session")
    # A transferred file retry creates a new destination-scoped job and must
    # not reuse the old team's diarization policy snapshot.
    transferred_job = (latest_job.team_id != transcript.team_id or
        (transcript.last_team_transfer_at is not None and latest_job.created_at < transcript.last_team_transfer_at))
    # Legacy file retry requeues a NEW ordinary job. A telehealth source must
    # instead retry its original job so channel provenance and session finalization
    # cannot be detached or applied as unlabelled audio.
    if db.scalar(select(TelehealthCapturePart.id).where(
        TelehealthCapturePart.ingestion_job_id == latest_job.id,
    ).limit(1)) is not None:
        raise AppError(409, "ingestion_retry_unavailable", "Retry the specific telehealth audio source job.")
    if latest_job.status is not TranscriptIngestionJobStatus.failed:
        raise AppError(409, "ingestion_retry_unavailable", "The latest uploaded audio is not in a retryable failed state")
    if not _retry_source_available(latest_job):
        if ingestion_retry_source_expired(latest_job):
            raise AppError(409, "ingestion_retry_expired", "The failed upload has expired. Upload the audio file again.")
        raise AppError(409, "ingestion_retry_unavailable", "The failed upload is no longer available to retry. Upload the audio file again.")

    source_audio_blob = _read_retry_source_audio(latest_job)
    transcript, retry_job = queue_audio_file_ingestion(
        db,
        owner,
        transcript_id=transcript.id,
        filename=latest_job.source_filename,
        source_audio_blob=source_audio_blob,
        # Always re-inspect retry bytes. Historic job duration is telemetry only.
        source_audio_duration_seconds=None,
        # Transfer the durable retry object instead of creating a second Vault
        # copy.  The old row is cleared in the same transaction below.
        source_audio_vault_ref=latest_job.source_audio_vault_ref,
        source_audio_expires_at=latest_job.source_audio_expires_at,
        exclude_job_ids=(latest_job.id,),
        _diarisation_snapshot_job=None if transferred_job else latest_job,
    )
    latest_job.source_audio_blob = None
    latest_job.source_audio_vault_ref = None
    latest_job.source_audio_size_bytes = None
    latest_job.source_audio_duration_seconds = None
    db.add(latest_job)
    db.commit()
    db.refresh(latest_job)
    db.refresh(retry_job)
    return transcript, retry_job, source_audio_blob, latest_job


def retry_failed_audio_ingestion(
    db: Session, owner: User, *, transcript_id: UUID, job_id: UUID | None = None,
) -> tuple[Transcript, TranscriptIngestionJob]:
    """Owner-initiated retry of retained failed file or live-chunk audio.

    Live chunks reuse their original job and sequence number, so later chunks
    cannot be applied out of order.  The Vault ref and its original deadline
    remain attached to that job.
    """
    transcript = _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    statement = select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.transcript_id == transcript.id,
        TranscriptIngestionJob.status == TranscriptIngestionJobStatus.failed,
    )
    if job_id is not None:
        statement = statement.where(TranscriptIngestionJob.id == job_id)
        candidates = list(db.scalars(statement))
    elif transcript.ingestion_mode is TranscriptIngestionMode.live_chunked:
        # The earliest unresolved gap must be retried first for live capture.
        candidates = list(db.scalars(statement.order_by(TranscriptIngestionJob.chunk_sequence_no.asc(), TranscriptIngestionJob.created_at.asc())))
    else:
        candidates = list(db.scalars(statement.order_by(TranscriptIngestionJob.created_at.desc())))
    if not candidates:
        raise AppError(409, "ingestion_retry_unavailable", "There is no failed audio available to retry for this session")
    job = next((candidate for candidate in candidates if _retry_source_available(candidate)), None)
    if job is None:
        if any(ingestion_retry_source_expired(candidate) for candidate in candidates):
            raise AppError(409, "ingestion_retry_expired", "The failed audio has expired. Provide the audio again.")
        raise AppError(409, "ingestion_retry_unavailable", "The failed audio is no longer available to retry. Provide the audio again.")
    # Lock in the established User -> Transcript -> Job order before creating
    # the new quota reservation and dispatch intent.
    db.scalar(select(User).where(User.id == owner.id).with_for_update())
    locked = _lock_ingestion_job_and_transcript(db, job_id=job.id)
    if locked is None:
        raise AppError(409, "ingestion_retry_unavailable", "The failed audio is no longer available to retry. Provide the audio again.")
    job, transcript = locked
    from app.services.team_transfer import assert_owner_transfer_admission_open
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    if (job.team_id != transcript.team_id or
        (transcript.last_team_transfer_at is not None and job.created_at < transcript.last_team_transfer_at)):
        latest = latest_ingestion_job_for_transcript(db, transcript_id=transcript.id)
        is_telehealth = db.scalar(select(TelehealthCapturePart.id).where(
            TelehealthCapturePart.ingestion_job_id == job.id,
        ).limit(1)) is not None
        if job.job_kind is TranscriptIngestionJobKind.audio_file and not is_telehealth and latest is not None and latest.id == job.id:
            transcript, fresh_job, _, _ = retry_audio_file_ingestion(db, owner, transcript_id=transcript.id)
            return transcript, fresh_job
        raise AppError(409, "ingestion_retry_unavailable", "Provide the audio again after a team transfer.")
    if job.status is not TranscriptIngestionJobStatus.failed or not _retry_source_available(job):
        _release_ingestion_transaction(db)
        raise AppError(409, "ingestion_retry_unavailable", "The failed audio is no longer available to retry. Provide the audio again.")
    job.active_attempt_number += 1
    job.next_retry_at = utcnow()
    job.status = TranscriptIngestionJobStatus.queued
    job.error_code = None
    job.error_message = None
    job.started_at = None
    job.completed_at = None
    # Reenable the same source and capture session after owner-initiated retry.
    # The existing job and Vault ref stay attached, unlike a new file upload.
    telehealth_part = db.scalar(select(TelehealthCapturePart).where(
        TelehealthCapturePart.ingestion_job_id == job.id,
        TelehealthCapturePart.transcript_id == transcript.id,
        TelehealthCapturePart.owner_user_id == owner.id,
    ).with_for_update())
    if telehealth_part is not None:
        capture_session = db.scalar(select(TelehealthCaptureSession).where(
            TelehealthCaptureSession.id == telehealth_part.session_id,
        ).with_for_update())
        if capture_session is None or capture_session.status not in ("failed", "processing", "partial"):
            raise AppError(409, "ingestion_retry_unavailable", "Telehealth capture state prevents retry.")
        telehealth_part.status = "processing"
        accepted_partial = capture_session.status == "partial"
        if not accepted_partial:
            capture_session.status = "processing"
        # Clearing a *transcription* failure is safe. Clearing an original
        # capture interruption after an STT retry would silently suppress
        # the persisted incomplete-recording warning in the clinical draft.
        if capture_session.failure_code == "transcription_failed":
            capture_session.failure_code = None
            capture_session.failure_channel = None
        capture_session.updated_at = utcnow()
        db.add(telehealth_part)
        db.add(capture_session)
    if telehealth_part is not None and accepted_partial:
        transcript.status = _resolved_transcript_status(db, transcript=transcript)
    else:
        transcript.status = TranscriptStatus.transcribing
    db.add(job)
    db.add(transcript)
    db.flush()
    _queue_ingestion_attempt_and_dispatch(
        db, job=job, transcript=transcript,
        measured_duration_seconds=float(job.source_audio_duration_seconds or job.declared_duration_seconds or 1),
    )
    db.commit()
    db.refresh(job)
    db.refresh(transcript)
    if job.celery_task_id:
        try_publish_task_dispatch_safely(job.celery_task_id)
    return transcript, job


_TERMINAL_INGESTION_JOB_STATUSES = frozenset(
    {
        TranscriptIngestionJobStatus.completed,
        TranscriptIngestionJobStatus.applied,
        TranscriptIngestionJobStatus.failed,
    }
)


def _release_ingestion_transaction(db: Session) -> None:
    """Release worker-row locks before an idempotent ingestion return."""
    if db.in_transaction():
        db.rollback()


def _return_released_ingestion_job(db: Session, job: TranscriptIngestionJob) -> TranscriptIngestionJob:
    """Return stable job metadata without retaining a transaction or row lock."""
    db.refresh(job)
    # Vault-backed queued jobs never need a deferred legacy blob. Materialize
    # its null state before detaching so callers can safely inspect the job
    # outcome without a detached-instance lazy load.
    if job.source_audio_vault_ref:
        db.refresh(job, attribute_names=["source_audio_blob"])
    db.expunge(job)
    _release_ingestion_transaction(db)
    return job


def _lock_ingestion_job_and_transcript(
    db: Session,
    *,
    job_id: UUID,
) -> tuple[TranscriptIngestionJob, Transcript] | None:
    """Lock root before child job, matching transcript-root deletion lock order."""
    job = db.scalar(
        select(TranscriptIngestionJob)
        .where(TranscriptIngestionJob.id == job_id)
        .execution_options(populate_existing=True)
    )
    if job is None:
        _release_ingestion_transaction(db)
        return None

    scope = lock_consultation_split_source_scope(
        db,
        owner_user_id=job.owner_user_id,
        transcript_id=job.transcript_id,
    )
    if scope is None:
        _release_ingestion_transaction(db)
        return None
    transcript = scope.transcript

    job = db.scalar(
        select(TranscriptIngestionJob)
        .where(TranscriptIngestionJob.id == job_id)
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if job is None:
        _release_ingestion_transaction(db)
        return None
    return job, transcript


def _ingestion_attempt(db: Session, *, job_id: UUID, lock: bool = False) -> ProviderAttempt | None:
    statement = select(ProviderAttempt).where(
        ProviderAttempt.correlation_id == job_id,
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
    ).order_by(ProviderAttempt.attempt_number.desc()).limit(1)
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _retry_delay_seconds(automatic_retry_count: int) -> int:
    return INGESTION_RETRY_BASE_SECONDS * (2 ** max(0, automatic_retry_count - 1))


def _is_transient_stt_failure(exc: AppError) -> bool:
    if exc.code in {"stt_timeout", "stt_unavailable"}:
        return True
    if exc.code != "stt_request_failed":
        return False
    provider_status = (exc.details or {}).get("provider_status_code")
    return provider_status == 429 or (isinstance(provider_status, int) and 500 <= provider_status <= 599)


def _retry_failure_outcome(exc: AppError) -> AttemptOutcome:
    """Keep ambiguous submitted-provider cost conservative during retries."""
    if exc.code in {"stt_timeout", "stt_unavailable"}:
        return AttemptOutcome.unknown
    provider_status = (exc.details or {}).get("provider_status_code")
    if isinstance(provider_status, int) and 500 <= provider_status <= 599:
        return AttemptOutcome.unknown
    return AttemptOutcome.failed


def _schedule_ingestion_retry(
    db: Session, *, job_id: UUID, code: str, message: str, outcome: AttemptOutcome, automatic: bool,
) -> TranscriptIngestionJob | None:
    """Settle the failed call and durably queue one later provider attempt."""
    db.rollback()
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is None:
        return None
    db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
    if locked is None:
        return None
    job, transcript = locked
    if transcript_is_expired(transcript) or not _retry_source_available(job):
        return _terminalize_ingestion_job_with_attempt(
            db, job_id=job.id, code=code, message=message, outcome=outcome,
        )
    attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
    if attempt is None or attempt.status is not AttemptStatus.submitted:
        return _return_released_ingestion_job(db, job)
    if automatic and job.automatic_retry_count >= INGESTION_AUTOMATIC_RETRY_LIMIT:
        return _terminalize_ingestion_job_with_attempt(
            db, job_id=job.id, code=code, message=message, outcome=outcome,
        )
    now = utcnow()
    settle_provider_attempt_audio(
        db, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=outcome, now=now,
    )
    if automatic:
        job.automatic_retry_count += 1
        retry_at = now + timedelta(seconds=_retry_delay_seconds(job.automatic_retry_count))
    else:
        retry_at = now
    job.active_attempt_number += 1
    job.next_retry_at = retry_at
    job.status = TranscriptIngestionJobStatus.queued
    job.error_code = None
    job.error_message = None
    job.started_at = None
    job.completed_at = None
    partial_capture = db.scalar(select(TelehealthCaptureSession.id).join(
        TelehealthCapturePart,
        TelehealthCapturePart.session_id == TelehealthCaptureSession.id,
    ).where(
        TelehealthCapturePart.ingestion_job_id == job.id,
        TelehealthCaptureSession.status == "partial",
    ).limit(1))
    transcript.status = (
        _resolved_transcript_status(db, transcript=transcript)
        if partial_capture is not None else TranscriptStatus.transcribing
    )
    db.add(job)
    db.add(transcript)
    db.flush()
    _queue_ingestion_attempt_and_dispatch(
        db, job=job, transcript=transcript,
        measured_duration_seconds=float(attempt.measured_audio_seconds),
    )
    db.commit()
    db.refresh(job)
    return job


def _delete_expired_ingestion_transcript(db: Session, *, transcript: Transcript) -> None:
    """Durably queue retry-audio cleanup before root cascade, then release its lock."""
    cleanup_job_ids = queue_retry_source_cleanup_for_transcripts(db, transcript_ids=[transcript.id])
    terminalize_attempts_for_transcripts(db, [transcript.id], utcnow())
    delete_dispatches_for_sources(
        db,
        generated_document_ids=list(db.scalars(select(GeneratedDocument.id).where(GeneratedDocument.transcript_id == transcript.id))),
        ingestion_job_ids=list(db.scalars(select(TranscriptIngestionJob.id).where(TranscriptIngestionJob.transcript_id == transcript.id))),
        template_suggestion_job_ids=list(db.scalars(select(TemplateSuggestionJob.id).where(TemplateSuggestionJob.transcript_id == transcript.id))),
        consultation_split_execution_ids=list(db.scalars(select(ConsultationSplitExecution.id).where(ConsultationSplitExecution.transcript_id == transcript.id))),
        consultation_split_intent_ids=list(db.scalars(select(ConsultationSplitIntent.id).where(ConsultationSplitIntent.transcript_id == transcript.id))),
    )
    db.execute(
        update(ConsultationSplitAnalysis)
        .where(ConsultationSplitAnalysis.transcript_id == transcript.id)
        .values(transcript_version_id=None, redaction_run_id=None)
    )
    db.execute(
        update(ConsultationSplitBatch)
        .where(ConsultationSplitBatch.transcript_id == transcript.id)
        .values(materialization_transcript_version_id=None)
    )
    db.delete(transcript)
    db.commit()
    process_transcript_audio_cleanup_jobs(db, job_ids=cleanup_job_ids)


def _claim_queued_ingestion_job(
    db: Session,
    *,
    job_id: UUID,
) -> tuple[TranscriptIngestionJob, Transcript, ProviderAttempt] | TranscriptIngestionJob | None:
    """Claim queued work once; terminal, in-flight, missing, and expired work is idempotent."""
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is None:
        _release_ingestion_transaction(db)
        return None
    # Initial identity read only discovers parent. State decisions occur after
    # this required User -> Transcript -> Job -> ProviderAttempt lock order.
    owner = db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    if owner is None:
        _release_ingestion_transaction(db)
        return None
    locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
    if locked is None:
        return None
    job, transcript = locked

    if transcript_is_expired(transcript):
        _delete_expired_ingestion_transcript(db, transcript=transcript)
        return None
    claim_now = utcnow()
    if (
        job.status is TranscriptIngestionJobStatus.queued
        and ingestion_retry_source_expired(job, now=claim_now)
        and (job.source_audio_vault_ref is not None or job.source_audio_blob is not None)
    ):
        expired_job = _expire_locked_ingestion_source(
            db,
            job=job,
            transcript=transcript,
            comparison_now=claim_now,
        )
        return _return_released_ingestion_job(db, expired_job)
    if job.status in _TERMINAL_INGESTION_JOB_STATUSES or job.status is TranscriptIngestionJobStatus.processing:
        return _return_released_ingestion_job(db, job)
    attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
    if attempt is None or attempt.status is not AttemptStatus.reserved or attempt.owner_user_id != owner.id:
        if attempt is not None and attempt.status is AttemptStatus.reserved:
            cancel_provider_attempt(db, attempt_id=attempt.id)
        _mark_job_failed(db, transcript, job, code="ingestion_attempt_missing", message="Ingestion accounting state is missing or conflicts")
        return _return_released_ingestion_job(db, job)
    now = utcnow()
    # Keep DB conditional transition even under row locks: SQLite ignores
    # FOR UPDATE and duplicate worker delivery must still lose safely.
    claim = db.execute(
        update(TranscriptIngestionJob)
        .where(
            TranscriptIngestionJob.id == job.id,
            TranscriptIngestionJob.status == TranscriptIngestionJobStatus.queued,
        )
        .values(status=TranscriptIngestionJobStatus.processing, started_at=now, next_retry_at=None)
    )
    if claim.rowcount != 1:
        _release_ingestion_transaction(db)
        return None
    db.expire(job)
    db.refresh(job)
    mark_provider_attempt_submitted(
        db, attempt_id=attempt.id,
        deadline_at=now + timedelta(seconds=INGESTION_PROVIDER_DEADLINE_SECONDS), now=now,
    )
    db.commit()
    db.refresh(job)
    db.refresh(transcript)
    db.refresh(attempt)
    db.expunge(job)
    db.expunge(transcript)
    db.expunge(attempt)
    _release_ingestion_transaction(db)
    return job, transcript, attempt


def _queued_ingestion_job_for_preparation(
    db: Session,
    *,
    job_id: UUID,
) -> TranscriptIngestionJob | None:
    """Return a queued-job snapshot for reversible local preparation only.

    This intentionally takes no row lock. Audio reads, normalization, and
    whole-file duration validation must finish before the conditional
    queued-to-processing claim. A successful claim is the point after which
    an external STT request may be dispatched.
    """
    with Session(bind=db.get_bind(), future=True) as preparation_db:
        job = preparation_db.get(TranscriptIngestionJob, job_id)
        if job is None:
            return None
        if job.status is TranscriptIngestionJobStatus.queued:
            preparation_db.expunge(job)
            return job

    # Preserve the existing stable return shape for terminal/in-flight jobs
    # without detaching caller-owned ORM instances during preparation lookup.
    job = db.get(TranscriptIngestionJob, job_id)
    if job is None:
        _release_ingestion_transaction(db)
        return None
    return _return_released_ingestion_job(db, job)


def _delete_if_ingestion_root_expired_before_preparation(db: Session, *, job_id: UUID) -> bool:
    """Expiry is definite pre-dispatch work; do not read Vault audio first."""
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is None:
        _release_ingestion_transaction(db)
        return True
    db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
    if locked is None:
        return True
    _job, transcript = locked
    if not transcript_is_expired(transcript):
        _release_ingestion_transaction(db)
        return False
    _delete_expired_ingestion_transcript(db, transcript=transcript)
    return True


def _expire_ingestion_source_before_preparation(db: Session, *, job_id: UUID) -> bool:
    """Enforce the source deadline before any Vault read or audio processing."""
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is None:
        _release_ingestion_transaction(db)
        return True
    owner = db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    if owner is None:
        _release_ingestion_transaction(db)
        return True
    locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
    if locked is None:
        return True
    job, transcript = locked
    comparison_now = utcnow()
    if (
        job.status is not TranscriptIngestionJobStatus.queued
        or not ingestion_retry_source_expired(job, now=comparison_now)
        or (job.source_audio_vault_ref is None and job.source_audio_blob is None)
    ):
        _release_ingestion_transaction(db)
        return False
    _expire_locked_ingestion_source(
        db,
        job=job,
        transcript=transcript,
        comparison_now=comparison_now,
    )
    _release_ingestion_transaction(db)
    return True


def _mark_telehealth_ingestion_part_failed(
    db: Session,
    *,
    job: TranscriptIngestionJob,
    failure_code: str,
    now: datetime,
) -> None:
    """Fail the Telehealth source and capture without erasing an earlier interruption."""
    capture_part = db.scalar(select(TelehealthCapturePart).where(
        TelehealthCapturePart.ingestion_job_id == job.id,
    ).with_for_update())
    if capture_part is not None:
        capture_part.status = "failed"
        capture_part.updated_at = now
        db.add(capture_part)
        capture_session = db.scalar(select(TelehealthCaptureSession).where(
            TelehealthCaptureSession.id == capture_part.session_id,
        ).with_for_update())
        if capture_session is not None and capture_session.status not in ("completed", "partial"):
            capture_session.status = "failed"
            # Preserve any earlier audio-clock, permission, or track warning.
            if capture_session.failure_code is None:
                capture_session.failure_channel = capture_part.channel
                capture_session.failure_code = failure_code
            capture_session.updated_at = now
            db.add(capture_session)


def _mark_job_failed(db: Session, transcript: Transcript, job: TranscriptIngestionJob, *, code: str, message: str) -> None:
    # Telehealth results cannot be applied one-sided. Mark a terminal source
    # failure on its owning capture so the other job never appears complete
    # and can still be retried from its existing Vault audio source.
    _mark_telehealth_ingestion_part_failed(
        db,
        job=job,
        failure_code="transcription_failed",
        now=utcnow(),
    )
    job.status = TranscriptIngestionJobStatus.failed
    job.error_code = code
    job.error_message = message[:255]
    job.completed_at = utcnow()
    if job.transcript_stream_window_id is not None:
        window = db.get(TranscriptStreamWindow, job.transcript_stream_window_id)
        if window is not None:
            session = db.get(TranscriptStreamSession, window.session_id)
            window.status = TranscriptStreamWindowStatus.failed
            if session is not None:
                session.status = TranscriptStreamStatus.failed
                session.failure_code = "stream_recovery_failed"
                session.updated_at = utcnow()
                db.add(session)
            db.add(window)
    db.add(job)
    db.add(transcript)
    db.flush()
    accepted_partial = db.scalar(select(TelehealthCapturePart.id).join(
        TelehealthCaptureSession,
        TelehealthCaptureSession.id == TelehealthCapturePart.session_id,
    ).where(
        TelehealthCapturePart.ingestion_job_id == job.id,
        TelehealthCaptureSession.status == "partial",
    ).limit(1)) is not None
    # Ordinary failures retain the established failed-root behavior. Only an
    # already accepted partial capture may resolve back to ready/transcribing.
    transcript.status = (
        _resolved_transcript_status(db, transcript=transcript)
        if accepted_partial else TranscriptStatus.failed
    )
    db.add(transcript)
    db.commit()


def _terminalize_ingestion_job_with_attempt(
    db: Session, *, job_id: UUID, code: str, message: str, outcome: AttemptOutcome,
    preclaim_only: bool = False,
) -> TranscriptIngestionJob | None:
    """Terminalize one worker failure; never leave a reservation orphaned."""
    db.rollback()
    identity = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job_id))
    if identity is not None and identity.owner_user_id is not None:
        db.scalar(select(User).where(User.id == identity.owner_user_id).with_for_update())
    locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
    if locked is None:
        # Root deletion nulls attempt content links but not quota accounting.
        attempt_identity = _ingestion_attempt(db, job_id=job_id)
        if attempt_identity is not None and attempt_identity.owner_user_id is not None:
            db.scalar(select(User).where(User.id == attempt_identity.owner_user_id).with_for_update())
        attempt = _ingestion_attempt(db, job_id=job_id, lock=True)
        if attempt is not None and attempt.status is AttemptStatus.submitted and preclaim_only:
            db.rollback()
        elif attempt is not None and attempt.status is AttemptStatus.submitted:
            settle_provider_attempt_audio(db, attempt_id=attempt.id,
                                          measured_audio_seconds=attempt.measured_audio_seconds, outcome=outcome)
            db.commit()
        elif attempt is not None and attempt.status is AttemptStatus.reserved:
            cancel_provider_attempt(db, attempt_id=attempt.id)
            db.commit()
        return None
    job, transcript = locked
    attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
    if transcript_is_expired(transcript):
        _delete_expired_ingestion_transcript(db, transcript=transcript)
        return None
    if job.status in _TERMINAL_INGESTION_JOB_STATUSES:
        return _return_released_ingestion_job(db, job)
    if preclaim_only and (
        job.status is not TranscriptIngestionJobStatus.queued
        or (attempt is not None and attempt.status is not AttemptStatus.reserved)
    ):
        return _return_released_ingestion_job(db, job)
    if attempt is None:
        _mark_job_failed(db, transcript, job, code="ingestion_attempt_missing", message="Ingestion accounting state is missing")
    else:
        if attempt.status is AttemptStatus.reserved:
            cancel_provider_attempt(db, attempt_id=attempt.id)
        elif attempt.status is AttemptStatus.submitted:
            settle_provider_attempt_audio(db, attempt_id=attempt.id,
                                          measured_audio_seconds=attempt.measured_audio_seconds, outcome=outcome)
        _mark_job_failed(db, transcript, job, code=code, message=message)
    return _return_released_ingestion_job(db, job)


def _apply_completed_live_chunks(db: Session, transcript: Transcript) -> None:
    scope = lock_consultation_split_source_scope(
        db,
        owner_user_id=transcript.owner_user_id,
        transcript_id=transcript.id,
    )
    if scope is None:
        return
    transcript = scope.transcript
    expected_sequence = transcript.next_live_chunk_sequence_no_applied
    advanced_sequence = False
    while True:
        job = db.scalar(
            select(TranscriptIngestionJob).where(
                TranscriptIngestionJob.transcript_id == transcript.id,
                TranscriptIngestionJob.job_kind == TranscriptIngestionJobKind.live_chunk,
                TranscriptIngestionJob.chunk_sequence_no == expected_sequence,
                TranscriptIngestionJob.status == TranscriptIngestionJobStatus.completed,
            )
        )
        if job is None:
            # A failed chunk remains an ordering barrier. Its retained source
            # can be manually retried; completed later chunks wait until the
            # gap succeeds, so their text cannot be committed out of order.
            break
        recovered_text = job_result_text(db, transcript=transcript, job=job) or ""
        from app.services.structured_transcripts import append_transcript_turns, load_current_turns
        existing_turns = load_current_turns(db, transcript=transcript)
        recovery_window = db.get(TranscriptStreamWindow, job.transcript_stream_window_id) if job.transcript_stream_window_id else None
        recovery_session = db.get(TranscriptStreamSession, recovery_window.session_id) if recovery_window is not None else None
        structured_source = (
            existing_turns is not None or job.stt_diarisation_enabled
            or (recovery_session is not None and recovery_session.stt_diarisation_enabled)
        )
        if structured_source:
            payload = decrypt_json_for_owner(
                db, owner_user_id=transcript.owner_user_id, table="transcript_ingestion_jobs",
                field="result_turns_encrypted", record_id=job.id, stored_value=job.result_turns_encrypted,
            )
            if payload is not None and (
                not isinstance(payload, dict) or payload.get("version") != 1 or not isinstance(payload.get("turns"), list)
            ):
                raise AppError(500, "transcript_turns_unavailable", "Structured transcript data is unavailable")
            append_transcript_turns(
                db, transcript=transcript, turns=payload["turns"] if payload else [],
                scope_id=job.id, fallback_text=recovered_text,
            )
        else:
            updated_draft_text = _append_chunk_text(
                transcript_draft_text(db, transcript=transcript), recovered_text,
            )
            set_transcript_draft_text(db, transcript=transcript, plaintext=updated_draft_text)
        job.status = TranscriptIngestionJobStatus.applied
        job.applied_at = utcnow()
        if job.transcript_stream_window_id is not None:
            window = db.scalar(select(TranscriptStreamWindow).where(
                TranscriptStreamWindow.id == job.transcript_stream_window_id,
            ).with_for_update())
            if window is not None:
                window.status = TranscriptStreamWindowStatus.committed
                window.committed_at = job.applied_at
                if recovered_text:
                    window.text_digest = keyed_digest_for_owner(
                        db, owner_user_id=transcript.owner_user_id,
                        purpose="transcript_stream_final_text", value=recovered_text,
                    )
                session = db.scalar(select(TranscriptStreamSession).where(
                    TranscriptStreamSession.id == window.session_id,
                ).with_for_update())
                if session is not None:
                    unresolved = db.scalar(select(TranscriptStreamWindow.id).where(
                        TranscriptStreamWindow.session_id == session.id,
                        TranscriptStreamWindow.status.in_((TranscriptStreamWindowStatus.failed,
                                                           TranscriptStreamWindowStatus.recovering)),
                        TranscriptStreamWindow.id != window.id,
                    ).limit(1))
                    if unresolved is None:
                        session.status = TranscriptStreamStatus.completed
                        session.completed_at = job.applied_at
                        session.lease_expires_at = job.applied_at
                    session.updated_at = job.applied_at
                    db.add(session)
                db.add(window)
        expected_sequence += 1
        advanced_sequence = True
        db.add(job)
        db.add(transcript)

    transcript.next_live_chunk_sequence_no_applied = expected_sequence
    if not advanced_sequence:
        return

    db.flush()
    transcript.status = _resolved_transcript_status(db, transcript=transcript)
    db.add(transcript)
    db.commit()
    db.refresh(transcript)
    _preview_redact_current_draft_if_ready(db, transcript=transcript)


def _mark_stale_live_chunk_jobs_failed(db: Session, *, transcript: Transcript) -> bool:
    if transcript.ingestion_mode is not TranscriptIngestionMode.live_chunked:
        return False
    if LIVE_CHUNK_PROCESSING_STALE_AFTER_SECONDS <= 0:
        return False

    cutoff = utcnow() - timedelta(seconds=LIVE_CHUNK_PROCESSING_STALE_AFTER_SECONDS)
    stale_jobs = list(
        db.scalars(
            select(TranscriptIngestionJob)
            .where(
                TranscriptIngestionJob.transcript_id == transcript.id,
                TranscriptIngestionJob.job_kind == TranscriptIngestionJobKind.live_chunk,
                TranscriptIngestionJob.status.in_(
                    [TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing]
                ),
                (
                    (TranscriptIngestionJob.started_at.is_not(None) & (TranscriptIngestionJob.started_at < cutoff))
                    | (TranscriptIngestionJob.started_at.is_(None) & (TranscriptIngestionJob.created_at < cutoff))
                ),
            )
            .order_by(TranscriptIngestionJob.chunk_sequence_no, TranscriptIngestionJob.created_at)
        )
    )
    if not stale_jobs:
        return False

    # Reconciliation may be reached from a read path; retain worker lock order
    # before changing either job or accounting state.
    owner = db.scalar(select(User).where(User.id == transcript.owner_user_id).with_for_update())
    if owner is None:
        db.rollback()
        return False
    locked_transcript = db.scalar(select(Transcript).where(Transcript.id == transcript.id).with_for_update())
    if locked_transcript is None:
        db.rollback()
        return False
    now = utcnow()
    for job in stale_jobs:
        locked_job = db.scalar(select(TranscriptIngestionJob).where(TranscriptIngestionJob.id == job.id).with_for_update())
        if locked_job is None or locked_job.status not in {TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing}:
            continue
        attempt = _ingestion_attempt(db, job_id=locked_job.id, lock=True)
        if attempt is not None:
            if attempt.status is AttemptStatus.reserved:
                cancel_provider_attempt(db, attempt_id=attempt.id, now=now)
            elif attempt.status is AttemptStatus.submitted:
                # Do not declare a valid long-running provider request stale
                # before its provider timeout/deadline has elapsed.
                if attempt.deadline_at is not None and attempt.deadline_at > now:
                    continue
                settle_provider_attempt_audio(
                    db, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
                    outcome=AttemptOutcome.unknown, now=now,
                )
        locked_job.status = TranscriptIngestionJobStatus.failed
        locked_job.error_code = "ingestion_processing_stale"
        locked_job.error_message = "Live audio chunk processing timed out before completion"
        locked_job.completed_at = now
        db.add(locked_job)
    db.commit()
    return True


def reconcile_transcript_status(
    db: Session,
    *,
    transcript: Transcript,
) -> Transcript:
    if transcript.ingestion_mode is TranscriptIngestionMode.live_chunked:
        _mark_stale_live_chunk_jobs_failed(db, transcript=transcript)
        _apply_completed_live_chunks(db, transcript)
        db.refresh(transcript)
    resolved_status = _resolved_transcript_status(db, transcript=transcript)
    if transcript.status is resolved_status:
        return transcript
    transcript.status = resolved_status
    db.add(transcript)
    db.commit()
    db.refresh(transcript)
    return transcript


def reconcile_live_chunk_progress(
    db: Session,
    *,
    transcript: Transcript,
) -> Transcript:
    return reconcile_transcript_status(db, transcript=transcript)


def finalize_live_capture(
    db: Session,
    owner: User,
    *,
    transcript_id: UUID,
) -> Transcript:
    transcript = _get_owner_transcript_for_ingestion(db, owner, transcript_id=transcript_id)
    assert_no_unresolved_stream_session(db, transcript_id=transcript.id)
    if transcript.ingestion_mode is not TranscriptIngestionMode.live_chunked:
        raise AppError(
            409,
            "business_rule_violation",
            "Only live capture transcripts can be finalized",
            {"field": "ingestion_mode"},
        )

    if transcript.status is TranscriptStatus.recording:
        transcript.status = TranscriptStatus.transcribing
        db.add(transcript)
        db.commit()
        db.refresh(transcript)

    transcript = reconcile_transcript_status(db, transcript=transcript)
    if transcript.status is TranscriptStatus.ready:
        _preview_redact_current_draft_if_ready(db, transcript=transcript)
        db.refresh(transcript)
    return transcript


def _trigger_waiting_generation_dispatches(db: Session, *, transcript_id: UUID) -> None:
    """Publish generation dispatches waiting for this transcript to become ready.

    This wakes already-published tasks immediately instead of waiting for their
    next 2-second Celery retry. Each publish is best-effort; pending rows retain
    the Beat publisher and published rows retain their scheduled retry fallback.
    """
    dispatches = find_waiting_generation_dispatches_for_transcript(db, transcript_id=transcript_id)
    for dispatch in dispatches:
        if dispatch.state is TaskDispatchState.pending:
            try_publish_task_dispatch_safely(str(dispatch.task_id))
        else:
            try_wake_published_generation_task_dispatch_safely(str(dispatch.task_id))


def process_transcript_ingestion_job(
    db: Session,
    *,
    job_id: UUID,
    legacy_audio_bytes: bytes | None = None,
    dispatch_sequence: int | None = None,
) -> TranscriptIngestionJob | None:
    # MDT receipts have a separate source-bound result publisher. Until that
    # worker branch is installed, acknowledge the durable outbox delivery but
    # leave the job queued; never let its text append to the ordinary flat root.
    # Fence by the durable transcript root first. Receipt rows can disappear
    # with a source cascade; no MDT-root job may enter ordinary flat append.
    root_job = db.get(TranscriptIngestionJob, job_id)
    if root_job is not None:
        root_transcript = db.get(Transcript, root_job.transcript_id)
        if root_transcript is not None and root_transcript.is_mdt:
            from app.services.mdt_ingestion_worker import process_mdt_ingestion_job
            return process_mdt_ingestion_job(
                db, job_id=job_id, legacy_audio_bytes=legacy_audio_bytes,
                dispatch_sequence=dispatch_sequence,
            )

    from app.models_mdt_capture import MDTAudioReceipt

    if db.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.ingestion_job_id == job_id,
    ).limit(1)) is not None:
        return db.get(TranscriptIngestionJob, job_id)

    stage = "job_lookup"
    try:
        preparation_job = _queued_ingestion_job_for_preparation(db, job_id=job_id)
    except Exception:
        _log_ingestion_failure(
            job_id=job_id, stage=stage, error_code="ingestion_failed", action="failure_observed",
        )
        raise
    if preparation_job is None:
        return None
    if preparation_job.status is not TranscriptIngestionJobStatus.queued:
        return preparation_job
    if dispatch_sequence is not None and preparation_job.active_attempt_number != dispatch_sequence:
        return preparation_job
    if preparation_job.next_retry_at is not None and preparation_job.next_retry_at > utcnow():
        return preparation_job

    if _delete_if_ingestion_root_expired_before_preparation(db, job_id=job_id):
        return None
    if _expire_ingestion_source_before_preparation(db, job_id=job_id):
        return db.get(TranscriptIngestionJob, job_id)

    try:
        stage = "source_read"
        audio_bytes = _read_queued_source_audio(db, preparation_job, legacy_audio_bytes=legacy_audio_bytes)
        stage = "audio_normalization"
        normalized_audio = normalize_audio_to_wav_16k_mono(
            audio_bytes=audio_bytes,
            source_filename=preparation_job.source_filename,
        )
        if preparation_job.job_kind is TranscriptIngestionJobKind.audio_file:
            stage = "duration_validation"
            enforce_whole_file_duration_limit(audio_bytes=normalized_audio.data)

        stage = "credential_resolution"
        try:
            bearer_token = resolve_stt_snapshot_bearer_token(
                db,
                team_id=preparation_job.team_id,
                stt_config_id=preparation_job.stt_config_id,
                provider_preset=preparation_job.stt_provider_preset,
                adapter_kind=preparation_job.stt_adapter_kind,
                base_url=preparation_job.stt_base_url,
                transcribe_path=preparation_job.stt_transcribe_path,
                file_field_name=preparation_job.stt_file_field_name,
                response_text_path=preparation_job.stt_response_text_path,
            )
        except AppError as exc:
            error_code = _safe_ingestion_diagnostic_error_code(exc.code)
            _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="failure_observed")
            failed_job = _terminalize_ingestion_job_with_attempt(
                db, job_id=job_id, code=exc.code, message=exc.message,
                outcome=AttemptOutcome.failed, preclaim_only=True,
            )
            if failed_job is not None and failed_job.status is TranscriptIngestionJobStatus.failed:
                _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="terminalized")
            return failed_job
        except Exception:
            error_code = "ingestion_failed"
            _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="failure_observed")
            failed_job = _terminalize_ingestion_job_with_attempt(
                db, job_id=job_id, code="ingestion_failed", message="Transcript ingestion job failed",
                outcome=AttemptOutcome.unknown, preclaim_only=True,
            )
            if failed_job is not None and failed_job.status is TranscriptIngestionJobStatus.failed:
                _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="terminalized")
            return failed_job

        # Conditional claim is immediately before irreversible external STT
        # dispatch. If deletion or expiry commits before this succeeds, no
        # provider request is made.
        _release_ingestion_transaction(db)
        claimed = _claim_queued_ingestion_job(db, job_id=job_id)
        if claimed is None:
            return None
        if isinstance(claimed, TranscriptIngestionJob):
            return claimed
        job, transcript, claimed_attempt = claimed

        # Successful queued -> processing claim is irreversible dispatch
        # boundary. Deletion after this point may discard only late results.
        stage = "stt_dispatch"
        is_telehealth = db.scalar(select(TelehealthCapturePart.id).where(
            TelehealthCapturePart.ingestion_job_id == job.id,
            TelehealthCapturePart.transcript_id == transcript.id,
            TelehealthCapturePart.owner_user_id == transcript.owner_user_id,
        ).limit(1)) is not None
        transcription_result = transcribe_with_stt_snapshot(
            db,
            team_id=transcript.team_id,
            stt_config_id=job.stt_config_id,
            provider_preset=job.stt_provider_preset,
            adapter_kind=job.stt_adapter_kind,
            base_url=job.stt_base_url,
            transcribe_path=job.stt_transcribe_path,
            file_field_name=job.stt_file_field_name,
            response_text_path=job.stt_response_text_path,
            extra_form_fields_json=job.stt_extra_form_fields_json,
            model_name=job.stt_model_name,
            model_field_name=job.stt_model_field_name,
            language=job.stt_language,
            language_field_name=job.stt_language_field_name,
            segments_path=job.stt_segments_path,
            segment_text_field=job.stt_segment_text_field,
            segment_start_field=job.stt_segment_start_field,
            segment_end_field=job.stt_segment_end_field,
            segment_speaker_field=job.stt_segment_speaker_field,
            stt_diarisation_enabled=job.stt_diarisation_enabled,
            **({"telehealth_timing": True} if is_telehealth else {}),
            diarization_batch_enabled=job.stt_diarization_batch_enabled,
            diarization_field_name=job.stt_diarization_field_name,
            diarization_on_value=job.stt_diarization_on_value,
            diarization_off_value=job.stt_diarization_off_value,
            audio_bytes=normalized_audio.data,
            filename=normalized_audio.filename,
            content_type=normalized_audio.content_type,
            _resolved_bearer_token=bearer_token,
        )
        if isinstance(transcription_result, str):
            transcript_text = transcription_result
            provider_turns = None
        else:
            transcript_text = getattr(transcription_result, "text", "")
            raw_turns = getattr(transcription_result, "turns", None)
            provider_turns = None if raw_turns is None else [
                {
                    "text": getattr(turn, "text", ""),
                    "speaker_id": getattr(turn, "speaker_id", None),
                    "start_ms": getattr(turn, "start_ms", None),
                    "end_ms": getattr(turn, "end_ms", None),
                }
                for turn in raw_turns
            ]
        if not isinstance(transcript_text, str):
            raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
        _release_ingestion_transaction(db)
        locked = _lock_ingestion_job_and_transcript(db, job_id=job_id)
        if locked is None:
            # Root may have been manually deleted while provider was running.
            _terminalize_ingestion_job_with_attempt(
                db, job_id=job_id, code="ingestion_source_deleted",
                message="Transcript source was deleted during ingestion", outcome=AttemptOutcome.unknown,
            )
            return None
        job, transcript = locked
        if transcript_is_expired(transcript):
            _delete_expired_ingestion_transcript(db, transcript=transcript)
            return None
        if job.status in _TERMINAL_INGESTION_JOB_STATUSES:
            # Another reconciliation path may have terminalized the job while
            # the provider was in flight. Provider expenditure still settles.
            terminal_attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
            if terminal_attempt is not None and terminal_attempt.status is AttemptStatus.submitted:
                settle_provider_attempt_audio(
                    db,
                    attempt_id=terminal_attempt.id,
                    measured_audio_seconds=terminal_attempt.measured_audio_seconds,
                    outcome=AttemptOutcome.unknown,
                )
                db.commit()
            return _return_released_ingestion_job(db, job)
        attempt = _ingestion_attempt(db, job_id=job.id, lock=True)
        if attempt is None or attempt.status is not AttemptStatus.submitted:
            stage = "result_persistence"
            return _terminalize_ingestion_job_with_attempt(
                db, job_id=job.id, code="ingestion_attempt_conflict",
                message="Ingestion accounting state conflicts", outcome=AttemptOutcome.unknown,
            )
        now = utcnow()
        stage = "result_persistence"
        job.result_text_encrypted = encrypt_text_for_owner(
            db,
            owner_user_id=transcript.owner_user_id,
            table="transcript_ingestion_jobs",
            field="result_text_encrypted",
            record_id=job.id,
            plaintext=transcript_text,
        )
        job.result_turns_encrypted = (
            encrypt_json_for_owner(
                db, owner_user_id=transcript.owner_user_id, table="transcript_ingestion_jobs",
                field="result_turns_encrypted", record_id=job.id,
                plaintext={"version": 1, "turns": provider_turns},
            )
            if provider_turns is not None else None
        )
        job.completed_at = now
        settle_provider_attempt_audio(
            db, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
            outcome=AttemptOutcome.succeeded,
        )

        # Telehealth audio_file jobs use the *same* measured quota and
        # encrypted provider-result path, but must NOT append their text yet.
        # Both source-labelled results are committed together only after the
        # whole capture completes (see telehealth_apply).
        telehealth_part = db.scalar(select(TelehealthCapturePart).where(
            TelehealthCapturePart.ingestion_job_id == job.id,
            TelehealthCapturePart.transcript_id == transcript.id,
            TelehealthCapturePart.owner_user_id == transcript.owner_user_id,
        ).with_for_update())
        if telehealth_part is not None:
            telehealth_part.status = "transcribed"
            telehealth_part.updated_at = now
            job.status = TranscriptIngestionJobStatus.completed
            job.source_audio_blob = None
            # A sibling may finish after expiry/interruption terminalized its
            # capture. Reconcile instead of resurrecting the transcript root.
            transcript.status = _resolved_transcript_status(db, transcript=transcript)
            db.add(telehealth_part)
            db.add(job)
            db.add(transcript)
            db.commit()  # Persist provider text even if final assembly fails.
            try:
                from app.services.telehealth_apply import apply_completed_telehealth_capture
                apply_completed_telehealth_capture(
                    db, capture_session_id=telehealth_part.session_id,
                )
            except Exception:
                db.rollback()
                # Never expose provider content/exception details to logs.
                transcript_ingestion_logger.warning(
                    "telehealth_capture_application_deferred",
                    extra={"capture_session_id": str(telehealth_part.session_id)},
                )
            if job.source_audio_vault_ref:
                try:
                    clear_ingestion_retry_source(
                        db, job_id=job.id, clear_storage=True,
                        clear_accounting=False, delete_backing_secret=True,
                    )
                except AppError:
                    pass
        elif job.job_kind is TranscriptIngestionJobKind.audio_file:
            job.status = TranscriptIngestionJobStatus.applied
            job.applied_at = now
            job.source_audio_blob = None
            existing_turns = load_current_turns(db, transcript=transcript)
            if job.stt_diarisation_enabled or existing_turns is not None:
                normalized_turns = provider_turns or []
                combined_turns = append_transcript_turns(
                    db, transcript=transcript, turns=normalized_turns, scope_id=job.id,
                    fallback_text=transcript_text, mark_ready=True,
                )
                updated_draft_text = canonical_transcript_projection(combined_turns)
            else:
                updated_draft_text = _append_chunk_text(
                    transcript_draft_text(db, transcript=transcript),
                    transcript_text,
                )
                set_transcript_draft_text(db, transcript=transcript, plaintext=updated_draft_text)
                combined_turns = None
            transcript_version = _create_transcript_version_from_text(
                db,
                transcript=transcript,
                owner_user_id=transcript.owner_user_id,
                plaintext=updated_draft_text,
            )
            if combined_turns is not None:
                store_turns_on_version(
                    db, version=transcript_version, owner_user_id=transcript.owner_user_id,
                    turns=combined_turns,
                )
            transcript.status = TranscriptStatus.ready
            db.add(job)
            db.add(transcript)
            db.commit()
            _trigger_waiting_generation_dispatches(db, transcript_id=transcript.id)
            _attempt_preview_redaction(db, transcript_version=transcript_version)
            if job.source_audio_vault_ref:
                try:
                    clear_ingestion_retry_source(
                        db,
                        job_id=job.id,
                        clear_storage=True,
                        clear_accounting=False,
                        delete_backing_secret=True,
                    )
                    db.refresh(transcript)
                except AppError:
                    pass
        else:
            job.status = TranscriptIngestionJobStatus.completed
            db.add(job)
            db.commit()
            if job.source_audio_vault_ref:
                try:
                    clear_ingestion_retry_source(
                        db,
                        job_id=job.id,
                        clear_storage=True,
                        clear_accounting=False,
                        delete_backing_secret=True,
                    )
                except AppError:
                    pass
            db.refresh(transcript)
            _apply_completed_live_chunks(db, transcript)
            if transcript.status is TranscriptStatus.ready:
                _trigger_waiting_generation_dispatches(db, transcript_id=transcript.id)
    except AppError as exc:
        error_code = _safe_ingestion_diagnostic_error_code(exc.code)
        _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="failure_observed")
        if _is_transient_stt_failure(exc):
            retried = _schedule_ingestion_retry(
                db, job_id=job_id, code=exc.code, message=exc.message,
                outcome=_retry_failure_outcome(exc), automatic=True,
            )
            if retried is not None:
                if retried.status is TranscriptIngestionJobStatus.queued:
                    _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="retry_scheduled")
                elif retried.status is TranscriptIngestionJobStatus.failed:
                    _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="terminalized")
                return retried
        failed_job = _terminalize_ingestion_job_with_attempt(
            db, job_id=job_id, code=exc.code, message=exc.message,
            outcome=AttemptOutcome.failed,
        )
        if failed_job is not None and failed_job.status is TranscriptIngestionJobStatus.failed:
            _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="terminalized")
        return failed_job
    except Exception:  # pragma: no cover
        error_code = "ingestion_failed"
        _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="failure_observed")
        failed_job = _terminalize_ingestion_job_with_attempt(
            db, job_id=job_id, code="ingestion_failed", message="Transcript ingestion job failed",
            outcome=AttemptOutcome.unknown,
        )
        if failed_job is not None and failed_job.status is TranscriptIngestionJobStatus.failed:
            _log_ingestion_failure(job_id=job_id, stage=stage, error_code=error_code, action="terminalized")
        return failed_job

    return _return_released_ingestion_job(db, job)


def attach_task_id_to_ingestion_job(db: Session, *, job_id: UUID, task_id: str | None) -> TranscriptIngestionJob:
    job = db.get(TranscriptIngestionJob, job_id)
    if job is None:
        raise AppError(404, "not_found", "Transcript ingestion job not found", {"resource": "transcript_ingestion_job", "job_id": str(job_id)})
    job.celery_task_id = task_id
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def mark_ingestion_job_enqueue_failed(db: Session, *, job_id: UUID, message: str) -> TranscriptIngestionJob:
    job = db.get(TranscriptIngestionJob, job_id)
    if job is None:
        raise AppError(404, "not_found", "Transcript ingestion job not found", {"resource": "transcript_ingestion_job", "job_id": str(job_id)})
    transcript = db.get(Transcript, job.transcript_id)
    if transcript is None:
        raise AppError(404, "not_found", "Transcript not found", {"resource": "transcript", "transcript_id": str(job.transcript_id)})
    _mark_job_failed(db, transcript, job, code="ingestion_enqueue_failed", message=message)
    db.refresh(job)
    return job
