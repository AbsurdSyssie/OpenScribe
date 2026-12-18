from uuid import uuid4
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from fastapi.testclient import TestClient

from app.main import app
from app.models import Transcript
from app.models_mdt import MDTMeeting
from app.models_mdt_access import MDTRoomCredential
from app.models_mdt_capture import MDTSource
from app.services import mdt_speech_activity as speech_activity
from app.services.mdt_speech_activity_cache import MdtSpeechActivityCache
from app.models_mdt_control import MDTControlState
from tests import test_mdt_access_api as access
from tests.test_mdt_speech_activity_cache import FakeRedis
from tests.test_mdt_control_api import _host_setup, _path, _room


def _cache(monkeypatch):
    cache = MdtSpeechActivityCache(enabled=True, redis_client=FakeRedis(
        now_ms=int(datetime.now(timezone.utc).timestamp() * 1000),
    ))
    monkeypatch.setattr(speech_activity, "speech_activity_cache", cache)
    return cache


def _start_host_capture(client, db_session, make_team, make_user):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    transcript_id, meeting_id = _room(owner, db_session)
    base = _path(transcript_id, meeting_id)
    opened = client.post(f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/open")
    assert opened.status_code == 200
    host_epoch = opened.json()["controller_epoch"]
    headers = {"X-MDT-Controller-Epoch": str(host_epoch)}
    room_path = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}"
    patient = client.post(f"/api/v1/mdt/meetings/{transcript_id}/patients", json={
        "patient_name": "Synthetic capture patient",
    })
    assert patient.status_code == 201
    selection = client.patch(f"{room_path}/selection", headers=headers, json={
        "selected_patient_id": patient.json()["id"], "expected_revision": 0,
    })
    assert selection.status_code == 200
    source = client.post(f"{room_path}/sources", headers=headers,
                         json={"source_label": "Synthetic microphone", "roster": [
                             {"display_name": "Synthetic attendee"},
                         ]}).json()
    capture_response = client.post(f"{room_path}/capture", headers=headers, json={
        "action": "start", "expected_selection_revision": selection.json()["revision"],
    })
    assert capture_response.status_code == 200
    capture = capture_response.json()
    source_path = f"{room_path}/sources/{source['source_id']}"
    connection = client.post(f"{source_path}/connection", headers=headers,
                             json={"capture_epoch": capture["capture_epoch"]}).json()
    return owner, transcript_id, meeting_id, host_epoch, headers, room_path, source_path, source, capture, connection


def test_host_publish_is_source_scoped_transient_and_mute_barrier_requires_reconnect(
    client, db_session, make_team, make_user, monkeypatch,
):
    cache = _cache(monkeypatch)
    (_owner, transcript_id, meeting_id, host_epoch, headers, room_path,
     source_path, source, capture, connection) = _start_host_capture(
        client, db_session, make_team, make_user,
    )
    scope = {"capture_epoch": capture["capture_epoch"],
             "source_generation_id": connection["generation_id"]}
    begin = client.post(f"{source_path}/speech-activity/begin", headers=headers, json=scope)
    assert begin.status_code == 200
    lease = begin.json()
    assert lease["status"] == "ready" and lease["publisher_nonce"]
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == meeting_id))
    assert lease["valid_until_ms"] <= int(state.host_lease_expires_at.timestamp() * 1000)
    before_invalid_payload = cache._redis.eval_calls
    invalid_payload = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 1, "active": "true",
    })
    assert invalid_payload.status_code == 422
    assert cache._redis.eval_calls == before_invalid_payload
    published = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 1, "active": True,
    })
    assert published.status_code == 200 and published.json() == {"status": "stored"}

    view = client.get(f"{room_path}/speech-activity")
    assert view.status_code == 200
    body = view.json()
    assert body["enabled"] is True and body["capture_state"] == "recording"
    assert len(body["sources"]) == 1
    row = body["sources"][0]
    assert row["source_id"] == source["source_id"]
    assert row["status"] == "fresh" and row["active"] is True
    assert row["source_label"] == "Synthetic microphone"
    assert row["roster_names"] == ["Synthetic attendee"]
    assert row["valid_for_ms"] <= 3_000
    assert "publisher_nonce" not in body and "controller_epoch" not in body
    assert "sequence" not in row and "observed_at_ms" not in row
    assert view.headers["Cache-Control"] == "no-store"

    before_rejected_writes = cache._redis.eval_calls
    wrong_generation = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={
        **scope, "source_generation_id": str(uuid4()), "publisher_nonce": lease["publisher_nonce"],
        "sequence": 2, "active": False,
    })
    assert wrong_generation.status_code == 409
    wrong_controller = client.post(f"{source_path}/speech-activity/publish",
                                   headers={"X-MDT-Controller-Epoch": str(host_epoch + 1)}, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 2, "active": False,
    })
    assert wrong_controller.status_code == 409
    wrong_source = client.post(f"{room_path}/sources/{uuid4()}/speech-activity/publish",
                               headers=headers, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 2, "active": False,
    })
    assert wrong_source.status_code == 404
    assert cache._redis.eval_calls == before_rejected_writes

    cache._redis.settings["save"] = None
    unavailable = client.get(f"{room_path}/speech-activity").json()["sources"][0]
    assert unavailable["status"] == "unavailable" and unavailable["active"] is None
    assert unavailable["valid_for_ms"] == 0

    # A mute transition invalidates the old generation even after quick unmute.
    mute_path = f"{source_path}/mute"
    assert client.patch(mute_path, headers=headers, json={"host_muted": True}).status_code == 200
    assert client.patch(mute_path, headers=headers, json={"host_muted": False}).status_code == 200
    evals_before = cache._redis.eval_calls
    old_publish = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 2, "active": True,
    })
    assert old_publish.status_code == 409
    assert old_publish.json()["error"]["code"] == "mdt_source_generation_stale"
    assert cache._redis.eval_calls == evals_before
    after_mute = client.get(f"{room_path}/speech-activity").json()["sources"][0]
    assert after_mute["status"] == "unavailable" and after_mute["active"] is None

    paused = client.post(f"{room_path}/capture", headers=headers, json={"action": "pause"})
    assert paused.status_code == 200
    paused_view = client.get(f"{room_path}/speech-activity").json()
    assert paused_view["capture_state"] == "paused"
    assert paused_view["sources"][0]["active"] is None
    rejected = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={
        **scope, "publisher_nonce": lease["publisher_nonce"], "sequence": 3, "active": False,
    })
    assert rejected.status_code == 409
    assert cache._redis.eval_calls == evals_before


def test_guest_publisher_cannot_touch_peer_source_but_admitted_viewer_sees_source_level_state(
    client, db_session, make_team, make_user, monkeypatch,
):
    cache = _cache(monkeypatch)
    owner = access._host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, _patient = access._create_room_with_controller(client, owner)
    room_key = f"{room['transcript_id']}/{room['meeting_id']}"
    host_headers = {"X-MDT-Controller-Epoch": str(controller_epoch)}
    host_path = f"/api/v1/mdt/meetings/{room_key}"

    def admit(label):
        guest = TestClient(app)
        csrf = access._guest_bootstrap(guest)
        headers = access._guest_headers(guest, csrf)
        selector, secret, _ = access._create_guest_invitation(client, room, controller_epoch)
        assert access._guest_join(guest, room, selector, secret, csrf).status_code == 200
        waiting_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
        entry = client.get(waiting_path).json()["items"][0]
        assert client.post(f"{waiting_path}/{entry['waiting_entry_id']}/approve",
                           headers=host_headers).status_code == 200
        guest_base = f"/api/v1/mdt/access/meetings/{room_key}"
        assert guest.post(f"{guest_base}/redeem", headers=headers).status_code == 200
        created = guest.post(f"{guest_base}/sources", headers=headers,
                             json={"source_label": label})
        assert created.status_code == 201
        return guest, headers, guest_base, created.json()["source_id"]

    alice, alice_headers, alice_base, alice_source = admit("Synthetic guest microphone A")
    bob, bob_headers, bob_base, bob_source = admit("Synthetic guest microphone B")
    selection = client.get(f"{host_path}/selection")
    assert selection.status_code == 200
    started_response = client.post(f"{host_path}/capture", headers=host_headers, json={
        "action": "start", "expected_selection_revision": selection.json()["revision"],
    })
    assert started_response.status_code == 200
    started = started_response.json()
    epoch = started["capture_epoch"]
    path_a = f"{alice_base}/sources/{alice_source}"
    path_b = f"{bob_base}/sources/{bob_source}"
    opened = bob.post(f"{path_b}/connection", headers=bob_headers, json={"capture_epoch": epoch})
    assert opened.status_code == 200
    scope = {"capture_epoch": epoch, "source_generation_id": opened.json()["generation_id"]}
    begin = bob.post(f"{path_b}/speech-activity/begin", headers=bob_headers, json=scope)
    assert begin.status_code == 200 and begin.json()["status"] == "ready"
    token = begin.json()["publisher_nonce"]
    assert bob.post(f"{path_b}/speech-activity/publish", headers=bob_headers, json={
        **scope, "publisher_nonce": token, "sequence": 1, "active": False,
    }).status_code == 200
    own_wrong_generation = alice.post(f"{path_a}/speech-activity/begin", headers=alice_headers, json=scope)
    assert own_wrong_generation.status_code == 409
    assert own_wrong_generation.json()["error"]["code"] == "mdt_source_generation_stale"
    assert alice.post(f"{path_b}/speech-activity/publish", headers=alice_headers, json={
        **scope, "publisher_nonce": token, "sequence": 2, "active": True,
    }).status_code == 404
    view = alice.get(f"{alice_base}/speech-activity", headers=alice_headers)
    assert view.status_code == 200
    assert {row["source_id"] for row in view.json()["sources"]} >= {alice_source, bob_source}
    bob_row = next(row for row in view.json()["sources"] if row["source_id"] == bob_source)
    assert bob_row["status"] == "fresh" and bob_row["active"] is False
    assert "publisher_nonce" not in view.json()
    reads_before_revoke = cache._redis.eval_calls
    configs_before_revoke = cache._redis.config_calls
    bob_source_row = db_session.scalar(select(MDTSource).where(MDTSource.id == bob_source))
    credential = db_session.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.meeting_id == room["meeting_id"],
        MDTRoomCredential.waiting_entry_id == bob_source_row.owner_waiting_entry_id,
        MDTRoomCredential.kind == "guest",
        MDTRoomCredential.revoked_at.is_(None),
    ))
    assert credential is not None
    credential.revoked_at = datetime.now(timezone.utc)
    db_session.commit()
    revoked_source_view = alice.get(f"{alice_base}/speech-activity", headers=alice_headers)
    assert revoked_source_view.status_code == 200
    assert bob_source not in {row["source_id"] for row in revoked_source_view.json()["sources"]}
    assert cache._redis.eval_calls == reads_before_revoke
    assert cache._redis.config_calls == configs_before_revoke

    alice_source_row = db_session.scalar(select(MDTSource).where(MDTSource.id == alice_source))
    alice_credential = db_session.scalar(select(MDTRoomCredential).where(
        MDTRoomCredential.meeting_id == room["meeting_id"],
        MDTRoomCredential.waiting_entry_id == alice_source_row.owner_waiting_entry_id,
        MDTRoomCredential.kind == "guest",
        MDTRoomCredential.revoked_at.is_(None),
    ))
    assert alice_credential is not None
    alice_credential.revoked_at = datetime.now(timezone.utc)
    db_session.commit()
    config_before_requester_revoke = cache._redis.config_calls
    assert alice.get(f"{alice_base}/speech-activity").status_code == 404
    assert cache._redis.config_calls == config_before_requester_revoke
    unauthorized = TestClient(app)
    assert unauthorized.get(f"{alice_base}/speech-activity").status_code == 401


def test_expired_root_and_replaced_controller_do_not_touch_activity_cache(
    client, db_session, make_team, make_user, monkeypatch,
):
    cache = _cache(monkeypatch)
    (_owner, transcript_id, meeting_id, host_epoch, headers, room_path,
     source_path, _source, capture, connection) = _start_host_capture(
        client, db_session, make_team, make_user,
    )
    scope = {"capture_epoch": capture["capture_epoch"],
             "source_generation_id": connection["generation_id"]}
    begin = client.post(f"{source_path}/speech-activity/begin", headers=headers, json=scope).json()
    assert begin["status"] == "ready"
    body = {**scope, "publisher_nonce": begin["publisher_nonce"], "sequence": 1, "active": True}
    assert client.post(f"{source_path}/speech-activity/publish", headers=headers, json=body).status_code == 200
    initial = client.get(f"{room_path}/speech-activity")
    assert initial.status_code == 200 and initial.json()["sources"][0]["active"] is True

    replacement = client.post(f"{_path(transcript_id, meeting_id)}?takeover=true")
    assert replacement.status_code == 200
    calls_before_stale = cache._redis.eval_calls
    stale = client.post(f"{source_path}/speech-activity/publish", headers=headers, json={**body, "sequence": 2})
    assert stale.status_code == 409
    assert cache._redis.eval_calls == calls_before_stale

    transcript = db_session.get(Transcript, transcript_id)
    transcript.retention_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    calls_before_expiry = cache._redis.eval_calls
    config_before_expiry = cache._redis.config_calls
    expired = client.get(f"{room_path}/speech-activity")
    assert expired.status_code == 404
    expired_publish = client.post(f"{source_path}/speech-activity/publish", headers=headers,
                                  json={**body, "sequence": 3})
    assert expired_publish.status_code == 404
    assert cache._redis.eval_calls == calls_before_expiry
    assert cache._redis.config_calls == config_before_expiry


def test_host_activity_read_commits_abandonment_without_source_or_cache_access(
    client, db_session, make_team, make_user, monkeypatch,
):
    cache = _cache(monkeypatch)
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    transcript_id, meeting_id = _room(owner, db_session)
    assert client.post(_path(transcript_id, meeting_id)).status_code == 200
    state = db_session.scalar(select(MDTControlState).where(
        MDTControlState.meeting_id == meeting_id,
    ))
    state.capture_state = "paused"
    state.host_lease_expires_at = None
    state.host_disconnected_at = datetime.now(timezone.utc) - timedelta(minutes=31)
    db_session.commit()

    def unexpected_source_projection(*args, **kwargs):
        raise AssertionError("Closing a room must not decrypt source labels")

    monkeypatch.setattr(speech_activity, "list_mdt_source_projection", unexpected_source_projection)
    response = client.get(f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/speech-activity")
    assert response.status_code == 200
    assert response.json()["capture_state"] == "stopped"
    assert response.json()["sources"] == []
    assert cache._redis.eval_calls == 0
    assert cache._redis.config_calls == 0
    db_session.expire_all()
    meeting = db_session.get(MDTMeeting, meeting_id)
    assert meeting.status == "closed"
    assert meeting.closed_at is not None
    assert client.get(f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/speech-activity").status_code == 404


def test_guest_activity_closure_during_projection_denies_and_commits(
    client, db_session, make_team, make_user, monkeypatch,
):
    from app.routes import mdt_activity_api as activity_routes
    from app.services import mdt_control

    cache = _cache(monkeypatch)
    owner = access._host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, _patient = access._create_room_with_controller(client, owner)
    guest = TestClient(app)
    csrf = access._guest_bootstrap(guest)
    selector, secret, _ = access._create_guest_invitation(client, room, controller_epoch)
    assert access._guest_join(guest, room, selector, secret, csrf).status_code == 200
    waiting_path = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
    entry = client.get(waiting_path).json()["items"][0]
    assert client.post(f"{waiting_path}/{entry['waiting_entry_id']}/approve", headers={
        "X-MDT-Controller-Epoch": str(controller_epoch),
    }).status_code == 200
    guest_base = f"/api/v1/mdt/access/meetings/{room['transcript_id']}/{room['meeting_id']}"
    assert guest.post(f"{guest_base}/redeem", headers=access._guest_headers(guest, csrf)).status_code == 200

    initial_now = datetime.now(timezone.utc)
    state = db_session.scalar(select(MDTControlState).where(MDTControlState.meeting_id == room["meeting_id"]))
    state.capture_state = "paused"
    state.host_lease_expires_at = initial_now + timedelta(hours=1)
    state.host_disconnected_at = initial_now - timedelta(minutes=30) + timedelta(seconds=1)
    db_session.commit()
    clock = [initial_now]
    original_now = mdt_control._now
    monkeypatch.setattr(mdt_control, "_now", lambda value=None: original_now(value if value is not None else clock[0]))
    original_liveness = activity_routes._guest_liveness
    checks = []

    def advance_after_initial_check(db, **scope):
        checks.append(True)
        result = original_liveness(db, **scope)
        if len(checks) == 1:
            clock[0] = initial_now + timedelta(seconds=2)
        return result

    def unexpected_source_projection(*args, **kwargs):
        raise AssertionError("A closed guest room must not project source labels")

    monkeypatch.setattr(activity_routes, "_guest_liveness", advance_after_initial_check)
    monkeypatch.setattr(speech_activity, "list_mdt_source_projection", unexpected_source_projection)
    response = guest.get(f"{guest_base}/speech-activity")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "mdt_room_not_found"
    assert "sources" not in response.json()
    assert len(checks) == 2
    assert cache._redis.eval_calls == 0 and cache._redis.config_calls == 0
    db_session.expire_all()
    meeting = db_session.scalar(select(MDTMeeting).where(MDTMeeting.id == room["meeting_id"]))
    assert meeting.status == "closed"
    assert meeting.closed_at == clock[0]
