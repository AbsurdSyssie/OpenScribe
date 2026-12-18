import json
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app

from app.request_limits import MDT_AUDIO_BODY_MAX_BYTES
from tests import test_mdt_access_api as access
from tests.test_mdt_control_api import _host_setup, _path, _room


def test_host_transport_authorizes_current_source_and_bounds_metadata(client, db_session, make_team, make_user):
    owner, _ = _host_setup(client, db_session, make_team, make_user)
    room, epoch, _patient = access._create_room_with_controller(client, owner)
    transcript_id, meeting_id = room["transcript_id"], room["meeting_id"]
    headers = {"X-MDT-Controller-Epoch": str(epoch)}
    path = f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}"
    created = client.post(f"{path}/sources", headers=headers, json={"source_label": "Synthetic microphone"})
    assert created.status_code == 201
    source_id = created.json()["source_id"]
    selection = client.get(f"{path}/selection")
    assert selection.status_code == 200
    started = client.post(f"{path}/capture", headers=headers, json={
        "action": "start", "expected_selection_revision": selection.json()["revision"],
    })
    assert started.status_code == 200
    capture_epoch = started.json()["capture_epoch"]
    source = f"{path}/sources/{source_id}"

    opened = client.post(f"{source}/connection", headers=headers, json={"capture_epoch": capture_epoch})
    assert opened.status_code == 200
    assert opened.headers["Cache-Control"] == "no-store"
    first = opened.json()
    assert first["next_sequence_no"] == first["next_sample_offset"] == 0
    assert "activated_at" not in first and "controller_epoch" not in first
    replacement = client.post(f"{source}/connection", headers=headers, json={"capture_epoch": capture_epoch}).json()
    assert replacement["generation_id"] != first["generation_id"]
    stale = client.post(f"{source}/clock", headers=headers, json={
        "capture_epoch": capture_epoch, "source_generation_id": first["generation_id"],
    })
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "mdt_source_generation_stale"
    assert client.post(f"{path}/sources/{uuid4()}/connection", headers=headers,
                       json={"capture_epoch": capture_epoch}).status_code == 404
    wrong_epoch = client.post(f"{source}/connection", headers=headers, json={"capture_epoch": capture_epoch + 1})
    assert wrong_epoch.status_code == 409

    part = {"pcm": ("synthetic.pcm", b"\x00\x00", "application/octet-stream")}
    malformed = client.post(f"{source}/audio-parts", headers=headers, data={"metadata": "{}"}, files=part)
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "mdt_capture_timing_invalid"
    oversized = client.post(f"{source}/audio-parts", headers=headers, content=b"0" * (MDT_AUDIO_BODY_MAX_BYTES + 1))
    assert oversized.status_code == 413


def test_guest_transport_cannot_use_another_admitted_source_or_skip_csrf(
    client, db_session, make_team, make_user,
):
    owner = access._host_setup(client, db_session, make_user, make_team)
    room, controller_epoch, _patient = access._create_room_with_controller(client, owner)
    room_key = f"{room['transcript_id']}/{room['meeting_id']}"
    host_control = {"X-MDT-Controller-Epoch": str(controller_epoch)}
    guest_base = f"/api/v1/mdt/access/meetings/{room_key}"

    def admit(label):
        guest = TestClient(app)
        token = access._guest_bootstrap(guest)
        headers = access._guest_headers(guest, token)
        selector, secret, _ = access._create_guest_invitation(client, room, controller_epoch)
        assert access._guest_join(guest, room, selector, secret, token).status_code == 200
        waiting_base = f"/api/v1/mdt/meetings/{room['transcript_id']}/waiting"
        waiting = client.get(waiting_base).json()["items"]
        assert len(waiting) == 1
        entry = waiting[0]
        assert client.post(f"{waiting_base}/{entry['waiting_entry_id']}/approve", headers=host_control).status_code == 200
        assert guest.post(f"{guest_base}/redeem", headers=headers).status_code == 200
        created = guest.post(f"{guest_base}/sources", headers=headers, json={"source_label": label})
        assert created.status_code == 201
        return guest, headers, created.json()["source_id"]

    alice, alice_headers, alice_source = admit("Synthetic microphone A")
    bob, bob_headers, bob_source = admit("Synthetic microphone B")
    selection = client.get(f"/api/v1/mdt/meetings/{room_key}/selection")
    assert selection.status_code == 200
    start = client.post(f"/api/v1/mdt/meetings/{room_key}/capture", headers=host_control, json={
        "action": "start", "expected_selection_revision": selection.json()["revision"],
    })
    assert start.status_code == 200
    capture_epoch = start.json()["capture_epoch"]
    alice_path = f"{guest_base}/sources/{alice_source}"
    bob_path = f"{guest_base}/sources/{bob_source}"
    connection = {"capture_epoch": capture_epoch}
    assert alice.post(f"{alice_path}/connection", json=connection).status_code == 403
    assert alice.post(f"{bob_path}/connection", headers=alice_headers, json=connection).status_code == 404
    opened = bob.post(f"{bob_path}/connection", headers=bob_headers, json=connection)
    assert opened.status_code == 200
    scope = {**connection, "source_generation_id": opened.json()["generation_id"]}
    assert alice.post(f"{bob_path}/clock", headers=alice_headers, json=scope).status_code == 404

    part = {"pcm": ("synthetic.pcm", b"\x00\x00", "application/octet-stream")}
    metadata = {**scope, "sequence_no": 0, "first_sample_offset": 0, "spans": [{
        "file_start_sample": 0, "file_end_sample": 1, "timeline_start_frame": 0, "timeline_end_frame": 1,
    }]}
    body = {"metadata": json.dumps(metadata)}
    assert bob.post(f"{bob_path}/audio-parts", data=body, files=part).status_code == 403
    denied = alice.post(f"{bob_path}/audio-parts", headers=alice_headers, data=body, files=part)
    assert denied.status_code == 404
    unverified = bob.post(f"{bob_path}/audio-parts", headers=bob_headers, data=body, files=part)
    assert unverified.status_code == 409
    assert unverified.json()["error"]["code"] == "mdt_capture_clock_unverified"
