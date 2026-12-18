from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.errors import AppError
from app.services.mdt_agenda import delete_mdt_patient, reorder_mdt_agenda, set_mdt_patient_deferred
from app.services.mdt_control import acquire_host_controller, finish_mdt_discussion, transition_capture
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting, read_mdt_agenda
from app.services.mdt_timeline import select_mdt_patient


def _room(db, owner):
    return create_mdt_meeting(db, owner, name="Synthetic MDT", meeting_date=date(2026, 12, 17))


def test_unnamed_patient_numbers_survive_reorder_and_removed_numbers_are_not_reused(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-numbers-{uuid4()}@example.com")
    room = _room(db_session, owner)
    transcript_id = room["transcript_id"]
    first = add_mdt_patient(db_session, owner, transcript_id=transcript_id)
    second = add_mdt_patient(db_session, owner, transcript_id=transcript_id)
    assert (first["patient_number"], first["position"]) == (1, 1)
    assert (second["patient_number"], second["position"]) == (2, 2)

    reordered = reorder_mdt_agenda(
        db_session, owner, transcript_id=transcript_id,
        patient_ids=[second["id"], first["id"]], expected_revision=2,
    )
    assert [(row["patient_number"], row["position"]) for row in reordered["items"]] == [(2, 1), (1, 2)]

    delete_mdt_patient(db_session, owner, transcript_id=transcript_id, patient_id=second["id"])
    third = add_mdt_patient(db_session, owner, transcript_id=transcript_id)
    assert third["patient_number"] == 3
    assert third["position"] == 3


def test_agenda_reorder_rejects_stale_or_non_exact_membership(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-stale-{uuid4()}@example.com")
    room = _room(db_session, owner)
    first = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    second = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    with pytest.raises(AppError) as stale:
        reorder_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"],
                           patient_ids=[second["id"], first["id"]], expected_revision=0)
    assert stale.value.code == "mdt_agenda_stale"
    with pytest.raises(AppError) as missing:
        reorder_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"],
                           patient_ids=[first["id"]], expected_revision=2)
    assert missing.value.code == "mdt_agenda_membership_changed"


def test_deferral_is_reversible_and_revision_guarded(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-defer-{uuid4()}@example.com")
    room = _room(db_session, owner)
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    deferred = set_mdt_patient_deferred(
        db_session, owner, transcript_id=room["transcript_id"], patient_id=patient["id"],
        deferred=True, expected_revision=1,
    )
    assert deferred["patient"]["deferred"] is True
    restored = set_mdt_patient_deferred(
        db_session, owner, transcript_id=room["transcript_id"], patient_id=patient["id"],
        deferred=False, expected_revision=deferred["agenda_revision"],
    )
    assert restored["patient"]["deferred"] is False
    with pytest.raises(AppError) as stale:
        set_mdt_patient_deferred(
            db_session, owner, transcript_id=room["transcript_id"], patient_id=patient["id"],
            deferred=True, expected_revision=0,
        )
    assert stale.value.code == "mdt_agenda_stale"


def test_recording_locks_agenda_even_during_general_discussion(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-recording-{uuid4()}@example.com")
    room = _room(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    control = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic first patient")
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        selected_patient_id=patient["id"], expected_revision=0, now=now,
    )
    db_session.commit()
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        selected_patient_id=None, expected_revision=1, now=now + timedelta(seconds=2),
    )
    db_session.commit()
    with pytest.raises(AppError) as locked:
        add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    assert locked.value.code == "mdt_agenda_locked"


def test_team_review_locks_agenda_until_discussion_resumes(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-review-{uuid4()}@example.com")
    room = _room(db_session, owner)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    control = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    finish_mdt_discussion(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        now=now + timedelta(seconds=1),
    )
    with pytest.raises(AppError) as locked:
        add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    assert locked.value.code == "mdt_agenda_locked"


def test_agenda_projection_marks_only_patients_with_assigned_speech(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-discussed-{uuid4()}@example.com")
    room = _room(db_session, owner)
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"])
    projection = read_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"])
    assert projection["agenda_revision"] == 1
    assert projection["items"][0]["patient_number"] == 1
    assert projection["items"][0]["has_discussion"] is False
