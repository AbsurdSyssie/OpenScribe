from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import runpy
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import CaptureActivityLease, TeamTransferRequest, Transcript, TranscriptIngestionMode
from app.models_mdt import MDTMeeting
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.mdt_control import (
    acquire_host_controller,
    assert_mdt_capture_acceptance,
    close_mdt_meeting,
    enforce_mdt_room_liveness,
    finish_mdt_discussion,
    heartbeat_host_controller,
    transition_capture,
    resume_mdt_discussion,
)
from app.services.mdt_rooms import create_mdt_meeting
from app.services.transcripts import _create_transcript_row
from app.services.mdt_timeline import select_mdt_patient


def _room(db_session, owner):
    result = create_mdt_meeting(db_session, owner, name="Synthetic MDT", meeting_date=date(2026, 12, 11))
    return result["transcript_id"], result["meeting_id"]


def _open_for_capture(db_session, owner, transcript_id, meeting_id, now):
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    opened, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner,
        room={"transcript_id": transcript_id, "meeting_id": meeting_id}, now=now,
    )
    return opened


def test_mdt_control_migration_is_head_relative_and_content_free():
    migration = runpy.run_path(str(Path(__file__).parents[1] / "alembic/versions/mdt20261211c_add_mdt_host_control_state.py"))
    assert migration["revision"] == "mdt20261211c"
    assert migration["down_revision"] == "mdt20261211b"
    assert MDTControlState.__table__.c.host_disconnected_at.type.timezone is True
    assert "token" not in MDTControlState.__table__.columns
    assert "payload" not in MDTControlState.__table__.columns


def test_controller_reconnect_fences_old_epoch_and_capture_starts_explicitly(db_session, make_user):
    owner = make_user(email=f"mdt-control-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    first = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    assert first["capture_state"] == "idle"
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=first["controller_epoch"], action="start", now=start + timedelta(seconds=1))
    assert started["capture_state"] == "recording"
    assert db_session.scalar(select(MDTControlState.recording_started_at).where(
        MDTControlState.meeting_id == meeting_id,
    )) == start + timedelta(seconds=1)

    second = acquire_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                     now=start + timedelta(seconds=2), takeover=True)
    assert second["controller_epoch"] == first["controller_epoch"] + 1
    assert second["capture_state"] == "paused"
    with pytest.raises(AppError) as stale:
        heartbeat_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                  controller_epoch=first["controller_epoch"], now=start + timedelta(seconds=3))
    assert stale.value.code == "mdt_host_controller_stale"


def test_finish_persists_current_patient_intent_once_and_creates_final_null_boundary(db_session, make_user):
    owner = make_user(email=f"mdt-finish-intent-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    patient_id = db_session.scalar(select(MDTSelectionTimeline.selected_patient_id).where(
        MDTSelectionTimeline.meeting_id == meeting_id,
    ))

    finish_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=start + timedelta(seconds=1),
    )
    timeline = db_session.get(MDTSelectionTimeline, meeting_id)
    intents = list(db_session.scalars(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting_id,
    )))
    assert timeline.selected_patient_id is None
    assert len(intents) == 1
    assert intents[0].patient_id == patient_id
    assert intents[0].state == "pending"

    finish_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=start + timedelta(seconds=2),
    )
    assert len(list(db_session.scalars(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting_id,
    )))) == 1


def test_terminal_stop_cannot_reenter_review_and_first_resume_needs_selection(db_session, make_user):
    owner = make_user(email=f"mdt-finish-guards-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        action="start", now=start + timedelta(seconds=1),
    )
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        action="stop", now=start + timedelta(seconds=2),
    )
    with pytest.raises(AppError) as stopped:
        finish_mdt_discussion(
            db_session, actor_user_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
            now=start + timedelta(seconds=3),
        )
    assert stopped.value.code == "mdt_capture_terminal"

    # A fresh idle room can enter review, but cannot leave it for a first
    # discussion until the owner explicitly selects a patient.
    other_transcript, other_meeting = _room(db_session, owner)
    other = _open_for_capture(db_session, owner, other_transcript, other_meeting, start + timedelta(minutes=1))
    timeline = db_session.get(MDTSelectionTimeline, other_meeting)
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=other_transcript,
        meeting_id=other_meeting, controller_epoch=other["controller_epoch"],
        selected_patient_id=None, expected_revision=timeline.revision,
        now=start + timedelta(minutes=1, seconds=1),
    )
    finish_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=other_transcript,
        meeting_id=other_meeting, controller_epoch=other["controller_epoch"],
        now=start + timedelta(minutes=1, seconds=2),
    )
    with pytest.raises(AppError) as missing_selection:
        resume_mdt_discussion(
            db_session, actor_user_id=owner.id, transcript_id=other_transcript,
            meeting_id=other_meeting, controller_epoch=other["controller_epoch"],
            now=start + timedelta(minutes=1, seconds=3),
        )
    assert missing_selection.value.code == "mdt_patient_selection_required"


def test_phase_clock_regression_is_rejected_and_heartbeat_preserves_newer_baseline(db_session, make_user):
    owner = make_user(email=f"mdt-phase-clock-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        action="start", now=start + timedelta(seconds=1),
    )
    heartbeat_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=start + timedelta(seconds=5),
    )
    with pytest.raises(AppError) as regression:
        transition_capture(
            db_session, actor_user_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
            action="pause", now=start + timedelta(seconds=4),
        )
    assert regression.value.code == "mdt_clock_regression"
    preserved = heartbeat_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=start + timedelta(seconds=4),
    )
    assert preserved["host_last_seen_at"] == start + timedelta(seconds=5)
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == meeting_id))
    assert state.recording_started_at == start + timedelta(seconds=1)
    assert state.updated_at == start + timedelta(seconds=5)
    replacement = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=start + timedelta(seconds=4), takeover=True,
    )
    assert replacement["controller_epoch"] == control["controller_epoch"] + 1
    assert replacement["capture_state"] == "paused"
    assert replacement["host_last_seen_at"] == start + timedelta(seconds=5)


def test_lease_expiry_pauses_capture_and_late_heartbeat_cannot_revive_it(db_session, make_user):
    owner = make_user(email=f"mdt-lease-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="start", now=start + timedelta(seconds=1))
    lease_expiry = started["host_lease_expires_at"]
    with pytest.raises(AppError) as late:
        heartbeat_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                  controller_epoch=control["controller_epoch"], now=lease_expiry + timedelta(seconds=2))
    assert late.value.code == "mdt_host_controller_stale"
    db_session.expire_all()
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == meeting_id))
    assert state.capture_state == "paused"
    assert state.host_lease_expires_at is None
    assert state.host_disconnected_at == lease_expiry


def test_abandoned_room_closes_after_disconnected_lease_and_never_reopens(db_session, make_user):
    owner = make_user(email=f"mdt-abandoned-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(timezone.utc) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, start)
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="start", now=start + timedelta(seconds=1))
    lease_expiry = started["host_lease_expires_at"]
    abandoned_at = lease_expiry + timedelta(minutes=30)
    with pytest.raises(AppError):
        heartbeat_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                  controller_epoch=control["controller_epoch"], now=abandoned_at)
    db_session.expire_all()
    meeting = db_session.get(MDTMeeting, meeting_id)
    assert meeting.status == "closed"
    assert meeting.closed_at == abandoned_at
    closed = close_mdt_meeting(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                               now=abandoned_at + timedelta(seconds=1))
    assert closed["room_status"] == "closed"
    original_closed_at = closed["closed_at"]
    repeated = enforce_mdt_room_liveness(db_session, transcript_id=transcript_id, meeting_id=meeting_id,
                                        now=abandoned_at + timedelta(minutes=1))
    epoch_before_repeat = db_session.scalar(select(MDTControlState.controller_epoch).where(
        MDTControlState.meeting_id == meeting_id,
    ))
    db_session.commit()
    assert repeated["closed_at"] == original_closed_at
    assert db_session.get(MDTMeeting, meeting_id).closed_at == original_closed_at
    assert db_session.scalar(select(MDTControlState.controller_epoch).where(
        MDTControlState.meeting_id == meeting_id,
    )) == epoch_before_repeat
    with pytest.raises(AppError):
        acquire_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                now=abandoned_at + timedelta(minutes=2))


def test_explicit_close_is_idempotent_and_fences_controller(db_session, make_user):
    owner = make_user(email=f"mdt-close-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, now)
    replacement = acquire_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id,
                                         meeting_id=meeting_id, now=now + timedelta(seconds=1), takeover=True)
    with pytest.raises(AppError) as stale_close:
        close_mdt_meeting(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                          controller_epoch=control["controller_epoch"], now=now + timedelta(seconds=2))
    assert stale_close.value.code == "mdt_host_controller_stale"
    first = close_mdt_meeting(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                              controller_epoch=replacement["controller_epoch"], now=now + timedelta(seconds=3))
    closed_epoch = db_session.scalar(select(MDTControlState.controller_epoch).where(
        MDTControlState.meeting_id == meeting_id,
    ))
    second = close_mdt_meeting(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                               now=now + timedelta(seconds=4))
    assert first["room_status"] == second["room_status"] == "closed"
    assert first["closed_at"] == now + timedelta(seconds=3)
    assert second["closed_at"] == first["closed_at"]
    assert db_session.scalar(select(MDTControlState.controller_epoch).where(
        MDTControlState.meeting_id == meeting_id,
    )) == closed_epoch
    with pytest.raises(AppError):
        transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                           controller_epoch=control["controller_epoch"], action="start", now=now + timedelta(seconds=3))


def test_capture_acceptance_requires_live_owner_epoch_and_recording_state(db_session, make_user):
    owner = make_user(email=f"mdt-accept-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, now)
    with pytest.raises(AppError):
        assert_mdt_capture_acceptance(db_session, transcript_id=transcript_id, meeting_id=meeting_id,
                                      capture_epoch=control["capture_epoch"], now=now + timedelta(seconds=1))
    assert db_session.in_transaction()
    db_session.rollback()
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="start", now=now + timedelta(seconds=1))
    accepted = assert_mdt_capture_acceptance(db_session, transcript_id=transcript_id, meeting_id=meeting_id,
                                              capture_epoch=started["capture_epoch"], now=now + timedelta(seconds=2))
    assert accepted["capture_state"] == "recording"
    assert "controller_epoch" not in accepted
    transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                       controller_epoch=control["controller_epoch"], action="pause", now=now + timedelta(seconds=3))
    resumed = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="resume", now=now + timedelta(seconds=4))
    assert resumed["capture_epoch"] == started["capture_epoch"] + 1
    with pytest.raises(AppError):
        assert_mdt_capture_acceptance(db_session, transcript_id=transcript_id, meeting_id=meeting_id,
                                      capture_epoch=started["capture_epoch"], now=now + timedelta(seconds=5))


def test_only_one_mdt_room_can_capture_for_owner_and_stopped_room_releases_guard(db_session, make_user):
    owner = make_user(email=f"mdt-exclusive-{uuid4()}@example.com")
    first_transcript, first_meeting = _room(db_session, owner)
    second_transcript, second_meeting = _room(db_session, owner)
    now = datetime.now(timezone.utc)
    first_control = _open_for_capture(db_session, owner, first_transcript, first_meeting, now)
    second_control = _open_for_capture(db_session, owner, second_transcript, second_meeting, now)
    transition_capture(db_session, actor_user_id=owner.id, transcript_id=first_transcript, meeting_id=first_meeting,
                       controller_epoch=first_control["controller_epoch"], action="start", now=now + timedelta(seconds=1))
    with pytest.raises(AppError) as active:
        transition_capture(db_session, actor_user_id=owner.id, transcript_id=second_transcript, meeting_id=second_meeting,
                           controller_epoch=second_control["controller_epoch"], action="start", now=now + timedelta(seconds=2))
    assert active.value.code == "active_capture"
    transition_capture(db_session, actor_user_id=owner.id, transcript_id=first_transcript, meeting_id=first_meeting,
                       controller_epoch=first_control["controller_epoch"], action="stop", now=now + timedelta(seconds=3))
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=second_transcript, meeting_id=second_meeting,
                                 controller_epoch=second_control["controller_epoch"], action="start", now=now + timedelta(seconds=4))
    assert started["capture_state"] == "recording"


def test_ordinary_capture_lease_blocks_mdt_start_but_expired_lease_does_not(db_session, make_user):
    owner = make_user(email=f"mdt-vs-ordinary-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    ordinary = _create_transcript_row(
        db_session, owner=owner, title="Synthetic consultation", current_draft_text_encrypted=None,
        structured_context_json=None, ingestion_mode=TranscriptIngestionMode.whole_file,
    )
    now = datetime.now(timezone.utc)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, now)
    lease = CaptureActivityLease(
        id=uuid4(), owner_user_id=owner.id, transcript_id=ordinary.id, source="web_audio",
        lease_expires_at=now + timedelta(seconds=30), created_at=now, updated_at=now,
    )
    db_session.add(lease)
    db_session.commit()
    with pytest.raises(AppError) as active:
        transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                           controller_epoch=control["controller_epoch"], action="start", now=now + timedelta(seconds=1))
    assert active.value.code == "active_capture"
    lease = db_session.get(CaptureActivityLease, lease.id)
    lease.lease_expires_at = now - timedelta(seconds=1)
    db_session.commit()
    started = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="start", now=now + timedelta(seconds=2))
    assert started["capture_state"] == "recording"


def test_pending_transfer_blocks_new_recording_but_allows_stop_and_close(db_session, make_user):
    owner = make_user(email=f"mdt-transfer-control-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    now = datetime.now(timezone.utc)
    control = _open_for_capture(db_session, owner, transcript_id, meeting_id, now)
    transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                       controller_epoch=control["controller_epoch"], action="start", now=now + timedelta(seconds=1))
    transfer = TeamTransferRequest(
        id=uuid4(), owner_user_id=owner.id, destination_role="user", force=True, status="waiting",
        old_team_name="Synthetic source", new_team_name="Synthetic destination",
        source_team_id=owner.team_id, destination_team_id=owner.team_id,
        created_at=now, updated_at=now,
    )
    db_session.add(transfer)
    db_session.commit()
    paused = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                controller_epoch=control["controller_epoch"], action="pause", now=now + timedelta(seconds=2))
    assert paused["capture_state"] == "paused"
    with pytest.raises(AppError):
        transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                           controller_epoch=control["controller_epoch"], action="resume", now=now + timedelta(seconds=3))
    stopped = transition_capture(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                                 controller_epoch=control["controller_epoch"], action="stop", now=now + timedelta(seconds=4))
    assert stopped["capture_state"] == "stopped"
    closed = close_mdt_meeting(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                               controller_epoch=control["controller_epoch"], now=now + timedelta(seconds=5))
    assert closed["room_status"] == "closed"


def test_control_rejects_other_owner(db_session, make_user):
    owner = make_user(email=f"mdt-owner-{uuid4()}@example.com")
    other = make_user(email=f"mdt-other-{uuid4()}@example.com", team=owner.team)
    admin = make_user(email=f"mdt-admin-{uuid4()}@example.com", is_system_admin=True)
    transcript_id, meeting_id = _room(db_session, owner)
    for actor in (other, admin):
        with pytest.raises(AppError):
            acquire_host_controller(db_session, actor_user_id=actor.id, transcript_id=transcript_id, meeting_id=meeting_id)


def test_wrong_meeting_scope_and_expired_root_fail_before_control_state_creation(db_session, make_user):
    owner = make_user(email=f"mdt-scope-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    other_transcript, other_meeting = _room(db_session, owner)
    with pytest.raises(AppError):
        acquire_host_controller(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=other_meeting)
    db_session.expire_all()
    assert db_session.scalar(select(MDTControlState.id).where(MDTControlState.meeting_id == meeting_id)) is None
    root = db_session.get(Transcript, other_transcript)
    root.retention_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(AppError):
        acquire_host_controller(db_session, actor_user_id=owner.id, transcript_id=other_transcript,
                                meeting_id=other_meeting)
    db_session.expire_all()
    assert db_session.scalar(select(MDTControlState.id).where(MDTControlState.meeting_id == other_meeting)) is None
