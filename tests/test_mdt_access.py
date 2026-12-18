"""Fast synthetic proofs for MDT admission token and persistence boundaries."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.errors import AppError
from app.models import Transcript, utcnow
from app.models_mdt import MDTMeeting
from app.models_mdt_access import MDTInvitation, MDTRoomCredential, MDTWaitingEntry
from app.services.mdt_access import (
    approve_waiting_entry,
    authorize_guest,
    authorize_waiting,
    create_invitation,
    enter_waiting_room,
    leave_room,
    list_waiting_entries,
    list_participant_roster,
    redeem_approval,
    rename_participant,
    revoke_invitation,
    revoke_participant,
)
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_roles import list_roles
from app.services.mdt_control import acquire_host_controller
from app.services.team_transfer_scope import move_consultation_scope
from app.services.mdt_access import (
    AuthorizedGuest,
    INVITATION_MAX_TTL,
    ROOM_CREDENTIAL_MAX_TTL,
    _cap_expiry,
    _opaque,
    _selector,
)


def _check_sql(table, name: str) -> str:
    constraint = next(item for item in table.constraints if item.name == name)
    return str(constraint.sqltext)


def test_invitation_and_room_secrets_have_independent_high_entropy_values():
    selector, token = _selector(), _opaque()

    assert selector != token
    assert len(token) >= 40
    assert len(selector) >= 20
    assert "token" not in MDTInvitation.__table__.columns
    assert "token_digest" in MDTInvitation.__table__.columns
    assert "token_digest" in MDTRoomCredential.__table__.columns
    assert "browser_digest" in MDTRoomCredential.__table__.columns


def test_admission_models_store_only_encrypted_display_name_and_separate_grant_kinds():
    assert "display_name" not in MDTWaitingEntry.__table__.columns
    assert "display_name_encrypted" in MDTWaitingEntry.__table__.columns
    assert "kind" in MDTRoomCredential.__table__.columns
    assert "'waiting', 'guest'" in _check_sql(MDTRoomCredential.__table__, "ck_mdt_room_credentials_kind")
    assert "team_id_at_issue" in MDTRoomCredential.__table__.columns
    assert "owner_user_id" not in MDTRoomCredential.__table__.columns
    assert "transcript_id" not in MDTRoomCredential.__table__.columns


def test_guest_authorization_projection_does_not_return_or_rotate_secrets():
    assert {"meeting_id", "waiting_entry_id", "expires_at"} == set(AuthorizedGuest.__dataclass_fields__)


def test_expiry_caps_invites_and_credentials_to_root_and_maximum_ttl():
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    root_expiry = now + timedelta(days=30)

    assert _cap_expiry(None, root_expiry=root_expiry, now=now, maximum=INVITATION_MAX_TTL) == root_expiry
    assert _cap_expiry(None, root_expiry=root_expiry, now=now, maximum=ROOM_CREDENTIAL_MAX_TTL) == now + ROOM_CREDENTIAL_MAX_TTL
    assert _cap_expiry(None, root_expiry=now + timedelta(minutes=5), now=now, maximum=ROOM_CREDENTIAL_MAX_TTL) == now + timedelta(minutes=5)


def test_expiry_rejects_extension_past_root_or_maximum_ttl():
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    with pytest.raises(AppError):
        _cap_expiry(now + timedelta(days=31), root_expiry=now + timedelta(days=30), now=now,
                    maximum=INVITATION_MAX_TTL)
    with pytest.raises(AppError):
        _cap_expiry(now + timedelta(minutes=1), root_expiry=now, now=now,
                    maximum=ROOM_CREDENTIAL_MAX_TTL)


def _create_room(db_session, make_user, make_team, label: str):
    team = make_team(name=f"MDT access {label} {uuid4()}")
    owner = make_user(email=f"mdt-access-{label}-{uuid4()}@example.com", team=team)
    room = create_mdt_meeting(db_session, owner, name=f"Synthetic {label}", meeting_date=datetime(2026, 12, 11).date())
    acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    return owner, room


def _role_id(db_session, owner, room):
    return list_roles(db_session, owner_id=owner.id, meeting_id=room["meeting_id"])[0]["id"]


def _admit_guest(db_session, owner, room, *, display_name: str, browser: str):
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    waiting = enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding=browser, display_name=display_name, role_id=_role_id(db_session, owner, room),
    )
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )
    guest = redeem_approval(
        db_session, selector=waiting.selector, token=waiting.token, browser_binding=browser,
    )
    return waiting, guest


def test_waiting_approval_exchange_and_room_bound_guest_authorization(
    db_session, make_user, make_team,
):
    owner, room = _create_room(db_session, make_user, make_team, "exchange")
    other_owner, other_room = _create_room(db_session, make_user, make_team, "wrong-room")
    browser = "synthetic-browser-binding-a"
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    waiting = enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding=browser, display_name="Synthetic attendee", role_id=_role_id(db_session, owner, room),
    )

    assert list_waiting_entries(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )[0].display_name == "Synthetic attendee"
    assert db_session.scalar(select(MDTInvitation).where(MDTInvitation.selector == invite.selector)).token_digest != invite.token
    assert db_session.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == waiting.selector)).token_digest != waiting.token
    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=waiting.selector, token=waiting.token, browser_binding=browser,
        )
    with pytest.raises(AppError):
        authorize_waiting(
            db_session, transcript_id=other_room["transcript_id"], meeting_id=other_room["meeting_id"],
            selector=waiting.selector, token=waiting.token, browser_binding=browser,
        )

    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
    )
    assert authorize_waiting(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=waiting.selector, token=waiting.token, browser_binding=browser,
    ).waiting_entry_id == waiting.waiting_entry_id
    guest = redeem_approval(db_session, selector=waiting.selector, token=waiting.token, browser_binding=browser)
    with pytest.raises(AppError):
        redeem_approval(db_session, selector=waiting.selector, token=waiting.token, browser_binding=browser)
    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=waiting.selector, token=waiting.token, browser_binding=browser,
        )

    authorization = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest.selector, token=guest.token, browser_binding=browser,
    )
    assert authorization.meeting_id == room["meeting_id"]
    assert authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest.selector, token=guest.token, browser_binding=browser,
    ) == authorization
    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding="different-browser",
        )
    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=other_room["transcript_id"], meeting_id=other_room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding=browser,
        )

    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=guest.waiting_entry_id,
    )
    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding=browser,
        )


def _new_waiting(db_session, owner, room, *, display_name: str, browser: str):
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    return enter_waiting_room(
        db_session, invitation_selector=invite.selector, invitation_token=invite.token,
        browser_binding=browser, display_name=display_name, role_id=_role_id(db_session, owner, room),
    )


def test_participant_roster_pages_and_reports_live_authorization_state(db_session, make_user, make_team):
    owner, room = _create_room(db_session, make_user, make_team, "participant-roster")
    other_owner, other_room = _create_room(db_session, make_user, make_team, "participant-roster-other")

    waiting = _new_waiting(db_session, owner, room, display_name="Synthetic waiting", browser="browser-roster-waiting")
    approved = _new_waiting(db_session, owner, room, display_name="Synthetic approved", browser="browser-roster-approved")
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=approved.waiting_entry_id,
    )
    admitted, guest = _admit_guest(
        db_session, owner, room, display_name="Synthetic admitted", browser="browser-roster-admitted",
    )
    left, left_guest = _admit_guest(
        db_session, owner, room, display_name="Synthetic left", browser="browser-roster-left",
    )
    leave_room(db_session, selector=left_guest.selector, token=left_guest.token, browser_binding="browser-roster-left")
    revoked, revoked_guest = _admit_guest(
        db_session, owner, room, display_name="Synthetic revoked", browser="browser-roster-revoked",
    )
    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=revoked_guest.waiting_entry_id,
    )
    expired = _new_waiting(db_session, owner, room, display_name="Synthetic expired", browser="browser-roster-expired")
    expired_credential = db_session.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.selector == expired.selector,
    ))
    expired_credential.expires_at = utcnow() - timedelta(seconds=1)
    db_session.flush()

    all_rows = []
    cursor = None
    while True:
        page = list_participant_roster(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], after=cursor, limit=2,
        )
        assert len(page.items) <= 2
        all_rows.extend(page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    states = {row.display_name: row.state for row in all_rows}
    assert states == {
        "Synthetic waiting": "waiting",
        "Synthetic approved": "approved",
        "Synthetic admitted": "admitted",
        "Synthetic left": "left",
        "Synthetic revoked": "revoked",
        "Synthetic expired": "expired",
    }
    with pytest.raises(AppError):
        list_participant_roster(
            db_session, actor_user_id=owner.id, transcript_id=other_room["transcript_id"],
            meeting_id=room["meeting_id"], limit=1,
        )
    with pytest.raises(AppError):
        list_participant_roster(
            db_session, actor_user_id=other_owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], limit=1,
        )
    with pytest.raises(AppError):
        list_participant_roster(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], limit=101,
        )
    assert admitted.waiting_entry_id != waiting.waiting_entry_id


def test_participant_rename_updates_owner_encrypted_label_and_rejects_inactive(db_session, make_user, make_team):
    owner, room = _create_room(db_session, make_user, make_team, "participant-rename")
    other_owner, _other_room = _create_room(db_session, make_user, make_team, "participant-rename-other")
    waiting = _new_waiting(db_session, owner, room, display_name="Synthetic old name", browser="browser-rename")

    renamed = rename_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], participant_id=waiting.waiting_entry_id,
        display_name="Synthetic updated name",
    )
    assert renamed.display_name == "Synthetic updated name" and renamed.state == "waiting"
    stored = db_session.get(MDTWaitingEntry, waiting.waiting_entry_id)
    assert stored.display_name_encrypted != "Synthetic updated name"
    assert list_participant_roster(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    ).items[0].display_name == "Synthetic updated name"

    with pytest.raises(AppError):
        rename_participant(
            db_session, actor_user_id=other_owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], participant_id=waiting.waiting_entry_id,
            display_name="Synthetic unauthorized",
        )
    for invalid_name in ("  ", "x" * 121):
        with pytest.raises(AppError):
            rename_participant(
                db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
                meeting_id=room["meeting_id"], participant_id=waiting.waiting_entry_id,
                display_name=invalid_name,
            )
    leave_room(db_session, selector=waiting.selector, token=waiting.token, browser_binding="browser-rename")
    with pytest.raises(AppError):
        rename_participant(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], participant_id=waiting.waiting_entry_id,
            display_name="Synthetic stale rename",
        )


def test_guest_leave_revokes_browser_and_all_room_credentials(db_session, make_user, make_team):
    owner, room = _create_room(db_session, make_user, make_team, "leave")
    waiting, guest = _admit_guest(db_session, owner, room, display_name="Synthetic leaver", browser="browser-leave")

    leave_room(db_session, selector=guest.selector, token=guest.token, browser_binding="browser-leave")

    for selector, token, kind in ((guest.selector, guest.token, "guest"), (waiting.selector, waiting.token, "waiting")):
        with pytest.raises(AppError):
            (authorize_guest if kind == "guest" else authorize_waiting)(
                db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
                selector=selector, token=token, browser_binding="browser-leave",
            )


@pytest.mark.parametrize("closure", ["room", "root"])
def test_guest_access_ends_on_room_closure_or_root_expiry(db_session, make_user, make_team, closure):
    owner, room = _create_room(db_session, make_user, make_team, f"expiry-{closure}")
    _, guest = _admit_guest(db_session, owner, room, display_name="Synthetic attendee", browser="browser-expiry")
    if closure == "room":
        meeting = db_session.get(MDTMeeting, room["meeting_id"])
        meeting.status, meeting.closed_at = "closed", utcnow()
    else:
        root = db_session.get(Transcript, room["transcript_id"])
        root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.flush()

    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding="browser-expiry",
        )


def test_round_trip_team_transfer_revokes_old_mdt_admission(db_session, make_user, make_team):
    owner, room = _create_room(db_session, make_user, make_team, "transfer-fence")
    _, guest = _admit_guest(db_session, owner, room, display_name="Synthetic attendee", browser="browser-transfer")
    unused_invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    original_team_id = owner.team_id
    new_team = make_team(name=f"MDT access destination {uuid4()}")
    transfer_time = utcnow()
    move_consultation_scope(
        db_session, owner=owner, source_team_id=original_team_id,
        destination_team_id=new_team.id, now=transfer_time,
    )
    owner.team_id = new_team.id
    move_consultation_scope(
        db_session, owner=owner, source_team_id=new_team.id,
        destination_team_id=original_team_id, now=transfer_time + timedelta(seconds=1),
    )
    owner.team_id = original_team_id
    db_session.flush()

    assert db_session.scalar(select(MDTInvitation.status).where(
        MDTInvitation.selector == unused_invite.selector)) == "revoked"
    assert db_session.scalar(select(MDTWaitingEntry.status).where(MDTWaitingEntry.id == guest.waiting_entry_id)) == "revoked"
    assert db_session.scalar(select(MDTRoomCredential.revoked_at).where(
        MDTRoomCredential.selector == guest.selector)) is not None

    with pytest.raises(AppError):
        authorize_guest(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            selector=guest.selector, token=guest.token, browser_binding="browser-transfer",
        )


@pytest.mark.real_db_connections
def test_stale_invitation_identity_is_refreshed_before_waiting_room_exchange(
    db_session, make_user, make_team,
):
    owner, room = _create_room(db_session, make_user, make_team, "stale-invitation")
    invite = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    db_session.expire_on_commit = False
    invitation_hint = db_session.scalar(select(MDTInvitation).where(MDTInvitation.selector == invite.selector))
    assert invitation_hint is not None and invitation_hint.status == "active"
    db_session.commit()

    other_session = sessionmaker(bind=db_session.get_bind(), autoflush=False, expire_on_commit=False)()
    try:
        revoke_invitation(
            other_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], invitation_id=invitation_hint.id,
        )
        other_session.commit()
        with pytest.raises(AppError):
            enter_waiting_room(
                db_session, invitation_selector=invite.selector, invitation_token=invite.token,
                browser_binding="stale-invite-browser", display_name="Synthetic attendee",
                role_id=_role_id(db_session, owner, room),
            )
    finally:
        other_session.close()


@pytest.mark.real_db_connections
def test_stale_guest_credential_and_entry_identity_are_refreshed_after_kick(
    db_session, make_user, make_team,
):
    owner, room = _create_room(db_session, make_user, make_team, "stale-guest")
    _, guest = _admit_guest(db_session, owner, room, display_name="Synthetic attendee", browser="stale-browser")
    db_session.expire_on_commit = False
    credential_hint = db_session.scalar(select(MDTRoomCredential).where(MDTRoomCredential.selector == guest.selector))
    entry_hint = db_session.get(MDTWaitingEntry, guest.waiting_entry_id)
    assert authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest.selector, token=guest.token, browser_binding="stale-browser",
    )
    assert credential_hint.revoked_at is None and entry_hint.status == "approved"
    db_session.commit()

    other_session = sessionmaker(bind=db_session.get_bind(), autoflush=False, expire_on_commit=False)()
    try:
        revoke_participant(
            other_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], waiting_entry_id=guest.waiting_entry_id,
        )
        other_session.commit()
        assert credential_hint.revoked_at is None and entry_hint.status == "approved"
        with pytest.raises(AppError):
            authorize_guest(
                db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
                selector=guest.selector, token=guest.token, browser_binding="stale-browser",
            )
        assert credential_hint.revoked_at is not None and entry_hint.status == "revoked"
    finally:
        other_session.close()
