"""Participant ownership boundaries for capture-window termination."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.models_mdt_coverage import MDTCaptureWindow
from app.services.mdt_access import authorize_guest, revoke_participant
from app.services.mdt_capture import MDTRosterInput, create_mdt_source
from app.services.mdt_control import transition_capture
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_source_connections import open_mdt_source_connection
from tests.test_mdt_access import _admit_guest


def test_revoking_roster_member_closes_only_sources_they_own(db_session, make_user, make_team):
    team = make_team(name="MDT capture-window roster revoke")
    owner = make_user(email=f"mdt-capture-window-roster-revoke-{uuid4()}@example.com", team=team)
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic capture-window meeting",
        meeting_date=datetime.now(timezone.utc).date(),
    )
    now = datetime.now(timezone.utc) + timedelta(seconds=10)
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room, now=now,
    )
    departing_waiting, departing_guest = _admit_guest(
        db_session, owner, room, display_name="Synthetic departing guest", browser="window-revoke-a",
    )
    continuing_waiting, continuing_guest = _admit_guest(
        db_session, owner, room, display_name="Synthetic continuing guest", browser="window-revoke-b",
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    departing_authorized = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=departing_guest.selector, token=departing_guest.token,
        browser_binding="window-revoke-a",
    )
    continuing_authorized = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=continuing_guest.selector, token=continuing_guest.token,
        browser_binding="window-revoke-b",
    )
    departing_source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic departing mic", guest=departing_authorized,
        now=now + timedelta(seconds=2),
    )
    shared_source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic shared mic", guest=continuing_authorized,
        roster=(MDTRosterInput("Synthetic continuing guest", continuing_waiting.waiting_entry_id),
                MDTRosterInput("Synthetic departing guest", departing_waiting.waiting_entry_id)),
        now=now + timedelta(seconds=2),
    )
    opened_owned = open_mdt_source_connection(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=departing_source["source_id"], capture_epoch=started["capture_epoch"],
        guest=departing_authorized, now=now + timedelta(seconds=3),
    )
    opened_shared = open_mdt_source_connection(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=shared_source["source_id"], capture_epoch=started["capture_epoch"],
        guest=continuing_authorized, now=now + timedelta(seconds=3),
    )

    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=departing_waiting.waiting_entry_id,
        now=now + timedelta(seconds=4),
    )
    owned_window = db_session.get(MDTCaptureWindow, opened_owned["generation_id"])
    shared_window = db_session.get(MDTCaptureWindow, opened_shared["generation_id"])
    assert owned_window.terminal_reason == "revoked"
    assert shared_window.ended_at is None and shared_window.terminal_reason is None
    db_session.rollback()
