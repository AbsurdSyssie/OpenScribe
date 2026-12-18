"""Optimistic, owner-only agenda lifecycle operations."""
from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import User, utcnow
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.models_mdt_automation import MDTGenerationIntent
from app.models_mdt_control import MDTControlState
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.services.mdt_rooms import _meeting_scope, _assert_agenda_edit_allowed, _agenda_item_response


def _discussed_patient_ids(db: Session, *, owner_id: UUID, transcript_id: UUID,
                           meeting_id: UUID, patient_ids: set[UUID]) -> set[UUID]:
    """Derive discussion only from saved, nonblank assigned speech."""
    if not patient_ids:
        return set()
    # Import the established owner-decryption and assignment validators. Text
    # stays server-side; the API exposes only per-patient booleans.
    from app.services.mdt_assignments import (
        _initial_assignment_seed, _latest,
    )
    from app.services.mdt_results import read_mdt_transcription_result
    discussed: set[UUID] = set()
    results = db.scalars(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.transcript_id == transcript_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    ).order_by(MDTTranscriptionResult.created_at, MDTTranscriptionResult.id))
    for row in results:
        result = read_mdt_transcription_result(
            db, actor_user_id=owner_id, transcript_id=transcript_id,
            meeting_id=meeting_id, result_id=row.id, include_assignment_seed=True,
        )
        _revision, ranges = _latest(
            db, owner_id=owner_id, result_id=row.id, text=result["text"], lock=False,
            initial=_initial_assignment_seed(result.get("assignment_seed"), result["text"]),
        )
        for part in ranges:
            if part.label in patient_ids and result["text"][part.start:part.end].strip():
                discussed.add(part.label)
        if discussed == patient_ids:
            break
    return discussed


def reorder_mdt_agenda(db: Session, owner: User, *, transcript_id: UUID,
                       patient_ids: list[UUID], expected_revision: int) -> dict[str, object]:
    if len(set(patient_ids)) != len(patient_ids):
        raise AppError(422, "mdt_agenda_order_invalid", "Agenda order must contain unique patient IDs")
    try:
        _root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.status != "open":
            raise AppError(409, "mdt_room_closed", "Closed meetings cannot change the agenda")
        _assert_agenda_edit_allowed(db, meeting_id=meeting.id, patient_id=None)
        if expected_revision != meeting.agenda_revision:
            raise AppError(409, "mdt_agenda_stale", "Agenda changed. Refresh and try again")
        rows = list(db.scalars(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).order_by(MDTPatientAgendaEntry.position, MDTPatientAgendaEntry.id)
          .with_for_update().execution_options(populate_existing=True)))
        current_ids = {row.id for row in rows}
        if len(patient_ids) != len(rows) or set(patient_ids) != current_ids:
            raise AppError(409, "mdt_agenda_membership_changed", "Agenda order must include every current patient exactly once")
        by_id = {row.id: row for row in rows}
        temporary_base = (max((row.position for row in rows), default=0) + len(rows) + 1)
        for index, patient_id in enumerate(patient_ids):
            by_id[patient_id].position = temporary_base + index
        db.flush()
        for position, patient_id in enumerate(patient_ids, start=1):
            by_id[patient_id].position = position
        meeting.agenda_revision += 1
        meeting.updated_at = utcnow()
        db.flush()
        result = {"agenda_revision": meeting.agenda_revision,
                  "items": [_agenda_item_response(db, owner=owner, row=by_id[patient_id]) for patient_id in patient_ids]}
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def set_mdt_patient_deferred(db: Session, owner: User, *, transcript_id: UUID,
                             patient_id: UUID, deferred: bool,
                             expected_revision: int) -> dict[str, object]:
    if type(deferred) is not bool:
        raise AppError(422, "validation_error", "Deferral value must be boolean")
    try:
        _root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.status != "open":
            raise AppError(409, "mdt_room_closed", "Closed meetings cannot change the agenda")
        _assert_agenda_edit_allowed(db, meeting_id=meeting.id, patient_id=patient_id)
        if expected_revision != meeting.agenda_revision:
            raise AppError(409, "mdt_agenda_stale", "Agenda changed. Refresh and try again")
        row = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")
        if row.deferred != deferred:
            row.deferred = deferred
            row.updated_at = utcnow()
            meeting.agenda_revision += 1
            meeting.updated_at = row.updated_at
        result = {"agenda_revision": meeting.agenda_revision, "patient": _agenda_item_response(db, owner=owner, row=row)}
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def delete_mdt_patient(db: Session, owner: User, *, transcript_id: UUID,
                       patient_id: UUID) -> None:
    """Remove only entries with no historical or clinical references."""
    try:
        _root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.status != "open":
            raise AppError(409, "mdt_room_closed", "Closed meetings cannot change the agenda")
        _assert_agenda_edit_allowed(db, meeting_id=meeting.id, patient_id=patient_id)
        row = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")

        timeline = db.get(MDTSelectionTimeline, meeting.id)
        referenced_switch = db.scalar(select(MDTPatientSwitchEvent.id).where(
            MDTPatientSwitchEvent.meeting_id == meeting.id,
            MDTPatientSwitchEvent.selected_patient_id == row.id,
        ).limit(1))
        snapshot = db.scalar(select(MDTPatientSourceSnapshot.id).where(
            MDTPatientSourceSnapshot.meeting_id == meeting.id,
            MDTPatientSourceSnapshot.patient_id == row.id,
        ).limit(1))
        intent = db.scalar(select(MDTGenerationIntent.id).where(
            MDTGenerationIntent.meeting_id == meeting.id,
            MDTGenerationIntent.patient_id == row.id,
        ).limit(1))
        discussed = row.id in _discussed_patient_ids(
            db, owner_id=owner.id, transcript_id=transcript_id,
            meeting_id=meeting.id, patient_ids={row.id},
        )
        if ((timeline is not None and timeline.selected_patient_id == row.id)
                or referenced_switch is not None or snapshot is not None or intent is not None or discussed):
            raise AppError(409, "mdt_patient_in_use", "This patient has discussion history or saved work and cannot be removed")
        db.delete(row)
        meeting.agenda_revision += 1
        meeting.updated_at = utcnow()
        db.commit()
    except Exception:
        db.rollback()
        raise
