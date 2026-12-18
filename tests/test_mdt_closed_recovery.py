"""Closed-room incomplete generation stays explicit and owner-only."""
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.errors import AppError
from app.models import AttemptOutcome, TemplateMode, TemplateScope, Transcript, TranscriptIngestionJobStatus, utcnow
from app.models_mdt import MDTMeeting
from app.models_mdt_automation import MDTGenerationIntent
from app.services.mdt_control import close_mdt_meeting, open_mdt_meeting
from app.services.mdt_generation import queue_mdt_patient_draft
from app.services.mdt_generation_preferences import set_mdt_meeting_default_template
from app.services.mdt_generation_automation import incomplete_generation_switch_revision
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient
from app.services.quotas import settle_provider_attempt_audio
from app.routes.mdt_access_api import BROWSER_COOKIE, GUEST_COOKIE
from app.routes.mdt_generation_api import ClosedPatientDraftRequest
from tests.test_mdt_access_api import (
    _create_guest_invitation, _create_room_with_controller, _guest_bootstrap,
    _guest_headers, _guest_join, _host_setup,
)
from tests.test_mdt_api import _unsafe_headers
from tests.test_mdt_results import _accepted_receipt, _persist_args


def test_closed_incomplete_request_requires_revision_and_explicit_confirmation():
    ClosedPatientDraftRequest.model_validate({})
    ClosedPatientDraftRequest.model_validate({
        "expected_switch_revision": 7, "confirm_incomplete": True,
    })
    for payload in (
        {"expected_switch_revision": 7},
        {"confirm_incomplete": True},
        {"expected_switch_revision": 7, "confirm_incomplete": False},
        {"expected_switch_revision": 0, "confirm_incomplete": True},
        {"expected_switch_revision": 7, "confirm_incomplete": True, "patient_id": str(uuid4())},
    ):
        with pytest.raises(ValidationError):
            ClosedPatientDraftRequest.model_validate(payload)


def test_closed_incomplete_generation_uses_owner_followup_without_live_controller(
    client, db_session, make_team, make_user, monkeypatch,
):
    owner = _host_setup(client, db_session, make_user, make_team)
    room, epoch, patient = _create_room_with_controller(client, owner)
    invitation, token, _invitation_id = _create_guest_invitation(client, room, epoch)

    guest = TestClient(app)
    guest_csrf = _guest_bootstrap(guest)
    assert _guest_join(guest, room, invitation, token, guest_csrf).status_code == 200
    waiting_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
    waiting_id = client.get(waiting_path).json()["items"][0]["waiting_entry_id"]
    approved = client.post(
        f"{waiting_path}/{waiting_id}/approve",
        headers={"X-MDT-Controller-Epoch": str(epoch)},
    )
    assert approved.status_code == 200
    assert guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=_guest_headers(guest, guest_csrf),
    ).status_code == 200

    close_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/close"
    closed = client.post(close_path, headers={
        **_unsafe_headers(client), "X-MDT-Controller-Epoch": str(epoch),
    })
    assert closed.status_code == 200
    assert closed.json()["room_status"] == "closed"

    calls = []
    draft_id = uuid4()

    def queue(db, actor, **kwargs):
        calls.append((actor.id, kwargs))
        return SimpleNamespace(id=draft_id, celery_task_id=None)

    monkeypatch.setattr("app.routes.mdt_generation_api.queue_mdt_patient_draft", queue)
    route = (
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}"
        f"/patients/{patient['id']}/closed-generate"
    )
    invalid = client.post(route, headers=_unsafe_headers(client), json={"confirm_incomplete": True})
    assert invalid.status_code == 422
    assert calls == []

    response = client.post(route, headers=_unsafe_headers(client), json={
        "expected_switch_revision": 1,
        "confirm_incomplete": True,
    })
    assert response.status_code == 202
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "meeting_id": room["meeting_id"], "patient_id": patient["id"],
        "draft_id": str(draft_id), "status": "queued",
    }
    actor_id, options = calls[0]
    assert actor_id == owner.id
    assert options["controller_epoch"] is None
    assert options["closed_owner_followup"] is True
    assert options["confirmed_incomplete"] is True
    assert options["expected_switch_revision"] == 1

    guest_response = guest.post(route, headers=_guest_headers(guest, guest_csrf), json={
        "expected_switch_revision": 1, "confirm_incomplete": True,
    })
    assert guest_response.status_code == 401
    assert len(calls) == 1
    assert guest.cookies.get(GUEST_COOKIE) and guest.cookies.get(BROWSER_COOKIE)


def test_closed_incomplete_generation_rechecks_scope_and_persists_warning(
    db_session, make_team, make_user, make_llm_config, make_llm_selection,
    make_template, monkeypatch,
):
    team = make_team(name=f"MDT closed recovery team {uuid4()}")
    admin = make_user(email=f"mdt-closed-recovery-admin-{uuid4()}@example.com", is_system_admin=True)
    owner = make_user(email=f"mdt-closed-recovery-owner-{uuid4()}@example.com", team=team)
    config = make_llm_config(
        team=team, actor=admin, has_secret=False,
        available_models_json=["synthetic-writing-model"],
    )
    make_llm_selection(config=config, actor=admin, model_name_override="synthetic-writing-model")
    template = make_template(
        scope=TemplateScope.user, owner=owner, actor=owner,
        name="Synthetic closed recovery template", prompt_text="Use only assigned speech.",
        mode=TemplateMode.freeform,
    )

    room = create_mdt_meeting(
        db_session, owner, name="Synthetic closed recovery", meeting_date=date(2026, 12, 18),
    )
    patient_id = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"],
        patient_name="Synthetic recovery patient",
    )["id"]
    control = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    epoch = control["controller_epoch"]
    set_mdt_meeting_default_template(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch, template_id=template.id,
    )
    first_selection = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        selected_patient_id=patient_id, expected_revision=0,
    )
    departing = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
        selected_patient_id=None, expected_revision=first_selection["revision"],
    )
    intent = db_session.query(MDTGenerationIntent).filter_by(
        meeting_id=room["meeting_id"], patient_id=patient_id,
    ).one()
    assert departing["undo_switch_revision"] == intent.switch_revision

    source_room, source, receipt, job, attempt = _accepted_receipt(
        db_session, owner, room=room,
    )
    assigned_text = "Synthetic assigned speech for partial draft."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(source_room, source, receipt, job, result=assigned_text),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    _second_room, _second_source, _second_receipt, failed_job, _failed_attempt = _accepted_receipt(
        db_session, owner, room=room, source=source, sequence_no=1,
    )
    failed_job.status = TranscriptIngestionJobStatus.failed
    from app.services.mdt_assignments import reassign_mdt_text_range
    reassign_mdt_text_range(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], result_id=result.id, controller_epoch=epoch,
        start=0, end=len(assigned_text), new_label=patient_id, expected_revision=0,
    )
    db_session.commit()
    close_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=epoch,
    )
    db_session.commit()
    monkeypatch.setattr("app.services.mdt_generation.try_publish_task_dispatch_safely", lambda _task: None)

    available_revision = incomplete_generation_switch_revision(
        db_session, meeting_id=room["meeting_id"], patient_id=patient_id,
    )
    assert available_revision == intent.switch_revision
    with pytest.raises(AppError) as unconfirmed:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=patient_id, controller_epoch=None, closed_owner_followup=True,
        )
    assert unconfirmed.value.code == "mdt_transcription_incomplete"

    with pytest.raises(AppError) as stale:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=patient_id, controller_epoch=None, closed_owner_followup=True,
            confirmed_incomplete=True, expected_switch_revision=available_revision + 1,
        )
    assert stale.value.code == "mdt_incomplete_generation_unavailable"

    document = queue_mdt_patient_draft(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, controller_epoch=None, closed_owner_followup=True,
        confirmed_incomplete=True, expected_switch_revision=available_revision,
    )
    assert document.generation_snapshot_json["mdt_generation_warning"] == "partial_transcription_confirmed"
    assert document.mdt_patient_source_snapshot_id is not None
    db_session.refresh(intent)
    assert intent.state == "claimed" and intent.reason == "partial_transcription_confirmed"
    assert intent.draft_id == document.id
    assert db_session.get(MDTMeeting, room["meeting_id"]).status == "closed"

    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    with pytest.raises(AppError) as expired:
        queue_mdt_patient_draft(
            db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
            patient_id=patient_id, controller_epoch=None, closed_owner_followup=True,
            confirmed_incomplete=True, expected_switch_revision=available_revision,
        )
    assert expired.value.status_code == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the MDT closed recovery UI contract")
def test_closed_recovery_ui_requires_server_eligibility_and_explicit_confirmation():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [shutil.which("node"), "--test", "tests/mdt-closed-recovery-smoke.mjs"],
        cwd=root, check=True, timeout=30,
    )
