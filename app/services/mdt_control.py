"""Host controller lease and capture lifecycle for an MDT room.

The service stores operational state only. Every public operation locks the
canonical owner → transcript root → meeting chain before touching control state.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Team, Transcript, User, utcnow, transcript_expiry
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.models_mdt_automation import MDTGenerationIntent
from app.services.mdt_capture_windows import close_capture_windows
from app.services.mdt_rooms import _meeting_scope
from app.services.team_transfer import assert_owner_transfer_admission_open

HOST_LEASE = timedelta(seconds=45)
ABANDONED_ROOM_TIMEOUT = timedelta(minutes=30)


def _now(value: datetime | None = None) -> datetime:
    result = value or datetime.now(timezone.utc)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("MDT control timestamps must be timezone-aware")
    return result.astimezone(timezone.utc)


def _phase_baseline(state: MDTControlState) -> datetime:
    candidates = [state.updated_at, state.host_last_seen_at, state.recording_started_at,
                  state.host_disconnected_at]
    return max(_now(value) for value in candidates if value is not None)


def _effective_phase_now(state: MDTControlState, current: datetime) -> datetime:
    """Keep operational phase timestamps nondecreasing across wall-clock steps."""
    return max(current, _phase_baseline(state))


def _scope(db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
           now: datetime | None) -> tuple[object, object, datetime]:
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    locked_now = _now(now)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return root, meeting, locked_now


def _state(db: Session, meeting_id: UUID, now: datetime) -> MDTControlState:
    row = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        row = MDTControlState(
            id=uuid4(), meeting_id=meeting_id, capture_state="idle",
            controller_epoch=0, created_at=now, updated_at=now,
        )
        db.add(row)
        db.flush()
    return row


def _assert_owner_capture_available(db: Session, *, owner_id: UUID, meeting_id: UUID) -> None:
    """Caller holds owner lock; exclude this room when it is paused for resume."""
    from app.services.capture_activity import assert_no_active_capture

    assert_no_active_capture(db, owner_user_id=owner_id, exclude_mdt_meeting_id=meeting_id)


def _close_for_abandonment(meeting: object, state: MDTControlState, now: datetime) -> None:
    if (
        meeting.status == "open"
        and state.host_disconnected_at is not None
        and now >= state.host_disconnected_at + ABANDONED_ROOM_TIMEOUT
    ):
        meeting.status = "closed"
        meeting.closed_at = now
        meeting.updated_at = max(_now(meeting.updated_at), now)
        state.capture_state = "stopped"
        state.controller_epoch += 1
        state.host_lease_expires_at = None
        state.updated_at = max(_now(state.updated_at), now)


def _detect_disconnect(db: Session, meeting: object, state: MDTControlState, now: datetime) -> bool:
    changed = False
    lease = state.host_lease_expires_at
    if lease is not None and lease <= now:
        state.host_lease_expires_at = None
        state.host_disconnected_at = lease
        if state.capture_state == "recording":
            state.capture_state = "paused"
        if not state.guests_suspended:
            state.guests_suspended = True
            state.revision += 1
        close_capture_windows(
            db, meeting_id=meeting.id, reason="lease_expired",
            ended_at=lease, observed_at=now,
        )
        state.updated_at = max(_now(state.updated_at), now)
        changed = True
    old_status = meeting.status
    _close_for_abandonment(meeting, state, now)
    return changed or meeting.status != old_status


def _projection(meeting: object, state: MDTControlState, *, include_controller_epoch: bool = False) -> dict[str, object]:
    phase = ("closed" if meeting.status == "closed" else
             "preparing" if meeting.is_new_room and meeting.opened_at is None else
             "review" if meeting.review_started_at is not None else
             state.capture_state if state.capture_state in {"recording", "paused"} else "open")
    result: dict[str, object] = {
        "meeting_id": meeting.id,
        "room_status": meeting.status,
        "closed_at": meeting.closed_at,
        "capture_state": state.capture_state,
        "capture_epoch": state.capture_epoch,
        "host_lease_expires_at": state.host_lease_expires_at,
        "host_last_seen_at": state.host_last_seen_at,
        "host_disconnected_at": state.host_disconnected_at,
        "phase": phase,
        "is_new_room": meeting.is_new_room,
        "opened_at": meeting.opened_at,
        "review_started_at": meeting.review_started_at,
        "guests_suspended": state.guests_suspended,
        "revision": max(meeting.revision, state.revision),
    }
    if include_controller_epoch:
        result["controller_epoch"] = state.controller_epoch
    return result


def acquire_host_controller(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                            meeting_id: UUID, now: datetime | None = None,
                            takeover: bool = False) -> dict[str, object]:
    """Acquire/reacquire control. New epochs fence every previous tab."""
    try:
        root, meeting, locked_now = _scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
        )
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        state = _state(db, meeting.id, locked_now)
        current = _now(now) if now is not None else _now()
        current = _effective_phase_now(state, current)
        _detect_disconnect(db, meeting, state, current)
        if meeting.status != "open" or root.retention_expires_at <= current:
            db.commit()
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if meeting.is_new_room or meeting.opened_at is None:
            raise AppError(409, "mdt_meeting_not_open", "Open the meeting before connecting host control")
        if (state.host_lease_expires_at is not None and state.host_lease_expires_at > current
                and not takeover):
            raise AppError(409, "mdt_host_controller_active", "Another host tab currently controls this meeting")
        # A new controller always starts from an acknowledged paused state if
        # capture had been active; transport must synchronize before resume.
        if state.capture_state == "recording":
            close_capture_windows(db, meeting_id=meeting.id, reason="paused", ended_at=current)
            state.capture_state = "paused"
        state.controller_epoch += 1
        state.revision += 1
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(root.retention_expires_at, current + HOST_LEASE)
        state.host_disconnected_at = None
        state.updated_at = max(_now(state.updated_at), current)
        result = _projection(meeting, state, include_controller_epoch=True)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def open_mdt_meeting(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                     meeting_id: UUID, now: datetime | None = None) -> dict[str, object]:
    """Explicitly open preparation and acquire the first host controller."""
    try:
        root, meeting, current = _scope(db, actor_user_id=actor_user_id,
                                      transcript_id=transcript_id, meeting_id=meeting_id, now=now)
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        state = _state(db, meeting.id, current)
        current = _effective_phase_now(state, current)
        _detect_disconnect(db, meeting, state, current)
        if meeting.status != "open" or root.retention_expires_at <= current:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if state.host_lease_expires_at is not None and state.host_lease_expires_at > current:
            raise AppError(409, "mdt_host_controller_active", "Another host tab currently controls this meeting")
        if meeting.is_new_room and meeting.opened_at is None:
            if root.owner_user_id != actor_user_id or root.team_id is None:
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            team = db.get(Team, root.team_id)
            if team is None:
                raise AppError(404, "mdt_room_not_found", "Meeting was not found")
            # The existing unexpired root is the gate: opening never revives an
            # expired root. Snapshot current team policy only on this first open.
            root.retention_days_applied = team.default_retention_days
            root.retention_expires_at = transcript_expiry(team.default_retention_days)
            from app.services.mdt_access import reconcile_invitation_expiry
            reconcile_invitation_expiry(db, meeting_id=meeting.id,
                                        root_expiry=root.retention_expires_at, now=current)
            meeting.is_new_room = False
            meeting.opened_at = current
            meeting.revision += 1
        elif meeting.opened_at is None:
            # Defensive legacy repair: do not reset retention or infer that an
            # idle control row may be reset.
            meeting.opened_at = meeting.created_at
            meeting.is_new_room = False
            meeting.revision += 1
        if state.capture_state == "recording":
            close_capture_windows(db, meeting_id=meeting.id, reason="paused", ended_at=current)
            state.capture_state = "paused"
        state.controller_epoch += 1
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(root.retention_expires_at, current + HOST_LEASE)
        state.host_disconnected_at = None
        state.revision += 1
        state.updated_at = current
        result = _projection(meeting, state, include_controller_epoch=True)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def finish_mdt_discussion(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                          meeting_id: UUID, controller_epoch: int,
                          now: datetime | None = None) -> dict[str, object]:
    """Drain capture into resumable team review without terminally stopping it."""
    try:
        _root, meeting, state, current = _controller_scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        if meeting.is_new_room or meeting.opened_at is None:
            raise AppError(409, "mdt_meeting_not_open", "Open the meeting before finishing discussion")
        if state.capture_state == "stopped":
            raise AppError(409, "mdt_capture_terminal", "Stopped capture cannot return to team review")
        if state.capture_state == "recording":
            close_capture_windows(db, meeting_id=meeting.id, reason="paused", ended_at=current)
        state.capture_state = "paused"
        # Finishing discussion closes the active patient's capture interval.
        # Persist the final boundary and its generation intent in this same
        # transaction so the last patient is not omitted from automation.
        timeline = db.scalar(select(MDTSelectionTimeline).where(
            MDTSelectionTimeline.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if timeline is not None and timeline.selected_patient_id is not None:
            selected_at = max(current, _now(timeline.last_event_at))
            event_order = timeline.last_event_order + 1
            revision = timeline.revision + 1
            db.add(MDTPatientSwitchEvent(
                id=uuid4(), meeting_id=meeting.id, selected_patient_id=None,
                selected_at=selected_at, event_order=event_order,
            ))
            db.add(MDTGenerationIntent(
                id=uuid4(), meeting_id=meeting.id,
                patient_id=timeline.selected_patient_id,
                switch_revision=revision, capture_interval_order=event_order,
                due_at=selected_at, state="pending", reason=None,
                created_at=selected_at, updated_at=selected_at,
            ))
            timeline.selected_patient_id = None
            timeline.last_event_at = selected_at
            timeline.last_event_order = event_order
            timeline.revision = revision
            timeline.updated_at = selected_at
        meeting.review_started_at = current
        meeting.revision += 1
        state.revision += 1
        from app.services.mdt_generation_automation import mark_mdt_generation_intents_due
        mark_mdt_generation_intents_due(db, meeting_id=meeting.id, now=current)
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(_root.retention_expires_at, current + HOST_LEASE)
        state.updated_at = current
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def resume_mdt_discussion(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                          meeting_id: UUID, controller_epoch: int,
                          now: datetime | None = None) -> dict[str, object]:
    """Leave review; recording still requires an explicit capture start."""
    try:
        root, meeting, state, current = _controller_scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        if meeting.review_started_at is None or state.capture_state != "paused":
            raise AppError(409, "mdt_review_not_active", "Meeting is not in team review")
        if state.capture_epoch == 0:
            selection = db.get(MDTSelectionTimeline, meeting.id)
            if selection is None or selection.selected_patient_id is None:
                raise AppError(409, "mdt_patient_selection_required", "Select a patient before resuming the first discussion")
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        _assert_owner_capture_available(db, owner_id=root.owner_user_id, meeting_id=meeting.id)
        meeting.review_started_at = None
        meeting.review_focus_patient_id = None
        meeting.review_focus_revision += 1
        meeting.revision += 1
        state.revision += 1
        state.recording_started_at = None
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(root.retention_expires_at, current + HOST_LEASE)
        state.updated_at = current
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def restore_mdt_guests(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                       meeting_id: UUID, controller_epoch: int,
                       now: datetime | None = None) -> dict[str, object]:
    """Explicitly restore guests after the returning host reviews access."""
    try:
        _root, meeting, state, current = _controller_scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        if state.guests_suspended:
            state.guests_suspended = False
            state.revision += 1
            state.updated_at = current
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def _controller_scope(db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
                      controller_epoch: int, now: datetime | None,
                      commit_disconnect: bool = True,
                      reject_phase_clock_regression: bool = False) -> tuple[object, object, MDTControlState, datetime]:
    root, meeting, locked_now = _scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
    )
    state = _state(db, meeting.id, locked_now)
    wall_current = _now(now) if now is not None else _now()
    baseline = _phase_baseline(state)
    if reject_phase_clock_regression and wall_current < baseline:
        raise AppError(409, "mdt_clock_regression", "Capture control clock moved backwards")
    current = max(wall_current, baseline)
    disconnected = _detect_disconnect(db, meeting, state, current)
    if meeting.status != "open" or root.retention_expires_at <= current:
        if commit_disconnect and (disconnected or meeting.status != "open"):
            db.commit()
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    if controller_epoch != state.controller_epoch or state.host_lease_expires_at is None or state.host_lease_expires_at <= current:
        if commit_disconnect and disconnected:
            db.commit()
        raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
    return root, meeting, state, current


def heartbeat_host_controller(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                              meeting_id: UUID, controller_epoch: int,
                              now: datetime | None = None) -> dict[str, object]:
    try:
        root, meeting, state, current = _controller_scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
            controller_epoch=controller_epoch, now=now,
        )
        assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(root.retention_expires_at, current + HOST_LEASE)
        state.host_disconnected_at = None
        state.updated_at = max(_now(state.updated_at), current)
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def assert_mdt_host_controller(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                               meeting_id: UUID, controller_epoch: int,
                               now: datetime | None = None) -> dict[str, object]:
    """Validate host control without taking transaction ownership.

    The caller retains the canonical room/control locks and decides whether to
    commit or roll back on either success or rejection.
    """
    root, meeting, state, _current = _controller_scope(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch, now=now, commit_disconnect=False,
    )
    return _projection(meeting, state)


def transition_capture(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                       meeting_id: UUID, controller_epoch: int, action: str,
                       expected_selection_revision: int | None = None,
                       require_selection_ack: bool = False,
                       now: datetime | None = None) -> dict[str, object]:
    """Apply explicit start, pause, resume or stop under the current lease."""
    transitions = {
        "start": ("idle", "recording"),
        "pause": ("recording", "paused"),
        "resume": ("paused", "recording"),
        "stop": (("idle", "recording", "paused"), "stopped"),
    }
    if action not in transitions:
        raise AppError(422, "mdt_capture_action_invalid", "Capture action is invalid")
    try:
        root, meeting, state, current = _controller_scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
            controller_epoch=controller_epoch, now=now, reject_phase_clock_regression=True,
        )
        allowed, target = transitions[action]
        if action in {"start", "resume"} and (meeting.is_new_room or meeting.opened_at is None):
            raise AppError(409, "mdt_meeting_not_open", "Open the meeting before starting capture")
        selection = None
        if action in {"start", "resume"} and state.capture_epoch == 0:
            selection = db.scalar(select(MDTSelectionTimeline).where(
                MDTSelectionTimeline.meeting_id == meeting.id,
            ).with_for_update().execution_options(populate_existing=True))
            if require_selection_ack and expected_selection_revision is None:
                raise AppError(409, "mdt_selection_ack_required", "Refresh and acknowledge the patient selection before starting capture")
            current_revision = selection.revision if selection is not None else 0
            if expected_selection_revision is not None and expected_selection_revision != current_revision:
                raise AppError(409, "mdt_selection_stale", "Patient selection changed. Refresh the meeting and try again")
        if action in {"start", "resume"} and state.capture_epoch == 0:
            if selection is None or selection.selected_patient_id is None:
                raise AppError(409, "mdt_patient_selection_required", "Select a patient before starting capture")
        if action in {"start", "resume"} and meeting.review_started_at is not None:
            raise AppError(409, "mdt_review_active", "Resume discussion before starting capture")
        if state.capture_state not in allowed:
            raise AppError(409, "mdt_capture_transition_invalid", "Capture state does not allow this action")
        if target == "recording":
            assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
            _assert_owner_capture_available(db, owner_id=root.owner_user_id, meeting_id=meeting.id)
            state.capture_epoch += 1
            state.recording_started_at = current
        state.capture_state = target
        state.revision += 1
        if action in {"pause", "stop"}:
            close_capture_windows(
                db, meeting_id=meeting.id,
                reason="paused" if action == "pause" else "stopped",
                ended_at=current,
            )
        state.host_last_seen_at = current
        state.host_lease_expires_at = min(root.retention_expires_at, current + HOST_LEASE)
        state.host_disconnected_at = None
        state.updated_at = max(_now(state.updated_at), current)
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def close_mdt_meeting(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                      meeting_id: UUID, controller_epoch: int | None = None,
                      now: datetime | None = None) -> dict[str, object]:
    """Close permanently; an open room requires the current live controller."""
    try:
        root, meeting, locked_now = _scope(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, now=now,
        )
        state = _state(db, meeting.id, locked_now)
        current = _now(now) if now is not None else _now()
        current = _effective_phase_now(state, current)
        if root.retention_expires_at <= current:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if meeting.status == "closed":
            result = _projection(meeting, state)
            db.commit()
            return result
        disconnected = _detect_disconnect(db, meeting, state, current)
        if meeting.status == "closed":
            result = _projection(meeting, state)
            db.commit()
            return result
        if (controller_epoch is None or controller_epoch != state.controller_epoch
                or state.host_lease_expires_at is None or state.host_lease_expires_at <= current):
            if disconnected:
                db.commit()
            raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
        was_open = meeting.status == "open"
        needs_repair = state.capture_state != "stopped" or state.host_lease_expires_at is not None
        if was_open:
            meeting.status = "closed"
            meeting.closed_at = current
            meeting.updated_at = current
        state.capture_state = "stopped"
        close_capture_windows(db, meeting_id=meeting.id, reason="closed", ended_at=current)
        if was_open or needs_repair:
            state.controller_epoch += 1
            state.host_lease_expires_at = None
            state.host_disconnected_at = current
            state.updated_at = current
            state.revision += 1
            meeting.revision += 1
        result = _projection(meeting, state)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def enforce_mdt_room_liveness(db: Session, *, transcript_id: UUID, meeting_id: UUID,
                              now: datetime | None = None) -> dict[str, object]:
    """Apply lease expiry and 30-minute closure before guest access or work.

    Guest authorization and periodic cleanup should call this before granting
    access. A closed or expired room is returned as closed or rejected by the
    caller; no guest credential alone can keep the room alive.
    """
    transcript_hint = db.get(Transcript, transcript_id)
    if transcript_hint is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    owner = db.get(User, transcript_hint.owner_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    state = _state(db, meeting.id, _now(now))
    current = _now(now) if now is not None else _now()
    current = _effective_phase_now(state, current)
    if root.retention_expires_at <= current:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    _detect_disconnect(db, meeting, state, current)
    result = _projection(meeting, state)
    result["host_connected"] = state.host_lease_expires_at is not None and state.host_lease_expires_at > current
    return result


def assert_mdt_capture_acceptance(db: Session, *, transcript_id: UUID, meeting_id: UUID,
                                  capture_epoch: int, now: datetime | None = None) -> dict[str, object]:
    """Gate only new source-receipt acceptance for the current recording epoch.

    Call in the same transaction that accepts the source receipt. This method
    leaves owner/root/meeting/control locks held until the caller commits. It
    does not authorize publication of results from receipts accepted earlier.
    Rejection never commits or rolls back; the caller decides whether to persist
    a liveness pause or roll back its transaction.
    """
    transcript_hint = db.get(Transcript, transcript_id)
    if transcript_hint is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    owner = db.get(User, transcript_hint.owner_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)
    state = _state(db, meeting.id, _now(now))
    current = _now(now) if now is not None else _now()
    current = _effective_phase_now(state, current)
    disconnected = _detect_disconnect(db, meeting, state, current)
    if (root.retention_expires_at <= current or meeting.status != "open"
            or capture_epoch != state.capture_epoch
            or state.host_lease_expires_at is None or state.host_lease_expires_at <= current
            or state.capture_state != "recording"):
        if disconnected or meeting.status != "open":
            db.flush()
        raise AppError(409, "mdt_capture_not_accepting", "MDT capture is not accepting data")
    _assert_owner_capture_available(db, owner_id=root.owner_user_id, meeting_id=meeting.id)
    return _projection(meeting, state)
