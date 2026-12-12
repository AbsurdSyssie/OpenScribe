"""Bounded response and request contracts for the M3 capture-control API."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.routes.mdt_capture_api import (
    CaptureProjection,
    CaptureTransitionRequest,
    GuestSourceCreate,
    GuestSourceMuteRequest,
    HostSourceCreate,
    HostSourceMuteRequest,
    HostSourceList,
    SourceResumeProjection,
)


def test_capture_transition_schema_accepts_only_explicit_lifecycle_actions():
    for action in ("start", "pause", "resume", "stop"):
        assert CaptureTransitionRequest(action=action).action == action
    with pytest.raises(ValidationError):
        CaptureTransitionRequest(action="toggle")
    with pytest.raises(ValidationError):
        CaptureTransitionRequest(action="pause", capture_epoch=4)
    with pytest.raises(ValidationError):
        CaptureProjection(
            meeting_id=uuid4(), room_status="open", capture_state="idle",
            capture_epoch=0, controller_epoch=9,
        )


def test_guest_source_schema_cannot_link_waiting_entry_ids():
    with pytest.raises(ValidationError):
        GuestSourceCreate(
            source_label="Shared microphone",
            shared_names=["Attendee A"],
            waiting_entry_id=str(uuid4()),
        )
    with pytest.raises(ValidationError):
        GuestSourceCreate(source_label="Room microphone", shared_names=["x" * 121])
    with pytest.raises(ValidationError):
        GuestSourceCreate(source_label="Room microphone", participant_muted="false")


def test_host_source_roster_is_bounded_and_links_are_explicit():
    participant_id = uuid4()
    request = HostSourceCreate(
        source_label="Shared microphone",
        roster=[{"display_name": "Attendee A", "waiting_entry_id": participant_id}],
    )
    assert request.roster[0].waiting_entry_id == participant_id
    with pytest.raises(ValidationError):
        HostSourceCreate(source_label="Room", roster=[{"display_name": "A"}] * 65)


def test_mute_requests_are_strict_boolean_and_resume_allowlist_has_no_host_epoch():
    assert HostSourceMuteRequest(host_muted=True).host_muted is True
    assert GuestSourceMuteRequest(participant_muted=False).participant_muted is False
    with pytest.raises(ValidationError):
        GuestSourceMuteRequest(participant_muted="false")
    with pytest.raises(ValidationError):
        SourceResumeProjection(
            source_id=None, host_muted=False, participant_muted=False,
            capture_state="idle", capture_epoch=0, next_sequence_no=0,
            next_sample_offset=0, controller_epoch=9,
        )


def test_owner_source_list_has_a_bounded_response_shape():
    item = {
        "source_id": uuid4(), "source_kind": "host", "label": "Room microphone",
        "host_muted": False, "participant_muted": False, "roster": ["Host"],
    }
    with pytest.raises(ValidationError):
        HostSourceList(items=[item] * 17)
