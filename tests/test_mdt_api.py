from datetime import date
from uuid import uuid4

from app.models import LegalDocumentKind, ScribeTermsAcceptance, TeamRole
from app.services.auth import SESSION_COOKIE_NAME
from app.services.csrf import session_csrf_token
from app.services.mdt_rooms import create_mdt_meeting
from tests.test_legal_content import _publish


def _unsafe_headers(client):
    session_token = client.cookies.get(SESSION_COOKIE_NAME)
    csrf = session_csrf_token(session_token)
    return {"X-CSRF-Token": csrf, "Origin": "http://testserver"}


def test_mdt_api_requires_scribe_terms_and_returns_no_store_clinical_projections(
    client, db_session, make_team, make_user,
):
    admin = make_user(email=f"mdt-api-admin-{uuid4()}@example.com", is_system_admin=True)
    team = make_team(name=f"MDT API Team {uuid4()}")
    owner = make_user(
        email=f"mdt-api-owner-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    terms = _publish(db_session, actor=admin, kind=LegalDocumentKind.terms)
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200

    blocked = client.get("/api/v1/mdt/meetings")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "scribe_terms_required"

    db_session.add(ScribeTermsAcceptance(user_id=owner.id, version_no=terms.version_no))
    db_session.commit()

    missing_csrf = client.post(
        "/api/v1/mdt/meetings", json={"name": "Synthetic MDT", "meeting_date": "2026-12-11"},
        headers={"X-CSRF-Token": ""},
    )
    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["error"]["code"] == "forbidden"

    created = client.post(
        "/api/v1/mdt/meetings",
        json={"name": "Synthetic MDT", "meeting_date": "2026-12-11"},
        headers=_unsafe_headers(client),
    )
    assert created.status_code == 201
    assert created.headers["cache-control"] == "no-store"
    room = created.json()
    assert room["name"] == "Synthetic MDT"
    assert room["status"] == "open"
    transcript_id = room["transcript_id"]

    listing = client.get("/api/v1/mdt/meetings")
    assert listing.status_code == 200
    assert listing.headers["cache-control"] == "no-store"
    listed_room = listing.json()["items"][0]
    listed_room_fields = {key: value for key, value in room.items() if key not in {"invitation_pin", "invitation_url"}}
    assert listed_room == {
        **listed_room_fields,
        "phase": "preparing",
        "is_new_room": True,
        "opened_at": None,
        "review_started_at": None,
        "review_focus_patient_id": None,
        "review_focus_revision": 0,
        "revision": 0,
        "retention_warning": False,
        "guests_suspended": False,
    }

    detail = client.get(f"/api/v1/mdt/meetings/{transcript_id}")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    assert detail.json() == listed_room
    assert "invitation_pin" not in detail.json() and "invitation_url" not in detail.json()

    invalid_nhs = client.post(
        f"/api/v1/mdt/meetings/{transcript_id}/patients",
        json={"patient_name": "Synthetic Patient", "nhs_number": "9990000017"},
        headers=_unsafe_headers(client),
    )
    assert invalid_nhs.status_code == 422
    assert invalid_nhs.json()["error"]["code"] == "validation_error"

    patient_response = client.post(
        f"/api/v1/mdt/meetings/{transcript_id}/patients",
        json={
            "patient_name": "Synthetic Patient",
            "hospital_id": "HOSP-1042",
            "nhs_number": "999-000-0018",
            "date_of_birth": "1980-04-03",
        },
        headers=_unsafe_headers(client),
    )
    assert patient_response.status_code == 201
    assert patient_response.headers["cache-control"] == "no-store"
    patient = patient_response.json()
    assert patient["nhs_number"] == "9990000018"

    unnamed_response = client.post(
        f"/api/v1/mdt/meetings/{transcript_id}/patients", json={"hospital_id": "HOSP-2048"},
        headers=_unsafe_headers(client),
    )
    assert unnamed_response.status_code == 201
    unnamed = unnamed_response.json()
    assert unnamed["position"] == 2
    assert unnamed["patient_name"] == "Patient 2"
    assert unnamed["patient_name_is_fallback"] is True

    other_room = client.post(
        "/api/v1/mdt/meetings",
        json={"name": "Synthetic second MDT", "meeting_date": "2026-12-12"},
        headers=_unsafe_headers(client),
    )
    assert other_room.status_code == 201
    cross_room_patch = client.patch(
        f"/api/v1/mdt/meetings/{other_room.json()['transcript_id']}/patients/{patient['id']}",
        json={"patient_name": "Synthetic cross-room attempt"},
        headers=_unsafe_headers(client),
    )
    assert cross_room_patch.status_code == 404
    assert cross_room_patch.json()["error"]["code"] == "not_found"

    updated = client.patch(
        f"/api/v1/mdt/meetings/{transcript_id}/patients/{patient['id']}",
        json={"patient_name": "Synthetic Patient Updated", "hospital_id": None},
        headers=_unsafe_headers(client),
    )
    assert updated.status_code == 200
    assert updated.headers["cache-control"] == "no-store"
    assert updated.json()["patient_name"] == "Synthetic Patient Updated"
    assert updated.json()["hospital_id"] is None

    cleared = client.patch(
        f"/api/v1/mdt/meetings/{transcript_id}/patients/{patient['id']}",
        json={"patient_name": "   "}, headers=_unsafe_headers(client),
    )
    assert cleared.status_code == 200
    assert cleared.json()["patient_name"] == "Patient 1"
    assert cleared.json()["patient_name_is_fallback"] is True

    agenda = client.get(f"/api/v1/mdt/meetings/{transcript_id}/patients")
    assert agenda.status_code == 200 and agenda.headers["cache-control"] == "no-store"
    assert agenda.json()["items"][0]["patient_name"] == "Patient 1"
    assert agenda.json()["items"][0]["patient_name_is_fallback"] is True


def test_mdt_api_is_owner_only_even_for_same_team_leader(client, db_session, make_team, make_user):
    team = make_team(name=f"MDT API Owner Team {uuid4()}")
    owner = make_user(email=f"mdt-api-owner-only-{uuid4()}@example.com", team=team)
    leader = make_user(
        email=f"mdt-api-leader-{uuid4()}@example.com", team=team, team_role=TeamRole.leader,
        mfa_required=False, mfa_enabled=False,
    )
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    assert client.post("/api/v1/auth/login", json={"email": leader.email, "password": "password-1"}).status_code == 200

    response = client.get(f"/api/v1/mdt/meetings/{room['transcript_id']}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
