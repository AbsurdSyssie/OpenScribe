"""Database contracts for source-local transport generations."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.errors import AppError
from app.models_mdt_capture import MDTAudioReceipt
from app.models_mdt_clock import MDTClockChallenge
from app.models_mdt_source_connection import MDTSourceConnection
from app.services.mdt_capture import create_mdt_source
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_rooms import create_mdt_meeting
from app.services.mdt_source_connections import (
    assert_mdt_source_connection,
    open_mdt_source_connection,
)


def _setup(db_session, make_user, suffix: str):
    owner = make_user(email=f"mdt-source-generation-{suffix}-{uuid4()}@example.com")
    room = create_mdt_meeting(
        db_session, owner, name="Synthetic connection", meeting_date=date(2026, 12, 11),
    )
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)
    controller = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], now=now,
    )
    recording = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    return owner, room, source["source_id"], controller, recording, now


def _open_args(owner, room, source_id, controller, recording):
    return {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": source_id, "capture_epoch": recording["capture_epoch"],
        "actor_user_id": owner.id, "controller_epoch": controller["controller_epoch"],
    }


def _receipt(*, source_id, meeting_id, epoch, sequence, offset, count, created_at,
             timeline_start=100):
    return MDTAudioReceipt(
        id=uuid4(), meeting_id=meeting_id, source_id=source_id, capture_epoch=epoch,
        sequence_no=sequence, first_sample_offset=offset, sample_count=count,
        timeline_sample_rate=16_000,
        timing_spans_json=[{
            "file_start_sample": 0, "file_end_sample": count,
            "timeline_start_frame": timeline_start, "timeline_end_frame": timeline_start + count,
        }],
        timing_evidence_json={"version": 1, "status": "unverified_internal"},
        timing_evidence_fingerprint=None, gap_json=None,
        request_fingerprint="a" * 64, source_audio_size_bytes=count * 2,
        source_audio_duration_seconds=count / 16_000, ingestion_job_id=None,
        created_at=created_at,
    )


def test_open_generation_uses_epoch_receipts_ack_high_water_and_durable_offsets(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(db_session, make_user, "floors")
    db_session.add(_receipt(
        source_id=source_id, meeting_id=room["meeting_id"], epoch=recording["capture_epoch"],
        sequence=0, offset=0, count=200, created_at=now + timedelta(seconds=2),
    ))
    db_session.add(MDTClockChallenge(
        challenge_id=uuid4(), source_id=source_id, meeting_id=room["meeting_id"],
        capture_epoch=recording["capture_epoch"], issued_at=now + timedelta(seconds=2),
        acknowledged_at=now + timedelta(seconds=3), frame=500,
    ))
    db_session.flush()
    opened = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        now=now + timedelta(seconds=4),
    )
    assert opened["first_timeline_frame"] == 501
    assert opened["next_sequence_no"] == 1
    assert opened["next_sample_offset"] == 200
    assert isinstance(opened["generation_id"], type(uuid4()))
    current = assert_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        generation_id=opened["generation_id"], now=now + timedelta(seconds=4),
    )
    assert current.generation_id == opened["generation_id"]
    db_session.rollback()


def test_connection_schema_has_source_primary_key():
    primary_keys = tuple(column.name for column in MDTSourceConnection.__table__.primary_key.columns)
    assert primary_keys == ("source_id",)


def test_last_receipt_positions_follow_epoch_and_sequence_not_timestamps(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(db_session, make_user, "order")
    epoch = recording["capture_epoch"]
    # Receipt time can reflect delayed persistence; ordering is the accepted
    # source sequence within the epoch, then the monotonic global epoch.
    db_session.add_all((
        _receipt(source_id=source_id, meeting_id=room["meeting_id"], epoch=epoch,
                 sequence=0, offset=0, count=100, created_at=now + timedelta(seconds=20)),
        _receipt(source_id=source_id, meeting_id=room["meeting_id"], epoch=epoch,
                 sequence=1, offset=100, count=100, created_at=now + timedelta(seconds=10),
                 timeline_start=200),
    ))
    db_session.flush()
    first_open = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        now=now + timedelta(seconds=30),
    )
    assert first_open["first_timeline_frame"] == 300
    assert first_open["next_sequence_no"] == 2
    assert first_open["next_sample_offset"] == 200

    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="pause", now=now + timedelta(seconds=31),
    )
    resumed = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="resume", now=now + timedelta(seconds=32),
    )
    db_session.add(_receipt(
        source_id=source_id, meeting_id=room["meeting_id"], epoch=resumed["capture_epoch"],
        sequence=0, offset=200, count=100, created_at=now + timedelta(seconds=5),
        timeline_start=400,
    ))
    db_session.flush()
    next_open = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, resumed),
        now=now + timedelta(seconds=33),
    )
    assert next_open["first_timeline_frame"] == 500
    assert next_open["next_sequence_no"] == 1
    assert next_open["next_sample_offset"] == 300
    db_session.rollback()


def test_reconnect_fences_old_generation_and_rejects_backward_activation(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(db_session, make_user, "reconnect")
    first = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        now=now + timedelta(seconds=4),
    )
    second = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        now=now + timedelta(seconds=5),
    )
    with pytest.raises(AppError) as stale:
        assert_mdt_source_connection(
            db_session, **_open_args(owner, room, source_id, controller, recording),
            generation_id=first["generation_id"], now=now + timedelta(seconds=5),
        )
    assert stale.value.code == "mdt_source_generation_stale"
    with pytest.raises(AppError) as backwards:
        open_mdt_source_connection(
            db_session, **_open_args(owner, room, source_id, controller, recording),
            now=now + timedelta(seconds=4, milliseconds=500),
        )
    assert backwards.value.code == "mdt_clock_regression"
    assert second["generation_id"] != first["generation_id"]
    db_session.rollback()


def test_new_capture_epoch_resets_frame_and_sequence_but_keeps_sample_offset(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(db_session, make_user, "epoch")
    db_session.add(_receipt(
        source_id=source_id, meeting_id=room["meeting_id"], epoch=recording["capture_epoch"],
        sequence=0, offset=0, count=320, created_at=now + timedelta(seconds=2),
    ))
    db_session.flush()
    paused = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="pause", now=now + timedelta(seconds=3),
    )
    resumed = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="resume", now=now + timedelta(seconds=4),
    )
    assert resumed["capture_epoch"] == paused["capture_epoch"] + 1
    opened = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, resumed),
        now=now + timedelta(seconds=5),
    )
    assert opened["first_timeline_frame"] == 0
    assert opened["next_sequence_no"] == 0
    assert opened["next_sample_offset"] == 320
    db_session.rollback()


def test_generation_requires_exact_source_scope_and_live_controller(db_session, make_user):
    owner, room, source_id, controller, recording, now = _setup(db_session, make_user, "scope")
    opened = open_mdt_source_connection(
        db_session, **_open_args(owner, room, source_id, controller, recording),
        now=now + timedelta(seconds=4),
    )
    args = _open_args(owner, room, source_id, controller, recording)
    args["actor_user_id"] = uuid4()
    with pytest.raises(AppError):
        assert_mdt_source_connection(
            db_session, **args, generation_id=opened["generation_id"],
            now=now + timedelta(seconds=5),
        )
    db_session.rollback()
