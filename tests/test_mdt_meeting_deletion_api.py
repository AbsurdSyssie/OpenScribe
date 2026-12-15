from datetime import date
from uuid import uuid4

from app.models import Transcript
from app.services.mdt_rooms import create_mdt_meeting
from tests.test_mdt_api import _unsafe_headers


def test_owner_can_delete_exact_mdt_pair_and_wrong_pair_cannot_delete_root(
    client, db_session, make_team, make_user,
):
    team = make_team(name=f"MDT Delete Team {uuid4()}")
    owner = make_user(
        email=f"mdt-delete-owner-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    room = create_mdt_meeting(db_session, owner, name="Synthetic deletion", meeting_date=date(2026, 12, 15))
    path = f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}"

    no_csrf = client.delete(path, headers={"X-CSRF-Token": ""})
    assert no_csrf.status_code == 403
    assert db_session.get(Transcript, room["transcript_id"]) is not None

    wrong_pair = client.delete(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{uuid4()}", headers=_unsafe_headers(client),
    )
    assert wrong_pair.status_code == 404
    assert db_session.get(Transcript, room["transcript_id"]) is not None

    deleted = client.delete(path, headers=_unsafe_headers(client))
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert deleted.headers["cache-control"] == "no-store"
    assert db_session.get(Transcript, room["transcript_id"]) is None


def test_other_owner_cannot_delete_mdt_meeting(client, db_session, make_team, make_user):
    team = make_team(name=f"MDT Cross Owner Delete {uuid4()}")
    owner = make_user(
        email=f"mdt-delete-first-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    other = make_user(
        email=f"mdt-delete-other-{uuid4()}@example.com", team=team,
        mfa_required=False, mfa_enabled=False,
    )
    assert client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"}).status_code == 200
    room = create_mdt_meeting(db_session, owner, name="Synthetic private room", meeting_date=date(2026, 12, 15))
    assert client.post("/api/v1/auth/login", json={"email": other.email, "password": "password-1"}).status_code == 200

    deleted = client.delete(
        f"/api/v1/mdt/meetings/{room['transcript_id']}/{room['meeting_id']}",
        headers=_unsafe_headers(client),
    )

    assert deleted.status_code == 404
    assert db_session.get(Transcript, room["transcript_id"]) is not None
