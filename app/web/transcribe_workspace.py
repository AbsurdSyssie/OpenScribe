import asyncio
import base64
from datetime import datetime
import json
import os
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..default_assets import PRIMARY_TEMPLATE_NAME
from ..db import SessionLocal
from ..errors import AppError
from ..models import (
    GeneratedDocument,
    GeneratedDocumentSection,
    PostConsultationDictation,
    PostConsultationDictationSegment,
    ClinicalEntityRun,
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    GeneratedDocumentStatus,
    HallucinationCheckStatus,
    ProviderAttempt,
    GeneratedDocumentGeneratorType,
    RedactionRun,
    RedactionRunStatus,
    SessionAuthLevel,
    SessionStatus,
    SttSelectionPurpose,
    TeamRole,
    TemplateMode,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobKind,
    TranscriptIngestionJobStatus,
    TranscriptIngestionMode,
    TranscriptManualPiiEntity,
    TranscriptStatus,
    TranscriptStreamSession,
    TranscriptStreamStatus,
    TranscriptStreamWindow,
    TranscriptStreamWindowStatus,
    TranscriptVersion,
    User,
    UserSession,
    UserStatus,
    utcnow,
)
from ..schemas import (
    EMIS_SECTION_KEYS,
    EMIS_SECTION_LABELS,
    TranscriptDetail,
    TranscriptIngestionAccepted,
    TranscriptIngestionJobDetail,
    TranscriptListItem,
    TranscriptPiiEntityDetail,
    TranscriptPiiEntitySummary,
    TranscribeWorkspaceDetail,
)
from ..schemas.transcripts import WorkingNoteDetail
from ..services.auth import determine_auth_level, resolve_authenticated_session, revoke_session_by_token, session_token_hash
from ..services.llm import (
    active_team_llm_selection as active_team_llm_selection_service,
    get_user_llm_preference as get_user_llm_preference_service,
    resolve_user_llm as resolve_user_llm_service,
)
from ..services.workspace_revision_signals import read_workspace_revisions, revisions_enabled
from ..services.preferences import (
    effective_consultation_splitting_enabled,
    get_user_app_preferences as get_user_app_preferences_service,
)
from ..services.consultation_split_gates import consultation_splitting_available as consultation_splitting_available_service, transcript_split_enabled
from ..services.generation_presentation import generated_document_status_projection, load_generated_document_status_attempts
from ..services.dictations import (
    dictation_detail_response,
    dictation_effective_text,
    get_post_consultation_dictation,
)
from ..services.stt import active_team_stt_selection as active_team_stt_selection_service
from ..services.stt import check_selected_stt_health as check_selected_stt_health_service
from ..services.stt import resolve_selected_team_stt as resolve_selected_team_stt_service
from ..services.stt import stt_config_supports_diarization
from ..services.templates import (
    generated_document_text as generated_document_text_service,
    list_available_quick_actions_for_user as list_available_quick_actions_for_user_service,
    list_available_templates_for_user as list_available_templates_for_user_service,
    list_generated_documents_for_transcript as list_generated_documents_for_transcript_service,
    generated_document_section_text as generated_document_section_text_service,
)
from ..services.smart_phrases import list_available_smart_phrases as list_available_smart_phrases_service
from ..services.structured_transcripts import current_turns_for_response
from ..services.transcripts import (
    can_create_new_session as can_create_new_session_service,
    can_switch_transcript_ingestion_mode as can_switch_transcript_ingestion_mode_service,
    current_saved_transcript_version,
    get_active_owner_transcript as get_active_owner_transcript_service,
    latest_ingestion_job_for_transcript as latest_ingestion_job_for_transcript_service,
    ingestion_retry_source_expired as ingestion_retry_source_expired_service,
    latest_successful_ingestion_completed_at as latest_successful_ingestion_completed_at_service,
    latest_successful_ingestion_completed_at_by_transcript_id as latest_successful_ingestion_completed_at_by_transcript_id_service,
    next_live_chunk_sequence_no_for_transcript as next_live_chunk_sequence_no_for_transcript_service,
    reconcile_transcript_status as reconcile_transcript_status_service,
    manual_pii_entity_value as manual_pii_entity_value_service,
    transcript_is_expired as transcript_is_expired_service,
    transcript_draft_text as transcript_draft_text_service,
    current_pii_transcript_version as current_pii_transcript_version_service,
    transcript_working_note_mode as transcript_working_note_mode_service,
    transcript_structured_context as transcript_structured_context_service,
    transcript_version_text as transcript_version_text_service,
    working_note_detail as working_note_detail_service,
)
from ..services.redaction import (
    current_redaction_scope_filters,
    detected_pii_dismissed_entity_ids,
    redaction_entity_original_value as redaction_entity_original_value_service,
    redaction_source_offsets,
)
from ..services.clinical_nlp import clinical_entity_value as clinical_entity_value_service
from ..services.consultation_split_api import read_workspace_split_analysis, read_workspace_split_batch, read_workspace_split_intent
from ..services.consultation_split_drafts import read_split_draft
from ..services.consultation_problem_plans import read_consultation_problem_plan
from .presentation import generated_document_response, quick_action_response, smart_phrase_response, template_response
from .templates import templates


LOCALHOST_NAMES = {"localhost", "127.0.0.1", "::1", "testserver", "testclient"}
TRANSCRIPT_HISTORY_DEFAULT_LIMIT = 12
TRANSCRIPT_HISTORY_MAX_LIMIT = 24


def _earliest_retryable_ingestion_job(db: Session, *, transcript: Transcript) -> TranscriptIngestionJob | None:
    """Return the retained failed job that can be retried without skipping a live gap."""
    statement = (
        select(TranscriptIngestionJob)
        .where(
            TranscriptIngestionJob.transcript_id == transcript.id,
            TranscriptIngestionJob.status == TranscriptIngestionJobStatus.failed,
            TranscriptIngestionJob.source_audio_size_bytes.is_not(None),
            or_(TranscriptIngestionJob.source_audio_blob.is_not(None), TranscriptIngestionJob.source_audio_vault_ref.is_not(None)),
        )
    )
    if transcript.ingestion_mode is TranscriptIngestionMode.live_chunked:
        statement = statement.order_by(TranscriptIngestionJob.chunk_sequence_no.asc(), TranscriptIngestionJob.created_at.asc())
    else:
        statement = statement.order_by(TranscriptIngestionJob.created_at.desc())
    job = db.scalar(statement.limit(1))
    return job if job is not None and not ingestion_retry_source_expired_service(job) else None


def _active_transcript_stream_gap(
    db: Session,
    *,
    transcript: Transcript | None,
    owner_user_id: UUID,
    retry_job: TranscriptIngestionJob | None,
) -> dict[str, object] | None:
    if transcript is None or transcript.owner_user_id != owner_user_id:
        return None
    row = db.execute(
        select(TranscriptStreamSession, TranscriptStreamWindow, TranscriptIngestionJob)
        .join(TranscriptStreamWindow, TranscriptStreamWindow.session_id == TranscriptStreamSession.id)
        .outerjoin(TranscriptIngestionJob, TranscriptIngestionJob.transcript_stream_window_id == TranscriptStreamWindow.id)
        .where(
            TranscriptStreamSession.transcript_id == transcript.id,
            TranscriptStreamSession.owner_user_id == owner_user_id,
            TranscriptStreamSession.purpose == "conversation",
            TranscriptStreamSession.status.in_((TranscriptStreamStatus.failed, TranscriptStreamStatus.recovering)),
            TranscriptStreamWindow.status.in_((TranscriptStreamWindowStatus.failed, TranscriptStreamWindowStatus.recovering)),
            TranscriptStreamWindow.forwarded_sample_count > 0,
        )
        .order_by(TranscriptStreamSession.created_at.desc(), TranscriptStreamWindow.window_no.asc())
        .limit(1)
    ).first()
    if row is None:
        return None
    session, window, ingestion_job = row
    now = utcnow()
    recovery_in_progress = bool(
        ingestion_job is not None
        and ingestion_job.status in {
            TranscriptIngestionJobStatus.queued,
            TranscriptIngestionJobStatus.processing,
            TranscriptIngestionJobStatus.completed,
        }
    )
    recovery_available = bool(
        window.recovery_audio_vault_ref
        and window.recovery_audio_expires_at is not None
        and window.recovery_audio_expires_at > now
        and ingestion_job is None
        and not recovery_in_progress
    )
    return {
        "stream_id": str(session.id),
        "window_no": window.window_no,
        "source_start_sample_offset": window.source_start_sample_offset,
        "source_end_sample_offset": window.source_end_sample_offset,
        "forwarded_sample_count": window.forwarded_sample_count,
        "recovery_available": recovery_available,
        "recovery_in_progress": recovery_in_progress,
        "recovery_job_retry_available": bool(
            ingestion_job is not None
            and retry_job is not None
            and ingestion_job.id == retry_job.id
            and ingestion_job.status is TranscriptIngestionJobStatus.failed
            and not ingestion_retry_source_expired_service(ingestion_job)
        ),
        "recovery_expires_at": window.recovery_audio_expires_at.isoformat() if recovery_available else None,
    }


def _deepgram_stream_capable(
    db: Session,
    *,
    transcript: Transcript | None,
    current_user: User,
    stt_available: bool,
    stt_selection: object | None,
    purpose: SttSelectionPurpose = SttSelectionPurpose.conversation,
) -> bool:
    adapter_kind = None if stt_selection is None else getattr(stt_selection.config, "adapter_kind", None)
    if (
        transcript is None
        or transcript.owner_user_id != current_user.id
        or current_user.is_system_admin
        or (purpose is SttSelectionPurpose.conversation and transcript.ingestion_mode is not TranscriptIngestionMode.live_chunked)
        or not stt_available
        or stt_selection is None
        or getattr(stt_selection.config, "provider_preset", None) != "deepgram"
        or getattr(adapter_kind, "value", adapter_kind) != "generic_rest"
    ):
        return False
    try:
        from ..services.deepgram_streaming import DeepgramStreamConfig, DeepgramStreamError, validate_stream_config

        _selection, config, model_name, language = resolve_selected_team_stt_service(
            db, team_id=current_user.team_id, purpose=purpose,
        )
        validate_stream_config(DeepgramStreamConfig(
            base_url=config.base_url,
            model_name=model_name,
            language=language,
            extra_query_params=dict(config.extra_form_fields_json or {}),
        ))
    except DeepgramStreamError:
        return False
    except AppError:
        return False
    return True


def _missing_stt_selection_message(*, team_leader_email: str | None) -> str:
    if team_leader_email:
        return f"No STT configured, please ask your team leader {team_leader_email}"
    return "No STT configured, please ask your team leader."


def _active_structured_context_map(db: Session, transcript: Transcript | None) -> dict[str, list[str]]:
    if transcript is None:
        return {}
    transcript_context = transcript_structured_context_service(db, transcript=transcript)
    if not isinstance(transcript_context, dict):
        return {}
    if transcript_context.get("profile") != "emis":
        return {}
    sections = transcript_context.get("sections")
    if not isinstance(sections, dict):
        return {}
    normalized: dict[str, list[str]] = {}
    for section_key, value in sections.items():
        if not isinstance(section_key, str):
            continue
        if isinstance(value, list):
            lines = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
        elif isinstance(value, str) and value.strip():
            lines = [value.strip()]
        else:
            lines = []
        if lines:
            normalized[section_key] = lines
    return normalized


def _working_note_json_payload(working_note: object | None) -> dict | None:
    if working_note is None:
        return None
    return WorkingNoteDetail.model_validate(working_note).model_dump(mode="json")


def _document_section_lines(db: Session, document: GeneratedDocument | None) -> dict[str, list[str]]:
    if document is None:
        return {}
    line_map: dict[str, list[str]] = {}
    for section in getattr(document, "sections", []):
        raw_text = generated_document_section_text_service(db, section=section, field="edited_text_encrypted")
        lines = [line for line in raw_text.splitlines() if line.strip()]
        line_map[str(section.id)] = lines or ([raw_text.strip()] if raw_text.strip() else [])
    return line_map


def _document_section_lines_by_key(db: Session, document: GeneratedDocument | None) -> dict[str, list[str]]:
    if document is None:
        return {}
    line_map: dict[str, list[str]] = {}
    for section in getattr(document, "sections", []):
        section_key = str(section.section_key or "").strip()
        if not section_key:
            continue
        raw_text = generated_document_section_text_service(db, section=section, field="edited_text_encrypted")
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        if lines:
            line_map[section_key] = lines
    return line_map


def _default_emis_section_definitions() -> list[dict[str, str]]:
    return [{"key": key, "label": EMIS_SECTION_LABELS[key]} for key in EMIS_SECTION_KEYS]


def _order_assets_by_preferences(assets, favorite_ids: list[str] | None, default_id: str | None = None):
    if not assets:
        return assets
    favorite_position = {value: index for index, value in enumerate(favorite_ids or [])}
    return sorted(
        assets,
        key=lambda asset: (
            0 if default_id and str(asset.id) == default_id else 1,
            0
            if not default_id
            and str(getattr(asset, "name", "")).lower()
            == PRIMARY_TEMPLATE_NAME.lower()
            else 1,
            0 if str(asset.id) in favorite_position else 1,
            favorite_position.get(str(asset.id), 999),
            str(getattr(asset, "name", "")).lower(),
        ),
    )


def _order_assets_by_favourites(assets, favorite_ids: list[str] | None):
    return _order_assets_by_preferences(assets, favorite_ids)


def _preferred_template_from_preferences(available_templates, preferred_template_id: str | None):
    if preferred_template_id:
        preferred = next((template for template in available_templates if str(template.id) == preferred_template_id), None)
        if preferred is not None:
            return preferred
    return available_templates[0] if available_templates else None


def _latest_template_version(template):
    versions = sorted(getattr(template, "versions", []) or [], key=lambda version: version.version_no)
    return versions[-1] if versions else None


def _structured_section_definitions_for_template(template) -> list[dict[str, str]]:
    latest_version = _latest_template_version(template)
    if latest_version is None or latest_version.mode is not TemplateMode.structured:
        return _default_emis_section_definitions()
    config = latest_version.config_json if isinstance(latest_version.config_json, dict) else {}
    raw_sections = config.get("sections")
    if not isinstance(raw_sections, list):
        return _default_emis_section_definitions()
    ordered_sections = sorted(
        [section for section in raw_sections if isinstance(section, dict)],
        key=lambda section: section.get("section_order") if isinstance(section.get("section_order"), int) else 999,
    )
    definitions: list[dict[str, str]] = []
    for section in ordered_sections:
        section_key = section.get("section_key")
        if section_key not in EMIS_SECTION_KEYS:
            continue
        definitions.append(
            {
                "key": section_key,
                "label": EMIS_SECTION_LABELS[section_key],
            }
        )
    return definitions or _default_emis_section_definitions()


def _structured_section_definitions_for_document(document: GeneratedDocument | None) -> list[dict[str, str]]:
    snapshot = document.structured_section_definitions_json if document is not None else None
    if not isinstance(snapshot, dict):
        return []
    raw_sections = snapshot.get("sections")
    if not isinstance(raw_sections, list):
        return []
    definitions: list[dict[str, str]] = []
    ordered_sections = sorted(
        [section for section in raw_sections if isinstance(section, dict)],
        key=lambda section: section.get("section_order") if isinstance(section.get("section_order"), int) else 999,
    )
    for section in ordered_sections:
        section_key = section.get("section_key")
        if section_key not in EMIS_SECTION_KEYS:
            continue
        label = section.get("section_label")
        definitions.append(
            {
                "key": section_key,
                "label": label if isinstance(label, str) and label.strip() else EMIS_SECTION_LABELS[section_key],
            }
        )
    return definitions


def _structured_section_option_payloads(templates) -> dict[str, list[dict[str, object]]]:
    payloads: dict[str, list[dict[str, object]]] = {}
    for template in templates:
        latest_version = _latest_template_version(template)
        if latest_version is None or latest_version.mode is not TemplateMode.structured:
            continue
        definitions = _structured_section_definitions_for_template(template)
        payloads[str(template.id)] = [
            {
                "section_key": definition["key"],
                "section_label": definition["label"],
                "section_order": index,
            }
            for index, definition in enumerate(definitions)
        ]
    return payloads


def _structured_editor_sections(
    db: Session,
    *,
    generated_document: GeneratedDocument | None,
    active_structured_context: dict[str, list[str]],
    section_definitions: list[dict[str, str]] | None = None,
) -> list[dict[str, object]]:
    generated_lines = _document_section_lines_by_key(db, generated_document)
    sections: list[dict[str, object]] = []
    for definition in section_definitions or _default_emis_section_definitions():
        section_key = definition["key"]
        visible_lines = generated_lines.get(section_key)
        if visible_lines is None:
            visible_lines = list(active_structured_context.get(section_key) or [])
        rows = [{"text": line, "checked": True} for line in visible_lines if isinstance(line, str) and line.strip()]
        rows.append({"text": "", "checked": True})
        sections.append(
            {
                "key": section_key,
                "label": definition.get("label") or EMIS_SECTION_LABELS[section_key],
                "rows": rows,
            }
        )
    return sections


def _freeform_editor_rows(
    db: Session,
    *,
    generated_document: GeneratedDocument | None,
) -> list[dict[str, object]]:
    if generated_document is None:
        return [{"text": "", "checked": True}]
    if generated_document.document_mode is not TemplateMode.freeform:
        return []
    raw_text = generated_document_text_service(
        db,
        document=generated_document,
        field="edited_output_text_encrypted",
    )
    visible_lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    rows = [{"text": line, "checked": True} for line in visible_lines]
    rows.append({"text": "", "checked": True})
    return rows


def _generated_note_has_content(db: Session, document: GeneratedDocument | None) -> bool:
    if document is None:
        return False
    if document.document_mode is TemplateMode.structured:
        return any(lines for lines in _document_section_lines_by_key(db, document).values())
    raw_text = generated_document_text_service(
        db,
        document=document,
        field="edited_output_text_encrypted",
    )
    return bool(raw_text.strip())


def _transcript_has_content(db: Session, transcript: Transcript) -> bool:
    return _transcript_content_by_id_for_history_page(db, [transcript])[transcript.id]

def _derived_content_by_transcript_id(
    db: Session,
    transcripts: list[Transcript],
    *,
    owner_user_id: UUID,
) -> dict[UUID, bool]:
    """Batch owner-scoped presence checks for transcript-derived sources."""
    transcript_ids = [row.id for row in transcripts if row.owner_user_id == owner_user_id]
    content_by_id: dict[UUID, bool] = {row.id: False for row in transcripts}
    if not transcript_ids:
        return content_by_id

    for transcript in transcripts:
        if transcript.id not in transcript_ids:
            continue
        # Presence only: saved envelopes and structured working-note metadata
        # are enough to require confirmation; these sources are never opened.
        content_by_id[transcript.id] = bool(
            transcript.working_note_mode is not None
            or (transcript.freeform_working_note_encrypted or "").strip()
            or transcript.structured_context_json
        )

    dictation_rows = db.execute(
        select(
            PostConsultationDictation.transcript_id,
            PostConsultationDictation.id,
            PostConsultationDictation.combined_edited_text_encrypted,
        ).where(
            PostConsultationDictation.owner_user_id == owner_user_id,
            PostConsultationDictation.transcript_id.in_(transcript_ids),
        )
    )
    dictation_ids: set[UUID] = set()
    dictation_transcript_by_id: dict[UUID, tuple[UUID, str | None]] = {}
    for transcript_id, dictation_id, combined_envelope in dictation_rows:
        dictation_transcript_by_id[dictation_id] = (transcript_id, combined_envelope)
        dictation_ids.add(dictation_id)
    if dictation_ids:
        transcripts_with_segments = set(db.scalars(
            select(PostConsultationDictation.transcript_id)
            .join(
                PostConsultationDictationSegment,
                PostConsultationDictationSegment.post_consultation_dictation_id == PostConsultationDictation.id,
            )
            .where(
                PostConsultationDictation.owner_user_id == owner_user_id,
                PostConsultationDictation.id.in_(dictation_ids),
            )
        ))
        for dictation_id, (transcript_id, combined_envelope) in dictation_transcript_by_id.items():
            if (combined_envelope or "").strip() or transcript_id in transcripts_with_segments:
                content_by_id[transcript_id] = True

    ready_documents = db.scalars(
        select(GeneratedDocument.transcript_id).where(
            GeneratedDocument.owner_user_id == owner_user_id,
            GeneratedDocument.transcript_id.in_(transcript_ids),
            GeneratedDocument.status == GeneratedDocumentStatus.ready,
            GeneratedDocument.edited_output_text_encrypted.is_not(None),
            GeneratedDocument.edited_output_text_encrypted != "",
        )
    )
    for transcript_id in ready_documents:
        content_by_id[transcript_id] = True
    for transcript_id in db.scalars(
        select(GeneratedDocument.transcript_id)
        .join(GeneratedDocumentSection, GeneratedDocumentSection.generated_document_id == GeneratedDocument.id)
        .where(
            GeneratedDocument.owner_user_id == owner_user_id,
            GeneratedDocument.transcript_id.in_(transcript_ids),
            GeneratedDocument.status == GeneratedDocumentStatus.ready,
            GeneratedDocumentSection.edited_text_encrypted.is_not(None),
            GeneratedDocumentSection.edited_text_encrypted != "",
        )
    ):
        content_by_id[transcript_id] = True
    return content_by_id


def _transcript_content_by_id_for_history_page(
    db: Session,
    transcripts: list[Transcript],
) -> dict[UUID, bool]:
    """Use presence flags for saved text, with a decrypt fallback for legacy NULLs."""
    result: dict[UUID, bool] = {}
    missing: list[UUID] = []
    for transcript in transcripts:
        draft_present = transcript.current_draft_has_content
        if draft_present is None:
            draft_present = bool((transcript_draft_text_service(db, transcript=transcript) or "").strip())
        result[transcript.id] = draft_present
        if not draft_present:
            missing.append(transcript.id)
    if not missing:
        return result

    # Per-version flags preserve nonempty historical versions after blank draft
    # edits, and disappear automatically when individual versions are deleted.
    for transcript_id in db.scalars(
        select(TranscriptVersion.transcript_id)
        .where(
            TranscriptVersion.transcript_id.in_(missing),
            TranscriptVersion.has_content.is_(True),
        )
        .distinct()
    ):
        result[transcript_id] = True

    unresolved = [tid for tid in missing if not result[tid]]
    if not unresolved:
        return result
    versions = db.scalars(
        select(TranscriptVersion)
        .where(
            TranscriptVersion.transcript_id.in_(unresolved),
            TranscriptVersion.has_content.is_(None),
        )
        .execution_options(yield_per=100)
    )
    try:
        for batch in versions.partitions(100):
            for version in batch:
                if not result[version.transcript_id]:
                    result[version.transcript_id] = bool(
                        (transcript_version_text_service(db, transcript_version=version) or "").strip()
                    )
    finally:
        versions.close()
    return result

def transcript_list_item_response(
    db: Session,
    transcript: Transcript,
    *,
    ingestion_completion_times: dict[UUID, datetime] | None = None,
    has_transcript_content_by_id: dict[UUID, bool] | None = None,
    has_saved_content_by_id: dict[UUID, bool] | None = None,
) -> TranscriptListItem:
    payload = TranscriptListItem.model_validate(transcript, from_attributes=True).model_dump()
    if has_transcript_content_by_id is None:
        has_transcript_content = _transcript_has_content(db, transcript)
    else:
        has_transcript_content = has_transcript_content_by_id.get(transcript.id, False)
    payload["has_transcript_content"] = has_transcript_content
    if has_saved_content_by_id is None:
        has_derived_content = _derived_content_by_transcript_id(
            db,
            [transcript],
            owner_user_id=transcript.owner_user_id,
        ).get(transcript.id, False)
        payload["has_saved_content"] = has_transcript_content or has_derived_content
    else:
        payload["has_saved_content"] = has_saved_content_by_id.get(transcript.id, False)
    if ingestion_completion_times is None:
        payload["latest_successful_ingestion_completed_at"] = latest_successful_ingestion_completed_at_service(
            db,
            transcript_id=transcript.id,
        )
    else:
        payload["latest_successful_ingestion_completed_at"] = ingestion_completion_times.get(transcript.id)
    working_note_mode = transcript_working_note_mode_service(db, transcript=transcript)
    payload["working_note_mode"] = working_note_mode
    payload["has_working_note"] = working_note_mode is not None
    return TranscriptListItem.model_validate(payload)


def _normalize_transcript_history_limit(limit: int | None) -> int:
    if limit is None:
        return TRANSCRIPT_HISTORY_DEFAULT_LIMIT
    return min(max(limit, 1), TRANSCRIPT_HISTORY_MAX_LIMIT)


def _encode_transcript_history_cursor(transcript: Transcript) -> str:
    payload = {
        "created_at": (transcript.first_content_at or transcript.created_at).isoformat(),
        "id": str(transcript.id),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_transcript_history_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    if not cursor:
        return None
    try:
        padded = cursor + ("=" * (-len(cursor) % 4))
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        created_at = datetime.fromisoformat(str(payload["created_at"]))
        transcript_id = UUID(str(payload["id"]))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AppError(400, "invalid_cursor", "Transcript history cursor is invalid") from exc
    return created_at, transcript_id


def list_transcript_history_page(
    db: Session,
    current_user: User,
    *,
    limit: int | None = None,
    cursor: str | None = None,
    include_transcript: Transcript | None = None,
) -> dict[str, object]:
    page_limit = _normalize_transcript_history_limit(limit)
    decoded_cursor = _decode_transcript_history_cursor(cursor)
    from app.services.transcripts import active_transcript_condition, transcript_is_expired

    history_at = func.coalesce(Transcript.first_content_at, Transcript.created_at)
    conditions = [Transcript.owner_user_id == current_user.id, Transcript.is_mdt.is_(False), active_transcript_condition()]
    if decoded_cursor is not None:
        cursor_history_at, cursor_id = decoded_cursor
        conditions.append(
            or_(
                history_at < cursor_history_at,
                and_(history_at == cursor_history_at, Transcript.id < cursor_id),
            )
        )
    rows = list(
        db.scalars(
            select(Transcript)
            .where(*conditions)
            .order_by(history_at.desc(), Transcript.id.desc())
            .limit(page_limit + 1)
        )
    )
    page_rows = rows[:page_limit]
    has_more = len(rows) > page_limit
    next_cursor = _encode_transcript_history_cursor(page_rows[-1]) if has_more and page_rows else None
    if (
        include_transcript is not None
        and include_transcript.owner_user_id == current_user.id
        and not include_transcript.is_mdt
        and not transcript_is_expired(include_transcript)
    ):
        page_ids = {transcript.id for transcript in page_rows}
        if include_transcript.id not in page_ids:
            page_rows.append(include_transcript)
    ingestion_completion_times = latest_successful_ingestion_completed_at_by_transcript_id_service(
        db,
        transcript_ids=[transcript.id for transcript in page_rows],
    )
    has_transcript_content_by_id = _transcript_content_by_id_for_history_page(
        db,
        page_rows,
    )
    saved_content_by_id = dict(has_transcript_content_by_id)
    derived_content_by_id = _derived_content_by_transcript_id(
        db,
        page_rows,
        owner_user_id=current_user.id,
    )
    for transcript_id, has_content in derived_content_by_id.items():
        saved_content_by_id[transcript_id] = saved_content_by_id.get(transcript_id, False) or has_content
    return {
        "items": [
            transcript_list_item_response(
                db,
                transcript,
                ingestion_completion_times=ingestion_completion_times,
                has_transcript_content_by_id=has_transcript_content_by_id,
                has_saved_content_by_id=saved_content_by_id,
            )
            for transcript in page_rows
        ],
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def _pii_entity_response(
    *,
    id,
    entity_type: str,
    placeholder: str,
    occurrence_count: int,
    source: str,
    value: str | None,
    include_values: bool,
    dismissed: bool = False,
    start_index: int | None = None,
    end_index: int | None = None,
) -> TranscriptPiiEntitySummary | TranscriptPiiEntityDetail:
    if include_values:
        return TranscriptPiiEntityDetail(
            id=id,
            entity_type=entity_type,
            value=value or "",
            placeholder=placeholder,
            occurrence_count=occurrence_count,
            source=source,
            has_value=True,
            dismissed=dismissed,
            start_index=start_index,
            end_index=end_index,
        )
    return TranscriptPiiEntitySummary(
        id=id,
        entity_type=entity_type,
        placeholder=placeholder,
        occurrence_count=occurrence_count,
        source=source,
        has_value=True,
        dismissed=dismissed,
        start_index=start_index,
        end_index=end_index,
    )


def _structured_current_version(db: Session, transcript: Transcript) -> TranscriptVersion | None:
    return current_pii_transcript_version_service(db, transcript=transcript)


def _flat_current_version(db: Session, transcript: Transcript) -> TranscriptVersion | None:
    if transcript.status is not TranscriptStatus.ready:
        return None
    draft_text = transcript_draft_text_service(db, transcript=transcript) or ""
    if not draft_text.strip():
        return None
    if transcript.source_revision == 0:
        # Preserve digest/history lookup for roots that predate fenced editing.
        return current_pii_transcript_version_service(db, transcript=transcript, plaintext=draft_text)
    return current_saved_transcript_version(db, transcript=transcript, draft_text=draft_text)


def _latest_clinical_run(
    db: Session, transcript: Transcript, *, flat_version_id: UUID | None,
) -> ClinicalEntityRun | None:
    query = select(ClinicalEntityRun).where(
        ClinicalEntityRun.transcript_id == transcript.id,
        ClinicalEntityRun.owner_user_id == transcript.owner_user_id,
        ClinicalEntityRun.team_id == transcript.team_id,
    )
    if transcript.last_team_transfer_at is not None:
        query = query.where(ClinicalEntityRun.created_at >= transcript.last_team_transfer_at)
    if transcript.current_draft_turns_encrypted is None:
        if flat_version_id is None:
            return None
        query = query.where(ClinicalEntityRun.transcript_version_id == flat_version_id)
    return db.scalar(query.order_by(ClinicalEntityRun.created_at.desc(), ClinicalEntityRun.id.desc()).limit(1))


def transcript_pii_entities_response(
    db: Session,
    transcript: Transcript | None,
    *,
    include_values: bool = False,
) -> list[TranscriptPiiEntitySummary | TranscriptPiiEntityDetail]:
    if transcript is None:
        return []
    structured = transcript.current_draft_turns_encrypted is not None
    current_text = ""
    if structured or transcript.status is TranscriptStatus.ready:
        current_text = transcript_draft_text_service(db, transcript=transcript) or ""
    current_version = (
        current_pii_transcript_version_service(db, transcript=transcript, plaintext=current_text)
        if structured
        else (_flat_current_version(db, transcript) if transcript.status is TranscriptStatus.ready and current_text.strip() else None)
    )
    version_id = current_version.id if current_version is not None else None
    query = select(RedactionRun).where(
        RedactionRun.transcript_id == transcript.id,
        RedactionRun.owner_user_id == transcript.owner_user_id,
        *current_redaction_scope_filters(transcript),
    )
    redaction_run = db.scalar(
        query.where(RedactionRun.transcript_version_id == version_id)
        .order_by(RedactionRun.created_at.desc(), RedactionRun.id.desc())
        .limit(1)
    ) if version_id is not None else None
    actionable_run_id = None
    if (
        transcript.status is TranscriptStatus.ready
        and current_text.strip()
        and current_version is not None
        and redaction_run is not None
        and redaction_run.status is RedactionRunStatus.succeeded
    ):
        actionable_run_id = redaction_run.id
    if redaction_run is None or redaction_run.status is not RedactionRunStatus.succeeded:
        detected_entities = []
    else:
        dismissed_entity_ids = (
            detected_pii_dismissed_entity_ids(db, run=redaction_run)
            if redaction_run.id == actionable_run_id
            else frozenset()
        )
        source_offsets = redaction_source_offsets(db, run=redaction_run) if redaction_run.id == actionable_run_id else {}
        detected_entities = [
            _pii_entity_response(
                id=entity.id if entity.id in source_offsets else None,
                entity_type=entity.entity_type,
                value=redaction_entity_original_value_service(db, entity=entity) if include_values else None,
                placeholder=entity.placeholder,
                occurrence_count=entity.occurrence_count,
                source="detected",
                include_values=include_values,
                dismissed=entity.id in dismissed_entity_ids,
                start_index=source_offsets.get(entity.id, (None, None))[0],
                end_index=source_offsets.get(entity.id, (None, None))[1],
            )
            for entity in sorted(redaction_run.entities, key=lambda item: item.entity_order)
        ]
    manual_entities = list(
        db.scalars(
            select(TranscriptManualPiiEntity)
            .where(
                TranscriptManualPiiEntity.transcript_id == transcript.id,
                TranscriptManualPiiEntity.owner_user_id == transcript.owner_user_id,
            )
            .order_by(TranscriptManualPiiEntity.created_at.asc(), TranscriptManualPiiEntity.id.asc())
        )
    )
    clinical_run = _latest_clinical_run(db, transcript, flat_version_id=version_id)
    clinical_entities = []
    if clinical_run is not None and clinical_run.status is RedactionRunStatus.succeeded:
        for entity in sorted(clinical_run.entities, key=lambda item: item.entity_order):
            value = clinical_entity_value_service(db, entity=entity)
            if len(value.strip()) <= 1:
                continue
            clinical_entities.append(_pii_entity_response(
                id=None,
                entity_type=entity.entity_type,
                value=value if include_values else None,
                placeholder="Clinical NLP",
                occurrence_count=entity.occurrence_count,
                source="clinical",
                include_values=include_values,
            ))
    return detected_entities + clinical_entities + [
        transcript_manual_pii_entity_response(db, entity, include_values=include_values)
        for entity in manual_entities
    ]


def transcript_redaction_status_response(db: Session, transcript: Transcript | None) -> dict[str, object]:
    if transcript is None:
        return {"status": "unavailable", "entity_count": 0, "error_code": None}
    query = select(RedactionRun).where(
        RedactionRun.transcript_id == transcript.id,
        RedactionRun.owner_user_id == transcript.owner_user_id,
        *current_redaction_scope_filters(transcript),
    )
    structured = transcript.current_draft_turns_encrypted is not None
    version = _structured_current_version(db, transcript) if structured else _flat_current_version(db, transcript)
    if version is None:
        return {"status": "not_run", "entity_count": 0, "error_code": None}
    latest_run = db.scalar(
        query.where(RedactionRun.transcript_version_id == version.id)
        .order_by(RedactionRun.created_at.desc(), RedactionRun.id.desc())
        .limit(1)
    )
    if latest_run is None:
        return {"status": "not_run", "entity_count": 0, "error_code": None}
    return {
        "status": latest_run.status.value,
        "entity_count": latest_run.entity_count,
        "error_code": latest_run.error_code,
        "transcript_version_id": str(latest_run.transcript_version_id),
    }


def transcript_clinical_nlp_status_response(db: Session, transcript: Transcript | None) -> dict[str, object]:
    if transcript is None:
        return {"status": "unavailable", "entity_count": 0, "error_code": None}
    version = _flat_current_version(db, transcript) if transcript.current_draft_turns_encrypted is None else None
    latest_run = _latest_clinical_run(db, transcript, flat_version_id=version.id if version else None)
    if latest_run is None:
        return {"status": "not_run", "entity_count": 0, "error_code": None}
    return {
        "status": latest_run.status.value,
        "entity_count": latest_run.entity_count,
        "error_code": latest_run.error_code,
    }


def transcript_manual_pii_entity_response(
    db: Session,
    entity: TranscriptManualPiiEntity,
    *,
    include_values: bool = True,
) -> TranscriptPiiEntitySummary | TranscriptPiiEntityDetail:
    return _pii_entity_response(
        id=entity.id,
        entity_type=entity.entity_type,
        value=manual_pii_entity_value_service(db, entity=entity) if include_values else None,
        placeholder="Manual",
        occurrence_count=entity.occurrence_count,
        source="manual",
        include_values=include_values,
    )


def resolve_transcribe_workspace(
    db: Session,
    *,
    current_user: User,
    transcript_id: str | None = None,
    queued_transcript_id: str | None = None,
    request=None,
    local_dev_emails: set[str] | None = None,
    request_is_localhost_only=None,
    live_stt_health_check: bool = True,
    include_html_fields: bool = True,
    compact_documents: bool = False,
) -> dict[str, object]:
    active_transcript = None
    requested_transcript_id = queued_transcript_id or transcript_id
    if requested_transcript_id:
        try:
            selected_id = UUID(requested_transcript_id)
        except ValueError:
            selected_id = None
        if selected_id is not None:
            candidate = db.get(Transcript, selected_id)
            if (
                candidate is not None
                and candidate.owner_user_id == current_user.id
                and not transcript_is_expired_service(candidate)
            ):
                active_transcript = candidate
    recent_transcript_page = list_transcript_history_page(
        db,
        current_user,
        limit=TRANSCRIPT_HISTORY_DEFAULT_LIMIT,
        include_transcript=active_transcript,
    )
    recent_transcripts = recent_transcript_page["items"]
    if active_transcript is None and recent_transcripts:
        first_recent_id = recent_transcripts[0].id
        active_transcript = db.get(Transcript, first_recent_id)
    if active_transcript is not None:
        active_transcript = reconcile_transcript_status_service(db, transcript=active_transcript)
    active_transcript_latest_job = (
        latest_ingestion_job_for_transcript_service(db, transcript_id=active_transcript.id)
        if active_transcript is not None
        else None
    )
    active_transcript_retry_job = (
        _earliest_retryable_ingestion_job(db, transcript=active_transcript)
        if active_transcript is not None
        else None
    )
    active_transcript_retry_expired = bool(
        active_transcript_retry_job is None
        and active_transcript_latest_job is not None
        and active_transcript_latest_job.status is TranscriptIngestionJobStatus.failed
        and ingestion_retry_source_expired_service(active_transcript_latest_job)
    )
    active_transcript_stream_gap = _active_transcript_stream_gap(
        db, transcript=active_transcript, owner_user_id=current_user.id,
        retry_job=active_transcript_retry_job,
    )
    active_transcript_next_live_chunk_sequence_no_upload = (
        next_live_chunk_sequence_no_for_transcript_service(db, transcript_id=active_transcript.id)
        if active_transcript is not None and active_transcript.ingestion_mode is TranscriptIngestionMode.live_chunked
        else None
    )
    team_leader_email = (
        db.scalar(
            select(User.email)
            .where(
                User.team_id == current_user.team_id,
                User.team_role == TeamRole.leader,
                User.is_system_admin.is_(False),
                User.status == UserStatus.active,
            )
            .order_by(User.created_at.asc())
        )
        if current_user.team_id is not None
        else None
    )
    stt_selection = None
    stt_available = False
    stt_status_message = None
    stt_health = None
    dictation_stt_selection = None
    dictation_stt_available = False
    dictation_stt_status_message = None
    llm_selection = None
    user_llm_preference = None
    resolved_user_llm_model = None
    if current_user.team_id is not None:
        try:
            stt_selection = active_team_stt_selection_service(db, team_id=current_user.team_id)
        except AppError:
            stt_selection = None
        if stt_selection is None:
            stt_status_message = _missing_stt_selection_message(team_leader_email=team_leader_email)
        else:
            stt_available = True
            stt_health = check_selected_stt_health_service(
                db,
                current_user,
                purpose=SttSelectionPurpose.conversation,
                cache_only=not live_stt_health_check,
            )
        try:
            dictation_stt_selection = active_team_stt_selection_service(
                db,
                team_id=current_user.team_id,
                purpose=SttSelectionPurpose.post_consultation_dictation,
            )
        except AppError:
            dictation_stt_selection = None
        if dictation_stt_selection is None:
            dictation_stt_status_message = _missing_stt_selection_message(team_leader_email=team_leader_email)
        else:
            dictation_stt_available = True
        try:
            llm_selection = active_team_llm_selection_service(db, team_id=current_user.team_id)
        except AppError:
            llm_selection = None
    if not current_user.is_system_admin and current_user.team_id is not None:
        try:
            _, _, resolved_user_llm_model, user_llm_preference = resolve_user_llm_service(db, current_user)
        except AppError:
            user_llm_preference = get_user_llm_preference_service(db, current_user)
    user_app_preference = (
        get_user_app_preferences_service(db, current_user)
        if current_user.team_id is not None and not current_user.is_system_admin
        else None
    )
    consultation_splitting_available = consultation_splitting_available_service(current_user)
    consultation_splitting_enabled = (
        transcript_split_enabled(db, current_user, active_transcript)
        if active_transcript is not None
        else effective_consultation_splitting_enabled(db, current_user)
    )
    user_app_preferences_json = user_app_preference.preferences_json if user_app_preference and isinstance(user_app_preference.preferences_json, dict) else {}
    can_create_new_session, new_session_block_message = can_create_new_session_service(db, current_user)
    can_switch_to_whole_file = False
    switch_mode_block_message = None
    if active_transcript is not None:
        _, can_switch_to_whole_file, whole_file_message = can_switch_transcript_ingestion_mode_service(
            db,
            current_user,
            transcript_id=active_transcript.id,
            target_mode=TranscriptIngestionMode.whole_file,
        )
        if not can_switch_to_whole_file and whole_file_message:
            switch_mode_block_message = whole_file_message
    available_templates = list_available_templates_for_user_service(db, current_user) if current_user.team_id is not None and not current_user.is_system_admin else []
    available_quick_actions = list_available_quick_actions_for_user_service(db, current_user) if current_user.team_id is not None and not current_user.is_system_admin else []
    available_smart_phrases = list_available_smart_phrases_service(db, current_user) if current_user.team_id is not None and not current_user.is_system_admin else []
    available_templates = _order_assets_by_preferences(
        available_templates,
        user_app_preferences_json.get("favorite_template_ids"),
        user_app_preferences_json.get("default_template_id"),
    )
    available_quick_actions = _order_assets_by_preferences(
        available_quick_actions,
        user_app_preferences_json.get("favorite_quick_action_ids"),
        user_app_preferences_json.get("default_quick_action_id"),
    )
    generated_documents = (
        list_generated_documents_for_transcript_service(
            db, current_user, transcript_id=active_transcript.id,
            load_content_relations=not compact_documents,
        )
        if active_transcript is not None and not current_user.is_system_admin
        else []
    )
    active_structured_context = _active_structured_context_map(db, active_transcript)
    active_working_note = (
        working_note_detail_service(db, current_user, transcript_id=active_transcript.id)
        if active_transcript is not None and not current_user.is_system_admin
        else None
    )
    active_draft_text = transcript_draft_text_service(db, transcript=active_transcript) if active_transcript is not None else ""
    post_consultation_dictation = (
        get_post_consultation_dictation(db, current_user, transcript_id=active_transcript.id)
        if active_transcript is not None and not current_user.is_system_admin
        else None
    )
    active_working_note_has_text = bool(active_working_note and (
        str(active_working_note.get("freeform_text") or "").strip()
        or any(
            isinstance(lines, list) and any(str(line).strip() for line in lines)
            for lines in (active_working_note.get("structured_note") or {}).get("sections", {}).values()
        )
    ))
    active_dictation_text = (
        dictation_effective_text(db, dictation=post_consultation_dictation)
        if post_consultation_dictation is not None
        else ""
    )
    active_template_generation_input_available = bool(
        active_transcript
        and (
            bool((active_draft_text or "").strip())
            or bool(active_structured_context)
            or active_working_note_has_text
            or bool(active_dictation_text.strip())
        )
    )
    workspace = {
        "example_consultation_pending": bool(
            current_user.example_consultation_pending
            and not current_user.is_system_admin
            and current_user.team_id is not None
        ),
        "recent_transcripts": recent_transcripts,
        "recent_transcripts_next_cursor": recent_transcript_page["next_cursor"],
        "recent_transcripts_has_more": recent_transcript_page["has_more"],
        "active_transcript": active_transcript,
        "active_transcript_latest_job": active_transcript_latest_job,
        "active_transcript_retry_job": active_transcript_retry_job,
        "active_transcript_retry_expired": active_transcript_retry_expired,
        "active_transcript_stream_gap": active_transcript_stream_gap,
        "active_transcript_next_live_chunk_sequence_no_upload": active_transcript_next_live_chunk_sequence_no_upload,
        "active_transcript_id": str(active_transcript.id) if active_transcript is not None else None,
        "post_consultation_dictation": post_consultation_dictation,
        "stt_selection": stt_selection,
        "stt_available": stt_available,
        "deepgram_live_streaming_available": _deepgram_stream_capable(
            db, transcript=active_transcript, current_user=current_user,
            stt_available=stt_available, stt_selection=stt_selection,
        ),
        "stt_status_message": stt_status_message,
        "stt_health": stt_health,
        "dictation_live_streaming_available": _deepgram_stream_capable(
            db, transcript=active_transcript, current_user=current_user,
            stt_available=dictation_stt_available, stt_selection=dictation_stt_selection,
            purpose=SttSelectionPurpose.post_consultation_dictation,
        ),
        "dictation_stt_selection": dictation_stt_selection,
        "dictation_stt_selected": bool(dictation_stt_selection),
        "dictation_stt_available": dictation_stt_available,
        "dictation_stt_status_message": dictation_stt_status_message,
        "llm_selection": llm_selection,
        "user_llm_preference": user_llm_preference,
        "resolved_user_llm_model": resolved_user_llm_model,
        "queued_transcript_id": queued_transcript_id,
        "can_create_new_session": can_create_new_session,
        "new_session_block_message": new_session_block_message,
        "can_switch_to_whole_file": can_switch_to_whole_file,
        "switch_mode_block_message": switch_mode_block_message,
        "available_templates": available_templates,
        "user_app_preferences_json": user_app_preferences_json,
        "telehealth_feature_enabled": (
            os.getenv("TELEHEALTH_API_ENABLED", "false").lower() in ("1", "true", "yes")
            and not current_user.is_system_admin
        ),
        "telehealth_diagnostics_debug_ui": (
            os.getenv("TELEHEALTH_API_ENABLED", "false").lower() in ("1", "true", "yes")
            and os.getenv("TELEHEALTH_DIAGNOSTICS_DEBUG_UI", "false").lower() in ("1", "true", "yes")
            and not current_user.is_system_admin
        ),
        "consultation_splitting_enabled": consultation_splitting_enabled,
        "consultation_splitting_available": consultation_splitting_available,
        "available_quick_actions": available_quick_actions,
        "available_smart_phrases": available_smart_phrases,
        "generated_documents": generated_documents,
        "active_structured_context": active_structured_context,
        "active_working_note": active_working_note,
        "active_transcript_pii_entities": transcript_pii_entities_response(db, active_transcript, include_values=True),
        "active_transcript_redaction_status": transcript_redaction_status_response(db, active_transcript),
        "active_transcript_clinical_nlp_status": transcript_clinical_nlp_status_response(db, active_transcript),
        "active_template_generation_input_available": active_template_generation_input_available,
        "team_leader_email": team_leader_email,
    }
    if include_html_fields:
        preferred_template = _preferred_template_from_preferences(
            available_templates,
            user_app_preferences_json.get("default_template_id"),
        )
        note_documents = [
            document for document in generated_documents if document.generator_type is GeneratedDocumentGeneratorType.template
        ]
        followup_documents = [
            document
            for document in generated_documents
            if document.generator_type in {GeneratedDocumentGeneratorType.followup, GeneratedDocumentGeneratorType.quick_action}
        ]
        latest_generated_document = note_documents[0] if note_documents else None
        latest_followup_document = followup_documents[0] if followup_documents else None
        latest_documents = [document for document in (latest_generated_document, latest_followup_document) if document]
        latest_attempts = (
            load_generated_document_status_attempts(db, latest_documents, current_user)
            if len(latest_documents) > 1 else {}
        )
        latest_generated_status = (
            generated_document_status_projection(
                db, latest_generated_document, current_user,
                attempts=latest_attempts.get(latest_generated_document.id),
            ) if latest_generated_document else {}
        )
        latest_followup_status = (
            generated_document_status_projection(
                db, latest_followup_document, current_user,
                attempts=latest_attempts.get(latest_followup_document.id),
            ) if latest_followup_document else {}
        )
        selected_template = preferred_template or (available_templates[0] if available_templates else None)
        structured_section_definitions = (
            _structured_section_definitions_for_document(latest_generated_document)
            or (
                _structured_section_definitions_for_template(selected_template)
                if selected_template is not None
                else _default_emis_section_definitions()
            )
        )
        workspace.update(
            {
                "preferred_template": preferred_template,
                "preferred_template_id": str(preferred_template.id) if preferred_template is not None else None,
                "preferred_recording_mode": user_app_preferences_json.get("preferred_recording_mode"),
                "template_section_definitions_by_id": _structured_section_option_payloads(available_templates),
                "note_documents": note_documents,
                "followup_documents": followup_documents,
                "latest_generated_document": latest_generated_document,
                "latest_generated_failure_presentation": latest_generated_status.get("failure_presentation"),
                "latest_checker_failure_presentation": latest_generated_status.get("checker_failure_presentation"),
                "latest_checker_unavailable": bool(latest_generated_status.get("checker_unavailable")),
                "latest_active_retry_presentation": latest_generated_status.get("active_retry_presentation"),
                "latest_generation_is_delayed": bool(
                    latest_generated_document is not None
                    and latest_generated_document.status in {GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing}
                    and (utcnow() - (latest_generated_document.started_at or latest_generated_document.created_at)).total_seconds() >= 15
                ),
                "latest_generated_document_section_lines": _document_section_lines(db, latest_generated_document),
                "structured_editor_sections": _structured_editor_sections(
                    db,
                    generated_document=latest_generated_document,
                    active_structured_context=active_structured_context,
                    section_definitions=structured_section_definitions,
                ),
                "freeform_editor_rows": _freeform_editor_rows(
                    db,
                    generated_document=latest_generated_document,
                ),
                "latest_followup_document": latest_followup_document,
                "latest_followup_failure_presentation": latest_followup_status.get("failure_presentation"),
                "latest_followup_is_delayed": bool(
                    latest_followup_document is not None
                    and latest_followup_document.status in {GeneratedDocumentStatus.queued, GeneratedDocumentStatus.processing}
                    and (utcnow() - (latest_followup_document.started_at or latest_followup_document.created_at)).total_seconds() >= 15
                ),
                "active_note_input_available": bool(
                    active_template_generation_input_available
                    or _generated_note_has_content(db, latest_generated_document)
                ),
                "active_quick_action_input_available": active_template_generation_input_available,
                "show_redaction_debug": bool(
                    request is not None
                    and local_dev_emails is not None
                    and request_is_localhost_only is not None
                    and current_user.email.lower() in local_dev_emails
                    and request_is_localhost_only(request)
                ),
                "emis_sections": _default_emis_section_definitions(),
                "structured_section_definitions": structured_section_definitions,
            }
        )
    return workspace


def transcript_detail_response(
    db: Session, transcript: Transcript, *, already_reconciled: bool = False
) -> TranscriptDetail:
    if not already_reconciled:
        transcript = reconcile_transcript_status_service(db, transcript=transcript)
    latest_job = latest_ingestion_job_for_transcript_service(db, transcript_id=transcript.id)
    retry_job = _earliest_retryable_ingestion_job(db, transcript=transcript)
    payload = transcript_list_item_response(db, transcript).model_dump()
    payload["multiple_problems"] = transcript.multiple_problems
    payload["current_draft_text"] = transcript_draft_text_service(db, transcript=transcript)
    revision_id, turns = current_turns_for_response(db, transcript=transcript)
    payload["source_revision"] = transcript.source_revision
    if turns is None:
        version = current_saved_transcript_version(db, transcript=transcript, draft_text=payload["current_draft_text"])
        payload["source_version_id"] = version.id if version is not None else None
    else:
        payload["source_version_id"] = revision_id
    payload["structured_revision_id"] = revision_id
    payload["structured_turns"] = turns
    payload["structured_editable"] = bool(turns is not None and transcript.status is TranscriptStatus.ready)
    payload["structured_context_json"] = transcript_structured_context_service(db, transcript=transcript)
    if latest_job is not None:
        payload["next_live_chunk_sequence_no_upload"] = (
            next_live_chunk_sequence_no_for_transcript_service(db, transcript_id=transcript.id)
            if transcript.ingestion_mode is TranscriptIngestionMode.live_chunked
            else None
        )
        payload["latest_ingestion_job_status"] = latest_job.status
        payload["latest_ingestion_error_code"] = latest_job.error_code
        payload["latest_ingestion_error_message"] = latest_job.error_message
        payload["latest_ingestion_automatic_retry_count"] = latest_job.automatic_retry_count
        payload["latest_ingestion_next_retry_at"] = latest_job.next_retry_at
        payload["latest_ingestion_retry_expired"] = bool(
            retry_job is None
            and latest_job.status is TranscriptIngestionJobStatus.failed
            and ingestion_retry_source_expired_service(latest_job)
        )
        payload["latest_ingestion_retry_available"] = retry_job is not None
        payload["latest_ingestion_retry_job_id"] = str(retry_job.id) if retry_job is not None else None
        payload["latest_ingestion_retry_automatic_count"] = retry_job.automatic_retry_count if retry_job is not None else None
        payload["latest_ingestion_retry_next_at"] = retry_job.next_retry_at if retry_job is not None else None
    elif transcript.ingestion_mode is TranscriptIngestionMode.live_chunked:
        payload["next_live_chunk_sequence_no_upload"] = next_live_chunk_sequence_no_for_transcript_service(db, transcript_id=transcript.id)
    return TranscriptDetail.model_validate(payload)


def selected_workspace_document_ids(
    documents: list[GeneratedDocument],
    *,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
) -> frozenset[UUID]:
    """Only hydrate selected output types. Ignore missing or foreign IDs.

    The list is already owner-scoped by list_generated_documents_for_transcript.
    When a selection is absent, use the newest note/follow-up so an initial
    page refresh still has visible document content.
    """
    note_documents = [
        document for document in documents
        if document.generator_type is GeneratedDocumentGeneratorType.template
    ]
    followup_documents = [
        document for document in documents
        if document.generator_type in {
            GeneratedDocumentGeneratorType.followup,
            GeneratedDocumentGeneratorType.quick_action,
        }
    ]
    selected: set[UUID] = set()
    for group, requested in (
        (note_documents, selected_note_document_id),
        (followup_documents, selected_followup_document_id),
    ):
        document = next((doc for doc in group if doc.id == requested), None)
        if document is None and group:
            document = group[0]
        if document is not None:
            selected.add(document.id)
    return frozenset(selected)


def transcribe_workspace_response(
    db: Session,
    workspace: dict[str, object],
    *,
    current_user: User | None = None,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
) -> TranscribeWorkspaceDetail:
    active_transcript = workspace.get("active_transcript")
    post_consultation_dictation = workspace.get("post_consultation_dictation")
    recent_transcripts = workspace.get("recent_transcripts") or []
    generated_documents = workspace.get("generated_documents") or []
    hydrated_document_ids = (
        selected_workspace_document_ids(
            generated_documents,
            selected_note_document_id=selected_note_document_id,
            selected_followup_document_id=selected_followup_document_id,
        )
        if compact_documents else None
    )
    status_attempts = (
        load_generated_document_status_attempts(db, generated_documents, current_user)
        if len(generated_documents) > 1 else {}
    )
    available_templates = workspace.get("available_templates") or []
    available_quick_actions = workspace.get("available_quick_actions") or []
    available_smart_phrases = workspace.get("available_smart_phrases") or []
    consultation_split_analysis = None
    consultation_split_intent = None
    consultation_split_draft = None
    consultation_split_batch = None
    consultation_problem_plan = None
    stt_selection = workspace.get("stt_selection")
    stt_config = getattr(stt_selection, "config", None) if stt_selection is not None else None
    owner_can_use_diarization = bool(
        current_user is not None and not current_user.is_system_admin and current_user.team_id is not None
    )
    live_diarization_available = bool(
        owner_can_use_diarization and stt_config_supports_diarization(stt_config, connection_type="live")
    )
    if live_diarization_available:
        try:
            _, live_config, live_model, live_language = resolve_selected_team_stt_service(
                db, team_id=current_user.team_id, purpose=SttSelectionPurpose.conversation,
            )
            from ..services.deepgram_streaming import DeepgramStreamConfig, validate_stream_config
            validate_stream_config(DeepgramStreamConfig(
                base_url=live_config.base_url, model_name=live_model or "", language=live_language,
                extra_query_params=dict(live_config.extra_form_fields_json or {}),
            ))
        except Exception:
            live_diarization_available = False
    batch_diarization_available = bool(
        owner_can_use_diarization and stt_config_supports_diarization(stt_config, connection_type="batch")
    )
    active_mode = getattr(active_transcript, "ingestion_mode", None)
    if active_mode is None:
        preference_json = workspace.get("user_app_preferences_json") or {}
        active_mode = preference_json.get("preferred_recording_mode", "whole_file")
    active_mode_value = getattr(active_mode, "value", active_mode)
    diarization_available = (
        live_diarization_available if active_mode_value == "live_chunked" else batch_diarization_available
    )
    # Recompute the capability at the response boundary.  The workspace
    # mapping is an internal assembly object, not a source of authorization;
    # callers must not be able to smuggle an enabled value into REST/SSE.
    consultation_splitting_available = consultation_splitting_available_service(current_user)
    consultation_splitting_enabled = (
        transcript_split_enabled(db, current_user, active_transcript)
        if current_user is not None and isinstance(active_transcript, Transcript)
        else effective_consultation_splitting_enabled(db, current_user)
    )
    # Do not attempt split projections for a system administrator, missing
    # owner preference, or disabled deployment. Team leaders retain access to
    # roots they personally own; the projection services remain owner-scoped.
    # This keeps the browser-facing capability gate and the content boundary
    # on the same server-derived decision.
    if (
        consultation_splitting_available
        and current_user is not None
        and isinstance(active_transcript, Transcript)
    ):
        consultation_split_analysis = read_workspace_split_analysis(
            db,
            current_user,
            transcript_id=active_transcript.id,
        )
        if consultation_split_analysis is not None and consultation_split_analysis.status not in {"stale", "incomplete"}:
            consultation_split_intent = read_workspace_split_intent(
                db,
                current_user,
                transcript_id=active_transcript.id,
                analysis_id=consultation_split_analysis.analysis_id,
            )
        # Draft read is intentionally best-effort for workspace restoration:
        # it is owner-only and never initializes or mutates draft state.
        try:
            consultation_split_draft = read_split_draft(
                db,
                current_user,
                transcript_id=active_transcript.id,
            )
        except AppError:
            consultation_split_draft = None
        try:
            consultation_problem_plan = read_consultation_problem_plan(
                db, current_user, transcript_id=active_transcript.id,
            )
        except AppError:
            consultation_problem_plan = None
        consultation_split_batch = read_workspace_split_batch(db, current_user, transcript_id=active_transcript.id)
    return TranscribeWorkspaceDetail(
        generation_trace_enabled=bool(current_user and current_user.generation_trace_enabled),
        example_consultation_pending=bool(
            current_user is not None
            and current_user.example_consultation_pending
            and not current_user.is_system_admin
            and current_user.team_id is not None
        ),
        recent_transcripts=[
            transcript if isinstance(transcript, TranscriptListItem) else transcript_list_item_response(db, transcript)
            for transcript in recent_transcripts
        ],
        recent_transcripts_next_cursor=workspace.get("recent_transcripts_next_cursor"),
        recent_transcripts_has_more=bool(workspace.get("recent_transcripts_has_more")),
        active_transcript=transcript_detail_response(db, active_transcript, already_reconciled=True) if isinstance(active_transcript, Transcript) else None,
        active_transcript_pii_entities=list(workspace.get("active_transcript_pii_entities") or []),
        active_transcript_redaction_status=dict(workspace.get("active_transcript_redaction_status") or {}),
        active_transcript_clinical_nlp_status=dict(workspace.get("active_transcript_clinical_nlp_status") or {}),
        post_consultation_dictation=(
            dictation_detail_response(db, dictation=post_consultation_dictation)
            if post_consultation_dictation is not None
            else None
        ),
        active_working_note=workspace.get("active_working_note"),
        generated_documents=[
            generated_document_response(
                db, document, actor=current_user,
                include_content=hydrated_document_ids is None or document.id in hydrated_document_ids,
                status_attempts=status_attempts.get(document.id),
            )
            for document in generated_documents
        ],
        available_templates=[template_response(template) for template in available_templates],
        available_quick_actions=[quick_action_response(quick_action) for quick_action in available_quick_actions],
        smart_phrases=[smart_phrase_response(phrase) for phrase in available_smart_phrases],
        active_structured_context=dict(workspace.get("active_structured_context") or {}),
        active_template_generation_input_available=bool(workspace.get("active_template_generation_input_available")),
        stt_selected=bool(workspace.get("stt_selection")),
        stt_available=bool(workspace.get("stt_available")),
        deepgram_live_streaming_available=bool(workspace.get("deepgram_live_streaming_available")),
        dictation_live_streaming_available=bool(workspace.get("dictation_live_streaming_available")),
        diarization_available=diarization_available,
        diarization_live_available=live_diarization_available,
        diarization_batch_available=batch_diarization_available,
        active_transcript_stream_gap=workspace.get("active_transcript_stream_gap"),
        stt_status_message=workspace.get("stt_status_message"),
        stt_health=workspace.get("stt_health"),
        dictation_stt_selected=bool(workspace.get("dictation_stt_selection")),
        dictation_stt_available=bool(workspace.get("dictation_stt_available")),
        dictation_stt_status_message=workspace.get("dictation_stt_status_message"),
        llm_selected=bool(workspace.get("llm_selection")),
        resolved_user_llm_model=workspace.get("resolved_user_llm_model"),
        can_create_new_session=bool(workspace.get("can_create_new_session")),
        new_session_block_message=workspace.get("new_session_block_message"),
        can_switch_to_whole_file=bool(workspace.get("can_switch_to_whole_file")),
        switch_mode_block_message=workspace.get("switch_mode_block_message"),
        team_leader_email=workspace.get("team_leader_email"),
        consultation_splitting_enabled=consultation_splitting_enabled,
        consultation_splitting_available=consultation_splitting_available,
        consultation_split_analysis=consultation_split_analysis,
        consultation_split_intent=consultation_split_intent,
        consultation_split_draft=consultation_split_draft,
        consultation_split_batch=consultation_split_batch,
        consultation_problem_plan=consultation_problem_plan,
    )


def resolve_transcribe_workspace_detail(
    db: Session,
    *,
    current_user: User,
    transcript_id: str | None = None,
    queued_transcript_id: str | None = None,
    request=None,
    local_dev_emails: set[str] | None = None,
    request_is_localhost_only=None,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
) -> TranscribeWorkspaceDetail:
    workspace = resolve_transcribe_workspace(
        db,
        current_user=current_user,
        transcript_id=transcript_id,
        queued_transcript_id=queued_transcript_id,
        request=request,
        local_dev_emails=local_dev_emails,
        request_is_localhost_only=request_is_localhost_only,
        include_html_fields=False,
        compact_documents=compact_documents,
    )
    return transcribe_workspace_response(
        db, workspace, current_user=current_user,
        compact_documents=compact_documents,
        selected_note_document_id=selected_note_document_id,
        selected_followup_document_id=selected_followup_document_id,
    )


def render_transcribe(
    request,
    db: Session,
    *,
    current_user: User,
    local_dev_emails: set[str] | None = None,
    request_is_localhost_only=None,
    template_name: str = "transcribe.html",
    transcript_id: str | None = None,
    queued_transcript_id: str | None = None,
    active_tab: str = "transcript",
    message: str | None = None,
    message_kind: str = "success",
    status_code: int = 200,
    template_renderer=None,
):
    workspace = resolve_transcribe_workspace(
        db,
        current_user=current_user,
        transcript_id=transcript_id,
        queued_transcript_id=queued_transcript_id,
        request=request,
        local_dev_emails=local_dev_emails,
        request_is_localhost_only=request_is_localhost_only,
        live_stt_health_check=False,
    )
    workspace_endpoint = "/api/v1/transcribe/workspace"
    workspace_stream_endpoint = "/api/v1/transcribe/workspace/stream"
    active_transcript = workspace.get("active_transcript")
    if isinstance(active_transcript, Transcript):
        # Re-check ownership and retention at the render boundary. The workspace
        # resolver may have run before an expiry or ownership change.
        get_active_owner_transcript_service(db, current_user, transcript_id=active_transcript.id)
        workspace["active_working_note"] = _working_note_json_payload(workspace.get("active_working_note"))
        workspace["active_transcript"] = transcript_detail_response(db, active_transcript, already_reconciled=True)
        workspace_endpoint = f"{workspace_endpoint}?transcript_id={active_transcript.id}"
        workspace_stream_endpoint = f"{workspace_stream_endpoint}?transcript_id={active_transcript.id}"
    recent_transcripts = workspace.get("recent_transcripts") or []
    workspace["recent_transcripts"] = [
        transcript if isinstance(transcript, TranscriptListItem) else transcript_list_item_response(db, transcript)
        for transcript in recent_transcripts
        if isinstance(transcript, (Transcript, TranscriptListItem))
    ]
    post_consultation_dictation = workspace.get("post_consultation_dictation")
    if post_consultation_dictation is not None:
        workspace["post_consultation_dictation"] = dictation_detail_response(db, dictation=post_consultation_dictation)
    workspace["active_transcript_pii_entities"] = [
        entity.model_dump(mode="json")
        for entity in workspace.get("active_transcript_pii_entities") or []
    ]
    generated_documents = workspace.get("generated_documents") or []
    available_smart_phrases = workspace.get("available_smart_phrases") or []
    workspace["smart_phrases"] = [
        smart_phrase_response(phrase).model_dump(mode="json")
        for phrase in available_smart_phrases
    ]
    if generated_documents:
        status_attempts = (
            load_generated_document_status_attempts(db, generated_documents, current_user)
            if len(generated_documents) > 1 else {}
        )
        generated_document_details = [
            generated_document_response(
                db, document, actor=current_user,
                status_attempts=status_attempts.get(document.id),
            )
            for document in generated_documents
        ]
        workspace["generated_documents"] = generated_document_details
        note_documents = [document for document in generated_document_details if document.generator_type is GeneratedDocumentGeneratorType.template]
        followup_documents = [
            document
            for document in generated_document_details
            if document.generator_type in {GeneratedDocumentGeneratorType.followup, GeneratedDocumentGeneratorType.quick_action}
        ]
        workspace["note_documents"] = note_documents
        workspace["followup_documents"] = followup_documents
        workspace["latest_generated_document"] = note_documents[0] if note_documents else None
        workspace["latest_followup_document"] = followup_documents[0] if followup_documents else None
    context = {
        "request": request,
        "current_user": current_user,
        **workspace,
        "workspace_endpoint": workspace_endpoint,
        "workspace_stream_endpoint": workspace_stream_endpoint,
        "transcribe_route_base": request.url.path if request is not None else "/transcribe",
        "message": message,
        "message_kind": message_kind,
        "active_tab": active_tab if active_tab in {"transcript", "output", "followups"} else "transcript",
    }
    renderer = template_renderer or templates
    return renderer.TemplateResponse(request, template_name, context, status_code=status_code)


def serialize_sse_event(*, event: str, payload: dict[str, object]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n"


@contextmanager
def open_realtime_workspace_db_session(request):
    session_factory = getattr(request.app.state, "db_session_factory", SessionLocal)
    with session_factory() as db:
        yield db


def resolve_realtime_workspace_user(db: Session, *, raw_session_token: str | None) -> User | None:
    resolved = resolve_realtime_workspace_context(db, raw_session_token=raw_session_token)
    return resolved[0] if resolved is not None else None


def resolve_realtime_workspace_context(db: Session, *, raw_session_token: str | None):
    if not raw_session_token:
        return None
    session = db.scalar(
        select(UserSession).where(UserSession.session_token_hash == session_token_hash(raw_session_token))
    )
    if session is None:
        return None
    if session.status is not SessionStatus.active or session.expires_at <= utcnow():
        return None
    if session.auth_level is not SessionAuthLevel.full:
        return None
    user = db.get(User, session.user_id)
    if user is None or user.status is not UserStatus.active:
        return None
    if determine_auth_level(user) is not SessionAuthLevel.full:
        return None
    return user, session


def resolve_realtime_workspace_payload(
    *,
    request,
    raw_session_token: str | None,
    transcript_id: str | None,
    queued_transcript_id: str | None,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
) -> dict[str, object] | None:
    with open_realtime_workspace_db_session(request) as db:
        current_user = resolve_realtime_workspace_user(db, raw_session_token=raw_session_token)
        if current_user is None:
            return None
        return resolve_transcribe_workspace_detail(
            db,
            current_user=current_user,
            transcript_id=transcript_id,
            queued_transcript_id=queued_transcript_id,
            compact_documents=compact_documents,
            selected_note_document_id=selected_note_document_id,
            selected_followup_document_id=selected_followup_document_id,
        ).model_dump(mode="json")


# Active and idle workspaces both use advisory Redis revisions to avoid
# unnecessary hydration. Bounded reconciles cover missed signals, time-derived
# presentation state, and writes that bypass ORM revision notifications.
WORKSPACE_ACTIVE_POLL_SECONDS = 1.0
WORKSPACE_IDLE_POLL_SECONDS = 5.0
WORKSPACE_REVISION_POLL_SECONDS = 1.0
WORKSPACE_MAX_IDLE_RECONCILE_SECONDS = 15.0
WORKSPACE_MAX_ACTIVE_RECONCILE_SECONDS = 15.0
WORKSPACE_ACCESS_RECHECK_SECONDS = 5.0
_WORKSPACE_BUSY_STATUSES = frozenset({
    "recording", "transcribing", "queued", "processing", "active",
    "finalizing", "recovering", "analysis_pending", "generation_queued", "generating", "verifying",
})


def workspace_stream_poll_interval_seconds(payload: dict[str, object]) -> float:
    """Fallback full-refresh cadence when Redis revisions are unavailable."""
    transcript = payload.get("active_transcript")
    if isinstance(transcript, dict) and (
        transcript.get("status") in _WORKSPACE_BUSY_STATUSES
        or transcript.get("latest_ingestion_job_status") in _WORKSPACE_BUSY_STATUSES
    ):
        return WORKSPACE_ACTIVE_POLL_SECONDS
    if payload.get("active_transcript_stream_gap") is not None:
        return WORKSPACE_ACTIVE_POLL_SECONDS
    for document in payload.get("generated_documents") or []:
        if isinstance(document, dict) and document.get("status") in _WORKSPACE_BUSY_STATUSES:
            return WORKSPACE_ACTIVE_POLL_SECONDS
    for key in ("consultation_split_analysis", "consultation_split_intent", "consultation_split_batch"):
        item = payload.get(key)
        if isinstance(item, dict) and item.get("status") in _WORKSPACE_BUSY_STATUSES:
            return WORKSPACE_ACTIVE_POLL_SECONDS
    return WORKSPACE_IDLE_POLL_SECONDS


def workspace_stream_reconcile_interval_seconds(payload: dict[str, object]) -> float:
    """Bound revision-only waits, including expiry-driven recovery and retention.

    These timestamps can change a projected workspace state without a database
    commit. Redis revision equality must never defer those transitions past
    their deadlines (or the normal bounded reconciliation interval).
    """
    interval = (
        WORKSPACE_MAX_ACTIVE_RECONCILE_SECONDS
        if workspace_stream_poll_interval_seconds(payload) == WORKSPACE_ACTIVE_POLL_SECONDS
        else WORKSPACE_MAX_IDLE_RECONCILE_SECONDS
    )
    transcript = payload.get("active_transcript")
    gap = payload.get("active_transcript_stream_gap")
    deadlines = []
    if isinstance(transcript, dict):
        deadlines.append(transcript.get("retention_expires_at"))
    if isinstance(gap, dict) and gap.get("recovery_available"):
        deadlines.append(gap.get("recovery_expires_at"))

    for raw_deadline in deadlines:
        if not isinstance(raw_deadline, str):
            continue
        try:
            deadline = datetime.fromisoformat(raw_deadline.replace("Z", "+00:00"))
        except ValueError:
            continue
        if deadline.tzinfo is None:
            continue
        remaining = (deadline - utcnow()).total_seconds()
        # Clamp expired deadlines to one revision tick so that a just-expired
        # snapshot cannot turn the stream into an unbounded busy loop.
        interval = min(interval, max(WORKSPACE_REVISION_POLL_SECONDS, remaining))
    return interval


def realtime_workspace_revision_scope(*, request, raw_session_token: str | None) -> tuple[str, str | None] | None:
    """Cheap periodic auth recheck while no full workspace is being built."""
    with open_realtime_workspace_db_session(request) as db:
        user = resolve_realtime_workspace_user(db, raw_session_token=raw_session_token)
        if user is None:
            return None
        return str(user.id), str(user.team_id) if user.team_id is not None else None


async def stream_transcribe_workspace_events(
    *,
    request,
    raw_session_token: str | None,
    transcript_id: str | None,
    queued_transcript_id: str | None,
    once: bool,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
):
    last_payload: dict[str, object] | None = None
    last_revision: tuple[int, ...] | None = None
    revision_scope: tuple[str, str | None] | None = None
    sent_initial_event = False
    heartbeat_interval_seconds = 15.0
    loop = asyncio.get_running_loop()
    next_heartbeat_at = loop.time() + heartbeat_interval_seconds
    next_full_reconcile_at = 0.0
    next_access_check_at = 0.0

    while True:
        if sent_initial_event and await request.is_disconnected():
            break

        now = loop.time()
        revision = None
        revision_gate = revisions_enabled()
        if revision_gate:
            # Authorization checks remain independent of Redis. A revoked
            # session must not retain a live stream indefinitely just because
            # its workspace revision is unchanged.
            if revision_scope is None or now >= next_access_check_at:
                current_scope = await asyncio.to_thread(
                    realtime_workspace_revision_scope,
                    request=request,
                    raw_session_token=raw_session_token,
                )
                if current_scope is None:
                    break
                if revision_scope is not None and current_scope != revision_scope:
                    next_full_reconcile_at = 0.0
                revision_scope = current_scope
                next_access_check_at = now + WORKSPACE_ACCESS_RECHECK_SECONDS
            revision = await asyncio.to_thread(read_workspace_revisions, *revision_scope)

        # A revision check needs no transcript, document, redaction, template or
        # history reads. A periodic full refresh still covers uninstrumented
        # raw-SQL mutations, time-derived status, retention and Redis outages.
        if (
            last_payload is not None
            and revision is not None
            and revision == last_revision
            and now < next_full_reconcile_at
        ):
            if now >= next_heartbeat_at:
                next_heartbeat_at = now + heartbeat_interval_seconds
                yield ": keepalive\n\n"
            await asyncio.sleep(WORKSPACE_REVISION_POLL_SECONDS)
            continue

        # Read the revision before hydration, never after: a concurrent write
        # during hydration will then be detected on the next revision check.
        payload = await asyncio.to_thread(
            resolve_realtime_workspace_payload,
            request=request,
            raw_session_token=raw_session_token,
            transcript_id=transcript_id,
            queued_transcript_id=queued_transcript_id,
            compact_documents=compact_documents,
            selected_note_document_id=selected_note_document_id,
            selected_followup_document_id=selected_followup_document_id,
        )
        if payload is None:
            break

        current_time = loop.time()
        last_revision = revision
        next_full_reconcile_at = current_time + workspace_stream_reconcile_interval_seconds(payload)
        if last_payload is None or payload != last_payload:
            serialized_event = serialize_sse_event(event="workspace", payload=payload)
            last_payload = payload
            next_heartbeat_at = current_time + heartbeat_interval_seconds
            yield serialized_event
            sent_initial_event = True
            if once:
                break
        elif current_time >= next_heartbeat_at:
            next_heartbeat_at = current_time + heartbeat_interval_seconds
            yield ": keepalive\n\n"

        if revision is not None:
            await asyncio.sleep(WORKSPACE_REVISION_POLL_SECONDS)
        else:
            # Failed/disabled Redis retains the existing fast active-workflow
            # fallback, including recovery polling, until revisions resume.
            await asyncio.sleep(workspace_stream_poll_interval_seconds(payload))
