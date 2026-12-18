"""Owner-only MDT template defaults and patient overrides."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import PromptTemplate, PromptTemplateVersion, User, utcnow
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_generation_preferences import (
    MDTMeetingTemplatePreference, MDTPatientTemplatePreference,
)
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_rooms import _meeting_scope
from app.services.team_transfer import assert_owner_transfer_admission_open
from app.services.templates import (
    _latest_template_version,
    _resolve_available_template_for_user,
)


@dataclass(frozen=True, slots=True)
class EffectiveMDTTemplate:
    template: PromptTemplate
    version: PromptTemplateVersion
    selection_source: str
    inherits_meeting_default: bool


def _owner_meeting(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    lock: bool,
) -> tuple[User, object, MDTMeeting]:
    owner_stmt = select(User).where(User.id == actor_user_id)
    if lock:
        owner_stmt = owner_stmt.execution_options(populate_existing=True).with_for_update()
    else:
        owner_stmt = owner_stmt.execution_options(populate_existing=True)
    owner = db.scalar(owner_stmt)
    if owner is None or owner.is_system_admin:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=lock)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return owner, root, meeting


def _read_preference_rows(
    db: Session, *, meeting_id: UUID, patient_id: UUID | None = None, lock: bool,
) -> tuple[MDTMeetingTemplatePreference | None, MDTPatientTemplatePreference | None]:
    default_stmt = select(MDTMeetingTemplatePreference).where(
        MDTMeetingTemplatePreference.meeting_id == meeting_id,
    ).execution_options(populate_existing=True)
    if lock:
        default_stmt = default_stmt.with_for_update()
    default_row = db.scalar(default_stmt)
    patient_row = None
    if patient_id is not None:
        patient_stmt = select(MDTPatientTemplatePreference).where(
            MDTPatientTemplatePreference.meeting_id == meeting_id,
            MDTPatientTemplatePreference.patient_id == patient_id,
        ).execution_options(populate_existing=True)
        if lock:
            patient_stmt = patient_stmt.with_for_update()
        patient_row = db.scalar(patient_stmt)
    return default_row, patient_row


def _projection(db: Session, *, meeting_id: UUID) -> dict[str, object]:
    default_row, _ = _read_preference_rows(db, meeting_id=meeting_id, lock=False)
    patients = list(db.scalars(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.meeting_id == meeting_id,
    ).order_by(MDTPatientAgendaEntry.position, MDTPatientAgendaEntry.id)))
    patient_rows = list(db.scalars(select(MDTPatientTemplatePreference).where(
        MDTPatientTemplatePreference.meeting_id == meeting_id,
    )))
    overrides = {row.patient_id: row for row in patient_rows}
    default_template_id = default_row.template_id if default_row is not None else None
    return {
        "meeting_id": meeting_id,
        "default_template_id": default_template_id,
        "patients": [
            {
                "patient_id": patient.id,
                "selection_mode": overrides[patient.id].selection_mode if patient.id in overrides else "inherit",
                "template_id": overrides[patient.id].template_id if patient.id in overrides else None,
                "effective_template_id": (
                    overrides[patient.id].template_id
                    if patient.id in overrides and overrides[patient.id].selection_mode == "selected"
                    else default_template_id
                ),
            }
            for patient in patients
        ],
    }


def read_mdt_generation_preferences(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
) -> dict[str, object]:
    """Return only opaque template and agenda IDs for the owning host."""
    _owner, _root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=False,
    )
    return _projection(db, meeting_id=meeting.id)


def _begin_host_mutation(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    controller_epoch: int, now: datetime | None,
) -> tuple[User, object, MDTMeeting, MDTControlState, MDTSelectionTimeline | None, datetime]:
    # Match controller operations' owner → root → meeting → control → timeline order.
    assert_mdt_host_controller(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
    )
    owner, root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=True,
    )
    if meeting.status != "open":
        raise AppError(409, "mdt_room_closed", "Closed meetings cannot be changed")
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).execution_options(populate_existing=True).with_for_update())
    selection = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting.id,
    ).execution_options(populate_existing=True).with_for_update())
    current = now or utcnow()
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("MDT preference timestamps must be timezone-aware")
    current = current.astimezone(utcnow().tzinfo)
    if (control is None or control.controller_epoch != controller_epoch
            or control.host_lease_expires_at is None or control.host_lease_expires_at <= current):
        raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
    if root.retention_expires_at <= current:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return owner, root, meeting, control, selection, current


def _begin_preparation_mutation(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
) -> tuple[User, object, MDTMeeting]:
    """Lock owner/root/meeting and permit setup-only template edits."""
    owner, root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=True,
    )
    if (meeting.status != "open" or not meeting.is_new_room or meeting.opened_at is not None
            or root.retention_expires_at <= utcnow()):
        raise AppError(409, "mdt_preparation_closed", "Preparation template settings are no longer editable")
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    return owner, root, meeting


def _check_patient_action_scope(
    *, control: MDTControlState, selection: MDTSelectionTimeline | None,
    patient_id: UUID | None,
) -> None:
    if control.capture_state != "recording":
        return
    if selection is None:
        raise AppError(409, "mdt_capture_state_unknown", "Patient selection state is unavailable")
    active_patient_id = selection.selected_patient_id
    if patient_id is None:
        if active_patient_id is not None:
            raise AppError(409, "mdt_patient_scope_conflict", "Pause recording or select No patient before changing the meeting default")
        return
    if active_patient_id is not None and active_patient_id != patient_id:
        raise AppError(409, "mdt_patient_scope_conflict", "Pause recording or select No patient before changing another patient's template")


def _assert_final_host_scope(
    db: Session, *, owner: User, root: object, meeting: MDTMeeting,
    controller_epoch: int,
) -> datetime:
    current = utcnow()
    fresh_control = db.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting.id,
    ).execution_options(populate_existing=True).with_for_update())
    if (meeting.status != "open" or root.retention_expires_at <= current
            or owner.team_id != root.team_id or owner.status.value != "active"
            or fresh_control is None or fresh_control.controller_epoch != controller_epoch
            or fresh_control.host_lease_expires_at is None
            or fresh_control.host_lease_expires_at <= current):
        raise AppError(409, "mdt_host_controller_stale", "Host control has expired or moved to another connection")
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    return current


def resolve_mdt_template_version(
    db: Session, *, owner: User, template_id: UUID,
) -> tuple[PromptTemplate, PromptTemplateVersion]:
    try:
        # Keep archive/delete and version insertion from racing resolution.
        # PromptTemplateVersion's FK takes a key-share lock on this row, which
        # conflicts with FOR UPDATE; the caller keeps this transaction through
        # binding the exact version to the queued document.
        locked_template = db.scalar(
            select(PromptTemplate).where(PromptTemplate.id == template_id)
            .execution_options(populate_existing=True).with_for_update()
        )
        if locked_template is None:
            raise AppError(404, "not_found", "Template not found")
        template = _resolve_available_template_for_user(db, owner, template_id=template_id)
        version = _latest_template_version(db, template_id=template.id)
    except AppError as exc:
        if exc.code in {"not_found", "forbidden"}:
            raise AppError(404, "mdt_template_unavailable", "Template is unavailable for this meeting") from None
        raise
    return template, version


def set_mdt_meeting_default_template(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    controller_epoch: int, template_id: UUID | None, now: datetime | None = None,
) -> dict[str, object]:
    """Set or clear the meeting-wide default under the current host scope."""
    try:
        owner, _root, meeting, control, selection, current = _begin_host_mutation(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        _check_patient_action_scope(control=control, selection=selection, patient_id=None)
        if template_id is not None:
            resolve_mdt_template_version(db, owner=owner, template_id=template_id)
        row = db.scalar(select(MDTMeetingTemplatePreference).where(
            MDTMeetingTemplatePreference.meeting_id == meeting.id,
        ).execution_options(populate_existing=True).with_for_update())
        current = _assert_final_host_scope(
            db, owner=owner, root=_root, meeting=meeting,
            controller_epoch=controller_epoch,
        )
        if row is None:
            row = MDTMeetingTemplatePreference(
                meeting_id=meeting.id, template_id=template_id, updated_at=current,
            )
            db.add(row)
        else:
            row.template_id = template_id
            row.updated_at = current
        meeting.updated_at = max(meeting.updated_at, current)
        db.flush()
        result = _projection(db, meeting_id=meeting.id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def set_mdt_patient_template_selection(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID, controller_epoch: int, selection_mode: str,
    template_id: UUID | None = None, now: datetime | None = None,
) -> dict[str, object]:
    """Set an override or explicit inheritance for a same-room patient."""
    if selection_mode not in {"inherit", "selected"}:
        raise AppError(422, "validation_error", "Patient template selection is invalid")
    if (selection_mode == "selected") != (template_id is not None):
        raise AppError(422, "validation_error", "Selected template is required for this preference")
    try:
        owner, _root, meeting, control, selection, current = _begin_host_mutation(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch, now=now,
        )
        patient = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).execution_options(populate_existing=True).with_for_update())
        if patient is None:
            raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")
        _check_patient_action_scope(control=control, selection=selection, patient_id=patient.id)
        if template_id is not None:
            resolve_mdt_template_version(db, owner=owner, template_id=template_id)
        row = db.scalar(select(MDTPatientTemplatePreference).where(
            MDTPatientTemplatePreference.meeting_id == meeting.id,
            MDTPatientTemplatePreference.patient_id == patient.id,
        ).execution_options(populate_existing=True).with_for_update())
        current = _assert_final_host_scope(
            db, owner=owner, root=_root, meeting=meeting,
            controller_epoch=controller_epoch,
        )
        if row is None:
            row = MDTPatientTemplatePreference(
                meeting_id=meeting.id, patient_id=patient.id,
                selection_mode=selection_mode, template_id=template_id, updated_at=current,
            )
            db.add(row)
        else:
            row.selection_mode = selection_mode
            row.template_id = template_id
            row.updated_at = current
        meeting.updated_at = max(meeting.updated_at, current)
        db.flush()
        result = _projection(db, meeting_id=meeting.id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def set_mdt_preparation_default_template(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    template_id: UUID | None,
) -> dict[str, object]:
    """Set the default without a capture lease, only before explicit opening."""
    try:
        owner, _root, meeting = _begin_preparation_mutation(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
        )
        if template_id is not None:
            resolve_mdt_template_version(db, owner=owner, template_id=template_id)
        row = db.scalar(select(MDTMeetingTemplatePreference).where(
            MDTMeetingTemplatePreference.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        current = utcnow()
        if row is None:
            db.add(MDTMeetingTemplatePreference(meeting_id=meeting.id, template_id=template_id, updated_at=current))
        else:
            row.template_id, row.updated_at = template_id, current
        meeting.updated_at = current
        db.flush()
        result = _projection(db, meeting_id=meeting.id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def set_mdt_preparation_patient_template_selection(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    patient_id: UUID, selection_mode: str, template_id: UUID | None = None,
) -> dict[str, object]:
    """Set a patient override only while the meeting is still preparing."""
    if selection_mode not in {"inherit", "selected"} or ((selection_mode == "selected") != (template_id is not None)):
        raise AppError(422, "validation_error", "Patient template selection is invalid")
    try:
        owner, _root, meeting = _begin_preparation_mutation(
            db, actor_user_id=actor_user_id, transcript_id=transcript_id, meeting_id=meeting_id,
        )
        patient = db.scalar(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.id == patient_id,
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
        if patient is None:
            raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")
        if template_id is not None:
            resolve_mdt_template_version(db, owner=owner, template_id=template_id)
        row = db.scalar(select(MDTPatientTemplatePreference).where(
            MDTPatientTemplatePreference.meeting_id == meeting.id,
            MDTPatientTemplatePreference.patient_id == patient.id,
        ).with_for_update().execution_options(populate_existing=True))
        current = utcnow()
        if row is None:
            db.add(MDTPatientTemplatePreference(
                meeting_id=meeting.id, patient_id=patient.id, selection_mode=selection_mode,
                template_id=template_id, updated_at=current,
            ))
        else:
            row.selection_mode, row.template_id, row.updated_at = selection_mode, template_id, current
        meeting.updated_at = current
        db.flush()
        result = _projection(db, meeting_id=meeting.id)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def resolve_effective_mdt_template(
    db: Session, *, actor_user_id: UUID, transcript_id: UUID,
    meeting_id: UUID, patient_id: UUID, allow_closed_owner_followup: bool = False,
) -> EffectiveMDTTemplate:
    """Resolve current owner-available template/version under room locks.

    Call before queueing; keep this transaction open through binding the returned
    version to the generated document. Preference writers take the same room
    lock, so a concurrent selection change cannot race the queue decision.
    """
    owner, _root, meeting = _owner_meeting(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=True,
    )
    if meeting.status != "open" and not allow_closed_owner_followup:
        raise AppError(409, "mdt_room_closed", "Closed meetings cannot accept new drafts")
    assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
    patient = db.scalar(select(MDTPatientAgendaEntry).where(
        MDTPatientAgendaEntry.id == patient_id,
        MDTPatientAgendaEntry.meeting_id == meeting.id,
    ).execution_options(populate_existing=True).with_for_update())
    if patient is None:
        raise AppError(404, "mdt_patient_entry_not_found", "MDT patient entry not found")
    default_row, patient_row = _read_preference_rows(
        db, meeting_id=meeting.id, patient_id=patient.id, lock=True,
    )
    inherits = patient_row is None or patient_row.selection_mode == "inherit"
    effective_id = (
        default_row.template_id if default_row is not None else None
    ) if inherits else patient_row.template_id
    if effective_id is None:
        raise AppError(409, "mdt_template_required", "Choose a meeting or patient template before generating")
    template, version = resolve_mdt_template_version(db, owner=owner, template_id=effective_id)
    return EffectiveMDTTemplate(
        template=template, version=version,
        selection_source="meeting_default" if inherits else "patient_override",
        inherits_meeting_default=inherits,
    )
