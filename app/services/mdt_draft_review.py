"""Room-scoped read-only projections of validated MDT patient drafts."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import GeneratedDocument, GeneratedDocumentGeneratorType, GeneratedDocumentStatus, TemplateMode, User, utcnow
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_capture import MDTSource
from app.models_mdt_deletion import MDTContributionSnapshotWarning
from app.models_mdt_snapshots import MDTPatientSnapshotSegment, MDTPatientSourceSnapshot
from app.services.content_crypto import is_encrypted_envelope
from app.services.mdt_access import AuthorizedGuest, _lock_room
from app.services.mdt_control import enforce_mdt_room_liveness
from app.services.mdt_rooms import _agenda_item_response, _meeting_scope
from app.services.mdt_timeline import read_mdt_selection
from app.services.templates import generated_document_section_text, generated_document_text
from app.services.mdt_recording_coverage import draft_recording_coverage


def _review_scope(db: Session, *, transcript_id: UUID, meeting_id: UUID, patient_id: UUID,
                  owner: User | None, guest: AuthorizedGuest | None):
    """Guest context must come from fresh browser-bound authorization in this transaction."""
    if guest is not None and owner is None and guest.meeting_id == meeting_id and guest.expires_at > utcnow():
        root, meeting, _current = _lock_room(db, transcript_id=transcript_id, meeting_id=meeting_id, now=None)
        if enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)["room_status"] != "open":
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        entry = db.scalar(select(MDTWaitingEntry.id).where(
            MDTWaitingEntry.meeting_id == meeting.id, MDTWaitingEntry.id == guest.waiting_entry_id,
            MDTWaitingEntry.status == "approved",
        ))
        if entry is None or guest.expires_at <= utcnow():
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    elif owner is not None and guest is None:
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.id != meeting_id:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        if live["capture_state"] == "recording":
            selection = read_mdt_selection(
                db, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
            )
            if not selection["selection_known"] or selection["selected_patient_id"] not in (None, patient_id):
                raise AppError(409, "mdt_patient_workspace_locked", "Pause capture or select this patient to review its draft")
    else:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")

    if db.scalar(select(MDTPatientAgendaEntry.id).where(
        MDTPatientAgendaEntry.id == patient_id, MDTPatientAgendaEntry.meeting_id == meeting.id,
    )) is None:
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")
    return root


def _ready_drafts(*, root, meeting_id: UUID, patient_id: UUID):
    return select(GeneratedDocument, MDTPatientSourceSnapshot.source_revision).join(
        MDTPatientSourceSnapshot,
        (MDTPatientSourceSnapshot.id == GeneratedDocument.mdt_patient_source_snapshot_id)
        & (MDTPatientSourceSnapshot.transcript_id == GeneratedDocument.transcript_id),
    ).where(
        GeneratedDocument.transcript_id == root.id,
        GeneratedDocument.owner_user_id == root.owner_user_id,
        GeneratedDocument.transcript_version_id.is_(None),
        GeneratedDocument.generator_type == GeneratedDocumentGeneratorType.template,
        GeneratedDocument.status == GeneratedDocumentStatus.ready,
        GeneratedDocument.completed_at.is_not(None),
        GeneratedDocument.retention_expires_at > utcnow(),
        MDTPatientSourceSnapshot.meeting_id == meeting_id,
        MDTPatientSourceSnapshot.patient_id == patient_id,
    )


def _removed_microphone_snapshots(db: Session, *, snapshot_ids: list[UUID]) -> set[UUID]:
    if not snapshot_ids:
        return set()
    return set(db.scalars(select(MDTPatientSnapshotSegment.snapshot_id).join(
        MDTSource, (MDTSource.id == MDTPatientSnapshotSegment.source_id)
        & (MDTSource.meeting_id == MDTPatientSnapshotSegment.meeting_id),
    ).join(MDTWaitingEntry, (MDTWaitingEntry.id == MDTSource.owner_waiting_entry_id)
        & (MDTWaitingEntry.meeting_id == MDTSource.meeting_id),
    ).where(
        MDTPatientSnapshotSegment.snapshot_id.in_(snapshot_ids),
        MDTWaitingEntry.status == "revoked",
    ).distinct()))


def _source_change_warnings(
    db: Session, *, snapshot_ids: list[UUID],
) -> dict[UUID, dict[str, object]]:
    if not snapshot_ids:
        return {}
    rows = db.execute(
        select(
            MDTPatientSourceSnapshot.id,
            MDTPatientSourceSnapshot.patient_source_change_revision,
            MDTPatientSourceSnapshot.patient_assignment_changed,
            MDTPatientAgendaEntry.source_change_revision,
        )
        .join(
            MDTPatientAgendaEntry,
            (MDTPatientAgendaEntry.id == MDTPatientSourceSnapshot.patient_id)
            & (MDTPatientAgendaEntry.meeting_id == MDTPatientSourceSnapshot.meeting_id),
        )
        .where(MDTPatientSourceSnapshot.id.in_(snapshot_ids))
    ).all()
    erased_snapshots = set(db.scalars(select(MDTContributionSnapshotWarning.snapshot_id).where(
        MDTContributionSnapshotWarning.snapshot_id.in_(snapshot_ids),
    )))
    result: dict[UUID, dict[str, object]] = {}
    for snapshot_id, captured_revision, assignment_changed, current_revision in rows:
        assignment_changed = bool(assignment_changed)
        removed = snapshot_id in erased_snapshots
        unknown = captured_revision is None
        source_changed = (
            (True if assignment_changed or removed else None) if unknown
            else int(current_revision) != int(captured_revision) or assignment_changed or removed
        )
        result[snapshot_id] = {
            "source_changed": source_changed,
            "source_status_unknown": unknown,
            "patient_assignment_changed": assignment_changed,
            "contribution_deleted": removed,
        }
    return result


def _summary(
    document: GeneratedDocument, version: int, removed_microphones: set[UUID],
    source_warnings: dict[UUID, dict[str, object]], coverage_warnings: dict[UUID, dict[str, object]],
) -> dict[str, object]:
    source_warning = source_warnings.get(document.mdt_patient_source_snapshot_id, {
        "source_changed": None,
        "source_status_unknown": True,
        "patient_assignment_changed": False,
        "contribution_deleted": False,
    })
    coverage = coverage_warnings.get(document.mdt_patient_source_snapshot_id, {
        "recording_coverage_status_unknown": True,
        "recording_coverage_warnings": [],
        "recording_coverage_warnings_truncated": False,
    })
    return {
        "id": document.id,
        "version": version,
        "completed_at": document.completed_at,
        "edited_at": document.last_edited_at,
        "removed_participant_source": document.mdt_patient_source_snapshot_id in removed_microphones,
        **source_warning,
        **coverage,
    }


def list_ready_mdt_patient_drafts(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, patient_id: UUID,
    owner: User | None = None, guest: AuthorizedGuest | None = None,
    after: UUID | None = None, limit: int = 25,
) -> dict[str, object]:
    """Return ready versions without decrypting or exposing their content in the list."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise AppError(422, "mdt_draft_limit_invalid", "Draft page size is invalid")
    root = _review_scope(db, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id,
                         owner=owner, guest=guest)
    version_col = MDTPatientSourceSnapshot.source_revision
    query = _ready_drafts(root=root, meeting_id=meeting_id, patient_id=patient_id)
    if after is not None:
        cursor = db.execute(query.where(GeneratedDocument.id == after)).one_or_none()
        if cursor is None:
            raise AppError(404, "mdt_draft_unavailable", "Draft was not found")
        query = query.where(tuple_(version_col, GeneratedDocument.id) < tuple_(cursor[1], after))
    rows = db.execute(query.order_by(version_col.desc(), GeneratedDocument.id.desc()).limit(limit + 1)).all()
    selected = rows[:limit]
    snapshot_ids = [document.mdt_patient_source_snapshot_id for document, _ in selected]
    removed = _removed_microphone_snapshots(db, snapshot_ids=snapshot_ids)
    warnings = _source_change_warnings(db, snapshot_ids=snapshot_ids)
    coverage = draft_recording_coverage(db, owner_id=root.owner_user_id, snapshot_ids=snapshot_ids)
    return {
        "items": [_summary(document, version, removed, warnings, coverage) for document, version in selected],
        "next_cursor": selected[-1][0].id if len(rows) > limit else None,
    }


def _require_encrypted_content(value: str | None) -> None:
    if not is_encrypted_envelope(value):
        raise AppError(500, "mdt_draft_invalid", "Saved draft content is unavailable")


def read_ready_mdt_patient_draft(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID,
    owner: User | None = None, guest: AuthorizedGuest | None = None,
) -> dict[str, object]:
    """Read only the current editable text of one validated version for this patient."""
    root = _review_scope(db, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id,
                         owner=owner, guest=guest)
    row = db.execute(_ready_drafts(root=root, meeting_id=meeting_id, patient_id=patient_id).where(
        GeneratedDocument.id == draft_id,
    )).one_or_none()
    if row is None:
        raise AppError(404, "mdt_draft_unavailable", "Draft was not found")
    document, version = row
    removed = _removed_microphone_snapshots(db, snapshot_ids=[document.mdt_patient_source_snapshot_id])
    warnings = _source_change_warnings(
        db, snapshot_ids=[document.mdt_patient_source_snapshot_id],
    )
    coverage = draft_recording_coverage(db, owner_id=root.owner_user_id,
                                        snapshot_ids=[document.mdt_patient_source_snapshot_id])
    output = _summary(document, version, removed, warnings, coverage)
    sections: list[dict[str, str]] = []
    content = None
    if document.document_mode is TemplateMode.structured:
        for section in document.sections:
            field = "edited_text_encrypted" if section.is_edited else "original_text_encrypted"
            _require_encrypted_content(getattr(section, field))
            sections.append({"label": section.section_label,
                             "text": generated_document_section_text(db, section=section, field=field)})
    else:
        field = "edited_output_text_encrypted" if document.is_edited else "original_output_text_encrypted"
        _require_encrypted_content(getattr(document, field))
        content = generated_document_text(db, document=document, field=field)
    return {**output, "text": content, "sections": sections}


def ready_mdt_patient_clipboard(
    db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID,
) -> dict[str, object]:
    """Bind a copy payload to one ready draft and its same-room patient identity."""
    draft = read_ready_mdt_patient_draft(
        db, owner=owner, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
    )
    patient = db.scalar(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.id == patient_id, MDTPatientAgendaEntry.meeting_id == meeting_id,
    ))
    if patient is None:
        raise AppError(404, "mdt_patient_not_found", "Patient was not found")
    identity = _agenda_item_response(db, owner=owner, row=patient)
    fields = [("Patient", "patient_name"), ("Hospital ID", "hospital_id"),
              ("NHS number", "nhs_number"), ("Date of birth", "date_of_birth")]
    header = [f"{label}: {' '.join(value.split())}" for label, key in fields
              if isinstance(value := identity[key], str) and value.strip()]
    if draft["sections"]:
        body = "\n\n".join(f"{section['label']}\n{section['text']}" for section in draft["sections"])
    else:
        body = draft["text"] or ""
    return {"draft_id": draft_id, "patient_id": patient_id, "text": "\n".join(header) + "\n\n" + body}
