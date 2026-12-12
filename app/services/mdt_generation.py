"""Host-only MDT patient draft queueing, without provider execution."""
from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    GeneratedDocument, GeneratedDocumentGeneratorType, GeneratedDocumentStatus,
    PromptTemplate, TemplateMode, Transcript, User, utcnow,
)
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.llm_backup import freeze_backup_selection
from app.services.llm_checker_selection import freeze_hallucination_check_selection
from app.services.llm_generation_provider import require_frozen_backup_matches, resolve_new_writing_provider
from app.services.mdt_control import assert_mdt_host_controller
from app.services.mdt_ingestion import _lock_team_for_mdt_intake
from app.services.mdt_generation_preferences import (
    _read_preference_rows, resolve_effective_mdt_template, resolve_mdt_template_version,
)
from app.services.mdt_rooms import _meeting_scope
from app.services.mdt_snapshots import create_mdt_patient_source_snapshot
from app.services.security_audit import record_security_event
from app.services.team_transfer import assert_owner_transfer_admission_open
from app.services.task_outbox import try_publish_task_dispatch_safely
from app.services.templates import (
    GENERATION_WAIT_FOR_TRANSCRIPT_SNAPSHOT_KEY,
    NOTE_GENERATION_OPTIONS_SNAPSHOT_KEY,
    _flush_generated_document_with_quota,
    _generation_usage_event,
    _note_generation_options_for_user,
    _record_generation_usage_event,
    _structured_section_definitions_snapshot,
    _template_version_config,
    set_generated_document_text,
)


def queue_mdt_patient_draft(
    db: Session,
    actor: User,
    *,
    transcript_id: UUID,
    meeting_id: UUID,
    patient_id: UUID,
    controller_epoch: int,
    template_id: UUID | None = None,
    request=None,
) -> GeneratedDocument:
    """Accept one exact patient snapshot and queue its durable generation task.

    The generated document, source snapshot, token reservation, and outbox row
    share one commit. No provider is called here. The ordinary generation
    worker explicitly rejects MDT snapshot documents until MDT execution has
    its own redaction and content-boundary path.
    """
    dispatch_task_id = None
    document: GeneratedDocument | None = None
    try:
        assert_mdt_host_controller(
            db, actor_user_id=actor.id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch,
        )
        owner = db.scalar(select(User).where(User.id == actor.id).with_for_update()
                          .execution_options(populate_existing=True))
        if owner is None or owner.is_system_admin or owner.team_id is None:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if (root.owner_user_id != owner.id or root.team_id != owner.team_id
                or meeting.id != meeting_id or meeting.status != "open"):
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        # Same order as MDT intake: after owner/root/room locks, acquire Team
        # KEY SHARE NOWAIT before touching provider configuration rows.
        _lock_team_for_mdt_intake(db, team_id=owner.team_id)

        if template_id is None:
            effective = resolve_effective_mdt_template(
                db, actor_user_id=owner.id, transcript_id=transcript_id,
                meeting_id=meeting_id, patient_id=patient_id,
            )
            template = effective.template
            template_version = effective.version
        else:
            # Internal callers may still pin a template explicitly. The host
            # API intentionally omits this path and always uses room prefs.
            template, template_version = resolve_mdt_template_version(db, owner=owner, template_id=template_id)
        template_config = _template_version_config(template_version)
        writing_provider = resolve_new_writing_provider(db, owner)
        config = writing_provider.config

        # This validates same-room patient membership and the current capture
        # workspace, decrypts only assigned source, and persists it encrypted.
        snapshot = create_mdt_patient_source_snapshot(
            db, actor_user_id=owner.id, transcript_id=root.id,
            meeting_id=meeting.id, patient_id=patient_id,
        )
        document_id = uuid4()
        document = GeneratedDocument(
            id=document_id,
            owner_user_id=owner.id,
            team_id=root.team_id,
            transcript_id=root.id,
            transcript_version_id=None,
            mdt_patient_source_snapshot_id=snapshot["id"],
            redaction_run_id=None,
            generator_type=GeneratedDocumentGeneratorType.template,
            template_version_id=template_version.id,
            quick_action_version_id=None,
            llm_config_id=config.id,
            source_template_name=template.name,
            source_quick_action_name=None,
            prompt_snapshot_text=template_version.prompt_text,
            structured_context_json=None,
            generation_snapshot_json={
                NOTE_GENERATION_OPTIONS_SNAPSHOT_KEY:
                    _note_generation_options_for_user(db, user_id=owner.id),
                GENERATION_WAIT_FOR_TRANSCRIPT_SNAPSHOT_KEY: False,
                "mdt_patient_source_fingerprint": snapshot["source_fingerprint"],
                **({"submitted_template_config": template_config.model_dump(mode="json")}
                   if template_config is not None else {}),
            },
            working_note_mode_snapshot=None,
            freeform_working_note_snapshot_encrypted=None,
            structured_working_note_snapshot_json=None,
            structured_section_definitions_json=_structured_section_definitions_snapshot(template_config),
            status=GeneratedDocumentStatus.queued,
            title="MDT patient draft",
            document_mode=template_version.mode,
            original_output_text_encrypted="",
            edited_output_text_encrypted="",
            is_edited=False,
            retention_expires_at=root.retention_expires_at,
            model_used=writing_provider.model_name,
            llm_adapter_kind=config.adapter_kind.value,
            llm_base_url=config.base_url,
            llm_provider_config_json=dict(config.provider_config_json or {}),
        )
        document.regeneration_lineage_id = document.id
        freeze_backup_selection(db, source=document, owner_user_id=owner.id, team_id=root.team_id)
        if writing_provider.uses_backup:
            require_frozen_backup_matches(
                db, source=document, config_id=config.id, model_name=writing_provider.model_name,
            )
        freeze_hallucination_check_selection(
            db, source=document, owner_user_id=owner.id,
            applicable=template_version.mode is TemplateMode.structured,
        )
        set_generated_document_text(
            db, document=document, field="original_output_text_encrypted", plaintext="",
        )
        set_generated_document_text(
            db, document=document, field="edited_output_text_encrypted", plaintext="",
        )
        set_generated_document_text(
            db, document=document, field="freeform_working_note_snapshot_encrypted", plaintext=None,
        )
        set_generated_document_text(
            db, document=document, field="dictation_snapshot_encrypted", plaintext=None,
        )
        set_generated_document_text(
            db, document=document, field="generation_steering_text_encrypted", plaintext=None,
        )

        _document, dispatch_task_id = _flush_generated_document_with_quota(
            db, document=document, transcript=root, config=config,
            mdt_snapshot_source_text=snapshot["text"],
        )
        # Last lease/retention check runs after provider/quota, source and
        # document locks and immediately before the transaction is committed.
        assert_mdt_host_controller(
            db, actor_user_id=owner.id, transcript_id=root.id,
            meeting_id=meeting.id, controller_epoch=controller_epoch,
        )
        if root.retention_expires_at <= utcnow():
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        _record_generation_usage_event(
            db, event="llm_generation_queued", document=document, config=config,
        )
    except Exception:
        db.rollback()
        raise

    if dispatch_task_id is not None:
        try_publish_task_dispatch_safely(dispatch_task_id)
    assert document is not None
    db.refresh(document)
    record_security_event(
        db, action="generation_queued", actor=owner, target=owner,
        team_id=document.team_id, request=request,
        details={
            "category": "generated_document", "outcome": "success",
            "object_type": "generated_document", "object_id": str(document.id),
            "generator_type": GeneratedDocumentGeneratorType.template.value,
            "transcript_id": str(document.transcript_id),
            "template_id": str(template.id), "llm_config_id": str(document.llm_config_id),
            "mdt_patient_source_snapshot_id": str(document.mdt_patient_source_snapshot_id),
        },
    )
    return document


def queue_mdt_all_patient_drafts(
    db: Session,
    actor: User,
    *,
    transcript_id: UUID,
    meeting_id: UUID,
    controller_epoch: int,
    request=None,
) -> dict[str, object]:
    """Queue one separate draft per eligible room patient in one transaction.

    The room, controller, selection, agenda and template choices form a single
    click-time snapshot. Only deliberately safe omissions are returned; any
    other failure rolls back the entire batch. Dispatch publication happens
    after the durable batch commit.
    """
    dispatch_ids: list[UUID] = []
    documents: list[tuple[GeneratedDocument, UUID, UUID]] = []
    skipped: list[dict[str, object]] = []
    owner: User | None = None
    try:
        assert_mdt_host_controller(
            db, actor_user_id=actor.id, transcript_id=transcript_id,
            meeting_id=meeting_id, controller_epoch=controller_epoch,
        )
        owner = db.scalar(select(User).where(User.id == actor.id).with_for_update()
                          .execution_options(populate_existing=True))
        if owner is None or owner.is_system_admin or owner.team_id is None:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=True)
        if (root.owner_user_id != owner.id or root.team_id != owner.team_id
                or meeting.id != meeting_id or meeting.status != "open"):
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        assert_owner_transfer_admission_open(db, owner_user_id=owner.id)
        control = db.scalar(select(MDTControlState).where(
            MDTControlState.meeting_id == meeting.id,
        ).execution_options(populate_existing=True).with_for_update())
        selection = db.scalar(select(MDTSelectionTimeline).where(
            MDTSelectionTimeline.meeting_id == meeting.id,
        ).execution_options(populate_existing=True).with_for_update())
        if control is None:
            raise AppError(409, "mdt_capture_state_unknown", "Capture state is unavailable")
        if control.capture_state == "recording":
            if selection is None:
                raise AppError(409, "mdt_capture_state_unknown", "Patient selection state is unavailable")
            if selection.selected_patient_id is not None:
                raise AppError(409, "mdt_patient_scope_conflict", "Select No patient before generating all drafts")
        elif control.capture_state not in {"paused", "stopped"}:
            raise AppError(409, "mdt_generation_phase_invalid", "Pause or stop capture before generating all drafts")

        patients = list(db.scalars(select(MDTPatientAgendaEntry).where(
            MDTPatientAgendaEntry.meeting_id == meeting.id,
        ).order_by(MDTPatientAgendaEntry.position, MDTPatientAgendaEntry.id)
          .execution_options(populate_existing=True).with_for_update()))
        _lock_team_for_mdt_intake(db, team_id=owner.team_id)

        # Resolve every preference and exact version before creating any
        # snapshot. The room lock prevents changes to these choices mid-batch.
        configured: list[tuple[MDTPatientAgendaEntry, UUID]] = []
        for patient in patients:
            default_row, patient_row = _read_preference_rows(
                db, meeting_id=meeting.id, patient_id=patient.id, lock=True,
            )
            inherits = patient_row is None or patient_row.selection_mode == "inherit"
            effective_id = (
                default_row.template_id if default_row is not None else None
            ) if inherits else patient_row.template_id
            if effective_id is None:
                skipped.append({"patient_id": patient.id, "reason": "no_template"})
                continue
            configured.append((patient, effective_id))

        # Acquire all configured template rows in one global order before any
        # resolver reads versions. This prevents overlapping batches with
        # different agenda order from deadlocking on template locks.
        template_ids = sorted({template_id for _patient, template_id in configured}, key=str)
        locked_templates: set[UUID] = set()
        for template_id in template_ids:
            locked = db.scalar(select(PromptTemplate).where(
                PromptTemplate.id == template_id,
            ).execution_options(populate_existing=True).with_for_update())
            if locked is not None:
                locked_templates.add(template_id)

        eligible: list[tuple[MDTPatientAgendaEntry, object, object]] = []
        for patient, template_id in configured:
            if template_id not in locked_templates:
                skipped.append({"patient_id": patient.id, "reason": "no_template"})
                continue
            try:
                template, version = resolve_mdt_template_version(
                    db, owner=owner, template_id=template_id,
                )
            except AppError as exc:
                if exc.code == "mdt_template_unavailable":
                    skipped.append({"patient_id": patient.id, "reason": "no_template"})
                    continue
                raise
            eligible.append((patient, template, version))

        viable: list[tuple[MDTPatientAgendaEntry, object, object, dict[str, object]]] = []
        for patient, template, template_version in eligible:
            try:
                snapshot = create_mdt_patient_source_snapshot(
                    db, actor_user_id=owner.id, transcript_id=root.id,
                    meeting_id=meeting.id, patient_id=patient.id,
                )
            except AppError as exc:
                if exc.code == "mdt_snapshot_source_empty":
                    skipped.append({"patient_id": patient.id, "reason": "no_source"})
                    continue
                raise
            viable.append((patient, template, template_version, snapshot))

        if viable:
            writing_provider = resolve_new_writing_provider(db, owner)
            config = writing_provider.config
            for patient, template, template_version, snapshot in viable:

                template_config = _template_version_config(template_version)
                document = GeneratedDocument(
                    id=uuid4(), owner_user_id=owner.id, team_id=root.team_id,
                    transcript_id=root.id, transcript_version_id=None,
                    mdt_patient_source_snapshot_id=snapshot["id"], redaction_run_id=None,
                    generator_type=GeneratedDocumentGeneratorType.template,
                    template_version_id=template_version.id, quick_action_version_id=None,
                    llm_config_id=config.id, source_template_name=template.name,
                    source_quick_action_name=None, prompt_snapshot_text=template_version.prompt_text,
                    structured_context_json=None,
                    generation_snapshot_json={
                        NOTE_GENERATION_OPTIONS_SNAPSHOT_KEY:
                            _note_generation_options_for_user(db, user_id=owner.id),
                        GENERATION_WAIT_FOR_TRANSCRIPT_SNAPSHOT_KEY: False,
                        "mdt_patient_source_fingerprint": snapshot["source_fingerprint"],
                        **({"submitted_template_config": template_config.model_dump(mode="json")}
                           if template_config is not None else {}),
                    },
                    working_note_mode_snapshot=None,
                    freeform_working_note_snapshot_encrypted=None,
                    structured_working_note_snapshot_json=None,
                    structured_section_definitions_json=_structured_section_definitions_snapshot(template_config),
                    status=GeneratedDocumentStatus.queued, title="MDT patient draft",
                    document_mode=template_version.mode,
                    original_output_text_encrypted="", edited_output_text_encrypted="",
                    is_edited=False, retention_expires_at=root.retention_expires_at,
                    model_used=writing_provider.model_name,
                    llm_adapter_kind=config.adapter_kind.value, llm_base_url=config.base_url,
                    llm_provider_config_json=dict(config.provider_config_json or {}),
                )
                document.regeneration_lineage_id = document.id
                freeze_backup_selection(db, source=document, owner_user_id=owner.id, team_id=root.team_id)
                if writing_provider.uses_backup:
                    require_frozen_backup_matches(
                        db, source=document, config_id=config.id, model_name=writing_provider.model_name,
                    )
                freeze_hallucination_check_selection(
                    db, source=document, owner_user_id=owner.id,
                    applicable=template_version.mode is TemplateMode.structured,
                )
                for field, plaintext in (
                    ("original_output_text_encrypted", ""),
                    ("edited_output_text_encrypted", ""),
                    ("freeform_working_note_snapshot_encrypted", None),
                    ("dictation_snapshot_encrypted", None),
                    ("generation_steering_text_encrypted", None),
                ):
                    set_generated_document_text(db, document=document, field=field, plaintext=plaintext)
                _document, dispatch_id = _flush_generated_document_with_quota(
                    db, document=document, transcript=root, config=config,
                    mdt_snapshot_source_text=snapshot["text"],
                )
                _record_generation_usage_event(
                    db, event="llm_generation_queued", document=document, config=config,
                    commit=False,
                )
                documents.append((document, patient.id, template.id))
                dispatch_ids.append(dispatch_id)

        # Recheck lease and retention after all patient/source/quota locks.
        assert_mdt_host_controller(
            db, actor_user_id=owner.id, transcript_id=root.id,
            meeting_id=meeting.id, controller_epoch=controller_epoch,
        )
        if root.retention_expires_at <= utcnow():
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        db.commit()
    except Exception:
        db.rollback()
        raise

    for dispatch_id in dispatch_ids:
        try:
            try_publish_task_dispatch_safely(dispatch_id)
        except Exception:
            # Durable outbox rows remain the retry authority.
            continue
    for document, _patient_id, _template_id in documents:
        _generation_usage_event(
            event="llm_generation_queued", document=document,
            config=writing_provider.config,
        )
    for document, patient_id, template_id in documents:
        record_security_event(
            db, action="generation_queued", actor=owner, target=owner,
            team_id=document.team_id, request=request,
            details={
                "category": "generated_document", "outcome": "success",
                "object_type": "generated_document", "object_id": str(document.id),
                "generator_type": GeneratedDocumentGeneratorType.template.value,
                "transcript_id": str(document.transcript_id), "template_id": str(template_id),
                "llm_config_id": str(document.llm_config_id),
                "mdt_patient_source_snapshot_id": str(document.mdt_patient_source_snapshot_id),
                "patient_id": str(patient_id), "batch": True,
            },
        )
    return {
        "meeting_id": meeting_id,
        "queued": [
            {"patient_id": patient_id, "draft_id": document.id, "status": "queued"}
            for document, patient_id, _template_id in documents
        ],
        "skipped": skipped,
    }
