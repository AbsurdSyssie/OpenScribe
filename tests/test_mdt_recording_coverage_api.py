from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import LegalDocumentKind, ScribeTermsAcceptance, Transcript, utcnow
from app.routes.mdt_access_api import BROWSER_COOKIE, GUEST_COOKIE
from app.services.mdt_rooms import create_mdt_meeting
from tests import test_mdt_access_api as access
from tests.test_mdt_control_api import _host_setup
from tests.test_legal_content import _publish
from tests.test_mdt_draft_review import _draft


def _host_capture_window(client, db_session, make_team, make_user):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room, controller_epoch, _patient = access._create_room_with_controller(client, owner)
    room_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}"
    headers = {"X-MDT-Controller-Epoch": str(controller_epoch)}
    source = client.post(f"{room_path}/sources", headers=headers, json={
        "source_label": "Synthetic coverage microphone",
        "roster": [{"display_name": "Synthetic speaker"}],
    })
    assert source.status_code == 201
    selection = client.get(f"{room_path}/selection")
    assert selection.status_code == 200
    capture = client.post(f"{room_path}/capture", headers=headers, json={
        "action": "start", "expected_selection_revision": selection.json()["revision"],
    })
    assert capture.status_code == 200
    source_path = f"{room_path}/sources/{source.json()['source_id']}"
    connection = client.post(f"{source_path}/connection", headers=headers, json={
        "capture_epoch": capture.json()["capture_epoch"],
    })
    assert connection.status_code == 200
    stopped = client.post(f"{room_path}/capture", headers=headers, json={"action": "stop"})
    assert stopped.status_code == 200
    closed = client.post(f"{room_path}/close", headers=headers)
    assert closed.status_code == 200
    return owner, room, source.json()


def _coverage_path(room):
    return f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/recording-coverage"


def test_owner_reads_current_capture_warning_without_controller_or_draft(
    client, db_session, make_team, make_user,
):
    _owner, room, source = _host_capture_window(client, db_session, make_team, make_user)
    response = client.get(_coverage_path(room))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    body = response.json()
    assert set(body) == {
        "status_unknown", "warnings", "warnings_truncated", "unknown_reasons",
        "processing", "processing_truncated",
    }
    assert len(body["warnings"]) == 1
    warning = body["warnings"][0]
    assert set(warning) == {
        "evidence_id", "source_id", "source_label", "kind", "interval_start",
        "interval_end", "confidence",
    }
    assert warning["source_id"] == source["source_id"]
    assert warning["source_label"] == "Synthetic coverage microphone"
    assert warning["kind"] == "capture_unconfirmed"
    assert warning["confidence"] == "certain"
    assert body["status_unknown"] is False
    assert body["processing"] == []
    for forbidden in ("Synthetic speaker", "timing_evidence", "transcript_text", "audio_bytes",
                      "provider", "controller_epoch", "capture_epoch", "publisher_nonce"):
        assert forbidden not in response.text


def test_recording_coverage_rejects_anonymous_cross_owner_and_admin_contexts(
    client, db_session, make_team, make_user,
):
    owner, room, _source = _host_capture_window(client, db_session, make_team, make_user)
    path = _coverage_path(room)

    anonymous = TestClient(app)
    assert anonymous.get(path).status_code == 401

    other = TestClient(app)
    other_owner = make_user(email=f"coverage-other-{uuid4()}@example.com",
                            team=make_team(name=f"coverage-other-team-{uuid4()}"),
                            mfa_required=False, mfa_enabled=False)
    terms_admin = make_user(email=f"coverage-terms-admin-{uuid4()}@example.com",
                            is_system_admin=True)
    terms_version = _publish(db_session, actor=terms_admin, kind=LegalDocumentKind.terms)
    db_session.add(ScribeTermsAcceptance(user_id=other_owner.id, version_no=terms_version.version_no))
    db_session.commit()
    assert other.post("/api/v1/auth/login", json={
        "email": other_owner.email, "password": "password-1",
    }).status_code == 200
    assert other.get(path).status_code == 404

    admin = TestClient(app)
    administrator = make_user(email=f"coverage-admin-{uuid4()}@example.com",
                              is_system_admin=True, mfa_required=False, mfa_enabled=False)
    assert admin.post("/api/v1/auth/login", json={
        "email": administrator.email, "password": "password-1",
    }).status_code == 200
    assert admin.get(path).status_code == 404


def test_expired_retention_root_denies_owner_coverage_read(
    client, db_session, make_team, make_user,
):
    _owner, room, _source = _host_capture_window(client, db_session, make_team, make_user)
    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    assert client.get(_coverage_path(room)).status_code == 404


def test_guest_draft_allowlist_includes_only_coverage_summary_and_revocation_expires_it(
    client, db_session, make_team, make_user,
):
    owner = access._host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, patient = access._create_room_with_controller(client, owner)
    document_id = _draft(db_session, owner, room, patient["id"], 1, "Synthetic coverage draft")
    db_session.commit()

    selector, secret, _invitation_id = access._create_guest_invitation(client, room, controller_epoch)
    guest = TestClient(app)
    csrf = access._guest_bootstrap(guest)
    assert access._guest_join(guest, room, selector, secret, csrf).status_code == 200
    waiting_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
    waiting = client.get(waiting_path).json()["items"][0]
    waiting_id = waiting["waiting_entry_id"]
    approved = client.post(f"{waiting_path}/{waiting_id}/approve",
                           headers={"X-MDT-Controller-Epoch": str(controller_epoch)})
    assert approved.status_code == 200
    assert guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=access._guest_headers(guest, csrf),
    ).status_code == 200

    guest_base = f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}"
    draft_path = f"{guest_base}/patients/{patient['id']}/drafts/{document_id}"
    detail = guest.get(draft_path)
    assert detail.status_code == 200
    body = detail.json()
    assert body["text"] == "Synthetic coverage draft"
    assert body["recording_coverage_status_unknown"] is True
    assert body["recording_coverage_warnings"] == []
    assert body["recording_coverage_warnings_truncated"] is False
    assert "processing" not in body and "processing_truncated" not in body

    # Guest admission authorizes only the scoped draft projection; it does not
    # authorize the owner-only room-wide coverage endpoint.
    assert guest.get(_coverage_path(room)).status_code == 401

    revoked = client.delete(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/participants/{waiting_id}",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert revoked.status_code == 204
    assert guest.get(draft_path).status_code == 404


def test_guest_draft_and_coverage_scope_both_expire_with_retention_root(
    client, db_session, make_team, make_user,
):
    owner = access._host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, patient = access._create_room_with_controller(client, owner)
    document_id = _draft(db_session, owner, room, patient["id"], 1, "Synthetic expiring draft")
    db_session.commit()
    selector, secret, _ = access._create_guest_invitation(client, room, controller_epoch)
    guest = TestClient(app)
    csrf = access._guest_bootstrap(guest)
    assert access._guest_join(guest, room, selector, secret, csrf).status_code == 200
    waiting_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
    waiting_id = client.get(waiting_path).json()["items"][0]["waiting_entry_id"]
    assert client.post(f"{waiting_path}/{waiting_id}/approve",
                       headers={"X-MDT-Controller-Epoch": str(controller_epoch)}).status_code == 200
    assert guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=access._guest_headers(guest, csrf),
    ).status_code == 200
    path = (f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}"
            f"/patients/{patient['id']}/drafts/{document_id}")
    assert guest.get(path).status_code == 200

    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utcnow() - timedelta(seconds=1)
    db_session.commit()
    assert guest.get(path).status_code == 404
    assert client.get(_coverage_path(room)).status_code == 404
