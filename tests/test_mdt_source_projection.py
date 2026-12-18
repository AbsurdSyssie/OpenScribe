"""Synthetic owner/guest source projection boundary regressions."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import Request, Response
from sqlalchemy import select

from app.errors import AppError
from app.models_mdt_control import MDTControlState
from app.models_mdt_capture import MDTSourceRosterEntry
from app.routes import mdt_capture_api
from app.routes.mdt_capture_api import GuestSourceMuteRequest
from app.services.mdt_access import (
    approve_waiting_entry,
    authorize_guest,
    create_invitation,
    enter_waiting_room,
    redeem_approval,
    revoke_participant,
)
from app.services.mdt_capture import MDTRosterInput, create_mdt_source
from app.services.mdt_control import acquire_host_controller, restore_mdt_guests, transition_capture
from app.services.mdt_control import open_mdt_meeting
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_roles import list_roles
from tests.mdt_capture_fixtures import open_room_with_selected_patient
from app.services.mdt_source_projection import list_mdt_source_projection


def _room(db_session, owner):
    return create_mdt_meeting(
        db_session, owner, name="Synthetic source projection",
        meeting_date=date(2026, 12, 11),
    )


def _guest(db_session, owner, room, label):
    browser = f"synthetic-source-browser-{label}"
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    waiting = enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding=browser, display_name=f"Synthetic {label}",
        role_id=list_roles(db_session, owner_id=owner.id, meeting_id=room["meeting_id"])[0]["id"],
    )
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )
    grant = redeem_approval(
        db_session, selector=waiting.selector, token=waiting.token,
        browser_binding=browser,
    )
    authorized = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=grant.selector, token=grant.token, browser_binding=browser,
    )
    return waiting.waiting_entry_id, authorized, grant


def test_host_source_projection_omits_historical_revoked_sources(db_session, make_user):
    owner = make_user(email=f"mdt-source-projection-{uuid4()}@example.com")
    room = _room(db_session, owner)
    now = datetime.now(timezone.utc)
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room, now=now,
    )
    host = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host microphone",
        actor_user_id=owner.id, controller_epoch=controller["controller_epoch"], now=now,
    )
    historical_ids = set()
    for index in range(17):
        waiting_id, guest, _grant = _guest(db_session, owner, room, f"past-{index}")
        created = create_mdt_source(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_kind="participant", source_label=f"Past microphone {index}",
            guest=guest, roster=(MDTRosterInput(f"Past speaker {index}", waiting_id),),
        )
        historical_ids.add(created["source_id"])
        revoke_participant(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], waiting_entry_id=waiting_id,
        )

    active_waiting_id, active_guest, _grant = _guest(db_session, owner, room, "current")
    active = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Current shared microphone",
        guest=active_guest,
        roster=(MDTRosterInput("Synthetic shared speaker", active_waiting_id),),
    )
    projection = list_mdt_source_projection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    projected_ids = {row["source_id"] for row in projection}
    assert projected_ids == {host["source_id"], active["source_id"]}
    assert not projected_ids.intersection(historical_ids)
    by_source = {row["source_id"]: row for row in projection}
    assert by_source[host["source_id"]]["participant_name"] is None
    assert by_source[active["source_id"]]["participant_name"] == "Care Coordinator · Synthetic current"
    assert by_source[active["source_id"]]["roster"] == ["Synthetic shared speaker"]
    assert by_source[active["source_id"]]["owner_waiting_entry_id"] == active_waiting_id
    assert by_source[active["source_id"]]["shared_microphone"] is False
    assert len(projection) == 2

    # A display name alone does not establish that a declared voice is the
    # microphone owner, even when there is only one declared roster entry.
    member = db_session.scalar(select(MDTSourceRosterEntry).where(
        MDTSourceRosterEntry.source_id == active["source_id"],
    ))
    member.waiting_entry_id = None
    db_session.flush()
    projection = list_mdt_source_projection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert next(row for row in projection if row["source_id"] == active["source_id"])["shared_microphone"] is True


def test_role_only_guest_can_register_single_microphone_and_project_role(db_session, make_user, monkeypatch):
    from fastapi import Request, Response

    from app.routes.mdt_capture_api import GuestSourceCreate
    from app.services.mdt_access import enter_waiting_room

    owner = make_user(email=f"mdt-role-only-source-{uuid4()}@example.com")
    room = _room(db_session, owner)
    open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    role = list_roles(db_session, owner_id=owner.id, meeting_id=room["meeting_id"])[0]
    browser = "synthetic-role-only-source-browser"
    waiting = enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding=browser, role_id=role["id"],
    )
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )
    grant = redeem_approval(
        db_session, selector=waiting.selector, token=waiting.token, browser_binding=browser,
    )
    guest = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=grant.selector, token=grant.token, browser_binding=browser,
    )
    monkeypatch.setattr(mdt_capture_api, "_guest_authorization", lambda *_a, **_kw: guest)
    monkeypatch.setattr(mdt_capture_api, "_guest_liveness", lambda *_a, **_kw: {"room_status": "open"})

    created = mdt_capture_api.guest_register_source(
        room["transcript_id"], room["meeting_id"],
        GuestSourceCreate(source_label="Synthetic role-only microphone"),
        Request({"type": "http", "method": "POST", "path": "/", "headers": []}),
        Response(), db_session,
    )
    assert created.source_id
    projected = list_mdt_source_projection(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    source = next(row for row in projected if row["source_id"] == created.source_id)
    assert source["participant_name"] == role["label"]
    assert source["roster"] == [role["label"]]
    assert source["owner_waiting_entry_id"] == waiting.waiting_entry_id


def test_guest_resume_and_self_mute_flush_host_disconnect_pause(db_session, make_user, monkeypatch):
    owner = make_user(email=f"mdt-source-resume-pause-{uuid4()}@example.com")
    room = _room(db_session, owner)
    now = datetime.now(timezone.utc)
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room, now=now,
    )
    waiting_id, guest, grant = _guest(db_session, owner, room, "resume")
    create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic guest microphone", guest=guest,
        roster=(MDTRosterInput("Synthetic guest speaker", waiting_id),), now=now,
    )
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    state.host_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.flush()
    monkeypatch.setattr(
        mdt_capture_api, "_guest_authorization",
        lambda _db, _request, **_kwargs: guest,
    )
    request = Request({
        "type": "http", "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": "/test", "raw_path": b"/test", "query_string": b"",
        "headers": [], "server": ("test", 80), "client": ("test", 1000),
    })

    resumed = mdt_capture_api.guest_source_resume(
        room["transcript_id"], room["meeting_id"], request, Response(), db_session,
    )
    assert resumed.capture_state == "paused"
    db_session.expire(state)
    assert db_session.scalar(select(MDTControlState.capture_state).where(
        MDTControlState.meeting_id == room["meeting_id"],
    )) == "paused"
    with pytest.raises(AppError) as suspended:
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=grant.selector, token=grant.token, browser_binding="synthetic-source-browser-resume",
        )
    assert suspended.value.code == "mdt_guest_suspended"
    reconnected = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], takeover=True,
    )
    restored = restore_mdt_guests(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=reconnected["controller_epoch"],
    )
    assert restored["guests_suspended"] is False

    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    state.capture_state = "recording"
    state.host_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.flush()
    muted = mdt_capture_api.guest_self_mute(
        room["transcript_id"], room["meeting_id"],
        GuestSourceMuteRequest(participant_muted=True), request, Response(), db_session,
    )
    assert muted.participant_muted is True
    db_session.expire_all()
    assert db_session.scalar(select(MDTControlState.capture_state).where(
        MDTControlState.meeting_id == room["meeting_id"],
    )) == "paused"
