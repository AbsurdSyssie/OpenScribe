"""Receipt-bound MDT worker contracts with synthetic audio and STT."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.errors import AppError
from app.models import (
    AttemptOutcome, AttemptStatus, ProviderAttempt, Transcript,
    TranscriptIngestionJob, TranscriptIngestionJobStatus,
    TranscriptAudioCleanupJob,
)
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionErasedAudioRange
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_capture import create_mdt_source
from app.services.mdt_ingestion import accept_mdt_audio_chunk
from app.services.mdt_rooms import create_mdt_meeting
from app.services.telehealth_audio import TelehealthSourceSpan
from app.services.transcripts import process_transcript_ingestion_job
from app.services.stt import SttTranscriptResult
from app.models import utcnow
from app.services.vault import transcript_ingestion_source_audio_ref


def _mark_receipt_audio_erased(db, room, receipt):
    operation_id = uuid4()
    db.add(MDTContributionDeletion(
        id=operation_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="a" * 64,
    ))
    db.flush()
    db.add(MDTContributionErasedAudioRange(
        operation_id=operation_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], receipt_id=receipt.id, source_id=receipt.source_id,
        start_sample_offset=0, end_sample_offset=1,
    ))
    db.commit()


def _make_accepted(db, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix):
    owner = make_user(email=f"mdt-worker-{suffix}-{uuid4()}@example.com")
    admin = make_user(email=f"mdt-worker-admin-{suffix}-{uuid4()}@example.com", is_system_admin=True)
    config = make_stt_config(team=owner.team, actor=admin)
    make_stt_selection(config=config, actor=owner)
    room = create_mdt_meeting(db, owner, name="Synthetic worker room", meeting_date=date(2026, 12, 11))
    now = datetime.now(timezone.utc) + timedelta(seconds=10)
    controller = acquire_host_controller(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    source = create_mdt_source(
        db, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic host microphone",
        actor_user_id=owner.id, controller_epoch=controller["controller_epoch"], now=now,
    )
    started = transition_capture(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=1),
    )
    written: dict[str, bytes] = {}

    def write_audio(*, job_id, audio_bytes):
        ref = transcript_ingestion_source_audio_ref(job_id)
        written[ref] = audio_bytes
        return ref

    monkeypatch.setattr("app.services.mdt_ingestion.write_transcript_ingestion_source_audio", write_audio)
    monkeypatch.setattr("app.services.mdt_ingestion.try_publish_task_dispatch_safely", lambda _task_id: None)
    pcm = b"\x11\x00" * 16_000
    receipt, job, _ = accept_mdt_audio_chunk(
        db, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=source["source_id"], capture_epoch=started["capture_epoch"],
        sequence_no=0, first_sample_offset=0, pcm16_bytes=pcm,
        timeline_sample_rate=16_000,
        spans=(TelehealthSourceSpan(0, 16_000, 0, 16_000),),
        actor_user_id=owner.id, controller_epoch=controller["controller_epoch"],
        now=now + timedelta(seconds=2),
    )
    return owner, room, receipt, job, written


def _stub_preparation(monkeypatch, written):
    from app.services.audio import NormalizedAudio

    def read_audio(_db, job, *, legacy_audio_bytes=None):
        assert legacy_audio_bytes is None
        assert _db.in_transaction()
        return written[job.source_audio_vault_ref]

    monkeypatch.setattr("app.services.transcripts._read_queued_source_audio", read_audio)
    monkeypatch.setattr(
        "app.services.audio.normalize_audio_to_wav_16k_mono",
        lambda *, audio_bytes, source_filename: NormalizedAudio(source_filename, "audio/wav", audio_bytes),
    )
    monkeypatch.setattr("app.services.audio.enforce_whole_file_duration_limit", lambda **_kwargs: 1.0)
    monkeypatch.setattr(
        "app.services.stt.resolve_stt_snapshot_bearer_token",
        lambda _db, **_kwargs: "synthetic-bearer",
    )


def test_receipt_bound_worker_persists_result_settles_and_cleans_up_without_flat_append(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "success",
    )
    _stub_preparation(monkeypatch, written)
    calls = []

    def fake_provider(_db, **kwargs):
        calls.append(kwargs)
        assert kwargs["telehealth_timing"] is True
        assert kwargs["_resolved_bearer_token"] == "synthetic-bearer"
        assert kwargs["audio_bytes"].startswith(b"RIFF")
        return SttTranscriptResult("Synthetic dictated phrase")

    monkeypatch.setattr("app.services.stt.transcribe_with_stt_snapshot", fake_provider)
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.completed
    assert len(calls) == 1
    stored_result = db_session.scalar(select(MDTTranscriptionResult).where(
        MDTTranscriptionResult.receipt_id == receipt.id,
    ))
    assert stored_result is not None and stored_result.ingestion_job_id == job.id
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.settled
    assert attempt.outcome is AttemptOutcome.succeeded
    transcript = db_session.get(Transcript, room["transcript_id"])
    assert transcript.current_draft_text_encrypted is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None

    # Duplicate queue delivery returns the durable terminal job without a second provider call.
    replay = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert replay is not None and replay.status is TranscriptIngestionJobStatus.completed
    assert len(calls) == 1


def test_missing_receipt_never_reads_audio_or_calls_provider(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "missing",
    )
    db_session.delete(receipt)
    db_session.commit()
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("unbound MDT job read Vault audio"),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("unbound MDT job reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_erased_queued_receipt_fails_before_audio_or_provider_and_cleans_up(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "erased-queued",
    )
    _mark_receipt_audio_erased(db_session, room, receipt)
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("erased receipt read Vault audio"),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("erased receipt reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_erasure_during_provider_call_rejects_result_and_settles_submitted_attempt(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "erased-late-result",
    )
    _stub_preparation(monkeypatch, written)

    def provider(_db, **_kwargs):
        # Model a deletion committed after submission while the provider is in
        # flight. Install only its durable fence so this test also verifies
        # that publication rejection independently releases retained audio.
        _mark_receipt_audio_erased(_db, room, receipt)
        assert _db.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is not None
        return SttTranscriptResult("Synthetic speech must not be restored")

    monkeypatch.setattr("app.services.stt.transcribe_with_stt_snapshot", provider)
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    # Public diagnostics stay allowlisted; cleanup must use the original
    # rejection reason rather than this deliberately generic safe code.
    assert result.error_code == "ingestion_failed"
    assert db_session.scalar(select(MDTTranscriptionResult.id).where(
        MDTTranscriptionResult.receipt_id == receipt.id,
    )) is None
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.settled
    assert attempt.outcome is AttemptOutcome.unknown
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_receipt_timing_seal_mismatch_fails_before_audio_or_provider(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "timing-seal",
    )
    receipt.request_fingerprint = "f" * 64
    db_session.commit()
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("unsealed timing binding read Vault audio"),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("unsealed timing binding reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_expiry_during_preparation_cancels_reservation_before_provider_call(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "expiry-race",
    )
    _stub_preparation(monkeypatch, written)
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("expired MDT audio was read from Vault"),
    )

    def expire_before_claim(_db, **_kwargs):
        current = db_session.get(TranscriptIngestionJob, job.id)
        current.source_audio_expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        return "synthetic-bearer"

    monkeypatch.setattr("app.services.stt.resolve_stt_snapshot_bearer_token", expire_before_claim)
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("expired MDT audio reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_pre_dispatch_failure_cannot_overwrite_a_concurrent_claim(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "claim-race",
    )
    _stub_preparation(monkeypatch, written)

    def another_worker_claimed(_db, **_kwargs):
        from app.services.mdt_ingestion_worker import (
            _binding_from_bundle, _claim_mdt_job, _load_config_identity,
            _locked_bundle, _provider_snapshot,
        )

        current = db_session.get(TranscriptIngestionJob, job.id)
        bundle = _locked_bundle(db_session, job_id=job.id)
        config_row = _load_config_identity(
            db_session, config_id=current.stt_config_id, team_id=current.team_id,
        )
        assert bundle is not None and config_row is not None
        _, credential_identity = config_row
        binding = _binding_from_bundle(bundle)
        claim = _claim_mdt_job(
            db_session, job_id=job.id, expected_attempt=current.active_attempt_number,
            expected_owner_id=current.owner_user_id, expected_team_id=current.team_id,
            expected_config_id=current.stt_config_id,
            expected_provider_snapshot=_provider_snapshot(current),
            expected_binding=binding, expected_credential_identity=credential_identity,
        )
        assert claim is not None and not isinstance(claim, TranscriptIngestionJob)
        raise AppError(503, "stt_unavailable", "synthetic reversible preparation failure")

    monkeypatch.setattr("app.services.stt.resolve_stt_snapshot_bearer_token", another_worker_claimed)
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("pre-dispatch loser called provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.processing
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.submitted


def test_source_loss_during_provider_call_settles_unknown_and_cleans_staged_audio(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "source-loss",
    )
    _stub_preparation(monkeypatch, written)

    def source_disappears(_db, **_kwargs):
        db_session.delete(db_session.get(MDTSource, receipt.source_id))
        db_session.commit()
        return SttTranscriptResult("Synthetic late response")

    monkeypatch.setattr("app.services.stt.transcribe_with_stt_snapshot", source_disappears)
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.settled
    assert attempt.outcome is AttemptOutcome.unknown
    assert db_session.scalar(select(MDTTranscriptionResult.id).where(
        MDTTranscriptionResult.ingestion_job_id == job.id,
    )) is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


@pytest.mark.parametrize("variant", ["fingerprint", "sample_count", "sample_rate"])
def test_vault_wav_must_match_the_keyed_receipt_fingerprint_before_claim(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
    variant,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "fingerprint-mismatch",
    )
    _stub_preparation(monkeypatch, written)
    canonical = written[job.source_audio_vault_ref]
    if variant == "fingerprint":
        mutated = canonical[:44] + (b"\x12\x00" * 16_000)
    elif variant == "sample_count":
        mutated = canonical[:40] + (15_999).to_bytes(4, "little") + canonical[44:]
    else:
        mutated = canonical[:24] + (8_000).to_bytes(4, "little") + canonical[28:]
    written[job.source_audio_vault_ref] = mutated
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("audio differing from receipt reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


def test_credential_identity_change_between_resolution_and_claim_is_fenced(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "credential-change",
    )
    _stub_preparation(monkeypatch, written)

    def rotate_reference(_db, **_kwargs):
        # Load the actual team config model while keeping the synthetic secret opaque.
        from app.models import TeamSttConfig
        config = db_session.get(TeamSttConfig, job.stt_config_id)
        config.vault_secret_ref = "secret:synthetic-rotated-reference"
        config.credential_fingerprint = "synthetic-rotated-fingerprint"
        db_session.commit()
        return "synthetic-bearer"

    monkeypatch.setattr("app.services.stt.resolve_stt_snapshot_bearer_token", rotate_reference)
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("audio was read after credential identity changed"),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("changed credential identity reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.cancelled


def test_audio_ref_swap_before_locked_vault_read_fails_without_sensitive_diagnostic(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "audio-ref-swap",
    )
    _stub_preparation(monkeypatch, written)
    original_ref = job.source_audio_vault_ref
    swapped_ref = "secret:synthetic-concurrent-audio-ref"
    diagnostics = []

    def swap_ref_during_credential_resolution(_db, **_kwargs):
        current = db_session.get(TranscriptIngestionJob, job.id)
        current.source_audio_vault_ref = swapped_ref
        db_session.commit()
        return "synthetic-bearer"

    monkeypatch.setattr(
        "app.services.stt.resolve_stt_snapshot_bearer_token",
        swap_ref_during_credential_resolution,
    )
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("swapped Vault ref was read"),
    )
    monkeypatch.setattr(
        "app.services.transcripts._log_ingestion_failure",
        lambda **kwargs: diagnostics.append(kwargs),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("swapped Vault ref reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    assert all(original_ref not in repr(entry) and swapped_ref not in repr(entry) for entry in diagnostics)
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    queued_refs = set(db_session.scalars(select(TranscriptAudioCleanupJob.secret_ref)))
    assert original_ref in queued_refs and swapped_ref not in queued_refs


def test_preexisting_noncanonical_audio_ref_fails_before_read_and_provider(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "noncanonical-ref",
    )
    canonical_ref = transcript_ingestion_source_audio_ref(job.id)
    noncanonical_ref = "secret:synthetic-other-audio-ref"
    job.source_audio_vault_ref = noncanonical_ref
    db_session.commit()
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("noncanonical MDT Vault ref was read"),
    )
    monkeypatch.setattr(
        "app.services.stt.transcribe_with_stt_snapshot",
        lambda *_args, **_kwargs: pytest.fail("noncanonical MDT Vault ref reached provider"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    queued_refs = set(db_session.scalars(select(TranscriptAudioCleanupJob.secret_ref)))
    assert canonical_ref in queued_refs and noncanonical_ref not in queued_refs
    assert set(written) == {canonical_ref}


def test_queued_mdt_job_without_reservation_fails_and_cleans_audio(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "missing-attempt",
    )
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    db_session.delete(attempt)
    db_session.commit()
    monkeypatch.setattr(
        "app.services.transcripts._read_queued_source_audio",
        lambda *_args, **_kwargs: pytest.fail("job without quota reservation read audio"),
    )
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    assert db_session.get(TranscriptIngestionJob, job.id).source_audio_vault_ref is None
    assert db_session.scalar(select(TranscriptAudioCleanupJob.id).where(
        TranscriptAudioCleanupJob.secret_ref.in_(list(written)),
    )) is not None


@pytest.mark.parametrize(
    ("provider_status", "expected_outcome"),
    [(503, AttemptOutcome.unknown), (400, AttemptOutcome.failed)],
)
def test_provider_failure_settlement_matches_ordinary_ambiguous_status_rules(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
    provider_status, expected_outcome,
):
    _owner, _room, _receipt, job, written = _make_accepted(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        f"provider-error-{provider_status}",
    )
    _stub_preparation(monkeypatch, written)

    def fake_provider(_db, **_kwargs):
        raise AppError(
            502, "stt_request_failed", "Synthetic provider failure",
            {"provider_status_code": provider_status},
        )

    monkeypatch.setattr("app.services.stt.transcribe_with_stt_snapshot", fake_provider)
    result = process_transcript_ingestion_job(db_session, job_id=job.id, dispatch_sequence=1)
    assert result is not None and result.status is TranscriptIngestionJobStatus.failed
    attempt = db_session.scalar(select(ProviderAttempt).where(
        ProviderAttempt.transcript_ingestion_job_id == job.id,
    ))
    assert attempt is not None and attempt.status is AttemptStatus.settled
    assert attempt.outcome is expected_outcome
