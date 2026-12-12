from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.errors import AppError
from app.main import app
from app.models import GeneratedDocument, GeneratedDocumentStatus, Transcript, utcnow
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.routes.mdt_access_api import BROWSER_COOKIE, GUEST_COOKIE
from app.services.mdt_access import authorize_guest, revoke_participant
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_draft_review import list_ready_mdt_patient_drafts, read_ready_mdt_patient_draft
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient
from app.services.templates import set_generated_document_text
from tests.test_mdt_access import _admit_guest
from tests.test_mdt_control_api import _host_setup


def _draft(db, owner, room, patient_id, version, text, *, ready=True):
    root = db.get(Transcript, room["transcript_id"])
    snapshot = MDTPatientSourceSnapshot(
        id=uuid4(), transcript_id=root.id, meeting_id=room["meeting_id"],
        patient_id=patient_id, source_revision=version, source_fingerprint="a" * 64,
    )
    db.add(snapshot)
    db.flush()
    document = GeneratedDocument(
        id=uuid4(), owner_user_id=owner.id, team_id=owner.team_id, transcript_id=root.id,
        mdt_patient_source_snapshot_id=snapshot.id, source_template_name="Synthetic template",
        title="Synthetic draft", status=GeneratedDocumentStatus.ready if ready else GeneratedDocumentStatus.queued,
        retention_expires_at=root.retention_expires_at, completed_at=utcnow() if ready else None,
        prompt_snapshot_text="Synthetic private prompt",
    )
    set_generated_document_text(db, document=document, field="original_output_text_encrypted", plaintext=text)
    set_generated_document_text(db, document=document, field="edited_output_text_encrypted", plaintext="")
    db.add(document)
    db.flush()
    return document.id


def test_mdt_draft_readers_only_receive_ready_versions_for_the_requested_patient(db_session, make_user):
    owner = make_user()
    room = create_mdt_meeting(db_session, owner, name="Synthetic meeting", meeting_date=utcnow().date())
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    acquire_host_controller(db_session, actor_user_id=owner.id, **keys)
    patient_a, patient_b = [add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name=name,
    )["id"] for name in ("Synthetic A", "Synthetic B")]
    a1 = _draft(db_session, owner, room, patient_a, 1, "Synthetic version A1")
    b1 = _draft(db_session, owner, room, patient_b, 1, "Synthetic version B1")
    a2 = _draft(db_session, owner, room, patient_a, 3, "Synthetic version A3")
    queued = _draft(db_session, owner, room, patient_a, 4, "Synthetic pending text", ready=False)
    db_session.commit()

    waiting, grant = _admit_guest(db_session, owner, room, display_name="Synthetic guest", browser="synthetic-review-browser")
    db_session.commit()
    guest = authorize_guest(db_session, selector=grant.selector, token=grant.token,
                            browser_binding="synthetic-review-browser", **keys)
    first = list_ready_mdt_patient_drafts(db_session, guest=guest, patient_id=patient_a, limit=1, **keys)
    assert [item["id"] for item in first["items"]] == [a2]
    assert first["next_cursor"] == a2
    assert "text" not in first["items"][0]
    second = list_ready_mdt_patient_drafts(db_session, guest=guest, patient_id=patient_a, after=a2, limit=1, **keys)
    assert [item["id"] for item in second["items"]] == [a1]
    assert second["next_cursor"] is None
    detail = read_ready_mdt_patient_draft(db_session, guest=guest, patient_id=patient_a, draft_id=a2, **keys)
    assert detail["text"] == "Synthetic version A3"
    assert set(detail) == {
        "id", "version", "completed_at", "edited_at", "removed_participant_source",
        "source_changed", "patient_assignment_changed", "source_status_unknown", "contribution_deleted", "text", "sections",
        "recording_coverage_status_unknown", "recording_coverage_warnings", "recording_coverage_warnings_truncated",
    }
    for forbidden in (b1, queued):
        with pytest.raises(AppError) as denied:
            read_ready_mdt_patient_draft(db_session, guest=guest, patient_id=patient_a, draft_id=forbidden, **keys)
        assert denied.value.code == "mdt_draft_unavailable"

    revoke_participant(db_session, actor_user_id=owner.id, waiting_entry_id=waiting.waiting_entry_id, **keys)
    db_session.commit()
    with pytest.raises(AppError):
        read_ready_mdt_patient_draft(db_session, guest=guest, patient_id=patient_a, draft_id=a2, **keys)
    assert read_ready_mdt_patient_draft(db_session, owner=owner, patient_id=patient_b, draft_id=b1,
                                      **keys)["text"] == "Synthetic version B1"


def test_draft_http_discloses_clipboard_identity_only_to_host_and_binds_it_to_the_draft(
    client, db_session, make_team, make_user,
):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room = create_mdt_meeting(db_session, owner, name="Synthetic meeting", meeting_date=utcnow().date())
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **keys)["controller_epoch"]
    first = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                            patient_name="Synthetic patient A", hospital_id="TEST-1",
                            nhs_number="9990000018", date_of_birth=date(1980, 4, 3))["id"]
    second = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                             patient_name="Synthetic patient B")["id"]
    document = _draft(db_session, owner, room, first, 1, "Synthetic reviewed draft body")
    other_document = _draft(db_session, owner, room, second, 1, "Synthetic reviewed second draft")
    _waiting, grant = _admit_guest(db_session, owner, room, display_name="Synthetic attendee", browser="synthetic-browser")
    db_session.commit()
    base = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/patients"
    draft_path = f"{first}/drafts/{document}"

    copied = client.get(f"{base}/{draft_path}/clipboard")
    assert copied.status_code == 200
    assert copied.headers["cache-control"] == "no-store"
    assert copied.json() == {
        "draft_id": str(document), "patient_id": str(first),
        "text": "Patient: Synthetic patient A\nHospital ID: TEST-1\nNHS number: 9990000018\n"
                "Date of birth: 1980-04-03\n\nSynthetic reviewed draft body",
    }
    assert client.get(f"{base}/{second}/drafts/{document}/clipboard").status_code == 404

    guest_base = base.replace("/api/v1/mdt/meetings/", "/api/v1/mdt/access/meetings/")
    guest_client = TestClient(app)
    assert guest_client.get(f"{guest_base}/{draft_path}").status_code == 401
    guest_client.cookies.set(GUEST_COOKIE, f"{grant.selector}.{grant.token}")
    guest_client.cookies.set(BROWSER_COOKIE, "synthetic-browser")
    admitted = guest_client.get(f"{guest_base}/{draft_path}")
    assert admitted.status_code == 200
    assert admitted.headers["cache-control"] == "no-store"
    assert admitted.json()["text"] == "Synthetic reviewed draft body"
    assert "Synthetic private prompt" not in admitted.text
    assert guest_client.get(f"{guest_base}/{draft_path}/clipboard").status_code == 404
    assert guest_client.get(f"{base}/{draft_path}/clipboard").status_code == 401
    assert client.get(f"/api/v1/transcripts/{room['transcript_id']}/generated-documents").status_code == 404
    assert client.post(f"/api/v1/generated-documents/{document}/regenerate", json={}).status_code == 404

    select_mdt_patient(db_session, actor_user_id=owner.id, controller_epoch=epoch,
                       selected_patient_id=first, **keys)
    transition_capture(db_session, actor_user_id=owner.id, controller_epoch=epoch, action="start", **keys)
    for suffix in ("", f"/{other_document}", f"/{other_document}/clipboard"):
        denied = client.get(f"{base}/{second}/drafts{suffix}")
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "mdt_patient_workspace_locked"
    assert guest_client.get(f"{guest_base}/{second}/drafts/{other_document}").status_code == 200
