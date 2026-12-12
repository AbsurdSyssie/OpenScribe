"""Atomic MDT contribution deletion keeps revisions and audio cleanup durable."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.errors import AppError
from app.models import AttemptOutcome, Team, Transcript, TranscriptAudioCleanupJob, utcnow
from app.models_mdt_assignments import MDTResultAssignmentRevision
from app.models_mdt_deletion import (
    MDTContributionDeletion, MDTContributionErasedAudioRange,
    MDTContributionErasedRange,
)
from app.services.mdt_assignments import read_mdt_result_assignments
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_contribution_deletion import delete_mdt_contribution
from app.services.mdt_results import read_mdt_transcription_result, persist_mdt_transcription_result
from app.services.mdt_rooms import create_mdt_meeting
from app.services.quotas import settle_provider_attempt_audio
from app.services.transcripts import INGESTION_SOURCE_AUDIO_MAX_AGE
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_confirmation_retry_erases_unicode_and_queues_whole_receipt_cleanup(db_session, make_user):
    owner = make_user(email=f"mdt-delete-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="A😀BC"),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    job.source_audio_vault_ref = f"synthetic-private-audio/{uuid4()}"
    job.source_audio_expires_at = min(
        db_session.get(Transcript, room["transcript_id"]).retention_expires_at,
        utcnow() + INGESTION_SOURCE_AUDIO_MAX_AGE,
    )
    db_session.commit()
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    args = dict(
        actor_user_id=owner.id, **scope, controller_epoch=epoch, request_id=uuid4(),
        selections=[{"result_id": result.id, "expected_revision": 0, "ranges": [(1, 2)]}],
    )

    with pytest.raises(AppError) as confirmation:
        delete_mdt_contribution(db_session, **args)
    assert confirmation.value.code == "mdt_deletion_audio_confirmation_required"
    details = confirmation.value.details
    assert details["affected_audio_parts"] == [{
        "receipt_id": str(receipt.id), "source_id": str(source.id), "capture_epoch": 1,
        "sequence_no": 0, "sample_count": 16000, "sample_rate": 16000,
    }]
    assert db_session.scalar(select(MDTContributionDeletion.id).where(
        MDTContributionDeletion.request_id == args["request_id"],
    )) is None

    completed = delete_mdt_contribution(db_session, **args, confirm_wider_audio=True)
    assert completed["replayed"] is False
    assert completed["result_revisions"] == [{"result_id": result.id, "revision": 1}]
    assert completed["cleanup_pending"] is True
    db_session.commit()

    readback = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )
    assert readback["text"] == "ABC"
    assert db_session.scalar(select(MDTContributionErasedRange.start_offset).where(
        MDTContributionErasedRange.result_id == result.id,
    )) == 1
    audio_fence = db_session.scalar(select(MDTContributionErasedAudioRange).where(
        MDTContributionErasedAudioRange.receipt_id == receipt.id,
    ))
    assert (audio_fence.start_sample_offset, audio_fence.end_sample_offset) == (0, 16000)
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.like("synthetic-private-audio/%"),
    )) is not None
    assignments = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )
    assert assignments["revision"] == 1
    revisions = list(db_session.scalars(select(MDTResultAssignmentRevision).where(
        MDTResultAssignmentRevision.result_id == result.id,
    )))
    assert len(revisions) == 1
    replay = delete_mdt_contribution(db_session, **args, confirm_wider_audio=True)
    assert replay["replayed"] is True and replay["operation_id"] == completed["operation_id"]
    cleanup_job_id = db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.like("synthetic-private-audio/%"),
    ))
    db_session.execute(delete(TranscriptAudioCleanupJob).where(
        TranscriptAudioCleanupJob.id == cleanup_job_id,
    ))
    db_session.commit()
    assert delete_mdt_contribution(
        db_session, **args, confirm_wider_audio=True,
    )["cleanup_pending"] is False
    with pytest.raises(AppError) as conflict:
        delete_mdt_contribution(
            db_session, **{**args, "selections": [{"result_id": result.id,
                "expected_revision": 1, "ranges": [(0, 1)]}]}, confirm_wider_audio=True,
        )
    assert conflict.value.code == "mdt_deletion_request_conflict"

    final = delete_mdt_contribution(
        db_session, **{**args, "request_id": uuid4(), "selections": [{
            "result_id": result.id, "expected_revision": 1, "ranges": [(0, 3)],
        }]},
    )
    assert final["result_revisions"] == [{"result_id": result.id, "revision": 2}]
    db_session.commit()
    assert read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )["text"] == ""
    assert read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )["revision"] == 2


def test_multi_result_selection_normalization_is_stable_and_merges_adjacent_ranges():
    from app.services.mdt_contribution_deletion import _normalize_selections

    first, second = uuid4(), uuid4()
    rows = _normalize_selections([
        {"result_id": second, "expected_revision": 4, "ranges": [(5, 7)]},
        {"result_id": first, "expected_revision": 2, "ranges": [(0, 1), (1, 3)]},
    ])
    assert [row.result_id for row in rows] == sorted((first, second), key=str)
    by_id = {row.result_id: row for row in rows}
    assert by_id[first].ranges == ((0, 3),)
    assert by_id[second].ranges == ((5, 7),)


def test_wrong_owner_and_stale_controller_cannot_create_deletion_operation(db_session, make_user):
    owner = make_user(email=f"mdt-delete-owner-{uuid4()}@example.com")
    stranger = make_user(
        email=f"mdt-delete-stranger-{uuid4()}@example.com",
        team=db_session.get(Team, owner.team_id),
    )
    room = create_mdt_meeting(db_session, owner, name="Synthetic deletion auth", meeting_date=date.today())
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    base = dict(
        **scope, request_id=uuid4(), selections=[{"result_id": uuid4(),
            "expected_revision": 0, "ranges": [(0, 1)]}],
    )
    with pytest.raises(AppError):
        delete_mdt_contribution(
            db_session, actor_user_id=stranger.id, controller_epoch=epoch, **base,
        )
    with pytest.raises(AppError):
        delete_mdt_contribution(
            db_session, actor_user_id=owner.id, controller_epoch=epoch + 1,
            **{**base, "request_id": uuid4()},
        )
    assert db_session.scalar(select(MDTContributionDeletion.id).where(
        MDTContributionDeletion.meeting_id == scope["meeting_id"],
    )) is None
