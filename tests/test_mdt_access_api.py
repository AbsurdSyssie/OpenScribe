"""Browser-bound HTTP admission flow for MDT guest room access."""
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import LegalDocumentKind, ScribeTermsAcceptance
from app.models_mdt import MDTPatientAgendaEntry
from app.models_mdt_access import MDTInvitation, MDTRoomCredential, MDTWaitingEntry
from app.routes.mdt_access_api import BROWSER_COOKIE, GUEST_COOKIE, WAITING_COOKIE
from app.services.auth import SESSION_COOKIE_NAME
from tests.test_legal_content import _publish


def _host_setup(client, db_session, make_user, make_team):
    admin = make_user(email=f"mdt-access-api-admin-{uuid4()}@example.com", is_system_admin=True)
    terms = _publish(db_session, actor=admin, kind=LegalDocumentKind.terms)
    team = make_team(name=f"MDT access API team {uuid4()}")
    owner = make_user(
        email=f"mdt-access-api-owner-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    db_session.add(ScribeTermsAcceptance(user_id=owner.id, version_no=terms.version_no))
    db_session.commit()
    login = client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"})
    assert login.status_code == 200
    return owner


def _create_room_with_controller(client, owner):
    response = client.post("/api/v1/mdt/meetings", json={
        "name": "Synthetic MDT access room", "meeting_date": "2026-12-11",
    })
    assert response.status_code == 201
    room = response.json()
    controller_response = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/open",
    )
    assert controller_response.status_code == 200
    controller = controller_response.json()
    patient = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/patients",
        json={
            "patient_name": "Synthetic Patient",
            "hospital_id": "HOSP-1042",
            "nhs_number": "9990000018",
            "date_of_birth": "1980-04-03",
        },
    )
    assert patient.status_code == 201
    selection = client.patch(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/selection",
        headers={"X-MDT-Controller-Epoch": str(controller["controller_epoch"])},
        json={"selected_patient_id": patient.json()["id"], "expected_revision": 0},
    )
    assert selection.status_code == 200
    return room, controller["controller_epoch"], patient.json()


def _create_guest_invitation(client, room, controller_epoch):
    out_of_range = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/invitations",
        json={}, headers={"X-MDT-Controller-Epoch": "0"},
    )
    assert out_of_range.status_code == 422
    response = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/invitations",
        json={"require_pin": False},
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert response.json().keys() == {"invitation_id", "expires_at", "invitation_url", "pin"}
    link = urlsplit(response.headers["location"])
    assert link.query == ""
    values = parse_qs(link.fragment)
    selector, token = values["invite"][0].split(".", 1)
    return selector, token, response.json()["invitation_id"]


def _guest_bootstrap(guest: TestClient) -> str:
    response = guest.get("/api/v1/mdt/access/bootstrap")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.headers["x-csrf-token"]


def _guest_headers(guest: TestClient, csrf: str, *, origin: str = "http://testserver") -> dict[str, str]:
    return {"Origin": origin, "X-CSRF-Token": csrf}


def _guest_join(guest, room, selector, token, csrf, pin=None):
    headers = {
        **_guest_headers(guest, csrf),
        "Authorization": f"MDTInvite {selector}.{token}",
    }
    prejoin = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/prejoin",
        json={"pin": pin}, headers=headers,
    )
    assert prejoin.status_code == 200 and prejoin.json()["status"] == "ready"
    role_id = prejoin.json()["roles"][0]["id"]
    return guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/join",
        json={"display_name": "Synthetic room participant", "role_id": role_id, "pin": pin},
        headers=headers,
    )


def test_two_browser_invitation_wait_approval_and_room_projection(
    client, db_session, make_user, make_team,
):
    owner = _host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, patient = _create_room_with_controller(client, owner)
    invite_selector, invite_token, invite_id = _create_guest_invitation(client, room, controller_epoch)

    guest = TestClient(app)
    csrf = _guest_bootstrap(guest)
    joined = _guest_join(guest, room, invite_selector, invite_token, csrf)
    assert joined.status_code == 200
    assert joined.headers["cache-control"] == "no-store"
    assert joined.json() == {"status": "waiting"}
    assert invite_token not in joined.text and invite_selector not in joined.text
    assert guest.cookies.get(WAITING_COOKIE)
    assert guest.cookies.get(BROWSER_COOKIE)
    assert guest.cookies.get(SESSION_COOKIE_NAME) is None
    stored_invitation = db_session.get(MDTInvitation, UUID(invite_id))
    waiting_selector, waiting_token = guest.cookies.get(WAITING_COOKIE).split(".", 1)
    stored_waiting = db_session.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.selector == waiting_selector))
    assert stored_invitation.token_digest != invite_token
    assert stored_waiting.token_digest != waiting_token
    assert stored_waiting.browser_digest != guest.cookies.get(BROWSER_COOKIE)
    cookie_path = f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}"
    for cookie_name in (WAITING_COOKIE, BROWSER_COOKIE):
        cookie = next((item for item in guest.cookies.jar if item.name == cookie_name), None)
        assert cookie is not None and cookie.has_nonstandard_attr("HttpOnly")
        assert cookie.get_nonstandard_attr("SameSite") == "lax"
        assert cookie.path == cookie_path

    original_waiting = guest.cookies.get(WAITING_COOKIE)
    original_browser = guest.cookies.get(BROWSER_COOKIE)
    replacement_selector, replacement_token, _replacement_id = _create_guest_invitation(
        client, room, controller_epoch,
    )
    replacement_attempt = _guest_join(guest, room, replacement_selector, replacement_token, csrf)
    assert replacement_attempt.status_code == 409
    assert guest.cookies.get(WAITING_COOKIE) == original_waiting
    assert guest.cookies.get(BROWSER_COOKIE) == original_browser

    waiting = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/waiting")
    assert waiting.status_code == 200 and waiting.json() == {"status": "waiting"}
    assert waiting.headers["cache-control"] == "no-store"

    no_csrf = guest.post(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem")
    assert no_csrf.status_code == 403
    bad_origin = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=_guest_headers(guest, csrf, origin="https://evil.example"),
    )
    assert bad_origin.status_code == 403

    listed = client.get(f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting")
    assert listed.status_code == 200
    waiting_entry_id = listed.json()["items"][0]["waiting_entry_id"]
    assert listed.json()["items"][0]["display_name"] == "Synthetic room participant"
    approval = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting/{waiting_entry_id}/approve",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert approval.status_code == 200 and approval.json()["status"] == "approved"

    approved = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/waiting")
    assert approved.status_code == 200 and approved.json() == {"status": "approved"}
    redeemed = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=_guest_headers(guest, csrf),
    )
    assert redeemed.status_code == 200 and redeemed.json() == {"status": "approved"}
    assert not guest.cookies.get(WAITING_COOKIE)
    assert guest.cookies.get(GUEST_COOKIE)
    original_guest = guest.cookies.get(GUEST_COOKIE)
    original_browser = guest.cookies.get(BROWSER_COOKIE)
    another_selector, another_token, _another_id = _create_guest_invitation(client, room, controller_epoch)
    replacement_admitted = _guest_join(guest, room, another_selector, another_token, csrf)
    assert replacement_admitted.status_code == 409
    assert guest.cookies.get(GUEST_COOKIE) == original_guest
    assert guest.cookies.get(BROWSER_COOKIE) == original_browser

    room_view = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}")
    assert room_view.status_code == 200
    assert room_view.headers["cache-control"] == "no-store"
    assert room_view.json()["meeting"] == {"meeting_id": room["meeting_id"]}
    assert "name" not in room_view.json()["meeting"]
    assert room_view.json()["agenda"][0] == {
        "id": str(patient["id"]), "position": 1, "patient_name": "Synthetic Patient",
        "hospital_id": "HOSP-1042", "nhs_number": "9990000018", "date_of_birth": "1980-04-03",
    }
    assert room_view.json()["capture_state"] == "idle"
    assert room_view.json()["host_connected"] is True
    assert room_view.json()["selection_known"] is True
    assert room_view.json()["selected_patient_id"] == patient["id"]
    assert "controller_epoch" not in room_view.text and "host_lease_expires_at" not in room_view.text
    assert invite_token not in room_view.text and invite_selector not in room_view.text
    stored_patient = db_session.get(MDTPatientAgendaEntry, UUID(patient["id"]))
    assert stored_patient.patient_name_encrypted not in room_view.text
    assert invite_token not in joined.text and invite_selector not in joined.text
    assert invite_id not in joined.text

    selection_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/selection"
    selection_headers = {"X-MDT-Controller-Epoch": str(controller_epoch)}
    assert client.patch(selection_path, headers=selection_headers, json={
        "expected_revision": 1, "selected_patient_id": str(patient["id"]),
    }).status_code == 200
    selection_view = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}").json()
    assert selection_view["selection_known"] is True
    assert selection_view["selected_patient_id"] == str(patient["id"])
    assert {"revision", "event_order", "selected_at", "transcript_results"}.isdisjoint(selection_view)
    assert client.patch(selection_path, headers=selection_headers, json={
        "expected_revision": 1, "selected_patient_id": None,
    }).status_code == 200
    cleared_selection = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}").json()
    assert cleared_selection["selection_known"] is True
    assert cleared_selection["selected_patient_id"] is None

    # Admission grants only the scoped guest projection. They do not create
    # an ordinary authenticated session or broaden access to host/transcript APIs.
    copied_guest_credentials = {
        "Cookie": f"{GUEST_COOKIE}={original_guest}; {BROWSER_COOKIE}={original_browser}",
    }
    assert guest.get("/api/v1/mdt/meetings", headers=copied_guest_credentials).status_code == 401
    assert guest.get(
        f"/api/v1/transcripts/{room['transcript_id']}", headers=copied_guest_credentials,
    ).status_code == 401

    cross_room = guest.get(f"/api/v1/mdt/access/meetings/{uuid4()}/{uuid4()}")
    assert cross_room.status_code == 401
    cross_room_with_copied_cookie = guest.get(
        f"/api/v1/mdt/access/meetings/{uuid4()}/{uuid4()}",
        headers={
            "Cookie": f"{GUEST_COOKIE}={original_guest}; {BROWSER_COOKIE}={original_browser}",
        },
    )
    assert cross_room_with_copied_cookie.status_code == 404

    kicked = client.delete(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/participants/{waiting_entry_id}",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert kicked.status_code == 204
    after_kick = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}")
    assert after_kick.status_code == 404

    fresh_selector, fresh_token, _fresh_invite_id = _create_guest_invitation(
        client, room, controller_epoch,
    )
    csrf = _guest_bootstrap(guest)
    fresh_join = _guest_join(guest, room, fresh_selector, fresh_token, csrf)
    assert fresh_join.status_code == 200
    assert not guest.cookies.get(GUEST_COOKIE)
    assert guest.cookies.get(WAITING_COOKIE)
    fresh_waiting_selector, _fresh_waiting_token = guest.cookies.get(WAITING_COOKIE).split(".", 1)
    fresh_credential_id = db_session.scalar(select(MDTRoomCredential.id).where(
        MDTRoomCredential.selector == fresh_waiting_selector))
    fresh_entry_id = db_session.scalar(select(MDTRoomCredential.waiting_entry_id).where(
        MDTRoomCredential.id == fresh_credential_id))
    left = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/leave",
        headers=_guest_headers(guest, csrf),
    )
    assert left.status_code == 204
    db_session.expire_all()
    fresh_entry = db_session.get(MDTWaitingEntry, fresh_entry_id)
    fresh_credential = db_session.get(MDTRoomCredential, fresh_credential_id)
    assert fresh_entry.status == "left"
    assert fresh_credential.revoked_at is not None


def test_host_participant_roster_is_bounded_owner_only_and_controller_fenced(client, db_session, make_user, make_team):
    owner = _host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, _patient = _create_room_with_controller(client, owner)
    invite_selector, invite_token, _invite_id = _create_guest_invitation(client, room, controller_epoch)
    guest = TestClient(app)
    csrf = _guest_bootstrap(guest)
    joined = _guest_join(guest, room, invite_selector, invite_token, csrf)
    assert joined.status_code == 200
    waiting_id = db_session.scalar(select(MDTWaitingEntry.id).where(
        MDTWaitingEntry.meeting_id == room["meeting_id"],
    ))

    roster_url = f"/api/v1/mdt/meetings/{room['transcript_id']}/participants"
    waiting = client.get(roster_url, params={"limit": 1})
    assert waiting.status_code == 200
    assert waiting.headers["cache-control"] == "no-store"
    assert waiting.json().keys() == {"items", "next_cursor"}
    assert waiting.json()["items"][0]["state"] == "waiting"
    assert waiting.json()["items"][0]["display_name"] == "Synthetic room participant"
    assert waiting.json()["items"][0].keys() == {
        "participant_id", "display_name", "state", "created_at", "role_id", "role", "optional_name",
    }
    assert waiting.json()["items"][0]["role_id"] is not None
    assert waiting.json()["items"][0]["optional_name"] == "Synthetic room participant"
    assert invite_token not in waiting.text and invite_selector not in waiting.text

    participant_url = f"{roster_url}/{waiting_id}"
    assert client.patch(participant_url, json={"display_name": "Synthetic renamed attendee"}).status_code == 409
    assert client.patch(
        participant_url,
        json={"display_name": "Synthetic stale rename"},
        headers={"X-MDT-Controller-Epoch": str(controller_epoch + 1)},
    ).status_code == 409
    renamed = client.patch(
        participant_url,
        json={"display_name": "Synthetic renamed attendee"},
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert renamed.status_code == 200
    assert renamed.json()["display_name"] == "Synthetic renamed attendee"
    assert renamed.json()["state"] == "waiting"
    stored_entry = db_session.get(MDTWaitingEntry, waiting_id)
    assert stored_entry.display_name_encrypted != "Synthetic renamed attendee"

    approval = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting/{waiting_id}/approve",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert approval.status_code == 200
    redeemed = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=_guest_headers(guest, csrf),
    )
    assert redeemed.status_code == 200

    admitted = client.get(roster_url)
    assert admitted.status_code == 200
    assert admitted.json()["items"][0]["state"] == "admitted"
    admitted_rename = client.patch(
        participant_url,
        json={"display_name": "Synthetic admitted attendee"},
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert admitted_rename.status_code == 200
    assert admitted_rename.json()["state"] == "admitted"

    assert client.delete(participant_url).status_code == 409
    assert client.delete(
        participant_url, headers={"X-MDT-Controller-Epoch": str(controller_epoch + 1)},
    ).status_code == 409
    headers = {"X-MDT-Controller-Epoch": str(controller_epoch)}
    assert client.delete(participant_url, headers=headers).status_code == 204
    assert guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}").status_code == 404
    revoked = client.get(roster_url)
    assert revoked.status_code == 200 and revoked.json()["items"][0]["state"] == "revoked"
    assert client.delete(participant_url, headers=headers).status_code == 204
    assert client.get(roster_url, params={"limit": 101}).status_code == 422


def test_room_closure_revokes_guest_http_projection(client, db_session, make_user, make_team):
    owner = _host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, _patient = _create_room_with_controller(client, owner)
    invite_selector, invite_token, _invite_id = _create_guest_invitation(client, room, controller_epoch)
    guest = TestClient(app)
    csrf = _guest_bootstrap(guest)
    joined = _guest_join(guest, room, invite_selector, invite_token, csrf)
    assert joined.status_code == 200
    waiting_id = db_session.scalar(
        select(MDTWaitingEntry.id).where(MDTWaitingEntry.meeting_id == room["meeting_id"])
    )
    approved = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting/{waiting_id}/approve",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert approved.status_code == 200
    redeemed = guest.post(
        f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}/redeem",
        headers=_guest_headers(guest, csrf),
    )
    assert redeemed.status_code == 200
    closed_by_host = client.post(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}/close",
        headers={"X-MDT-Controller-Epoch": str(controller_epoch)},
    )
    assert closed_by_host.status_code == 200
    closed = guest.get(f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}")
    assert closed.status_code == 404
    assert GUEST_COOKIE in guest.cookies


def test_guest_browser_shell_is_no_store_and_accepts_no_identity_form_fields(client):
    response = client.get("/mdt/join")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert 'id="display-name"' in response.text
    assert 'name="display_name"' not in response.text
    assert 'id="join-button" type="submit" disabled' in response.text
    assert 'href="/static/css/mdt-guest.css' in response.text
    assert "<style" not in response.text
    policy = response.headers["content-security-policy"]
    assert "style-src 'self'" in policy
    assert "style-src-attr 'none'" in policy
    assert "'unsafe-inline'" not in policy
    assert "/static/js/mdt-guest.js" in response.text

    room_shell = client.get(f"/mdt/room/{uuid4()}/{uuid4()}")
    assert room_shell.status_code == 200
    assert room_shell.headers["cache-control"] == "no-store"
    assert room_shell.text.count('data-transcript-id="') == 1
