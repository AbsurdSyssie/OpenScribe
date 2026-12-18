"""Workflow contracts for reusable MDT invitations and role-based admission."""
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models_mdt import MDTMeeting
from app.models_mdt_access import MDTInvitation, MDTWaitingEntry
from app.models_mdt_control import MDTControlState
from app.services.mdt_access import (
    authorize_guest,
    create_invitation,
    enter_waiting_room,
    list_waiting_entries,
    read_active_invitation,
    redeem_approval,
    verify_invitation_prejoin,
    approve_waiting_entry,
)
from app.services.mdt_control import acquire_host_controller, open_mdt_meeting, restore_mdt_guests
from app.services.mdt_roles import (
    add_local_attendee,
    add_meeting_role,
    list_roles,
    local_attendees,
    save_team_library,
    set_meeting_role_enabled,
)
from app.services.mdt_rooms import create_mdt_meeting


def _meeting(db_session, make_user, make_team, label):
    team = make_team(name=f"Synthetic MDT workflow {label} {uuid4()}")
    owner = make_user(email=f"mdt-workflow-{label}-{uuid4()}@example.com", team=team)
    room = create_mdt_meeting(
        db_session, owner, name=f"Synthetic meeting {label}", meeting_date=date(2026, 12, 17),
    )
    role = list_roles(db_session, owner_id=owner.id, meeting_id=room["meeting_id"])[0]
    return owner, team, room, role


def test_reusable_invitation_pin_and_required_role(db_session, make_user, make_team):
    owner, _team, room, role = _meeting(db_session, make_user, make_team, "reusable")
    invitation = read_active_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert invitation.pin is not None and len(invitation.pin) == 6
    row = db_session.get(MDTInvitation, invitation.invitation_id)
    assert row is not None and row.require_pin and row.token_encrypted and row.pin_encrypted
    assert row.token_digest != invitation.token and row.pin_digest != invitation.pin

    with pytest.raises(AppError) as wrong_pin:
        verify_invitation_prejoin(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            invitation_selector=invitation.selector, invitation_token=invitation.token,
            pin="000000" if invitation.pin != "000000" else "000001",
        )
    assert wrong_pin.value.code == "mdt_invitation_pin_invalid"
    prejoin = verify_invitation_prejoin(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        invitation_selector=invitation.selector, invitation_token=invitation.token,
        pin=invitation.pin,
    )
    assert set(prejoin) == {"meeting_id", "meeting_name", "meeting_date", "roles"}
    assert prejoin["roles"][0]["id"] == role["id"]

    first = enter_waiting_room(
        db_session, invitation_selector=invitation.selector, invitation_token=invitation.token,
        browser_binding="synthetic-browser-one", role_id=role["id"], display_name=None,
        pin=invitation.pin,
    )
    second = enter_waiting_room(
        db_session, invitation_selector=invitation.selector, invitation_token=invitation.token,
        browser_binding="synthetic-browser-two", role_id=role["id"], display_name="Synthetic second guest",
        pin=invitation.pin,
    )
    assert first.waiting_entry_id != second.waiting_entry_id
    assert db_session.get(MDTInvitation, invitation.invitation_id).status == "active"
    waiting = list_waiting_entries(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert waiting[0].role_id == role["id"] and waiting[0].role == role["label"]
    assert db_session.get(MDTWaitingEntry, first.waiting_entry_id).display_name_encrypted is None


def test_preparing_room_allows_waiting_but_requires_explicit_open_before_control_or_admission(
    db_session, make_user, make_team,
):
    owner, _team, room, role = _meeting(db_session, make_user, make_team, "preparing")
    meeting = db_session.get(MDTMeeting, room["meeting_id"])
    meeting.is_new_room = True
    meeting.opened_at = None
    db_session.flush()
    invitation = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], require_pin=True,
    )
    waiting = enter_waiting_room(
        db_session, invitation_selector=invitation.selector, invitation_token=invitation.token,
        browser_binding="synthetic-preparing-browser", role_id=role["id"],
        display_name="Synthetic waiting guest", pin=invitation.pin,
    )
    db_session.commit()
    with pytest.raises(AppError) as controller:
        acquire_host_controller(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"],
        )
    assert controller.value.code == "mdt_meeting_not_open"
    with pytest.raises(AppError) as admission:
        approve_waiting_entry(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
        )
    assert admission.value.code == "mdt_meeting_not_open"

    opened = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert opened["phase"] == "open"
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )


def test_team_role_updates_only_change_future_meeting_snapshots_and_local_names_are_optional(
    db_session, make_user, make_team,
):
    owner, team, first_room, _first_role = _meeting(db_session, make_user, make_team, "snapshot-old")
    updated = save_team_library(
        db_session, team_id=team.id, labels=["Synthetic Specialist", "Synthetic Nurse"],
        expected_revision=0,
    )
    assert updated["revision"] == 1
    assert [item["label"] for item in list_roles(
        db_session, owner_id=owner.id, meeting_id=first_room["meeting_id"],
    )] != updated["labels"]

    next_room = create_mdt_meeting(
        db_session, owner, name="Synthetic meeting snapshot-new", meeting_date=date(2026, 12, 18),
    )
    next_roles = list_roles(db_session, owner_id=owner.id, meeting_id=next_room["meeting_id"])
    assert {item["label"] for item in next_roles} == set(updated["labels"])

    add_local_attendee(
        db_session, owner_id=owner.id, meeting_id=next_room["meeting_id"],
        role_id=next_roles[0]["id"], name=None,
    )
    local = local_attendees(db_session, owner.id, next_room["meeting_id"])
    assert len(local) == 1 and local[0]["role_id"] == next_roles[0]["id"]
    assert local[0]["name"] == ""


def test_disabled_role_cannot_be_selected_and_role_controls_are_owner_scoped(
    db_session, make_user, make_team,
):
    owner, _team, room, role = _meeting(db_session, make_user, make_team, "role-security")
    other = make_user(email=f"mdt-workflow-outsider-{uuid4()}@example.com")
    invitation = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], require_pin=False,
    )

    with pytest.raises(AppError) as cross_owner:
        set_meeting_role_enabled(
            db_session, owner_id=other.id, transcript_id=room["transcript_id"],
            role_id=role["id"], enabled=False,
        )
    assert cross_owner.value.status_code == 404

    set_meeting_role_enabled(
        db_session, owner_id=owner.id, transcript_id=room["transcript_id"],
        role_id=role["id"], enabled=False,
    )
    with pytest.raises(AppError) as disabled:
        enter_waiting_room(
            db_session, invitation_selector=invitation.selector,
            invitation_token=invitation.token, browser_binding="synthetic-disabled-role",
            role_id=role["id"],
        )
    assert disabled.value.code == "mdt_role_invalid"

    replacement = add_meeting_role(
        db_session, owner_id=owner.id, transcript_id=room["transcript_id"],
        label="Synthetic enabled role",
    )
    with pytest.raises(AppError) as disabled_choice:
        enter_waiting_room(
            db_session, invitation_selector=invitation.selector,
            invitation_token=invitation.token, browser_binding="synthetic-disabled-choice",
            role_id=role["id"],
        )
    assert disabled_choice.value.code == "mdt_role_invalid"
    admitted = enter_waiting_room(
        db_session, invitation_selector=invitation.selector,
        invitation_token=invitation.token, browser_binding="synthetic-enabled-choice",
        role_id=replacement["id"],
    )
    assert admitted.waiting_entry_id


def test_host_loss_suspends_admitted_guest_until_explicit_restore(db_session, make_user, make_team):
    owner, _team, room, role = _meeting(db_session, make_user, make_team, "suspension")
    controller = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], require_pin=False,
    )
    waiting = enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding="synthetic-suspension-browser", role_id=role["id"],
        display_name="Synthetic guest",
    )
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )
    guest = redeem_approval(
        db_session, selector=waiting.selector, token=waiting.token,
        browser_binding="synthetic-suspension-browser",
    )
    assert authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest.selector, token=guest.token, browser_binding="synthetic-suspension-browser",
    )

    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == room["meeting_id"]))
    state.guests_suspended = True
    db_session.flush()
    with pytest.raises(AppError) as suspended:
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding="synthetic-suspension-browser",
        )
    assert suspended.value.code == "mdt_guest_suspended"
    assert db_session.get(MDTControlState, state.id).guests_suspended

    restored = restore_mdt_guests(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
    )
    assert restored["guests_suspended"] is False
    assert authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest.selector, token=guest.token, browser_binding="synthetic-suspension-browser",
    )
