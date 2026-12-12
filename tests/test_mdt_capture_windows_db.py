"""Real database lifecycle contracts for MDT capture-window evidence."""
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from time import sleep
from uuid import uuid4

import pytest
from app.errors import AppError
from app.models_mdt import MDTMeeting
from app.models_mdt_source_connection import MDTSourceConnection
from app.models_mdt_control import MDTControlState
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_capture import MDTSource
from app.models import Transcript
from app.services.mdt_capture import set_mdt_source_mute
from app.services.mdt_control import acquire_host_controller, enforce_mdt_room_liveness, transition_capture
from app.services.mdt_capture_windows import complete_capture_window
from app.services.mdt_capture_windows import close_capture_windows
from app.services.mdt_source_connections import open_mdt_source_connection
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from tests.test_mdt_ingestion import _accept, _seed_clock_anchors, _setup


def _scope(owner, room, source_id, started):
    return {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": source_id, "capture_epoch": started["capture_epoch"],
        "actor_user_id": owner.id, "controller_epoch": started["controller_epoch"],
    }


def _complete(db, owner, room, source_id, started, generation_id, receipt, *, now, **overrides):
    args = {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": source_id, "capture_epoch": started["capture_epoch"],
        "generation_id": generation_id, "last_receipt_id": receipt.id,
        "sequence_no": receipt.sequence_no,
        "source_sample_end": receipt.first_sample_offset + receipt.sample_count,
        "final_frame": max(span["timeline_end_frame"] for span in receipt.timing_spans_json),
        "actor_user_id": owner.id, "controller_epoch": started["controller_epoch"],
        "now": now,
    }
    args.update(overrides)
    return complete_capture_window(db, **args)


def test_real_accept_completion_duplicate_retry_and_late_audio_fence(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-completion",
    )
    scope = _scope(owner, room, source_id, started)
    opened = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=4))
    _seed_clock_anchors(db_session, owner, room, source_id, started, now + timedelta(seconds=4),
                        source_generation_id=opened["generation_id"])
    receipt, job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x61\x00" * 16_000,
        timeline_start=0, require_verified_timing=True,
        source_generation_id=opened["generation_id"], now=now + timedelta(seconds=9),
    )
    assert not duplicate
    assert receipt.capture_window_id == opened["generation_id"]
    window = db_session.get(MDTCaptureWindow, opened["generation_id"])
    assert window.last_receipt_id == receipt.id
    assert job.status.value == "queued"
    with pytest.raises(AppError) as backward_completion:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=8))
    assert backward_completion.value.code == "mdt_clock_regression"
    with pytest.raises(IntegrityError) as wrong_epoch:
        with db_session.begin_nested():
            db_session.execute(text("""
                UPDATE mdt_audio_receipts SET capture_epoch = capture_epoch + 1 WHERE id = :receipt_id
            """), {"receipt_id": receipt.id})
    assert wrong_epoch.value.orig.diag.constraint_name == "fk_mdt_audio_receipts_window_scope"

    with pytest.raises(AppError) as wrong_receipt:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=10), last_receipt_id=uuid4())
    assert wrong_receipt.value.code == "mdt_capture_completion_stale"
    with pytest.raises(AppError) as wrong_generation:
        _complete(db_session, owner, room, source_id, started, uuid4(), receipt,
                  now=now + timedelta(seconds=10))
    assert wrong_generation.value.code == "mdt_source_generation_stale"
    with pytest.raises(AppError) as wrong_sequence:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=10), sequence_no=1)
    assert wrong_sequence.value.code == "mdt_capture_completion_stale"
    with pytest.raises(AppError) as wrong_sample_end:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=10), source_sample_end=15_999)
    assert wrong_sample_end.value.code == "mdt_capture_completion_stale"
    with pytest.raises(AppError) as wrong_frame:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=10), final_frame=15_999)
    assert wrong_frame.value.code == "mdt_capture_completion_stale"
    original_last_receipt_id = window.last_receipt_id
    window.last_receipt_id = uuid4()
    db_session.flush()
    with pytest.raises(AppError) as dangling_pointer:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=10))
    assert dangling_pointer.value.code == "mdt_capture_completion_stale"
    window.last_receipt_id = original_last_receipt_id
    db_session.flush()

    completed = _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                          now=now + timedelta(seconds=10))
    assert completed == {
        "source_generation_id": opened["generation_id"],
        "finalization_outcome": "confirmed", "duplicate": False,
    }
    retried = _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                        now=now + timedelta(seconds=11))
    assert retried["duplicate"] is True
    with pytest.raises(AppError) as late_audio:
        _accept(db_session, owner, room, source_id, started, b"\x62\x00" * 16_000,
                sequence=1, offset=16_000, timeline_start=16_000,
                require_verified_timing=True, source_generation_id=opened["generation_id"],
                now=now + timedelta(seconds=12))
    assert late_audio.value.code == "mdt_source_generation_stale"
    replacement = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                             now=now + timedelta(seconds=13))
    assert replacement["generation_id"] != opened["generation_id"]
    with pytest.raises(AppError) as replaced_completion:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"], receipt,
                  now=now + timedelta(seconds=14))
    assert replaced_completion.value.code == "mdt_source_generation_stale"
    db_session.rollback()


def test_completion_with_no_accepted_audio_is_not_confirmed(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-empty-completion",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    with pytest.raises(AppError) as empty:
        complete_capture_window(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source_id, capture_epoch=started["capture_epoch"],
            generation_id=opened["generation_id"], last_receipt_id=uuid4(), sequence_no=0,
            source_sample_end=1, final_frame=1, actor_user_id=owner.id,
            controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=5),
        )
    assert empty.value.code == "mdt_capture_completion_empty"
    assert db_session.get(MDTCaptureWindow, opened["generation_id"]).finalization_outcome is None
    db_session.rollback()


def test_pause_stop_mute_and_controller_replacement_close_source_windows(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-control-barriers",
    )
    scope = _scope(owner, room, source_id, started)
    opened = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=4))
    paused = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        action="pause", now=now + timedelta(seconds=5),
    )
    window = db_session.get(MDTCaptureWindow, opened["generation_id"])
    assert window.terminal_reason == "paused" and window.finalization_outcome == "incomplete"
    resumed = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        action="resume", now=now + timedelta(seconds=6),
    )
    scope["capture_epoch"] = resumed["capture_epoch"]
    replacement = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=7))
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, host_muted=True, actor_user_id=owner.id,
        controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=8),
    )
    assert db_session.get(MDTCaptureWindow, replacement["generation_id"]).terminal_reason == "muted"
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, host_muted=False, actor_user_id=owner.id,
        controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=9),
    )
    next_window = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=10))
    _new_control = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now + timedelta(seconds=11),
    )
    assert db_session.get(MDTCaptureWindow, next_window["generation_id"]).terminal_reason == "paused"
    with pytest.raises(AppError):
        transition_capture(
            db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
            action="stop", now=now + timedelta(seconds=12),
        )
    db_session.rollback()


def test_lease_expiry_uses_lease_boundary_and_separate_observation(db_session, make_user, make_stt_config,
                                                                   make_stt_selection, monkeypatch):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-lease-expiry",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == room["meeting_id"]))
    lease_boundary = state.host_lease_expires_at
    observed = lease_boundary + timedelta(seconds=2)
    enforce_mdt_room_liveness(db_session, transcript_id=room["transcript_id"],
                              meeting_id=room["meeting_id"], now=observed)
    window = db_session.get(MDTCaptureWindow, opened["generation_id"])
    assert window.ended_at == lease_boundary
    assert window.end_observed_at == observed
    assert window.terminal_reason == "lease_expired"
    db_session.rollback()


def test_stop_closes_window_without_confirming_the_tail(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-stop",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        action="stop", now=now + timedelta(seconds=5),
    )
    window = db_session.get(MDTCaptureWindow, opened["generation_id"])
    assert window.terminal_reason == "stopped"
    assert window.finalization_outcome == "incomplete"
    db_session.rollback()


def test_legacy_windowless_generation_accepts_null_binding_but_stays_unknown(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-legacy-active",
    )
    meeting = db_session.get(MDTMeeting, room["meeting_id"])
    meeting.capture_coverage_version = None
    generation_id = uuid4()
    db_session.add(MDTSourceConnection(
        source_id=source_id, meeting_id=room["meeting_id"], generation_id=generation_id,
        capture_epoch=started["capture_epoch"], activated_at=now + timedelta(seconds=3),
        previous_activated_at=None, first_timeline_frame=0, next_sequence_no=0,
        next_sample_offset=0,
    ))
    db_session.flush()
    _seed_clock_anchors(db_session, owner, room, source_id, started, now + timedelta(seconds=3),
                        source_generation_id=generation_id)
    receipt, _job, _duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x67\x00" * 16_000,
        timeline_start=0, require_verified_timing=True, source_generation_id=generation_id,
        now=now + timedelta(seconds=8),
    )
    assert receipt.capture_window_id is None and meeting.capture_coverage_version is None
    with pytest.raises(AppError) as unavailable:
        _complete(db_session, owner, room, source_id, started, generation_id, receipt,
                  now=now + timedelta(seconds=9))
    assert unavailable.value.code == "mdt_source_generation_stale"
    db_session.rollback()


def test_legacy_reconnect_keeps_unknown_marker(db_session, make_user, make_stt_config,
                                               make_stt_selection, monkeypatch):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-legacy-reconnect",
    )
    db_session.get(MDTMeeting, room["meeting_id"]).capture_coverage_version = None
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    assert db_session.get(MDTMeeting, room["meeting_id"]).capture_coverage_version is None
    assert db_session.get(MDTCaptureWindow, opened["generation_id"]) is not None
    db_session.rollback()


def test_capacity_rejection_preserves_active_window(db_session, make_user, make_stt_config,
                                                     make_stt_selection, monkeypatch):
    from app.services.mdt_capture_windows import MAX_CAPTURE_WINDOWS_PER_MEETING

    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-capacity",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    active = db_session.get(MDTCaptureWindow, opened["generation_id"])
    boundary = now + timedelta(seconds=5)
    db_session.add_all([
        MDTCaptureWindow(
            id=uuid4(), transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source_id, capture_epoch=started["capture_epoch"], authorized_at=boundary,
            ended_at=boundary + timedelta(seconds=1), end_observed_at=boundary + timedelta(seconds=1),
            terminal_reason="paused", finalization_outcome="incomplete", clock_regressed=False,
        ) for _ in range(MAX_CAPTURE_WINDOWS_PER_MEETING - 1)
    ])
    db_session.flush()
    with pytest.raises(AppError) as capped:
        open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                   now=now + timedelta(seconds=6))
    assert capped.value.code == "mdt_capture_window_limit"
    db_session.refresh(active)
    assert active.ended_at is None and active.terminal_reason is None
    db_session.rollback()


def test_clock_regression_keeps_real_boundary_and_original_reason(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-clock-regression",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    boundary, observed = now + timedelta(seconds=3), now + timedelta(seconds=8)
    close_capture_windows(db_session, meeting_id=room["meeting_id"], source_id=source_id,
                          reason="lease_expired", ended_at=boundary, observed_at=observed)
    window = db_session.get(MDTCaptureWindow, opened["generation_id"])
    assert window.authorized_at > window.ended_at == boundary
    assert window.end_observed_at == observed and window.terminal_reason == "lease_expired"
    assert window.clock_regressed is True and window.finalization_outcome == "incomplete"
    with pytest.raises(AppError) as completion:
        _complete(db_session, owner, room, source_id, started, opened["generation_id"],
                  SimpleNamespace(id=uuid4(), sequence_no=0, first_sample_offset=0,
                                  sample_count=1, timing_spans_json=[{"timeline_end_frame": 1}]),
                  now=now + timedelta(seconds=9))
    assert completion.value.code == "mdt_capture_window_ended"
    db_session.rollback()


def test_source_and_transcript_retention_roots_cascade_windows(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-source-cascade",
    )
    opened = open_mdt_source_connection(db_session, **_scope(owner, room, source_id, started),
                                       now=now + timedelta(seconds=4))
    db_session.execute(delete(MDTSource).where(MDTSource.id == source_id))
    db_session.flush()
    assert db_session.get(MDTCaptureWindow, opened["generation_id"]) is None
    db_session.rollback()

    owner2, room2, source_id2, started2, _config2, _written2, now2 = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-root-cascade",
    )
    opened2 = open_mdt_source_connection(db_session, **_scope(owner2, room2, source_id2, started2),
                                        now=now2 + timedelta(seconds=4))
    db_session.execute(delete(Transcript).where(Transcript.id == room2["transcript_id"]))
    db_session.flush()
    assert db_session.get(MDTCaptureWindow, opened2["generation_id"]) is None
    db_session.rollback()


@pytest.mark.real_db_connections
def test_independent_completion_and_intake_sessions_serialize_on_source_window(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    from tests.conftest import session_factory_for_test_session

    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-competing-writers",
    )
    scope = _scope(owner, room, source_id, started)
    opened = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=4))
    _seed_clock_anchors(db_session, owner, room, source_id, started, now + timedelta(seconds=4),
                        source_generation_id=opened["generation_id"])
    receipt, _job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x68\x00" * 16_000,
        timeline_start=0, require_verified_timing=True,
        source_generation_id=opened["generation_id"], now=now + timedelta(seconds=9),
    )
    receipt_tail = SimpleNamespace(
        id=receipt.id, sequence_no=receipt.sequence_no,
        first_sample_offset=receipt.first_sample_offset, sample_count=receipt.sample_count,
        timing_spans_json=receipt.timing_spans_json,
    )
    db_session.commit()
    factory = session_factory_for_test_session(db_session)
    barrier = Barrier(2)

    def complete_in_session():
        session = factory()
        try:
            barrier.wait(timeout=10)
            result = _complete(session, owner, room, source_id, started, opened["generation_id"], receipt_tail,
                               now=now + timedelta(seconds=10))
            session.commit()
            return ("confirmed", result)
        except AppError as exc:
            session.rollback()
            return ("rejected", exc.code)
        finally:
            session.close()

    def intake_in_session():
        session = factory()
        try:
            barrier.wait(timeout=10)
            result, _job, _duplicate = _accept(
                session, owner, room, source_id, started, b"\x69\x00" * 16_000,
                sequence=1, offset=16_000, timeline_start=16_000,
                require_verified_timing=True, source_generation_id=opened["generation_id"],
                now=now + timedelta(seconds=10),
            )
            session.commit()
            return ("accepted", result.id)
        except AppError as exc:
            session.rollback()
            return ("rejected", exc.code)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        completion_future = pool.submit(complete_in_session)
        intake_future = pool.submit(intake_in_session)
        completion_result = completion_future.result(timeout=20)
        intake_result = intake_future.result(timeout=20)
    if completion_result[0] == "confirmed":
        assert intake_result == ("rejected", "mdt_source_generation_stale")
    else:
        assert completion_result == ("rejected", "mdt_capture_completion_stale")
        assert intake_result[0] == "accepted"


@pytest.mark.real_db_connections
def test_source_open_rechecks_lease_after_connection_lock_wait(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    from tests.conftest import session_factory_for_test_session

    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="window-open-expiry-wait",
    )
    scope = _scope(owner, room, source_id, started)
    opened = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=4))
    wall_now = datetime.now(timezone.utc)
    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    state.host_lease_expires_at = wall_now + timedelta(seconds=2)
    state.host_last_seen_at = wall_now
    state.updated_at = wall_now
    state.recording_started_at = wall_now - timedelta(seconds=1)
    source = db_session.get(MDTSource, source_id)
    source.updated_at = wall_now - timedelta(seconds=1)
    db_session.commit()

    factory = session_factory_for_test_session(db_session)
    blocker = factory()
    blocker.execute(select(MDTSourceConnection).where(
        MDTSourceConnection.source_id == source_id,
        MDTSourceConnection.meeting_id == room["meeting_id"],
    ).with_for_update())
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered = Event()

    def delayed_open():
        session = factory()
        scalar = session.scalar

        def observe_connection_lock(statement, *args, **kwargs):
            if (getattr(statement, "_for_update_arg", None) is not None
                    and any(column.get("entity") is MDTSourceConnection
                            for column in getattr(statement, "column_descriptions", ()))):
                entered.set()
            return scalar(statement, *args, **kwargs)

        session.scalar = observe_connection_lock
        try:
            open_mdt_source_connection(session, **scope)
            session.commit()
            return None
        except AppError as exc:
            session.rollback()
            return exc.code
        finally:
            session.close()

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(delayed_open)
    assert entered.wait(timeout=5)
    sleep(3)
    blocker.commit()
    blocker.close()
    result = future.result(timeout=10)
    pool.shutdown(wait=True)
    assert result in {"mdt_capture_not_accepting", "mdt_host_controller_stale"}
    current_connection = db_session.scalar(select(MDTSourceConnection).where(
        MDTSourceConnection.source_id == source_id,
        MDTSourceConnection.meeting_id == room["meeting_id"],
    ).execution_options(populate_existing=True))
    assert current_connection.generation_id == opened["generation_id"]
    window_count = db_session.scalar(select(func.count()).select_from(MDTCaptureWindow).where(
        MDTCaptureWindow.meeting_id == room["meeting_id"],
    ))
    assert window_count == 1
    db_session.rollback()
