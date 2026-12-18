from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_timeline import MDTPatientSwitchEvent
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_results import _selection_snapshot
from app.services.mdt_timeline import (
    read_mdt_selection, resolve_mdt_capture_interval, select_mdt_patient,
    undo_mdt_patient_switch,
)
from app.services.mdt_assignment_ranges import AssignmentStatus

UTC = timezone.utc


def _setup(db, owner):
    room = create_mdt_meeting(db, owner, name="Synthetic MDT", meeting_date=date(2026, 12, 17))
    a = add_mdt_patient(db, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A")["id"]
    b = add_mdt_patient(db, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B")["id"]
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=3)
    epoch = acquire_host_controller(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=start,
    )["controller_epoch"]
    return room, a, b, start, epoch


def _select(db, owner, room, patient_id, epoch, at, expected_revision):
    return select_mdt_patient(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], selected_patient_id=patient_id,
        controller_epoch=epoch, now=at, expected_revision=expected_revision,
    )


def test_switch_intents_cancel_on_normal_return_and_undo_reconciles_late_intervals(db_session, make_user):
    owner = make_user(email=f"mdt-auto-intent-{uuid4()}@example.com")
    room, patient_a, patient_b, start, epoch = _setup(db_session, owner)
    t0, t1, t2 = start + timedelta(milliseconds=1), start + timedelta(seconds=1), start + timedelta(seconds=2)
    _select(db_session, owner, room, patient_a, epoch, t0, 0)
    left_a = _select(db_session, owner, room, patient_b, epoch, t1, 1)
    assert left_a["departed_patient_id"] == patient_a
    assert left_a["undo_switch_revision"] == 2
    assert left_a["undo_deadline_at"] == t1 + timedelta(seconds=30)
    intent_a = db_session.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == room["meeting_id"],
        MDTGenerationIntent.patient_id == patient_a,
    ))
    assert intent_a is not None and intent_a.state == "pending"

    normal_return = _select(db_session, owner, room, patient_a, epoch, t2, 2)
    assert normal_return["selected_patient_id"] == patient_a
    db_session.refresh(intent_a)
    assert intent_a.state == "cancelled"  # Re-selecting A cancels its unclaimed intent.
    intent_b = db_session.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == room["meeting_id"],
        MDTGenerationIntent.patient_id == patient_b,
    ))
    assert intent_b is not None and intent_b.state == "pending"
    db_session.refresh(intent_a)
    assert intent_a.state == "cancelled"

    later = t2 + timedelta(seconds=1)
    left_again = _select(db_session, owner, room, patient_b, epoch, later, 3)
    assert left_again["undo_switch_revision"] == 4
    correction = undo_mdt_patient_switch(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        expected_revision=4, now=later + timedelta(seconds=1),
    )
    assert correction["selected_patient_id"] == patient_a
    events = list(db_session.scalars(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == room["meeting_id"],
    ).order_by(MDTPatientSwitchEvent.event_order)))
    assert events[-2].undone_at == later + timedelta(seconds=1)
    assert events[-1].selected_patient_id == patient_a
    intent_a_again = db_session.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == room["meeting_id"],
        MDTGenerationIntent.patient_id == patient_a,
        MDTGenerationIntent.switch_revision == 4,
    ))
    assert intent_a_again is not None and intent_a_again.state == "cancelled"
    effective_events, valid = _selection_snapshot(
        db_session, meeting_id=room["meeting_id"], selection_revision=4,
    )
    assert valid is True
    assert effective_events[3][2] == patient_a
    with pytest.raises(AppError) as undo_of_undo:
        undo_mdt_patient_switch(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch,
            expected_revision=5, now=later + timedelta(seconds=2),
        )
    assert undo_of_undo.value.code == "mdt_switch_undo_invalid"

    corrected = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], start_at=later,
        end_at=later + timedelta(milliseconds=500), timing_verified=True,
    )
    assert (corrected.status, corrected.patient_id) == (AssignmentStatus.provisional, patient_a)


def test_undo_rejects_expired_and_stale_switches(db_session, make_user):
    owner = make_user(email=f"mdt-undo-guards-{uuid4()}@example.com")
    room, patient_a, patient_b, start, epoch = _setup(db_session, owner)
    t0, t1 = start + timedelta(milliseconds=1), start + timedelta(seconds=1)
    _select(db_session, owner, room, patient_a, epoch, t0, 0)
    _select(db_session, owner, room, patient_b, epoch, t1, 1)
    with pytest.raises(AppError) as expired:
        undo_mdt_patient_switch(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch,
            expected_revision=2, now=t1 + timedelta(seconds=30, microseconds=1),
        )
    assert expired.value.code == "mdt_switch_undo_expired"

    _select(db_session, owner, room, patient_a, epoch, t1 + timedelta(seconds=31), 2)
    with pytest.raises(AppError) as stale:
        undo_mdt_patient_switch(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=epoch,
            expected_revision=2, now=t1 + timedelta(seconds=32),
        )
    assert stale.value.code == "mdt_switch_undo_stale"
    selection = read_mdt_selection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert selection["selected_patient_id"] == patient_a


def test_generation_intent_migration_is_head_relative_and_content_free():
    migration = __import__("runpy").run_path(
        str(__import__("pathlib").Path(__file__).parents[1] / "alembic/versions/mdt20261217d_generation_intents.py")
    )
    assert migration["revision"] == "mdt20261217d"
    assert migration["down_revision"] == "mdt20261217c"
    columns = {column.name for column in MDTGenerationIntent.__table__.columns}
    assert {"meeting_id", "patient_id", "switch_revision", "capture_interval_order", "due_at",
            "state", "reason", "draft_id", "blocked_job_id"} <= columns
    assert not {"transcript_text", "prompt", "provider_response", "patient_name"}.intersection(columns)
