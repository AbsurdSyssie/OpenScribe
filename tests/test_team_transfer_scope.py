from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.models import (
    RedactionRun, RedactionRunStatus, Transcript, TranscriptIngestionMode,
    TranscriptManualPiiEntity, TranscriptStatus, TranscriptVersion, utcnow,
)
from app.models_team_transfer import ConsultationFormerTeam
from app.services.redaction import _successful_redaction_for_version
from app.services.team_transfer_scope import move_consultation_scope
from app.services.transcripts import _create_transcript_version_from_text, set_transcript_draft_text
from app.web.transcribe_workspace import transcript_redaction_status_response


def test_transfer_preserves_history_and_requires_fresh_redaction_after_return(db_session, make_team, make_user):
    first = make_team(name="Transfer first")
    second = make_team(name="Transfer second")
    owner = make_user(email="transfer-scope@example.com", team=first)
    now = utcnow()
    transcript = Transcript(
        owner_user_id=owner.id, team_id=first.id, title="Synthetic",
        ingestion_mode=TranscriptIngestionMode.whole_file, status=TranscriptStatus.ready,
        retention_days_applied=30, retention_expires_at=now + timedelta(days=30),
    )
    db_session.add(transcript)
    db_session.flush()
    set_transcript_draft_text(db_session, transcript=transcript, plaintext="Synthetic transcript")
    version = _create_transcript_version_from_text(
        db_session, transcript=transcript, owner_user_id=owner.id, plaintext="Synthetic transcript",
    )
    db_session.flush()
    old_run = RedactionRun(id=uuid4(), transcript_id=transcript.id, transcript_version_id=version.id,
        owner_user_id=owner.id, team_id=first.id, status=RedactionRunStatus.succeeded,
        api_provider="synthetic", created_at=now - timedelta(seconds=1))
    pii = TranscriptManualPiiEntity(id=uuid4(), transcript_id=transcript.id, owner_user_id=owner.id,
        team_id=first.id, entity_type="NAME", original_value_encrypted="synthetic", normalized_value_hash="hash")
    db_session.add_all([old_run, pii])
    db_session.flush()
    assert transcript_redaction_status_response(db_session, transcript)["status"] == "succeeded"
    expiry = transcript.retention_expires_at
    move_consultation_scope(db_session, owner=owner, source_team_id=first.id, destination_team_id=second.id, now=now)
    assert transcript.team_id == second.id and pii.team_id == second.id
    assert transcript.retention_expires_at == expiry and old_run.team_id == first.id
    assert _successful_redaction_for_version(db_session, version) is None
    assert transcript_redaction_status_response(db_session, transcript)["status"] == "not_run"
    move_consultation_scope(db_session, owner=owner, source_team_id=second.id, destination_team_id=first.id, now=now + timedelta(seconds=1))
    assert _successful_redaction_for_version(db_session, version) is None
    assert transcript_redaction_status_response(db_session, transcript)["status"] == "not_run"
    assert set(db_session.scalars(select(ConsultationFormerTeam.team_id).where(
        ConsultationFormerTeam.transcript_id == transcript.id))) == {first.id, second.id}


def test_historical_split_batch_visible_only_to_owner(db_session, make_team, make_user):
    from app.models import ConsultationSplitTopicDisposition
    from app.services.consultation_split_api import read_workspace_split_batch
    from app.services.consultation_splits import create_split_analysis, create_split_batch, create_split_batch_topic

    first = make_team(name="Historical batch first")
    second = make_team(name="Historical batch second")
    owner = make_user(email="historical-batch@example.com", team=first)
    other = make_user(email="historical-other@example.com", team=second)
    transcript = Transcript(owner_user_id=owner.id, team_id=first.id, title="Synthetic",
        ingestion_mode=TranscriptIngestionMode.whole_file, status=TranscriptStatus.ready,
        retention_days_applied=30, retention_expires_at=utcnow() + timedelta(days=30))
    db_session.add(transcript)
    db_session.flush()
    analysis = create_split_analysis(db_session, owner, transcript_id=transcript.id,
        source_fingerprint="a" * 64, source_snapshot={}, candidate_template_snapshot={},
        provider_snapshot={}, proposal={})
    version = TranscriptVersion(transcript_id=transcript.id, version_no=1, text_encrypted="")
    db_session.add(version)
    db_session.flush()
    batch = create_split_batch(db_session, owner, analysis=analysis, confirmed_plan={}, clinical_snapshot={},
        source_snapshot={}, template_snapshot={}, pii_snapshot={}, provider_snapshot={}, note_options_snapshot={},
        materialization_transcript_version_id=version.id)
    create_split_batch_topic(db_session, owner, batch=batch, title="Synthetic topic", topic_order=0,
        is_primary=True, disposition=ConsultationSplitTopicDisposition.separate_note, template_snapshot={})
    db_session.flush()
    move_consultation_scope(db_session, owner=owner, source_team_id=first.id, destination_team_id=second.id, now=utcnow())
    owner.team_id = second.id
    db_session.flush()
    result = read_workspace_split_batch(db_session, owner, transcript_id=transcript.id)
    assert result.batch_id == batch.id
    assert result.submitted_tiles[0].title == "Synthetic topic"
    assert not result.can_retry_missing and not result.can_keep_available
    assert read_workspace_split_batch(db_session, other, transcript_id=transcript.id) is None


def test_destination_generation_uses_destination_selection_and_preserves_prior_note(
    db_session, make_team, make_user, make_llm_config, make_llm_selection, make_template, make_generated_document,
):
    from app.models import TemplateScope
    from app.services.templates import queue_document_generation_from_template
    from app.services.transcripts import set_transcript_draft_text

    first = make_team(name="Generation origin")
    second = make_team(name="Generation destination")
    admin = make_user(email="generation-transfer-admin@example.com", is_system_admin=True)
    owner = make_user(email="generation-transfer-owner@example.com", team=first)
    config = make_llm_config(team=second, actor=admin, has_secret=False,
                             model_name="destination-model", available_models_json=["destination-model"])
    make_llm_selection(config=config, actor=admin, model_name_override="destination-model")
    transcript = Transcript(owner_user_id=owner.id, team_id=first.id, title="Synthetic",
        ingestion_mode=TranscriptIngestionMode.whole_file, status=TranscriptStatus.ready,
        retention_days_applied=30, retention_expires_at=utcnow() + timedelta(days=30))
    db_session.add(transcript)
    db_session.flush()
    set_transcript_draft_text(db_session, transcript=transcript, plaintext="Synthetic consultation")
    version = TranscriptVersion(transcript_id=transcript.id, version_no=1, text_encrypted="")
    db_session.add(version)
    db_session.flush()
    prior = make_generated_document(owner=owner, transcript=transcript, transcript_version=version)
    template = make_template(scope=TemplateScope.user, owner=owner, actor=owner,
                             name="Synthetic", prompt_text="Write a note.")
    move_consultation_scope(db_session, owner=owner, source_team_id=first.id,
                            destination_team_id=second.id, now=utcnow())
    owner.team_id = second.id
    db_session.commit()
    new = queue_document_generation_from_template(db_session, owner, transcript_id=transcript.id, template_id=template.id)
    assert new.id != prior.id and new.team_id == second.id and new.llm_config_id == config.id
    assert db_session.get(type(prior), prior.id).team_id == first.id


def test_transferred_file_retry_uses_destination_stt_and_original_deadline(
    db_session, make_team, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    from app.models import TranscriptIngestionJob, TranscriptIngestionJobKind, TranscriptIngestionJobStatus
    from app.services.transcripts import retry_failed_audio_ingestion

    first = make_team(name="Audio retry origin")
    second = make_team(name="Audio retry destination")
    owner = make_user(email="audio-transfer-owner@example.com", team=first)
    admin = make_user(email="audio-transfer-admin@example.com", is_system_admin=True)
    config = make_stt_config(team=second, actor=admin)
    make_stt_selection(config=config, actor=owner)
    transcript = Transcript(owner_user_id=owner.id, team_id=first.id, title="Synthetic",
        ingestion_mode=TranscriptIngestionMode.whole_file, status=TranscriptStatus.ready,
        retention_days_applied=30, retention_expires_at=utcnow() + timedelta(days=30))
    db_session.add(transcript)
    db_session.flush()
    deadline = utcnow() + timedelta(hours=3)
    previous = TranscriptIngestionJob(transcript_id=transcript.id, owner_user_id=owner.id,
        team_id=first.id, job_kind=TranscriptIngestionJobKind.audio_file,
        source_filename="synthetic.wav", source_audio_vault_ref="secret:synthetic",
        source_audio_size_bytes=12, source_audio_expires_at=deadline,
        status=TranscriptIngestionJobStatus.failed)
    db_session.add(previous)
    db_session.flush()
    move_consultation_scope(db_session, owner=owner, source_team_id=first.id,
                            destination_team_id=second.id, now=utcnow())
    owner.team_id = second.id
    db_session.commit()
    monkeypatch.setattr("app.services.transcripts.read_transcript_ingestion_source_audio", lambda **_: b"synthetic")
    monkeypatch.setattr("app.services.transcripts.inspect_audio_duration_seconds", lambda **_: 1.0)
    _, job = retry_failed_audio_ingestion(db_session, owner, transcript_id=transcript.id, job_id=previous.id)
    assert job.id != previous.id and job.team_id == second.id and job.stt_config_id == config.id
    assert job.source_audio_expires_at == deadline
    assert previous.source_audio_vault_ref is None
