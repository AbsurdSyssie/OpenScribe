"""Host-only HTTP boundary for MDT controller acquire, heartbeat and close."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.errors import AppError
from app.models import LegalDocumentKind, ScribeTermsAcceptance, TeamRole
from app.services.mdt_control import open_mdt_meeting, transition_capture
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient
from tests.test_legal_content import _publish


def _host_setup(client, db_session, make_team, make_user, *, publish_terms: bool = False):
    terms = None
    if publish_terms:
        admin = make_user(email=f"mdt-controller-admin-{uuid4()}@example.com", is_system_admin=True)
        terms = _publish(db_session, actor=admin, kind=LegalDocumentKind.terms)
    team = make_team(name=f"MDT Controller Team {uuid4()}")
    owner = make_user(
        email=f"mdt-controller-owner-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    login = client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"})
    assert login.status_code == 200
    return owner, terms


def _room(owner, db_session):
    result = create_mdt_meeting(
        db_session, owner, name="Synthetic controller room", meeting_date=date(2026, 12, 11),
    )
    return result["transcript_id"], result["meeting_id"]


def _path(transcript_id, meeting_id, suffix: str = "") -> str:
    return f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/host-control{suffix}"


def _open_path(transcript_id, meeting_id) -> str:
    return f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/open"


def test_new_room_requires_open_and_patient_selection_before_first_capture(db_session, make_team, make_user):
    team = make_team(name=f"MDT First Selection Team {uuid4()}")
    owner = make_user(email=f"mdt-first-selection-{uuid4()}@example.com", team=team)
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic first selection", meeting_date=date(2026, 12, 17),
        is_new_room=True,
    )
    patient = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic patient",
    )
    now = datetime.now(timezone.utc).replace(microsecond=0)
    control = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    with pytest.raises(AppError) as unselected:
        transition_capture(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
            action="start", now=now + timedelta(seconds=1),
        )
    assert unselected.value.code == "mdt_patient_selection_required"

    select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        selected_patient_id=patient["id"], now=now + timedelta(seconds=2), expected_revision=0,
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control["controller_epoch"],
        action="start", now=now + timedelta(seconds=3),
    )
    assert started["capture_state"] == "recording"


def test_capture_start_requires_acknowledged_current_selection_revision(client, db_session, make_team, make_user):
    owner, _terms = _host_setup(client, db_session, make_team, make_user)
    transcript_id, meeting_id = _room(owner, db_session)
    patient_a = str(add_mdt_patient(db_session, owner, transcript_id=transcript_id, patient_name="Synthetic A")["id"])
    patient_b = str(add_mdt_patient(db_session, owner, transcript_id=transcript_id, patient_name="Synthetic B")["id"])
    acquired = client.post(_open_path(transcript_id, meeting_id))
    assert acquired.status_code == 200
    epoch = acquired.json()["controller_epoch"]
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    selection_path = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/selection"
    capture_path = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/capture"
    selected = client.patch(selection_path, headers=headers, json={
        "selected_patient_id": patient_a, "expected_revision": 0,
    })
    assert selected.status_code == 200
    assert selected.json()["revision"] == 1

    missing_ack = client.post(capture_path, headers=headers, json={"action": "start"})
    assert missing_ack.status_code == 409
    assert missing_ack.json()["error"]["code"] == "mdt_selection_ack_required"

    switched = client.patch(selection_path, headers=headers, json={
        "selected_patient_id": patient_b, "expected_revision": 1,
    })
    assert switched.status_code == 200
    stale_ack = client.post(capture_path, headers=headers, json={
        "action": "start", "expected_selection_revision": 1,
    })
    assert stale_ack.status_code == 409
    assert stale_ack.json()["error"]["code"] == "mdt_selection_stale"
    current_ack = client.post(capture_path, headers=headers, json={
        "action": "start", "expected_selection_revision": switched.json()["revision"],
    })
    assert current_ack.status_code == 200
    assert current_ack.json()["capture_state"] == "recording"


def test_host_controller_api_requires_terms_csrf_and_fences_epochs(client, db_session, make_team, make_user):
    owner, terms = _host_setup(client, db_session, make_team, make_user, publish_terms=True)
    transcript_id, meeting_id = _room(owner, db_session)
    acquire_path = _path(transcript_id, meeting_id)

    blocked = client.post(acquire_path)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "scribe_terms_required"

    db_session.add(ScribeTermsAcceptance(user_id=owner.id, version_no=terms.version_no))
    db_session.commit()

    opened = client.post(_open_path(transcript_id, meeting_id))
    assert opened.status_code == 200
    first = client.post(f"{acquire_path}?takeover=true")
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["capture_state"] == "idle"
    first_epoch = first.json()["controller_epoch"]
    assert first_epoch >= 1

    missing_epoch = client.post(_path(transcript_id, meeting_id, "/heartbeat"))
    assert missing_epoch.status_code == 422

    first_heartbeat = client.post(
        _path(transcript_id, meeting_id, "/heartbeat"),
        headers={"X-MDT-Controller-Epoch": str(first_epoch)},
    )
    assert first_heartbeat.status_code == 200
    assert first_heartbeat.headers["cache-control"] == "no-store"
    assert "controller_epoch" not in first_heartbeat.json()

    second = client.post(f"{acquire_path}?takeover=true")
    assert second.status_code == 200
    second_epoch = second.json()["controller_epoch"]
    assert second_epoch == first_epoch + 1

    stale = client.post(
        _path(transcript_id, meeting_id, "/heartbeat"),
        headers={"X-MDT-Controller-Epoch": str(first_epoch)},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "mdt_host_controller_stale"

    heartbeat = client.post(
        _path(transcript_id, meeting_id, "/heartbeat"),
        headers={"X-MDT-Controller-Epoch": str(second_epoch)},
    )
    assert heartbeat.status_code == 200
    assert heartbeat.json()["room_status"] == "open"
    assert "controller_epoch" not in heartbeat.json()

    closed = client.post(
        f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/close",
        headers={"X-MDT-Controller-Epoch": str(second_epoch)},
    )
    assert closed.status_code == 200
    assert closed.headers["cache-control"] == "no-store"
    assert closed.json()["room_status"] == "closed"
    assert "controller_epoch" not in closed.json()

    replayed_close = client.post(
        f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/close",
        headers={"X-MDT-Controller-Epoch": str(second_epoch)},
    )
    assert replayed_close.status_code == 200
    assert replayed_close.json()["closed_at"] == closed.json()["closed_at"]

    heartbeat_after_close = client.post(
        _path(transcript_id, meeting_id, "/heartbeat"),
        headers={"X-MDT-Controller-Epoch": str(second_epoch)},
    )
    assert heartbeat_after_close.status_code == 404


def test_host_controller_api_requires_csrf_bounds_epoch_and_owner_scope(client, db_session, make_team, make_user):
    owner, _terms = _host_setup(client, db_session, make_team, make_user)
    transcript_id, meeting_id = _room(owner, db_session)
    acquire_path = _path(transcript_id, meeting_id)

    no_csrf = client.post(acquire_path, headers={"X-CSRF-Token": ""})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["error"]["code"] == "forbidden"

    leader = make_user(
        email=f"mdt-controller-leader-{uuid4()}@example.com", team=owner.team,
        team_role=TeamRole.leader, mfa_required=False, mfa_enabled=False,
    )
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"email": leader.email, "password": "password-1"}).status_code == 200

    foreign_owner = client.post(acquire_path)
    assert foreign_owner.status_code == 404
    assert foreign_owner.json()["error"]["code"] == "not_found"

    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    valid = client.post(f"{acquire_path}?takeover=true")
    assert valid.status_code == 200
    epoch = valid.json()["controller_epoch"]

    too_large_epoch = client.post(
        _path(transcript_id, meeting_id, "/heartbeat"),
        headers={"X-MDT-Controller-Epoch": "9223372036854775808"},
    )
    assert too_large_epoch.status_code == 422

    wrong_meeting = client.post(
        _path(transcript_id, uuid4()),
    )
    assert wrong_meeting.status_code == 404
    assert wrong_meeting.json()["error"]["code"] == "mdt_room_not_found"

    assert epoch >= 1


def test_host_discussion_switch_is_owner_scoped_and_revision_bound(client, db_session, make_team, make_user):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    transcript_id, meeting_id = _room(owner, db_session)
    patient_a, patient_b = [
        str(add_mdt_patient(db_session, owner, transcript_id=transcript_id, patient_name=name)["id"])
        for name in ("Synthetic A", "Synthetic B")
    ]
    foreign_transcript_id, _ = _room(owner, db_session)
    foreign_patient_id = str(add_mdt_patient(
        db_session, owner, transcript_id=foreign_transcript_id, patient_name="Synthetic C",
    )["id"])
    acquired = client.post(_open_path(transcript_id, meeting_id))
    headers = {"X-MDT-Controller-Epoch": str(acquired.json()["controller_epoch"])}
    path = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/selection"

    initial = client.get(path)
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json()["selection_known"] is False
    assert initial.json()["revision"] == 0

    def switch(patient_id, revision):
        return client.patch(path, headers=headers, json={
            "selected_patient_id": patient_id, "expected_revision": revision,
        })

    assert switch(foreign_patient_id, 0).status_code == 404
    first = switch(patient_a, 0)
    assert first.status_code == 200
    assert first.json()["selected_patient_id"] == patient_a
    stale = switch(patient_b, 0)
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "mdt_selection_stale"
    assert switch(patient_a, 1).json() == first.json()
    assert switch(patient_b, 1).json()["selected_patient_id"] == patient_b
    assert switch(patient_a, 2).json()["selected_patient_id"] == patient_a
    no_patient = switch(None, 3)
    assert no_patient.status_code == 200
    assert no_patient.json()["selection_known"] is True
    assert no_patient.json()["selected_patient_id"] is None
    assert client.get(path).json() == no_patient.json()
    assert client.patch(path, headers=headers, json={"expected_revision": 4}).status_code == 422
    assert client.patch(path, headers=headers, content=b" " * 1025).status_code == 413

    new_controller = client.post(f"{_path(transcript_id, meeting_id)}?takeover=true")
    assert new_controller.status_code == 200
    assert switch(patient_b, 4).json()["error"]["code"] == "mdt_host_controller_stale"
