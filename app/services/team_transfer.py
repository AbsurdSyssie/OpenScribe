"""Owner-serialized, durable clinician team transfers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import exists, select, text
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptOutcome, AttemptStatus,
    ConsultationSplitDraft, ConsultationSplitDraftStatus, ConsultationSplitIntent,
    ConsultationSplitIntentStatus,
    ConsultationSplitExecution, ConsultationSplitExecutionStatus,
    GeneratedDocument, GeneratedDocumentStatus, ProviderAttempt, Team,
    TeamRole, TeamStatus, TeamTransferRequest, TemplateSuggestionJob,
    TemplateSuggestionStatus, TelehealthCapturePart, Transcript, TranscriptIngestionJob,
    TranscriptIngestionJobStatus, TranscriptStreamSession, TelehealthCaptureSession,
    User, UserStatus, utcnow,
)
from app.services.auth import revoke_sessions_for_user
from app.services.content_crypto import encrypt_text_for_owner
from app.services.security_audit import add_security_event

logger = logging.getLogger("openscribe.team_transfer")


def _now(now: datetime | None = None) -> datetime:
    result = now or utcnow()
    if result.tzinfo is None:
        raise ValueError("team transfer timestamps must be timezone-aware")
    return result.astimezone(UTC)


def _bump_updated_at(row: TeamTransferRequest, now: datetime) -> None:
    current = _now(row.updated_at)
    row.updated_at = max(now, current + timedelta(microseconds=1))


def _lock_owner(db: Session, owner_user_id: UUID) -> User:
    user = db.scalar(
        select(User).where(User.id == owner_user_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise AppError(404, "not_found", "User not found")
    return user


def assert_owner_transfer_admission_open(db: Session, *, owner_user_id: UUID) -> None:
    """Serialize with transfer and reject new owner work while force transfer waits."""
    _lock_owner(db, owner_user_id)
    pending = db.scalar(select(TeamTransferRequest.id).where(
        TeamTransferRequest.owner_user_id == owner_user_id,
        TeamTransferRequest.status == "waiting",
        TeamTransferRequest.force.is_(True),
    ).limit(1))
    if pending is not None:
        raise AppError(409, "conflict", "Account transfer is waiting for accepted work to finish", {"reason_code": "team_transfer_pending"})


def _has_unexpired_roots(db: Session, owner_user_id: UUID, now: datetime) -> bool:
    return db.scalar(select(Transcript.id).where(
        Transcript.owner_user_id == owner_user_id,
        Transcript.retention_expires_at > now,
    ).limit(1)) is not None


def _blocker(db: Session, owner_user_id: UUID, now: datetime) -> str | None:
    from app.services.capture_activity import assert_no_active_capture

    try:
        assert_no_active_capture(db, owner_user_id=owner_user_id)
    except AppError:
        return "active_capture"

    open_review = db.scalar(
        select(ConsultationSplitDraft.id)
        .join(Transcript, Transcript.id == ConsultationSplitDraft.transcript_id)
        .where(
            ConsultationSplitDraft.owner_user_id == owner_user_id,
            ConsultationSplitDraft.status == ConsultationSplitDraftStatus.active,
            Transcript.owner_user_id == owner_user_id,
            Transcript.retention_expires_at > now,
            ~exists(select(ConsultationSplitIntent.id).where(
                ConsultationSplitIntent.owner_user_id == owner_user_id,
                ConsultationSplitIntent.transcript_id == Transcript.id,
                ConsultationSplitIntent.analysis_id == ConsultationSplitDraft.analysis_id,
                ConsultationSplitIntent.status == ConsultationSplitIntentStatus.bypassed,
                ConsultationSplitIntent.retention_expires_at > now,
            )),
        )
        .limit(1)
    )
    if open_review is not None:
        # An analysis-pending intent can be continued as one note; the transfer
        # remains blocked until that choice or confirmation reaches terminal
        # state. Legacy active drafts without an intent are equally blocked.
        return "split_intent_pending" if db.scalar(
            select(ConsultationSplitIntent.id).where(
                ConsultationSplitIntent.owner_user_id == owner_user_id,
                ConsultationSplitIntent.analysis_id == db.scalar(
                    select(ConsultationSplitDraft.analysis_id).where(ConsultationSplitDraft.id == open_review)
                ),
                ConsultationSplitIntent.status == ConsultationSplitIntentStatus.analysis_pending,
            ).limit(1)
        ) is not None else "open_split_review"

    unresolved_capture_job = db.scalar(select(TranscriptIngestionJob.id).where(
        TranscriptIngestionJob.owner_user_id == owner_user_id,
        TranscriptIngestionJob.status == TranscriptIngestionJobStatus.failed,
        TranscriptIngestionJob.source_audio_expires_at > now,
        (TranscriptIngestionJob.source_audio_blob.is_not(None) | TranscriptIngestionJob.source_audio_vault_ref.is_not(None)),
        (
            (TranscriptIngestionJob.job_kind == "live_chunk")
            | exists(select(TelehealthCapturePart.id).where(TelehealthCapturePart.ingestion_job_id == TranscriptIngestionJob.id))
        ),
    ).limit(1))
    if unresolved_capture_job is not None:
        return "failed_capture_work"

    # Older clients and interrupted server-side capture may predate capture
    # leases. Preserve their recovery state rather than transferring around it.
    open_stream = db.scalar(select(TranscriptStreamSession.id).where(
        TranscriptStreamSession.owner_user_id == owner_user_id,
        TranscriptStreamSession.status == "active",
    ).limit(1))
    if open_stream is not None:
        return "active_capture"
    processing_stream = db.scalar(select(TranscriptStreamSession.id).where(
        TranscriptStreamSession.owner_user_id == owner_user_id,
        TranscriptStreamSession.status.in_(("finalizing", "recovering")),
    ).limit(1))
    if processing_stream is not None:
        return "source_writes"
    recoverable_stream = db.scalar(select(TranscriptStreamSession.id).where(
        TranscriptStreamSession.owner_user_id == owner_user_id,
        TranscriptStreamSession.status == "failed",
    ).limit(1))
    if recoverable_stream is not None:
        return "failed_capture_work"

    open_telehealth = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.owner_user_id == owner_user_id,
        TelehealthCaptureSession.status == "active",
    ).limit(1))
    if open_telehealth is not None:
        return "active_capture"
    processing_telehealth = db.scalar(select(TelehealthCaptureSession.id).where(
        TelehealthCaptureSession.owner_user_id == owner_user_id,
        TelehealthCaptureSession.status.in_(("stopping", "processing")),
    ).limit(1))
    if processing_telehealth is not None:
        return "source_writes"
    recoverable_telehealth = db.scalar(
        select(TelehealthCaptureSession.id)
        .join(TelehealthCapturePart, TelehealthCapturePart.session_id == TelehealthCaptureSession.id)
        .where(
            TelehealthCaptureSession.owner_user_id == owner_user_id,
            TelehealthCaptureSession.status.in_(("interrupted", "partial", "failed")),
            TelehealthCapturePart.source_audio_vault_ref.is_not(None),
            TelehealthCapturePart.source_audio_expires_at > now,
        ).limit(1)
    )
    if recoverable_telehealth is not None:
        return "failed_capture_work"

    submitted = db.scalar(select(ProviderAttempt.id).where(
        ProviderAttempt.owner_user_id == owner_user_id,
        ProviderAttempt.status == AttemptStatus.submitted,
    ).limit(1))
    if submitted is not None:
        return "provider_work"

    # Synchronous redaction/NLP intervals use a shared session advisory lock.
    # This transaction takes the matching exclusive xact lock without waiting,
    # so transfers never deadlock against an owner lock held by provider work.
    from app.services.team_transfer_scope import provider_scope_lock_key
    acquired = db.scalar(text("SELECT pg_try_advisory_xact_lock(:lock_key)"), {"lock_key": provider_scope_lock_key(owner_user_id)})
    if not acquired:
        return "provider_work"

    # Provider attempts reserved but not submitted are cancellable; the worker
    # must not cross the submit boundary while a force transfer is pending.
    predicates = (
        select(ProviderAttempt.id).where(
            ProviderAttempt.owner_user_id == owner_user_id,
            ProviderAttempt.status == AttemptStatus.reserved,
            ProviderAttempt.reservation_valid_until > now,
        ).limit(1),
        select(TranscriptIngestionJob.id).where(
            TranscriptIngestionJob.owner_user_id == owner_user_id,
            TranscriptIngestionJob.status.in_([TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing]),
        ).limit(1),
        select(GeneratedDocument.id).where(
            GeneratedDocument.owner_user_id == owner_user_id,
            GeneratedDocument.status.in_([GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing]),
        ).limit(1),
        select(ConsultationSplitExecution.id).where(
            ConsultationSplitExecution.owner_user_id == owner_user_id,
            ConsultationSplitExecution.status.in_([ConsultationSplitExecutionStatus.queued, ConsultationSplitExecutionStatus.processing]),
        ).limit(1),
        select(TemplateSuggestionJob.id).where(
            TemplateSuggestionJob.owner_user_id == owner_user_id,
            TemplateSuggestionJob.status.in_([TemplateSuggestionStatus.queued, TemplateSuggestionStatus.processing]),
        ).limit(1),
    )
    if any(db.scalar(query) is not None for query in predicates):
        return "source_writes"
    return None


def _approval_encrypted(db: Session, *, owner_user_id: UUID, row_id: UUID, description: str | None) -> str | None:
    if description is None:
        return None
    return encrypt_text_for_owner(
        db,
        owner_user_id=owner_user_id,
        table=TeamTransferRequest.__tablename__,
        field="approval_description_encrypted",
        record_id=row_id,
        plaintext=description,
    )


def request_team_transfer(
    db: Session,
    actor: User,
    *,
    owner_user_id: UUID,
    expected_source_team_id: UUID,
    destination_team_id: UUID,
    destination_role: str,
    force: bool = False,
    approval_description: str | None = None,
    now: datetime | None = None,
) -> TeamTransferRequest:
    now = _now(now)
    if not actor.is_system_admin:
        raise AppError(403, "forbidden", "System-admin team transfer access required")
    team_rows = db.scalars(select(Team).where(
        Team.id.in_(sorted({expected_source_team_id, destination_team_id})),
    ).order_by(Team.id).with_for_update()).all()
    teams_by_id = {team.id: team for team in team_rows}
    owner = _lock_owner(db, owner_user_id)
    if owner.is_system_admin:
        raise AppError(409, "conflict", "System-admin accounts cannot be transferred")
    if owner.team_id != expected_source_team_id:
        raise AppError(409, "conflict", "Account team changed; reload the member list", {"reason_code": "source_team_changed"})
    if destination_role not in {TeamRole.user.value, TeamRole.leader.value}:
        raise AppError(422, "business_rule_violation", "Choose a regular-member or team-leader role", {"field": "destination_role"})
    if owner.team_id == destination_team_id:
        raise AppError(422, "business_rule_violation", "Choose a different destination team", {"field": "destination_team_id"})
    destination = teams_by_id.get(destination_team_id)
    source = teams_by_id.get(owner.team_id)
    if destination is None or destination.status is not TeamStatus.active:
        raise AppError(422, "business_rule_violation", "Destination team must be active", {"field": "destination_team_id"})
    if source is None:
        raise AppError(409, "conflict", "Source team is unavailable")
    existing = db.scalar(select(TeamTransferRequest.id).where(
        TeamTransferRequest.owner_user_id == owner.id,
        TeamTransferRequest.status == "waiting",
    ).limit(1))
    if existing is not None:
        raise AppError(409, "conflict", "An account transfer is already waiting", {"transfer_id": str(existing)})

    # Capture has an explicit precedence and is never forceable.
    from app.services.capture_activity import assert_no_active_capture
    assert_no_active_capture(db, owner_user_id=owner.id)
    blocker = _blocker(db, owner.id, now)
    if blocker == "active_capture":
        raise AppError(409, "conflict", "Stop audio recording and wait for accepted uploads before transferring this account", {"reason_code": blocker})
    if blocker == "failed_capture_work":
        raise AppError(409, "conflict", "Resolve or allow retained live-capture audio to expire before transferring this account", {"reason_code": blocker})

    has_live_roots = _has_unexpired_roots(db, owner.id, now)
    description = (approval_description or "").strip()
    if has_live_roots:
        if not description or len(description) > 500:
            raise AppError(422, "business_rule_violation", "Describe the data-controller approval in 1 to 500 characters", {"field": "approval_description"})
    elif description:
        raise AppError(422, "business_rule_violation", "Approval context is only accepted when the account has unexpired consultations", {"field": "approval_description"})

    if blocker is not None and not force:
        if blocker in {"open_split_review", "split_intent_pending"}:
            raise AppError(409, "conflict", "Complete the open consultation review before transferring this account", {"reason_code": blocker})
        raise AppError(409, "conflict", "Account has accepted work in progress", {"reason_code": blocker})
    if blocker in {"open_split_review", "split_intent_pending"}:
        raise AppError(409, "conflict", "Complete the open consultation review before transferring this account", {"reason_code": blocker})

    row_id = uuid4()
    row = TeamTransferRequest(
        id=row_id,
        owner_user_id=owner.id,
        requested_by_user_id=actor.id,
        source_team_id=source.id,
        destination_team_id=destination.id,
        destination_role=destination_role,
        force=force,
        approval_description_encrypted=_approval_encrypted(
            db, owner_user_id=owner.id, row_id=row_id, description=description or None,
        ),
        status="waiting" if force and blocker else "completed",
        blocker_code=blocker,
        old_team_name=source.name,
        new_team_name=destination.name,
        completed_at=None if force and blocker else now,
    )
    db.add(row)
    if row.status == "waiting":
        _cancel_unsubmitted_owner_work(db, owner.id, now)
    if row.status == "completed":
        _complete_transfer(db, row, owner, destination, now)
    add_security_event(
        db,
        action="clinician_team_transfer_requested" if row.status == "waiting" else "clinician_team_transferred",
        actor=actor,
        target=owner,
        team_id=source.id,
        details={
            "category": "account",
            "outcome": "waiting" if row.status == "waiting" else "success",
            "transfer_id": str(row.id),
            "source_team_id": str(source.id),
            "destination_team_id": str(destination.id),
            "destination_role": destination_role,
            "force": force,
            "approval_provided": has_live_roots,
            "blocker_code": blocker,
        },
    )
    db.commit()
    db.refresh(row)
    if row.status == "completed":
        _send_transfer_email(
            db, owner_user_id=owner.id, destination_name=row.new_team_name,
            destination_role=row.destination_role,
        )
    return row


def _send_transfer_email(
    db: Session, *, owner_user_id: UUID, destination_name: str, destination_role: str,
) -> None:
    """Send a post-commit notice; delivery failures never roll back the move."""
    try:
        from app.models import User
        from app.services.mail import MailMessage, load_mail_config_from_env, send_transactional_email

        user = db.get(User, owner_user_id)
        if user is None:
            return
        role_label = "team leader" if destination_role == TeamRole.leader.value else "regular member"
        send_transactional_email(
            MailMessage(
                purpose="team_transfer",
                to_email=user.email,
                subject="Your OpenScribe team has changed",
                text_body=f"Your OpenScribe account has moved to {destination_name} as a {role_label}. Sign in to continue.",
            ),
            config=load_mail_config_from_env(),
        )
    except Exception:
        # Email errors may contain provider response data; log only a bounded code.
        logger.warning("team_transfer_email_failed", extra={"event": "team_transfer_email_failed"})


def _complete_transfer(db: Session, row: TeamTransferRequest, owner: User, destination: Team, now: datetime) -> None:
    from app.services.team_transfer_scope import move_consultation_scope

    if owner.team_id != row.source_team_id or destination.id != row.destination_team_id or destination.status is not TeamStatus.active:
        row.status = "failed"
        row.blocker_code = None
        row.updated_at = now
        return
    move_consultation_scope(
        db,
        owner=owner,
        source_team_id=row.source_team_id,
        destination_team_id=row.destination_team_id,
        now=now,
    )
    owner.team_id = destination.id
    owner.team_role = TeamRole(row.destination_role)
    revoke_sessions_for_user(db, owner, reason="team_transfer", commit=False)
    row.status = "completed"
    row.blocker_code = None
    row.completed_at = now
    row.updated_at = now
    db.add(owner)
    db.add(row)


def _cancel_unsubmitted_owner_work(db: Session, owner_user_id: UUID, now: datetime) -> None:
    """Terminalize queued source rows that have not crossed provider submission."""
    from app.models import (
        ConsultationSplitExecution, ProviderAttempt,
    )
    from app.services.quota_lifecycle import cancel_pending_dispatches_for_sources

    provider_work = db.scalars(select(ProviderAttempt).where(
        ProviderAttempt.owner_user_id == owner_user_id,
        (
            (ProviderAttempt.status == AttemptStatus.submitted)
            | ((ProviderAttempt.status == AttemptStatus.settled) & (ProviderAttempt.deadline_at > now))
        ),
    )).all()
    # Some workers settle quota before saving their result. Give the source
    # write its existing provider deadline before treating it as abandoned.
    protected_documents = {attempt.generated_document_id for attempt in provider_work if attempt.generated_document_id}
    protected_ingestion = {attempt.transcript_ingestion_job_id for attempt in provider_work if attempt.transcript_ingestion_job_id}
    protected_executions = {attempt.consultation_split_execution_id for attempt in provider_work if attempt.consultation_split_execution_id}
    protected_suggestions = {
        attempt.correlation_id
        for attempt in provider_work
        if attempt.attempt_kind.value == "llm_template_suggestion"
    }
    doc_ids: list[UUID] = []
    job_ids: list[UUID] = []
    execution_ids: list[UUID] = []
    suggestion_ids: list[UUID] = []
    for job in db.scalars(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.owner_user_id == owner_user_id,
        TranscriptIngestionJob.status.in_([TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing]),
    ).with_for_update()).all():
        if job.id in protected_ingestion:
            continue
        job_ids.append(job.id)
    for document in db.scalars(select(GeneratedDocument).where(
        GeneratedDocument.owner_user_id == owner_user_id,
        GeneratedDocument.status.in_([GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing]),
    ).with_for_update()).all():
        if document.id in protected_documents:
            continue
        doc_ids.append(document.id)
    for execution in db.scalars(select(ConsultationSplitExecution).where(
        ConsultationSplitExecution.owner_user_id == owner_user_id,
        ConsultationSplitExecution.status.in_([ConsultationSplitExecutionStatus.queued, ConsultationSplitExecutionStatus.processing]),
    ).with_for_update()).all():
        if execution.id in protected_executions:
            continue
        execution_ids.append(execution.id)
    for suggestion in db.scalars(select(TemplateSuggestionJob).where(
        TemplateSuggestionJob.owner_user_id == owner_user_id,
        TemplateSuggestionJob.status.in_([TemplateSuggestionStatus.queued, TemplateSuggestionStatus.processing]),
    ).with_for_update()).all():
        if suggestion.id in protected_suggestions:
            continue
        suggestion.status = TemplateSuggestionStatus.failed
        suggestion.error_code = "team_transfer_cancelled"
        suggestion.completed_at = now
        suggestion_ids.append(suggestion.id)
    # Cancel reserved quota attempts. Submitted attempts remain untouched and
    # continue through their existing settlement/recovery path.
    for attempt in db.scalars(select(ProviderAttempt).where(
        ProviderAttempt.owner_user_id == owner_user_id,
        ProviderAttempt.status == AttemptStatus.reserved,
    ).with_for_update()).all():
        attempt.status = AttemptStatus.cancelled
        attempt.outcome = AttemptOutcome.cancelled
        attempt.cancelled_at = now
    # Reuse quota lifecycle terminalizers so a validated generated-document
    # checkpoint, split survivors, and source/root state reconcile consistently.
    from app.services.quota_lifecycle import _fail_document, _fail_ingestion_job, _fail_split_execution
    for document_id in doc_ids:
        _fail_document(db, document_id, "team_transfer_cancelled", now)
    for job_id in job_ids:
        _fail_ingestion_job(db, job_id, "team_transfer_cancelled", now)
    for execution_id in execution_ids:
        _fail_split_execution(db, execution_id, "team_transfer_cancelled", now)
    cancel_pending_dispatches_for_sources(
        db,
        generated_document_ids=doc_ids,
        ingestion_job_ids=job_ids,
        template_suggestion_job_ids=suggestion_ids,
        consultation_split_execution_ids=execution_ids,
        now=now,
    )
    db.flush()


def process_team_transfers(db: Session, *, batch_size: int = 50, now: datetime | None = None) -> int:
    now = _now(now)
    if batch_size <= 0:
        return 0
    ids = db.scalars(select(TeamTransferRequest.id).where(
        TeamTransferRequest.status == "waiting",
        TeamTransferRequest.force.is_(True),
    ).order_by(TeamTransferRequest.updated_at, TeamTransferRequest.created_at, TeamTransferRequest.id).limit(batch_size)).all()
    completed = 0
    for transfer_id in ids:
        try:
            candidate = db.get(TeamTransferRequest, transfer_id)
            if candidate is None:
                continue
            team_ids = sorted({team_id for team_id in (candidate.source_team_id, candidate.destination_team_id) if team_id is not None})
            teams_by_id = {
                team.id: team
                for team in db.scalars(select(Team).where(Team.id.in_(team_ids)).order_by(Team.id).with_for_update()).all()
            }
            owner = _lock_owner(db, candidate.owner_user_id)
            row = db.scalar(select(TeamTransferRequest).where(
                TeamTransferRequest.id == transfer_id,
                TeamTransferRequest.status == "waiting",
            ).with_for_update())
            if row is None:
                db.rollback()
                continue
            if row.approval_description_encrypted is None and _has_unexpired_roots(db, owner.id, now):
                row.status = "failed"
                row.blocker_code = None
                row.updated_at = now
                db.commit()
                continue
            _cancel_unsubmitted_owner_work(db, owner.id, now)
            blocker = _blocker(db, owner.id, now)
            if blocker in {"open_split_review", "split_intent_pending", "failed_capture_work"}:
                # Submitted work can leave a review or capture recovery after
                # a force request begins. Release the fence for owner action.
                row.status = "failed"
                row.blocker_code = blocker
                _bump_updated_at(row, now)
                db.commit()
                continue
            if blocker is not None:
                row.blocker_code = blocker
                _bump_updated_at(row, now)
                db.commit()
                continue
            destination = teams_by_id.get(row.destination_team_id)
            if destination is None or destination.status is not TeamStatus.active or owner.team_id != row.source_team_id:
                row.status = "failed"
                row.blocker_code = None
                row.updated_at = now
                db.commit()
                continue
            _complete_transfer(db, row, owner, destination, now)
            add_security_event(
                db,
                action="clinician_team_transferred",
                target=owner,
                team_id=row.source_team_id,
                details={
                    "category": "account",
                    "outcome": row.status,
                    "transfer_id": str(row.id),
                    "source_team_id": str(row.source_team_id),
                    "destination_team_id": str(row.destination_team_id),
                    "destination_role": row.destination_role,
                    "force": True,
                },
            )
            db.commit()
            completed += row.status == "completed"
            if row.status == "completed":
                _send_transfer_email(
                    db, owner_user_id=owner.id, destination_name=row.new_team_name,
                    destination_role=row.destination_role,
                )
        except Exception:
            db.rollback()
            # A single malformed/stale row must not starve other transfers.
            # Rotate it to the end of the retry order using metadata only.
            logger.warning("team_transfer_row_retry", extra={"event": "team_transfer_row_retry"})
            try:
                retry_row = db.get(TeamTransferRequest, transfer_id)
                if retry_row is not None and retry_row.status == "waiting":
                    _bump_updated_at(retry_row, now)
                    db.commit()
            except Exception:
                db.rollback()
                raise
    return int(completed)


def _safe_status(row: TeamTransferRequest) -> dict[str, Any]:
    return {
        "transfer_id": row.id,
        "status": row.status,
        "blocker_code": row.blocker_code,
        "force": row.force,
        "source_team_id": row.source_team_id,
        "destination_team_id": row.destination_team_id,
        "destination_team_name": row.new_team_name,
        "completed_at": row.completed_at,
    }


def get_team_transfer_status(db: Session, *, transfer_id: UUID, owner_user_id: UUID) -> dict[str, Any] | None:
    row = db.scalar(select(TeamTransferRequest).where(
        TeamTransferRequest.id == transfer_id,
        TeamTransferRequest.owner_user_id == owner_user_id,
    ))
    return _safe_status(row) if row else None


def get_team_transfer_for_owner_status(db: Session, *, owner_user_id: UUID) -> dict[str, Any] | None:
    row = db.scalar(select(TeamTransferRequest).where(
        TeamTransferRequest.owner_user_id == owner_user_id,
    ).order_by(TeamTransferRequest.created_at.desc(), TeamTransferRequest.id.desc()).limit(1))
    return _safe_status(row) if row else None


def consume_team_transfer_notice(db: Session, *, owner_user_id: UUID) -> dict[str, str] | None:
    candidate = db.scalar(select(TeamTransferRequest.id).where(
        TeamTransferRequest.owner_user_id == owner_user_id,
        TeamTransferRequest.status == "completed",
        TeamTransferRequest.notice_seen_at.is_(None),
    ).limit(1))
    if candidate is None:
        return None
    owner = _lock_owner(db, owner_user_id)
    rows = db.scalars(select(TeamTransferRequest).where(
        TeamTransferRequest.owner_user_id == owner.id,
        TeamTransferRequest.status == "completed",
        TeamTransferRequest.notice_seen_at.is_(None),
    ).order_by(TeamTransferRequest.completed_at.desc(), TeamTransferRequest.id.desc()).with_for_update()).all()
    if not rows:
        return None
    row = rows[0]
    for unseen in rows:
        unseen.notice_seen_at = utcnow()
        db.add(unseen)
    db.commit()
    return {
        "old_team_name": row.old_team_name,
        "new_team_name": row.new_team_name,
        "new_role": row.destination_role,
        "completed_at": row.completed_at.isoformat() if row.completed_at else "",
    }
