from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
import runpy

import pytest
from sqlalchemy import delete, select

from app.errors import AppError
from app.models import (
    AttemptKind,
    AttemptOutcome,
    AttemptStatus,
    ProviderAttempt,
    QuotaResource,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobKind,
    TranscriptIngestionJobStatus,
    utcnow,
)
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_control import MDTControlState
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionErasedAudioRange
from app.models_mdt_timeline import MDTSelectionTimeline, MDTPatientSwitchEvent
from app.services.content_crypto import (
    decrypt_json_for_owner, encrypt_json_for_existing_owner, encrypt_text_for_owner,
    is_encrypted_envelope, keyed_digest_for_existing_owner,
)
from app.services.mdt_results import (
    _canonical_fingerprint_payload, persist_mdt_transcription_result,
    read_mdt_transcription_result,
)
from app.services.mdt_ingestion import _timing_evidence_fingerprint
from app.services.mdt_capture_clock import MDTClockAnchor, verify_mdt_turn_clock
from app.services.mdt_assignments import read_mdt_result_assignments
from app.services.mdt_rooms import create_mdt_meeting
from app.services.quotas import mark_provider_attempt_submitted, reserve_provider_attempt, settle_provider_attempt_audio
from app.services.stt import SttSpeakerTurn, SttTranscriptResult


def _accepted_receipt(
    db_session, owner, *, provider_preset=None, diarization_enabled=False,
    room=None, source=None, sequence_no=0,
):
    room = room or create_mdt_meeting(
        db_session, owner, name="Synthetic meeting", meeting_date=utcnow().date(),
    )
    if source is None:
        source_id = uuid4()
        source = MDTSource(
            id=source_id,
            meeting_id=room["meeting_id"],
            source_kind="host",
            owner_waiting_entry_id=None,
            diarization_enabled=diarization_enabled,
            label_encrypted=encrypt_text_for_owner(
                db_session, owner_user_id=owner.id, table="mdt_sources", field="label_encrypted",
                record_id=source_id, plaintext="Synthetic host microphone",
            ),
        )
    else:
        source_id = source.id
    job_id, receipt_id = uuid4(), uuid4()
    sample_offset = sequence_no * 16_000
    job = TranscriptIngestionJob(
        id=job_id,
        transcript_id=room["transcript_id"],
        owner_user_id=owner.id,
        team_id=owner.team_id,
        job_kind=TranscriptIngestionJobKind.audio_file,
        status=TranscriptIngestionJobStatus.processing,
        active_attempt_number=1,
        source_filename="synthetic.wav",
        request_idempotency_key=f"mdt:{receipt_id.hex}",
        stt_provider_preset=provider_preset,
        stt_diarisation_enabled=diarization_enabled,
        stt_adapter_kind="generic_rest",
        stt_model_name="synthetic-stt",
        source_audio_size_bytes=32044,
        source_audio_duration_seconds=1.0,
    )
    db_session.add(job)
    if db_session.get(MDTSource, source_id) is None:
        db_session.add(source)
    db_session.flush()
    receipt = MDTAudioReceipt(
        id=receipt_id,
        meeting_id=room["meeting_id"],
        source_id=source_id,
        capture_epoch=1,
        sequence_no=sequence_no,
        first_sample_offset=sample_offset,
        sample_count=16000,
        timeline_sample_rate=16000,
        timing_spans_json=[{
            "file_start_sample": 0, "file_end_sample": 16000,
            "timeline_start_frame": sample_offset, "timeline_end_frame": sample_offset + 16000,
        }],
        timing_evidence_json={"version": 1, "status": "unverified_internal"},
        gap_json=None,
        request_fingerprint="a" * 64,
        source_audio_size_bytes=32044,
        source_audio_duration_seconds=1.0,
        ingestion_job_id=job_id,
    )
    db_session.add(receipt)
    db_session.flush()
    receipt.timing_evidence_fingerprint = _timing_evidence_fingerprint(
        db_session, owner_user_id=owner.id, receipt_id=receipt.id,
        ingestion_job_id=job.id, request_fingerprint=receipt.request_fingerprint,
        evidence=receipt.timing_evidence_json,
    )
    now = utcnow()
    attempt = reserve_provider_attempt(
        db_session,
        team_id=owner.team_id,
        owner_user_id=owner.id,
        resource=QuotaResource.audio_seconds,
        attempt_kind=AttemptKind.stt_conversation,
        correlation_id=job_id,
        attempt_number=1,
        reserved_units=1,
        authorized_at=now,
        reservation_valid_until=now + timedelta(minutes=5),
        transcript_id=room["transcript_id"],
        transcript_ingestion_job_id=job_id,
        provider_adapter=job.stt_adapter_kind,
        provider_model=job.stt_model_name,
        measured_audio_seconds=Decimal("1.000"),
    )
    mark_provider_attempt_submitted(
        db_session, attempt_id=attempt.id,
        now=now, deadline_at=now + timedelta(minutes=2),
    )
    db_session.commit()
    return room, source, receipt, job, attempt


def _persist_args(room, source, receipt, job, *, result, **overrides):
    args = {
        "job_id": job.id,
        "receipt_id": receipt.id,
        "transcript_id": room["transcript_id"],
        "meeting_id": room["meeting_id"],
        "source_id": source.id,
        "capture_epoch": receipt.capture_epoch,
        "attempt_number": job.active_attempt_number,
        "provider_result": result,
    }
    args.update(overrides)
    return args


def test_mdt_result_is_encrypted_receipt_bound_and_idempotent(db_session, make_user):
    owner = make_user(email=f"mdt-result-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    # A result for already accepted epoch 1 remains valid after capture pauses
    # and advances to epoch 2; publication is fenced by the receipt, not live state.
    db_session.add(MDTControlState(
        meeting_id=room["meeting_id"], capture_state="paused",
        controller_epoch=2, capture_epoch=2,
    ))
    db_session.flush()
    provider_result = SttTranscriptResult(
        "Synthetic speech.",
        turns=(SttSpeakerTurn("Synthetic", "speaker-1", 20, 300), SttSpeakerTurn("speech.", "speaker-1", 310, 700)),
    )

    row, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert replayed is False
    assert is_encrypted_envelope(row.transcript_text_encrypted)
    assert is_encrypted_envelope(row.turns_encrypted)
    assert "Synthetic speech." not in row.transcript_text_encrypted
    assert job.status is TranscriptIngestionJobStatus.completed
    assert job.result_text_encrypted is None
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    readback = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=row.id,
    )
    assert readback["text"] == "Synthetic speech."
    assert readback["turns"] == {
        "version": 1,
        "turns": [
            {"text": "Synthetic", "speaker_id": None, "start_ms": None, "end_ms": None,
             "assignment_status": "needs_assignment"},
            {"text": "speech.", "speaker_id": None, "start_ms": None, "end_ms": None,
             "assignment_status": "needs_assignment"},
        ],
    }["turns"]

    replay, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert replay.id == row.id and replayed is True
    with pytest.raises(AppError) as conflict:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Different synthetic speech."),
        )
    assert conflict.value.code == "mdt_result_conflict"


def test_erased_receipt_cannot_replay_existing_result_content(db_session, make_user):
    owner = make_user(email=f"mdt-result-erased-replay-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    text = "Synthetic legacy result content."
    row, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=text),
    )
    assert replayed is False
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    operation_id = uuid4()
    db_session.add(MDTContributionDeletion(
        id=operation_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="d" * 64,
    ))
    db_session.flush()
    db_session.add(MDTContributionErasedAudioRange(
        operation_id=operation_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], receipt_id=receipt.id, source_id=source.id,
        start_sample_offset=0, end_sample_offset=1,
    ))
    db_session.commit()

    with pytest.raises(AppError) as fenced:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result=text),
        )
    assert fenced.value.code == "mdt_receipt_unavailable"
    assert db_session.get(MDTTranscriptionResult, row.id) is not None


def test_structured_turns_preserve_boundaries_only_when_reconstruction_is_exact():
    from app.services.mdt_results import _normalized_result

    canonical, turns = _normalized_result(
        SttTranscriptResult("hello world", turns=(
            SttSpeakerTurn("hello", None), SttSpeakerTurn("world", None),
        )),
        allow_typed_silence=False,
    )
    assert canonical == "hello world"
    assert [turn["text"] for turn in turns] == ["hello", "world"]

    canonical, turns = _normalized_result(
        SttTranscriptResult("helloworld", turns=(
            SttSpeakerTurn("hel", None), SttSpeakerTurn("loworld", None),
        )),
        allow_typed_silence=False,
    )
    assert canonical == "helloworld"
    assert [turn["text"] for turn in turns] == ["helloworld"]


def test_anonymous_speaker_labels_are_opt_in_and_mismatch_keeps_canonical_text():
    from app.services.mdt_results import _normalized_result

    provider_result = SttTranscriptResult("hello world", turns=(
        SttSpeakerTurn("hello", "0", 100, 300),
        SttSpeakerTurn("world", "speaker-B", 310, 500),
    ))
    canonical, disabled = _normalized_result(provider_result, allow_typed_silence=False)
    assert canonical == "hello world"
    assert [turn["speaker_id"] for turn in disabled] == [None, None]

    canonical, enabled = _normalized_result(
        provider_result, allow_typed_silence=False, allow_diarization=True,
    )
    assert canonical == "hello world"
    assert [turn["speaker_id"] for turn in enabled] == ["0", "speaker-B"]
    assert [turn["text"] for turn in enabled] == ["hello", "world"]

    mismatch = SttTranscriptResult("helloworld", turns=(
        SttSpeakerTurn("hello", "0"), SttSpeakerTurn("world", "1"),
    ))
    canonical, degraded = _normalized_result(
        mismatch, allow_typed_silence=False, allow_diarization=True,
    )
    assert canonical == "helloworld"
    assert degraded == [{
        "text": "helloworld", "speaker_id": None, "start_ms": None,
        "end_ms": None, "assignment_status": "needs_assignment",
    }]


def test_persisted_speaker_labels_are_receipt_scoped_and_require_frozen_opt_in(db_session, make_user):
    owner = make_user(email=f"mdt-result-diarization-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(
        db_session, owner, diarization_enabled=True,
    )
    provider_result = SttTranscriptResult("Synthetic speech", turns=(
        SttSpeakerTurn("Synthetic", "0", 20, 300),
        SttSpeakerTurn("speech", "1", 310, 600),
    ))
    row, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert not replayed
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    readback = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=row.id,
    )
    assert readback["speaker_scope"] == {
        "kind": "receipt", "source_id": source.id, "receipt_id": receipt.id,
        "capture_epoch": receipt.capture_epoch,
    }
    assert [turn["speaker_id"] for turn in readback["turns"]] == ["0", "1"]
    assert [turn["text"] for turn in readback["turns"]] == ["Synthetic", "speech"]
    legacy_projection = [
        {"text": "Synthetic", "speaker_id": None, "start_ms": 20, "end_ms": 300,
         "assignment_status": "needs_assignment"},
        {"text": "speech", "speaker_id": None, "start_ms": 310, "end_ms": 600,
         "assignment_status": "needs_assignment"},
    ]
    saved_turn_payload = decrypt_json_for_owner(
        db_session, owner_user_id=owner.id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=row.id, stored_value=row.turns_encrypted,
    )
    saved_turn_payload["turns"] = [
        {"text": turn["text"], "speaker_id": None, "start_ms": None, "end_ms": None,
         "assignment_status": "needs_assignment"}
        for turn in legacy_projection
    ]
    row.turns_encrypted = encrypt_json_for_existing_owner(
        db_session, owner_user_id=owner.id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=row.id, plaintext=saved_turn_payload,
    )
    row.content_fingerprint = keyed_digest_for_existing_owner(
        db_session, owner_user_id=owner.id, purpose="mdt_transcription_result_v1",
        value=_canonical_fingerprint_payload("Synthetic speech", legacy_projection),
    )
    db_session.flush()
    saved_legacy_turns = row.turns_encrypted
    replay, was_replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert replay.id == row.id and was_replayed
    assert replay.turns_encrypted == saved_legacy_turns
    legacy_readback = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=row.id,
    )
    assert [turn["speaker_id"] for turn in legacy_readback["turns"]] == [None, None]
    with pytest.raises(AppError) as changed_replay:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Changed synthetic text."),
        )
    assert changed_replay.value.code == "mdt_result_conflict"


def test_legacy_untimed_result_republication_accepts_only_its_authenticated_projection(db_session, make_user):
    owner = make_user(email=f"mdt-result-legacy-replay-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    provider_result = SttTranscriptResult("Synthetic speech", turns=(
        SttSpeakerTurn("Synthetic", "ignored", 20, 300),
        SttSpeakerTurn("speech", "ignored", 310, 600),
    ))
    row, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert not replayed
    legacy_turns = [
        {"text": "Synthetic", "speaker_id": None, "start_ms": None,
         "end_ms": None, "assignment_status": "needs_assignment"},
        {"text": "speech", "speaker_id": None, "start_ms": None,
         "end_ms": None, "assignment_status": "needs_assignment"},
    ]
    row.turns_encrypted = encrypt_json_for_existing_owner(
        db_session, owner_user_id=owner.id, table="mdt_transcription_results",
        field="turns_encrypted", record_id=row.id,
        plaintext={"version": 1, "turns": legacy_turns},
    )
    row.content_fingerprint = keyed_digest_for_existing_owner(
        db_session, owner_user_id=owner.id, purpose="mdt_transcription_result_v1",
        value=_canonical_fingerprint_payload("Synthetic speech", legacy_turns),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    replay, was_replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider_result),
    )
    assert replay.id == row.id and was_replayed
    row.turns_encrypted = '{"version":1,"turns":[]}'
    db_session.commit()
    with pytest.raises(AppError) as plaintext_replay:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result=provider_result),
        )
    assert plaintext_replay.value.code == "mdt_result_conflict"


def test_verified_turn_envelope_derives_initial_selected_patient_partition(db_session, make_user):
    owner = make_user(email=f"mdt-result-timing-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    now = utcnow()
    base = now - timedelta(seconds=3)
    event_at = base - timedelta(seconds=1)
    intake_at = base + timedelta(seconds=2)
    anchor_json = [
        {"challenge_id": str(uuid4()), "frame": 0,
         "issued_at": base.isoformat().replace("+00:00", "Z"),
         "acknowledged_at": (base + timedelta(milliseconds=10)).isoformat().replace("+00:00", "Z")},
        {"challenge_id": str(uuid4()), "frame": 16_000,
         "issued_at": (base + timedelta(milliseconds=990)).isoformat().replace("+00:00", "Z"),
         "acknowledged_at": (base + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")},
    ]
    anchors = tuple(MDTClockAnchor(
        source_id=source.id, capture_epoch=receipt.capture_epoch,
        challenge_id=UUID(item["challenge_id"]), frame=item["frame"],
        issued_at=datetime.fromisoformat(item["issued_at"].replace("Z", "+00:00")),
        acknowledged_at=datetime.fromisoformat(item["acknowledged_at"].replace("Z", "+00:00")),
    ) for item in anchor_json)
    span_envelope = verify_mdt_turn_clock(
        source_id=source.id, capture_epoch=receipt.capture_epoch, anchors=anchors,
        turn_start_frame=0, turn_end_frame=16_000,
        recording_start_frame=0, recording_end_frame=16_000,
        intake_at=intake_at, now=intake_at,
    )
    span_utc = {
        "utc_earliest": span_envelope.earliest.isoformat().replace("+00:00", "Z"),
        "utc_latest": span_envelope.latest.isoformat().replace("+00:00", "Z"),
    }
    evidence = {
        "version": 1, "status": "server_verified",
        "selection_revision": 1,
        "recording_started_at": (base - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "source_mute_boundary": (base - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "intake_at": intake_at.isoformat().replace("+00:00", "Z"),
        "calibration_anchors": anchor_json,
        "span_bounds": [{"file_start_sample": 0, "file_end_sample": 16_000,
                         "frame_start": 0, "frame_end": 16_000,
                         **span_utc}],
        "possible_utc_envelopes": [span_utc],
    }
    receipt.timing_evidence_json = evidence
    receipt.timing_evidence_fingerprint = _timing_evidence_fingerprint(
        db_session, owner_user_id=owner.id, receipt_id=receipt.id,
        ingestion_job_id=job.id, request_fingerprint=receipt.request_fingerprint,
        evidence=evidence,
    )
    patient_id = uuid4()
    db_session.add(MDTPatientAgendaEntry(
        id=patient_id, meeting_id=room["meeting_id"], position=0,
        patient_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_patient_agenda_entries",
            field="patient_name_encrypted", record_id=patient_id, plaintext="Synthetic patient",
        ),
    ))
    db_session.add(MDTSelectionTimeline(
        meeting_id=room["meeting_id"], selected_patient_id=patient_id,
        last_event_at=event_at, last_event_order=1, revision=1,
        updated_at=event_at,
    ))
    db_session.add(MDTPatientSwitchEvent(
        id=uuid4(), meeting_id=room["meeting_id"], selected_patient_id=patient_id,
        selected_at=event_at, event_order=1,
    ))
    db_session.flush()
    result, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(
            room, source, receipt, job,
            result=SttTranscriptResult("Synthetic speech", turns=(
                SttSpeakerTurn("Synthetic", "untrusted-speaker", 100, 300),
                SttSpeakerTurn("speech", "untrusted-speaker", 310, 600),
            )), now=now,
        ),
    )
    assert not replayed
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    assignments = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id,
    )
    assert db_session.get(MDTPatientAgendaEntry, patient_id).source_change_revision == 1
    replay, was_replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job,
            result=SttTranscriptResult("Synthetic speech", turns=(
                SttSpeakerTurn("Synthetic", "untrusted-speaker", 100, 300),
                SttSpeakerTurn("speech", "untrusted-speaker", 310, 600),
            )), now=now,
        ),
    )
    assert was_replayed and replay.id == result.id
    assert db_session.get(MDTPatientAgendaEntry, patient_id).source_change_revision == 1
    assert assignments["revision"] == 0
    assert assignments["ranges"] == [{
        "start": 0, "end": len("Synthetic speech"),
        "status": "assigned", "patient_id": patient_id,
    }]


def test_result_utf8_and_aggregate_limits_reject_unsafe_provider_text(monkeypatch):
    from app.services.mdt_results import _normalized_result

    monkeypatch.setattr("app.services.mdt_results._MAX_RESULT_BYTES", 8)
    with pytest.raises(AppError) as too_many_bytes:
        _normalized_result("€€€", allow_typed_silence=False)
    assert too_many_bytes.value.code == "stt_response_invalid"
    with pytest.raises(AppError) as lone_surrogate:
        _normalized_result("\ud800", allow_typed_silence=False)
    assert lone_surrogate.value.code == "stt_response_invalid"

    monkeypatch.setattr("app.services.mdt_results._MAX_RESULT_BYTES", 200)
    with pytest.raises(AppError) as oversized_segments:
        _normalized_result(
            SttTranscriptResult("a b", turns=(SttSpeakerTurn("a", None), SttSpeakerTurn("b", None))),
            allow_typed_silence=False,
        )
    assert oversized_segments.value.code == "stt_response_invalid"

    for malformed in (
        object(),
        SttTranscriptResult(None, None),
        SttTranscriptResult("synthetic", turns=[]),
    ):
        with pytest.raises(AppError) as invalid_shape:
            _normalized_result(malformed, allow_typed_silence=False)
        assert invalid_shape.value.code == "stt_response_invalid"


def test_only_validated_deepgram_typed_empty_result_is_silence(db_session, make_user):
    owner = make_user(email=f"mdt-result-silence-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(
        db_session, owner, provider_preset="deepgram",
    )
    row, replayed = persist_mdt_transcription_result(
        db_session,
        **_persist_args(room, source, receipt, job, result=SttTranscriptResult("", None)),
    )
    assert replayed is False
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    readback = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=row.id,
    )
    assert readback["text"] == ""
    assert readback["turns"] == []

    non_deepgram = make_user(email=f"mdt-result-empty-other-{uuid4()}@example.com", team=owner.team)
    other_room, other_source, other_receipt, other_job, _ = _accepted_receipt(db_session, non_deepgram)
    with pytest.raises(AppError) as invalid_empty:
        persist_mdt_transcription_result(
            db_session,
            **_persist_args(other_room, other_source, other_receipt, other_job, result=SttTranscriptResult("", None)),
        )
    assert invalid_empty.value.code == "stt_response_invalid"

    with pytest.raises(AppError) as blank_string:
        persist_mdt_transcription_result(
            db_session,
            **_persist_args(other_room, other_source, other_receipt, other_job, result=""),
        )
    assert blank_string.value.code == "stt_response_invalid"


def test_result_provider_attempt_team_must_match_job_team(db_session, make_user, make_team):
    owner = make_user(email=f"mdt-result-team-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    other_team = make_team(name=f"MDT result other team {uuid4()}")
    attempt.team_id = other_team.id
    db_session.commit()
    with pytest.raises(AppError) as wrong_team:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech."),
        )
    assert wrong_team.value.code == "mdt_result_attempt_invalid"


def test_owner_can_read_historic_result_after_transfer_but_other_caller_cannot(
    db_session, make_user, make_team,
):
    from app.services.team_transfer_scope import move_consultation_scope

    owner = make_user(email=f"mdt-result-transfer-owner-{uuid4()}@example.com")
    old_team_id = owner.team_id
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    row, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    destination = make_team(name=f"MDT result transfer destination {uuid4()}")
    move_consultation_scope(
        db_session, owner=owner, source_team_id=old_team_id,
        destination_team_id=destination.id, now=utcnow(),
    )
    owner.team_id = destination.id
    other = make_user(
        email=f"mdt-result-transfer-other-{uuid4()}@example.com", team=destination,
    )
    db_session.commit()

    result = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=row.id,
    )
    assert result["text"] == "Synthetic speech."
    assert job.team_id == old_team_id and attempt.team_id == old_team_id

    with pytest.raises(AppError) as other_denied:
        read_mdt_transcription_result(
            db_session, actor_user_id=other.id, transcript_id=room["transcript_id"],
            meeting_id=room["meeting_id"], result_id=row.id,
        )
    assert other_denied.value.status_code == 404


def test_mdt_result_requires_exact_job_receipt_and_attempt_binding(db_session, make_user):
    owner = make_user(email=f"mdt-result-binding-{uuid4()}@example.com")
    room, source, receipt, job, _attempt = _accepted_receipt(db_session, owner)
    with pytest.raises(AppError) as wrong_epoch:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech.", capture_epoch=2),
        )
    assert wrong_epoch.value.code == "mdt_result_binding_invalid"
    with pytest.raises(AppError) as stale_attempt:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech.", attempt_number=2),
        )
    assert stale_attempt.value.code == "mdt_result_binding_invalid"
    assert db_session.scalar(select(MDTTranscriptionResult.id)) is None


def test_mdt_result_rejects_expired_root_before_result_write(db_session, make_user):
    owner = make_user(email=f"mdt-result-expired-{uuid4()}@example.com")
    room, source, receipt, job, _attempt = _accepted_receipt(db_session, owner)
    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()

    with pytest.raises(AppError) as expired:
        persist_mdt_transcription_result(
            db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech."),
        )
    assert expired.value.status_code == 404
    assert db_session.scalar(select(MDTTranscriptionResult.id)) is None


def test_source_deletion_cascades_receipt_bound_results(db_session, make_user):
    owner = make_user(email=f"mdt-result-source-delete-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    row, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech."),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    result_id = row.id
    source_id = source.id
    db_session.execute(delete(MDTSource).where(MDTSource.id == source_id))
    db_session.commit()
    assert db_session.get(MDTTranscriptionResult, result_id) is None


def test_result_cannot_publish_after_source_removal(db_session, make_user):
    owner = make_user(email=f"mdt-result-source-removed-{uuid4()}@example.com")
    room, source, receipt, job, _attempt = _accepted_receipt(db_session, owner)
    args = _persist_args(room, source, receipt, job, result="Synthetic speech.")
    source_id = source.id
    db_session.execute(delete(MDTSource).where(MDTSource.id == source_id))
    db_session.commit()
    with pytest.raises(AppError) as removed:
        persist_mdt_transcription_result(db_session, **args)
    assert removed.value.code == "mdt_result_binding_invalid"


def test_mdt_result_migration_is_after_timeline_and_root_cascades():
    migration = runpy.run_path(str(Path(__file__).parents[1] / "alembic/versions/mdt20261211g_add_mdt_transcription_results.py"))
    assert migration["revision"] == "mdt20261211g"
    assert migration["down_revision"] == "mdt20261211f"
    table = MDTTranscriptionResult.__table__
    assert {constraint.name for constraint in table.constraints if constraint.name} >= {
        "uq_mdt_transcription_results_receipt", "uq_mdt_transcription_results_job",
        "fk_mdt_transcription_results_source_meeting",
        "ck_mdt_transcription_results_epoch_positive",
        "ck_mdt_transcription_results_sequence_nonnegative",
    }
    assert next(iter(table.c.transcript_id.foreign_keys)).ondelete == "CASCADE"
    assert next(iter(table.c.meeting_id.foreign_keys)).ondelete == "CASCADE"
    assert next(iter(table.c.receipt_id.foreign_keys)).ondelete == "CASCADE"
    assert next(iter(table.c.ingestion_job_id.foreign_keys)).ondelete == "CASCADE"


def test_mdt_result_service_leaves_transaction_to_worker(db_session, make_user):
    owner = make_user(email=f"mdt-result-rollback-{uuid4()}@example.com")
    room, source, receipt, job, _attempt = _accepted_receipt(db_session, owner)
    result, replayed = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Synthetic speech."),
    )
    assert replayed is False
    result_id = result.id
    db_session.rollback()
    assert db_session.get(MDTTranscriptionResult, result_id) is None
    assert db_session.get(TranscriptIngestionJob, job.id).status is TranscriptIngestionJobStatus.processing
