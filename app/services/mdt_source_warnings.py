"""Content-free MDT patient source revision and assignment warning helpers."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_snapshots import MDTPatientSnapshotSegment, MDTPatientSourceSnapshot


def bump_mdt_patient_source_revisions(
    db: Session, *, meeting_id: UUID, patient_ids: list[UUID] | tuple[UUID, ...] | set[UUID],
) -> dict[UUID, int]:
    """Increment each exact same-room patient once, in stable lock order.

    This helper participates in the caller's transaction. Callers already hold
    the canonical room lock and must commit or roll back the revision changes
    with the source assignment mutation.
    """
    selected_ids = sorted(set(patient_ids), key=str)
    if not selected_ids:
        return {}
    rows = list(db.scalars(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.meeting_id == meeting_id,
        MDTPatientAgendaEntry.id.in_(selected_ids),
    ).order_by(MDTPatientAgendaEntry.id).execution_options(
        populate_existing=True,
    ).with_for_update()))
    if len(rows) != len(selected_ids):
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")
    revisions: dict[UUID, int] = {}
    for row in rows:
        row.source_change_revision += 1
        revisions[row.id] = row.source_change_revision
        db.add(row)
    db.flush()
    return revisions


def mark_mdt_assignment_changed_snapshots(
    db: Session, *, meeting_id: UUID, result_id: UUID,
    start: int, end: int, new_patient_id: UUID,
) -> int:
    """Set a sticky warning on saved snapshots overlapping a moved range.

    Stored snapshot ranges and the requested range share the canonical
    Unicode code-point offsets. No content is loaded or decrypted. This sticky
    flag is only for an actual move to another patient; unassignment, No
    patient, and exclusion use the general source revision warning.
    The caller must hold the room lock and commit with its assignment edit.
    """
    if type(start) is not int or type(end) is not int or start < 0 or end <= start:
        raise AppError(422, "mdt_assignment_range_invalid", "Assignment range is invalid")
    if db.scalar(select(MDTPatientAgendaEntry.id).where(
        MDTPatientAgendaEntry.id == new_patient_id,
        MDTPatientAgendaEntry.meeting_id == meeting_id,
    )) is None:
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")

    snapshot_ids_stmt = select(MDTPatientSnapshotSegment.snapshot_id).join(
        MDTPatientSourceSnapshot,
        MDTPatientSourceSnapshot.id == MDTPatientSnapshotSegment.snapshot_id,
    ).where(
        MDTPatientSnapshotSegment.meeting_id == meeting_id,
        MDTPatientSnapshotSegment.result_id == result_id,
        MDTPatientSnapshotSegment.start_offset < end,
        MDTPatientSnapshotSegment.end_offset > start,
    )
    snapshot_ids_stmt = snapshot_ids_stmt.where(
        MDTPatientSourceSnapshot.patient_id != new_patient_id,
    )
    snapshot_ids = sorted(set(db.scalars(snapshot_ids_stmt)), key=str)
    if not snapshot_ids:
        return 0
    snapshots = list(db.scalars(select(MDTPatientSourceSnapshot).where(
        MDTPatientSourceSnapshot.id.in_(snapshot_ids),
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
    ).order_by(MDTPatientSourceSnapshot.id).execution_options(
        populate_existing=True,
    ).with_for_update()))
    changed = 0
    for snapshot in snapshots:
        if not snapshot.patient_assignment_changed:
            snapshot.patient_assignment_changed = True
            db.add(snapshot)
            changed += 1
    db.flush()
    return changed
