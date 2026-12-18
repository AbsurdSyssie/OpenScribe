from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import runpy
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import Transcript
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import (
    read_mdt_selection,
    resolve_mdt_capture_interval,
    select_mdt_patient,
    undo_mdt_patient_switch,
)
from app.services.mdt_assignment_ranges import AssignmentStatus

UTC = timezone.utc


def _room(db, owner):
    room = create_mdt_meeting(db, owner, name="Synthetic timeline", meeting_date=date(2026, 12, 11))
    return room["transcript_id"], room["meeting_id"]


def _patient(db, owner, transcript_id, name):
    return add_mdt_patient(db, owner, transcript_id=transcript_id, patient_name=name)["id"]


def _controller(db, owner, transcript_id, meeting_id, now, *, takeover=False):
    return acquire_host_controller(
        db, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        now=now, takeover=takeover,
    )["controller_epoch"]


def _select(db, owner, transcript_id, meeting_id, epoch, patient_id, now):
    return select_mdt_patient(
        db, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=epoch, selected_patient_id=patient_id, now=now,
    )


def test_mdt_timeline_migration_and_same_room_foreign_key_contract():
    migration = runpy.run_path(str(Path(__file__).parents[1] / "alembic/versions/mdt20261211f_add_mdt_patient_switch_timeline.py"))
    assert migration["revision"] == "mdt20261211f"
    assert migration["down_revision"] == "mdt20261211e"
    agenda = __import__("app.models_mdt", fromlist=["MDTPatientAgendaEntry"]).MDTPatientAgendaEntry
    assert any(constraint.name == "uq_mdt_patient_agenda_id_meeting" for constraint in agenda.__table__.constraints)
    assert any(constraint.name == "fk_mdt_patient_switch_events_patient_meeting" for constraint in MDTPatientSwitchEvent.__table__.constraints)


def test_selection_before_recording_and_deliberate_none_are_persisted(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-initial-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_id = _patient(db_session, owner, transcript_id, "Synthetic patient")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)

    unknown = read_mdt_selection(db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id)
    selected = _select(db_session, owner, transcript_id, meeting_id, epoch, patient_id, start + timedelta(milliseconds=1))
    assert unknown["selection_known"] is False
    assert selected["selection_known"] is True
    assert selected["selected_patient_id"] == patient_id
    assert selected["event_order"] == 1
    assert selected["revision"] == 1

    no_patient = _select(db_session, owner, transcript_id, meeting_id, epoch, None, start + timedelta(milliseconds=2))
    assert no_patient["selection_known"] is True
    assert no_patient["selected_patient_id"] is None
    assert no_patient["event_order"] == 2


def test_a_to_general_discussion_can_be_undone(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-general-undo-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_a = _patient(db_session, owner, transcript_id, "Synthetic A")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, start + timedelta(milliseconds=1))
    general = _select(db_session, owner, transcript_id, meeting_id, epoch, None,
                      start + timedelta(milliseconds=2))

    corrected = undo_mdt_patient_switch(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=epoch, expected_revision=general["revision"], now=start + timedelta(seconds=1),
    )

    assert corrected["selected_patient_id"] == patient_a


def test_a_to_b_to_a_history_projects_by_capture_time_and_crossings_need_review(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-aba-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_a = _patient(db_session, owner, transcript_id, "Synthetic A")
    patient_b = _patient(db_session, owner, transcript_id, "Synthetic B")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    t0 = start + timedelta(milliseconds=1)
    t1 = start + timedelta(milliseconds=11)
    t2 = start + timedelta(milliseconds=21)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, t0)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_b, t1)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, t2)

    before = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t0, end_at=t1, timing_verified=True,
    )
    middle = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t1, end_at=t2, timing_verified=True,
    )
    after = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t2, end_at=t2 + timedelta(milliseconds=10), timing_verified=True,
    )
    crossing = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t0 + timedelta(milliseconds=9), end_at=t1 + timedelta(milliseconds=1), timing_verified=True,
    )
    wide = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t0 + timedelta(milliseconds=1), end_at=t2 + timedelta(milliseconds=1), timing_verified=True,
    )

    assert (before.status, before.patient_id) == (AssignmentStatus.provisional, patient_a)
    assert (middle.status, middle.patient_id) == (AssignmentStatus.provisional, patient_b)
    assert (after.status, after.patient_id) == (AssignmentStatus.provisional, patient_a)
    assert crossing.reason == "crosses_switch"
    assert wide.reason == "crosses_switch"


def test_missing_middle_a_to_b_to_a_event_fails_closed_instead_of_projecting_a(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-gap-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_a = _patient(db_session, owner, transcript_id, "Synthetic A")
    patient_b = _patient(db_session, owner, transcript_id, "Synthetic B")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    t0 = start + timedelta(milliseconds=1)
    t1 = start + timedelta(milliseconds=11)
    t2 = start + timedelta(milliseconds=21)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, t0)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_b, t1)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, t2)
    middle = db_session.scalar(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
        MDTPatientSwitchEvent.event_order == 2,
    ))
    db_session.delete(middle)
    db_session.commit()

    resolved = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=t2 + timedelta(milliseconds=1), end_at=t2 + timedelta(milliseconds=10), timing_verified=True,
    )
    assert resolved.status == AssignmentStatus.needs_assignment
    assert resolved.reason == "timeline_event_gap"


def test_unknown_and_deliberate_no_patient_remain_distinct_in_projection(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-none-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    unknown = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=start, end_at=start + timedelta(milliseconds=10), timing_verified=True,
    )
    _select(db_session, owner, transcript_id, meeting_id, epoch, None, start + timedelta(milliseconds=20))
    no_patient = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=start + timedelta(milliseconds=20), end_at=start + timedelta(milliseconds=30), timing_verified=True,
    )
    assert unknown.reason == "unknown_selection"
    assert no_patient.status == AssignmentStatus.no_patient


def test_same_timestamp_switches_have_monotonic_order_and_clock_regression_fails_closed(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-clock-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_a = _patient(db_session, owner, transcript_id, "Synthetic A")
    patient_b = _patient(db_session, owner, transcript_id, "Synthetic B")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, start)
    second = _select(db_session, owner, transcript_id, meeting_id, epoch, patient_b, start)
    assert second["event_order"] == 2
    with pytest.raises(AppError) as regressed:
        _select(db_session, owner, transcript_id, meeting_id, epoch, patient_a, start - timedelta(microseconds=1))
    assert regressed.value.code == "mdt_timeline_clock_regressed"
    events = db_session.scalars(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
    ).order_by(MDTPatientSwitchEvent.event_order)).all()
    assert [(row.event_order, row.selected_patient_id) for row in events] == [(1, patient_a), (2, patient_b)]


def test_timing_precision_collision_is_needs_assignment_and_unverified_is_closed(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-precision-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    patient_id = _patient(db_session, owner, transcript_id, "Synthetic patient")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    switch = start + timedelta(milliseconds=5, microseconds=400)
    _select(db_session, owner, transcript_id, meeting_id, epoch, patient_id, switch)
    ambiguous = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=start + timedelta(milliseconds=5), end_at=start + timedelta(milliseconds=10), timing_verified=True,
    )
    unverified = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=start, end_at=start + timedelta(milliseconds=10), timing_verified=False,
    )
    assert ambiguous.reason == "timing_precision_ambiguous"
    assert unverified.reason == "timing_unverified"
    truthy_not_bool = resolve_mdt_capture_interval(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
        start_at=start, end_at=start + timedelta(milliseconds=10), timing_verified=1,
    )
    assert truthy_not_bool.reason == "timing_unverified"


def test_controller_lease_must_still_be_live_at_final_locked_selection_time(db_session, make_user, monkeypatch):
    owner = make_user(email=f"mdt-timeline-late-lock-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    base = datetime.now(UTC)
    acquired = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id, now=base,
    )
    late = acquired["host_lease_expires_at"] + timedelta(microseconds=1)
    monkeypatch.setattr("app.services.mdt_timeline._utc", lambda _value=None: late)

    with pytest.raises(AppError) as expired:
        select_mdt_patient(
            db_session, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
            controller_epoch=acquired["controller_epoch"], selected_patient_id=None,
        )
    assert expired.value.code == "mdt_host_controller_stale"
    db_session.rollback()
    assert db_session.get(MDTSelectionTimeline, meeting_id) is None
    assert db_session.scalar(select(MDTPatientSwitchEvent.id).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
    )) is None


def test_wrong_patient_room_stale_controller_and_non_owner_are_denied(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-auth-{uuid4()}@example.com")
    other = make_user(email=f"mdt-timeline-other-{uuid4()}@example.com", team=owner.team)
    transcript_id, meeting_id = _room(db_session, owner)
    other_transcript, _other_meeting = _room(db_session, owner)
    foreign_patient = _patient(db_session, owner, other_transcript, "Synthetic other room patient")
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, start)
    with pytest.raises(AppError):
        _select(db_session, owner, transcript_id, meeting_id, epoch, foreign_patient, start + timedelta(seconds=1))
    db_session.rollback()
    with pytest.raises(AppError):
        _select(db_session, other, transcript_id, meeting_id, epoch, None, start + timedelta(seconds=1))
    db_session.rollback()
    replacement = _controller(db_session, owner, transcript_id, meeting_id,
                              start + timedelta(seconds=1), takeover=True)
    with pytest.raises(AppError):
        _select(db_session, owner, transcript_id, meeting_id, epoch, None, start + timedelta(seconds=2))
    db_session.rollback()
    accepted = _select(db_session, owner, transcript_id, meeting_id, replacement, None, start + timedelta(seconds=2))
    assert accepted["selection_known"] is True


def test_expired_root_denies_switch_before_timeline_rows_are_created(db_session, make_user):
    owner = make_user(email=f"mdt-timeline-expired-{uuid4()}@example.com")
    transcript_id, meeting_id = _room(db_session, owner)
    now = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=10)
    epoch = _controller(db_session, owner, transcript_id, meeting_id, now)
    root = db_session.get(Transcript, transcript_id)
    root.retention_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(AppError):
        _select(db_session, owner, transcript_id, meeting_id, epoch, None, now + timedelta(seconds=1))
    assert db_session.get(MDTSelectionTimeline, meeting_id) is None
    assert db_session.scalar(select(MDTPatientSwitchEvent.id).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
    )) is None
