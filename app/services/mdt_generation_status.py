"""Owner-only, content-free status projection for MDT patient drafts."""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import GeneratedDocument, GeneratedDocumentGeneratorType, GeneratedDocumentStatus, User, utcnow
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.services.generation_presentation import generation_failure_category
from app.services.mdt_draft_review import _review_scope


def list_mdt_patient_generation_statuses(
    db: Session, *, owner: User, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID,
) -> dict[str, object]:
    """List recent patient drafts with only a bounded failure classification."""
    root = _review_scope(
        db, transcript_id=transcript_id, meeting_id=meeting_id,
        patient_id=patient_id, owner=owner, guest=None,
    )
    statuses = (
        GeneratedDocumentStatus.queued,
        GeneratedDocumentStatus.processing,
        GeneratedDocumentStatus.ready,
        GeneratedDocumentStatus.failed,
    )
    rows = db.execute(
        select(
            GeneratedDocument.id, GeneratedDocument.status, GeneratedDocument.created_at,
            GeneratedDocument.error_code, GeneratedDocument.provider_error_code,
            GeneratedDocument.provider_http_status,
        )
        .join(
            MDTPatientSourceSnapshot,
            (MDTPatientSourceSnapshot.id == GeneratedDocument.mdt_patient_source_snapshot_id)
            & (MDTPatientSourceSnapshot.transcript_id == GeneratedDocument.transcript_id),
        )
        .where(
            GeneratedDocument.transcript_id == root.id,
            GeneratedDocument.owner_user_id == owner.id,
            GeneratedDocument.transcript_version_id.is_(None),
            GeneratedDocument.generator_type == GeneratedDocumentGeneratorType.template,
            GeneratedDocument.mdt_patient_source_snapshot_id.is_not(None),
            GeneratedDocument.status.in_(statuses),
            or_(GeneratedDocument.status != GeneratedDocumentStatus.ready, GeneratedDocument.completed_at.is_not(None)),
            GeneratedDocument.retention_expires_at > utcnow(),
            MDTPatientSourceSnapshot.meeting_id == meeting_id,
            MDTPatientSourceSnapshot.patient_id == patient_id,
        )
        .order_by(GeneratedDocument.created_at.desc(), GeneratedDocument.id.desc())
        .limit(25)
    ).all()
    from app.services.mdt_generation_automation import list_mdt_generation_intents
    return {
        "meeting_id": meeting_id,
        "patient_id": patient_id,
        "automatic_work": list_mdt_generation_intents(db, meeting_id=meeting_id, patient_id=patient_id),
        "items": [
            {
                "draft_id": document.id,
                "status": document.status.value,
                "created_at": document.created_at,
                "failure_category": (
                    generation_failure_category(
                        error_code=document.error_code,
                        provider_error_code=document.provider_error_code,
                        provider_http_status=document.provider_http_status,
                    )
                    if document.status is GeneratedDocumentStatus.failed else None
                ),
            }
            for document in rows
        ],
    }
