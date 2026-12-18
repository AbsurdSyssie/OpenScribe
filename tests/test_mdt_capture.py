"""Pure synthetic coverage for MDT capture range validation."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models_mdt_capture import MDTSource
from app.models_mdt_control import MDTControlState
from app.services.mdt_access import (
    approve_waiting_entry,
    authorize_guest,
    create_invitation,
    enter_waiting_room,
    redeem_approval,
    revoke_participant,
)
from app.services.mdt_capture import (
    MDTRosterInput,
    assert_mdt_source_capture_allowed,
    create_mdt_source,
    set_mdt_source_mute,
    validate_mdt_capture_chunk,
)
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_roles import list_roles
from app.services.telehealth_audio import TelehealthSourceSpan


def _spans(*, sample_count: int, start_frame: int = 0) -> tuple[TelehealthSourceSpan, ...]:
    return (TelehealthSourceSpan(0, sample_count, start_frame, start_frame + sample_count),)


def _chunk(**overrides: object):
    args: dict[str, object] = {
        "source_id": uuid4(),
        "capture_epoch": 1,
        "sequence_no": 0,
        "first_sample_offset": 0,
        "pcm16_bytes": b"\x01\x00" * 16_000,
        "timeline_sample_rate": 16_000,
        "spans": _spans(sample_count=16_000),
    }
    args.update(overrides)
    return validate_mdt_capture_chunk(**args)  # type: ignore[arg-type]


def test_valid_pcm_segment_uses_sample_based_duration_and_timeline_mapping() -> None:
    result = _chunk()
    assert result.sample_count == 16_000
    assert result.first_sample_offset == 0
    assert result.gap is None
    assert len(result.spans) == 1


def test_sequence_and_sample_skips_are_reported_as_gap_metadata() -> None:
    result = _chunk(
        sequence_no=4,
        first_sample_offset=32_000,
        spans=_spans(sample_count=16_000, start_frame=40_000),
        previous_sequence_no=1,
        previous_sample_end=16_000,
        previous_timeline_end=24_000,
    )
    assert result.gap is not None
    assert (result.gap.sequence_start, result.gap.sequence_end) == (2, 3)
    assert (result.gap.source_sample_start, result.gap.source_sample_end) == (16_000, 32_000)
    assert (result.gap.timeline_frame_start, result.gap.timeline_frame_end) == (24_000, 40_000)


def test_first_chunk_reports_a_missing_prefix() -> None:
    result = _chunk(
        sequence_no=2,
        first_sample_offset=8_000,
        spans=_spans(sample_count=16_000, start_frame=32_000),
    )
    assert result.gap is not None
    assert (result.gap.sequence_start, result.gap.sequence_end) == (0, 1)
    assert (result.gap.source_sample_start, result.gap.source_sample_end) == (0, 8_000)


def test_cumulative_mapped_duration_distortion_is_bounded_across_spans() -> None:
    spans = (
        TelehealthSourceSpan(0, 8_000, 0, 7_800),
        TelehealthSourceSpan(8_000, 16_000, 7_800, 15_600),
        TelehealthSourceSpan(16_000, 24_000, 15_600, 23_400),
    )
    with pytest.raises(AppError) as exc:
        _chunk(pcm16_bytes=b"\x00\x00" * 24_000, spans=spans)
    assert exc.value.code == "mdt_capture_timing_invalid"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"pcm16_bytes": b"\x00"}, "mdt_capture_audio_invalid"),
        ({"pcm16_bytes": b"\x00\x00" * 480_001}, "mdt_capture_part_too_large"),
        ({"sequence_no": 2, "previous_sequence_no": 2}, "mdt_capture_sequence_conflict"),
        ({"first_sample_offset": 3, "previous_sample_end": 4}, "mdt_capture_sample_overlap"),
        ({"previous_timeline_end": 20_000}, "mdt_capture_timeline_overlap"),
        ({"spans": (TelehealthSourceSpan(0, 8_000, 0, 16_000), TelehealthSourceSpan(8_001, 16_000, 16_001, 24_000))}, "mdt_capture_timing_invalid"),
        ({"spans": (TelehealthSourceSpan(0, 16_000, 0, 15_000),)}, "mdt_capture_timing_invalid"),
    ],
)
def test_invalid_audio_ranges_fail_closed(changes: dict[str, object], code: str) -> None:
    with pytest.raises(AppError) as exc:
        _chunk(**changes)
    assert exc.value.code == code


def _room(db_session, owner, label: str = "source"):
    return create_mdt_meeting(
        db_session, owner, name=f"Synthetic {label}", meeting_date=date(2026, 12, 11),
    )


def _admitted_guest(db_session, owner, room, label: str):
    browser = f"synthetic-browser-{label}"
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
    grant = redeem_approval(db_session, selector=waiting.selector, token=waiting.token,
                            browser_binding=browser)
    authorization = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=grant.selector, token=grant.token, browser_binding=browser,
    )
    return waiting.waiting_entry_id, authorization


def _host_control(db_session, owner, room, now: datetime, *, takeover: bool = False):
    existing = db_session.scalar(select(MDTControlState.id).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    if existing is None:
        from tests.mdt_capture_fixtures import open_room_with_selected_patient
        controller, _patient_id = open_room_with_selected_patient(
            db_session, owner=owner, room=room, now=now,
        )
        return controller
    return acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now, takeover=takeover,
    )


def test_source_creation_and_mute_reject_wrong_room_or_owner(db_session, make_user):
    owner = make_user(email=f"mdt-source-owner-{uuid4()}@example.com")
    other = make_user(email=f"mdt-source-other-{uuid4()}@example.com", team=owner.team)
    room = _room(db_session, owner, "source-right-room")
    other_room = _room(db_session, owner, "source-other-room")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    control = _host_control(db_session, owner, room, now)
    with pytest.raises(AppError) as wrong_owner:
        create_mdt_source(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_kind="host", source_label="Synthetic host mic", actor_user_id=other.id,
            controller_epoch=control["controller_epoch"], now=now,
        )
    assert wrong_owner.value.status_code == 404
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=control["controller_epoch"],
        roster=(MDTRosterInput("Synthetic attendee"),), now=now,
    )
    with pytest.raises(AppError) as wrong_room:
        set_mdt_source_mute(
            db_session, transcript_id=room["transcript_id"], meeting_id=other_room["meeting_id"],
            source_id=source["source_id"], host_muted=True, actor_user_id=owner.id,
            controller_epoch=control["controller_epoch"], now=now,
        )
    assert wrong_room.value.status_code == 404


def test_source_creation_requires_current_host_controller_epoch(db_session, make_user):
    owner = make_user(email=f"mdt-source-epoch-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-epoch")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    old = _host_control(db_session, owner, room, now)
    replacement = _host_control(db_session, owner, room, now + timedelta(seconds=1), takeover=True)
    assert replacement["controller_epoch"] != old["controller_epoch"]
    with pytest.raises(AppError) as stale:
        create_mdt_source(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
            controller_epoch=old["controller_epoch"], now=now + timedelta(seconds=2),
        )
    assert stale.value.code == "mdt_host_controller_stale"


def test_source_capture_gate_rejects_stale_host_controller_epoch(db_session, make_user):
    owner = make_user(email=f"mdt-source-gate-epoch-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-gate-epoch")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller = _host_control(db_session, owner, room, now)
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now,
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    state.controller_epoch += 1
    db_session.commit()
    with pytest.raises(AppError) as stale:
        assert_mdt_source_capture_allowed(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source["source_id"], capture_epoch=started["capture_epoch"],
            actor_user_id=owner.id, controller_epoch=controller["controller_epoch"],
            now=now + timedelta(seconds=2),
        )
    assert stale.value.code == "mdt_host_controller_stale"
    db_session.rollback()


def test_stale_guest_projection_cannot_create_or_send_after_revocation(db_session, make_user):
    owner = make_user(email=f"mdt-source-guest-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-guest")
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room,
    )
    waiting_id, guest = _admitted_guest(db_session, owner, room, "source-one")
    now = datetime.now(timezone.utc)
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic room mic", guest=guest,
        roster=(MDTRosterInput("Synthetic speaker", waiting_id),), now=now,
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting_id,
    )
    db_session.commit()
    with pytest.raises(AppError) as stale_create:
        create_mdt_source(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_kind="participant", source_label="Replacement source", guest=guest, now=now,
        )
    assert stale_create.value.status_code == 404
    with pytest.raises(AppError) as stale_upload:
        assert_mdt_source_capture_allowed(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source["source_id"], capture_epoch=started["capture_epoch"], guest=guest,
            now=now + timedelta(seconds=2),
        )
    assert stale_upload.value.status_code == 404
    # Revocation fences use, but source and roster provenance remain retained.
    assert db_session.get(MDTSource, source["source_id"]) is not None


def test_source_mute_flags_are_independent_and_both_gate_capture(db_session, make_user):
    owner = make_user(email=f"mdt-source-mute-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-mute")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller = _host_control(db_session, owner, room, now)
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now,
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], host_muted=True, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=2),
    )
    with pytest.raises(AppError) as host_muted:
        assert_mdt_source_capture_allowed(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source["source_id"], capture_epoch=started["capture_epoch"],
            actor_user_id=owner.id, controller_epoch=controller["controller_epoch"],
            now=now + timedelta(seconds=2, milliseconds=500),
        )
    assert host_muted.value.code == "mdt_source_muted"
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], participant_muted=True, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=3),
    )
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], host_muted=False, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=4),
    )
    with pytest.raises(AppError) as locally_muted:
        assert_mdt_source_capture_allowed(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source["source_id"], capture_epoch=started["capture_epoch"],
            actor_user_id=owner.id, controller_epoch=controller["controller_epoch"],
            now=now + timedelta(seconds=5),
        )
    assert locally_muted.value.code == "mdt_source_muted"
    db_session.rollback()


def test_mute_noop_is_idempotent_and_real_clock_regression_is_rejected(db_session, make_user):
    owner = make_user(email=f"mdt-source-mute-clock-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-mute-clock")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller = _host_control(db_session, owner, room, now)
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now,
    )
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], host_muted=True, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=2),
    )
    db_session.expire_all()
    changed_at = db_session.get(MDTSource, source["source_id"]).updated_at
    repeated = set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], host_muted=True, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=1),
    )
    assert repeated["host_muted"] is True
    db_session.expire_all()
    assert db_session.get(MDTSource, source["source_id"]).updated_at == changed_at
    with pytest.raises(AppError) as regression:
        set_mdt_source_mute(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source["source_id"], host_muted=False, actor_user_id=owner.id,
            controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=1, milliseconds=500),
        )
    assert regression.value.code == "mdt_clock_regression"
    db_session.rollback()
    db_session.expire_all()
    still_muted = db_session.get(MDTSource, source["source_id"])
    assert still_muted.host_muted is True
    assert still_muted.updated_at == changed_at
    repeated_noop = set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], participant_muted=False, actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now + timedelta(seconds=6),
    )
    assert repeated_noop["host_muted"] is True
    assert repeated_noop["participant_muted"] is False
    db_session.expire_all()
    assert db_session.get(MDTSource, source["source_id"]).updated_at == changed_at
    db_session.rollback()


def test_revoked_source_is_preserved_but_does_not_consume_active_source_cap(
    db_session, make_user, monkeypatch,
):
    owner = make_user(email=f"mdt-source-cap-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-cap")
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    open_room_with_selected_patient(db_session, owner=owner, room=room)
    monkeypatch.setattr("app.services.mdt_capture.MDT_MAX_SOURCES_PER_MEETING", 1)
    first_id, first_guest = _admitted_guest(db_session, owner, room, "cap-one")
    first = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic old source", guest=first_guest,
    )
    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=first_id,
    )
    second_id, second_guest = _admitted_guest(db_session, owner, room, "cap-two")
    second = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic new source", guest=second_guest,
    )
    assert second["source_id"] != first["source_id"]
    assert db_session.get(MDTSource, first["source_id"]).owner_waiting_entry_id == first_id
    assert db_session.get(MDTSource, second["source_id"]).owner_waiting_entry_id == second_id


def test_assert_host_controller_rejection_leaves_commit_and_rollback_to_caller(db_session, make_user):
    owner = make_user(email=f"mdt-source-assert-{uuid4()}@example.com")
    room = _room(db_session, owner, "source-assert")
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller = _host_control(db_session, owner, room, now)
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    lease_expiry = started["host_lease_expires_at"]
    with pytest.raises(AppError) as stale:
        from app.services.mdt_control import assert_mdt_host_controller
        assert_mdt_host_controller(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
            now=lease_expiry + timedelta(seconds=1),
        )
    assert stale.value.code == "mdt_host_controller_stale"
    assert db_session.in_transaction()
    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    assert state.capture_state == "paused"
    db_session.rollback()
    refreshed = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    assert refreshed.capture_state == "recording"
