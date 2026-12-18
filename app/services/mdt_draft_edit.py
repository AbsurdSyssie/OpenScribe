"""Owner-only editing for one ready MDT patient draft."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    GeneratedDocument, GeneratedDocumentGeneratorType,
    TemplateMode, User, utcnow,
)
from app.models_mdt_control import MDTControlState
from app.schemas.templates import GeneratedDocumentSectionUpdate, GeneratedDocumentUpdateRequest
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_draft_review import _ready_drafts, _require_encrypted_content, _review_scope
from app.services.mdt_rooms import _meeting_scope
from app.services.templates import generated_document_section_text, generated_document_text
from app.services.team_transfer import assert_owner_transfer_admission_open


def _draft_row(db: Session, *, root, meeting_id: UUID, patient_id: UUID,
               draft_id: UUID, lock: bool) -> GeneratedDocument:
    stmt = _ready_drafts(root=root, meeting_id=meeting_id, patient_id=patient_id).where(
        GeneratedDocument.id == draft_id,
        GeneratedDocument.generator_type == GeneratedDocumentGeneratorType.template,
        GeneratedDocument.mdt_patient_source_snapshot_id.is_not(None),
    ).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update(of=GeneratedDocument)
    row = db.execute(stmt).one_or_none()
    if row is None:
        raise AppError(404, "mdt_draft_unavailable", "Draft was not found")
    document, _source_revision = row
    return document


def _edit_projection(db: Session, *, document: GeneratedDocument) -> dict[str, object]:
    sections: list[dict[str, object]] = []
    text: str | None = None
    if document.document_mode is TemplateMode.structured:
        for section in document.sections:
            field = "edited_text_encrypted" if section.is_edited else "original_text_encrypted"
            _require_encrypted_content(getattr(section, field))
            sections.append({
                "section_key": section.section_key,
                "label": section.section_label,
                "section_order": section.section_order,
                "text": generated_document_section_text(db, section=section, field=field),
            })
    else:
        field = "edited_output_text_encrypted" if document.is_edited else "original_output_text_encrypted"
        _require_encrypted_content(getattr(document, field))
        text = generated_document_text(db, document=document, field=field)
    return {
        "draft_id": document.id,
        "updated_at": document.updated_at,
        "text": text,
        "sections": sections,
    }


def read_mdt_draft_for_edit(
    db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID, draft_id: UUID,
) -> dict[str, object]:
    """Return exact editable content only after owner/room/current-patient checks."""
    root = _review_scope(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, owner=owner, guest=None,
    )
    document = _draft_row(
        db, root=root, meeting_id=meeting_id, patient_id=patient_id,
        draft_id=draft_id, lock=True,
    )
    return _edit_projection(db, document=document)


def update_mdt_draft_content(
    db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID, draft_id: UUID, controller_epoch: int | None,
    expected_updated_at: datetime, edited_output_text: str | None,
    sections: list[dict[str, str]] | None,
) -> dict[str, object]:
    """Update a ready draft under either live control or a closed owner-only scope."""
    try:
        if controller_epoch is None:
            root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
            if meeting.id != meeting_id or meeting.status != "closed" or root.retention_expires_at <= utcnow():
                raise AppError(404, "mdt_room_not_found", "Closed meeting was not found")
            assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        else:
            assert_mdt_host_controller(
                db, actor_user_id=owner.id, transcript_id=transcript_id,
                meeting_id=meeting_id, controller_epoch=controller_epoch,
            )
            root = _review_scope(
                db, transcript_id=transcript_id, meeting_id=meeting_id,
                patient_id=patient_id, owner=owner, guest=None,
            )
        document = _draft_row(
            db, root=root, meeting_id=meeting_id, patient_id=patient_id,
            draft_id=draft_id, lock=True,
        )
        saved_updated_at = document.updated_at
        expected = expected_updated_at
        if expected.tzinfo is None or expected.utcoffset() is None:
            raise AppError(422, "validation_error", "Draft revision timestamp is invalid")
        expected = expected.astimezone(timezone.utc)
        actual = document.updated_at
        if actual.tzinfo is None or actual.utcoffset() is None:
            raise AppError(500, "mdt_draft_invalid", "Saved draft revision is invalid")
        if actual.astimezone(timezone.utc) != expected:
            raise AppError(409, "mdt_draft_stale", "Draft has changed. Reload it before saving again")

        if document.document_mode is TemplateMode.structured:
            if edited_output_text is not None or sections is None:
                raise AppError(422, "validation_error", "Structured draft sections are required")
            existing = {section.section_key: section for section in document.sections}
            incoming_keys = [item.get("section_key") for item in sections]
            if (len(incoming_keys) != len(existing) or len(set(incoming_keys)) != len(existing)
                    or set(incoming_keys) != set(existing)):
                raise AppError(422, "validation_error", "All saved structured sections are required")
            payload = GeneratedDocumentUpdateRequest(
                expected_updated_at=expected,
                sections=[GeneratedDocumentSectionUpdate(
                    section_key=key,
                    section_label=existing[key].section_label,
                    section_order=existing[key].section_order,
                    text=item["text"],
                ) for key, item in zip(incoming_keys, sections)],
            )
        else:
            if sections is not None or edited_output_text is None:
                raise AppError(422, "validation_error", "Freeform draft text is required")
            payload = GeneratedDocumentUpdateRequest(
                expected_updated_at=expected, edited_output_text=edited_output_text,
            )

        from app.services.templates import _apply_generated_document_content_update
        _apply_generated_document_content_update(
            db, owner, document, payload, commit=False,
        )
        # The document row lock serializes edits. Preserve a strictly advancing
        # revision even when the server clock stalls or moves backward.
        document.updated_at = max(
            utcnow(), saved_updated_at.astimezone(timezone.utc) + timedelta(microseconds=1),
        )
        document.mdt_content_revision = int(document.mdt_content_revision or 1) + 1
        db.add(document)
        db.flush()
        saved_projection = _edit_projection(db, document=document)

        # The initial assertion holds canonical owner/root/room/control locks.
        # Revalidate their freshness after document/content writes, immediately
        # before commit; the locked document cannot be overwritten concurrently.
        if controller_epoch is None:
            fresh_root, fresh_meeting = _meeting_scope(
                db, owner=owner, transcript_id=transcript_id, lock=True,
            )
            if (fresh_meeting.id != meeting_id or fresh_meeting.status != "closed"
                    or fresh_root.retention_expires_at <= utcnow()
                    or fresh_root.team_id != owner.team_id):
                raise AppError(409, "mdt_closed_owner_scope_stale", "Closed meeting access has expired or changed")
            assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        else:
            assert_mdt_host_controller(
                db, actor_user_id=owner.id, transcript_id=transcript_id,
                meeting_id=meeting_id, controller_epoch=controller_epoch,
            )
            fresh_root, fresh_meeting = _meeting_scope(
                db, owner=owner, transcript_id=transcript_id, lock=True,
            )
            current = utcnow()
            control = db.scalar(select(MDTControlState).where(
                MDTControlState.meeting_id == meeting_id,
            ).execution_options(populate_existing=True))
            if (fresh_meeting.id != meeting_id or fresh_meeting.status != "open"
                    or fresh_root.retention_expires_at <= current
                    or fresh_root.team_id != owner.team_id
                    or control is None or control.controller_epoch != controller_epoch
                    or control.host_lease_expires_at is None or control.host_lease_expires_at <= current):
                raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
            assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        db.commit()
        return saved_projection
    except Exception:
        db.rollback()
        raise


def update_closed_mdt_draft_content(
    db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID, draft_id: UUID, expected_updated_at: datetime,
    edited_output_text: str | None, sections: list[dict[str, str]] | None,
) -> dict[str, object]:
    """Edit a closed-room draft without acquiring or simulating a live controller."""
    return update_mdt_draft_content(
        db, owner=owner, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, draft_id=draft_id, controller_epoch=None,
        expected_updated_at=expected_updated_at, edited_output_text=edited_output_text,
        sections=sections,
    )
