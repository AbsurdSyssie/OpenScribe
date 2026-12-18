"""Synthetic host-only preferences and recording-epoch boundaries."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError
from fastapi import Response
from sqlalchemy import select

from app.errors import AppError
from app.main import AuthenticatedContext
from app.models_mdt_capture import MDTSource
from app.routes.mdt_capture_api import (
    GuestSourceCreate, HostSourceCreate, SourceDiarizationRequest, host_register_source,
)
from app.services.mdt_capture import create_mdt_source
from app.services.mdt_control import acquire_host_controller, open_mdt_meeting, transition_capture
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_timeline import select_mdt_patient
from app.services.mdt_source_settings import set_mdt_source_diarization


@pytest.fixture
def source_settings_room(db_session, make_user):
    owner = make_user(email=f"mdt-settings-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic source settings", meeting_date=date(2026, 12, 12))
    now = datetime.now(timezone.utc) + timedelta(seconds=2)
    opened = open_mdt_meeting(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    control_epoch = opened["controller_epoch"]
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic patient")
    selected = select_mdt_patient(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=control_epoch,
        selected_patient_id=patient["id"], expected_revision=0, now=now,
    )
    source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        actor_user_id=owner.id, controller_epoch=control_epoch,
        source_kind="host", source_label="Synthetic microphone", now=now,
    )
    args = dict(actor_user_id=owner.id, transcript_id=room["transcript_id"],
                meeting_id=room["meeting_id"], source_id=source["source_id"],
                controller_epoch=control_epoch, now=now)
    return owner, args, selected["revision"]


def _new_host_registration_scope(db_session, owner):
    room = create_mdt_meeting(db_session, owner, name="Synthetic source registration",
                              meeting_date=date(2026, 12, 12))
    now = datetime.now(timezone.utc) + timedelta(seconds=2)
    control = acquire_host_controller(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], now=now,
    )
    return room, control["controller_epoch"], now


def _register_source(db_session, owner, room, epoch, *, diarization_enabled):
    return host_register_source(
        room["transcript_id"], room["meeting_id"],
        HostSourceCreate(source_label="Synthetic microphone", diarization_enabled=diarization_enabled),
        Response(), epoch, AuthenticatedContext(owner, None, "synthetic"), db_session,
    )


def test_diarization_input_is_explicit_strict_boolean_and_host_only():
    assert HostSourceCreate(source_label="Synthetic microphone").diarization_enabled is False
    assert HostSourceCreate(source_label="Synthetic microphone", diarization_enabled=True).diarization_enabled is True
    for invalid in ("true", "false", 1, 0, None):
        with pytest.raises(ValidationError):
            SourceDiarizationRequest(diarization_enabled=invalid)
    with pytest.raises(ValidationError):
        GuestSourceCreate(source_label="Synthetic microphone", diarization_enabled=True)


def test_host_can_opt_in_when_idle_and_disable_without_provider_access(
    db_session, source_settings_room, monkeypatch,
):
    owner, args, _selection_revision = source_settings_room
    checked_teams = []
    monkeypatch.setattr("app.services.mdt_source_settings.require_mdt_diarization_provider",
                        lambda _db, *, team_id: checked_teams.append(team_id))
    result = set_mdt_source_diarization(db_session, **args, enabled=True)
    assert result == {"source_id": args["source_id"], "diarization_enabled": True}
    assert checked_teams == [owner.team_id]
    assert db_session.get(MDTSource, args["source_id"]).diarization_enabled is True
    result = set_mdt_source_diarization(db_session, **args, enabled=False)
    assert result["diarization_enabled"] is False
    assert checked_teams == [owner.team_id]


def test_unsupported_provider_does_not_change_preference(db_session, source_settings_room, monkeypatch):
    _owner, args, _selection_revision = source_settings_room

    def unavailable(*_args, **_kwargs):
        raise AppError(409, "mdt_diarization_unavailable", "Synthetic unsupported provider")

    monkeypatch.setattr("app.services.mdt_source_settings.require_mdt_diarization_provider", unavailable)
    with pytest.raises(AppError) as rejected:
        set_mdt_source_diarization(db_session, **args, enabled=True)
    assert rejected.value.code == "mdt_diarization_unavailable"
    assert db_session.get(MDTSource, args["source_id"]).diarization_enabled is False


def test_setting_cannot_change_during_recording_and_resume_starts_new_epoch(
    db_session, source_settings_room, monkeypatch,
):
    _owner, args, selection_revision = source_settings_room
    control_args = {key: value for key, value in args.items() if key != "source_id"}
    first = transition_capture(db_session, **control_args, action="start",
                               expected_selection_revision=selection_revision)
    with pytest.raises(AppError) as recording:
        set_mdt_source_diarization(db_session, **args, enabled=True)
    assert recording.value.code == "mdt_source_settings_recording"
    assert db_session.get(MDTSource, args["source_id"]).diarization_enabled is False
    transition_capture(db_session, **control_args, action="pause")
    monkeypatch.setattr("app.services.mdt_source_settings.require_mdt_diarization_provider", lambda *_a, **_k: None)
    set_mdt_source_diarization(db_session, **args, enabled=True)
    second = transition_capture(db_session, **control_args, action="resume")
    assert second["capture_epoch"] == first["capture_epoch"] + 1


def test_wrong_owner_wrong_room_and_stale_controller_cannot_change_setting(
    db_session, source_settings_room, make_user,
):
    owner, args, _selection_revision = source_settings_room
    other = make_user(email=f"mdt-settings-other-{uuid4()}@example.com", team=owner.team)
    cases = (
        ({"actor_user_id": other.id}, 404),
        ({"meeting_id": uuid4()}, 404),
        ({"source_id": uuid4()}, 404),
        ({"controller_epoch": args["controller_epoch"] + 1}, 409),
    )
    for change, status in cases:
        with pytest.raises(AppError) as rejected:
            set_mdt_source_diarization(db_session, **{**args, **change}, enabled=False)
        assert rejected.value.status_code == status
    assert db_session.get(MDTSource, args["source_id"]).diarization_enabled is False


def test_host_source_create_checks_provider_after_auth_and_before_creation(
    db_session, make_user, monkeypatch,
):
    owner = make_user(email=f"mdt-source-create-{uuid4()}@example.com")
    room, epoch, _now = _new_host_registration_scope(db_session, owner)
    from app.routes import mdt_capture_api

    events = []
    original_authorize = mdt_capture_api.assert_mdt_host_controller
    original_create = mdt_capture_api.create_mdt_source

    def authorize(*args, **kwargs):
        events.append("authorize")
        return original_authorize(*args, **kwargs)

    def check_provider(_db, *, team_id):
        events.append(("provider", team_id))

    def create(*args, **kwargs):
        events.append("create")
        return original_create(*args, **kwargs)

    monkeypatch.setattr(mdt_capture_api, "assert_mdt_host_controller", authorize)
    monkeypatch.setattr(mdt_capture_api, "require_mdt_diarization_provider", check_provider)
    monkeypatch.setattr(mdt_capture_api, "create_mdt_source", create)
    result = _register_source(db_session, owner, room, epoch, diarization_enabled=True)
    assert result.diarization_enabled is True
    assert events == ["authorize", ("provider", owner.team_id), "create"]
    saved = db_session.get(MDTSource, result.source_id)
    assert saved is not None and saved.diarization_enabled is True


def test_host_source_create_unsupported_provider_has_no_source_side_effect(
    db_session, make_user, monkeypatch,
):
    owner = make_user(email=f"mdt-source-create-no-provider-{uuid4()}@example.com")
    room, epoch, _now = _new_host_registration_scope(db_session, owner)

    def unavailable(*_args, **_kwargs):
        raise AppError(409, "mdt_diarization_unavailable", "Synthetic unsupported provider")

    monkeypatch.setattr("app.routes.mdt_capture_api.require_mdt_diarization_provider", unavailable)
    with pytest.raises(AppError) as rejected:
        _register_source(db_session, owner, room, epoch, diarization_enabled=True)
    assert rejected.value.code == "mdt_diarization_unavailable"
    assert db_session.scalars(select(MDTSource.id).where(MDTSource.meeting_id == room["meeting_id"])).all() == []


def test_host_source_create_false_skips_provider_lookup(db_session, make_user, monkeypatch):
    owner = make_user(email=f"mdt-source-create-optout-{uuid4()}@example.com")
    room, epoch, _now = _new_host_registration_scope(db_session, owner)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("provider capability should not be checked for opt-out")

    monkeypatch.setattr("app.routes.mdt_capture_api.require_mdt_diarization_provider", unexpected)
    result = _register_source(db_session, owner, room, epoch, diarization_enabled=False)
    assert result.diarization_enabled is False


@pytest.mark.parametrize("auth_case", ["wrong_owner", "stale_epoch"])
def test_host_source_create_authorization_precedes_provider_lookup(
    db_session, make_user, monkeypatch, auth_case,
):
    owner = make_user(email=f"mdt-source-create-auth-{uuid4()}@example.com")
    room, epoch, _now = _new_host_registration_scope(db_session, owner)
    other = make_user(email=f"mdt-source-create-other-{uuid4()}@example.com", team=owner.team)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("provider capability must not be resolved before authorization")

    monkeypatch.setattr("app.routes.mdt_capture_api.require_mdt_diarization_provider", unexpected)
    with pytest.raises(AppError):
        host_register_source(
            room["transcript_id"], room["meeting_id"],
            HostSourceCreate(source_label="Synthetic microphone", diarization_enabled=True),
            Response(), epoch if auth_case == "wrong_owner" else epoch + 1,
            AuthenticatedContext(other if auth_case == "wrong_owner" else owner, None, "synthetic"),
            db_session,
        )
    assert db_session.scalars(select(MDTSource.id).where(MDTSource.meeting_id == room["meeting_id"])).all() == []
