"""Database contracts for source-scoped, short-lived clock handshakes."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.errors import AppError
from app.models_mdt_clock import MDTClockChallenge
from app.services.mdt_source_connections import open_mdt_source_connection
from app.services.mdt_access import (
    approve_waiting_entry,
    authorize_guest,
    create_invitation,
    enter_waiting_room,
    redeem_approval,
)
from app.services.mdt_capture import create_mdt_source, set_mdt_source_mute
from app.services.mdt_capture_anchors import (
    acknowledge_mdt_clock_challenge,
    issue_mdt_clock_challenge,
    load_mdt_clock_anchors,
)
from app.services.mdt_capture_clock import MAX_CLOCK_ANCHORS
from app.services.mdt_control import transition_capture
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_roles import list_roles
from tests.mdt_capture_fixtures import open_room_with_selected_patient


def _setup(db_session, make_user, *, suffix: str):
    owner = make_user(email=f"mdt-clock-{suffix}-{uuid4()}@example.com")
    room = create_mdt_meeting(
        db_session, owner, name=f"Synthetic clock {suffix}", meeting_date=date(2026, 12, 11),
    )
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room, now=now,
    )
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now,
    )
    recording = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    return owner, room, source["source_id"], controller, recording, now


def _identity(owner, room, source_id, controller, recording):
    return {
        "transcript_id": room["transcript_id"],
        "meeting_id": room["meeting_id"],
        "source_id": source_id,
        "capture_epoch": recording["capture_epoch"],
        "actor_user_id": owner.id,
        "controller_epoch": controller["controller_epoch"],
    }


def _guest_source(db_session, owner, room, *, label: str, now: datetime):
    invitation = create_invitation(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    browser = f"synthetic-clock-browser-{label}"
    waiting = enter_waiting_room(
        db_session, invitation_selector=invitation.selector, invitation_token=invitation.token,
        browser_binding=browser, display_name=f"Synthetic guest {label}", now=now,
        role_id=list_roles(db_session, owner_id=owner.id, meeting_id=room["meeting_id"])[0]["id"],
    )
    approve_waiting_entry(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id, now=now,
    )
    grant = redeem_approval(
        db_session, selector=waiting.selector, token=waiting.token, browser_binding=browser, now=now,
    )
    guest = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=grant.selector, token=grant.token, browser_binding=browser, now=now,
    )
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label=f"Synthetic mic {label}", guest=guest, now=now,
    )
    # Source creation commits; obtain a fresh same-transaction authorization for
    # the next guest operation, retaining no stale guest projection.
    guest = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=grant.selector, token=grant.token, browser_binding=browser, now=now,
    )
    return source["source_id"], guest


def test_issue_ack_and_same_transaction_loader_are_source_epoch_scoped(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="load",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    first = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=2))
    acknowledged_first = acknowledge_mdt_clock_challenge(
        db_session, **identity, challenge_id=first, frame=0,
        now=now + timedelta(seconds=2, milliseconds=20),
    )
    second = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=3))
    acknowledged_second = acknowledge_mdt_clock_challenge(
        db_session, **identity, challenge_id=second, frame=16_000,
        now=now + timedelta(seconds=3, milliseconds=20),
    )
    assert acknowledged_first.frame == 0
    assert acknowledged_second.frame == 16_000
    anchors = load_mdt_clock_anchors(db_session, **identity, now=now + timedelta(seconds=4))
    assert [anchor.frame for anchor in anchors] == [0, 16_000]
    assert [anchor.challenge_id for anchor in anchors] == [first, second]
    # The loader leaves the caller transaction open and returns only these rows.
    assert db_session.in_transaction()
    db_session.rollback()


def test_generation_binding_keeps_epoch_high_water_but_excludes_old_calibration(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="generation-binding",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    first = open_mdt_source_connection(
        db_session, **identity, now=now + timedelta(seconds=2),
    )
    first_args = {**identity, "source_generation_id": first["generation_id"]}
    old_anchor_challenge = issue_mdt_clock_challenge(
        db_session, **first_args, now=now + timedelta(seconds=3),
    )
    acknowledge_mdt_clock_challenge(
        db_session, **first_args, challenge_id=old_anchor_challenge, frame=0,
        now=now + timedelta(seconds=3, milliseconds=10),
    )
    obsolete_pending = issue_mdt_clock_challenge(
        db_session, **first_args, now=now + timedelta(seconds=5),
    )

    # Deliberately use the same server timestamp for replacement and the new
    # challenge: generation identity, not timestamp ordering, isolates them.
    second = open_mdt_source_connection(
        db_session, **identity, now=now + timedelta(seconds=5),
    )
    second_args = {**identity, "source_generation_id": second["generation_id"]}
    new_challenge = issue_mdt_clock_challenge(
        db_session, **second_args, now=now + timedelta(seconds=5),
    )
    with pytest.raises(AppError) as old_generation:
        acknowledge_mdt_clock_challenge(
            db_session, **first_args, challenge_id=obsolete_pending, frame=1,
            now=now + timedelta(seconds=5, milliseconds=10),
        )
    assert old_generation.value.code == "mdt_source_generation_stale"

    with pytest.raises(AppError) as reused_frame:
        acknowledge_mdt_clock_challenge(
            db_session, **second_args, challenge_id=new_challenge, frame=0,
            now=now + timedelta(seconds=5, milliseconds=20),
        )
    assert reused_frame.value.code == "mdt_clock_frame_conflict"
    acknowledged = acknowledge_mdt_clock_challenge(
        db_session, **second_args, challenge_id=new_challenge, frame=1,
        now=now + timedelta(seconds=5, milliseconds=30),
    )
    assert acknowledged.frame == 1
    anchors = load_mdt_clock_anchors(
        db_session, **second_args, now=now + timedelta(seconds=6),
    )
    assert [anchor.frame for anchor in anchors] == [1]
    db_session.rollback()


def test_muted_source_cannot_issue_or_acknowledge_challenge(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="mute",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    challenge = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=2))
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, host_muted=True, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=3),
    )
    with pytest.raises(AppError) as muted:
        acknowledge_mdt_clock_challenge(
            db_session, **identity, challenge_id=challenge, frame=0,
            now=now + timedelta(seconds=4),
        )
    assert muted.value.code == "mdt_source_muted"
    db_session.rollback()


def test_challenges_are_capped_per_epoch_and_expired_rows_are_pruned(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="cap",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    for _ in range(MAX_CLOCK_ANCHORS):
        issue_mdt_clock_challenge(
            db_session, **identity, now=now + timedelta(seconds=2),
        )
    db_session.commit()
    with pytest.raises(AppError) as capped:
        issue_mdt_clock_challenge(
            db_session, **identity, now=now + timedelta(seconds=2),
        )
    assert capped.value.code == "mdt_clock_anchor_limit"
    db_session.rollback()

    # The source remains recording under its 45-second controller lease;
    # stale, unacknowledged rows are removed under the source lock.
    issue_mdt_clock_challenge(
        db_session, **identity, now=now + timedelta(seconds=40),
    )
    count = db_session.scalar(select(func.count()).select_from(MDTClockChallenge).where(
        MDTClockChallenge.source_id == source_id,
        MDTClockChallenge.capture_epoch == recording["capture_epoch"],
    ))
    assert count <= MAX_CLOCK_ANCHORS
    db_session.rollback()


def test_old_high_water_frame_survives_calibration_expiry_but_is_not_loaded(
    db_session, make_user,
):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="high-water",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    first = issue_mdt_clock_challenge(
        db_session, **identity, now=now + timedelta(seconds=2),
    )
    acknowledge_mdt_clock_challenge(
        db_session, **identity, challenge_id=first, frame=100,
        now=now + timedelta(seconds=2, milliseconds=20),
    )
    db_session.commit()

    second = issue_mdt_clock_challenge(
        db_session, **identity, now=now + timedelta(seconds=34),
    )
    with pytest.raises(AppError) as backwards:
        acknowledge_mdt_clock_challenge(
            db_session, **identity, challenge_id=second, frame=1,
            now=now + timedelta(seconds=34, milliseconds=20),
        )
    assert backwards.value.code == "mdt_clock_frame_conflict"
    row = db_session.scalar(select(MDTClockChallenge).where(
        MDTClockChallenge.challenge_id == first,
        MDTClockChallenge.source_id == source_id,
    ))
    assert row is not None and row.frame == 100
    assert load_mdt_clock_anchors(
        db_session, **identity, now=now + timedelta(seconds=34, milliseconds=30),
    ) == ()
    db_session.rollback()


def test_old_capture_epoch_cannot_acknowledge_after_resume(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix="epoch",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    challenge = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=2))
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="pause", now=now + timedelta(seconds=3),
    )
    resumed = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="resume", now=now + timedelta(seconds=4),
    )
    assert resumed["capture_epoch"] != recording["capture_epoch"]
    with pytest.raises(AppError):
        acknowledge_mdt_clock_challenge(
            db_session, **identity, challenge_id=challenge, frame=0,
            now=now + timedelta(seconds=5),
        )
    db_session.rollback()


@pytest.mark.parametrize("elapsed_ms, expected", [(251, "mdt_clock_challenge_expired"), (20, "mdt_clock_challenge_consumed")])
def test_expired_or_consumed_challenge_is_not_reused(db_session, make_user, elapsed_ms, expected):
    owner, room, source_id, controller, recording, now = _setup(
        db_session, make_user, suffix=f"challenge-{elapsed_ms}",
    )
    identity = _identity(owner, room, source_id, controller, recording)
    challenge = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=2))
    if expected == "mdt_clock_challenge_consumed":
        acknowledge_mdt_clock_challenge(
            db_session, **identity, challenge_id=challenge, frame=0,
            now=now + timedelta(seconds=2, milliseconds=10),
        )
    with pytest.raises(AppError) as rejected:
        acknowledge_mdt_clock_challenge(
            db_session, **identity, challenge_id=challenge, frame=1,
            now=now + timedelta(seconds=2, milliseconds=elapsed_ms),
        )
    assert rejected.value.code == expected
    db_session.rollback()


def test_guest_cannot_read_or_ack_another_guest_source_challenge(db_session, make_user):
    owner, room, _host_source_id, _controller, recording, now = _setup(
        db_session, make_user, suffix="cross-source",
    )
    guest_source_id, guest = _guest_source(
        db_session, owner, room, label="one", now=now + timedelta(seconds=2),
    )
    guest_identity = {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": guest_source_id, "capture_epoch": recording["capture_epoch"],
        "guest": guest,
    }
    challenge = issue_mdt_clock_challenge(
        db_session, **guest_identity, now=now + timedelta(seconds=3),
    )
    other_source_id, other_guest = _guest_source(
        db_session, owner, room, label="two", now=now + timedelta(seconds=4),
    )
    other_identity = {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": other_source_id, "capture_epoch": recording["capture_epoch"],
        "guest": other_guest,
    }
    with pytest.raises(AppError) as hidden:
        acknowledge_mdt_clock_challenge(
            db_session, **other_identity, challenge_id=challenge, frame=0,
            now=now + timedelta(seconds=5),
        )
    assert hidden.value.code == "mdt_clock_challenge_not_found"
    assert db_session.scalar(select(MDTClockChallenge).where(
        MDTClockChallenge.challenge_id == challenge,
        MDTClockChallenge.source_id == other_source_id,
    )) is None
    db_session.rollback()
