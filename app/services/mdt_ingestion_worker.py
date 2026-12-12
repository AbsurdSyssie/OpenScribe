"""Receipt-bound provider worker for MDT audio ingestion jobs."""
from __future__ import annotations

import hmac
import io
import json
import wave
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptKind, AttemptOutcome, AttemptStatus, ProviderAttempt, Transcript,
    TranscriptIngestionJob, TranscriptIngestionJobKind,
    TranscriptIngestionJobStatus, User, Team, TeamSttConfig, TeamStatus,
    UserStatus, QuotaResource, utcnow,
)
from app.models_mdt import MDTMeeting
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_control import MDTControlState
from app.services.telehealth_audio import TelehealthSourceSpan
from app.services.mdt_capture import MDT_PCM_SAMPLE_RATE
from app.services.vault import transcript_ingestion_source_audio_ref


_PROVIDER_FIELDS = (
    "team_id", "stt_config_id", "stt_provider_preset", "stt_adapter_kind",
    "stt_base_url", "stt_transcribe_path", "stt_file_field_name",
    "stt_response_text_path", "stt_extra_form_fields_json", "stt_model_name",
    "stt_model_field_name", "stt_language", "stt_language_field_name",
    "stt_segments_path", "stt_segment_text_field", "stt_segment_start_field",
    "stt_segment_end_field", "stt_segment_speaker_field", "stt_diarisation_enabled",
    "stt_diarization_batch_enabled", "stt_diarization_field_name",
    "stt_diarization_on_value", "stt_diarization_off_value",
)


@dataclass(frozen=True, slots=True)
class _MDTJobBinding:
    owner_id: UUID
    team_id: UUID
    transcript_id: UUID
    meeting_id: UUID
    source_id: UUID
    receipt_id: UUID
    capture_epoch: int
    sequence_no: int
    first_sample_offset: int
    sample_count: int
    timeline_sample_rate: int
    timing_spans_json: str
    gap_json: str | None
    request_fingerprint: str
    timing_evidence_json: str
    timing_evidence_fingerprint: str | None
    request_idempotency_key: str
    job_id: UUID
    attempt_number: int
    source_filename: str
    source_audio_vault_ref: str
    source_audio_size_bytes: int
    source_audio_duration_seconds: float


def _json_identity(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _binding_from_bundle(bundle: "_Bundle") -> _MDTJobBinding:
    receipt, source, meeting, job = bundle.receipt, bundle.source, bundle.meeting, bundle.job
    if receipt is None or source is None or meeting is None or job.source_audio_vault_ref is None:
        raise AppError(409, "mdt_receipt_unavailable", "Accepted audio binding is unavailable")
    return _MDTJobBinding(
        owner_id=bundle.owner.id, team_id=bundle.team.id, transcript_id=bundle.root.id,
        meeting_id=meeting.id, source_id=source.id, receipt_id=receipt.id,
        capture_epoch=receipt.capture_epoch, sequence_no=receipt.sequence_no,
        first_sample_offset=receipt.first_sample_offset, sample_count=receipt.sample_count,
        timeline_sample_rate=receipt.timeline_sample_rate,
        timing_spans_json=_json_identity(receipt.timing_spans_json),
        gap_json=_json_identity(receipt.gap_json) if receipt.gap_json is not None else None,
        request_fingerprint=receipt.request_fingerprint,
        timing_evidence_json=_json_identity(receipt.timing_evidence_json),
        timing_evidence_fingerprint=receipt.timing_evidence_fingerprint,
        request_idempotency_key=job.request_idempotency_key,
        job_id=job.id, attempt_number=job.active_attempt_number,
        source_filename=job.source_filename, source_audio_vault_ref=job.source_audio_vault_ref,
        source_audio_size_bytes=receipt.source_audio_size_bytes,
        source_audio_duration_seconds=receipt.source_audio_duration_seconds,
    )


def _credential_identity(config: TeamSttConfig) -> tuple[object, ...]:
    """Non-secret identity for the credential resolution used by this attempt."""
    return (
        config.id, config.team_id, config.revision_of_config_id,
        config.vault_secret_ref, config.credential_fingerprint,
        getattr(config.credential_status, "value", config.credential_status),
        config.updated_at.isoformat() if config.updated_at is not None else None,
    )


def _valid_timing_seal(db: Session, bundle: "_Bundle") -> bool:
    receipt = bundle.receipt
    if receipt is None:
        return False
    from app.services.mdt_ingestion import (
        _is_verified_timing_evidence_shape, _verify_timing_evidence_fingerprint,
    )
    evidence = receipt.timing_evidence_json
    if not isinstance(evidence, dict):
        return False
    status = evidence.get("status")
    if (
        receipt.timing_evidence_fingerprint is None
        and evidence in (
            {"version": 1, "status": "unverified_internal"},
            {"version": 1, "status": "unverified_legacy"},
        )
    ):
        # Pre-seal receipts may still transcribe, but cannot be auto-assigned.
        return True
    if not receipt.timing_evidence_fingerprint:
        return False
    if status == "server_verified":
        if not _is_verified_timing_evidence_shape(evidence):
            return False
    elif status != "unverified_internal":
        return False
    return _verify_timing_evidence_fingerprint(
        db, owner_user_id=bundle.owner.id, receipt=receipt,
    )


def _load_config_identity(
    db: Session, *, config_id: UUID | None, team_id: UUID,
) -> tuple[TeamSttConfig, tuple[object, ...]] | None:
    if config_id is None:
        return None
    config = db.scalar(select(TeamSttConfig).where(
        TeamSttConfig.id == config_id,
    ).execution_options(populate_existing=True))
    if config is None or config.team_id != team_id:
        return None
    return config, _credential_identity(config)


def _pre_read_scope_gate(
    db: Session, *, binding: _MDTJobBinding,
    credential_identity: tuple[object, ...],
) -> _Bundle:
    """Revalidate locked binding, credential identity and retention before Vault read."""
    from app.services.transcripts import ingestion_retry_source_expired, transcript_is_expired

    db.rollback()
    bundle = _locked_bundle(db, job_id=binding.job_id)
    if (bundle is None or not _valid_binding(bundle) or not _valid_timing_seal(db, bundle)
            or _binding_from_bundle(bundle) != binding):
        raise AppError(409, "mdt_receipt_unavailable", "Accepted audio binding is unavailable")
    from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
    if bundle.receipt is None or receipt_has_contribution_erasure(db, bundle.receipt.id):
        raise AppError(409, "mdt_receipt_unavailable", "Accepted audio binding is unavailable")
    config = db.scalar(select(TeamSttConfig).where(
        TeamSttConfig.id == bundle.job.stt_config_id,
        TeamSttConfig.team_id == bundle.team.id,
    ).with_for_update(read=True).execution_options(populate_existing=True))
    if config is None or _credential_identity(config) != credential_identity:
        raise AppError(409, "mdt_worker_scope_changed", "Meeting audio scope changed; retry the audio part")
    checked_at = utcnow()
    if transcript_is_expired(bundle.root, now=checked_at) or ingestion_retry_source_expired(bundle.job, now=checked_at):
        raise AppError(409, "ingestion_source_expired", "Queued audio is no longer available")
    if (
        bundle.job.status is not TranscriptIngestionJobStatus.queued
        or bundle.job.active_attempt_number != binding.attempt_number
        or bundle.attempt is None or bundle.attempt.status is not AttemptStatus.reserved
    ):
        raise AppError(409, "ingestion_attempt_conflict", "Meeting audio is no longer queued for processing")
    return bundle


def _verify_receipt_audio(db: Session, *, binding: _MDTJobBinding, audio_bytes: bytes) -> bytes:
    """Check canonical WAV shape and keyed receipt fingerprint before claim."""
    from app.services.mdt_capture import MDT_PCM_SAMPLE_RATE
    from app.services.mdt_ingestion import _request_fingerprint

    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
            if (
                wav.getcomptype() != "NONE" or wav.getnchannels() != 1
                or wav.getsampwidth() != 2 or wav.getframerate() != MDT_PCM_SAMPLE_RATE
                or wav.getnframes() != binding.sample_count
            ):
                raise ValueError("noncanonical WAV")
            pcm16_bytes = wav.readframes(binding.sample_count)
    except (wave.Error, EOFError, ValueError) as exc:
        raise AppError(409, "mdt_receipt_audio_mismatch", "Accepted audio does not match its receipt") from exc
    if (
        binding.timeline_sample_rate != MDT_PCM_SAMPLE_RATE
        or len(pcm16_bytes) != binding.sample_count * 2
        or len(audio_bytes) != len(pcm16_bytes) + 44
        or len(audio_bytes) != binding.source_audio_size_bytes
    ):
        raise AppError(409, "mdt_receipt_audio_mismatch", "Accepted audio does not match its receipt")
    try:
        raw_spans = json.loads(binding.timing_spans_json)
        spans = tuple(TelehealthSourceSpan(**item) for item in raw_spans)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AppError(409, "mdt_receipt_audio_mismatch", "Accepted audio does not match its receipt") from exc
    actual = _request_fingerprint(
        db, owner_user_id=binding.owner_id, source_id=binding.source_id,
        capture_epoch=binding.capture_epoch, sequence_no=binding.sequence_no,
        first_sample_offset=binding.first_sample_offset, pcm16_bytes=pcm16_bytes,
        timeline_sample_rate=binding.timeline_sample_rate, spans=spans, existing_owner=True,
    )
    if not hmac.compare_digest(actual, binding.request_fingerprint):
        raise AppError(409, "mdt_receipt_audio_mismatch", "Accepted audio does not match its receipt")
    return pcm16_bytes


@dataclass(slots=True)
class _Bundle:
    team: Team
    owner: User
    root: Transcript
    meeting: MDTMeeting | None
    control: MDTControlState | None
    job: TranscriptIngestionJob
    receipt: MDTAudioReceipt | None
    source: MDTSource | None
    attempt: ProviderAttempt | None


def _locked_bundle(db: Session, *, job_id: UUID) -> _Bundle | None:
    """Lock Team→owner→root→meeting/control→source→receipt→job→attempt."""
    identity = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ))
    if identity is None:
        return None
    team = db.scalar(select(Team).where(Team.id == identity.team_id)
                     .with_for_update(read=True, key_share=True)
                     .execution_options(populate_existing=True))
    owner = db.scalar(select(User).where(User.id == identity.owner_user_id)
                      .with_for_update().execution_options(populate_existing=True))
    root = db.scalar(select(Transcript).where(Transcript.id == identity.transcript_id)
                     .with_for_update().execution_options(populate_existing=True))
    if team is None or owner is None or root is None or not root.is_mdt or root.owner_user_id != owner.id:
        return None
    meeting = db.scalar(select(MDTMeeting).where(
        MDTMeeting.transcript_id == root.id,
    ).with_for_update().execution_options(populate_existing=True))
    control = None
    if meeting is not None:
        control = db.scalar(select(MDTControlState).where(
            MDTControlState.meeting_id == meeting.id,
        ).with_for_update().execution_options(populate_existing=True))
    receipt_hint = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.ingestion_job_id == job_id,
    ).limit(1))
    source = None
    if receipt_hint is not None:
        source = db.scalar(select(MDTSource).where(
            MDTSource.id == receipt_hint.source_id,
            MDTSource.meeting_id == receipt_hint.meeting_id,
        ).with_for_update().execution_options(populate_existing=True))
    receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.id == receipt_hint.id,
        MDTAudioReceipt.ingestion_job_id == job_id,
    ).with_for_update().execution_options(populate_existing=True)) if receipt_hint is not None else None
    job = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ).with_for_update().execution_options(populate_existing=True))
    if job is None:
        return None
    attempt = db.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
        ProviderAttempt.correlation_id == job.id,
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
        ProviderAttempt.attempt_number == job.active_attempt_number,
    ).with_for_update().execution_options(populate_existing=True))
    return _Bundle(team, owner, root, meeting, control, job, receipt, source, attempt)


def _valid_binding(bundle: _Bundle) -> bool:
    job, receipt, source = bundle.job, bundle.receipt, bundle.source
    return bool(
        bundle.root.team_id == bundle.owner.team_id == job.team_id
        and bundle.team.status is TeamStatus.active
        and bundle.owner.status is UserStatus.active and not bundle.owner.is_system_admin
        and job.owner_user_id == bundle.owner.id and job.transcript_id == bundle.root.id
        and job.job_kind is TranscriptIngestionJobKind.audio_file
        and job.source_audio_vault_ref == transcript_ingestion_source_audio_ref(job.id)
        and job.source_audio_blob is None
        and bundle.meeting is not None and bundle.meeting.transcript_id == bundle.root.id
        and receipt is not None and source is not None
        and receipt.meeting_id == bundle.meeting.id
        and source.meeting_id == bundle.meeting.id
        and receipt.source_id == source.id
        and receipt.ingestion_job_id == job.id
        and job.request_idempotency_key == f"mdt:{receipt.id.hex}"
        and receipt.timeline_sample_rate == MDT_PCM_SAMPLE_RATE
        and receipt.source_audio_size_bytes == receipt.sample_count * 2 + 44
        and receipt.source_audio_duration_seconds == receipt.sample_count / MDT_PCM_SAMPLE_RATE
        and job.source_audio_size_bytes == receipt.source_audio_size_bytes
        and job.source_audio_duration_seconds == receipt.source_audio_duration_seconds
        and bundle.attempt is not None
        and bundle.attempt.owner_user_id == bundle.owner.id
        and bundle.attempt.team_id == job.team_id
        and bundle.attempt.transcript_id == bundle.root.id
        and bundle.attempt.resource is QuotaResource.audio_seconds
        and bundle.attempt.provider_adapter == job.stt_adapter_kind
        and bundle.attempt.provider_model == job.stt_model_name
    )


def _attempt_identity_valid(bundle: _Bundle, *, attempt_number: int) -> bool:
    attempt, job = bundle.attempt, bundle.job
    return bool(
        attempt is not None and attempt.id is not None
        and attempt.correlation_id == job.id
        and attempt.transcript_ingestion_job_id == job.id
        and attempt.attempt_kind is AttemptKind.stt_conversation
        and attempt.attempt_number == attempt_number
        and attempt.owner_user_id == bundle.owner.id
        and attempt.team_id == bundle.team.id
        and attempt.transcript_id == bundle.root.id
        and attempt.resource is QuotaResource.audio_seconds
    )


def _released_job(db: Session, job: TranscriptIngestionJob) -> TranscriptIngestionJob:
    from app.services.transcripts import _return_released_ingestion_job
    return _return_released_ingestion_job(db, job)


def _finish_failure(
    db: Session, *, job_id: UUID, expected_attempt: int, preclaim_only: bool,
    code: str, outcome: AttemptOutcome, cleanup_audio: bool = False,
    orphan_secret_ref: str | None = None,
) -> TranscriptIngestionJob | None:
    """Settle only the MDT job/attempt; preserve retained audio for recovery."""
    from app.services.quotas import cancel_provider_attempt, settle_provider_attempt_audio
    from app.services.transcripts import queue_transcript_audio_cleanup

    db.rollback()
    bundle = _locked_bundle(db, job_id=job_id)
    if bundle is None:
        return _settle_orphaned_mdt_attempt(
            db, job_id=job_id, expected_attempt=expected_attempt, preclaim_only=preclaim_only,
        )
    job, attempt = bundle.job, bundle.attempt
    if job.status in {
        TranscriptIngestionJobStatus.completed,
        TranscriptIngestionJobStatus.applied,
        TranscriptIngestionJobStatus.failed,
    }:
        return _released_job(db, job)
    if job.active_attempt_number != expected_attempt:
        return _released_job(db, job)
    expected_job_status = (
        TranscriptIngestionJobStatus.queued if preclaim_only
        else TranscriptIngestionJobStatus.processing
    )
    if job.status is not expected_job_status:
        return _released_job(db, job)
    attempt_valid = _attempt_identity_valid(bundle, attempt_number=expected_attempt)
    attempt_transition_valid = bool(
        attempt_valid and attempt is not None
        and (
            (preclaim_only and attempt.status is AttemptStatus.reserved)
            or (not preclaim_only and attempt.status is AttemptStatus.submitted)
        )
    )
    if attempt_valid and attempt is not None:
        if preclaim_only and attempt.status is AttemptStatus.reserved:
            cancel_provider_attempt(db, attempt_id=attempt.id)
        elif not preclaim_only and attempt.status is AttemptStatus.submitted:
            settle_provider_attempt_audio(
                db, attempt_id=attempt.id,
                measured_audio_seconds=attempt.measured_audio_seconds, outcome=outcome,
            )
        elif preclaim_only and attempt.status is not AttemptStatus.reserved and job.status is not TranscriptIngestionJobStatus.queued:
            # Another worker may already have crossed the dispatch fence.
            return _released_job(db, job)
    if (
        not _valid_binding(bundle) or not attempt_transition_valid
        or cleanup_audio
        or code in {"ingestion_source_expired", "mdt_receipt_audio_mismatch", "mdt_receipt_unavailable"}
    ) and job.source_audio_vault_ref:
        canonical_ref = transcript_ingestion_source_audio_ref(job.id)
        cleanup_refs = [canonical_ref]
        if orphan_secret_ref == canonical_ref:
            cleanup_refs.append(orphan_secret_ref)
        queue_transcript_audio_cleanup(db, secret_refs=cleanup_refs)
        job.source_audio_vault_ref = None
        job.source_audio_blob = None
    job.status = TranscriptIngestionJobStatus.failed
    job.error_code = code
    job.error_message = "Meeting audio could not be transcribed. Retry the audio part."
    job.completed_at = utcnow()
    db.add(job)
    db.commit()
    db.refresh(job)
    return _released_job(db, job)


def _settle_orphaned_mdt_attempt(
    db: Session, *, job_id: UUID, expected_attempt: int, preclaim_only: bool,
) -> TranscriptIngestionJob | None:
    """Settle a submitted MDT call if deletion removed its binding mid-call."""
    from app.services.quotas import cancel_provider_attempt, settle_provider_attempt_audio
    from app.services.transcripts import queue_transcript_audio_cleanup

    identity = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ))
    if identity is None or not (identity.request_idempotency_key or "").startswith("mdt:"):
        return None
    existing_root = db.get(Transcript, identity.transcript_id)
    if existing_root is not None and not existing_root.is_mdt:
        return None
    team = db.scalar(select(Team).where(Team.id == identity.team_id)
                     .with_for_update(read=True, key_share=True)
                     .execution_options(populate_existing=True))
    owner = db.scalar(select(User).where(User.id == identity.owner_user_id)
                      .with_for_update().execution_options(populate_existing=True))
    if team is None or owner is None:
        db.rollback()
        return None
    job = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ).with_for_update().execution_options(populate_existing=True))
    expected_status = (
        TranscriptIngestionJobStatus.queued if preclaim_only
        else TranscriptIngestionJobStatus.processing
    )
    if job is None or job.status is not expected_status or job.active_attempt_number != expected_attempt:
        db.rollback()
        return None
    attempt = db.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job_id,
        ProviderAttempt.correlation_id == job_id,
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
        ProviderAttempt.attempt_number == expected_attempt,
    ).order_by(ProviderAttempt.attempt_number.desc()).limit(1).with_for_update())
    attempt_valid = bool(
        attempt is not None and attempt.owner_user_id == identity.owner_user_id
        and attempt.team_id == identity.team_id and attempt.transcript_id == identity.transcript_id
        and attempt.resource is QuotaResource.audio_seconds
        and attempt.attempt_number == expected_attempt
    )
    if attempt_valid and attempt is not None and not preclaim_only and attempt.status is AttemptStatus.submitted:
        settle_provider_attempt_audio(
            db, attempt_id=attempt.id,
            measured_audio_seconds=attempt.measured_audio_seconds,
            outcome=AttemptOutcome.unknown,
        )
    elif attempt_valid and attempt is not None and preclaim_only and attempt.status is AttemptStatus.reserved:
        cancel_provider_attempt(db, attempt_id=attempt.id)
    if job.source_audio_vault_ref:
        queue_transcript_audio_cleanup(
            db, secret_refs=[transcript_ingestion_source_audio_ref(job.id)],
        )
        job.source_audio_vault_ref = None
        job.source_audio_blob = None
    job.status = TranscriptIngestionJobStatus.failed
    job.error_code = "mdt_receipt_unavailable"
    job.error_message = "Meeting audio could not be transcribed. Retry the audio part."
    job.completed_at = utcnow()
    db.add(job)
    db.commit()
    return None


def _claim_mdt_job(
    db: Session, *, job_id: UUID, expected_attempt: int,
    expected_owner_id: UUID, expected_team_id: UUID, expected_config_id: UUID | None,
    expected_provider_snapshot: tuple[object, ...], expected_binding: _MDTJobBinding,
    expected_credential_identity: tuple[object, ...],
) -> _MDTJobBinding | TranscriptIngestionJob | None:
    from app.services.quotas import mark_provider_attempt_submitted
    from app.services.transcripts import (
        INGESTION_PROVIDER_DEADLINE_SECONDS, ingestion_retry_source_expired,
        transcript_is_expired,
    )

    db.rollback()
    bundle = _locked_bundle(db, job_id=job_id)
    if bundle is None or not _valid_binding(bundle) or not _valid_timing_seal(db, bundle):
        return None
    job, receipt, attempt = bundle.job, bundle.receipt, bundle.attempt
    assert receipt is not None and attempt is not None
    from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
    if receipt_has_contribution_erasure(db, receipt.id):
        raise AppError(409, "mdt_receipt_unavailable", "Accepted audio binding is unavailable")
    if (
        bundle.owner.id != expected_owner_id or bundle.owner.status is not UserStatus.active
        or bundle.owner.is_system_admin or bundle.team.status is not TeamStatus.active
        or bundle.owner.team_id != expected_team_id or job.team_id != expected_team_id
        or job.stt_config_id != expected_config_id
        or _provider_snapshot(job) != expected_provider_snapshot
        or _binding_from_bundle(bundle) != expected_binding
    ):
        raise AppError(409, "mdt_worker_scope_changed", "Meeting audio scope changed; retry the audio part")
    config = db.scalar(select(TeamSttConfig).where(
        TeamSttConfig.id == job.stt_config_id,
        TeamSttConfig.team_id == bundle.team.id,
    ).with_for_update(read=True).execution_options(populate_existing=True)) if job.stt_config_id is not None else None
    if config is None or _credential_identity(config) != expected_credential_identity:
        raise AppError(409, "mdt_worker_scope_changed", "Meeting audio scope changed; retry the audio part")
    now = utcnow()
    if transcript_is_expired(bundle.root, now=now) or ingestion_retry_source_expired(job, now=now):
        raise AppError(409, "ingestion_source_expired", "Queued audio is no longer available")
    if job.status is not TranscriptIngestionJobStatus.queued:
        return _released_job(db, job)
    if job.active_attempt_number != expected_attempt or attempt.attempt_number != expected_attempt:
        return _released_job(db, job)
    if attempt.status is not AttemptStatus.reserved:
        return _released_job(db, job)
    claim = db.execute(update(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job.id,
        TranscriptIngestionJob.status == TranscriptIngestionJobStatus.queued,
        TranscriptIngestionJob.active_attempt_number == expected_attempt,
    ).values(status=TranscriptIngestionJobStatus.processing, started_at=now, next_retry_at=None))
    if claim.rowcount != 1:
        db.rollback()
        return None
    db.expire(job)
    db.refresh(job)
    mark_provider_attempt_submitted(
        db, attempt_id=attempt.id,
        deadline_at=now + timedelta(seconds=INGESTION_PROVIDER_DEADLINE_SECONDS), now=now,
    )
    db.commit()
    return expected_binding


def _provider_snapshot(job: TranscriptIngestionJob) -> tuple[object, ...]:
    return tuple(
        _json_identity(getattr(job, field)) if field == "stt_extra_form_fields_json"
        else getattr(job, field)
        for field in _PROVIDER_FIELDS
    )


def _provider_kwargs(snapshot: tuple[object, ...]) -> dict[str, object]:
    values = dict(zip(_PROVIDER_FIELDS, snapshot, strict=True))
    values["stt_extra_form_fields_json"] = json.loads(values["stt_extra_form_fields_json"])
    aliases = {
        "team_id": "team_id", "stt_config_id": "stt_config_id",
        "stt_provider_preset": "provider_preset", "stt_adapter_kind": "adapter_kind",
        "stt_base_url": "base_url", "stt_transcribe_path": "transcribe_path",
        "stt_file_field_name": "file_field_name", "stt_response_text_path": "response_text_path",
        "stt_extra_form_fields_json": "extra_form_fields_json", "stt_model_name": "model_name",
        "stt_model_field_name": "model_field_name", "stt_language": "language",
        "stt_language_field_name": "language_field_name", "stt_segments_path": "segments_path",
        "stt_segment_text_field": "segment_text_field", "stt_segment_start_field": "segment_start_field",
        "stt_segment_end_field": "segment_end_field", "stt_segment_speaker_field": "segment_speaker_field",
        "stt_diarisation_enabled": "stt_diarisation_enabled",
        "stt_diarization_batch_enabled": "diarization_batch_enabled",
        "stt_diarization_field_name": "diarization_field_name",
        "stt_diarization_on_value": "diarization_on_value",
        "stt_diarization_off_value": "diarization_off_value",
    }
    return {aliases[name]: value for name, value in values.items()}


def process_mdt_ingestion_job(
    db: Session, *, job_id: UUID, legacy_audio_bytes: bytes | None = None,
    dispatch_sequence: int | None = None,
) -> TranscriptIngestionJob | None:
    """Process one MDT receipt without using ordinary transcript append logic."""
    from app.services.audio import enforce_whole_file_duration_limit, normalize_audio_to_wav_16k_mono
    from app.services.mdt_results import persist_mdt_transcription_result
    from app.services.quotas import settle_provider_attempt_audio
    from app.services.stt import resolve_stt_snapshot_bearer_token, transcribe_with_stt_snapshot
    from app.services.transcripts import (
        _log_ingestion_failure, _read_queued_source_audio, _safe_ingestion_diagnostic_error_code,
        _retry_failure_outcome, queue_transcript_audio_cleanup,
        transcript_is_expired, ingestion_retry_source_expired,
    )

    identity = db.get(TranscriptIngestionJob, job_id)
    if identity is None:
        return None
    root_hint = db.get(Transcript, identity.transcript_id)
    if root_hint is None:
        if (identity.request_idempotency_key or "").startswith("mdt:"):
            return _finish_failure(
                db, job_id=job_id, expected_attempt=identity.active_attempt_number,
                preclaim_only=identity.status is TranscriptIngestionJobStatus.queued,
                code="mdt_receipt_unavailable",
                outcome=(AttemptOutcome.failed if identity.status is TranscriptIngestionJobStatus.queued
                         else AttemptOutcome.unknown),
            )
        return None
    if not root_hint.is_mdt:
        # Callers only route MDT-root jobs here. This guard prevents a bad
        # receipt from converting an ordinary transcript job into MDT work.
        return None

    bundle = _locked_bundle(db, job_id=job_id)
    if bundle is None:
        return _finish_failure(
            db, job_id=job_id, expected_attempt=identity.active_attempt_number,
            preclaim_only=identity.status is TranscriptIngestionJobStatus.queued,
            code="mdt_receipt_unavailable",
            outcome=(AttemptOutcome.failed if identity.status is TranscriptIngestionJobStatus.queued
                     else AttemptOutcome.unknown),
        )
    job = bundle.job
    if job.status is not TranscriptIngestionJobStatus.queued:
        return _released_job(db, job)
    from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
    if bundle.receipt is not None and receipt_has_contribution_erasure(db, bundle.receipt.id):
        return _finish_failure(db, job_id=job_id, expected_attempt=job.active_attempt_number,
                               preclaim_only=True, code="mdt_receipt_unavailable",
                               outcome=AttemptOutcome.failed, cleanup_audio=True)
    if dispatch_sequence is not None and dispatch_sequence != job.active_attempt_number:
        return _released_job(db, job)
    if not _valid_binding(bundle) or not _valid_timing_seal(db, bundle):
        return _finish_failure(db, job_id=job_id, expected_attempt=job.active_attempt_number,
                               preclaim_only=True, code="mdt_receipt_unavailable",
                               outcome=AttemptOutcome.failed)
    if transcript_is_expired(bundle.root) or ingestion_retry_source_expired(job, now=utcnow()):
        return _finish_failure(db, job_id=job_id, expected_attempt=job.active_attempt_number,
                               preclaim_only=True, code="ingestion_source_expired",
                               outcome=AttemptOutcome.failed)
    if job.next_retry_at is not None and job.next_retry_at > utcnow():
        return _released_job(db, job)
    attempt_number = job.active_attempt_number
    expected_owner_id = job.owner_user_id
    expected_team_id = job.team_id
    expected_config_id = job.stt_config_id
    expected_provider_snapshot = _provider_snapshot(job)
    try:
        expected_binding = _binding_from_bundle(bundle)
    except AppError:
        return _finish_failure(db, job_id=job.id, expected_attempt=job.active_attempt_number,
                               preclaim_only=True, code="mdt_receipt_unavailable",
                               outcome=AttemptOutcome.failed)
    config_identity_row = _load_config_identity(
        db, config_id=expected_config_id, team_id=expected_team_id,
    )
    if config_identity_row is None:
        return _finish_failure(db, job_id=job.id, expected_attempt=job.active_attempt_number,
                               preclaim_only=True, code="mdt_worker_scope_changed",
                               outcome=AttemptOutcome.failed)
    _config, expected_credential_identity = config_identity_row
    db.rollback()

    try:
        preparation_job = db.get(TranscriptIngestionJob, job_id)
        if preparation_job is None:
            return None
        if (
            preparation_job.request_idempotency_key != expected_binding.request_idempotency_key
            or _provider_snapshot(preparation_job) != expected_provider_snapshot
        ):
            raise AppError(409, "mdt_worker_scope_changed", "Meeting audio scope changed; retry the audio part")
        # Resolve the frozen credential through the established Vault service
        # before reading audio. The secret itself remains only in process memory.
        bearer_token = resolve_stt_snapshot_bearer_token(
            db, team_id=preparation_job.team_id,
            stt_config_id=preparation_job.stt_config_id,
            provider_preset=preparation_job.stt_provider_preset,
            adapter_kind=preparation_job.stt_adapter_kind,
            base_url=preparation_job.stt_base_url,
            transcribe_path=preparation_job.stt_transcribe_path,
            file_field_name=preparation_job.stt_file_field_name,
            response_text_path=preparation_job.stt_response_text_path,
        )
        locked_preparation = _pre_read_scope_gate(
            db, binding=expected_binding,
            credential_identity=expected_credential_identity,
        )
        # Keep the validated source/job locks through the Vault read. The
        # immutable request binding is the only state used after releasing them.
        audio_bytes = _read_queued_source_audio(
            db, locked_preparation.job, legacy_audio_bytes=None,
        )
        _verify_receipt_audio(db, binding=expected_binding, audio_bytes=audio_bytes)
        source_filename = expected_binding.source_filename
        db.rollback()
        normalized_audio = normalize_audio_to_wav_16k_mono(
            audio_bytes=audio_bytes, source_filename=source_filename,
        )
        enforce_whole_file_duration_limit(audio_bytes=normalized_audio.data)
    except AppError as exc:
        safe_code = _safe_ingestion_diagnostic_error_code(exc.code)
        _log_ingestion_failure(job_id=job_id, stage="mdt_pre_dispatch", error_code=safe_code, action="failure_observed")
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=True, code=safe_code, outcome=AttemptOutcome.failed,
                               cleanup_audio=exc.code in {"mdt_receipt_audio_mismatch", "mdt_receipt_unavailable"},
                               orphan_secret_ref=expected_binding.source_audio_vault_ref)
    except Exception:
        _log_ingestion_failure(job_id=job_id, stage="mdt_pre_dispatch", error_code="ingestion_failed", action="failure_observed")
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=True, code="ingestion_failed", outcome=AttemptOutcome.unknown)

    try:
        claimed = _claim_mdt_job(
            db, job_id=job_id, expected_attempt=attempt_number,
            expected_owner_id=expected_owner_id, expected_team_id=expected_team_id,
            expected_config_id=expected_config_id,
            expected_provider_snapshot=expected_provider_snapshot,
            expected_binding=expected_binding,
            expected_credential_identity=expected_credential_identity,
        )
    except AppError as exc:
        safe_code = _safe_ingestion_diagnostic_error_code(exc.code)
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=True, code=safe_code, outcome=AttemptOutcome.failed)
    if claimed is None:
        return _finish_failure(
            db, job_id=job_id, expected_attempt=attempt_number,
            preclaim_only=True, code="mdt_receipt_unavailable", outcome=AttemptOutcome.failed,
        )
    if isinstance(claimed, TranscriptIngestionJob):
        return claimed
    claimed_binding = claimed
    try:
        provider_result = transcribe_with_stt_snapshot(
            db, **_provider_kwargs(expected_provider_snapshot),
            telehealth_timing=True,
            audio_bytes=normalized_audio.data, filename=expected_binding.source_filename,
            content_type=normalized_audio.content_type, _resolved_bearer_token=bearer_token,
        )
    except AppError as exc:
        safe_code = _safe_ingestion_diagnostic_error_code(exc.code)
        _log_ingestion_failure(job_id=job_id, stage="mdt_provider", error_code=safe_code, action="failure_observed")
        outcome = _retry_failure_outcome(exc)
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code=safe_code, outcome=outcome)
    except Exception:
        _log_ingestion_failure(job_id=job_id, stage="mdt_provider", error_code="ingestion_failed", action="failure_observed")
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code="ingestion_failed", outcome=AttemptOutcome.unknown)

    db.rollback()
    bundle = _locked_bundle(db, job_id=job_id)
    if (
        bundle is None or not _valid_binding(bundle) or not _valid_timing_seal(db, bundle)
        or _binding_from_bundle(bundle) != claimed_binding
    ):
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code="mdt_receipt_unavailable", outcome=AttemptOutcome.unknown)
    if bundle.job.status is not TranscriptIngestionJobStatus.processing:
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code="ingestion_attempt_conflict", outcome=AttemptOutcome.unknown)
    try:
        _result_row, replayed = persist_mdt_transcription_result(
            db, job_id=claimed_binding.job_id, receipt_id=claimed_binding.receipt_id,
            transcript_id=claimed_binding.transcript_id, meeting_id=claimed_binding.meeting_id,
            source_id=claimed_binding.source_id, capture_epoch=claimed_binding.capture_epoch,
            attempt_number=attempt_number, provider_result=provider_result,
        )
        if replayed:
            db.rollback()
            return _released_job(db, db.get(TranscriptIngestionJob, job_id))
        assert bundle.attempt is not None
        settle_provider_attempt_audio(
            db, attempt_id=bundle.attempt.id,
            measured_audio_seconds=bundle.attempt.measured_audio_seconds,
            outcome=AttemptOutcome.succeeded,
        )
        if claimed_binding.source_audio_vault_ref:
            queue_transcript_audio_cleanup(db, secret_refs=[claimed_binding.source_audio_vault_ref])
            bundle.job.source_audio_vault_ref = None
        bundle.job.source_audio_blob = None
        db.add(bundle.job)
        db.commit()
        db.refresh(bundle.job)
        return _released_job(db, bundle.job)
    except AppError as exc:
        db.rollback()
        safe_code = _safe_ingestion_diagnostic_error_code(exc.code)
        _log_ingestion_failure(job_id=job_id, stage="mdt_result", error_code=safe_code, action="failure_observed")
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code=safe_code, outcome=AttemptOutcome.unknown,
                               cleanup_audio=exc.code in {"mdt_receipt_audio_mismatch", "mdt_receipt_unavailable"})
    except Exception:
        db.rollback()
        _log_ingestion_failure(job_id=job_id, stage="mdt_result", error_code="ingestion_failed", action="failure_observed")
        return _finish_failure(db, job_id=job_id, expected_attempt=attempt_number,
                               preclaim_only=False, code="ingestion_failed", outcome=AttemptOutcome.unknown)
