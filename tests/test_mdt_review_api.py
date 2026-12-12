from uuid import uuid4

from app.models import AttemptOutcome
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from tests.test_mdt_control_api import _host_setup, _path
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_transcript_review_and_exact_unicode_assignment_require_the_owner_and_current_revision(
    client, db_session, make_team, make_user,
):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner)
    transcript_id, meeting_id = room["transcript_id"], room["meeting_id"]
    speech = "A🙂 B."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=speech),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    db_session.commit()
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=transcript_id, patient_name="Synthetic A",
    )["id"]
    controller = client.post(_path(transcript_id, meeting_id)).json()
    headers = {"X-MDT-Controller-Epoch": str(controller["controller_epoch"])}
    results_url = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/transcript-results"
    result_url = f"{results_url}/{result.id}"
    assignment_url = f"{result_url}/assignment"

    page = client.get(results_url, params={"limit": 1})
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert page.json()["items"][0]["result_id"] == str(result.id)
    assert speech not in page.text
    assert client.get(results_url, params={"after": str(result.id)}).json()["items"] == []
    assert client.get(results_url, params={"after": str(uuid4())}).status_code == 404
    assert client.get(results_url, params={"limit": 51}).status_code == 422
    filtered = client.get(results_url, params={"source_id": str(source.id)})
    assert filtered.status_code == 200
    assert [item["result_id"] for item in filtered.json()["items"]] == [str(result.id)]
    other_source = str(uuid4())
    assert client.get(results_url, params={"source_id": other_source}).json()["items"] == []
    assert client.get(results_url, params={
        "source_id": other_source, "after": str(result.id),
    }).status_code == 404

    detail = client.get(result_url)
    assert detail.json()["text"] == speech
    assert detail.json()["turn_ranges"] == [{"start": 0, "end": 5}]
    assert detail.json()["ranges"] == [{"start": 0, "end": 5, "status": "needs_assignment", "patient_id": None}]
    edit = {"expected_revision": 0, "start": 1, "end": 2, "status": "assigned", "patient_id": str(patient_id)}
    assert client.patch(assignment_url, headers=headers, content=b" " * 1025).status_code == 413
    assert client.patch(assignment_url, headers=headers, json={**edit, "end": 6}).status_code == 422
    assert client.patch(assignment_url, headers=headers, json={
        **edit, "status": "no_patient_selected", "patient_id": None,
    }).status_code == 422
    saved = client.patch(assignment_url, headers=headers, json=edit)
    assert saved.status_code == 200
    assert saved.json()["revision"] == 1
    assert saved.json()["affected_patient_ids"] == [str(patient_id)]
    assert saved.json()["ranges"][1] == {"start": 1, "end": 2, "status": "assigned", "patient_id": str(patient_id)}
    assert client.get(result_url).json()["text"] == speech
    assert client.patch(assignment_url, headers=headers, json=edit).json()["error"]["code"] == "mdt_assignment_stale"

    other = make_user(team=owner.team, mfa_enabled=False, mfa_required=False)
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"email": other.email, "password": "password-1"}).status_code == 200
    assert client.get(results_url).status_code == 404
    assert client.get(result_url).status_code == 404
    assert client.patch(assignment_url, headers=headers, json=edit).status_code == 404
