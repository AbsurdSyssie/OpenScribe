"""Room-scoped read-only projections of validated MDT patient drafts."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import GeneratedDocument, GeneratedDocumentGeneratorType, GeneratedDocumentStatus, TemplateMode, User, utcnow
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_access import MDTWaitingEntry
from app.models_mdt_automation import MDTGenerationIntent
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
        live = enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
        if live["room_status"] != "open":
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        if not live.get("host_connected") or live.get("guests_suspended"):
            db.commit()
            raise AppError(409, "mdt_guest_suspended", "Wait for the host to restore access")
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
    *, owner_view: bool, last_copied: tuple[int, str, int] | None,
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
    snapshot = document.generation_snapshot_json if isinstance(document.generation_snapshot_json, dict) else {}
    generation_warning = snapshot.get("mdt_generation_warning")
    if generation_warning != "partial_transcription_confirmed":
        generation_warning = None
    content_revision = int(document.mdt_content_revision or 1)
    reviewed = owner_view and document.mdt_reviewed_revision == content_revision
    copied = owner_view and document.mdt_copied_revision == content_revision
    updated_since_copied = False
    if owner_view and last_copied is not None:
        current_key = (int(version), str(document.id))
        copied_key = (last_copied[0], last_copied[1])
        updated_since_copied = current_key > copied_key or (
            current_key == copied_key and last_copied[2] < content_revision
        )
    return {
        "id": document.id,
        "version": version,
        "content_revision": content_revision,
        "owner_reviewed": reviewed if owner_view else None,
        "owner_copied": copied if owner_view else None,
        "updated_since_last_copied": updated_since_copied if owner_view else None,
        "generation_warning": generation_warning,
        "completed_at": document.completed_at,
        "edited_at": document.last_edited_at,
        "removed_participant_source": document.mdt_patient_source_snapshot_id in removed_microphones,
        **source_warning,
        **coverage,
    }



def _last_copied_revision(db: Session, *, root, meeting_id: UUID, patient_id: UUID) -> tuple[int, str, int] | None:
    row = db.execute(
        select(MDTPatientSourceSnapshot.source_revision, GeneratedDocument.id,
               GeneratedDocument.mdt_copied_revision)
        .join(GeneratedDocument, GeneratedDocument.mdt_patient_source_snapshot_id == MDTPatientSourceSnapshot.id)
        .where(
            GeneratedDocument.transcript_id == root.id,
            GeneratedDocument.owner_user_id == root.owner_user_id,
            GeneratedDocument.transcript_version_id.is_(None),
            GeneratedDocument.generator_type == GeneratedDocumentGeneratorType.template,
            GeneratedDocument.status == GeneratedDocumentStatus.ready,
            GeneratedDocument.mdt_copied_revision.is_not(None),
            MDTPatientSourceSnapshot.meeting_id == meeting_id,
            MDTPatientSourceSnapshot.patient_id == patient_id,
        )
        .order_by(MDTPatientSourceSnapshot.source_revision.desc(), GeneratedDocument.id.desc())
        .limit(1)
    ).one_or_none()
    return (int(row[0]), str(row[1]), int(row[2])) if row else None


def _marker_draft(db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
                  patient_id: UUID, draft_id: UUID) -> tuple[object, GeneratedDocument]:
    root = _review_scope(db, transcript_id=transcript_id, meeting_id=meeting_id,
                         patient_id=patient_id, owner=owner, guest=None)
    row = db.execute(_ready_drafts(root=root, meeting_id=meeting_id, patient_id=patient_id).where(
        GeneratedDocument.id == draft_id,
    ).with_for_update(of=GeneratedDocument).execution_options(populate_existing=True)).one_or_none()
    if row is None:
        raise AppError(404, "mdt_draft_unavailable", "Draft was not found")
    return root, row[0]


def mark_mdt_draft_reviewed(db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
                            patient_id: UUID, draft_id: UUID, expected_content_revision: int) -> dict[str, object]:
    _root, document = _marker_draft(db, owner=owner, transcript_id=transcript_id, meeting_id=meeting_id,
                                    patient_id=patient_id, draft_id=draft_id)
    if document.mdt_content_revision != expected_content_revision:
        raise AppError(409, "mdt_draft_stale", "Draft has changed. Reload it before marking it reviewed")
    document.mdt_reviewed_revision = document.mdt_content_revision
    db.add(document)
    db.flush()
    return {"draft_id": document.id, "content_revision": document.mdt_content_revision, "owner_reviewed": True}


def acknowledge_mdt_draft_copied(db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
                                 patient_id: UUID, draft_id: UUID, expected_content_revision: int) -> dict[str, object]:
    _root, document = _marker_draft(db, owner=owner, transcript_id=transcript_id, meeting_id=meeting_id,
                                    patient_id=patient_id, draft_id=draft_id)
    if document.mdt_content_revision != expected_content_revision:
        raise AppError(409, "mdt_draft_stale", "Draft has changed. Copy the current version again")
    document.mdt_copied_revision = document.mdt_content_revision
    db.add(document)
    db.flush()
    return {"draft_id": document.id, "content_revision": document.mdt_content_revision, "owner_copied": True,
            "updated_since_last_copied": False}


def mdt_review_closure_summary(db: Session, *, owner: User, transcript_id: UUID,
                               meeting_id: UUID) -> dict[str, object]:
    """Return content-free owner counts for the explicit close confirmation."""
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=False)
    if meeting.id != meeting_id or meeting.status != "open" or root.retention_expires_at <= utcnow():
        raise AppError(404, "mdt_room_not_found", "Open meeting was not found")
    rows = db.execute(
        select(GeneratedDocument, MDTPatientSourceSnapshot.source_revision)
        .join(MDTPatientSourceSnapshot,
              (MDTPatientSourceSnapshot.id == GeneratedDocument.mdt_patient_source_snapshot_id)
              & (MDTPatientSourceSnapshot.transcript_id == GeneratedDocument.transcript_id))
        .where(
            GeneratedDocument.transcript_id == root.id,
            GeneratedDocument.owner_user_id == owner.id,
            GeneratedDocument.transcript_version_id.is_(None),
            GeneratedDocument.generator_type == GeneratedDocumentGeneratorType.template,
            GeneratedDocument.mdt_patient_source_snapshot_id.is_not(None),
            GeneratedDocument.retention_expires_at > utcnow(),
            MDTPatientSourceSnapshot.meeting_id == meeting_id,
            GeneratedDocument.status.in_((GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing,
                                          GeneratedDocumentStatus.ready)),
        )
    ).all()
    ready = [document for document, _revision in rows if document.status is GeneratedDocumentStatus.ready
             and document.completed_at is not None]
    attribution_count = 0
    if ready:
        from app.services.mdt_snapshots import mdt_snapshot_attribution_warning
        for document in ready:
            warning = mdt_snapshot_attribution_warning(
                db, actor_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                snapshot_id=document.mdt_patient_source_snapshot_id,
            )["attribution_warning"]
            if warning["status"] in {"changed", "unknown", "unknown_and_changed"} or warning.get("unknown_speaker_count", 0) > 0:
                attribution_count += 1
    unresolved_intents = int(db.scalar(select(func.count(MDTGenerationIntent.id)).where(
        MDTGenerationIntent.meeting_id == meeting_id,
        MDTGenerationIntent.state.in_(("pending", "waiting", "held")),
    )) or 0)
    return {
        "meeting_id": meeting_id,
        "retention_expires_at": root.retention_expires_at,
        "review_outstanding": sum(document.mdt_reviewed_revision != document.mdt_content_revision for document in ready),
        "copying_outstanding": sum(document.mdt_copied_revision != document.mdt_content_revision for document in ready),
        "generation_in_progress": sum(document.status in {GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing}
                                      for document, _revision in rows) + unresolved_intents,
        "attribution_warnings": attribution_count,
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
    last_copied = _last_copied_revision(db, root=root, meeting_id=meeting_id, patient_id=patient_id) if owner else None
    attribution_warnings = {}
    if selected:
        from app.services.mdt_snapshots import mdt_snapshot_attribution_warning
        attribution_warnings = {
            document.mdt_patient_source_snapshot_id: mdt_snapshot_attribution_warning(
                db, actor_user_id=root.owner_user_id, transcript_id=transcript_id,
                meeting_id=meeting_id, snapshot_id=document.mdt_patient_source_snapshot_id,
            ) for document, _version in selected
        }
    return {
        "items": [{**_summary(document, version, removed, warnings, coverage,
                              owner_view=owner is not None, last_copied=last_copied),
                   **(attribution_warnings.get(document.mdt_patient_source_snapshot_id) or {})}
                  for document, version in selected],
        "next_cursor": selected[-1][0].id if len(rows) > limit else None,
    }


def _require_encrypted_content(value: str | None) -> None:
    if not is_encrypted_envelope(value):
        raise AppError(500, "mdt_draft_invalid", "Saved draft content is unavailable")


def read_ready_mdt_patient_draft(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, patient_id: UUID, draft_id: UUID,
    owner: User | None = None, guest: AuthorizedGuest | None = None,
    expected_content_revision: int | None = None,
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
    content_revision = int(document.mdt_content_revision or 1)
    if expected_content_revision is not None and content_revision != expected_content_revision:
        raise AppError(409, "mdt_draft_stale", "Draft has changed. Reload it before copying")
    removed = _removed_microphone_snapshots(db, snapshot_ids=[document.mdt_patient_source_snapshot_id])
    warnings = _source_change_warnings(
        db, snapshot_ids=[document.mdt_patient_source_snapshot_id],
    )
    coverage = draft_recording_coverage(db, owner_id=root.owner_user_id,
                                        snapshot_ids=[document.mdt_patient_source_snapshot_id])
    last_copied = _last_copied_revision(db, root=root, meeting_id=meeting_id, patient_id=patient_id) if owner else None
    output = _summary(document, version, removed, warnings, coverage,
                      owner_view=owner is not None, last_copied=last_copied)
    from app.services.mdt_snapshots import mdt_snapshot_attribution_warning
    output.update(mdt_snapshot_attribution_warning(
        db, actor_user_id=root.owner_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, snapshot_id=document.mdt_patient_source_snapshot_id,
    ))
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
    expected_content_revision: int | None = None,
) -> dict[str, object]:
    """Bind a copy payload to one ready draft and its same-room patient identity."""
    draft = read_ready_mdt_patient_draft(
        db, owner=owner, transcript_id=transcript_id, meeting_id=meeting_id, patient_id=patient_id, draft_id=draft_id,
        expected_content_revision=expected_content_revision,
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
    return {"draft_id": draft_id, "patient_id": patient_id, "content_revision": draft["content_revision"],
            "text": "\n".join(header) + "\n\n" + body}


def update_mdt_review_focus(db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
                            controller_epoch: int, patient_id: UUID | None,
                            expected_revision: int) -> dict[str, object]:
    from app.services.mdt_control import assert_mdt_host_controller
    from app.services.mdt_rooms import _meeting_scope
    try:
        assert_mdt_host_controller(db, actor_user_id=owner.id, transcript_id=transcript_id,
                                   meeting_id=meeting_id, controller_epoch=controller_epoch)
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if meeting.id != meeting_id or meeting.status != "open" or root.retention_expires_at <= utcnow():
            raise AppError(409, "mdt_room_closed", "Closed meetings cannot change review focus")
        if meeting.review_focus_revision != expected_revision:
            raise AppError(409, "mdt_review_focus_stale", "Review focus changed. Refresh before trying again")
        if patient_id is not None and db.scalar(select(MDTPatientAgendaEntry.id).where(
            MDTPatientAgendaEntry.id == patient_id, MDTPatientAgendaEntry.meeting_id == meeting_id,
        )) is None:
            raise AppError(404, "mdt_patient_not_found", "Patient was not found")
        if meeting.review_focus_patient_id != patient_id:
            meeting.review_focus_patient_id = patient_id
            meeting.review_focus_revision += 1
            db.add(meeting)
            db.flush()
        result = {"review_focus_patient_id": meeting.review_focus_patient_id,
                  "review_focus_revision": meeting.review_focus_revision}
        assert_mdt_host_controller(db, actor_user_id=owner.id, transcript_id=transcript_id,
                                   meeting_id=meeting_id, controller_epoch=controller_epoch)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
