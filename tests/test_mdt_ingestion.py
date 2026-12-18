"""Synthetic database contracts for MDT receipt and queued-job boundaries."""
import copy
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import (
    AttemptStatus,
    ProviderAttempt,
    TaskDispatchOutbox,
    TeamSttSelection,
    Transcript,
    TranscriptIngestionJob,
    TranscriptIngestionJobStatus,
)
from app.models_mdt_capture import MDTAudioReceipt
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionErasedAudioRange
from app.models_mdt_control import MDTControlState
from app.services.mdt_capture import create_mdt_source, set_mdt_source_mute
from app.services.mdt_capture_anchors import acknowledge_mdt_clock_challenge, issue_mdt_clock_challenge
from app.services.mdt_control import transition_capture
from app.services.mdt_ingestion import accept_mdt_audio_chunk
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.telehealth_audio import TelehealthSourceSpan
from app.services.transcripts import process_transcript_ingestion_job


def _setup(db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, *, suffix: str,
           diarization_enabled: bool = False,
           agenda_patient_names: tuple[str, ...] = ()):
    owner = make_user(email=f"mdt-ingestion-{suffix}-{uuid4()}@example.com")
    admin = make_user(email=f"mdt-ingestion-admin-{suffix}-{uuid4()}@example.com", is_system_admin=True)
    config = make_stt_config(team=owner.team, actor=admin)
    make_stt_selection(config=config, actor=owner)
    room = create_mdt_meeting(
        db_session, owner, name=f"Synthetic M3B {suffix}",
        meeting_date=date(2026, 12, 11),
    )
    if agenda_patient_names:
        room["_test_patient_ids"] = [add_mdt_patient(
            db_session, owner, transcript_id=room["transcript_id"], patient_name=name,
        )["id"] for name in agenda_patient_names]
    now = datetime.now(timezone.utc) + timedelta(seconds=10)
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    controller, _patient_id = open_room_with_selected_patient(
        db_session, owner=owner, room=room, now=now,
    )
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host mic", actor_user_id=owner.id,
        controller_epoch=controller["controller_epoch"], diarization_enabled=diarization_enabled, now=now,
    )
    started = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    started["controller_epoch"] = controller["controller_epoch"]
    written: dict[str, bytes] = {}

    def write_audio(*, job_id, audio_bytes):
        from app.services.vault import transcript_ingestion_source_audio_ref

        ref = transcript_ingestion_source_audio_ref(job_id)
        written[ref] = audio_bytes
        return ref

    monkeypatch.setattr("app.services.mdt_ingestion.write_transcript_ingestion_source_audio", write_audio)
    monkeypatch.setattr("app.services.mdt_ingestion.try_publish_task_dispatch_safely", lambda _task_id: None)
    return owner, room, source["source_id"], started, config, written, now


def test_mdt_source_diarization_is_opt_in_and_frozen_for_epoch(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="diarization-snapshot", diarization_enabled=True,
    )
    config.segments_path = "segments"
    config.segment_speaker_field = "speaker_id"
    config.diarization_field_name = "diarize"
    config.diarization_on_value = "enabled"
    config.diarization_off_value = "disabled"
    db_session.commit()
    monkeypatch.setattr("app.services.mdt_ingestion.stt_config_supports_diarization", lambda *_a, **_kw: True)

    _first, first_job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x15\x00" * 16_000,
        now=now + timedelta(seconds=2),
    )
    assert first_job.stt_diarisation_enabled is True
    assert first_job.stt_diarization_batch_enabled is True
    assert first_job.stt_segment_speaker_field == "speaker_id"
    assert first_job.stt_diarization_field_name == "diarize"
    assert first_job.stt_diarization_on_value == "enabled"
    assert first_job.stt_diarization_off_value == "disabled"

    # A later config edit cannot change the epoch's already frozen adapter contract.
    config.segment_speaker_field = "changed_speaker"
    config.diarization_field_name = "changed_option"
    db_session.commit()
    _second, second_job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x16\x00" * 16_000,
        sequence=1, offset=16_000, timeline_start=16_000,
        now=now + timedelta(seconds=3),
    )
    assert second_job.stt_diarisation_enabled is True
    assert second_job.stt_segment_speaker_field == "speaker_id"
    assert second_job.stt_diarization_field_name == "diarize"


def test_mdt_requested_diarization_fails_closed_when_selected_adapter_cannot_support_it(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="diarization-unavailable", diarization_enabled=True,
    )
    monkeypatch.setattr("app.services.mdt_ingestion.stt_config_supports_diarization", lambda *_a, **_kw: False)
    with pytest.raises(AppError) as unavailable:
        _accept(
            db_session, owner, room, source_id, started, b"\x17\x00" * 16_000,
            now=now + timedelta(seconds=2),
        )
    assert unavailable.value.code == "mdt_diarization_unavailable"
    assert written == {}


def _accept(db_session, owner, room, source_id, started, pcm: bytes, *, sequence: int = 0,
            offset: int = 0, timeline_start: int = 0,
            spans: tuple[TelehealthSourceSpan, ...] | None = None,
            require_verified_timing: bool = False, now: datetime | None = None,
            source_generation_id=None):
    samples = len(pcm) // 2
    return accept_mdt_audio_chunk(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, capture_epoch=started["capture_epoch"],
        sequence_no=sequence, first_sample_offset=offset, pcm16_bytes=pcm,
        timeline_sample_rate=16_000,
        spans=spans or (TelehealthSourceSpan(0, samples, timeline_start, timeline_start + samples),),
        actor_user_id=owner.id, controller_epoch=started["controller_epoch"],
        require_verified_timing=require_verified_timing, now=now,
        source_generation_id=source_generation_id,
    )


def test_erased_receipt_cannot_be_replayed_during_acceptance(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="erased-replay",
    )
    receipt, _job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x31\x00" * 16_000,
        now=now + timedelta(seconds=2),
    )
    operation_id = uuid4()
    db_session.add(MDTContributionDeletion(
        id=operation_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="b" * 64,
    ))
    db_session.flush()
    db_session.add(MDTContributionErasedAudioRange(
        operation_id=operation_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], receipt_id=receipt.id, source_id=source_id,
        start_sample_offset=0, end_sample_offset=1,
    ))
    db_session.commit()

    with pytest.raises(AppError) as replay:
        _accept(
            db_session, owner, room, source_id, started, b"\x31\x00" * 16_000,
            now=now + timedelta(seconds=3),
        )
    assert replay.value.code == "mdt_receipt_unavailable"


def test_erased_audio_fence_is_receipt_local_for_later_source_parts(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="receipt-local-fence",
    )
    first, _first_job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x32\x00" * 16_000,
        now=now + timedelta(seconds=2),
    )
    operation_id = uuid4()
    db_session.add(MDTContributionDeletion(
        id=operation_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="c" * 64,
    ))
    db_session.flush()
    db_session.add(MDTContributionErasedAudioRange(
        operation_id=operation_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], receipt_id=first.id, source_id=source_id,
        start_sample_offset=0, end_sample_offset=1,
    ))
    db_session.commit()
    later, later_job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x33\x00" * 16_000,
        sequence=1, offset=16_000, timeline_start=16_000, now=now + timedelta(seconds=3),
    )
    assert duplicate is False
    assert later.id != first.id and later_job.id != _first_job.id


def _seed_clock_anchors(db_session, owner, room, source_id, started, now, *,
                        first_frame: int = 0, second_frame: int = 16_000, source_generation_id=None):
    identity = {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": source_id, "capture_epoch": started["capture_epoch"],
        "actor_user_id": owner.id, "controller_epoch": started["controller_epoch"],
        "source_generation_id": source_generation_id,
    }
    first = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=2))
    acknowledge_mdt_clock_challenge(
        db_session, **identity, challenge_id=first, frame=first_frame,
        now=now + timedelta(seconds=2, milliseconds=20),
    )
    second = issue_mdt_clock_challenge(db_session, **identity, now=now + timedelta(seconds=3))
    acknowledge_mdt_clock_challenge(
        db_session, **identity, challenge_id=second, frame=second_frame,
        now=now + timedelta(seconds=3, milliseconds=20),
    )
    return first, second


def test_receipt_acceptance_stages_vault_wav_and_commits_job_quota_and_outbox(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="atomic",
    )
    transcript = db_session.get(Transcript, room["transcript_id"])
    status_before_intake = transcript.status
    pcm = b"\x13\x00" * 16_000
    receipt, job, duplicate = _accept(
        db_session, owner, room, source_id, started, pcm, now=now + timedelta(seconds=2),
    )
    assert not duplicate
    assert receipt.source_id == source_id
    assert receipt.capture_epoch == started["capture_epoch"]
    assert receipt.sequence_no == 0
    assert receipt.first_sample_offset == 0 and receipt.sample_count == 16_000
    assert receipt.source_audio_size_bytes == len(pcm) + 44
    assert receipt.timing_evidence_json == {"version": 1, "status": "unverified_internal"}
    assert receipt.ingestion_job_id == job.id
    assert job.status is TranscriptIngestionJobStatus.queued
    assert job.source_audio_blob is None
    assert job.source_audio_vault_ref in written
    assert written[job.source_audio_vault_ref][:4] == b"RIFF"
    assert job.source_audio_size_bytes == len(written[job.source_audio_vault_ref])
    assert job.stt_config_id == _config.id
    assert "\x13" not in receipt.request_fingerprint
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.reserved
    dispatch = db_session.scalar(select(TaskDispatchOutbox).where(TaskDispatchOutbox.source_id == job.id))
    assert dispatch is not None
    transcript = db_session.get(Transcript, room["transcript_id"])
    assert transcript.status is status_before_intake
    assert transcript.current_draft_text_encrypted is None
    assert "audio_bytes" not in MDTAudioReceipt.__table__.columns
    assert "pcm16_bytes" not in MDTAudioReceipt.__table__.columns


def test_exact_retry_is_idempotent_and_changed_content_conflicts_without_second_charge(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="retry",
    )
    pcm = b"\x22\x00" * 16_000
    first, job, duplicate = _accept(db_session, owner, room, source_id, started, pcm,
                                   now=now + timedelta(seconds=2))
    assert not duplicate
    again, same_job, duplicate = _accept(db_session, owner, room, source_id, started, pcm,
                                        now=now + timedelta(seconds=3))
    assert duplicate and again.id == first.id and same_job.id == job.id
    with pytest.raises(AppError) as conflict:
        _accept(db_session, owner, room, source_id, started, b"\x23\x00" * 16_000,
                now=now + timedelta(seconds=4))
    assert conflict.value.code == "mdt_audio_receipt_conflict"
    assert db_session.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.source_id == source_id,
    )) == first.id
    assert len(list(db_session.scalars(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    )))) == 1


def test_provider_snapshot_is_frozen_within_capture_epoch(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, first_config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="snapshot",
    )
    first_pcm = b"\x31\x00" * 16_000
    first, first_job, _ = _accept(db_session, owner, room, source_id, started, first_pcm,
                                 now=now + timedelta(seconds=2))
    replacement = make_stt_config(team=owner.team, label="Synthetic replacement", actor=owner)
    selection = db_session.scalar(select(TeamSttSelection).where(
        TeamSttSelection.team_id == owner.team_id,
        TeamSttSelection.purpose == "conversation",
    ))
    selection.stt_config_id = replacement.id
    db_session.commit()
    second_pcm = b"\x32\x00" * 16_000
    second, second_job, _ = _accept(
        db_session, owner, room, source_id, started, second_pcm,
        sequence=1, offset=16_000, timeline_start=16_000,
        now=now + timedelta(seconds=3),
    )
    assert first.request_fingerprint != second.request_fingerprint
    assert first_job.stt_config_id == first_config.id
    assert second_job.stt_config_id == first_job.stt_config_id
    assert second_job.stt_model_name == first_job.stt_model_name


def test_mdt_worker_stores_source_result_without_ordinary_flat_append(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="worker-fence",
    )
    _receipt, job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x41\x00" * 16_000,
        now=now + timedelta(seconds=2),
    )
    from app.services.audio import NormalizedAudio
    from app.services.stt import SttTranscriptResult

    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda _db, current, *, legacy_audio_bytes=None: written[current.source_audio_vault_ref],
    )
    monkeypatch.setattr(
        "app.services.audio.normalize_audio_to_wav_16k_mono",
        lambda *, audio_bytes, source_filename: NormalizedAudio(source_filename, "audio/wav", audio_bytes),
    )
    monkeypatch.setattr("app.services.audio.enforce_whole_file_duration_limit", lambda **_kwargs: 1.0)
    monkeypatch.setattr("app.services.stt.resolve_stt_snapshot_bearer_token", lambda *_args, **_kwargs: "synthetic")
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: SttTranscriptResult("Synthetic source-bound speech"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id)
    assert result is not None and result.status is TranscriptIngestionJobStatus.completed
    assert db_session.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.ingestion_job_id == job.id,
    )) is not None
    transcript = db_session.get(Transcript, room["transcript_id"])
    assert transcript.current_draft_text_encrypted is None


def test_mdt_root_job_without_receipt_fails_closed_before_audio_read(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="missing-receipt",
    )
    _receipt, job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x42\x00" * 16_000,
        now=now + timedelta(seconds=2),
    )
    receipt = db_session.scalar(select(MDTAudioReceipt).where(
        MDTAudioReceipt.ingestion_job_id == job.id,
    ))
    db_session.delete(receipt)
    db_session.commit()
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("receipt-less MDT audio reached the ordinary worker"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled


def test_mdt_intake_lock_conflict_is_a_bounded_retryable_error():
    from sqlalchemy.exc import OperationalError

    from app.services.mdt_ingestion import _lock_team_for_mdt_intake

    class LockUnavailable(Exception):
        sqlstate = "55P03"

    class FakeSession:
        def scalar(self, _statement):
            raise OperationalError("locked", {}, LockUnavailable())

    with pytest.raises(AppError) as conflict:
        _lock_team_for_mdt_intake(FakeSession(), team_id=uuid4())
    assert conflict.value.code == "mdt_intake_retry"


def test_timeline_clock_rejects_rate_change_and_overlap(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="clock-fence",
    )
    _accept(db_session, owner, room, source_id, started, b"\x43\x00" * 16_000,
            now=now + timedelta(seconds=2))
    with pytest.raises(AppError) as rate_change:
        accept_mdt_audio_chunk(
            db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            source_id=source_id, capture_epoch=started["capture_epoch"], sequence_no=1,
            first_sample_offset=16_000, pcm16_bytes=b"\x44\x00" * 16_000,
            timeline_sample_rate=8_000,
            spans=(TelehealthSourceSpan(0, 16_000, 16_000, 32_000),),
            actor_user_id=owner.id, controller_epoch=started["controller_epoch"],
            now=now + timedelta(seconds=3),
        )
    assert rate_change.value.code == "mdt_capture_timing_invalid"
    with pytest.raises(AppError) as overlap:
        _accept(
            db_session, owner, room, source_id, started, b"\x45\x00" * 16_000,
            sequence=1, offset=16_000, timeline_start=15_999,
            now=now + timedelta(seconds=4),
        )
    assert overlap.value.code == "mdt_capture_timeline_overlap"


def test_verified_spans_keep_separated_utc_coverage_and_epoch_local_frames(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="verified-gap",
    )
    _seed_clock_anchors(db_session, owner, room, source_id, started, now)
    gap_spans = (
        TelehealthSourceSpan(0, 8_000, 32_000, 40_000),
        TelehealthSourceSpan(8_000, 16_000, 48_000, 56_000),
    )
    first, job, _ = _accept(
        db_session, owner, room, source_id, started, b"\x61\x00" * 16_000,
        spans=gap_spans, require_verified_timing=True, now=now + timedelta(seconds=6),
    )
    evidence = first.timing_evidence_json
    assert evidence["status"] == "server_verified"
    assert len(evidence["calibration_anchors"]) == 2
    assert len(evidence["span_bounds"]) == 2
    bounds = evidence["possible_utc_envelopes"]
    assert bounds[0]["utc_latest"] < bounds[1]["utc_earliest"]
    assert first.timing_spans_json[1]["timeline_start_frame"] > first.timing_spans_json[0]["timeline_end_frame"]
    assert job.status is TranscriptIngestionJobStatus.queued

    transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        action="pause", now=now + timedelta(seconds=7),
    )
    resumed = transition_capture(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        action="resume", now=now + timedelta(seconds=8),
    )
    resumed["controller_epoch"] = started["controller_epoch"]
    control = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == room["meeting_id"],
    ))
    assert control.recording_started_at == now + timedelta(seconds=8)
    _seed_clock_anchors(
        db_session, owner, room, source_id, resumed,
        now + timedelta(seconds=6, milliseconds=200),
    )
    db_session.commit()

    with pytest.raises(AppError) as overlap:
        _accept(
            db_session, owner, room, source_id, resumed, b"\x62\x00" * 16_000,
            offset=0, timeline_start=0, require_verified_timing=True,
            now=now + timedelta(seconds=10),
        )
    assert overlap.value.code == "mdt_capture_sample_overlap"
    valid, _, _ = _accept(
        db_session, owner, room, source_id, resumed, b"\x62\x00" * 16_000,
        offset=16_000, timeline_start=0, require_verified_timing=True,
        now=now + timedelta(seconds=10),
    )
    assert valid.capture_epoch == resumed["capture_epoch"]
    assert valid.first_sample_offset == first.sample_count
    assert valid.timing_spans_json[0]["timeline_start_frame"] == 0
    assert valid.timing_evidence_json["status"] == "server_verified"


def test_verified_intake_rejects_spans_from_before_latest_source_mute_boundary(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="mute-boundary",
    )
    _seed_clock_anchors(db_session, owner, room, source_id, started, now)
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, host_muted=True, actor_user_id=owner.id,
        controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=4),
    )
    set_mdt_source_mute(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source_id, host_muted=False, actor_user_id=owner.id,
        controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=5),
    )
    with pytest.raises(AppError) as before_unmute:
        _accept(
            db_session, owner, room, source_id, started, b"\x71\x00" * 16_000,
            timeline_start=32_000, require_verified_timing=True,
            now=now + timedelta(seconds=8),
        )
    assert before_unmute.value.code == "mdt_capture_before_source_ready"
    assert not written

    accepted, _, _ = _accept(
        db_session, owner, room, source_id, started, b"\x72\x00" * 16_000,
        timeline_start=64_000, require_verified_timing=True,
        now=now + timedelta(seconds=9),
    )
    assert accepted.timing_evidence_json["status"] == "server_verified"
    assert datetime.fromisoformat(accepted.timing_evidence_json["source_mute_boundary"]) == now + timedelta(seconds=5)


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("malformed", "mdt_capture_clock_unverified"),
        ("tampered", "mdt_receipt_timing_integrity"),
    ],
)
def test_verified_receipt_replay_requires_well_formed_sealed_timing(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
    mutation, expected_code,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix=f"timing-replay-{mutation}",
    )
    _seed_clock_anchors(db_session, owner, room, source_id, started, now)
    pcm = b"\x73\x00" * 16_000
    spans = (TelehealthSourceSpan(0, 16_000, 32_000, 48_000),)
    receipt, _job, _ = _accept(
        db_session, owner, room, source_id, started, pcm,
        spans=spans, require_verified_timing=True, now=now + timedelta(seconds=6),
    )
    evidence = copy.deepcopy(receipt.timing_evidence_json)
    if mutation == "malformed":
        receipt.timing_evidence_json = {"version": 1, "status": "server_verified"}
    else:
        evidence["source_mute_boundary"] = "2026-12-11T16:00:02Z"
        receipt.timing_evidence_json = evidence
    db_session.commit()
    staged_count = len(written)
    with pytest.raises(AppError) as rejected:
        _accept(
            db_session, owner, room, source_id, started, pcm,
            spans=spans, require_verified_timing=True, now=now + timedelta(seconds=7),
        )
    assert rejected.value.code == expected_code
    assert len(written) == staged_count
    db_session.rollback()


def test_verified_timing_seal_cannot_be_swapped_between_same_owner_receipts(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="timing-seal-swap",
    )
    _seed_clock_anchors(db_session, owner, room, source_id, started, now)
    spans = (TelehealthSourceSpan(0, 16_000, 32_000, 48_000),)
    first_pcm, second_pcm = b"\x74\x00" * 16_000, b"\x75\x00" * 16_000
    first, _, _ = _accept(
        db_session, owner, room, source_id, started, first_pcm, spans=spans,
        require_verified_timing=True, now=now + timedelta(seconds=6),
    )
    second, _, _ = _accept(
        db_session, owner, room, source_id, started, second_pcm,
        sequence=1, offset=16_000, timeline_start=48_000,
        require_verified_timing=True, now=now + timedelta(seconds=7),
    )
    first.timing_evidence_json, second.timing_evidence_json = (
        second.timing_evidence_json, first.timing_evidence_json,
    )
    first.timing_evidence_fingerprint, second.timing_evidence_fingerprint = (
        second.timing_evidence_fingerprint, first.timing_evidence_fingerprint,
    )
    db_session.commit()
    with pytest.raises(AppError) as rejected:
        _accept(
            db_session, owner, room, source_id, started, first_pcm, spans=spans,
            require_verified_timing=True, now=now + timedelta(seconds=8),
        )
    assert rejected.value.code == "mdt_receipt_timing_integrity"
    db_session.rollback()


def test_verified_audio_receipt_does_not_cross_a_replaced_source_connection(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    from app.services.mdt_source_connections import open_mdt_source_connection

    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="replaced-audio-source",
    )
    scope = {"transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"], "source_id": source_id,
             "capture_epoch": started["capture_epoch"], "actor_user_id": owner.id,
             "controller_epoch": started["controller_epoch"]}
    first = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=1))
    original_generation = first["generation_id"]
    _seed_clock_anchors(db_session, owner, room, source_id, started, now, source_generation_id=original_generation)
    pcm = b"\x32\x00" * 16_000
    receipt, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, pcm, timeline_start=32_000,
        require_verified_timing=True, source_generation_id=original_generation, now=now + timedelta(seconds=6),
    )
    assert not duplicate
    assert receipt.timing_evidence_json["source_generation_id"] == str(original_generation)
    old_clock_scope = {**scope, "source_generation_id": original_generation}
    latest = issue_mdt_clock_challenge(db_session, **old_clock_scope, now=now + timedelta(seconds=6))
    acknowledge_mdt_clock_challenge(db_session, **old_clock_scope, challenge_id=latest, frame=64_000,
                                   now=now + timedelta(seconds=6, milliseconds=20))
    replacement = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=7))
    db_session.commit()
    assert replacement["next_sequence_no"] == 1
    assert replacement["next_sample_offset"] == 16_000

    for generation in (original_generation, replacement["generation_id"]):
        with pytest.raises(AppError) as stale:
            _accept(db_session, owner, room, source_id, started, pcm, timeline_start=32_000,
                    require_verified_timing=True, source_generation_id=generation, now=now + timedelta(seconds=8))
        assert stale.value.code == "mdt_source_generation_stale"

    with pytest.raises(AppError) as uncalibrated:
        _accept(db_session, owner, room, source_id, started, pcm, sequence=1, offset=16_000,
                timeline_start=replacement["first_timeline_frame"], require_verified_timing=True,
                source_generation_id=replacement["generation_id"], now=now + timedelta(seconds=8))
    assert uncalibrated.value.code == "mdt_capture_clock_unverified"

    floor = replacement["first_timeline_frame"]
    assert floor == 64_001
    new_clock_scope = {**scope, "source_generation_id": replacement["generation_id"]}
    challenge = issue_mdt_clock_challenge(db_session, **new_clock_scope, now=now + timedelta(seconds=8))
    with pytest.raises(AppError) as low_ack:
        acknowledge_mdt_clock_challenge(db_session, **new_clock_scope, challenge_id=challenge, frame=floor - 1,
                                       now=now + timedelta(seconds=8, milliseconds=20))
    assert low_ack.value.code == "mdt_clock_frame_conflict"
    _seed_clock_anchors(db_session, owner, room, source_id, started, now + timedelta(seconds=7),
                        first_frame=floor + 16_000, second_frame=floor + 32_000,
                        source_generation_id=replacement["generation_id"])
    with pytest.raises(AppError) as low_pcm:
        _accept(db_session, owner, room, source_id, started, pcm, sequence=1, offset=16_000,
                timeline_start=floor - 1, require_verified_timing=True,
                source_generation_id=replacement["generation_id"], now=now + timedelta(seconds=12))
    assert low_pcm.value.code == "mdt_clock_frame_conflict"


def test_pre_dispatch_credential_failure_writes_no_vault_audio_or_quota_attempt(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="credential",
    )
    monkeypatch.setattr(
        "app.services.mdt_ingestion.ensure_stt_config_credential_ready",
        lambda **_kwargs: (_ for _ in ()).throw(AppError(409, "stt_config_secret_missing", "synthetic missing credential")),
    )
    with pytest.raises(AppError) as missing:
        _accept(db_session, owner, room, source_id, started, b"\x52\x00" * 16_000,
                now=now + timedelta(seconds=2))
    assert missing.value.code == "stt_config_secret_missing"
    assert not written
    assert db_session.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.source_id == source_id,
    )) is None
    assert db_session.scalar(select(ProviderAttempt.id).where(
        ProviderAttempt.transcript_id == room["transcript_id"],
    )) is None


def test_vault_audio_write_is_compensated_if_receipt_job_quota_transaction_fails(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _config, written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix="rollback",
    )
    cleanup_refs: list[str] = []
    dispatch_task_ids = []
    from app.services.task_outbox import add_pending_task_dispatch as real_add_pending_task_dispatch

    def record_dispatch(db, **kwargs):
        dispatch = real_add_pending_task_dispatch(db, **kwargs)
        dispatch_task_ids.append(dispatch.task_id)
        return dispatch

    monkeypatch.setattr("app.services.transcripts.add_pending_task_dispatch", record_dispatch)
    monkeypatch.setattr(
        "app.services.mdt_ingestion.mark_first_content_saved",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic transactional failure")),
    )
    monkeypatch.setattr(
        "app.services.mdt_ingestion.queue_orphan_transcript_audio_after_rollback",
        lambda _db, *, secret_ref: cleanup_refs.append(secret_ref),
    )
    with pytest.raises(RuntimeError, match="synthetic transactional failure"):
        _accept(db_session, owner, room, source_id, started, b"\x63\x00" * 16_000,
                now=now + timedelta(seconds=2))
    assert len(written) == 1
    assert cleanup_refs == list(written)
    assert db_session.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.source_id == source_id,
    )) is None
    assert db_session.scalar(select(TranscriptIngestionJob.id).where(
        TranscriptIngestionJob.transcript_id == room["transcript_id"],
    )) is None
    assert db_session.scalar(select(ProviderAttempt.id).where(
        ProviderAttempt.transcript_id == room["transcript_id"],
    )) is None
    assert dispatch_task_ids
    assert all(db_session.get(TaskDispatchOutbox, task_id) is None for task_id in dispatch_task_ids)
