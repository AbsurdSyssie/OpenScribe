"""Receipt-bound encrypted persistence for immutable MDT speech results."""
from __future__ import annotations

import json
import hmac
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    ProviderAttempt,
    QuotaResource,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobStatus,
    User,
    utcnow,
)
from app.models_mdt import MDTMeeting
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_deletion import MDTContributionErasedRange
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.models_team_transfer import ConsultationFormerTeam
from app.services.content_crypto import (
    decrypt_json_for_owner,
    decrypt_text_for_owner,
    encrypt_json_for_existing_owner,
    encrypt_text_for_existing_owner,
    is_encrypted_envelope,
    keyed_digest_for_existing_owner,
)
from app.services.mdt_rooms import _meeting_scope
from app.services.mdt_assignment_ranges import AssignmentRange, NoPatientSelected
from app.services.mdt_result_timing import map_provider_turns
from app.services.mdt_result_payloads import InvalidMdtResultPayload, decode_result_payload
from app.services.mdt_source_warnings import bump_mdt_patient_source_revisions
from app.services.stt import (
    MAX_DIARIZATION_SEGMENTS,
    MAX_DIARIZED_TURN_TEXT_CHARS,
    STT_TRANSCRIPTION_RESPONSE_MAX_BYTES,
    SttAdapterKind,
    SttProviderPreset,
    SttSpeakerTurn,
    SttTranscriptResult,
    normalize_speaker_id,
)
from app.services.transcripts import transcript_is_expired


_MAX_RESULT_BYTES = STT_TRANSCRIPTION_RESPONSE_MAX_BYTES
_DIGEST_PURPOSE = "mdt_transcription_result_v1"


def _owner_and_scope(
    db: Session,
    *,
    owner_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    lock: bool,
) -> tuple[User, Transcript, MDTMeeting]:
    owner_hint = db.get(User, owner_user_id)
    if owner_hint is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(
        db, owner=owner_hint, transcript_id=transcript_id, lock=lock,
    )
    if root.owner_user_id != owner_user_id or meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    return owner_hint, root, meeting


def _utf8_bytes(value: str) -> bytes:
    try:
        return value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result") from exc


def _normalized_result(
    provider_result: str | SttTranscriptResult,
    *,
    allow_typed_silence: bool,
    allow_diarization: bool = False,
) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(provider_result, SttTranscriptResult):
        canonical = provider_result.text
        provider_turns = provider_result.turns
    elif isinstance(provider_result, str):
        canonical = provider_result
        provider_turns = None
    else:
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    if not isinstance(canonical, str) or "\x00" in canonical:
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    canonical_bytes = _utf8_bytes(canonical)
    if len(canonical_bytes) > _MAX_RESULT_BYTES:
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    if not canonical:
        if isinstance(provider_result, SttTranscriptResult) and provider_result.turns is None and allow_typed_silence:
            return "", []
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    if not canonical.strip():
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")

    texts: list[str] = []
    usable = provider_turns is not None
    if usable and not isinstance(provider_turns, tuple):
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    if usable and len(provider_turns) > MAX_DIARIZATION_SEGMENTS:
        raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
    total_segment_bytes = 0
    projected_turn_bytes = 0
    if usable:
        for turn in provider_turns:
            if not isinstance(turn, SttSpeakerTurn) or not isinstance(turn.text, str):
                raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
            if not turn.text.strip() or len(turn.text) > MAX_DIARIZED_TURN_TEXT_CHARS or "\x00" in turn.text:
                raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
            segment_bytes = _utf8_bytes(turn.text)
            total_segment_bytes += len(segment_bytes)
            # Include separators and conservative JSON field overhead before
            # ever joining or serializing a large provider segment collection.
            projected_turn_bytes += len(segment_bytes) + 120
            if total_segment_bytes > _MAX_RESULT_BYTES or projected_turn_bytes > _MAX_RESULT_BYTES:
                raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
            texts.append(turn.text)
        if usable:
            reconstructed_bytes = total_segment_bytes + max(0, len(texts) - 1)
            if reconstructed_bytes > _MAX_RESULT_BYTES:
                raise AppError(502, "stt_response_invalid", "Transcription provider returned an invalid result")
            usable = " ".join(texts) == canonical
    if not usable:
        texts = [canonical]

    # Provider times are audio-relative and receipt timing spans originate in
    # the client clock domain. This milestone has no verified source-clock
    # mapping, so preserve only text and leave every turn unassigned.
    turns = []
    for index, value in enumerate(texts):
        source_turn = provider_turns[index] if usable and provider_turns is not None else None
        start_ms = source_turn.start_ms if source_turn is not None else None
        end_ms = source_turn.end_ms if source_turn is not None else None
        if (type(start_ms) is not int or type(end_ms) is not int
                or start_ms < 0 or end_ms <= start_ms):
            start_ms = end_ms = None
        speaker_id = source_turn.speaker_id if source_turn is not None else None
        if not allow_diarization or not _valid_speaker_id(speaker_id):
            speaker_id = None
        turns.append({
            "text": value, "speaker_id": speaker_id,
            "start_ms": start_ms, "end_ms": end_ms,
            "assignment_status": "needs_assignment",
        })
    return canonical, turns


def _valid_speaker_id(value: object) -> bool:
    return normalize_speaker_id(value) is not None


def _canonical_fingerprint_payload(text: str, turns: list[dict[str, Any]]) -> str:
    return json.dumps({"version": 1, "text": text, "turns": turns}, ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True)


def _legacy_result_fingerprint(db: Session, *, owner_id: UUID,
                               existing: MDTTranscriptionResult,
                               text: str, turns: list[dict[str, Any]]) -> str | None:
    """Recognize pre-M3H immutable results whose provider times were discarded."""
    if not is_encrypted_envelope(existing.turns_encrypted):
        return None
    payload = decrypt_json_for_owner(
        db, owner_user_id=owner_id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=existing.id,
        stored_value=existing.turns_encrypted,
    )
    if (not isinstance(payload, dict) or payload.get("version") != 1
            or "provisional_ranges" in payload or not isinstance(payload.get("turns"), list)):
        return None
    legacy_turns = [{
        "text": turn["text"], "speaker_id": None, "start_ms": None,
        "end_ms": None, "assignment_status": "needs_assignment",
    } for turn in turns]
    if payload["turns"] != legacy_turns:
        return None
    return keyed_digest_for_existing_owner(
        db, owner_user_id=owner_id, purpose=_DIGEST_PURPOSE,
        value=_canonical_fingerprint_payload(text, legacy_turns),
    )


def _pre_diarization_result_fingerprint(
    db: Session, *, owner_id: UUID, text: str, turns: list[dict[str, Any]],
) -> str:
    """Fingerprint the exact prior projection, which discarded speaker IDs.

    This supports idempotent replay of an already-published, opted-in receipt
    created before MDT started retaining labels. It does not alter that row.
    """
    projection = [{**turn, "speaker_id": None} for turn in turns]
    return keyed_digest_for_existing_owner(
        db, owner_user_id=owner_id, purpose=_DIGEST_PURPOSE,
        value=_canonical_fingerprint_payload(text, projection),
    )


def _provisional_ranges_json(ranges: tuple[AssignmentRange, ...]) -> dict[str, object]:
    encoded = []
    for row in ranges:
        if row.label is None:
            label: dict[str, str] = {"kind": "needs_assignment"}
        elif row.label == NoPatientSelected.value:
            label = {"kind": "no_patient_selected"}
        else:
            label = {"kind": "patient", "patient_id": str(row.label)}
        encoded.append({"start": row.start, "end": row.end, **label})
    return {"version": 1, "ranges": encoded}


def _selection_snapshot(
    db: Session, *, meeting_id: UUID, selection_revision: int | None,
) -> tuple[tuple[tuple[Any, int, UUID | None], ...], bool]:
    timeline = db.scalar(select(MDTSelectionTimeline).where(
        MDTSelectionTimeline.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if type(selection_revision) is not int or selection_revision < 0:
        return (), False
    if selection_revision == 0:
        return (), True
    if timeline is None or timeline.last_event_order < selection_revision or timeline.revision < selection_revision:
        return (), False
    rows = list(db.execute(select(
        MDTPatientSwitchEvent.selected_at, MDTPatientSwitchEvent.event_order,
        MDTPatientSwitchEvent.selected_patient_id, MDTPatientSwitchEvent.undone_at,
    ).where(
        MDTPatientSwitchEvent.meeting_id == meeting_id,
        MDTPatientSwitchEvent.event_order <= selection_revision,
    ).order_by(MDTPatientSwitchEvent.event_order, MDTPatientSwitchEvent.id)))
    valid = len(rows) == selection_revision and all(
        row.event_order == index for index, row in enumerate(rows, start=1)
    )
    effective: list[tuple[Any, int, UUID | None]] = []
    selected: UUID | None = None
    for row in rows:
        # Undo corrects the historical boundary while retaining the immutable
        # original event. Keep its timestamp/order but restore the prior state;
        # this also fixes results published after a late transcription.
        if row.undone_at is None:
            selected = row.selected_patient_id
        effective.append((row.selected_at, row.event_order,
                          selected if row.undone_at is not None else row.selected_patient_id))
    return tuple(effective), valid


def persist_mdt_transcription_result(
    db: Session,
    *,
    job_id: UUID,
    receipt_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    source_id: UUID,
    capture_epoch: int,
    attempt_number: int,
    provider_result: str | SttTranscriptResult,
    now: datetime | None = None,
) -> tuple[MDTTranscriptionResult, bool]:
    """Persist a result for exactly one accepted receipt, without committing.

    The caller owns the surrounding transaction and must settle provider usage,
    update dispatch/job state, and queue external audio cleanup in that same
    transaction. No ordinary transcript draft/version is read or changed.
    Returns ``(result_row, replayed)``; identical worker replay is idempotent.
    """
    if type(capture_epoch) is not int or capture_epoch < 1 or type(attempt_number) is not int or attempt_number < 1:
        raise AppError(409, "mdt_result_binding_invalid", "Transcription result binding is invalid")
    job_hint = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ).execution_options(populate_existing=True))
    if job_hint is None:
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    owner, root, meeting = _owner_and_scope(
        db, owner_user_id=job_hint.owner_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=True,
    )
    if transcript_is_expired(root):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")

    # Keep publication locks aligned with capture/deletion: owner/root/meeting,
    # then source, receipt, job, and provider attempt.
    source = db.scalar(select(MDTSource).where(
        MDTSource.id == source_id, MDTSource.meeting_id == meeting_id,
    ).with_for_update().execution_options(populate_existing=True))
    if source is None or source.meeting_id != meeting.id:
        raise AppError(409, "mdt_result_binding_invalid", "Transcription result binding is invalid")

    receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.id == receipt_id,
    ).with_for_update().execution_options(populate_existing=True))
    if (
        receipt is None or receipt.meeting_id != meeting.id or receipt.source_id != source.id
        or receipt.capture_epoch != capture_epoch
    ):
        raise AppError(409, "mdt_result_binding_invalid", "Transcription result binding is invalid")

    job = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
    ).with_for_update().execution_options(populate_existing=True))
    if job is None or (
        job.transcript_id != transcript_id or job.owner_user_id != owner.id
        or job.team_id != root.team_id or job.active_attempt_number != attempt_number
        or job.job_kind.value != "audio_file"
    ):
        raise AppError(409, "mdt_result_binding_invalid", "Transcription result binding is invalid")
    if (
        receipt.source_id != source.id or receipt.ingestion_job_id != job.id
        or job.request_idempotency_key != f"mdt:{receipt.id.hex}"
        or job.source_audio_size_bytes != receipt.source_audio_size_bytes
        or job.source_audio_duration_seconds != receipt.source_audio_duration_seconds
    ):
        raise AppError(409, "mdt_result_binding_invalid", "Transcription result binding is invalid")

    # Publication and replay are fenced by the durable receipt-level erasure
    # marker. Check only after taking the same source→receipt locks as deletion
    # so a late provider response cannot recreate erased contribution content.
    from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
    if receipt_has_contribution_erasure(db, receipt.id):
        raise AppError(409, "mdt_receipt_unavailable", "Accepted audio processing is unavailable")

    from app.services.mdt_ingestion import (
        _is_verified_timing_evidence_shape, _verify_timing_evidence_fingerprint,
    )
    timing_evidence = receipt.timing_evidence_json
    seal_valid = _verify_timing_evidence_fingerprint(
        db, owner_user_id=owner.id, receipt=receipt,
    )
    legacy_unverified = (
        receipt.timing_evidence_fingerprint is None
        and timing_evidence in (
            {"version": 1, "status": "unverified_internal"},
            {"version": 1, "status": "unverified_legacy"},
        )
    )
    if (not seal_valid and not legacy_unverified) or (
        isinstance(timing_evidence, dict)
        and timing_evidence.get("status") == "server_verified"
        and not _is_verified_timing_evidence_shape(timing_evidence)
    ):
        raise AppError(409, "mdt_receipt_timing_integrity", "Accepted timing evidence failed verification")

    canonical_text, turns = _normalized_result(
        provider_result,
        allow_typed_silence=(
            job.stt_provider_preset == SttProviderPreset.deepgram.value
            and job.stt_adapter_kind == SttAdapterKind.generic_rest.value
        ),
        allow_diarization=job.stt_diarisation_enabled is True,
    )
    fingerprint = keyed_digest_for_existing_owner(
        db, owner_user_id=owner.id, purpose=_DIGEST_PURPOSE,
        value=_canonical_fingerprint_payload(canonical_text, turns),
    )

    attempt = db.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
        ProviderAttempt.correlation_id == job.id,
        ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
        ProviderAttempt.attempt_number == attempt_number,
    ).with_for_update().execution_options(populate_existing=True))
    if (
        attempt is None or attempt.owner_user_id != owner.id
        or attempt.transcript_id != root.id or attempt.resource is not QuotaResource.audio_seconds
        or attempt.team_id != job.team_id
        or not job.stt_adapter_kind or not job.stt_model_name
        or attempt.provider_adapter != job.stt_adapter_kind
        or attempt.provider_model != job.stt_model_name
    ):
        raise AppError(409, "mdt_result_attempt_invalid", "Transcription attempt is unavailable")

    existing = db.scalar(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.receipt_id == receipt.id,
    ).with_for_update().execution_options(populate_existing=True))
    if existing is not None:
        stored_fingerprint = existing.content_fingerprint
        content_matches = (
            isinstance(stored_fingerprint, str) and len(stored_fingerprint) == 64
            and all(char in "0123456789abcdef" for char in stored_fingerprint)
            and hmac.compare_digest(stored_fingerprint.encode("ascii"), fingerprint.encode("ascii"))
        )
        if not content_matches:
            legacy_fingerprint = _legacy_result_fingerprint(
                db, owner_id=owner.id, existing=existing,
                text=canonical_text, turns=turns,
            )
            content_matches = bool(
                legacy_fingerprint is not None
                and isinstance(stored_fingerprint, str) and len(stored_fingerprint) == 64
                and all(char in "0123456789abcdef" for char in stored_fingerprint)
                and hmac.compare_digest(stored_fingerprint.encode("ascii"), legacy_fingerprint.encode("ascii"))
            )
        if not content_matches and job.stt_diarisation_enabled is True:
            previous_projection_fingerprint = _pre_diarization_result_fingerprint(
                db, owner_id=owner.id, text=canonical_text, turns=turns,
            )
            content_matches = bool(
                isinstance(stored_fingerprint, str) and len(stored_fingerprint) == 64
                and all(char in "0123456789abcdef" for char in stored_fingerprint)
                and hmac.compare_digest(
                    stored_fingerprint.encode("ascii"), previous_projection_fingerprint.encode("ascii"),
                )
            )
        if (
            existing.transcript_id != root.id or existing.meeting_id != meeting.id
            or existing.source_id != source.id or existing.ingestion_job_id != job.id
            or existing.capture_epoch != receipt.capture_epoch or existing.sequence_no != receipt.sequence_no
            or not content_matches
            or job.status is not TranscriptIngestionJobStatus.completed
            or attempt.status is not AttemptStatus.settled or attempt.outcome is not AttemptOutcome.succeeded
        ):
            raise AppError(409, "mdt_result_conflict", "Transcription result conflicts with its accepted receipt")
        return existing, True

    if (
        job.status is not TranscriptIngestionJobStatus.processing
        or attempt.status is not AttemptStatus.submitted
        or job.completed_at is not None
    ):
        raise AppError(409, "mdt_result_state_invalid", "Transcription result is not ready to publish")

    result_id = uuid4()
    selection_revision = (
        timing_evidence.get("selection_revision")
        if isinstance(timing_evidence, dict) else None
    )
    selection_events, timeline_valid = _selection_snapshot(
        db, meeting_id=meeting.id, selection_revision=selection_revision,
    )
    turns, provisional_ranges = map_provider_turns(
        source_id=source.id, capture_epoch=receipt.capture_epoch,
        sample_count=receipt.sample_count,
        timing_spans=receipt.timing_spans_json,
        timing_evidence=timing_evidence,
        turns=turns, timeline_events=selection_events,
        timeline_valid=timeline_valid, now=now or utcnow(),
    )
    row = MDTTranscriptionResult(
        id=result_id,
        transcript_id=root.id,
        meeting_id=meeting.id,
        source_id=source.id,
        receipt_id=receipt.id,
        ingestion_job_id=job.id,
        capture_epoch=receipt.capture_epoch,
        sequence_no=receipt.sequence_no,
        transcript_text_encrypted=encrypt_text_for_existing_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="transcript_text_encrypted", record_id=result_id, plaintext=canonical_text,
        ),
        turns_encrypted=encrypt_json_for_existing_owner(
            db, owner_user_id=owner.id, table="mdt_transcription_results",
            field="turns_encrypted", record_id=result_id,
            plaintext={"version": 1, "turns": turns,
                       "provisional_ranges": _provisional_ranges_json(provisional_ranges)},
        ),
        content_fingerprint=fingerprint,
        created_at=now or utcnow(),
    )
    db.add(row)
    assigned_patients = {
        part.label for part in provisional_ranges
        if isinstance(part.label, UUID) and canonical_text[part.start:part.end].strip()
    }
    if assigned_patients:
        bump_mdt_patient_source_revisions(db, meeting_id=meeting.id, patient_ids=assigned_patients)
    from app.services.mdt_generation_automation import reconsider_mdt_generation_intents_after_retry
    reconsider_mdt_generation_intents_after_retry(db, receipt=receipt, now=now or utcnow())
    job.status = TranscriptIngestionJobStatus.completed
    job.completed_at = now or utcnow()
    job.error_code = None
    job.error_message = None
    db.add(job)
    db.flush()
    return row, False


def _readable_result_binding(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    result_id: UUID,
) -> tuple[User, Transcript, MDTMeeting, MDTTranscriptionResult, MDTSource, MDTAudioReceipt,
           TranscriptIngestionJob, ProviderAttempt]:
    """Validate one owner-readable result before decrypting any clinical text.

    Mutation callers hold their canonical source/receipt/job/result locks.
    This helper owns no commit and grants no access beyond the normal reader.
    """
    owner, root, meeting = _owner_and_scope(
        db, owner_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, lock=True,
    )
    if transcript_is_expired(root):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    records = db.execute(
        select(MDTTranscriptionResult, MDTSource, MDTAudioReceipt, TranscriptIngestionJob, ProviderAttempt)
        .join(MDTSource, and_(
            MDTSource.id == MDTTranscriptionResult.source_id,
            MDTSource.meeting_id == MDTTranscriptionResult.meeting_id,
        ))
        .join(MDTAudioReceipt, MDTAudioReceipt.id == MDTTranscriptionResult.receipt_id)
        .join(TranscriptIngestionJob, TranscriptIngestionJob.id == MDTTranscriptionResult.ingestion_job_id)
        .join(ProviderAttempt, and_(
            ProviderAttempt.transcript_ingestion_job_id == TranscriptIngestionJob.id,
            ProviderAttempt.correlation_id == TranscriptIngestionJob.id,
            ProviderAttempt.attempt_kind == AttemptKind.stt_conversation,
            ProviderAttempt.attempt_number == TranscriptIngestionJob.active_attempt_number,
        ))
        .where(
            MDTTranscriptionResult.id == result_id,
            MDTTranscriptionResult.transcript_id == root.id,
            MDTTranscriptionResult.meeting_id == meeting.id,
        )
    ).first()
    if records is None:
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    row, source, receipt, job, attempt = records
    if (
        row.source_id != source.id or row.meeting_id != source.meeting_id
        or receipt.id != row.receipt_id or receipt.meeting_id != meeting.id
        or receipt.source_id != source.id or receipt.capture_epoch != row.capture_epoch
        or receipt.sequence_no != row.sequence_no or receipt.ingestion_job_id != job.id
        or job.transcript_id != root.id or job.owner_user_id != owner.id
        or job.job_kind.value != "audio_file"
        or (
            job.team_id != root.team_id
            and db.get(ConsultationFormerTeam, (root.id, job.team_id)) is None
        )
        or job.request_idempotency_key != f"mdt:{receipt.id.hex}"
        or job.status is not TranscriptIngestionJobStatus.completed
        or job.source_audio_size_bytes != receipt.source_audio_size_bytes
        or job.source_audio_duration_seconds != receipt.source_audio_duration_seconds
        or attempt.owner_user_id != owner.id or attempt.team_id != job.team_id
        or attempt.transcript_id != root.id or attempt.resource is not QuotaResource.audio_seconds
        or attempt.attempt_number != job.active_attempt_number
        or attempt.status is not AttemptStatus.settled or attempt.outcome is not AttemptOutcome.succeeded
        or attempt.provider_adapter != job.stt_adapter_kind or attempt.provider_model != job.stt_model_name
    ):
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    if not is_encrypted_envelope(row.transcript_text_encrypted) or not is_encrypted_envelope(row.turns_encrypted):
        raise AppError(500, "mdt_content_encryption_invalid", "Encrypted MDT content is unavailable")
    return owner, root, meeting, row, source, receipt, job, attempt


def read_mdt_transcription_result(
    db: Session,
    *,
    actor_user_id: UUID,
    transcript_id: UUID,
    meeting_id: UUID,
    result_id: UUID,
    include_assignment_seed: bool = False,
) -> dict[str, Any]:
    """Read one result only for its active owner and before root expiry."""
    owner, root, meeting, row, source, receipt, job, attempt = _readable_result_binding(
        db, actor_user_id=actor_user_id, transcript_id=transcript_id,
        meeting_id=meeting_id, result_id=result_id,
    )
    text_value = decrypt_text_for_owner(
        db, owner_user_id=actor_user_id, table="mdt_transcription_results",
        field="transcript_text_encrypted", record_id=row.id,
        stored_value=row.transcript_text_encrypted,
    )
    turn_value = decrypt_json_for_owner(
        db, owner_user_id=actor_user_id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=row.id, stored_value=row.turns_encrypted,
    )
    erased_rows = db.scalars(select(MDTContributionErasedRange).where(
        MDTContributionErasedRange.result_id == row.id,
    ).order_by(
        MDTContributionErasedRange.start_offset,
        MDTContributionErasedRange.end_offset,
        MDTContributionErasedRange.id,
    ).execution_options(populate_existing=True)).all()
    if any(
        erased.transcript_id != root.id or erased.meeting_id != meeting.id
        or erased.source_id != source.id
        for erased in erased_rows
    ):
        raise AppError(500, "mdt_result_invalid", "Encrypted MDT result is invalid")
    try:
        decoded = decode_result_payload(
            text_value, turn_value,
            tuple((item.start_offset, item.end_offset) for item in erased_rows),
        )
    except (InvalidMdtResultPayload, TypeError, ValueError) as exc:
        raise AppError(500, "mdt_result_invalid", "Encrypted MDT result is invalid") from exc
    stored_turns = decoded.turns
    # Keep the established read shape stable. Verified internal timing and
    # provisional labels feed the assignment partition, not a new turn API.
    diarization_enabled = job.stt_diarisation_enabled is True
    public_turns = [{
        "text": turn["text"],
        "speaker_id": turn.get("speaker_id") if diarization_enabled and _valid_speaker_id(turn.get("speaker_id")) else None,
        "start_ms": None,
        "end_ms": None, "assignment_status": "needs_assignment",
    } for turn in stored_turns]
    result = {
        "id": row.id,
        "receipt_id": row.receipt_id,
        "meeting_id": row.meeting_id,
        "source_id": row.source_id,
        "capture_epoch": row.capture_epoch,
        "sequence_no": row.sequence_no,
        "turn_spans": decoded.turn_spans,
        "original_length": decoded.original_length,
        "erased_ranges": decoded.erased_ranges,
        "speaker_scope": ({
            "kind": "receipt", "source_id": source.id, "receipt_id": receipt.id,
            "capture_epoch": receipt.capture_epoch,
        } if diarization_enabled else None),
        "text": text_value,
        "turns": public_turns,
        "created_at": row.created_at,
    }
    if include_assignment_seed:
        result["assignment_seed"] = decoded.provisional_ranges
    return result
