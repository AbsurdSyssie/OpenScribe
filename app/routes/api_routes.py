"""JSON/API routes extracted from app.main."""

import json
import logging
import os
from uuid import UUID

from fastapi import Body, Depends, File, Form, Header, Query, Request, UploadFile, status
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import main as main_module
from ..db import get_db
from ..errors import AppError
from ..main import (
    ACCOUNT_REQUEST_RATE_LIMIT,
    AuthenticatedContext,
    LIVE_CHUNK_UPLOAD_RATE_LIMIT,
    TELEHEALTH_DIAGNOSTICS_RATE_LIMIT,
    LLM_GENERATION_BURST_RATE_LIMIT,
    LLM_GENERATION_DAILY_RATE_LIMIT,
    LOGIN_RATE_LIMIT,
    MFA_RATE_LIMIT,
    WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT,
    WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT,
    _clear_session_cookie,
    _enforce_localhost_only_dev_account,
    _open_realtime_workspace_db_session,
    _require_full_context_from_token,
    _serialize_sse_event,
    _set_session_cookie,
    _set_trusted_device_cookie,
    api,
    error_responses,
    require_authenticated_context,
    require_deidentification_selector,
    require_full_context,
    require_llm_selector,
    require_local_dev_debug_context,
    require_stt_selector,
    require_system_admin,
    require_user_manager,
)
from ..models import AttemptKind, GeneratedDocument, SessionAuthLevel, TemplateScope, Transcript, User, UserAppPreference
from ..schemas import (
    AccountActivationConfirmRequest,
    AccountRequestApprove,
    AccountRequestCreate,
    AccountRequestDetail,
    AccountRequestListItem,
    AccountRequestReject,
    BreakGlassRecoveryRequest,
    ClinicalNlpSelectionDetail,
    ClinicalNlpSelectionUpsert,
    CurrentUserResponse,
    DeidentificationInspectResult,
    DeidentificationProviderAssignmentDetail,
    DeidentificationProviderAssignmentUpsert,
    DeidentificationProviderDetail,
    DeidentificationProviderInspectRequest,
    DeidentificationProviderUpsert,
    DeidentificationSelectionDetail,
    DeidentificationSelectionUpsert,
    GenerateFollowupRequest,
    GenerateQuickActionRequest,
    GenerateTemplateOutputRequest,
    GeneratedDocumentDetail,
    GeneratedDocumentRedactionDebugDetail,
    GeneratedDocumentUpdateRequest,
    GenericMessageResponse,
    HallucinationCheckSelectionDetail,
    HallucinationCheckSelectionUpsert,
    LlmConfigDetail,
    LlmConfigDraftCreate,
    LlmConfigDraftCreateResult,
    LlmConfigDraftReplaceCredential,
    LlmConfigFinalize,
    LlmConfigFinalizeBody,
    LlmConfigInspectResult,
    LlmConfigUpsert,
    LlmInspectRequest,
    LlmProviderModelPolicyDetail,
    LlmProviderModelPolicyUpsert,
    LlmSelectionDetail,
    LlmSelectionUpsert,
    LoginRequest,
    LoginResponse,
    ManagerRecoveryEmailRequest,
    ManagerRecoveryResponse,
    MfaChallengeRequest,
    PasswordChangeRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    PostConsultationDictationDetail,
    PostConsultationDictationPreview,
    PostConsultationDictationUpdate,
    PromptContextPreview,
    PromptTemplateDetail,
    PromptTemplateUpsert,
    QuickActionDetail,
    QuickActionUpsert,
    RecoveryCodesResponse,
    RegenerateGeneratedDocumentRequest,
    SmartPhraseCreate,
    SmartPhraseDetail,
    SmartPhraseUpdate,
    SttConfigDetail,
    SttConfigDraftCreate,
    SttConfigDraftCreateResult,
    SttConfigDraftReplaceCredential,
    SttConfigDraftReplaceCredentialBody,
    SttConfigFinalize,
    SttConfigFinalizeBody,
    SttConfigUpsert,
    SttInspectRequest,
    SttInspectResult,
    SttSelectionDetail,
    SttSelectionUpsert,
    TeamCreate,
    TeamDetail,
    TeamListItem,
    TemplateBundleExportRequest,
    TotpEnrollmentStartResponse,
    TotpVerifyRequest,
    TranscribeWorkspaceDetail,
    ExampleConsultationResponse,
    TranscriptCommit,
    TranscriptCaptureSettingsDetail,
    TranscriptTurnTextUpdate,
    TranscriptTurnCreate,
    TranscriptTurnDelete,
    TranscriptCreate,
    TranscriptDetail,
    TranscriptIngestionAccepted,
    TranscriptIngestionJobDetail,
    TranscriptListPage,
    TranscriptManualPiiEntityCreate,
    DetectedPiiDismissalResponse,
    TranscriptPiiEntityDetail,
    RedactedTranscriptCopyResponse,
    TranscriptStart,
    TranscriptUpdate,
    TrustedDeviceStatusResponse,
    UserAppPreferencesDetail,
    UserAppPreferencesUpsert,
    UserCreate,
    UserDetail,
    UserListItem,
    UserLlmPreferenceDetail,
    UserLlmPreferenceUpsert,
)
from ..schemas.capture_activity import CaptureActivityDetail, CaptureActivityStart
from ..schemas.consultation_split import (
    ConsultationProblemPlanProjection,
    ConsultationProblemPlanReplace,
    ConsultationProblemSuggestionRequest,
    ConsultationProblemPlanCreateRequest,
    ConsultationProblemPlanCreateResponse,
    ConsultationSplitAnalysisDetail,
    ConsultationSplitBatchRegenerateRequest,
    ConsultationSplitBatchRegenerateResponse,
    ConsultationSplitDraftConfirmRequest,
    ConsultationSplitDraftConfirmResponse,
    ConsultationSplitDraftDetail,
    ConsultationSplitDraftReplace,
    ConsultationSplitIntentContinueAsOneNoteResponse,
    ConsultationSplitIntentStartRequest,
    ConsultationSplitIntentStartResponse,
    ConsultationSplitKeepAvailableResponse,
    ConsultationSplitRetryMissingResponse,
)
from ..services.consultation_problem_plans import (
    read_consultation_problem_plan,
    replace_consultation_problem_plan,
    start_consultation_problem_suggestion,
    create_consultation_notes_from_problem_plan,
)
from ..schemas.quick_action_io import QuickActionBundleExportRequest
from ..schemas.smart_phrase_io import SmartPhraseBundleExportRequest
from ..schemas.templates import TemplateSuggestionRequest, TemplateSuggestionResponse
from ..schemas.transcripts import (
    TranscriptDraftAck,
    TranscriptDraftUpdate,
    TranscriptRedactionPreview,
    WorkingNoteClear,
    WorkingNoteDetail,
    WorkingNoteUpdate,
)
from ..services.admin import (
    approve_account_request as approve_account_request_service,
    create_account_request as create_account_request_service,
    create_team as create_team_service,
    create_user as create_user_service,
    delete_user as delete_user_service,
    hash_password,
    list_manageable_account_requests as list_manageable_account_requests_service,
    list_manageable_users as list_manageable_users_service,
    list_teams as list_teams_service,
    reactivate_user as reactivate_user_service,
    reject_account_request as reject_account_request_service,
    reset_user_password_to_temporary as reset_user_password_to_temporary_service,
    suspend_user as suspend_user_service,
)
from ..services.audio import enforce_whole_file_upload_size, read_live_chunk_upload, read_whole_file_upload
from ..services.auth import (
    SESSION_COOKIE_NAME,
    TRUSTED_DEVICE_COOKIE_NAME,
    authenticate_user,
    create_session,
    determine_auth_level,
    finish_onboarding_recovery,
    login_auth_level,
    provisioning_qr_svg_data_uri,
    provisioning_uri,
    resolve_trusted_device,
    revoke_session_by_token,
    rotate_session,
    start_totp_enrollment,
    totp_secret_for_method,
    touch_trusted_device_seen,
    trusted_device_fresh_until,
    trusted_device_satisfies_mfa,
    update_password_for_onboarding,
    verify_active_totp_for_user,
    verify_login_totp,
    verify_totp_enrollment,
)
from ..services.auth_email import (
    confirm_account_activation as confirm_account_activation_service,
    confirm_password_reset as confirm_password_reset_service,
    email_password_reset_enabled as email_password_reset_enabled_service,
    get_manageable_user_for_recovery as get_manageable_user_for_recovery_service,
    request_password_reset as request_password_reset_service,
    reset_user_mfa_for_reenrollment as reset_user_mfa_for_reenrollment_service,
    send_account_activation_email as send_account_activation_email_service,
    send_manager_account_recovery_email as send_manager_account_recovery_email_service,
    send_manager_password_reset_email as send_manager_password_reset_email_service,
)
from ..services.consultation_split_api import (
    project_consultation_split_intent_start,
    queue_split_analysis_api,
)
from ..services.consultation_split_confirmation import confirm_split_draft
from ..services.consultation_split_drafts import (
    initialize_or_reuse_split_draft,
    read_split_draft,
    replace_split_draft,
)
from ..services.consultation_split_intents import (
    continue_consultation_split_intent_as_one_note,
    create_or_replay_consultation_split_intent,
)
from ..services.consultation_split_partial import keep_available_split_notes
from ..services.consultation_split_recovery import retry_missing_split_notes
from ..services.consultation_split_regeneration import regenerate_confirmed_split_batch
from ..services.deidentification import (
    assign_deidentification_provider_to_team as assign_deidentification_provider_to_team_service,
    clear_team_clinical_nlp_selection as clear_team_clinical_nlp_selection_service,
    clear_team_deidentification_selection as clear_team_deidentification_selection_service,
    delete_deidentification_provider as delete_deidentification_provider_service,
    get_team_clinical_nlp_selection as get_team_clinical_nlp_selection_service,
    get_team_deidentification_selection as get_team_deidentification_selection_service,
    inspect_deidentification_provider as inspect_deidentification_provider_service,
    list_deidentification_providers as list_deidentification_providers_service,
    list_selectable_clinical_nlp_providers as list_selectable_clinical_nlp_providers_service,
    list_selectable_deidentification_providers as list_selectable_deidentification_providers_service,
    list_team_deidentification_provider_assignments as list_team_deidentification_provider_assignments_service,
    remove_deidentification_provider_assignment as remove_deidentification_provider_assignment_service,
    set_team_clinical_nlp_selection as set_team_clinical_nlp_selection_service,
    set_team_deidentification_selection as set_team_deidentification_selection_service,
    upsert_deidentification_provider as upsert_deidentification_provider_service,
)
from ..services.dictations import (
    append_post_consultation_dictation_audio,
    dictation_detail_response,
    get_post_consultation_dictation,
    transcribe_post_consultation_dictation_audio,
    transcribe_prompt_context_audio,
    update_post_consultation_dictation,
)
from ..services.llm import (
    clear_team_hallucination_check_selection as clear_team_hallucination_check_selection_service,
    clear_team_llm_selection as clear_team_llm_selection_service,
    clear_user_llm_preference as clear_user_llm_preference_service,
    create_llm_config_draft as create_llm_config_draft_service,
    delete_llm_config as delete_llm_config_service,
    finalize_llm_config_draft as finalize_llm_config_draft_service,
    get_llm_config as get_llm_config_service,
    get_llm_provider_model_policy as get_llm_provider_model_policy_service,
    get_team_hallucination_check_selection as get_team_hallucination_check_selection_service,
    get_team_llm_selection as get_team_llm_selection_service,
    get_user_llm_preference as get_user_llm_preference_service,
    inspect_llm_contract as inspect_llm_contract_service,
    inspect_saved_llm_config as inspect_saved_llm_config_service,
    list_llm_configs as list_llm_configs_service,
    list_selectable_llm_configs as list_selectable_llm_configs_service,
    replace_llm_config_draft_credential as replace_llm_config_draft_credential_service,
    resolve_user_llm as resolve_user_llm_service,
    set_team_hallucination_check_selection as set_team_hallucination_check_selection_service,
    set_llm_provider_model_policy as set_llm_provider_model_policy_service,
    set_team_llm_selection as set_team_llm_selection_service,
    set_user_llm_preference as set_user_llm_preference_service,
    upsert_llm_config as upsert_llm_config_service,
)
from ..services.llm_model_policy import model_allowed_for_provider
from ..services.preferences import (
    clear_user_app_preferences as clear_user_app_preferences_service,
    get_user_app_preferences as get_user_app_preferences_service,
    set_user_app_preferences as set_user_app_preferences_service,
)
from ..services.quick_action_io import (
    QUICK_ACTION_BUNDLE_MAX_BYTES,
    export_quick_action_bundle as export_quick_action_bundle_service,
    import_quick_action_bundle as import_quick_action_bundle_service,
    plan_quick_action_bundle_import as plan_quick_action_bundle_import_service,
)
from ..services.security_audit import audit_subject_hash, record_security_event
from ..services.smart_phrase_io import (
    SMART_PHRASE_BUNDLE_MAX_BYTES,
    export_smart_phrase_bundle as export_smart_phrase_bundle_service,
    import_smart_phrase_bundle as import_smart_phrase_bundle_service,
    plan_smart_phrase_bundle_import as plan_smart_phrase_bundle_import_service,
)
from ..services.smart_phrases import (
    create_personal_smart_phrase as create_personal_smart_phrase_service,
    delete_personal_smart_phrase as delete_personal_smart_phrase_service,
    list_available_smart_phrases as list_available_smart_phrases_service,
    list_personal_smart_phrases as list_personal_smart_phrases_service,
    mark_personal_smart_phrase_used as mark_personal_smart_phrase_used_service,
    update_personal_smart_phrase as update_personal_smart_phrase_service,
)
from ..services.stt import (
    check_selected_stt_health as check_selected_stt_health_service,
    clear_team_stt_selection as clear_team_stt_selection_service,
    create_stt_config_draft as create_stt_config_draft_service,
    delete_stt_config as delete_stt_config_service,
    finalize_stt_config_draft as finalize_stt_config_draft_service,
    get_stt_config as get_stt_config_service,
    get_team_stt_selection as get_team_stt_selection_service,
    inspect_stt_contract as inspect_stt_contract_service,
    list_selectable_stt_configs as list_selectable_stt_configs_service,
    selectable_stt_models_for_config,
    list_stt_configs as list_stt_configs_service,
    reinspect_stt_config as reinspect_stt_config_service,
    replace_stt_config_draft_credential as replace_stt_config_draft_credential_service,
    set_team_stt_selection as set_team_stt_selection_service,
    upsert_stt_config as upsert_stt_config_service,
)
from ..services.template_suggestions import (
    get_template_suggestion as get_template_suggestion_service,
    queue_template_suggestion as queue_template_suggestion_service,
)
from ..services.templates import (
    TEMPLATE_BUNDLE_MAX_BYTES,
    delete_generated_document as delete_generated_document_service,
    delete_personal_quick_action as delete_personal_quick_action_service,
    delete_personal_template as delete_personal_template_service,
    delete_team_quick_action as delete_team_quick_action_service,
    delete_team_template as delete_team_template_service,
    export_template_bundle as export_template_bundle_service,
    import_template_bundle as import_template_bundle_service,
    list_available_quick_actions_for_user as list_available_quick_actions_for_user_service,
    list_available_templates_for_user as list_available_templates_for_user_service,
    list_generated_documents_for_transcript as list_generated_documents_for_transcript_service,
    list_personal_quick_actions as list_personal_quick_actions_service,
    list_personal_templates as list_personal_templates_service,
    list_team_quick_actions as list_team_quick_actions_service,
    list_team_templates as list_team_templates_service,
    plan_template_bundle_import as plan_template_bundle_import_service,
    queue_document_generation_from_template as queue_document_generation_from_template_service,
    queue_followup_generation as queue_followup_generation_service,
    queue_generated_document_regeneration as queue_generated_document_regeneration_service,
    queue_quick_action_generation as queue_quick_action_generation_service,
    update_generated_document_content as update_generated_document_content_service,
    upsert_personal_quick_action as upsert_personal_quick_action_service,
    upsert_personal_template as upsert_personal_template_service,
    upsert_team_quick_action as upsert_team_quick_action_service,
    upsert_team_template as upsert_team_template_service,
)
from ..services.transcripts import (
    clear_ingestion_retry_source,
    clear_working_note as clear_working_note_service,
    commit_transcript_text as commit_transcript_text_service,
    create_manual_pii_entity as create_manual_pii_entity_service,
    create_transcript_from_payload,
    create_transcript_capture_settings,
    delete_manual_pii_entity as delete_manual_pii_entity_service,
    delete_transcripts as delete_transcripts_service,
    finalize_live_capture as finalize_live_capture_service,
    get_active_owner_transcript,
    redacted_transcript_copy_text as redacted_transcript_copy_text_service,
    queue_audio_chunk_ingestion,
    queue_audio_file_ingestion,
    retry_audio_file_ingestion,
    retry_failed_audio_ingestion,
    save_transcript_draft,
    save_working_note_detail as save_working_note_detail_service,
    start_transcript as start_transcript_service,
    transcript_is_expired,
    update_transcript as update_transcript_service,
    working_note_detail as working_note_detail_service,
)
from ..services.example_consultation import create_first_run_example_consultation
from ..services.structured_transcripts import edit_transcript_turn, add_transcript_turn, delete_transcript_turn
from ..services.redaction import (
    dismiss_detected_pii_entity_service,
    restore_detected_pii_entity_service,
)
from ..web.presentation import (
    clinical_nlp_selection_response,
    deidentification_provider_assignment_response,
    deidentification_provider_response,
    deidentification_selection_response,
    generated_document_redaction_debug_response,
    generated_document_response,
    hallucination_check_selection_response,
    llm_config_response,
    llm_selection_response,
    quick_action_response,
    smart_phrase_response,
    stt_config_response,
    stt_selection_response,
    template_response,
    user_app_preferences_response,
    user_llm_preference_response,
)
from ..web.transcribe_workspace import (
    list_transcript_history_page,
    resolve_transcribe_workspace_detail,
    stream_transcribe_workspace_events,
    transcript_detail_response,
    transcript_manual_pii_entity_response,
    transcript_pii_entities_response,
)


template_suggestion_logger = logging.getLogger("openscribe.template_suggestion")


def _env_enabled(name: str, default: str) -> bool:
    return os.getenv(name, default).lower() in {"1", "true", "yes"}


def _break_glass_allowed() -> bool:
    if not _env_enabled("BREAK_GLASS_RECOVERY_ENABLED", "true"):
        return False
    if email_password_reset_enabled_service():
        return _env_enabled("BREAK_GLASS_ALLOW_WITH_MAIL_ENABLED", "false")
    return True


@api.post("/auth/login", response_model=LoginResponse, responses=error_responses)
@LOGIN_RATE_LIMIT
def api_login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    try:
        user = authenticate_user(db, payload.email, payload.password, commit=False)
    except AppError as exc:
        record_security_event(
            db,
            action="login_failure",
            request=request,
            details={
                "category": "auth",
                "outcome": "failure",
                "reason_code": exc.code,
                "status_code": exc.status_code,
                "subject_hash": audit_subject_hash(str(payload.email)),
            },
        )
        raise
    if user.recovery_mode is not None and user.must_change_password:
        record_security_event(
            db,
            action="temporary_recovery_password_login",
            actor=user,
            target=user,
            request=request,
            details={"recovery_mode": user.recovery_mode.value},
        )
    _enforce_localhost_only_dev_account(request, user)
    trusted_device = resolve_trusted_device(db, user, request.cookies.get(TRUSTED_DEVICE_COOKIE_NAME), commit=False)
    auth_level = login_auth_level(user, trusted_device)
    if trusted_device and auth_level is SessionAuthLevel.full:
        touch_trusted_device_seen(db, trusted_device, commit=False)
    token = create_session(db, user, auth_level=auth_level)
    record_security_event(
        db,
        action="login_success",
        actor=user,
        target=user,
        request=request,
        details={
            "category": "auth",
            "outcome": "success",
            "auth_level": auth_level.value,
            "trusted_device_used": bool(trusted_device and auth_level is SessionAuthLevel.full),
        },
    )
    body = LoginResponse(
        authenticated=True,
        auth_level=auth_level,
        redirect_to="/onboarding" if auth_level.value == "onboarding" else ("/mfa/challenge" if auth_level.value == "pending_mfa" else ("/admin" if user.is_system_admin else "/workspace")),
    )
    response = JSONResponse(body.model_dump(mode="json"))
    _set_session_cookie(request, response, token)
    return response


@api.post("/auth/logout", response_model=LoginResponse)
def api_logout(request: Request, db: Session = Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        revoke_session_by_token(db, token, reason="logout")
        record_security_event(
            db,
            action="logout",
            request=request,
            details={"category": "session", "outcome": "revoked", "reason_code": "logout"},
        )
    response = JSONResponse(LoginResponse(authenticated=False).model_dump(mode="json"))
    _clear_session_cookie(response)
    return response


@api.post("/auth/password-reset/request", response_model=GenericMessageResponse, responses=error_responses)
@LOGIN_RATE_LIMIT
def api_password_reset_request(payload: PasswordResetRequest, request: Request, db: Session = Depends(get_db)):
    email = str(payload.email)
    try:
        message = request_password_reset_service(db, email=email)
        record_security_event(
            db,
            action="password_reset_requested",
            request=request,
            details={
                "category": "auth",
                "outcome": "accepted",
                "flow": "password_reset",
                "subject_hash": audit_subject_hash(email),
            },
        )
    except AppError as exc:
        record_security_event(
            db,
            action="password_reset_requested",
            request=request,
            details={
                "category": "auth",
                "outcome": "failure" if exc.code == "mail_transport_disabled" else "accepted",
                "reason_code": exc.code,
                "status_code": exc.status_code,
                "flow": "password_reset",
                "subject_hash": audit_subject_hash(email),
            },
        )
        raise
    return GenericMessageResponse(message=message)


@api.post("/auth/password-reset/confirm", response_model=GenericMessageResponse, responses=error_responses)
def api_password_reset_confirm(payload: PasswordResetConfirmRequest, request: Request, db: Session = Depends(get_db)):
    try:
        confirm_password_reset_service(db, raw_token=payload.token, new_password=payload.new_password)
    except AppError as exc:
        record_security_event(db, action="auth_email_token_failure", request=request, details={"category": "auth", "outcome": "failure", "reason_code": exc.code, "status_code": exc.status_code, "flow": "password_reset"})
        raise
    record_security_event(
        db,
        action="password_reset_confirmed",
        details={"category": "auth", "outcome": "success"},
    )
    return GenericMessageResponse(message="Password reset complete")


@api.post("/auth/account-activation/confirm", response_model=LoginResponse, responses=error_responses)
def api_account_activation_confirm(payload: AccountActivationConfirmRequest, request: Request, db: Session = Depends(get_db)):
    try:
        user, token = confirm_account_activation_service(db, raw_token=payload.token, new_password=payload.new_password)
    except AppError as exc:
        record_security_event(db, action="auth_email_token_failure", request=request, details={"category": "account", "outcome": "failure", "reason_code": exc.code, "status_code": exc.status_code, "flow": "account_activation"})
        raise
    record_security_event(
        db,
        action="account_activation_confirmed",
        actor=user,
        target=user,
        request=request,
        details={"category": "account", "outcome": "success", "auth_level": SessionAuthLevel.onboarding.value},
    )
    response = JSONResponse(
        LoginResponse(authenticated=True, auth_level=SessionAuthLevel.onboarding, redirect_to="/onboarding").model_dump(mode="json")
    )
    _set_session_cookie(request, response, token)
    return response


@api.post("/auth/mfa/totp", response_model=LoginResponse, responses=error_responses)
@MFA_RATE_LIMIT
def api_login_mfa_totp(
    payload: MfaChallengeRequest,
    request: Request,
    context: AuthenticatedContext = Depends(require_authenticated_context),
    db: Session = Depends(get_db),
):
    if context.session.auth_level is not SessionAuthLevel.pending_mfa:
        raise AppError(409, "conflict", "MFA challenge is not pending for this session")
    try:
        user, trusted_device_token = verify_login_totp(
            db,
            context.user,
            code=payload.code,
            remember_device=payload.remember_device,
            device_label=request.headers.get("user-agent"),
            current_session_id=context.session.id,
            commit=False,
        )
    except AppError as exc:
        record_security_event(
            db,
            action="mfa_challenge_failure",
            actor=context.user,
            target=context.user,
            request=request,
            details={"category": "mfa", "outcome": "failure", "reason_code": exc.code, "status_code": exc.status_code},
        )
        raise
    token = rotate_session(db, context.token, user, auth_level=determine_auth_level(user))
    record_security_event(
        db,
        action="mfa_challenge_success",
        actor=user,
        target=user,
        request=request,
        details={"category": "mfa", "outcome": "success", "trusted_device_created": bool(trusted_device_token)},
    )
    response = JSONResponse(
        LoginResponse(
            authenticated=True,
            auth_level=determine_auth_level(user),
            redirect_to="/admin" if user.is_system_admin else "/workspace",
        ).model_dump(mode="json")
    )
    _set_session_cookie(request, response, token)
    if trusted_device_token:
        _set_trusted_device_cookie(request, response, trusted_device_token)
    return response


@api.get("/auth/me", response_model=CurrentUserResponse, responses=error_responses)
def api_me(context: AuthenticatedContext = Depends(require_authenticated_context)):
    return CurrentUserResponse(
        id=str(context.user.id),
        full_name=context.user.full_name,
        email=context.user.email,
        is_system_admin=context.user.is_system_admin,
        team_id=str(context.user.team_id) if context.user.team_id else None,
        team_role=context.user.team_role.value if context.user.team_role else None,
        auth_level=context.session.auth_level,
        onboarding_state=context.user.onboarding_state,
    )


@api.get("/auth/trusted-device", response_model=TrustedDeviceStatusResponse, responses=error_responses)
def api_trusted_device_status(request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    cookie = request.cookies.get(TRUSTED_DEVICE_COOKIE_NAME)
    device = resolve_trusted_device(db, context.user, cookie)
    if device and trusted_device_satisfies_mfa(device):
        return TrustedDeviceStatusResponse(trusted=True, requires_mfa=False, freshness_expires_at=trusted_device_fresh_until(device))
    return TrustedDeviceStatusResponse(trusted=device is not None, requires_mfa=True, freshness_expires_at=trusted_device_fresh_until(device) if device else None)


@api.post("/account-requests", response_model=GenericMessageResponse, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@ACCOUNT_REQUEST_RATE_LIMIT
def create_account_request(request: Request, payload: AccountRequestCreate, db: Session = Depends(get_db)):
    create_account_request_service(db, payload)
    return GenericMessageResponse(message="If the request is eligible, it has been submitted for review.")


@api.get("/account-requests", response_model=list[AccountRequestListItem], responses=error_responses)
def list_account_requests(context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return list_manageable_account_requests_service(db, context.user)


@api.post("/account-requests/{request_id}/approve", response_model=UserDetail, responses=error_responses)
def approve_account_request(request_id: UUID, payload: AccountRequestApprove, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    _, user = approve_account_request_service(db, context.user, request_id, payload)
    return user


@api.post("/account-requests/{request_id}/reject", response_model=AccountRequestDetail, responses=error_responses)
def reject_account_request(request_id: UUID, payload: AccountRequestReject, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return reject_account_request_service(db, context.user, request_id, payload)


@api.post("/onboarding/password", response_model=CurrentUserResponse, responses=error_responses)
def api_onboarding_password(payload: PasswordChangeRequest, request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    user = update_password_for_onboarding(db, context.user, new_password_hash=hash_password(payload.new_password), current_token=context.token)
    record_security_event(db, action="onboarding_password_changed", actor=user, target=user, request=request, details={"category": "account", "outcome": "success"})
    return CurrentUserResponse(
        id=str(user.id),
        full_name=user.full_name,
        email=user.email,
        is_system_admin=user.is_system_admin,
        team_id=str(user.team_id) if user.team_id else None,
        team_role=user.team_role.value if user.team_role else None,
        auth_level=context.session.auth_level,
        onboarding_state=user.onboarding_state,
    )


@api.post("/onboarding/totp/start", response_model=TotpEnrollmentStartResponse, responses=error_responses)
def api_onboarding_totp_start(request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    method = start_totp_enrollment(db, context.user, current_token=context.token)
    record_security_event(db, action="totp_enrollment_started", actor=context.user, target=context.user, request=request, details={"category": "mfa", "outcome": "success"})
    plaintext_secret = totp_secret_for_method(db, user=context.user, method=method)
    uri = provisioning_uri(user=context.user, plaintext_secret=plaintext_secret)
    return TotpEnrollmentStartResponse(
        secret=plaintext_secret,
        provisioning_uri=uri,
        qr_code_svg_data_uri=provisioning_qr_svg_data_uri(uri),
    )


@api.post("/onboarding/totp/verify", response_model=CurrentUserResponse, responses=error_responses)
@MFA_RATE_LIMIT
def api_onboarding_totp_verify(payload: TotpVerifyRequest, request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    try:
        user = verify_totp_enrollment(db, context.user, code=payload.code, current_token=context.token)
    except AppError as exc:
        record_security_event(db, action="totp_enrollment_failure", actor=context.user, target=context.user, request=request, details={"category": "mfa", "outcome": "failure", "reason_code": exc.code, "status_code": exc.status_code})
        raise
    record_security_event(db, action="totp_enrollment_verified", actor=user, target=user, request=request, details={"category": "mfa", "outcome": "success"})
    return CurrentUserResponse(
        id=str(user.id),
        full_name=user.full_name,
        email=user.email,
        is_system_admin=user.is_system_admin,
        team_id=str(user.team_id) if user.team_id else None,
        team_role=user.team_role.value if user.team_role else None,
        auth_level=context.session.auth_level,
        onboarding_state=user.onboarding_state,
    )


@api.post("/onboarding/recovery-codes", response_model=RecoveryCodesResponse, responses=error_responses)
def api_onboarding_recovery_codes(request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    codes, refreshed_user, token = finish_onboarding_recovery(
        db, context.user, current_token=context.token, generate_codes=True
    )
    record_security_event(db, action="recovery_codes_generated", actor=refreshed_user, target=refreshed_user, request=request, details={"category": "mfa", "outcome": "success", "count": len(codes)})
    response = JSONResponse(RecoveryCodesResponse(codes=codes).model_dump(mode="json"))
    _set_session_cookie(request, response, token)
    return response


@api.post("/onboarding/skip-recovery-codes", response_model=LoginResponse, responses=error_responses)
def api_skip_recovery_codes(request: Request, context: AuthenticatedContext = Depends(require_authenticated_context), db: Session = Depends(get_db)):
    _, user, token = finish_onboarding_recovery(
        db, context.user, current_token=context.token, generate_codes=False
    )
    record_security_event(db, action="recovery_codes_skipped", actor=user, target=user, request=request, details={"category": "mfa", "outcome": "success"})
    response = JSONResponse(
        LoginResponse(authenticated=True, auth_level=determine_auth_level(user), redirect_to="/admin" if user.is_system_admin else "/workspace").model_dump(mode="json")
    )
    _set_session_cookie(request, response, token)
    return response


@api.post("/teams", response_model=TeamDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def create_team(payload: TeamCreate, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return create_team_service(db, payload, actor=context.user)


@api.get("/teams", response_model=list[TeamListItem], responses=error_responses)
def list_teams(_: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return list_teams_service(db)


@api.post("/users", response_model=UserDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def create_user(payload: UserCreate, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return create_user_service(db, payload, actor=context.user)


@api.post("/users/{user_id}/send-activation", response_model=GenericMessageResponse, responses=error_responses)
def send_user_activation(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    send_account_activation_email_service(db, user, created_by=context.user)
    return GenericMessageResponse(message="Activation email sent if mail transport is enabled")


@api.post("/users/{user_id}/recover-password", response_model=GenericMessageResponse, responses=error_responses)
def recover_user_password_deprecated(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager)):
    raise AppError(
        410,
        "deprecated_recovery_endpoint",
        "Use /send-password-reset for email recovery or /break-glass-password-reset when email is unavailable.",
    )


@api.post("/users/{user_id}/send-password-reset", response_model=GenericMessageResponse, responses=error_responses)
def send_manager_password_reset(
    user_id: UUID,
    payload: ManagerRecoveryEmailRequest,
    request: Request,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    if not email_password_reset_enabled_service():
        raise AppError(503, "mail_transport_disabled", "Email recovery is not enabled. Use break-glass recovery if appropriate.")
    send_manager_password_reset_email_service(db, actor=context.user, target=user)
    record_security_event(
        db,
        action="manager_password_reset_email_sent",
        actor=context.user,
        target=user,
        request=request,
        details={"reason": payload.reason},
    )
    return GenericMessageResponse(message="Recovery email sent if the account is eligible.")


@api.post("/users/{user_id}/reset-mfa", response_model=UserDetail, responses=error_responses)
def reset_user_mfa(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    return reset_user_mfa_for_reenrollment_service(db, user=user)


@api.post("/users/{user_id}/recover-account", response_model=GenericMessageResponse, responses=error_responses)
def recover_user_account_deprecated(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager)):
    raise AppError(
        410,
        "deprecated_recovery_endpoint",
        "Use /send-account-recovery for email recovery or /break-glass-account-recovery when email is unavailable.",
    )


@api.post("/users/{user_id}/send-account-recovery", response_model=GenericMessageResponse, responses=error_responses)
def send_manager_account_recovery(
    user_id: UUID,
    payload: ManagerRecoveryEmailRequest,
    request: Request,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    if not email_password_reset_enabled_service():
        raise AppError(503, "mail_transport_disabled", "Email recovery is not enabled. Use break-glass recovery if appropriate.")
    send_manager_account_recovery_email_service(db, actor=context.user, target=user)
    record_security_event(
        db,
        action="manager_account_recovery_email_sent",
        actor=context.user,
        target=user,
        request=request,
        details={"reason": payload.reason},
    )
    return GenericMessageResponse(message="Account recovery email sent if the account is eligible.")


@api.post("/users/{user_id}/break-glass-password-reset", response_model=ManagerRecoveryResponse, responses=error_responses)
@MFA_RATE_LIMIT
def break_glass_password_reset(
    user_id: UUID,
    payload: BreakGlassRecoveryRequest,
    request: Request,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    if not payload.confirm_email_unavailable:
        raise AppError(422, "confirmation_required", "Confirm that email recovery is unavailable before using break-glass recovery")
    if not _break_glass_allowed():
        raise AppError(409, "break_glass_not_available", "Break-glass recovery is not available while email recovery is enabled")
    verify_active_totp_for_user(db, context.user, code=payload.mfa_code)
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    temporary_password, expires_at = reset_user_password_to_temporary_service(
        db,
        user,
        actor=context.user,
        reset_mfa=False,
        break_glass=True,
    )
    record_security_event(
        db,
        action="break_glass_password_reset_generated",
        actor=context.user,
        target=user,
        request=request,
        details={"reason": payload.reason, "expires_at": expires_at.isoformat()},
    )
    return ManagerRecoveryResponse(
        message="Break-glass temporary password generated. Share it with the user out of band. It is shown once.",
        temporary_password=temporary_password,
        temporary_password_expires_at=expires_at,
        recovery_mode="break_glass_password_reset",
    )


@api.post("/users/{user_id}/break-glass-account-recovery", response_model=ManagerRecoveryResponse, responses=error_responses)
@MFA_RATE_LIMIT
def break_glass_account_recovery(
    user_id: UUID,
    payload: BreakGlassRecoveryRequest,
    request: Request,
    context: AuthenticatedContext = Depends(require_user_manager),
    db: Session = Depends(get_db),
):
    if not payload.confirm_email_unavailable:
        raise AppError(422, "confirmation_required", "Confirm that email recovery is unavailable before using break-glass recovery")
    if not _break_glass_allowed():
        raise AppError(409, "break_glass_not_available", "Break-glass recovery is not available while email recovery is enabled")
    verify_active_totp_for_user(db, context.user, code=payload.mfa_code)
    user = get_manageable_user_for_recovery_service(db, context.user, user_id)
    temporary_password, expires_at = reset_user_password_to_temporary_service(
        db,
        user,
        actor=context.user,
        reset_mfa=True,
        break_glass=True,
    )
    record_security_event(
        db,
        action="break_glass_account_recovery_generated",
        actor=context.user,
        target=user,
        request=request,
        details={"reason": payload.reason, "expires_at": expires_at.isoformat()},
    )
    return ManagerRecoveryResponse(
        message="Break-glass temporary password generated and MFA reset. Share it with the user out of band. It is shown once.",
        temporary_password=temporary_password,
        temporary_password_expires_at=expires_at,
        recovery_mode="break_glass_account_recovery",
    )


@api.get("/users", response_model=list[UserListItem], responses=error_responses)
def list_users(context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return list_manageable_users_service(db, context.user)


@api.get("/stt-configs", response_model=list[SttConfigDetail], responses=error_responses)
def list_stt_configs(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return [stt_config_response(config) for config in list_stt_configs_service(db, context.user, team_id=team_id)]


@api.get("/stt-configs/{config_id}", response_model=SttConfigDetail, responses=error_responses)
def get_stt_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return stt_config_response(get_stt_config_service(db, context.user, config_id=config_id, team_id=team_id))


@api.post("/stt-configs/inspect", response_model=SttInspectResult, responses=error_responses)
def inspect_stt_config(payload: SttInspectRequest, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    try:
        result = inspect_stt_contract_service(db, context.user, payload)
    except AppError as exc:
        record_security_event(db, action="stt_config_inspect_failed", actor=context.user, team_id=payload.team_id, details={"category": "provider", "outcome": "failure", "provider_type": "stt", "reason_code": exc.code, "status_code": exc.status_code})
        raise
    record_security_event(db, action="stt_config_inspected", actor=context.user, team_id=payload.team_id, details={"category": "provider", "outcome": "success", "provider_type": "stt", "available_model_count": len(result.available_models)})
    return result


def _stt_draft_result(config, inspection):
    return SttConfigDraftCreateResult(
        config=stt_config_response(config),
        provider_display_name=stt_config_response(config).provider_display_name,
        available_models=list(inspection.available_models),
        available_model_options=list(inspection.available_model_options),
        credential_status=config.credential_status,
        warnings=[note for note in inspection.notes if "failed" in note.lower() or "warning" in note.lower()],
        notes=list(inspection.notes),
    )


@api.post("/stt-configs/drafts", response_model=SttConfigDraftCreateResult, responses=error_responses)
def create_stt_config_draft(payload: SttConfigDraftCreate, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    config, inspection = create_stt_config_draft_service(db, context.user, payload)
    return _stt_draft_result(config, inspection)


@api.post("/stt-configs/{config_id}/inspect", response_model=SttConfigDetail, responses=error_responses)
def reinspect_stt_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    config = reinspect_stt_config_service(db, context.user, config_id=config_id, team_id=team_id)
    record_security_event(db, action="stt_config_reinspected", actor=context.user, team_id=config.team_id, details={"category": "provider", "outcome": "success", "provider_type": "stt", "object_type": "team_stt_config", "object_id": str(config.id), "credential_status": config.credential_status.value})
    return stt_config_response(config)


@api.post("/stt-configs/{config_id}/finalize", response_model=SttConfigDetail, responses=error_responses)
def finalize_stt_config_draft(config_id: UUID, payload: SttConfigFinalizeBody, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    service_payload = SttConfigFinalize(**payload.model_dump(), config_id=config_id)
    return stt_config_response(finalize_stt_config_draft_service(db, context.user, service_payload))


@api.post("/stt-configs/{config_id}/replace-credential", response_model=SttConfigDraftCreateResult, responses=error_responses)
def replace_stt_config_draft_credential(config_id: UUID, payload: SttConfigDraftReplaceCredentialBody, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    service_payload = SttConfigDraftReplaceCredential(**payload.model_dump(), config_id=config_id)
    config, inspection = replace_stt_config_draft_credential_service(db, context.user, service_payload)
    return _stt_draft_result(config, inspection)


@api.post("/stt-configs", response_model=SttConfigDetail, responses=error_responses)
def upsert_stt_config(payload: SttConfigUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return stt_config_response(upsert_stt_config_service(db, context.user, payload))


@api.delete("/stt-configs/{config_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_stt_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    delete_stt_config_service(db, context.user, config_id=config_id, team_id=team_id)


@api.get("/stt-selection", response_model=SttSelectionDetail | None, responses=error_responses)
def get_stt_selection(
    team_id: UUID | None = None,
    purpose: main_module.SttSelectionPurpose = main_module.SttSelectionPurpose.conversation,
    context: AuthenticatedContext = Depends(require_stt_selector),
    db: Session = Depends(get_db),
):
    selection = get_team_stt_selection_service(db, context.user, team_id=team_id, purpose=purpose)
    return stt_selection_response(selection) if selection else None


@api.get("/stt-selection/options", response_model=list[SttConfigDetail], responses=error_responses)
def list_stt_selection_options(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_stt_selector), db: Session = Depends(get_db)):
    options = []
    for config in list_selectable_stt_configs_service(db, context.user, team_id=team_id):
        response = stt_config_response(config)
        response.available_models_json = selectable_stt_models_for_config(config)
        options.append(response)
    return options


@api.post("/stt-selection", response_model=SttSelectionDetail, responses=error_responses)
def set_stt_selection(payload: SttSelectionUpsert, context: AuthenticatedContext = Depends(require_stt_selector), db: Session = Depends(get_db)):
    return stt_selection_response(set_team_stt_selection_service(db, context.user, payload))


@api.delete("/stt-selection", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_stt_selection(
    team_id: UUID | None = None,
    purpose: main_module.SttSelectionPurpose = main_module.SttSelectionPurpose.conversation,
    context: AuthenticatedContext = Depends(require_stt_selector),
    db: Session = Depends(get_db),
):
    clear_team_stt_selection_service(db, context.user, team_id=team_id, purpose=purpose)


@api.get("/llm-configs", response_model=list[LlmConfigDetail], responses=error_responses)
def list_llm_configs(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return [llm_config_response(config) for config in list_llm_configs_service(db, context.user, team_id=team_id)]


@api.get("/llm-configs/{config_id}", response_model=LlmConfigDetail, responses=error_responses)
def get_llm_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return llm_config_response(get_llm_config_service(db, context.user, config_id=config_id, team_id=team_id))


@api.get("/llm-configs/{config_id}/model-policy", response_model=LlmProviderModelPolicyDetail, responses=error_responses)
def get_llm_provider_model_policy(config_id: UUID, team_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return get_llm_provider_model_policy_service(db, context.user, config_id=config_id, team_id=team_id)


@api.put("/llm-configs/{config_id}/model-policy", response_model=LlmProviderModelPolicyDetail, responses=error_responses)
def set_llm_provider_model_policy(config_id: UUID, payload: LlmProviderModelPolicyUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return set_llm_provider_model_policy_service(db, context.user, config_id=config_id, payload=payload)


@api.post("/llm-configs/inspect", response_model=LlmConfigInspectResult, responses=error_responses)
def inspect_llm_config(payload: LlmInspectRequest, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    try:
        result = inspect_llm_contract_service(db, context.user, payload)
    except AppError as exc:
        record_security_event(db, action="llm_config_inspect_failed", actor=context.user, team_id=payload.team_id, details={"category": "provider", "outcome": "failure", "provider_type": "llm", "reason_code": exc.code, "status_code": exc.status_code})
        raise
    record_security_event(db, action="llm_config_inspected", actor=context.user, team_id=payload.team_id, details={"category": "provider", "outcome": "success", "provider_type": "llm", "available_model_count": len(result.available_models), "discovery_status": result.discovery_status})
    return result


def _llm_draft_result(config, inspection):
    return LlmConfigDraftCreateResult(
        config=llm_config_response(config),
        provider_display_name=inspection.provider_display_name,
        available_models=list(inspection.available_models),
        available_model_options=list(inspection.available_model_options),
        discovery_status=inspection.discovery_status,
        default_model_source=inspection.default_model_source,
        warnings=list(inspection.warnings),
        notes=list(inspection.notes),
    )


@api.post("/llm-configs/drafts", response_model=LlmConfigDraftCreateResult, responses=error_responses)
def create_llm_config_draft(payload: LlmConfigDraftCreate, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    config, inspection = create_llm_config_draft_service(db, context.user, payload)
    return _llm_draft_result(config, inspection)


@api.post("/llm-configs/{config_id}/inspect", response_model=LlmConfigInspectResult, responses=error_responses)
def inspect_saved_llm_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    result = inspect_saved_llm_config_service(db, context.user, config_id=config_id, team_id=team_id)
    record_security_event(db, action="llm_config_reinspected", actor=context.user, team_id=team_id, details={"category": "provider", "outcome": "success", "provider_type": "llm", "object_type": "team_llm_config", "object_id": str(config_id), "available_model_count": len(result.available_models), "discovery_status": result.discovery_status})
    return result


@api.post("/llm-configs/{config_id}/finalize", response_model=LlmConfigDetail, responses=error_responses)
def finalize_llm_config_draft(config_id: UUID, payload: LlmConfigFinalizeBody, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    service_payload = LlmConfigFinalize(**payload.model_dump(), config_id=config_id)
    return llm_config_response(finalize_llm_config_draft_service(db, context.user, service_payload))


@api.post("/llm-configs/{config_id}/replace-credential", response_model=LlmConfigDraftCreateResult, responses=error_responses)
def replace_llm_config_draft_credential(config_id: UUID, payload: LlmConfigDraftReplaceCredential, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    payload = payload.model_copy(update={"config_id": config_id})
    config, inspection = replace_llm_config_draft_credential_service(db, context.user, payload)
    return _llm_draft_result(config, inspection)


@api.post("/llm-configs", response_model=LlmConfigDetail, responses=error_responses)
def upsert_llm_config(payload: LlmConfigUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return llm_config_response(upsert_llm_config_service(db, context.user, payload))


@api.delete("/llm-configs/{config_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_llm_config(config_id: UUID, team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    delete_llm_config_service(db, context.user, config_id=config_id, team_id=team_id)


@api.get("/llm-selection", response_model=LlmSelectionDetail | None, responses=error_responses)
def get_llm_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_llm_selector), db: Session = Depends(get_db)):
    selection = get_team_llm_selection_service(db, context.user, team_id=team_id)
    return llm_selection_response(selection) if selection else None


@api.get("/llm-selection/options", response_model=list[LlmConfigDetail], responses=error_responses)
def list_llm_selection_options(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_llm_selector), db: Session = Depends(get_db)):
    return [llm_config_response(config) for config in list_selectable_llm_configs_service(db, context.user, team_id=team_id)]


@api.post("/llm-selection", response_model=LlmSelectionDetail, responses=error_responses)
def set_llm_selection(payload: LlmSelectionUpsert, context: AuthenticatedContext = Depends(require_llm_selector), db: Session = Depends(get_db)):
    return llm_selection_response(set_team_llm_selection_service(db, context.user, payload))


@api.delete("/llm-selection", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_llm_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_llm_selector), db: Session = Depends(get_db)):
    clear_team_llm_selection_service(db, context.user, team_id=team_id)


@api.get("/hallucination-check-selection", response_model=HallucinationCheckSelectionDetail | None, responses=error_responses)
def get_hallucination_check_selection(team_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    selection = get_team_hallucination_check_selection_service(db, context.user, team_id=team_id)
    return hallucination_check_selection_response(selection) if selection else None


@api.post("/hallucination-check-selection", response_model=HallucinationCheckSelectionDetail, responses=error_responses)
def set_hallucination_check_selection(payload: HallucinationCheckSelectionUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return hallucination_check_selection_response(set_team_hallucination_check_selection_service(db, context.user, payload))


@api.delete("/hallucination-check-selection", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_hallucination_check_selection(team_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    clear_team_hallucination_check_selection_service(db, context.user, team_id=team_id)


@api.get("/deidentification-providers", response_model=list[DeidentificationProviderDetail], responses=error_responses)
def list_deidentification_providers(context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return [deidentification_provider_response(provider) for provider in list_deidentification_providers_service(db, context.user)]


@api.post("/deidentification-providers", response_model=DeidentificationProviderDetail, responses=error_responses)
def upsert_deidentification_provider(payload: DeidentificationProviderUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return deidentification_provider_response(upsert_deidentification_provider_service(db, context.user, payload))


@api.post("/deidentification-providers/inspect", response_model=DeidentificationInspectResult, responses=error_responses)
def inspect_deidentification_provider(payload: DeidentificationProviderInspectRequest, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    try:
        result = inspect_deidentification_provider_service(db, context.user, payload)
    except AppError as exc:
        record_security_event(db, action="deidentification_provider_inspect_failed", actor=context.user, details={"category": "provider", "outcome": "failure", "provider_type": "deidentification", "object_type": "deidentification_provider", "object_id": str(payload.provider_id) if payload.provider_id else None, "reason_code": exc.code, "status_code": exc.status_code})
        raise
    record_security_event(db, action="deidentification_provider_inspected", actor=context.user, details={"category": "provider", "outcome": "success", "provider_type": "deidentification", "object_type": "deidentification_provider", "object_id": str(payload.provider_id) if payload.provider_id else None, "entity_count": len(result.entities)})
    return result


@api.delete("/deidentification-providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_deidentification_provider(provider_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    delete_deidentification_provider_service(db, context.user, provider_id=provider_id)


@api.get("/deidentification-provider-assignments", response_model=list[DeidentificationProviderAssignmentDetail], responses=error_responses)
def list_deidentification_provider_assignments(team_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return [
        deidentification_provider_assignment_response(item)
        for item in list_team_deidentification_provider_assignments_service(db, context.user, team_id=team_id)
    ]


@api.post("/deidentification-provider-assignments", response_model=DeidentificationProviderAssignmentDetail, responses=error_responses)
def assign_deidentification_provider(payload: DeidentificationProviderAssignmentUpsert, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    return deidentification_provider_assignment_response(assign_deidentification_provider_to_team_service(db, context.user, payload))


@api.delete("/deidentification-provider-assignments", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def remove_deidentification_provider_assignment(team_id: UUID, provider_id: UUID, context: AuthenticatedContext = Depends(require_system_admin), db: Session = Depends(get_db)):
    remove_deidentification_provider_assignment_service(db, context.user, team_id=team_id, provider_id=provider_id)


@api.get("/deidentification-selection", response_model=DeidentificationSelectionDetail | None, responses=error_responses)
def get_deidentification_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    selection = get_team_deidentification_selection_service(db, context.user, team_id=team_id)
    return deidentification_selection_response(selection) if selection else None


@api.get("/deidentification-selection/options", response_model=list[DeidentificationProviderDetail], responses=error_responses)
def list_deidentification_selection_options(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    return [
        deidentification_provider_response(provider)
        for provider in list_selectable_deidentification_providers_service(db, context.user, team_id=team_id)
    ]


@api.post("/deidentification-selection", response_model=DeidentificationSelectionDetail, responses=error_responses)
def set_deidentification_selection(payload: DeidentificationSelectionUpsert, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    return deidentification_selection_response(set_team_deidentification_selection_service(db, context.user, payload))


@api.delete("/deidentification-selection", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_deidentification_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    clear_team_deidentification_selection_service(db, context.user, team_id=team_id)


@api.get("/clinical-nlp-selection", response_model=ClinicalNlpSelectionDetail | None, responses=error_responses)
def get_clinical_nlp_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    selection = get_team_clinical_nlp_selection_service(db, context.user, team_id=team_id)
    return clinical_nlp_selection_response(selection) if selection else None


@api.get("/clinical-nlp-selection/options", response_model=list[DeidentificationProviderDetail], responses=error_responses)
def list_clinical_nlp_selection_options(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    return [
        deidentification_provider_response(provider)
        for provider in list_selectable_clinical_nlp_providers_service(db, context.user, team_id=team_id)
    ]


@api.post("/clinical-nlp-selection", response_model=ClinicalNlpSelectionDetail, responses=error_responses)
def set_clinical_nlp_selection(payload: ClinicalNlpSelectionUpsert, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    return clinical_nlp_selection_response(set_team_clinical_nlp_selection_service(db, context.user, payload))


@api.delete("/clinical-nlp-selection", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_clinical_nlp_selection(team_id: UUID | None = None, context: AuthenticatedContext = Depends(require_deidentification_selector), db: Session = Depends(get_db)):
    clear_team_clinical_nlp_selection_service(db, context.user, team_id=team_id)


@api.get("/llm-preference", response_model=UserLlmPreferenceDetail | None, responses=error_responses)
def get_llm_preference(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    preference = get_user_llm_preference_service(db, context.user)
    if preference is None:
        return None
    selection, config, resolved_model_name, _ = resolve_user_llm_service(db, context.user)
    policy = config.model_policy
    allowed_models = [model for model in (policy.enabled_models_json if policy else []) if model_allowed_for_provider(db, config=config, model_name=model)]
    return user_llm_preference_response(preference, resolved_model_name=resolved_model_name, allowed_models=allowed_models)


@api.post("/llm-preference", response_model=UserLlmPreferenceDetail, responses=error_responses)
def set_llm_preference(payload: UserLlmPreferenceUpsert, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    preference = set_user_llm_preference_service(db, context.user, payload)
    selection, config, resolved_model_name, _ = resolve_user_llm_service(db, context.user)
    policy = config.model_policy
    allowed_models = [model for model in (policy.enabled_models_json if policy else []) if model_allowed_for_provider(db, config=config, model_name=model)]
    return user_llm_preference_response(preference, resolved_model_name=resolved_model_name, allowed_models=allowed_models)


@api.delete("/llm-preference", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_llm_preference(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    clear_user_llm_preference_service(db, context.user)


@api.get("/app-preferences", response_model=UserAppPreferencesDetail | None, responses=error_responses)
def get_app_preferences(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    preference = get_user_app_preferences_service(db, context.user)
    if preference is None:
        return None
    return user_app_preferences_response(preference)


@api.post("/app-preferences", response_model=UserAppPreferencesDetail, responses=error_responses)
def set_app_preferences(payload: UserAppPreferencesUpsert, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    preference = set_user_app_preferences_service(db, context.user, payload)
    return user_app_preferences_response(preference)


@api.delete("/app-preferences", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_app_preferences(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    clear_user_app_preferences_service(db, context.user)


@api.get("/templates/available", response_model=list[PromptTemplateDetail], responses=error_responses)
def list_available_templates(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [template_response(template) for template in list_available_templates_for_user_service(db, context.user)]


@api.get("/templates/team", response_model=list[PromptTemplateDetail], responses=error_responses)
def list_team_templates(context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return [template_response(template) for template in list_team_templates_service(db, context.user)]


@api.post("/templates/team", response_model=PromptTemplateDetail, responses=error_responses)
def upsert_team_template(payload: PromptTemplateUpsert, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return template_response(upsert_team_template_service(db, context.user, payload))


@api.delete("/templates/team/{template_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_team_template(template_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    delete_team_template_service(db, context.user, template_id=template_id)


@api.get("/templates/personal", response_model=list[PromptTemplateDetail], responses=error_responses)
def list_personal_templates(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [template_response(template) for template in list_personal_templates_service(db, context.user)]


@api.post("/templates/personal", response_model=PromptTemplateDetail, responses=error_responses)
def upsert_personal_template(payload: PromptTemplateUpsert, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return template_response(upsert_personal_template_service(db, context.user, payload))


@api.delete("/templates/personal/{template_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_personal_template(template_id: UUID, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    delete_personal_template_service(db, context.user, template_id=template_id)


@api.post("/templates/export", responses=error_responses)
def export_template_bundle(payload: TemplateBundleExportRequest, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    bundle = export_template_bundle_service(db, context.user, template_ids=payload.template_ids)
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": 'attachment; filename="openscribe-templates.json"'},
    )


def _template_import_destination(raw_destination: str) -> TemplateScope:
    if raw_destination == "personal":
        return TemplateScope.user
    if raw_destination == "team":
        return TemplateScope.team
    raise AppError(422, "validation_error", "Import destination must be personal or team", {"field": "destination"})


async def _read_template_bundle_upload(bundle: UploadFile) -> bytes:
    raw_bundle = await bundle.read(TEMPLATE_BUNDLE_MAX_BYTES + 1)
    if len(raw_bundle) > TEMPLATE_BUNDLE_MAX_BYTES:
        raise AppError(413, "payload_too_large", "Template bundle must not exceed 1 MiB")
    return raw_bundle


@api.post("/templates/import/preflight", responses=error_responses)
async def preflight_template_bundle_import(
    destination: str = Form(...),
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    raw_bundle = await _read_template_bundle_upload(bundle)
    return plan_template_bundle_import_service(db, context.user, destination=_template_import_destination(destination), raw_bundle=raw_bundle)


@api.post("/templates/import", responses=error_responses)
async def commit_template_bundle_import(
    destination: str = Form(...),
    selected_indexes: str = Form(...),
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    try:
        parsed_indexes = json.loads(selected_indexes)
    except json.JSONDecodeError as exc:
        raise AppError(422, "validation_error", "Selected template indexes must be a JSON array", {"field": "selected_indexes"}) from exc
    if not isinstance(parsed_indexes, list) or any(not isinstance(index, int) or isinstance(index, bool) for index in parsed_indexes):
        raise AppError(422, "validation_error", "Selected template indexes must be a JSON array of integers", {"field": "selected_indexes"})
    raw_bundle = await _read_template_bundle_upload(bundle)
    return import_template_bundle_service(db, context.user, destination=_template_import_destination(destination), raw_bundle=raw_bundle, selected_indexes=parsed_indexes)


@api.get("/quick-actions/available", response_model=list[QuickActionDetail], responses=error_responses)
def list_available_quick_actions(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [quick_action_response(quick_action) for quick_action in list_available_quick_actions_for_user_service(db, context.user)]


@api.post("/quick-actions/export", responses=error_responses)
def export_quick_action_bundle(
    payload: QuickActionBundleExportRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    bundle = export_quick_action_bundle_service(
        db,
        context.user,
        quick_action_ids=payload.quick_action_ids,
    )
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": 'attachment; filename="openscribe-quick-actions.json"'},
    )


def _quick_action_import_destination(raw_destination: str) -> TemplateScope:
    if raw_destination == "personal":
        return TemplateScope.user
    if raw_destination == "team":
        return TemplateScope.team
    raise AppError(
        422,
        "validation_error",
        "Quick action import destination must be personal or team",
        {"field": "destination"},
    )


async def _read_quick_action_bundle_upload(bundle: UploadFile) -> bytes:
    raw_bundle = await bundle.read(QUICK_ACTION_BUNDLE_MAX_BYTES + 1)
    if len(raw_bundle) > QUICK_ACTION_BUNDLE_MAX_BYTES:
        raise AppError(413, "payload_too_large", "Quick action bundle must not exceed 1 MiB")
    return raw_bundle


@api.post("/quick-actions/import/preflight", responses=error_responses)
async def preflight_quick_action_bundle_import(
    destination: str = Form(...),
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    raw_bundle = await _read_quick_action_bundle_upload(bundle)
    return plan_quick_action_bundle_import_service(
        db,
        context.user,
        destination=_quick_action_import_destination(destination),
        raw_bundle=raw_bundle,
    )


@api.post("/quick-actions/import", responses=error_responses)
async def commit_quick_action_bundle_import(
    destination: str = Form(...),
    selected_indexes: str = Form(...),
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    try:
        parsed_indexes = json.loads(selected_indexes)
    except json.JSONDecodeError as exc:
        raise AppError(
            422,
            "validation_error",
            "Selected quick action indexes must be a JSON array",
            {"field": "selected_indexes"},
        ) from exc
    if not isinstance(parsed_indexes, list) or any(
        not isinstance(index, int) or isinstance(index, bool) for index in parsed_indexes
    ):
        raise AppError(
            422,
            "validation_error",
            "Selected quick action indexes must be a JSON array of integers",
            {"field": "selected_indexes"},
        )
    raw_bundle = await _read_quick_action_bundle_upload(bundle)
    return import_quick_action_bundle_service(
        db,
        context.user,
        destination=_quick_action_import_destination(destination),
        raw_bundle=raw_bundle,
        selected_indexes=parsed_indexes,
    )


@api.get("/quick-actions/team", response_model=list[QuickActionDetail], responses=error_responses)
def list_team_quick_actions(context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return [quick_action_response(quick_action) for quick_action in list_team_quick_actions_service(db, context.user)]


@api.post("/quick-actions/team", response_model=QuickActionDetail, responses=error_responses)
def upsert_team_quick_action(payload: QuickActionUpsert, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return quick_action_response(upsert_team_quick_action_service(db, context.user, payload))


@api.delete("/quick-actions/team/{quick_action_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_team_quick_action(quick_action_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    delete_team_quick_action_service(db, context.user, quick_action_id=quick_action_id)


@api.get("/quick-actions/personal", response_model=list[QuickActionDetail], responses=error_responses)
def list_personal_quick_actions(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [quick_action_response(quick_action) for quick_action in list_personal_quick_actions_service(db, context.user)]


@api.get("/smart-phrases/available", response_model=list[SmartPhraseDetail], responses=error_responses)
def list_available_smart_phrases(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [smart_phrase_response(phrase) for phrase in list_available_smart_phrases_service(db, context.user)]


@api.post("/smart-phrases/export", responses=error_responses)
def export_smart_phrase_bundle(
    payload: SmartPhraseBundleExportRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    bundle = export_smart_phrase_bundle_service(
        db,
        context.user,
        smart_phrase_ids=payload.smart_phrase_ids,
    )
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": 'attachment; filename="openscribe-smart-phrases.json"'},
    )


async def _read_smart_phrase_bundle_upload(bundle: UploadFile) -> bytes:
    raw_bundle = await bundle.read(SMART_PHRASE_BUNDLE_MAX_BYTES + 1)
    if len(raw_bundle) > SMART_PHRASE_BUNDLE_MAX_BYTES:
        raise AppError(413, "payload_too_large", "Smart phrase bundle must not exceed 1 MiB")
    return raw_bundle


@api.post("/smart-phrases/import/preflight", responses=error_responses)
async def preflight_smart_phrase_bundle_import(
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    raw_bundle = await _read_smart_phrase_bundle_upload(bundle)
    return plan_smart_phrase_bundle_import_service(db, context.user, raw_bundle=raw_bundle)


@api.post("/smart-phrases/import", responses=error_responses)
async def commit_smart_phrase_bundle_import(
    selected_indexes: str = Form(...),
    bundle: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    try:
        parsed_indexes = json.loads(selected_indexes)
    except json.JSONDecodeError as exc:
        raise AppError(
            422,
            "validation_error",
            "Selected smart phrase indexes must be a JSON array",
            {"field": "selected_indexes"},
        ) from exc
    if not isinstance(parsed_indexes, list) or any(
        not isinstance(index, int) or isinstance(index, bool) for index in parsed_indexes
    ):
        raise AppError(
            422,
            "validation_error",
            "Selected smart phrase indexes must be a JSON array of integers",
            {"field": "selected_indexes"},
        )
    raw_bundle = await _read_smart_phrase_bundle_upload(bundle)
    return import_smart_phrase_bundle_service(
        db,
        context.user,
        raw_bundle=raw_bundle,
        selected_indexes=parsed_indexes,
    )


@api.get("/smart-phrases/personal", response_model=list[SmartPhraseDetail], responses=error_responses)
def list_personal_smart_phrases(context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [smart_phrase_response(phrase) for phrase in list_personal_smart_phrases_service(db, context.user)]


@api.get(
    "/transcripts/{transcript_id}/consultation-problem-plan",
    response_model=ConsultationProblemPlanProjection,
    responses=error_responses,
)
def get_consultation_problem_plan(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return read_consultation_problem_plan(db, context.user, transcript_id=transcript_id)


@api.put(
    "/transcripts/{transcript_id}/consultation-problem-plan",
    response_model=ConsultationProblemPlanProjection,
    responses=error_responses,
)
def put_consultation_problem_plan(
    transcript_id: UUID,
    payload: ConsultationProblemPlanReplace,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return replace_consultation_problem_plan(db, context.user, transcript_id=transcript_id, payload=payload)


@api.post(
    "/transcripts/{transcript_id}/consultation-problem-suggestions",
    response_model=ConsultationSplitIntentStartResponse,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def suggest_consultation_problems(
    request: Request,
    transcript_id: UUID,
    payload: ConsultationProblemSuggestionRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    result = start_consultation_problem_suggestion(
        db, context.user, transcript_id=transcript_id,
        client_idempotency_key=payload.client_idempotency_key,
        expected_revision=payload.expected_revision,
        selected_template_id=payload.selected_template_id,
        retry_failed_analysis=payload.retry_failed_analysis,
        expected_source_revision=payload.expected_source_revision,
    )
    response = project_consultation_split_intent_start(db, context.user, result=result)
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED if response.analysis.status in {"queued", "processing"} else status.HTTP_200_OK,
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-note-batches",
    response_model=ConsultationProblemPlanCreateResponse,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def create_consultation_note_batch_from_plan(
    request: Request,
    transcript_id: UUID,
    payload: ConsultationProblemPlanCreateRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response = create_consultation_notes_from_problem_plan(
        db, context.user, transcript_id=transcript_id,
        client_idempotency_key=payload.client_idempotency_key,
        expected_revision=payload.expected_revision,
        expected_source_revision=payload.expected_source_revision,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if response.idempotency_replayed else status.HTTP_202_ACCEPTED,
        content=response.model_dump(mode="json"), headers={"Cache-Control": "no-store"},
    )
@api.post(
    "/smart-phrases/personal",
    response_model=SmartPhraseDetail,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses,
)
def create_personal_smart_phrase(
    payload: SmartPhraseCreate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return smart_phrase_response(create_personal_smart_phrase_service(db, context.user, payload))


@api.patch("/smart-phrases/personal/{smart_phrase_id}", response_model=SmartPhraseDetail, responses=error_responses)
def update_personal_smart_phrase(
    smart_phrase_id: UUID,
    payload: SmartPhraseUpdate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return smart_phrase_response(
        update_personal_smart_phrase_service(
            db,
            context.user,
            smart_phrase_id=smart_phrase_id,
            payload=payload,
        )
    )


@api.delete("/smart-phrases/personal/{smart_phrase_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_personal_smart_phrase(
    smart_phrase_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    delete_personal_smart_phrase_service(db, context.user, smart_phrase_id=smart_phrase_id)


@api.post("/smart-phrases/personal/{smart_phrase_id}/used", response_model=SmartPhraseDetail, responses=error_responses)
def mark_personal_smart_phrase_used(
    smart_phrase_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return smart_phrase_response(mark_personal_smart_phrase_used_service(db, context.user, smart_phrase_id=smart_phrase_id))


@api.post("/quick-actions/personal", response_model=QuickActionDetail, responses=error_responses)
def upsert_personal_quick_action(payload: QuickActionUpsert, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return quick_action_response(upsert_personal_quick_action_service(db, context.user, payload))


@api.delete("/quick-actions/personal/{quick_action_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_personal_quick_action(quick_action_id: UUID, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    delete_personal_quick_action_service(db, context.user, quick_action_id=quick_action_id)


@api.post("/users/{user_id}/suspend", response_model=UserDetail, responses=error_responses)
def suspend_user(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return suspend_user_service(db, context.user, user_id)


@api.post("/users/{user_id}/reactivate", response_model=UserDetail, responses=error_responses)
def reactivate_user(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    return reactivate_user_service(db, context.user, user_id)


@api.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_user(user_id: UUID, context: AuthenticatedContext = Depends(require_user_manager), db: Session = Depends(get_db)):
    delete_user_service(db, context.user, user_id)


@api.post("/transcripts", response_model=TranscriptDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def create_transcript(payload: TranscriptCreate, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    transcript = create_transcript_from_payload(db, context.user, payload)
    return transcript_detail_response(db, transcript)


@api.post("/transcripts/start", response_model=TranscriptDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def start_transcript(payload: TranscriptStart, response: Response, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    transcript = start_transcript_service(db, context.user, payload)
    return transcript_detail_response(db, transcript)


@api.get("/transcripts/{transcript_id}/generation-traces", responses=error_responses)
def list_generation_traces(transcript_id: UUID, response: Response, generated_document_id: UUID | None = None,
                           context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    from app.services.generation_trace import list_traces
    response.headers["Cache-Control"] = "no-store"
    return list_traces(db, context.user, transcript_id, generated_document_id=generated_document_id)


@api.get("/transcripts/{transcript_id}/generation-traces/{event_id}", responses=error_responses)
def get_generation_trace(transcript_id: UUID, event_id: UUID, response: Response,
                         context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    from app.services.generation_trace import get_trace
    response.headers["Cache-Control"] = "no-store"
    return get_trace(db, context.user, transcript_id, event_id)


@api.delete("/transcripts/{transcript_id}/generation-traces", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def clear_generation_traces(transcript_id: UUID, response: Response,
                            context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    from app.services.generation_trace import clear_traces
    response.headers["Cache-Control"] = "no-store"
    clear_traces(db, context.user, transcript_id)


@api.post("/transcripts/{transcript_id}/commit", response_model=TranscriptDetail, responses=error_responses)
def commit_transcript(transcript_id: UUID, payload: TranscriptCommit, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    transcript = commit_transcript_text_service(
        db,
        context.user,
        transcript_id=transcript_id,
        plaintext=payload.text_encrypted,
    )
    return transcript_detail_response(db, transcript)


@api.patch("/transcripts/{transcript_id}/draft", response_model=TranscriptDraftAck, responses=error_responses)
def update_transcript_draft(
    transcript_id: UUID,
    payload: TranscriptDraftUpdate,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store"
    return save_transcript_draft(db, context.user, transcript_id=transcript_id, payload=payload)


@api.post("/transcripts/{transcript_id}/redaction-preview", responses=error_responses)
def preview_transcript_redaction(
    transcript_id: UUID,
    payload: TranscriptRedactionPreview,
    response: Response,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    from ..services.redaction import preview_flat_transcript_redaction

    transcript = preview_flat_transcript_redaction(
        db, actor=context.user, transcript_id=transcript_id, expected_revision=payload.expected_revision,
    )
    response.headers["Cache-Control"] = "no-store"
    return {"source_revision": transcript.source_revision}


@api.patch("/transcripts/{transcript_id}/turns/{turn_id}", response_model=TranscriptDetail, responses=error_responses)
def update_transcript_turn(
    transcript_id: UUID,
    turn_id: UUID,
    payload: TranscriptTurnTextUpdate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = edit_transcript_turn(
        db, context.user, transcript_id=transcript_id, turn_id=turn_id,
        expected_version_id=payload.expected_version_id, text=payload.text,
    )
    return transcript_detail_response(db, transcript)


@api.post("/transcripts/{transcript_id}/turns", response_model=TranscriptDetail, responses=error_responses)
def create_transcript_turn(
    transcript_id: UUID,
    payload: TranscriptTurnCreate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = add_transcript_turn(
        db, context.user, transcript_id=transcript_id,
        expected_version_id=payload.expected_version_id, text=payload.text,
        after_turn_id=payload.after_turn_id,
    )
    return transcript_detail_response(db, transcript)


@api.delete("/transcripts/{transcript_id}/turns/{turn_id}", response_model=TranscriptDetail, responses=error_responses)
def remove_transcript_turn(
    transcript_id: UUID,
    turn_id: UUID,
    payload: TranscriptTurnDelete,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = delete_transcript_turn(
        db, context.user, transcript_id=transcript_id, turn_id=turn_id,
        expected_version_id=payload.expected_version_id,
    )
    return transcript_detail_response(db, transcript)


@api.patch("/transcripts/{transcript_id}", response_model=TranscriptDetail, responses=error_responses)
def update_transcript(
    transcript_id: UUID,
    payload: TranscriptUpdate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = update_transcript_service(
        db,
        context.user,
        transcript_id=transcript_id,
        title=payload.title,
        ingestion_mode=payload.ingestion_mode,
        structured_context_json=payload.structured_context_json,
        multiple_problems=payload.multiple_problems,
        expected_updated_at=payload.expected_updated_at,
    )
    return transcript_detail_response(db, transcript)


@api.delete("/transcripts/{transcript_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_transcript(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    delete_transcripts_service(db, context.user, transcript_ids=[transcript_id])


@api.get("/transcripts/{transcript_id}/working-note", response_model=WorkingNoteDetail, responses=error_responses)
def get_transcript_working_note(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return WorkingNoteDetail.model_validate(working_note_detail_service(db, context.user, transcript_id=transcript_id))


@api.patch("/transcripts/{transcript_id}/working-note", response_model=WorkingNoteDetail, responses=error_responses)
def update_transcript_working_note(
    transcript_id: UUID,
    payload: WorkingNoteUpdate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return WorkingNoteDetail.model_validate(
        save_working_note_detail_service(db, context.user, transcript_id=transcript_id, payload=payload)
    )


@api.delete("/transcripts/{transcript_id}/working-note", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_transcript_working_note(
    transcript_id: UUID,
    payload: WorkingNoteClear | None = Body(default=None),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    revision = clear_working_note_service(
        db,
        context.user,
        transcript_id=transcript_id,
        expected_updated_at=payload.expected_updated_at if payload else None,
        expected_revision=payload.expected_revision if payload else None,
        operation_id=payload.operation_id if payload else None,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={"X-Working-Note-Revision": str(revision)})


@api.post("/transcripts/{transcript_id}/finalize-live-capture", response_model=TranscriptDetail, responses=error_responses)
def finalize_transcript_live_capture(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = finalize_live_capture_service(db, context.user, transcript_id=transcript_id)
    return transcript_detail_response(db, transcript)


@api.post("/transcripts/{transcript_id}/manual-pii", response_model=TranscriptPiiEntityDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def create_transcript_manual_pii(
    transcript_id: UUID,
    payload: TranscriptManualPiiEntityCreate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    entity = create_manual_pii_entity_service(
        db,
        context.user,
        transcript_id=transcript_id,
        entity_type=payload.entity_type,
        value=payload.value,
        occurrence_count=payload.occurrence_count,
    )
    return transcript_manual_pii_entity_response(db, entity)


@api.delete("/transcripts/{transcript_id}/manual-pii/{entity_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_transcript_manual_pii(
    transcript_id: UUID,
    entity_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    delete_manual_pii_entity_service(db, context.user, transcript_id=transcript_id, entity_id=entity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@api.post(
    "/transcripts/{transcript_id}/detected-pii/{entity_id}/dismiss",
    response_model=DetectedPiiDismissalResponse,
    responses=error_responses,
)
def dismiss_detected_pii_entity(
    transcript_id: UUID,
    entity_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    dismiss_detected_pii_entity_service(
        db,
        context.user,
        transcript_id=transcript_id,
        entity_id=entity_id,
    )
    return DetectedPiiDismissalResponse(entity_id=entity_id, dismissed=True)


@api.delete(
    "/transcripts/{transcript_id}/detected-pii/{entity_id}/dismiss",
    response_model=DetectedPiiDismissalResponse,
    responses=error_responses,
)
def restore_detected_pii_entity(
    transcript_id: UUID,
    entity_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    restore_detected_pii_entity_service(
        db,
        context.user,
        transcript_id=transcript_id,
        entity_id=entity_id,
    )
    return DetectedPiiDismissalResponse(entity_id=entity_id, dismissed=False)


@api.post(
    "/transcripts/{transcript_id}/copy-redacted",
    response_model=RedactedTranscriptCopyResponse,
    responses=error_responses,
)
def copy_redacted_transcript(
    transcript_id: UUID,
    expected_revision: int | None = Query(default=None, ge=0),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return JSONResponse(
        content=RedactedTranscriptCopyResponse(
            text=redacted_transcript_copy_text_service(
                db, context.user, transcript_id=transcript_id, expected_revision=expected_revision,
            )
        ).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@api.post(
    "/transcripts/{transcript_id}/pii-entities/reveal",
    response_model=list[TranscriptPiiEntityDetail],
    responses=error_responses,
)
def reveal_transcript_pii_entities(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = db.get(Transcript, transcript_id)
    if (
        transcript is None
        or transcript.owner_user_id != context.user.id
        or transcript_is_expired(transcript)
    ):
        raise AppError(
            404,
            "not_found",
            "Transcript not found",
            {"resource": "transcript", "transcript_id": str(transcript_id)},
        )
    return transcript_pii_entities_response(db, transcript, include_values=True)


@api.post("/transcripts/{transcript_id}/audio-chunks", response_model=TranscriptIngestionAccepted, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@LIVE_CHUNK_UPLOAD_RATE_LIMIT
def upload_transcript_audio_chunk(
    request: Request,
    transcript_id: UUID,
    audio: UploadFile = File(...),
    chunk_sequence_no: int = Form(..., ge=1),
    declared_duration_seconds: float | None = Form(default=None, gt=0),
    idempotency_key: UUID | None = Header(default=None, alias="Idempotency-Key"),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    audio_bytes = read_live_chunk_upload(upload=audio)
    transcript, job = queue_audio_chunk_ingestion(
        db,
        context.user,
        transcript_id=transcript_id,
        filename=audio.filename or "chunk.bin",
        source_audio_bytes=audio_bytes,
        chunk_sequence_no=chunk_sequence_no,
        declared_duration_seconds=declared_duration_seconds,
        request_idempotency_key=str(idempotency_key) if idempotency_key else None,
    )
    refreshed_transcript = db.get(Transcript, transcript.id) or transcript
    return TranscriptIngestionAccepted(
        transcript=transcript_detail_response(db, refreshed_transcript),
        job=TranscriptIngestionJobDetail.model_validate(job, from_attributes=True),
    )


@api.post("/transcripts/{transcript_id}/capture-settings", response_model=TranscriptCaptureSettingsDetail, responses=error_responses)
def create_transcript_capture_settings_route(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    snapshot = create_transcript_capture_settings(db, context.user, transcript_id=transcript_id)
    return TranscriptCaptureSettingsDetail(
        capture_settings_id=snapshot.id,
        diarisation_enabled=snapshot.stt_diarisation_enabled,
    )


# Telehealth is deliberately behind an explicit, default-off rollout flag.
# The owner-only service code can be tested before actual browser recording and
# clinical-safety sign-off. Never enable in production without DCB0129 review.
from app.schemas.telehealth import (
    TelehealthAudioPartAccepted,
    TelehealthAudioTimingSpan,
    TelehealthCaptureDetail,
    TelehealthCaptureSeal,
    TelehealthCaptureStart,
    TelehealthCaptureStop,
    TelehealthTranscriptionQueued,
    TelehealthBrowserDiagnosticsBatch,
    TelehealthBrowserDiagnosticsAccepted,
    TelehealthPartialCapturesPage,
)
from app.services import telehealth_diagnostics
from app.services.telehealth_audio import TelehealthSourceSpan
from app.services.telehealth_api import (
    partial_telehealth_capture_details,
    telehealth_capture_detail,
    unresolved_telehealth_capture_detail,
)
from app.services.telehealth_capture import (
    acknowledge_incomplete_telehealth_capture,
    begin_telehealth_capture,
    discard_unsubmitted_telehealth_capture,
    request_telehealth_capture_stop,
    seal_telehealth_capture,
    stage_telehealth_audio_part,
)
from app.services.telehealth_apply import use_available_telehealth_capture
from app.services.telehealth_dispatch import queue_telehealth_transcription

# Dedicated private rotating file; never forward browser errors to stdout.
telehealth_diagnostics.configure_file_sink(
    os.getenv("TELEHEALTH_DIAGNOSTICS_LOG_PATH", ".local/logs/telehealth-capture.jsonl")
)


@api.post("/capture-activity", response_model=CaptureActivityDetail, status_code=status.HTTP_201_CREATED, responses=error_responses)
def start_capture_activity_route(
    payload: CaptureActivityStart,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    from app.services.capture_activity import begin_capture_activity

    lease = begin_capture_activity(
        db, owner_user_id=context.user.id, transcript_id=payload.transcript_id, source=payload.source,
    )
    return CaptureActivityDetail(id=lease.id, lease_expires_at=lease.lease_expires_at)


@api.post("/capture-activity/{lease_id}/renew", response_model=CaptureActivityDetail, responses=error_responses)
def renew_capture_activity_route(
    lease_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    from app.services.capture_activity import renew_capture_activity

    lease = renew_capture_activity(db, owner_user_id=context.user.id, lease_id=lease_id)
    return CaptureActivityDetail(id=lease.id, lease_expires_at=lease.lease_expires_at)


@api.delete("/capture-activity/{lease_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def release_capture_activity_route(
    lease_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    from app.services.capture_activity import release_capture_activity

    release_capture_activity(db, owner_user_id=context.user.id, lease_id=lease_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _require_telehealth_api_enabled() -> None:
    if os.getenv("TELEHEALTH_API_ENABLED", "false").lower() not in ("1", "true", "yes"):
        raise AppError(404, "not_found", "Telehealth recording is not enabled.")


@api.post(
    "/transcripts/{transcript_id}/telehealth/diagnostics",
    response_model=TelehealthBrowserDiagnosticsAccepted,
    responses=error_responses,
)
@TELEHEALTH_DIAGNOSTICS_RATE_LIMIT
def collect_telehealth_browser_diagnostics(
    request: Request,
    transcript_id: UUID,
    payload: TelehealthBrowserDiagnosticsBatch,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    # The full-authenticated owner check is compulsory even for content-free
    # metadata, so callers cannot use another owner's root as a log sink.
    get_active_owner_transcript(db, context.user, transcript_id=transcript_id)
    accepted = telehealth_diagnostics.emit_many(
        payload.diagnostic_id,
        [event.model_dump(exclude_none=True) for event in payload.events],
    )
    return TelehealthBrowserDiagnosticsAccepted(accepted=accepted)


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures",
    response_model=TelehealthCaptureDetail,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses,
)
def start_telehealth_capture_route(
    transcript_id: UUID,
    payload: TelehealthCaptureStart,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    # First-use notice acknowledgement is an owner-persisted precondition,
    # not merely a front-end tooltip. Do not start capture if the client
    # skipped the headphones/participant-notification guidance.
    preference = db.scalar(select(UserAppPreference).where(UserAppPreference.user_id == context.user.id))
    if preference is None or (preference.preferences_json or {}).get("telehealth_guidance_acknowledged") is not True:
        raise AppError(
            409, "telehealth_guidance_required",
            "Read and acknowledge the Telehealth recording guidance before starting.",
        )
    capture = begin_telehealth_capture(
        db,
        context.user,
        transcript_id=transcript_id,
        timeline_sample_rate=payload.timeline_sample_rate,
        requested_audio_scope=payload.requested_audio_scope,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture.id,
    )


@api.get(
    "/transcripts/{transcript_id}/telehealth/unresolved",
    response_model=TelehealthCaptureDetail | None,
    responses=error_responses,
)
def unresolved_telehealth_capture_route(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    return unresolved_telehealth_capture_detail(
        db, context.user, transcript_id=transcript_id,
    )


@api.get(
    "/transcripts/{transcript_id}/telehealth/partial-captures",
    response_model=TelehealthPartialCapturesPage,
    responses=error_responses,
)
def list_partial_telehealth_captures_route(
    transcript_id: UUID,
    offset: int = Query(default=0, ge=0, le=100000),
    limit: int = Query(default=20, ge=1, le=100),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    return partial_telehealth_capture_details(
        db, context.user, transcript_id=transcript_id,
        offset=offset, limit=limit,
    )


@api.get(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def get_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/use-available",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def use_available_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    use_available_telehealth_capture(
        db, context.user,
        transcript_id=transcript_id,
        capture_session_id=capture_session_id,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/audio-parts",
    response_model=TelehealthAudioPartAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses,
)
@LIVE_CHUNK_UPLOAD_RATE_LIMIT
def stage_telehealth_audio_part_route(
    request: Request,
    transcript_id: UUID,
    capture_session_id: UUID,
    audio: UploadFile = File(...),
    channel: str = Form(...),
    sequence_no: int = Form(...),
    spans_json: str = Form(...),
    idempotency_key: UUID = Header(..., alias="Idempotency-Key"),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    if len(spans_json) > 32768:
        raise AppError(422, "validation_error", "Audio timing metadata is too large.")
    try:
        parsed_spans = json.loads(spans_json)
        if not isinstance(parsed_spans, list) or len(parsed_spans) > 128:
            raise ValueError("Invalid timing spans.")
        spans = [
            TelehealthSourceSpan(**TelehealthAudioTimingSpan.model_validate(span).model_dump())
            for span in parsed_spans
        ]
    except (ValueError, TypeError):
        raise AppError(422, "validation_error", "Invalid audio timing metadata.") from None
    audio_bytes = read_live_chunk_upload(upload=audio)
    part = stage_telehealth_audio_part(
        db,
        context.user,
        transcript_id=transcript_id,
        capture_session_id=capture_session_id,
        channel=channel,
        sequence_no=sequence_no,
        idempotency_key=idempotency_key,
        spans=spans,
        audio_bytes=audio_bytes,
    )
    return TelehealthAudioPartAccepted(
        capture_session_id=capture_session_id,
        part=part,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/stop",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def stop_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    payload: TelehealthCaptureStop,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    request_telehealth_capture_stop(
        db, context.user,
        transcript_id=transcript_id,
        capture_session_id=capture_session_id,
        interrupted_channel=payload.interrupted_channel,
        failure_code=payload.failure_code,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/seal",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def seal_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    payload: TelehealthCaptureSeal,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    seal_telehealth_capture(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
        expected_clinician_parts=payload.expected_clinician_parts,
        expected_patient_parts=payload.expected_patient_parts,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/acknowledge-incomplete",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def acknowledge_incomplete_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    acknowledge_incomplete_telehealth_capture(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/discard",
    response_model=TelehealthCaptureDetail,
    responses=error_responses,
)
def discard_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    discard_unsubmitted_telehealth_capture(
        db, context.user,
        transcript_id=transcript_id,
        capture_session_id=capture_session_id,
    )
    return telehealth_capture_detail(
        db, context.user,
        transcript_id=transcript_id,
        capture_session_id=capture_session_id,
    )


@api.post(
    "/transcripts/{transcript_id}/telehealth/captures/{capture_session_id}/transcribe",
    response_model=TelehealthTranscriptionQueued,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses,
)
def transcribe_telehealth_capture_route(
    transcript_id: UUID,
    capture_session_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    _require_telehealth_api_enabled()
    capture, jobs = queue_telehealth_transcription(
        db, context.user,
        transcript_id=transcript_id, capture_session_id=capture_session_id,
    )
    return TelehealthTranscriptionQueued(
        capture_session_id=capture.id,
        status=capture.status,
        ingestion_job_ids=[job.id for job in jobs],
    )


@api.post("/transcripts/{transcript_id}/audio-file", response_model=TranscriptIngestionAccepted, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT
@WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT
def upload_transcript_audio_file(
    request: Request,
    transcript_id: UUID,
    audio: UploadFile = File(...),
    capture_settings_id: UUID | None = Form(default=None),
    idempotency_key: UUID | None = Header(default=None, alias="Idempotency-Key"),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    audio_bytes = read_whole_file_upload(upload=audio)
    enforce_whole_file_upload_size(audio_bytes=audio_bytes)
    transcript, job = queue_audio_file_ingestion(
        db,
        context.user,
        transcript_id=transcript_id,
        filename=audio.filename or "audio.bin",
        source_audio_blob=audio_bytes,
        request_idempotency_key=str(idempotency_key) if idempotency_key else None,
        capture_settings_id=capture_settings_id,
    )
    refreshed_transcript = db.get(Transcript, transcript.id) or transcript
    return TranscriptIngestionAccepted(
        transcript=transcript_detail_response(db, refreshed_transcript),
        job=TranscriptIngestionJobDetail.model_validate(job, from_attributes=True),
    )


@api.post("/transcripts/{transcript_id}/retry-audio-file", response_model=TranscriptIngestionAccepted, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT
@WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT
def retry_transcript_audio_file(
    request: Request,
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript, job, _source_audio_blob, previous_job = retry_audio_file_ingestion(
        db,
        context.user,
        transcript_id=transcript_id,
    )
    clear_ingestion_retry_source(
        db,
        job_id=previous_job.id,
        clear_storage=True,
        clear_accounting=False,
        delete_backing_secret=True,
    )
    refreshed_transcript = db.get(Transcript, transcript.id) or transcript
    return TranscriptIngestionAccepted(
        transcript=transcript_detail_response(db, refreshed_transcript),
        job=TranscriptIngestionJobDetail.model_validate(job, from_attributes=True),
    )


@api.post("/transcripts/{transcript_id}/retry-audio", response_model=TranscriptIngestionAccepted, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
def retry_transcript_audio(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript, job = retry_failed_audio_ingestion(db, context.user, transcript_id=transcript_id)
    refreshed_transcript = db.get(Transcript, transcript.id) or transcript
    return TranscriptIngestionAccepted(
        transcript=transcript_detail_response(db, refreshed_transcript),
        job=TranscriptIngestionJobDetail.model_validate(job, from_attributes=True),
    )


@api.post("/transcripts/{transcript_id}/ingestion-jobs/{job_id}/retry-audio", response_model=TranscriptIngestionAccepted, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
def retry_transcript_ingestion_job_audio(
    transcript_id: UUID,
    job_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript, job = retry_failed_audio_ingestion(
        db, context.user, transcript_id=transcript_id, job_id=job_id,
    )
    refreshed_transcript = db.get(Transcript, transcript.id) or transcript
    return TranscriptIngestionAccepted(
        transcript=transcript_detail_response(db, refreshed_transcript),
        job=TranscriptIngestionJobDetail.model_validate(job, from_attributes=True),
    )


@api.get("/transcripts/{transcript_id}", response_model=TranscriptDetail, responses=error_responses)
def get_transcript_detail(transcript_id: UUID, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    transcript = get_active_owner_transcript(db, context.user, transcript_id=transcript_id)
    return transcript_detail_response(db, transcript)


@api.get("/transcripts/{transcript_id}/post-consultation-dictation", response_model=PostConsultationDictationDetail | None, responses=error_responses)
def get_transcript_dictation(transcript_id: UUID, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    dictation = get_post_consultation_dictation(db, context.user, transcript_id=transcript_id)
    return dictation_detail_response(db, dictation=dictation) if dictation is not None else None


@api.patch("/transcripts/{transcript_id}/post-consultation-dictation", response_model=PostConsultationDictationDetail, responses=error_responses)
def update_transcript_dictation(
    transcript_id: UUID,
    payload: PostConsultationDictationUpdate,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    dictation = update_post_consultation_dictation(db, context.user, transcript_id=transcript_id, combined_text=payload.combined_text)
    return dictation_detail_response(db, dictation=dictation)


@api.post(
    "/transcripts/{transcript_id}/post-consultation-dictation/preview-audio-file",
    response_model=PostConsultationDictationPreview,
    responses=error_responses,
)
@WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT
@WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT
def preview_transcript_dictation_audio_file(
    request: Request,
    transcript_id: UUID,
    audio: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    audio_bytes = read_whole_file_upload(upload=audio)
    text = transcribe_post_consultation_dictation_audio(
        db,
        context.user,
        transcript_id=transcript_id,
        audio_bytes=audio_bytes,
        filename=audio.filename or "audio.bin",
    )
    return PostConsultationDictationPreview(text=text)


@api.post(
    "/transcripts/{transcript_id}/quick-action-context/preview-audio-file",
    response_model=PromptContextPreview,
    responses=error_responses,
)
@WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT
@WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT
def preview_quick_action_context_audio_file(
    request: Request,
    transcript_id: UUID,
    audio: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    audio_bytes = read_whole_file_upload(upload=audio)
    text = transcribe_prompt_context_audio(
        db,
        context.user,
        transcript_id=transcript_id,
        audio_bytes=audio_bytes,
        filename=audio.filename or "audio.bin",
        attempt_kind=AttemptKind.stt_prompt_context,
    )
    return PromptContextPreview(text=text)


@api.post(
    "/transcripts/{transcript_id}/post-consultation-dictation/audio-file",
    response_model=PostConsultationDictationDetail,
    responses=error_responses,
)
@WHOLE_FILE_UPLOAD_DAILY_RATE_LIMIT
@WHOLE_FILE_UPLOAD_BURST_RATE_LIMIT
def upload_transcript_dictation_audio_file(
    request: Request,
    transcript_id: UUID,
    audio: UploadFile = File(...),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    audio_bytes = read_whole_file_upload(upload=audio)
    dictation = append_post_consultation_dictation_audio(
        db,
        context.user,
        transcript_id=transcript_id,
        audio_bytes=audio_bytes,
        filename=audio.filename or "audio.bin",
    )
    return dictation_detail_response(db, dictation=dictation)


@api.get("/transcribe/workspace", response_model=TranscribeWorkspaceDetail, responses=error_responses)
def get_transcribe_workspace(
    transcript_id: UUID | None = None,
    queued_transcript_id: UUID | None = None,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return resolve_transcribe_workspace_detail(
        db,
        current_user=context.user,
        transcript_id=str(transcript_id) if transcript_id is not None else None,
        queued_transcript_id=str(queued_transcript_id) if queued_transcript_id is not None else None,
        compact_documents=compact_documents,
        selected_note_document_id=selected_note_document_id,
        selected_followup_document_id=selected_followup_document_id,
    )


@api.post(
    "/transcribe/example-consultation",
    response_model=ExampleConsultationResponse,
    responses=error_responses,
)
def create_example_consultation(
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    transcript = create_first_run_example_consultation(db, owner=context.user)
    return ExampleConsultationResponse(id=transcript.id if transcript is not None else None)


@api.post("/transcribe/stt-health/recheck", responses=error_responses)
def recheck_transcribe_stt_health(
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return check_selected_stt_health_service(db, context.user, bypass_cache=True)


@api.get("/transcribe/workspace/stream", responses=error_responses)
async def stream_transcribe_workspace(
    request: Request,
    transcript_id: UUID | None = None,
    queued_transcript_id: UUID | None = None,
    once: bool = False,
    compact_documents: bool = False,
    selected_note_document_id: UUID | None = None,
    selected_followup_document_id: UUID | None = None,
):
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME)
    context = _require_full_context_from_token(request, raw_session_token)

    if once:
        with _open_realtime_workspace_db_session(request) as db:
            payload = resolve_transcribe_workspace_detail(
                db,
                current_user=context.user,
                transcript_id=str(transcript_id) if transcript_id is not None else None,
                queued_transcript_id=str(queued_transcript_id) if queued_transcript_id is not None else None,
                compact_documents=compact_documents,
                selected_note_document_id=selected_note_document_id,
                selected_followup_document_id=selected_followup_document_id,
                request=request,
            ).model_dump(mode="json")
        return Response(
            content=_serialize_sse_event(event="workspace", payload=payload),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return StreamingResponse(
        stream_transcribe_workspace_events(
            request=request,
            raw_session_token=raw_session_token,
            transcript_id=str(transcript_id) if transcript_id is not None else None,
            queued_transcript_id=str(queued_transcript_id) if queued_transcript_id is not None else None,
            once=once,
            compact_documents=compact_documents,
            selected_note_document_id=selected_note_document_id,
            selected_followup_document_id=selected_followup_document_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@api.get("/transcripts/{transcript_id}/generated-documents", response_model=list[GeneratedDocumentDetail], responses=error_responses)
def list_generated_documents_for_transcript(transcript_id: UUID, context: AuthenticatedContext = Depends(require_full_context), db: Session = Depends(get_db)):
    return [generated_document_response(db, document, actor=context.user) for document in list_generated_documents_for_transcript_service(db, context.user, transcript_id=transcript_id)]


@api.post(
    "/transcripts/{transcript_id}/consultation-split-analysis",
    response_model=ConsultationSplitAnalysisDetail,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def queue_consultation_split_analysis(
    request: Request,
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    payload = queue_split_analysis_api(db, context.user, transcript_id=transcript_id)
    return JSONResponse(
        status_code=(
            status.HTTP_202_ACCEPTED
            if payload.status in {"queued", "processing"}
            else status.HTTP_200_OK
        ),
        content=payload.model_dump(mode="json"),
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-split-intents",
    response_model=ConsultationSplitIntentStartResponse,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def create_consultation_split_intent(
    request: Request,
    transcript_id: UUID,
    payload: ConsultationSplitIntentStartRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    result = create_or_replay_consultation_split_intent(
        db,
        context.user,
        transcript_id=transcript_id,
        client_idempotency_key=payload.client_idempotency_key,
        selected_template_id=payload.selected_template_id,
        manual_review_requested=payload.manual_review_requested,
        retry_failed_analysis=payload.retry_failed_analysis,
        expected_source_revision=payload.expected_source_revision,
    )
    response = project_consultation_split_intent_start(db, context.user, result=result)
    return JSONResponse(
        status_code=(
            status.HTTP_202_ACCEPTED
            if response.analysis.status in {"queued", "processing"}
            else status.HTTP_200_OK
        ),
        content=response.model_dump(mode="json"),
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-split-intents/{intent_id}/continue-as-one-note",
    response_model=ConsultationSplitIntentContinueAsOneNoteResponse,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def continue_consultation_split_intent_as_one_note_route(
    request: Request,
    transcript_id: UUID,
    intent_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    result = continue_consultation_split_intent_as_one_note(
        db,
        context.user,
        transcript_id=transcript_id,
        intent_id=intent_id,
    )
    document = (
        generated_document_response(db, result.document, actor=context.user)
        if result.document is not None
        else None
    )
    payload = ConsultationSplitIntentContinueAsOneNoteResponse(
        intent_id=result.intent.id,
        idempotency_replayed=not result.created_new_document,
        document=document,
        consumed_document_deleted=(result.intent.status.value == "bypassed" and result.document is None),
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED if result.created_new_document else status.HTTP_200_OK,
        content=payload.model_dump(mode="json"),
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-split-draft",
    response_model=ConsultationSplitDraftDetail,
    responses=error_responses,
)
def initialize_consultation_split_draft(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return initialize_or_reuse_split_draft(db, context.user, transcript_id=transcript_id)


@api.get(
    "/transcripts/{transcript_id}/consultation-split-draft",
    response_model=ConsultationSplitDraftDetail,
    responses=error_responses,
)
def get_consultation_split_draft(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return read_split_draft(db, context.user, transcript_id=transcript_id)


@api.put(
    "/transcripts/{transcript_id}/consultation-split-draft",
    response_model=ConsultationSplitDraftDetail,
    responses=error_responses,
)
def replace_consultation_split_draft(
    transcript_id: UUID,
    payload: ConsultationSplitDraftReplace,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return replace_split_draft(db, context.user, transcript_id=transcript_id, payload=payload)


@api.post(
    "/transcripts/{transcript_id}/consultation-split-draft/confirm",
    response_model=ConsultationSplitDraftConfirmResponse,
    responses=error_responses,
)
def confirm_consultation_split_draft(
    request: Request,
    transcript_id: UUID,
    payload: ConsultationSplitDraftConfirmRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    response = confirm_split_draft(db, context.user, transcript_id=transcript_id, payload=payload)
    return JSONResponse(
        status_code=status.HTTP_200_OK if response.idempotency_replayed else status.HTTP_202_ACCEPTED,
        content=response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-split-batches/{batch_id}/regenerate",
    response_model=ConsultationSplitBatchRegenerateResponse,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def regenerate_consultation_split_batch_route(
    request: Request,
    transcript_id: UUID,
    batch_id: UUID,
    payload: ConsultationSplitBatchRegenerateRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    result = regenerate_confirmed_split_batch(
        db, context.user, transcript_id=transcript_id, batch_id=batch_id,
        client_idempotency_key=payload.client_idempotency_key,
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK if result.replayed else status.HTTP_202_ACCEPTED,
        content=ConsultationSplitBatchRegenerateResponse(
            batch_id=result.batch_id, execution_id=result.execution_id,
            idempotency_replayed=result.replayed,
        ).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@api.post(
    "/transcripts/{transcript_id}/consultation-split-batches/{batch_id}/keep-available-notes",
    response_model=ConsultationSplitKeepAvailableResponse,
    responses=error_responses,
)
def keep_available_consultation_split_notes_route(
    request: Request,
    transcript_id: UUID,
    batch_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    # Deliberately no LLM limiter: this is a local, clinician-directed database
    # operation and cannot submit provider work.
    documents = keep_available_split_notes(db, context.user, transcript_id=transcript_id, batch_id=batch_id)
    return JSONResponse(content=ConsultationSplitKeepAvailableResponse(
        batch_id=batch_id, status="completed_partial", document_ids=[document.id for document in documents]
    ).model_dump(mode="json"), headers={"Cache-Control": "no-store"})


@api.post(
    "/transcripts/{transcript_id}/consultation-split-batches/{batch_id}/retry-missing-notes",
    response_model=ConsultationSplitRetryMissingResponse,
    responses=error_responses,
)
@LLM_GENERATION_BURST_RATE_LIMIT
def retry_missing_consultation_split_notes_route(
    request: Request,
    transcript_id: UUID,
    batch_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    result = retry_missing_split_notes(db, context.user, transcript_id=transcript_id, batch_id=batch_id)
    return JSONResponse(
        status_code=status.HTTP_200_OK if result.replayed else status.HTTP_202_ACCEPTED,
        content=ConsultationSplitRetryMissingResponse(
            batch_id=batch_id, execution_id=result.execution_id,
            idempotency_replayed=result.replayed,
        ).model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


def _template_suggestion_response(db: Session, actor: User, *, transcript_id: UUID) -> TemplateSuggestionResponse:
    job, suggestion = get_template_suggestion_service(db, actor, transcript_id=transcript_id)
    return TemplateSuggestionResponse(
        status=job.status.value if job is not None else "not_eligible",
        suggestion=suggestion,
    )


@api.post(
    "/transcripts/{transcript_id}/template-suggestion",
    response_model=TemplateSuggestionResponse,
    responses=error_responses,
)
def queue_template_suggestion(
    transcript_id: UUID,
    payload: TemplateSuggestionRequest | None = Body(default=None),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    template_suggestion_logger.info(
        "template_suggestion_request_received",
        extra={
            "event": "template_suggestion_request_received",
            "transcript_id": str(transcript_id),
            "owner_user_id": str(context.user.id),
            "team_id": str(context.user.team_id),
        },
    )
    queue_template_suggestion_service(
        db, context.user, transcript_id=transcript_id,
        selected_template_id=payload.selected_template_id if payload else None,
    )
    payload = _template_suggestion_response(db, context.user, transcript_id=transcript_id)
    template_suggestion_logger.info(
        "template_suggestion_request_responded",
        extra={
            "event": "template_suggestion_request_responded",
            "transcript_id": str(transcript_id),
            "owner_user_id": str(context.user.id),
            "team_id": str(context.user.team_id),
            "status": payload.status,
            "has_suggestion": payload.suggestion is not None,
        },
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED if payload.status in {"queued", "processing"} else status.HTTP_200_OK,
        content=payload.model_dump(mode="json"),
    )


@api.get(
    "/transcripts/{transcript_id}/template-suggestion",
    response_model=TemplateSuggestionResponse,
    responses=error_responses,
)
def get_template_suggestion(
    transcript_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    payload = _template_suggestion_response(db, context.user, transcript_id=transcript_id)
    template_suggestion_logger.info(
        "template_suggestion_poll_responded",
        extra={
            "event": "template_suggestion_poll_responded",
            "transcript_id": str(transcript_id),
            "owner_user_id": str(context.user.id),
            "team_id": str(context.user.team_id),
            "status": payload.status,
            "has_suggestion": payload.suggestion is not None,
        },
    )
    return payload


@api.get("/generated-documents/{generated_document_id}/redaction-debug", response_model=GeneratedDocumentRedactionDebugDetail, responses=error_responses)
def get_generated_document_redaction_debug(
    generated_document_id: UUID,
    context: AuthenticatedContext = Depends(require_local_dev_debug_context),
    db: Session = Depends(get_db),
):
    document = db.get(GeneratedDocument, generated_document_id)
    if document is None:
        raise AppError(404, "not_found", "Generated document not found", {"resource": "generated_document", "generated_document_id": str(generated_document_id)})
    if document.owner_user_id != context.user.id:
        raise AppError(403, "forbidden", "Generated document access is restricted to the owning user")
    get_active_owner_transcript(db, context.user, transcript_id=document.transcript_id)
    return generated_document_redaction_debug_response(db, document)


@api.patch("/generated-documents/{generated_document_id}", response_model=GeneratedDocumentDetail, responses=error_responses)
def update_generated_document(
    generated_document_id: UUID,
    payload: GeneratedDocumentUpdateRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    document = update_generated_document_content_service(db, context.user, generated_document_id=generated_document_id, payload=payload)
    return generated_document_response(db, document, actor=context.user)


@api.delete("/generated-documents/{generated_document_id}", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses)
def delete_generated_document(
    generated_document_id: UUID,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    delete_generated_document_service(db, context.user, generated_document_id=generated_document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@api.post(
    "/generated-documents/{generated_document_id}/regenerate",
    response_model=GeneratedDocumentDetail,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses,
)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def regenerate_generated_document(
    request: Request,
    generated_document_id: UUID,
    payload: RegenerateGeneratedDocumentRequest = Body(
        default_factory=RegenerateGeneratedDocumentRequest
    ),
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    document = queue_generated_document_regeneration_service(
        db,
        context.user,
        generated_document_id=generated_document_id,
        steering_text=payload.steering_text,
        steering_preset=payload.steering_preset,
        follow_up_prompt_text=payload.follow_up_prompt_text,
        request=request,
    )
    return generated_document_response(db, document, actor=context.user)


@api.post("/transcripts/{transcript_id}/generate-output", response_model=GeneratedDocumentDetail, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_transcript_output(
    request: Request,
    transcript_id: UUID,
    payload: GenerateTemplateOutputRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    document = queue_document_generation_from_template_service(
        db, context.user, transcript_id=transcript_id, template_id=payload.template_id,
        request=request, expected_source_revision=payload.expected_source_revision,
    )
    return generated_document_response(db, document, actor=context.user)


@api.post("/transcripts/{transcript_id}/generate-followup", response_model=GeneratedDocumentDetail, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def generate_transcript_followup(
    request: Request,
    transcript_id: UUID,
    payload: GenerateFollowupRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    document = queue_followup_generation_service(
        db, context.user, transcript_id=transcript_id, prompt_text=payload.prompt_text,
        request=request, expected_source_revision=payload.expected_source_revision,
    )
    return generated_document_response(db, document, actor=context.user)


@api.post("/transcripts/{transcript_id}/run-quick-action", response_model=GeneratedDocumentDetail, status_code=status.HTTP_202_ACCEPTED, responses=error_responses)
@LLM_GENERATION_DAILY_RATE_LIMIT
@LLM_GENERATION_BURST_RATE_LIMIT
def run_transcript_quick_action(
    request: Request,
    transcript_id: UUID,
    payload: GenerateQuickActionRequest,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    document = queue_quick_action_generation_service(
        db, context.user, transcript_id=transcript_id, quick_action_id=payload.quick_action_id,
        context_text=payload.context_text, request=request,
        expected_source_revision=payload.expected_source_revision,
    )
    return generated_document_response(db, document, actor=context.user)


@api.get("/transcripts", response_model=TranscriptListPage, responses=error_responses)
def list_transcripts(
    limit: int | None = None,
    cursor: str | None = None,
    context: AuthenticatedContext = Depends(require_full_context),
    db: Session = Depends(get_db),
):
    return list_transcript_history_page(db, context.user, limit=limit, cursor=cursor)
