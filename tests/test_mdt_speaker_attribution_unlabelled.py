"""Manual attribution stays separate from absent provider diarisation."""
from uuid import uuid4

from app.models import AttemptOutcome
from app.models_mdt_speaker_attribution import MDTResultSpeakerAttribution
from app.services.mdt_capture import append_mdt_source_roster_entry
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_results import persist_mdt_transcription_result, read_mdt_transcription_result
from app.services.mdt_speaker_attributions import update_mdt_speaker_attribution
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_manual_unlabelled_turn_override_does_not_claim_provider_diarisation(db_session, make_user):
    owner = make_user(email=f"mdt-unlabelled-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result="Hello"),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    attendee = append_mdt_source_roster_entry(
        db_session, actor_user_id=owner.id, **scope, source_id=source.id,
        controller_epoch=epoch, display_name="Synthetic attendee",
    )
    saved = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=0,
        expected_assignment_revision=0, action="set_turn_override", start=0, end=5,
        roster_entry_id=attendee["roster_entry_id"],
    )
    assert saved["speaker_scope"] is None
    assert saved["attribution_scope"]["receipt_id"] == receipt.id
    assert saved["speaker_mappings"] == []
    assert saved["speaker_turns"][0]["speaker_id"] is None
    assert saved["speaker_turns"][0]["effective_display_name"] == "Synthetic attendee"
    assert saved["speaker_turns"][0]["attribution_kind"] == "override"
    assert saved["revision"] == 0

    cleared = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=1,
        expected_assignment_revision=0, action="clear_turn_override", start=0, end=5,
    )
    assert cleared["attribution_revision"] == 2
    assert cleared["speaker_turns"][0]["effective_roster_entry_id"] is None
    assert cleared["speaker_turns"][0]["attribution_kind"] == "unassigned"
    assert db_session.get(MDTResultSpeakerAttribution, result.id).revision == 2
    canonical = read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )
    assert canonical["text"] == "Hello"
    assert canonical["speaker_scope"] is None
    assert canonical["turns"][0]["speaker_id"] is None
