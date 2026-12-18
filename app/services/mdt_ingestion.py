"""Durable MDT audio receipts and quota-accounted STT job staging.

This queue boundary records each independent source part immediately. The
ordinary ingestion worker explicitly holds these jobs until its dedicated MDT
result publisher is available; it must never append them to a flat root draft.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import wave
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Sequence
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    Team,
    TeamSttConfig,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobKind,
    TranscriptIngestionJobStatus,
    User,
)
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt import MDTMeeting
from app.models_mdt_control import MDTControlState
from app.models_mdt_timeline import MDTSelectionTimeline
from app.services.content_crypto import keyed_digest_for_existing_owner, keyed_digest_for_owner
from app.services.mdt_access import AuthorizedGuest
from app.services.mdt_capture import (
    MDT_MAX_PART_SAMPLES,
    MDT_PCM_SAMPLE_RATE,
    MDTCaptureChunk,
    assert_mdt_source_capture_allowed,
    validate_mdt_capture_chunk,
)
from app.services.mdt_capture_anchors import load_mdt_clock_anchors
from app.services.mdt_source_connections import assert_mdt_source_connection
from app.services.mdt_capture_windows import bind_accepted_receipt, window_for_generation
from app.services.mdt_capture_clock import MDTClockAnchor, MDTUTCEnvelope, verify_mdt_turn_clock
from app.services.telehealth_audio import MAX_SPANS_PER_PART, TelehealthSourceSpan
from app.services.stt import (
    ensure_stt_config_credential_ready,
    resolve_selected_team_stt,
    stt_config_supports_diarization,
)
from app.services.task_outbox import try_publish_task_dispatch_safely
from app.services.transcript_first_content import mark_first_content_saved
from app.services.transcripts import (
    INGESTION_SOURCE_AUDIO_MAX_AGE,
    _queue_ingestion_attempt_and_dispatch,
    queue_orphan_transcript_audio_after_rollback,
)
from app.services.vault import write_transcript_ingestion_source_audio


def _now(value: datetime | None = None) -> datetime:
    result = value or datetime.now(timezone.utc)
    if result.tzinfo is None:
        raise ValueError("MDT ingestion timestamps must be timezone-aware")
    return result.astimezone(timezone.utc)


def _lock_team_for_mdt_intake(db: Session, *, team_id: UUID) -> None:
    """Acquire Team before insertion without waiting across transfer locks."""
    try:
        team = db.scalar(
            select(Team).where(Team.id == team_id).with_for_update(
                read=True, key_share=True, nowait=True,
            )
        )
    except DBAPIError as exc:
        original = exc.orig
        sqlstate = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
        if sqlstate == "55P03":
            raise AppError(
                409, "mdt_intake_retry", "Meeting ownership is changing; retry this audio part",
            ) from exc
        raise
    if team is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")


def _canonical_wav(pcm16_bytes: bytes) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(MDT_PCM_SAMPLE_RATE)
        wav_file.writeframes(pcm16_bytes)
    return output.getvalue()


def _request_fingerprint(
    db: Session, *, owner_user_id: UUID, source_id: UUID, capture_epoch: int,
    sequence_no: int, first_sample_offset: int, pcm16_bytes: bytes,
    timeline_sample_rate: int, spans: Sequence[object], existing_owner: bool = False,
) -> str:
    material = {
        "source_id": str(source_id),
        "capture_epoch": capture_epoch,
        "sequence_no": sequence_no,
        "first_sample_offset": first_sample_offset,
        "sample_count": len(pcm16_bytes) // 2,
        "timeline_sample_rate": timeline_sample_rate,
        "spans": [asdict(span) for span in spans],
        "audio_sha256": hashlib.sha256(pcm16_bytes).hexdigest(),
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = keyed_digest_for_existing_owner if existing_owner else keyed_digest_for_owner
    return digest(
        db, owner_user_id=owner_user_id,
        purpose="mdt_audio_receipt_request", value=canonical,
    )


def _gap_json(chunk: MDTCaptureChunk) -> dict[str, int | None] | None:
    if chunk.gap is None:
        return None
    return asdict(chunk.gap)


def _span_json(chunk: MDTCaptureChunk) -> list[dict[str, int]]:
    return [asdict(span) for span in chunk.spans]


def _coverage_timing_hints(
    db: Session, *, owner_user_id: UUID, transcript_id: UUID, meeting_id: UUID,
    source_id: UUID, capture_epoch: int, chunk: MDTCaptureChunk,
    anchors: tuple[MDTClockAnchor, ...], intake_at: datetime,
    predecessor: MDTAudioReceipt | None,
) -> tuple[datetime, datetime, datetime | None]:
    """Recompute conservative one-sample UTC bounds for indexed selection only."""
    from app.services.mdt_coverage_evidence import recompute_capture_boundary_envelope

    recording_end_frame = max(span.timeline_end_frame for span in chunk.spans)
    first_span, last_span = chunk.spans[0], chunk.spans[-1]
    first = recompute_capture_boundary_envelope(
        source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
        frame=first_span.timeline_start_frame, recording_end_frame=recording_end_frame,
        intake_at=intake_at,
    )
    last_frame = last_span.timeline_end_frame - 1
    last = recompute_capture_boundary_envelope(
        source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
        frame=last_frame, recording_end_frame=recording_end_frame,
        intake_at=intake_at,
    )
    predecessor_latest = None
    if (predecessor is not None and predecessor.source_id == source_id
            and predecessor.meeting_id == meeting_id and predecessor.capture_epoch == capture_epoch
            and predecessor.capture_window_id is not None
            and _is_verified_timing_evidence_shape(predecessor.timing_evidence_json)
            and _verify_timing_evidence_fingerprint(db, owner_user_id=owner_user_id,
                                                  receipt=predecessor)):
        # Timing hints are selectors only. Bind actual persisted span positions
        # to their sealed counterparts before using even one predecessor sample.
        # Imports stay local: the pure verifier uses this module's shape check.
        from app.models_mdt_coverage import MDTCaptureWindow
        from app.services.mdt_coverage_evidence import (
            CaptureWindowEvidence, ReceiptSpan, ReceiptTiming, _boundary, _verified_receipt,
        )
        window = db.scalar(select(MDTCaptureWindow).where(
            MDTCaptureWindow.id == predecessor.capture_window_id,
            MDTCaptureWindow.transcript_id == transcript_id,
            MDTCaptureWindow.meeting_id == meeting_id,
            MDTCaptureWindow.source_id == source_id,
            MDTCaptureWindow.capture_epoch == capture_epoch,
        ).execution_options(populate_existing=True))
        if window is not None:
            try:
                spans = tuple(ReceiptSpan(
                    file_start_sample=span["file_start_sample"],
                    file_end_sample=span["file_end_sample"],
                    frame_start=span["timeline_start_frame"],
                    frame_end=span["timeline_end_frame"],
                ) for span in predecessor.timing_spans_json)
                timing = ReceiptTiming(
                    receipt_id=predecessor.id, transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
                    generation_id=window.id, capture_window_id=window.id,
                    sequence_no=predecessor.sequence_no,
                    first_sample_offset=predecessor.first_sample_offset,
                    sample_count=predecessor.sample_count, spans=spans,
                    timing_evidence=predecessor.timing_evidence_json, timing_seal_valid=True,
                )
                scope = CaptureWindowEvidence(
                    window_id=window.id, transcript_id=window.transcript_id,
                    meeting_id=window.meeting_id, source_id=window.source_id,
                    capture_epoch=window.capture_epoch, authorized_at=window.authorized_at,
                )
                last_index = len(spans) - 1
                verified = (_verified_receipt(timing, scope,
                    selected_span_indices=frozenset({last_index})) if spans else None)
                if verified is not None:
                    predecessor_latest = _boundary(verified, last_index, first=False)
            except (KeyError, TypeError, ValueError, IndexError, AppError):
                # Unverifiable historical input does not block new acceptance;
                # its absent hint leaves recording coverage explicitly unknown.
                predecessor_latest = None
    return first.earliest, last.latest, predecessor_latest


def _iso_utc(value: datetime) -> str:
    return _now(value).isoformat().replace("+00:00", "Z")


def _verified_timing_evidence(
    *, source_id: UUID, capture_epoch: int, chunk: MDTCaptureChunk,
    anchors: tuple[MDTClockAnchor, ...], recording_started_at: datetime | None,
    source_updated_at: datetime, intake_at: datetime, selection_revision: int,
    source_generation_id: UUID | None = None, source_activated_at: datetime | None = None,
    source_frame_floor: int = 0,
) -> dict[str, object]:
    if recording_started_at is None or len(anchors) < 2:
        raise AppError(409, "mdt_capture_clock_unverified", "Capture timing has not been verified")
    latest_frame = max(span.timeline_end_frame for span in chunk.spans)
    span_bounds: list[dict[str, int | str]] = []
    possible_envelopes: list[dict[str, str]] = []
    for span in chunk.spans:
        if span.timeline_start_frame < source_frame_floor:
            raise AppError(409, "mdt_clock_frame_conflict", "Capture frames precede the current microphone connection")
        envelope: MDTUTCEnvelope = verify_mdt_turn_clock(
            source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
            turn_start_frame=span.timeline_start_frame,
            turn_end_frame=span.timeline_end_frame,
            recording_start_frame=source_frame_floor, recording_end_frame=latest_frame,
            intake_at=intake_at, now=intake_at,
        )
        if envelope.earliest <= recording_started_at:
            raise AppError(409, "mdt_capture_before_recording", "Capture frames fall before this recording epoch")
        if envelope.earliest <= source_updated_at:
            raise AppError(409, "mdt_capture_before_source_ready", "Capture frames cross a source mute boundary")
        if source_activated_at is not None and envelope.earliest <= source_activated_at:
            raise AppError(409, "mdt_capture_before_source_ready", "Capture frames precede the current microphone connection")
        span_bounds.append({
            "file_start_sample": span.file_start_sample,
            "file_end_sample": span.file_end_sample,
            "frame_start": span.timeline_start_frame,
            "frame_end": span.timeline_end_frame,
            "utc_earliest": _iso_utc(envelope.earliest),
            "utc_latest": _iso_utc(envelope.latest),
        })
        possible_envelopes.append({
            "utc_earliest": _iso_utc(envelope.earliest),
            "utc_latest": _iso_utc(envelope.latest),
        })
    return {
        "version": 1,
        "status": "server_verified",
        "recording_started_at": _iso_utc(recording_started_at),
        "source_mute_boundary": _iso_utc(source_updated_at),
        "intake_at": _iso_utc(intake_at),
        "selection_revision": selection_revision,
        **({"source_generation_id": str(source_generation_id), "source_activated_at": _iso_utc(source_activated_at)}
           if source_generation_id is not None and source_activated_at is not None else {}),
        "calibration_anchors": [
            {
                "challenge_id": str(anchor.challenge_id),
                "frame": anchor.frame,
                "issued_at": _iso_utc(anchor.issued_at),
                "acknowledged_at": _iso_utc(anchor.acknowledged_at),
            }
            for anchor in anchors
        ],
        # Keep each span separate: gaps carry no inferred coverage.
        "span_bounds": span_bounds,
        "possible_utc_envelopes": possible_envelopes,
    }


def _unverified_timing_evidence() -> dict[str, object]:
    return {"version": 1, "status": "unverified_internal"}


def _timing_evidence_fingerprint(
    db: Session, *, owner_user_id: UUID, receipt_id: UUID, ingestion_job_id: UUID,
    request_fingerprint: str, evidence: dict[str, object],
    existing_owner: bool = False,
) -> str:
    canonical = json.dumps({
        "receipt_id": str(receipt_id), "ingestion_job_id": str(ingestion_job_id),
        "request_fingerprint": request_fingerprint, "evidence": evidence,
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = keyed_digest_for_existing_owner if existing_owner else keyed_digest_for_owner
    return digest(
        db, owner_user_id=owner_user_id,
        purpose="mdt_receipt_timing_evidence", value=canonical,
    )


def _verify_timing_evidence_fingerprint(
    db: Session, *, owner_user_id: UUID, receipt: MDTAudioReceipt,
) -> bool:
    seal = receipt.timing_evidence_fingerprint
    if not isinstance(seal, str) or len(seal) != 64 or any(ch not in "0123456789abcdef" for ch in seal):
        return False
    expected = _timing_evidence_fingerprint(
        db, owner_user_id=owner_user_id, receipt_id=receipt.id,
        ingestion_job_id=receipt.ingestion_job_id,
        request_fingerprint=receipt.request_fingerprint,
        evidence=receipt.timing_evidence_json, existing_owner=True,
    )
    return hmac.compare_digest(seal.encode("ascii"), expected.encode("ascii"))


def _is_verified_timing_evidence_shape(evidence: object) -> bool:
    if not isinstance(evidence, dict) or type(evidence.get("version")) is not int or evidence.get("version") != 1:
        return False
    if evidence.get("status") != "server_verified":
        return False
    anchors = evidence.get("calibration_anchors")
    spans = evidence.get("span_bounds")
    possible = evidence.get("possible_utc_envelopes")
    if (
        not isinstance(anchors, list) or not 2 <= len(anchors) <= 16
        or not isinstance(spans, list) or not 1 <= len(spans) <= MAX_SPANS_PER_PART
        or not isinstance(possible, list) or len(possible) != len(spans)
        or not all(isinstance(evidence.get(key), str) for key in (
            "recording_started_at", "source_mute_boundary", "intake_at",
        ))
    ):
        return False
    required_anchor = {"challenge_id", "frame", "issued_at", "acknowledged_at"}
    required_span = {
        "file_start_sample", "file_end_sample", "frame_start", "frame_end",
        "utc_earliest", "utc_latest",
    }
    for anchor in anchors:
        if (
            not isinstance(anchor, dict) or set(anchor) != required_anchor
            or not isinstance(anchor.get("challenge_id"), str)
            or type(anchor.get("frame")) is not int or anchor["frame"] < 0
            or not isinstance(anchor.get("issued_at"), str)
            or not isinstance(anchor.get("acknowledged_at"), str)
        ):
            return False
    for span, envelope in zip(spans, possible):
        if (
            not isinstance(span, dict) or set(span) != required_span
            or any(type(span.get(key)) is not int or span[key] < 0 for key in (
                "file_start_sample", "file_end_sample", "frame_start", "frame_end",
            ))
            or span["file_end_sample"] <= span["file_start_sample"]
            or span["frame_end"] <= span["frame_start"]
            or not isinstance(envelope, dict)
            or set(envelope) != {"utc_earliest", "utc_latest"}
            or envelope != {"utc_earliest": span["utc_earliest"], "utc_latest": span["utc_latest"]}
        ):
            return False
    return True


def _previous_receipts(db: Session, *, source_id: UUID, capture_epoch: int) -> tuple[
    MDTAudioReceipt | None, MDTAudioReceipt | None,
]:
    previous_in_epoch = db.scalar(
        select(MDTAudioReceipt)
        .where(MDTAudioReceipt.source_id == source_id,
               MDTAudioReceipt.capture_epoch == capture_epoch)
        .order_by(MDTAudioReceipt.sequence_no.desc())
        .limit(1)
        .with_for_update()
    )
    latest_any_epoch = db.scalar(
        select(MDTAudioReceipt)
        .where(MDTAudioReceipt.source_id == source_id)
        .order_by(MDTAudioReceipt.capture_epoch.desc(), MDTAudioReceipt.sequence_no.desc())
        .limit(1)
        .with_for_update()
    )
    return previous_in_epoch, latest_any_epoch


def _selection_snapshot(
    db: Session, *, source_id: UUID, capture_epoch: int, team_id: UUID,
) -> tuple[TeamSttConfig, dict[str, object]]:
    """Freeze selection on the first accepted source part in a capture epoch."""
    source = db.get(MDTSource, source_id)
    if source is None:
        raise AppError(409, "mdt_source_unavailable", "Capture source is unavailable")
    wants_diarization = source.diarization_enabled
    first_receipt = db.scalar(
        select(MDTAudioReceipt)
        .where(MDTAudioReceipt.source_id == source_id,
               MDTAudioReceipt.capture_epoch == capture_epoch)
        .order_by(MDTAudioReceipt.sequence_no.asc())
        .limit(1)
    )
    if first_receipt is not None:
        first_job = db.get(TranscriptIngestionJob, first_receipt.ingestion_job_id) if first_receipt.ingestion_job_id else None
        if first_job is None or first_job.stt_config_id is None:
            raise AppError(409, "mdt_stt_snapshot_unavailable", "Capture source STT selection is unavailable")
        config = db.get(TeamSttConfig, first_job.stt_config_id)
        if config is None or config.team_id != team_id:
            raise AppError(409, "mdt_stt_snapshot_unavailable", "Capture source STT selection is unavailable")
        ensure_stt_config_credential_ready(team_id=team_id, config=config)
        if bool(first_job.stt_diarisation_enabled) != wants_diarization:
            raise AppError(409, "mdt_diarization_snapshot_unavailable", "Capture source diarisation selection is unavailable")
        if wants_diarization and (
            not first_job.stt_diarization_batch_enabled or not first_job.stt_segment_speaker_field
        ):
            raise AppError(409, "mdt_diarization_snapshot_unavailable", "Capture source diarisation selection is unavailable")
        fields = {
            "stt_config_id": first_job.stt_config_id,
            "stt_provider_preset": first_job.stt_provider_preset,
            "stt_adapter_kind": first_job.stt_adapter_kind,
            "stt_base_url": first_job.stt_base_url,
            "stt_transcribe_path": first_job.stt_transcribe_path,
            "stt_model_name": first_job.stt_model_name,
            "stt_model_field_name": first_job.stt_model_field_name,
            "stt_language": first_job.stt_language,
            "stt_language_field_name": first_job.stt_language_field_name,
            "stt_file_field_name": first_job.stt_file_field_name,
            "stt_response_text_path": first_job.stt_response_text_path,
            "stt_segments_path": first_job.stt_segments_path,
            "stt_segment_text_field": first_job.stt_segment_text_field,
            "stt_segment_start_field": first_job.stt_segment_start_field,
            "stt_segment_end_field": first_job.stt_segment_end_field,
            "stt_segment_speaker_field": first_job.stt_segment_speaker_field,
            "stt_extra_form_fields_json": dict(first_job.stt_extra_form_fields_json or {}),
            "stt_diarisation_enabled": first_job.stt_diarisation_enabled,
            "stt_diarization_batch_enabled": first_job.stt_diarization_batch_enabled,
            "stt_diarization_field_name": first_job.stt_diarization_field_name,
            "stt_diarization_on_value": first_job.stt_diarization_on_value,
            "stt_diarization_off_value": first_job.stt_diarization_off_value,
        }
        return config, fields

    _selection, config, model_name, language = resolve_selected_team_stt(db, team_id=team_id)
    ensure_stt_config_credential_ready(team_id=team_id, config=config)
    if wants_diarization and not stt_config_supports_diarization(config, connection_type="batch"):
        raise AppError(409, "mdt_diarization_unavailable", "Selected speech provider does not support source diarisation")
    fields = {
        "stt_config_id": config.id,
        "stt_provider_preset": config.provider_preset,
        "stt_adapter_kind": config.adapter_kind.value,
        "stt_base_url": config.base_url,
        "stt_transcribe_path": config.transcribe_path,
        "stt_model_name": model_name,
        "stt_model_field_name": config.model_field_name or "model",
        "stt_language": language,
        "stt_language_field_name": config.language_field_name or "language",
        "stt_file_field_name": config.file_field_name,
        "stt_response_text_path": config.response_text_path,
        "stt_segments_path": config.segments_path,
        "stt_segment_text_field": config.segment_text_field,
        "stt_segment_start_field": config.segment_start_field,
        "stt_segment_end_field": config.segment_end_field,
        # Deepgram's generic REST contract uses the canonical speaker key even
        # when the admin adapter record has no custom field mapping. Custom
        # adapters cannot reach this branch without an explicit mapping above.
        "stt_segment_speaker_field": (config.segment_speaker_field or "speaker") if wants_diarization else None,
        "stt_extra_form_fields_json": dict(config.extra_form_fields_json or {}),
        "stt_diarisation_enabled": wants_diarization,
        "stt_diarization_batch_enabled": wants_diarization,
        "stt_diarization_field_name": getattr(config, "diarization_field_name", None),
        "stt_diarization_on_value": getattr(config, "diarization_on_value", "true"),
        "stt_diarization_off_value": getattr(config, "diarization_off_value", "false"),
    }
    return config, fields


def accept_mdt_audio_chunk(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, source_id: UUID,
    capture_epoch: int, sequence_no: int, first_sample_offset: int,
    pcm16_bytes: bytes, timeline_sample_rate: int,
    spans: Sequence[TelehealthSourceSpan], actor_user_id: UUID | None = None,
    controller_epoch: int | None = None, guest: AuthorizedGuest | None = None,
    require_verified_timing: bool = False, source_generation_id: UUID | None = None,
    now: datetime | None = None,
) -> tuple[MDTAudioReceipt, TranscriptIngestionJob, bool]:
    """Validate, durably receipt and queue one independently acknowledged part.

    Returns ``(receipt, job, duplicate)``. Acceptance, owner-scoped Vault
    staging, receipt/job rows, quota reservation and outbox dispatch intent
    commit atomically. There is deliberately no route mounting this primitive
    before the MDT result worker is integrated. Existing internal callers keep
    unverified timing metadata; the opt-in verified fence is not a public API.
    """
    if not isinstance(pcm16_bytes, bytes) or not pcm16_bytes or len(pcm16_bytes) % 2:
        raise AppError(422, "mdt_capture_audio_invalid", "Capture audio must be canonical PCM16")
    if type(require_verified_timing) is not bool:
        raise AppError(422, "mdt_capture_timing_invalid", "Capture timing mode is invalid")
    if source_generation_id is not None and not require_verified_timing:
        raise AppError(422, "mdt_capture_timing_invalid", "This microphone connection requires verified timing")
    sample_count = len(pcm16_bytes) // 2
    if sample_count > MDT_MAX_PART_SAMPLES:
        raise AppError(413, "mdt_capture_part_too_large", "Capture audio part exceeds 30 seconds")
    # Validate shape before acquiring database locks; chronology is validated
    # again with the locked durable predecessor below.
    validate_mdt_capture_chunk(
        source_id=source_id, capture_epoch=capture_epoch, sequence_no=sequence_no,
        first_sample_offset=first_sample_offset, pcm16_bytes=pcm16_bytes,
        timeline_sample_rate=timeline_sample_rate, spans=spans,
    )
    wav_bytes = _canonical_wav(pcm16_bytes)
    vault_ref: str | None = None
    transaction_committed = False
    try:
        source = assert_mdt_source_capture_allowed(
            db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source_id,
            capture_epoch=capture_epoch, actor_user_id=actor_user_id,
            controller_epoch=controller_epoch, guest=guest, now=now,
        )
        timing_scope = {}
        connection = None
        if source_generation_id is not None:
            connection = assert_mdt_source_connection(
                db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source.id, capture_epoch=capture_epoch,
                generation_id=source_generation_id, actor_user_id=actor_user_id, controller_epoch=controller_epoch,
                guest=guest, now=now,
            )
            timing_scope = {"source_generation_id": source_generation_id, "source_activated_at": connection.activated_at,
                            "source_frame_floor": connection.first_timeline_frame}
        timing_anchors: tuple[MDTClockAnchor, ...] = ()
        recording_started_at: datetime | None = None
        transcript = db.get(Transcript, transcript_id)
        owner = db.get(User, transcript.owner_user_id) if transcript is not None else None
        if transcript is None or owner is None or transcript.team_id != owner.team_id:
            raise AppError(404, "mdt_room_not_found", "Meeting was not found")
        # M3A locks owner/root/meeting/control in canonical scope. Lock Team
        # next, before any FK insert or external Vault write, so transfer's
        # Team→User order cannot deadlock this upload.
        _lock_team_for_mdt_intake(db, team_id=owner.team_id)
        fingerprint = _request_fingerprint(
            db, owner_user_id=owner.id, source_id=source.id,
            capture_epoch=capture_epoch, sequence_no=sequence_no,
            first_sample_offset=first_sample_offset, pcm16_bytes=pcm16_bytes,
            timeline_sample_rate=timeline_sample_rate, spans=spans,
        )
        existing = db.scalar(select(MDTAudioReceipt).where(
            MDTAudioReceipt.source_id == source.id,
            MDTAudioReceipt.capture_epoch == capture_epoch,
            MDTAudioReceipt.sequence_no == sequence_no,
        ).with_for_update().execution_options(populate_existing=True))
        if existing is not None:
            # A receipt remains permanently unavailable for replay once any
            # contribution audio in it has been erased. The capture gate holds
            # the source/meeting scope; the receipt row lock serializes with
            # deletion before this durable marker is checked.
            from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
            if receipt_has_contribution_erasure(db, existing.id):
                raise AppError(409, "mdt_receipt_unavailable", "Accepted audio processing is unavailable")
            if existing.request_fingerprint != fingerprint:
                raise AppError(409, "mdt_audio_receipt_conflict", "Audio part conflicts with an accepted source sequence")
            if require_verified_timing:
                evidence = existing.timing_evidence_json
                evidence_fingerprint = existing.timing_evidence_fingerprint
                if not _is_verified_timing_evidence_shape(evidence) or not evidence_fingerprint:
                    raise AppError(409, "mdt_capture_clock_unverified", "Accepted audio has no verified timing")
                if not _verify_timing_evidence_fingerprint(
                    db, owner_user_id=owner.id, receipt=existing,
                ):
                    raise AppError(409, "mdt_receipt_timing_integrity", "Accepted timing evidence failed verification")
                if source_generation_id is not None and evidence.get("source_generation_id") != str(source_generation_id):
                    raise AppError(409, "mdt_source_generation_stale", "Audio was accepted under a previous microphone connection")
            job = db.get(TranscriptIngestionJob, existing.ingestion_job_id) if existing.ingestion_job_id else None
            if job is None:
                raise AppError(409, "mdt_audio_receipt_unavailable", "Accepted audio processing is unavailable")
            db.commit()
            return existing, job, True

        if require_verified_timing:
            control = db.scalar(select(MDTControlState).where(
                MDTControlState.meeting_id == meeting_id,
            ).with_for_update())
            if control is None or control.recording_started_at is None:
                raise AppError(409, "mdt_capture_clock_unverified", "Capture epoch has no server start time")
            recording_started_at = control.recording_started_at
            # The capture gate holds the same meeting lock as patient switches.
            # Seal this append-only cursor so later events cannot reinterpret old audio.
            selection_order = db.scalar(select(MDTSelectionTimeline.last_event_order).where(
                MDTSelectionTimeline.meeting_id == meeting_id,
            ))
            timing_scope["selection_revision"] = selection_order or 0
            timing_anchors = load_mdt_clock_anchors(
                db, transcript_id=transcript_id, meeting_id=meeting_id,
                source_id=source.id, capture_epoch=capture_epoch,
                actor_user_id=actor_user_id, controller_epoch=controller_epoch,
                guest=guest, now=now, source_generation_id=source_generation_id,
            )
            if len(timing_anchors) < 2:
                raise AppError(409, "mdt_capture_clock_unverified", "Capture timing has not been verified")

        previous_in_epoch, previous_any_epoch = _previous_receipts(
            db, source_id=source.id, capture_epoch=capture_epoch,
        )
        previous_sequence = previous_in_epoch.sequence_no if previous_in_epoch is not None else None
        if previous_any_epoch is None:
            previous_sample_end = None
        else:
            previous_sample_end = previous_any_epoch.first_sample_offset + previous_any_epoch.sample_count
        # Source sample offsets continue across capture epochs. Device clock
        # frames restart per epoch, so timeline overlap is checked only within
        # the current epoch.
        if previous_in_epoch is None:
            previous_timeline_end = None
        else:
            prior_spans = previous_in_epoch.timing_spans_json
            previous_timeline_end = int(prior_spans[-1]["timeline_end_frame"])
        chunk = validate_mdt_capture_chunk(
            source_id=source.id, capture_epoch=capture_epoch, sequence_no=sequence_no,
            first_sample_offset=first_sample_offset, pcm16_bytes=pcm16_bytes,
            timeline_sample_rate=timeline_sample_rate, spans=spans,
            previous_sequence_no=previous_sequence,
            previous_sample_end=previous_sample_end,
            previous_timeline_end=previous_timeline_end,
        )

        config, snapshot = _selection_snapshot(
            db, source_id=source.id, capture_epoch=capture_epoch, team_id=transcript.team_id,
        )
        now_locked = _now(now)
        expires_at = min(now_locked + INGESTION_SOURCE_AUDIO_MAX_AGE, transcript.retention_expires_at)
        timing_evidence = (
            _verified_timing_evidence(
                source_id=source.id, capture_epoch=capture_epoch, chunk=chunk,
                anchors=timing_anchors, recording_started_at=recording_started_at,
                source_updated_at=source.updated_at, intake_at=now_locked, **timing_scope,
            )
            if require_verified_timing else _unverified_timing_evidence()
        )
        job_id = uuid4()
        receipt_id = uuid4()
        timing_fingerprint = _timing_evidence_fingerprint(
            db, owner_user_id=owner.id, receipt_id=receipt_id, ingestion_job_id=job_id,
            request_fingerprint=fingerprint, evidence=timing_evidence,
        )
        # Vault write happens only after all format, range, authorization,
        # quota-provider and credential checks. A rollback is compensated below.
        vault_ref = write_transcript_ingestion_source_audio(job_id=job_id, audio_bytes=wav_bytes)
        # Recheck the live capture fence after the external write so an expiring
        # host lease cannot make a post-pause upload appear accepted.
        post_vault_now = _now(now)
        source = assert_mdt_source_capture_allowed(
            db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source.id,
            capture_epoch=capture_epoch, actor_user_id=actor_user_id,
            controller_epoch=controller_epoch, guest=guest, now=post_vault_now,
        )
        if require_verified_timing:
            timing_evidence = _verified_timing_evidence(
                source_id=source.id, capture_epoch=capture_epoch, chunk=chunk,
                anchors=timing_anchors, recording_started_at=recording_started_at,
                source_updated_at=source.updated_at, intake_at=post_vault_now, **timing_scope,
            )
        # Keep the first selection snapshot in this source epoch, not a later
        # team selection change between adjacent short parts.
        job = TranscriptIngestionJob(
            id=job_id,
            transcript_id=transcript.id,
            owner_user_id=owner.id,
            team_id=transcript.team_id,
            job_kind=TranscriptIngestionJobKind.audio_file,
            chunk_sequence_no=None,
            source_filename=f"mdt-{source.id.hex}-{capture_epoch}-{sequence_no}.wav",
            request_idempotency_key=f"mdt:{receipt_id.hex}",
            source_audio_blob=None,
            source_audio_vault_ref=vault_ref,
            source_audio_size_bytes=len(wav_bytes),
            source_audio_duration_seconds=chunk.sample_count / MDT_PCM_SAMPLE_RATE,
            source_audio_expires_at=expires_at,
            declared_duration_seconds=chunk.sample_count / MDT_PCM_SAMPLE_RATE,
            status=TranscriptIngestionJobStatus.queued,
            **snapshot,
        )
        receipt = MDTAudioReceipt(
            id=receipt_id,
            meeting_id=meeting_id,
            source_id=source.id,
            capture_epoch=capture_epoch,
            sequence_no=sequence_no,
            first_sample_offset=first_sample_offset,
            sample_count=chunk.sample_count,
            timeline_sample_rate=timeline_sample_rate,
            timing_spans_json=_span_json(chunk),
            gap_json=_gap_json(chunk),
            timing_evidence_json=timing_evidence,
            timing_evidence_fingerprint=timing_fingerprint,
            request_fingerprint=fingerprint,
            source_audio_size_bytes=len(wav_bytes),
            source_audio_duration_seconds=chunk.sample_count / MDT_PCM_SAMPLE_RATE,
            ingestion_job_id=job.id,
            created_at=post_vault_now,
        )
        db.add(job)
        db.add(receipt)
        db.flush()
        if source_generation_id is not None:
            window = window_for_generation(
                db, generation_id=connection.generation_id,
                source_id=source.id, meeting_id=meeting_id,
            )
            if window is None:
                meeting = db.scalar(select(MDTMeeting).where(MDTMeeting.id == meeting_id))
                if meeting is None or meeting.capture_coverage_version is not None:
                    raise AppError(409, "mdt_source_generation_stale", "Capture source connection is no longer current")
                # Older active generations have no durable window. Keep their
                # receipt binding nullable and leave coverage unknown.
            else:
                bind_accepted_receipt(db, window=window, receipt=receipt)
        _queue_ingestion_attempt_and_dispatch(
            db, job=job, transcript=transcript,
            measured_duration_seconds=chunk.sample_count / MDT_PCM_SAMPLE_RATE,
        )
        # Recheck immediately before committing acceptance. The lock scope
        # fences control changes; the fresh wall clock fences lease expiry.
        commit_time = _now(now)
        source = assert_mdt_source_capture_allowed(
            db, transcript_id=transcript_id, meeting_id=meeting_id, source_id=source.id,
            capture_epoch=capture_epoch, actor_user_id=actor_user_id,
            controller_epoch=controller_epoch, guest=guest, now=commit_time,
        )
        if require_verified_timing:
            receipt.timing_evidence_json = _verified_timing_evidence(
                source_id=source.id, capture_epoch=capture_epoch, chunk=chunk,
                anchors=timing_anchors, recording_started_at=recording_started_at,
                source_updated_at=source.updated_at, intake_at=commit_time, **timing_scope,
            )
            (receipt.coverage_first_earliest_at,
             receipt.coverage_last_latest_at,
             receipt.coverage_predecessor_latest_at) = _coverage_timing_hints(
                db, owner_user_id=owner.id, transcript_id=transcript_id, meeting_id=meeting_id,
                source_id=source.id, capture_epoch=capture_epoch, chunk=chunk,
                anchors=timing_anchors, intake_at=commit_time,
                predecessor=previous_in_epoch,
            )
        receipt.timing_evidence_fingerprint = _timing_evidence_fingerprint(
            db, owner_user_id=owner.id, receipt_id=receipt.id, ingestion_job_id=job.id,
            request_fingerprint=receipt.request_fingerprint, evidence=receipt.timing_evidence_json,
        )
        receipt.created_at = commit_time
        from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
        if receipt_has_contribution_erasure(db, receipt.id):
            raise AppError(409, "mdt_receipt_unavailable", "Accepted audio processing is unavailable")
        mark_first_content_saved(db, transcript_id=transcript.id, owner_user_id=owner.id)
        db.commit()
        transaction_committed = True
    except Exception:
        db.rollback()
        if vault_ref is not None and not transaction_committed:
            queue_orphan_transcript_audio_after_rollback(db, secret_ref=vault_ref)
        raise
    if job.celery_task_id:
        try_publish_task_dispatch_safely(job.celery_task_id)
    db.refresh(receipt)
    db.refresh(job)
    return receipt, job, False


def retry_mdt_transcription_job(
    db: Session, owner: User, *, transcript_id: UUID, meeting_id: UUID,
    job_id: UUID, controller_epoch: int,
) -> TranscriptIngestionJob:
    """Host-authorized retry of one failed MDT receipt using retained source audio."""
    from app.models import TranscriptIngestionJobStatus, utcnow
    from app.services.mdt_control import assert_mdt_host_controller
    from app.services.mdt_contribution_deletion import receipt_has_contribution_erasure
    from app.services.mdt_rooms import _meeting_scope
    from app.services.team_transfer import assert_owner_transfer_admission_open
    from app.services.transcripts import _retry_source_available, ingestion_retry_source_expired

    assert_mdt_host_controller(
        db, actor_user_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, controller_epoch=controller_epoch,
    )
    locked_owner = db.scalar(select(User).where(User.id == owner.id).with_for_update()
                              .execution_options(populate_existing=True))
    if locked_owner is None or locked_owner.is_system_admin or locked_owner.team_id is None:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    root, meeting = _meeting_scope(db, owner=locked_owner, transcript_id=transcript_id, lock=True)
    if (root.owner_user_id != locked_owner.id or root.team_id != locked_owner.team_id
            or meeting.id != meeting_id or meeting.status != "open"):
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    assert_owner_transfer_admission_open(db, owner_user_id=locked_owner.id)
    source = db.scalar(select(MDTSource).where(
        MDTSource.meeting_id == meeting.id,
        MDTSource.id == select(MDTAudioReceipt.source_id).where(
            MDTAudioReceipt.ingestion_job_id == job_id,
            MDTAudioReceipt.meeting_id == meeting.id,
        ).scalar_subquery(),
    ).with_for_update())
    receipt = db.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.meeting_id == meeting.id,
        MDTAudioReceipt.ingestion_job_id == job_id,
    ).with_for_update())
    job = db.scalar(select(TranscriptIngestionJob).where(
        TranscriptIngestionJob.id == job_id,
        TranscriptIngestionJob.transcript_id == root.id,
        TranscriptIngestionJob.owner_user_id == locked_owner.id,
    ).with_for_update())
    if source is None or receipt is None or job is None or receipt.source_id != source.id:
        raise AppError(404, "mdt_transcription_retry_unavailable", "Failed meeting audio is unavailable")
    if job.status is not TranscriptIngestionJobStatus.failed:
        raise AppError(409, "mdt_transcription_retry_unavailable", "This transcription is not available to retry")
    if receipt_has_contribution_erasure(db, receipt.id):
        raise AppError(409, "mdt_transcription_retry_unavailable", "Erased meeting audio cannot be retried")
    now = utcnow()
    if (root.retention_expires_at <= now or ingestion_retry_source_expired(job, now=now)
            or not _retry_source_available(job, now=now)):
        raise AppError(409, "ingestion_retry_expired", "Failed audio is no longer available to retry")
    # Recheck controller and retention immediately before reserving a new
    # attempt; a definite pre-dispatch failure remains quota-free.
    assert_mdt_host_controller(
        db, actor_user_id=locked_owner.id, transcript_id=root.id,
        meeting_id=meeting.id, controller_epoch=controller_epoch, now=now,
    )
    if root.retention_expires_at <= utcnow():
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    job.active_attempt_number += 1
    job.status = TranscriptIngestionJobStatus.queued
    job.error_code = None
    job.error_message = None
    job.started_at = None
    job.completed_at = None
    job.next_retry_at = now
    db.add(job)
    _queue_ingestion_attempt_and_dispatch(
        db, job=job, transcript=root,
        measured_duration_seconds=float(job.source_audio_duration_seconds or job.declared_duration_seconds or 1),
    )
    assert_mdt_host_controller(
        db, actor_user_id=locked_owner.id, transcript_id=root.id,
        meeting_id=meeting.id, controller_epoch=controller_epoch,
    )
    db.commit()
    db.refresh(job)
    if job.celery_task_id:
        try_publish_task_dispatch_safely(job.celery_task_id)
    return job
