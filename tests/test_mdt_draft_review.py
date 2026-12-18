from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.errors import AppError
from app.main import app
from app.models import AttemptOutcome, GeneratedDocument, GeneratedDocumentStatus, Transcript, utcnow
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_control import MDTControlState
from app.routes.mdt_access_api import BROWSER_COOKIE, GUEST_COOKIE
from app.services.mdt_access import authorize_guest, revoke_participant
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_control import close_mdt_meeting
from app.services.mdt_draft_review import list_ready_mdt_patient_drafts, read_ready_mdt_patient_draft
from app.services.mdt_draft_review import (
    acknowledge_mdt_draft_copied, mark_mdt_draft_reviewed, mdt_review_closure_summary,
)
from app.services.mdt_draft_edit import update_mdt_draft_content
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.quotas import settle_provider_attempt_audio
from app.services.mdt_snapshots import create_mdt_patient_source_snapshot
from app.services.mdt_timeline import select_mdt_patient
from app.services.templates import set_generated_document_text
from tests.test_mdt_access import _admit_guest
from tests.test_mdt_control_api import _host_setup
from tests.test_mdt_results import _accepted_receipt, _persist_args


def _draft(db, owner, room, patient_id, version, text, *, ready=True):
    patient_id = UUID(str(patient_id))
    scope = {
        "transcript_id": UUID(str(room["transcript_id"])),
        "meeting_id": UUID(str(room["meeting_id"])),
    }
    root = db.get(Transcript, scope["transcript_id"])
    source = db.query(MDTSource).filter_by(meeting_id=scope["meeting_id"], source_kind="host").first()
    source_room, source, receipt, job, attempt = _accepted_receipt(
        db, owner, room=scope, source=source,
        sequence_no=db.query(MDTAudioReceipt).filter_by(source_id=source.id).count() if source else 0,
    )
    source_text = f"Synthetic source for draft version {version}."
    result, _ = persist_mdt_transcription_result(
        db, **_persist_args(source_room, source, receipt, job, result=source_text),
    )
    settle_provider_attempt_audio(
        db, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    control = db.query(MDTControlState).filter_by(meeting_id=scope["meeting_id"]).one_or_none()
    epoch = (
        control.controller_epoch
        if control is not None and control.host_lease_expires_at is not None
        and control.host_lease_expires_at > utcnow()
        else acquire_host_controller(db, actor_user_id=owner.id, **scope)["controller_epoch"]
    )
    select_mdt_patient(
        db, actor_user_id=owner.id, **scope, controller_epoch=epoch,
        selected_patient_id=patient_id,
    )
    reassign_mdt_text_range(
        db, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, start=0, end=len(source_text),
        new_label=patient_id, expected_revision=0,
    )
    snapshot = create_mdt_patient_source_snapshot(
        db, actor_user_id=owner.id, transcript_id=root.id,
        meeting_id=scope["meeting_id"], patient_id=patient_id,
    )
    document = GeneratedDocument(
        id=uuid4(), owner_user_id=owner.id, team_id=owner.team_id, transcript_id=root.id,
        mdt_patient_source_snapshot_id=snapshot["id"], source_template_name="Synthetic template",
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
        "content_revision", "owner_reviewed", "owner_copied", "updated_since_last_copied",
        "generation_warning", "attribution_warning", "attribution_revision", "unknown_speaker_count",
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


def test_review_and_copy_markers_bind_to_current_content_revision(db_session, make_user):
    owner = make_user()
    room = create_mdt_meeting(db_session, owner, name="Synthetic marker meeting", meeting_date=utcnow().date())
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **keys)["controller_epoch"]
    patient_id = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                 patient_name="Synthetic marker patient")["id"]
    draft_id = _draft(db_session, owner, room, patient_id, 1, "Synthetic marker draft")
    db_session.commit()

    reviewed = mark_mdt_draft_reviewed(
        db_session, owner=owner, **keys, patient_id=patient_id,
        draft_id=draft_id, expected_content_revision=1,
    )
    copied = acknowledge_mdt_draft_copied(
        db_session, owner=owner, **keys, patient_id=patient_id,
        draft_id=draft_id, expected_content_revision=1,
    )
    assert reviewed["owner_reviewed"] is True
    assert copied["owner_copied"] is True
    db_session.commit()
    document = db_session.get(GeneratedDocument, draft_id)
    update_mdt_draft_content(
        db_session, owner=owner, **keys, patient_id=patient_id, draft_id=draft_id,
        controller_epoch=epoch, expected_updated_at=document.updated_at,
        edited_output_text="Synthetic edited marker draft", sections=None,
    )

    page = list_ready_mdt_patient_drafts(
        db_session, owner=owner, **keys, patient_id=patient_id,
    )
    item = page["items"][0]
    assert item["content_revision"] == 2
    assert item["owner_reviewed"] is False
    assert item["owner_copied"] is False
    assert item["updated_since_last_copied"] is True
    with pytest.raises(AppError) as stale:
        mark_mdt_draft_reviewed(
            db_session, owner=owner, **keys, patient_id=patient_id,
            draft_id=draft_id, expected_content_revision=1,
        )
    assert stale.value.code == "mdt_draft_stale"


def test_revision_markers_and_closed_owner_review_endpoints(client, db_session, make_team, make_user):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room = create_mdt_meeting(db_session, owner, name="Synthetic closed review", meeting_date=utcnow().date())
    keys = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **keys)["controller_epoch"]
    patient_id = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                 patient_name="Synthetic closed patient")["id"]
    draft_id = _draft(db_session, owner, room, patient_id, 1, "Synthetic closed draft")
    db_session.commit()
    close_mdt_meeting(db_session, actor_user_id=owner.id, controller_epoch=epoch, **keys)

    base = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/patients/{patient_id}/drafts/{draft_id}"
    reviewed = client.post(f"{base}/reviewed", json={"expected_content_revision": 1})
    assert reviewed.status_code == 200
    assert reviewed.json()["owner_reviewed"] is True
    copied = client.post(f"{base}/copied", json={"expected_content_revision": 1})
    assert copied.status_code == 200
    clipboard = client.get(f"{base}/clipboard", params={"expected_content_revision": 1})
    assert clipboard.status_code == 200
    assert clipboard.json()["content_revision"] == 1

    closed_edit = client.patch(f"{base}/closed-edit", json={
        "expected_updated_at": db_session.get(GeneratedDocument, draft_id).updated_at.isoformat(),
        "edited_output_text": "Synthetic closed edit",
    })
    assert closed_edit.status_code == 200
    assert client.get(f"{base}/clipboard", params={"expected_content_revision": 1}).json()["error"]["code"] == "mdt_draft_stale"
    detail = client.get(f"{base}")
    assert detail.status_code == 200
    assert detail.json()["content_revision"] == 2
    assert detail.json()["owner_reviewed"] is False
    assert detail.json()["owner_copied"] is False
    assert detail.json()["updated_since_last_copied"] is True


def test_review_closure_summary_counts_drafts_and_deadline_without_content(db_session, make_user):
    owner = make_user()
    room = create_mdt_meeting(db_session, owner, name="Synthetic summary meeting", meeting_date=utcnow().date())
    patient_id = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                 patient_name="Synthetic summary patient")["id"]
    _draft(db_session, owner, room, patient_id, 1, "Synthetic ready summary draft")
    _draft(db_session, owner, room, patient_id, 2, "Synthetic queued summary draft", ready=False)
    db_session.commit()

    summary = mdt_review_closure_summary(
        db_session, owner=owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    assert summary == {
        "meeting_id": room["meeting_id"],
        "retention_expires_at": room["retention_expires_at"],
        "review_outstanding": 1,
        "copying_outstanding": 1,
        "generation_in_progress": 1,
        "attribution_warnings": 1,
    }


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

    copied = client.get(f"{base}/{draft_path}/clipboard", params={"expected_content_revision": 1})
    assert copied.status_code == 200
    assert copied.headers["cache-control"] == "no-store"
    assert copied.json() == {
        "draft_id": str(document), "patient_id": str(first),
        "content_revision": 1,
        "text": "Patient: Synthetic patient A\nHospital ID: TEST-1\nNHS number: 9990000018\n"
                "Date of birth: 1980-04-03\n\nSynthetic reviewed draft body",
    }
    assert client.get(
        f"{base}/{second}/drafts/{document}/clipboard",
        params={"expected_content_revision": 1},
    ).status_code == 404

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
        params = {"expected_content_revision": 1} if suffix.endswith("/clipboard") else None
        denied = client.get(f"{base}/{second}/drafts{suffix}", params=params)
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "mdt_patient_workspace_locked"
    assert guest_client.get(f"{guest_base}/{second}/drafts/{other_document}").status_code == 200
