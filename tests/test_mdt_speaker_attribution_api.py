from uuid import uuid4

from app.models import AttemptOutcome
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.quotas import settle_provider_attempt_audio
from app.services.stt import SttSpeakerTurn, SttTranscriptResult
from tests.test_mdt_control_api import _host_setup
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_speaker_attribution_patch_uses_csrf_epoch_and_returns_effective_projection(
    client, db_session, make_team, make_user,
):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner, diarization_enabled=True)
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=SttTranscriptResult(
            "Hi there", turns=(SttSpeakerTurn("Hi there", "speaker-1", 0, 300),),
        )),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()

    transcript_id, meeting_id = room["transcript_id"], room["meeting_id"]
    controller = client.post(f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/host-control").json()
    headers = {"X-MDT-Controller-Epoch": str(controller["controller_epoch"])}
    roster_url = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/sources/{source.id}/roster"
    roster_response = client.post(roster_url, headers=headers, json={"display_name": "Ada"})
    assert roster_response.status_code == 200
    assert roster_response.json()["display_name"] == "Ada"
    roster_id = roster_response.json()["roster_entry_id"]
    bad_link = client.post(roster_url, headers=headers, json={
        "display_name": "Unknown", "waiting_entry_id": str(uuid4()),
    })
    assert bad_link.status_code == 422
    url = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results/{result.id}/speaker-attribution"
    detail_url = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results/{result.id}"
    body = {
        "expected_attribution_revision": 0, "expected_assignment_revision": 0,
        "action": "map_speaker", "speaker_id": "speaker-1", "roster_entry_id": roster_id,
    }

    no_csrf = client.patch(url, headers={**headers, "X-CSRF-Token": "invalid"}, json=body)
    assert no_csrf.status_code == 403
    wrong_epoch = client.patch(url, headers={
        **headers, "X-MDT-Controller-Epoch": str(int(headers["X-MDT-Controller-Epoch"]) + 1),
    }, json=body)
    assert wrong_epoch.status_code in {403, 409}
    extra = client.patch(url, headers=headers, json={**body, "start": 0})
    assert extra.status_code == 422
    saved = client.patch(url, headers=headers, json=body)
    assert saved.status_code == 200
    assert saved.json()["attribution_revision"] == 1
    assert saved.json()["speaker_turns"][0]["effective_display_name"] == "Ada"
    detail = client.get(detail_url)
    assert detail.status_code == 200
    assert detail.json()["attribution_scope"] == {
        "kind": "receipt", "source_id": str(source.id), "receipt_id": str(receipt.id),
        "capture_epoch": 1,
    }
