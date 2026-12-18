from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import Transcript
from app.models_mdt import MDTMeeting
from app.models_mdt_control import MDTControlState
from app.services.mdt_control import (
    acquire_host_controller, finish_mdt_discussion, open_mdt_meeting,
    restore_mdt_guests, resume_mdt_discussion, transition_capture,
)
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_timeline import select_mdt_patient


def _create(db, owner, *, preparing: bool = False):
    result = create_mdt_meeting(
        db, owner, name="Synthetic MDT", meeting_date=date(2026, 12, 17),
        is_new_room=preparing,
    )
    return result["transcript_id"], result["meeting_id"]


def test_first_explicit_open_resets_retention_once(db_session, make_user):
    owner = make_user(email=f"mdt-open-once-{uuid4()}@example.com")
    transcript_id, meeting_id = _create(db_session, owner, preparing=True)
    root = db_session.get(Transcript, transcript_id)
    initial_expiry = root.retention_expires_at
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=2)

    opened = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now,
    )
    db_session.refresh(root)
    assert opened["phase"] == "open"
    assert opened["controller_epoch"] == 1
    assert root.retention_days_applied == owner.team.default_retention_days
    assert root.retention_expires_at >= initial_expiry
    first_deadline = root.retention_expires_at

    # The first lease has elapsed. Reacquisition is explicit, but cannot reset
    # an already-opened room's retention a second time.
    reopened = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now + timedelta(seconds=50),
    )
    db_session.refresh(root)
    assert reopened["opened_at"] == now
    assert root.retention_expires_at == first_deadline
    assert db_session.get(MDTMeeting, meeting_id).is_new_room is False


def test_expired_preparation_cannot_be_opened_or_resurrected(db_session, make_user):
    owner = make_user(email=f"mdt-open-expired-{uuid4()}@example.com")
    transcript_id, meeting_id = _create(db_session, owner, preparing=True)
    root = db_session.get(Transcript, transcript_id)
    expired_at = datetime.now(timezone.utc) - timedelta(seconds=2)
    root.retention_expires_at = expired_at
    db_session.commit()

    with pytest.raises(AppError) as rejected:
        open_mdt_meeting(
            db_session, actor_user_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting_id, now=expired_at + timedelta(seconds=1),
        )
    assert rejected.value.code == "not_found"
    db_session.refresh(root)
    assert root.retention_expires_at == expired_at
    assert db_session.get(MDTMeeting, meeting_id).is_new_room is True


def test_finish_enters_resumable_review_and_capture_needs_explicit_resume(db_session, make_user):
    owner = make_user(email=f"mdt-review-resume-{uuid4()}@example.com")
    transcript_id, meeting_id = _create(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=3)
    control = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now,
    )
    patient = add_mdt_patient(db_session, owner, transcript_id=transcript_id,
                              patient_name="Synthetic first patient")
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        selected_patient_id=patient["id"], expected_revision=0,
        now=now + timedelta(milliseconds=500),
    )
    db_session.commit()
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    review = finish_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=now + timedelta(seconds=2),
    )
    assert review["phase"] == "review"
    assert review["capture_state"] == "paused"
    assert review["capture_epoch"] == started["capture_epoch"]

    resumed_discussion = resume_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        now=now + timedelta(seconds=3),
    )
    assert resumed_discussion["phase"] == "paused"
    assert resumed_discussion["capture_state"] == "paused"
    assert resumed_discussion["capture_epoch"] == started["capture_epoch"]
    resumed_capture = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=control["controller_epoch"],
        action="resume", now=now + timedelta(seconds=4),
    )
    assert resumed_capture["capture_state"] == "recording"


def test_host_reconnect_keeps_guests_suspended_until_explicit_restore(db_session, make_user):
    owner = make_user(email=f"mdt-guest-suspend-{uuid4()}@example.com")
    transcript_id, meeting_id = _create(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=3)
    first = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now,
    )
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == meeting_id))
    state.host_lease_expires_at = now + timedelta(seconds=1)
    db_session.commit()

    replacement = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now + timedelta(seconds=2),
    )
    assert replacement["guests_suspended"] is True
    restored = restore_mdt_guests(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=replacement["controller_epoch"],
        now=now + timedelta(seconds=3),
    )
    assert restored["guests_suspended"] is False


def test_live_controller_acquisition_requires_explicit_takeover(db_session, make_user):
    owner = make_user(email=f"mdt-safe-takeover-{uuid4()}@example.com")
    transcript_id, meeting_id = _create(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=3)
    first = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now,
    )
    with pytest.raises(AppError) as rejected:
        acquire_host_controller(
            db_session, actor_user_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting_id, now=now + timedelta(seconds=1), takeover=False,
        )
    assert rejected.value.code == "mdt_host_controller_active"
    replacement = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, now=now + timedelta(seconds=1), takeover=True,
    )
    assert replacement["controller_epoch"] == first["controller_epoch"] + 1
