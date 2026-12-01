from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import (
    AttemptKind, AttemptStatus, ProviderAttempt, QuotaResource,
    TaskDispatchKind, TaskDispatchState, TeamRole, Transcript, TranscriptIngestionJob,
    TranscriptIngestionJobKind, TranscriptIngestionJobStatus,
    TranscriptIngestionMode, TranscriptStatus, utcnow,
)
from app.services.admin import delete_team
from app.services.quotas import (
    mark_provider_attempt_submitted, reserve_provider_attempt,
    settle_provider_attempt_audio, settle_provider_attempt_tokens,
)
from app.services.team_transfer import process_team_transfers, request_team_transfer
from app.services.task_outbox import add_pending_task_dispatch
from app.schemas.transcripts import TranscriptStart
from app.services.transcripts import start_transcript


def _root(db, owner, team, *, expires_at=None):
    root = Transcript(
        owner_user_id=owner.id,
        team_id=team.id,
        title="Synthetic transfer test",
        ingestion_mode=TranscriptIngestionMode.whole_file,
        status=TranscriptStatus.transcribing,
        retention_days_applied=30,
        retention_expires_at=expires_at or utcnow() + timedelta(days=30),
    )
    db.add(root)
    db.flush()
    return root


def test_force_transfer_cancels_unsubmitted_and_recovers_after_submitted_settlement(
    db_session, make_team, make_user, monkeypatch,
):
    monkeypatch.setattr("app.services.team_transfer._send_transfer_email", lambda *args, **kwargs: None)
    source = make_team(name="Force source")
    destination = make_team(name="Force destination")
    admin = make_user(email="force-transfer-admin@example.com", is_system_admin=True)
    owner = make_user(email="force-transfer-owner@example.com", team=source)
    queued_root = _root(db_session, owner, source)
    submitted_root = _root(db_session, owner, source)
    queued_job = TranscriptIngestionJob(
        transcript_id=queued_root.id,
        owner_user_id=owner.id,
        team_id=source.id,
        job_kind=TranscriptIngestionJobKind.audio_file,
        source_filename="queued.wav",
        status=TranscriptIngestionJobStatus.queued,
    )
    submitted_job = TranscriptIngestionJob(
        transcript_id=submitted_root.id,
        owner_user_id=owner.id,
        team_id=source.id,
        job_kind=TranscriptIngestionJobKind.audio_file,
        source_filename="submitted.wav",
        status=TranscriptIngestionJobStatus.processing,
    )
    db_session.add_all((queued_job, submitted_job))
    db_session.flush()
    attempt = reserve_provider_attempt(
        db_session,
        team_id=source.id,
        owner_user_id=owner.id,
        resource=QuotaResource.audio_seconds,
        attempt_kind=AttemptKind.stt_conversation,
        correlation_id=uuid4(),
        attempt_number=1,
        reserved_units=3,
        authorized_at=utcnow(),
        reservation_valid_until=utcnow() + timedelta(minutes=2),
        transcript_id=submitted_root.id,
        transcript_ingestion_job_id=submitted_job.id,
        measured_audio_seconds=2.1,
    )
    mark_provider_attempt_submitted(
        db_session,
        attempt_id=attempt.id,
        now=utcnow(),
        deadline_at=utcnow() + timedelta(minutes=5),
    )
    queued_dispatch = add_pending_task_dispatch(
        db_session, dispatch_kind=TaskDispatchKind.ingestion, source_id=queued_job.id,
    )
    db_session.commit()

    transfer = request_team_transfer(
        db_session,
        admin,
        owner_user_id=owner.id,
        expected_source_team_id=source.id,
        destination_team_id=destination.id,
        destination_role=TeamRole.user.value,
        force=True,
        approval_description="Approved in the synthetic practice transfer record",
    )

    db_session.refresh(queued_job)
    db_session.refresh(submitted_job)
    db_session.refresh(attempt)
    db_session.refresh(queued_dispatch)
    assert transfer.status == "waiting"
    assert queued_job.status is TranscriptIngestionJobStatus.failed
    assert queued_job.error_code == "team_transfer_cancelled"
    assert queued_dispatch.state is TaskDispatchState.cancelled
    assert submitted_job.status is TranscriptIngestionJobStatus.processing
    assert attempt.status is AttemptStatus.submitted
    with pytest.raises(AppError, match="Account transfer is waiting"):
        start_transcript(db_session, owner, TranscriptStart())
    db_session.rollback()

    settle_provider_attempt_audio(db_session, attempt_id=attempt.id, measured_audio_seconds=2.1)
    db_session.commit()
    assert process_team_transfers(db_session) == 0
    db_session.refresh(submitted_job)
    assert submitted_job.status is TranscriptIngestionJobStatus.processing
    submitted_job.status = TranscriptIngestionJobStatus.completed
    submitted_job.completed_at = utcnow()
    db_session.commit()
    assert process_team_transfers(db_session) == 1
    db_session.refresh(transfer)
    db_session.refresh(owner)
    db_session.refresh(submitted_job)
    db_session.refresh(attempt)
    assert transfer.status == "completed"
    assert owner.team_id == destination.id
    assert submitted_job.status is TranscriptIngestionJobStatus.completed
    assert attempt.status is AttemptStatus.settled


def test_old_team_deletion_preserves_transferred_owner_current_quota_after_roots_are_gone(
    db_session, make_team, make_user,
):
    source = make_team(name="Quota history source")
    destination = make_team(name="Quota history destination")
    admin = make_user(email="quota-history-admin@example.com", is_system_admin=True)
    owner = make_user(email="quota-history-owner@example.com", team=source)
    now = utcnow()
    attempt = reserve_provider_attempt(
        db_session,
        team_id=source.id,
        owner_user_id=owner.id,
        resource=QuotaResource.tokens,
        attempt_kind=AttemptKind.llm_generation,
        correlation_id=uuid4(),
        attempt_number=1,
        reserved_units=10,
        authorized_at=now - timedelta(seconds=2),
        reservation_valid_until=now + timedelta(minutes=1),
    )
    mark_provider_attempt_submitted(
        db_session, attempt_id=attempt.id, now=now, deadline_at=now + timedelta(minutes=2),
    )
    settle_provider_attempt_tokens(db_session, attempt_id=attempt.id, reported_total_tokens=7, now=now)
    db_session.commit()
    request_team_transfer(
        db_session,
        admin,
        owner_user_id=owner.id,
        expected_source_team_id=source.id,
        destination_team_id=destination.id,
        destination_role=TeamRole.user.value,
    )
    assert db_session.scalar(select(Transcript.id).where(Transcript.owner_user_id == owner.id)) is None

    with pytest.raises(AppError) as error:
        delete_team(db_session, admin, team_id=source.id)

    assert error.value.details["reason_code"] == "team_transfer_quota_dependency"
    assert db_session.get(ProviderAttempt, attempt.id) is not None


def test_move_back_allows_ordinary_deletion_of_empty_former_destination(
    db_session, make_team, make_user, monkeypatch,
):
    monkeypatch.setattr("app.services.team_transfer._send_transfer_email", lambda *args, **kwargs: None)
    first = make_team(name="Move back first")
    second = make_team(name="Move back second")
    admin = make_user(email="move-back-admin@example.com", is_system_admin=True)
    owner = make_user(email="move-back-owner@example.com", team=first)

    request_team_transfer(
        db_session, admin, owner_user_id=owner.id,
        expected_source_team_id=first.id, destination_team_id=second.id,
        destination_role=TeamRole.user.value,
    )
    request_team_transfer(
        db_session, admin, owner_user_id=owner.id,
        expected_source_team_id=second.id, destination_team_id=first.id,
        destination_role=TeamRole.user.value,
    )
    db_session.refresh(owner)
    assert owner.team_id == first.id

    delete_team(db_session, admin, team_id=second.id)

    assert db_session.get(type(second), second.id) is None
