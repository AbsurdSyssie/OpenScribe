"""Host-owned persistence for the MDT patient-selection timeline."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import User
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.models_mdt_automation import MDTGenerationIntent
from app.services.mdt_assignment_ranges import (
    AssignmentStatus,
    CaptureAssignment,
    PatientSwitch,
    resolve_capture_interval_assignment,
)
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_rooms import _meeting_scope
from app.services.team_transfer import assert_owner_transfer_admission_open

UTC = timezone.utc
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)


def _utc(value: datetime | None = None) -> datetime:
    result = value or datetime.now(UTC)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("MDT timeline timestamps must be timezone-aware")
    return result.astimezone(UTC)


def _owner_meeting(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                   meeting_id: UUID, lock: bool) -> tuple[object, MDTMeeting]:
    owner = db.get(User, actor_user_id)
    if owner is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=lock)
    if meeting.id != meeting_id or root.owner_user_id != actor_user_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return root, meeting


def _selection_projection(meeting_id: UUID, state: MDTSelectionTimeline | None) -> dict[str, object]:
    return {
        "meeting_id": meeting_id,
        "selection_known": state is not None,
        "selected_patient_id": state.selected_patient_id if state is not None else None,
        "selected_at": state.last_event_at if state is not None else None,
        "event_order": state.last_event_order if state is not None else None,
        "revision": state.revision if state is not None else 0,
        "undo_deadline_at": None, "undo_switch_revision": None, "departed_patient_id": None,
    }


def read_mdt_selection(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                       meeting_id: UUID) -> dict[str, object]:
    """Read the current host selection; known-null means deliberate no-patient."""
    _root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, lock=False,
    )
    state = db.get(MDTSelectionTimeline, meeting.id)
    projection = _selection_projection(meeting.id, state)
    if state is not None and state.last_event_order > 1:
        latest = db.scalar(select(MDTPatientSwitchEvent).where(
            MDTPatientSwitchEvent.meeting_id == meeting.id,
            MDTPatientSwitchEvent.event_order == state.last_event_order,
        ))
        previous = db.scalar(select(MDTPatientSwitchEvent).where(
            MDTPatientSwitchEvent.meeting_id == meeting.id,
            MDTPatientSwitchEvent.event_order == state.last_event_order - 1,
        ))
        now = _utc()
        if (latest is not None and latest.undone_at is None and latest.undo_revision is None
                and previous is not None and previous.selected_patient_id is not None
                and now <= _utc(latest.selected_at) + timedelta(seconds=30)):
            projection.update({
                "departed_patient_id": previous.selected_patient_id,
                "undo_switch_revision": state.revision,
                "undo_deadline_at": _utc(latest.selected_at) + timedelta(seconds=30),
            })
    return projection


def select_mdt_patient(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                       meeting_id: UUID, controller_epoch: int,
                       selected_patient_id: UUID | None,
                       now: datetime | None = None,
                       expected_revision: int | None = None) -> dict[str, object]:
    """Persist a patient or deliberate No patient selected switch.

    Selecting before capture starts is valid and establishes the known initial
    state. The caller owns the transaction; the returned event is not committed
    here. Same-time events receive distinct increasing orders.
    """
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
        controller_epoch=controller_epoch, now=now,
    )
    root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, lock=True,
    )
    if meeting.status != "open":
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    assert_owner_transfer_admission_open(db, owner_user_id=root.owner_user_id)

    state = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    current_revision = state.revision if state is not None else 0
    if expected_revision is not None and expected_revision != current_revision:
        raise AppError(409, "mdt_selection_stale", "Patient selection changed. Refresh the meeting and try again")
    if selected_patient_id is not None:
        patient = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == selected_patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if patient is None:
            raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")

    # Sample after every lock, including the optional patient row. A backwards
    # wall clock is rejected; an equal timestamp is disambiguated by event_order.
    selected_at = _utc(now)
    if root.retention_expires_at <= selected_at:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # The controller row is already locked by assert_mdt_host_controller.
    # Recheck its expiry at the final timestamp sampled after timeline/patient
    # locks, so time spent waiting on those locks cannot authorize a stale edit.
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).execution_options(populate_existing=True))
    if (control is None or control.controller_epoch != controller_epoch
            or control.host_lease_expires_at is None or control.host_lease_expires_at <= selected_at):
        raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
    if state is not None and selected_at < state.last_event_at:
        raise AppError(409, "mdt_timeline_clock_regressed", "Patient selection time moved backwards")
    if state is not None and state.selected_patient_id == selected_patient_id:
        return _selection_projection(meeting.id, state)
    event_order = (state.last_event_order + 1) if state is not None else 1
    revision = current_revision + 1
    prior_patient_id = state.selected_patient_id if state is not None else None
    db.add(MDTPatientSwitchEvent(
        id=uuid4(), meeting_id=meeting.id, selected_patient_id=selected_patient_id,
        selected_at=selected_at, event_order=event_order,
    ))
    if selected_patient_id is not None:
        db.query(MDTGenerationIntent).filter(
            MDTGenerationIntent.meeting_id == meeting.id,
            MDTGenerationIntent.patient_id == selected_patient_id,
            MDTGenerationIntent.state.in_(("pending", "waiting")),
        ).update({"state": "cancelled", "reason": "patient_reselected", "updated_at": selected_at}, synchronize_session=False)
    if prior_patient_id is not None:
        db.add(MDTGenerationIntent(
            id=uuid4(), meeting_id=meeting.id, patient_id=prior_patient_id,
            switch_revision=revision, capture_interval_order=event_order,
            due_at=selected_at + timedelta(seconds=30), state="pending", reason=None,
            created_at=selected_at, updated_at=selected_at,
        ))
    if state is None:
        state = MDTSelectionTimeline(
            meeting_id=meeting.id, selected_patient_id=selected_patient_id,
            last_event_at=selected_at, last_event_order=event_order, revision=revision,
            updated_at=selected_at,
        )
        db.add(state)
    else:
        state.selected_patient_id = selected_patient_id
        state.last_event_at = selected_at
        state.last_event_order = event_order
        state.revision = revision
        state.updated_at = selected_at
    db.flush()
    projection = _selection_projection(meeting.id, state)
    if prior_patient_id is not None:
        projection.update({"undo_deadline_at": selected_at + timedelta(seconds=30),
                           "undo_switch_revision": revision,
                           "departed_patient_id": prior_patient_id})
    return projection


def undo_mdt_patient_switch(db: Session, *, actor_user_id: UUID, transcript_id: UUID,
                            meeting_id: UUID, controller_epoch: int,
                            expected_revision: int, now: datetime | None = None) -> dict[str, object]:
    """Correct the latest patient switch during its short undo window."""
    assert_mdt_host_controller(db, actor_user_id=actor_user_id, transcript_id=transcript_id,
                               meeting_id=meeting_id, controller_epoch=controller_epoch, now=now)
    root, meeting = _owner_meeting(db, actor_user_id=actor_user_id, transcript_id=transcript_id,
                                   meeting_id=meeting_id, lock=True)
    timeline = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    current = _utc(now)
    if timeline is None or timeline.revision != expected_revision or expected_revision <= 1:
        raise AppError(409, "mdt_switch_undo_stale", "This patient switch can no longer be undone")
    event = db.scalar(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting.id,
        MDTPatientSwitchEvent.event_order == expected_revision,
    ).with_for_update())
    if event is None or event.undone_at is not None or current > _utc(event.selected_at) + timedelta(seconds=30):
        raise AppError(409, "mdt_switch_undo_expired", "The patient switch undo window has expired")
    if event.undo_revision is not None:
        raise AppError(409, "mdt_switch_undo_invalid", "A correction cannot be undone")
    previous = db.scalar(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting.id,
        MDTPatientSwitchEvent.event_order == expected_revision - 1,
    ))
    if previous is None or previous.selected_patient_id is None:
        raise AppError(409, "mdt_switch_undo_invalid", "This selection cannot be undone")
    intent = db.scalar(select(MDTGenerationIntent).where(
        MDTGenerationIntent.meeting_id == meeting.id,
        MDTGenerationIntent.patient_id == previous.selected_patient_id,
        MDTGenerationIntent.switch_revision == expected_revision,
    ).with_for_update())
    if intent is not None and intent.state in {"claimed", "completed"}:
        raise AppError(409, "mdt_switch_undo_claimed", "Generation has already started for this patient")
    event.undone_at = current
    event.undo_revision = expected_revision + 1
    if intent is not None:
        intent.state = "cancelled"
        intent.reason = "switch_undone"
        intent.updated_at = current
    # The session is configured with autoflush=False; projection must observe
    # the corrected event before reading the saved selection history.
    db.flush()
    from app.services.mdt_assignments import reconcile_mdt_provisional_assignments_after_undo
    reconcile_mdt_provisional_assignments_after_undo(
        db, actor_user_id=actor_user_id, transcript_id=root.id,
        meeting_id=meeting.id, switch_at=event.selected_at, undone_at=current,
    )
    correction_order = timeline.last_event_order + 1
    db.add(MDTPatientSwitchEvent(
        id=uuid4(), meeting_id=meeting.id,
        selected_patient_id=previous.selected_patient_id,
        selected_at=current, event_order=correction_order, undo_revision=expected_revision,
    ))
    timeline.selected_patient_id = previous.selected_patient_id
    timeline.last_event_at = current
    timeline.last_event_order = correction_order
    timeline.revision += 1
    timeline.updated_at = current
    db.flush()
    return _selection_projection(meeting.id, timeline)


def _epoch_milliseconds(value: datetime) -> int:
    delta = _utc(value) - _EPOCH
    return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000


def _needs_assignment(reason: str) -> CaptureAssignment:
    return CaptureAssignment(AssignmentStatus.needs_assignment, reason=reason)


def resolve_mdt_capture_interval(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    start_at: datetime,
    end_at: datetime,
    timing_verified: bool,
) -> CaptureAssignment:
    """Project a verified UTC interval through the persisted switch history.

    Source and switch timestamps must share the server UTC clock domain.
    Conversion to M4A's millisecond timeline is conservative: when a switch
    shares a millisecond bucket with a non-equal interval boundary, timing is
    ambiguous and the turn remains needs-assignment.
    """
    _root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id, lock=True,
    )
    if type(timing_verified) is not bool or timing_verified is not True:
        return _needs_assignment("timing_unverified")
    if not isinstance(start_at, datetime) or not isinstance(end_at, datetime):
        return _needs_assignment("timing_unverified")
    try:
        start_utc, end_utc = _utc(start_at), _utc(end_at)
    except (AttributeError, TypeError, ValueError):
        return _needs_assignment("timing_unverified")
    if end_utc <= start_utc:
        return _needs_assignment("invalid_interval")

    timeline = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting.id,
    ).with_for_update().execution_options(populate_existing=True))
    events = list(db.scalars(select(MDTPatientSwitchEvent).where(
        MDTPatientSwitchEvent.meeting_id == meeting.id,
    ).order_by(MDTPatientSwitchEvent.event_order, MDTPatientSwitchEvent.id)))
    previous_time: datetime | None = None
    previous_order = 0
    expected_order = 1
    switches: list[PatientSwitch] = []
    start_ms, end_ms = _epoch_milliseconds(start_utc), _epoch_milliseconds(end_utc)
    for event in events:
        if event.undone_at is not None:
            expected_order += 1
            previous_order, previous_time = event.event_order, _utc(event.selected_at)
            continue
        event_time = _utc(event.selected_at)
        if event.event_order != expected_order:
            return _needs_assignment("timeline_event_gap")
        if event.event_order <= previous_order or (previous_time is not None and event_time < previous_time):
            return _needs_assignment("timeline_clock_regressed")
        previous_order, previous_time = event.event_order, event_time
        expected_order += 1
        event_ms = _epoch_milliseconds(event_time)
        if ((event_ms == start_ms and event_time != start_utc)
                or (event_ms == end_ms and event_time != end_utc)):
            return _needs_assignment("timing_precision_ambiguous")
        switches.append(PatientSwitch(event_ms, event.event_order, event.selected_patient_id))

    if not events and timeline is not None:
        return _needs_assignment("timeline_state_mismatch")
    if events and (
        timeline is None
        or timeline.last_event_order != events[-1].event_order
        or _utc(timeline.last_event_at) != _utc(events[-1].selected_at)
        or timeline.selected_patient_id != events[-1].selected_patient_id
    ):
        return _needs_assignment("timeline_state_mismatch")

    return resolve_capture_interval_assignment(
        start_ms, end_ms,
        initial_patient_id=None,
        initial_selection_known=False,
        switches=switches,
        timing_verified=True,
    )
