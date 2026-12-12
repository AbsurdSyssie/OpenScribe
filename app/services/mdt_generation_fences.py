"""Content-free admission and execution limits for MDT generation.

Deletion warnings fence new calls, not publication of an already admitted
response. Callers retain the returned row locks through submission commit.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import GeneratedDocument, ProviderAttempt, Transcript, User, utcnow
from app.models_mdt import MDTMeeting
from app.models_mdt_deletion import MDTContributionSnapshotWarning
from app.services.llm_execution import ExecutionBudget


def mdt_generation_submission_allowed(db: Session, *, document: GeneratedDocument) -> bool:
    """Serialize another provider submission against contribution deletion.

    Lock owner → root → meeting before document/attempt admission locks. No
    private snapshot read is required, and a closed meeting can finish work.
    """
    if document.mdt_patient_source_snapshot_id is None:
        return True
    with db.no_autoflush:
        owner = db.scalar(select(User.id).where(
            User.id == document.owner_user_id,
        ).with_for_update())
        root = db.execute(select(Transcript.owner_user_id, Transcript.retention_expires_at).where(
            Transcript.id == document.transcript_id,
        ).with_for_update()).first()
        meeting = db.scalar(select(MDTMeeting.id).where(
            MDTMeeting.transcript_id == document.transcript_id,
        ).with_for_update())
        warning = db.scalar(select(MDTContributionSnapshotWarning.id).where(
            MDTContributionSnapshotWarning.snapshot_id == document.mdt_patient_source_snapshot_id,
            MDTContributionSnapshotWarning.transcript_id == document.transcript_id,
        ).limit(1))
    return bool(owner is not None and root is not None and meeting is not None
                and root.owner_user_id == document.owner_user_id
                and root.retention_expires_at > utcnow() and warning is None)


def mdt_generation_execution_budget(
    db: Session, *, document: GeneratedDocument, maximum_seconds: float,
    budget: ExecutionBudget | None = None,
) -> ExecutionBudget | None:
    """Keep an admitted MDT call within root expiry as well as its attempt.

    provider_attempt_execution additionally clamps this to the unchanged
    submitted attempt deadline. A warning does not revoke an admitted call.
    """
    if document.mdt_patient_source_snapshot_id is None:
        return budget
    expiry = db.scalar(select(Transcript.retention_expires_at).where(
        Transcript.id == document.transcript_id,
    ))
    if expiry is None:
        raise AppError(409, "llm_attempt_inactive", "The generation attempt is no longer active")
    root_budget = ExecutionBudget.until(expiry, maximum_seconds=maximum_seconds)
    return root_budget if budget is None else ExecutionBudget(min(root_budget.deadline, budget.deadline))


def admit_mdt_transport_retry(db: Session, attempt: ProviderAttempt, ordinal: int) -> bool:
    """Admit one later HTTP request while transport telemetry holds the root.

    The caller locks root then attempt and commits this content-free marker
    before releasing those locks. Deletion takes that same root lock. The
    marker authorizes only the existing worker's bounded request in memory;
    it cannot reconstruct input or authorize a replacement worker.
    """
    if attempt.generated_document_id is None:
        return True
    document = db.scalar(select(GeneratedDocument).where(
        GeneratedDocument.id == attempt.generated_document_id,
        GeneratedDocument.transcript_id == attempt.transcript_id,
        GeneratedDocument.owner_user_id == attempt.owner_user_id,
    ).with_for_update())
    if document is None:
        return False
    if document.mdt_patient_source_snapshot_id is None:
        return True
    warning = db.scalar(select(MDTContributionSnapshotWarning.id).where(
        MDTContributionSnapshotWarning.snapshot_id == document.mdt_patient_source_snapshot_id,
        MDTContributionSnapshotWarning.transcript_id == document.transcript_id,
    ).limit(1))
    if warning is not None or not isinstance(document.generation_snapshot_json, dict):
        return False
    if type(ordinal) is not int or not 2 <= ordinal <= 4:
        return False
    document.generation_snapshot_json = {
        **document.generation_snapshot_json,
        "mdt_transport_admission": {
            "attempt_id": str(attempt.id),
            "request_ordinal": ordinal,
            "admitted_at": utcnow().isoformat(),
            "deadline_at": attempt.deadline_at.isoformat(),
        },
    }
    db.add(document)
    return True
