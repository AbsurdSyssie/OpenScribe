from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4
import runpy

import pytest
from sqlalchemy import delete, select

from app.errors import AppError
from app.models import TeamRole, TeamStatus, Transcript, User, UserStatus, utcnow
from app.models_mdt import MDTMeeting, MDTPatientAgendaEntry
from app.services.content_crypto import is_encrypted_envelope
from app.services.mdt_rooms import (
    add_mdt_patient,
    create_mdt_meeting,
    delete_mdt_meeting,
    list_mdt_agenda,
    list_mdt_meetings,
    normalize_nhs_number,
    read_mdt_meeting,
    update_mdt_patient,
)
from app.services.mdt_control import acquire_host_controller, transition_capture
from app.services.mdt_timeline import select_mdt_patient
from app.services.transcripts import get_active_owner_transcript
from app.web.transcribe_workspace import list_transcript_history_page


def test_mdt_migration_is_head_relative_and_schema_cascades_from_retention_root():
    migration = runpy.run_path(str(Path(__file__).parents[1] / "alembic/versions/mdt20261211a_add_mdt_meeting_and_agenda_roots.py"))
    assert migration["revision"] == "mdt20261211a"
    assert migration["down_revision"] == "dc6a41fe32b7"
    assert str(Transcript.__table__.c.is_mdt.server_default.arg).lower() == "false"
    room = MDTMeeting.__table__
    assert any(constraint.name == "uq_mdt_meetings_transcript" for constraint in room.constraints)
    assert next(iter(room.c.transcript_id.foreign_keys)).ondelete == "CASCADE"
    assert next(iter(MDTPatientAgendaEntry.__table__.c.meeting_id.foreign_keys)).ondelete == "CASCADE"


def test_create_mdt_meeting_creates_marked_generic_root_and_preserves_example_pending(db_session, make_user):
    owner = make_user(email=f"mdt-owner-{uuid4()}@example.com")
    owner.example_consultation_pending = True
    db_session.commit()

    result = create_mdt_meeting(db_session, owner, name="Neurology review", meeting_date=date(2026, 12, 11))

    root = db_session.get(Transcript, result["transcript_id"])
    meeting = db_session.get(MDTMeeting, result["meeting_id"])
    assert root is not None and root.is_mdt is True
    assert root.title == "MDT meeting"
    assert root.retention_days_applied == owner.team.default_retention_days
    assert owner.example_consultation_pending is True
    assert meeting is not None and meeting.transcript_id == root.id
    assert is_encrypted_envelope(meeting.name_encrypted)
    assert is_encrypted_envelope(meeting.date_encrypted)
    assert "Neurology review" not in meeting.name_encrypted
    assert "2026-12-11" not in meeting.date_encrypted
    detail = read_mdt_meeting(db_session, owner, transcript_id=result["transcript_id"])
    assert detail["retention_expires_at"] == root.retention_expires_at
    assert detail["retention_expires_at"].tzinfo is not None
    assert list_mdt_meetings(db_session, owner)[0]["retention_expires_at"] == root.retention_expires_at


def test_delete_mdt_meeting_cascades_and_uses_durable_audio_cleanup(db_session, make_user, monkeypatch):
    from app.models import Transcript, TranscriptIngestionJob
    from app.models_mdt_access import MDTInvitation
    from tests.test_mdt_results import _accepted_receipt

    owner = make_user(email=f"mdt-delete-{uuid4()}@example.com")
    room, _source, _receipt, job, _attempt = _accepted_receipt(db_session, owner)
    patient = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic Patient",
    )
    secret_ref = f"synthetic-mdt-cleanup/{uuid4()}"
    job.source_audio_vault_ref = secret_ref
    job.source_audio_expires_at = utcnow() + timedelta(hours=1)
    job_id = job.id
    invitation = MDTInvitation(
        meeting_id=room["meeting_id"], team_id_at_issue=owner.team_id,
        selector=f"synthetic-{uuid4().hex}", token_digest="a" * 64,
        status="active", expires_at=utcnow() + timedelta(hours=1),
    )
    db_session.add(invitation)
    db_session.flush()
    invitation_id = invitation.id
    db_session.commit()
    deleted_refs = []
    monkeypatch.setattr(
        "app.services.transcripts.delete_transcript_ingestion_source_audio",
        lambda *, secret_ref: deleted_refs.append(secret_ref),
    )

    delete_mdt_meeting(
        db_session, owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )

    assert db_session.get(Transcript, room["transcript_id"]) is None
    assert db_session.get(MDTPatientAgendaEntry, patient["id"]) is None
    assert db_session.get(MDTInvitation, invitation_id) is None
    assert db_session.get(TranscriptIngestionJob, job_id) is None
    assert deleted_refs == [secret_ref]


def test_mdt_meeting_root_and_room_rollback_together_when_encryption_fails(db_session, make_user, monkeypatch):
    owner = make_user(email=f"mdt-rollback-{uuid4()}@example.com")
    original = __import__("app.services.mdt_rooms", fromlist=["_encrypt"])._encrypt

    def fail_date_encryption(db, **kwargs):
        if kwargs["field"] == "date_encrypted":
            raise RuntimeError("synthetic encryption failure")
        return original(db, **kwargs)

    monkeypatch.setattr("app.services.mdt_rooms._encrypt", fail_date_encryption)
    with pytest.raises(RuntimeError, match="synthetic encryption failure"):
        create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 1, 1))
    assert db_session.scalar(select(Transcript.id).where(Transcript.owner_user_id == owner.id, Transcript.is_mdt.is_(True))) is None
    assert db_session.scalar(select(MDTMeeting.id)) is None


def test_inactive_owner_or_team_cannot_create_unreadable_room(db_session, make_user):
    owner = make_user(email=f"mdt-inactive-owner-{uuid4()}@example.com")
    owner.status = UserStatus.disabled
    db_session.commit()
    with pytest.raises(AppError):
        create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 1, 1))
    assert db_session.scalar(select(Transcript.id).where(Transcript.owner_user_id == owner.id, Transcript.is_mdt.is_(True))) is None

    active_owner = make_user(email=f"mdt-inactive-team-{uuid4()}@example.com", team=owner.team)
    active_owner.team.status = TeamStatus.suspended
    db_session.commit()
    with pytest.raises(AppError):
        create_mdt_meeting(db_session, active_owner, name="Synthetic room", meeting_date=date(2026, 1, 1))
    assert db_session.scalar(select(Transcript.id).where(Transcript.owner_user_id == active_owner.id, Transcript.is_mdt.is_(True))) is None


def test_agenda_fields_are_encrypted_and_round_trip_through_owner_service(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic case conference", meeting_date=date(2026, 12, 11))

    patient = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic Patient",
        hospital_id="HOSP-1042", nhs_number="999 000 0018", date_of_birth=date(1980, 4, 3),
    )
    stored = db_session.get(MDTPatientAgendaEntry, patient["id"])
    assert stored is not None
    assert all(is_encrypted_envelope(value) for value in (
        stored.patient_name_encrypted, stored.hospital_id_encrypted,
        stored.nhs_number_encrypted, stored.date_of_birth_encrypted,
    ))
    assert "Synthetic Patient" not in stored.patient_name_encrypted
    assert "9990000018" not in stored.nhs_number_encrypted
    assert list_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"]) == [{
        "id": patient["id"], "position": 1, "patient_number": 1, "deferred": False,
        "patient_name": "Synthetic Patient",
        "patient_name_is_fallback": False,
        "hospital_id": "HOSP-1042", "nhs_number": "9990000018", "date_of_birth": "1980-04-03",
        "has_discussion": False,
    }]
    assert read_mdt_meeting(db_session, owner, transcript_id=room["transcript_id"])["name"] == "Synthetic case conference"


@pytest.mark.parametrize("patient_name", [None, "", "   "])
def test_optional_patient_name_uses_position_fallback_and_can_be_cleared(db_session, make_user, patient_name):
    owner = make_user(email=f"mdt-no-name-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    patient = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name=patient_name,
    )
    assert patient["position"] == 1
    assert patient["patient_name"] == "Patient 1"
    assert patient["patient_name_is_fallback"] is True
    stored = db_session.get(MDTPatientAgendaEntry, patient["id"])
    assert stored is not None
    assert is_encrypted_envelope(stored.patient_name_encrypted)
    assert list_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"])[0]["patient_name_is_fallback"] is True

    renamed = update_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_id=patient["id"],
        patient_name="Synthetic Named", hospital_id=None, nhs_number=None, date_of_birth=None,
        fields_set={"patient_name"},
    )
    assert renamed["patient_name"] == "Synthetic Named"
    assert renamed["patient_name_is_fallback"] is False
    for empty_name in (None, "", "   "):
        cleared = update_mdt_patient(
            db_session, owner, transcript_id=room["transcript_id"], patient_id=patient["id"],
            patient_name=empty_name, hospital_id=None, nhs_number=None, date_of_birth=None,
            fields_set={"patient_name"},
        )
        assert cleared["patient_name"] == "Patient 1"
        assert cleared["patient_name_is_fallback"] is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("999 000 0018", "9990000018"),
        ("999-000-0018", "9990000018"),
        (None, None),
        ("   ", None),
    ],
)
def test_nhs_number_format_and_check_digit_valid(value, expected):
    assert normalize_nhs_number(value) == expected


@pytest.mark.parametrize("value", ["9990000017", "1234567890", "999 000 001", "999.000.0018", "12345678901"])
def test_nhs_number_rejects_invalid_format_or_check_digit(value):
    with pytest.raises(AppError) as exc:
        normalize_nhs_number(value)
    assert exc.value.status_code == 422


def test_duplicate_identifier_warning_is_within_meeting_and_does_not_merge(db_session, make_user):
    owner = make_user(email=f"mdt-duplicate-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    first = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic A",
        hospital_id="R-21", nhs_number="9990000018",
    )
    second = add_mdt_patient(
        db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic B",
        hospital_id="R-21", nhs_number="999-000-0018",
    )
    assert second["id"] != first["id"]
    assert second["duplicate_warnings"] == [{
        "agenda_entry_id": first["id"], "matched_identifiers": ["hospital_id", "nhs_number"],
    }]
    assert len(list_mdt_agenda(db_session, owner, transcript_id=room["transcript_id"])) == 2


def test_mdt_room_is_owner_only_and_denies_admin_leader_and_other_owner(db_session, make_user, make_team):
    owner = make_user(email=f"mdt-access-owner-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    leader = make_user(email=f"mdt-leader-{uuid4()}@example.com", team=owner.team, team_role=TeamRole.leader)
    other_team = make_team(name=f"MDT Other Team {uuid4()}")
    other_team_owner = make_user(email=f"mdt-other-owner-{uuid4()}@example.com", team=other_team)
    admin = make_user(email=f"mdt-admin-{uuid4()}@example.com", is_system_admin=True)

    for actor in (leader, other_team_owner, admin):
        with pytest.raises(AppError) as exc:
            read_mdt_meeting(db_session, actor, transcript_id=room["transcript_id"])
        assert exc.value.status_code == 404
    with pytest.raises(AppError) as exc:
        create_mdt_meeting(db_session, admin, name="Synthetic room", meeting_date=date(2026, 1, 1))
    assert exc.value.status_code == 403


def test_expired_mdt_root_is_rejected_before_decrypt(db_session, make_user, monkeypatch):
    owner = make_user(email=f"mdt-expired-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    root = db_session.get(Transcript, room["transcript_id"])
    root.retention_expires_at = utc_past = utcnow() - timedelta(seconds=1)
    db_session.commit()
    monkeypatch.setattr("app.services.mdt_rooms._decrypt", lambda *_args, **_kwargs: pytest.fail("expired content decrypted"))
    with pytest.raises(AppError) as exc:
        read_mdt_meeting(db_session, owner, transcript_id=room["transcript_id"])
    assert exc.value.status_code == 404
    assert root.retention_expires_at == utc_past


def test_ordinary_transcript_surfaces_exclude_mdt_roots(db_session, make_user):
    owner = make_user(email=f"mdt-isolation-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    with pytest.raises(AppError) as exc:
        get_active_owner_transcript(db_session, owner, transcript_id=room["transcript_id"])
    assert exc.value.status_code == 404
    assert all(item["id"] != room["transcript_id"] for item in list_transcript_history_page(db_session, owner)["items"])
    from app.services.consultation_split_locks import lock_consultation_split_source_scope
    from app.services.telehealth_capture import _owner_transcript_locked
    from app.services.transcript_streaming import _lock_owner_transcript

    assert lock_consultation_split_source_scope(
        db_session, owner_user_id=owner.id, transcript_id=room["transcript_id"],
    ) is None
    with pytest.raises(AppError):
        _owner_transcript_locked(db_session, owner, transcript_id=room["transcript_id"])
    with pytest.raises(AppError):
        _lock_owner_transcript(db_session, owner_user_id=owner.id, transcript_id=room["transcript_id"], now=utcnow())


def test_deleting_root_cascades_to_meeting_and_agenda(db_session, make_user):
    owner = make_user(email=f"mdt-cascade-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic room", meeting_date=date(2026, 12, 11))
    add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"], patient_name="Synthetic Patient")

    db_session.execute(delete(Transcript).where(Transcript.id == room["transcript_id"]))
    db_session.commit()

    assert db_session.get(MDTMeeting, room["meeting_id"]) is None
    assert db_session.scalar(select(MDTPatientAgendaEntry.id)) is None


def test_recording_locks_agenda_edits_until_capture_is_paused(db_session, make_user):
    owner = make_user(email=f"mdt-agenda-scope-{uuid4()}@example.com")
    room = create_mdt_meeting(db_session, owner, name="Synthetic scoped meeting", meeting_date=date(2026, 12, 11))
    scope = dict(actor_user_id=owner.id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"])
    patient_a = add_mdt_patient(db_session, owner, transcript_id=scope["transcript_id"], patient_name="Synthetic A")
    patient_b = add_mdt_patient(db_session, owner, transcript_id=scope["transcript_id"], patient_name="Synthetic B")
    from tests.mdt_capture_fixtures import open_room_with_selected_patient
    control, _selected_patient = open_room_with_selected_patient(
        db_session, owner=owner, room=room, patient_id=patient_a["id"],
    )
    scope["controller_epoch"] = control["controller_epoch"]

    def rename(row):
        return update_mdt_patient(
            db_session, owner, transcript_id=room["transcript_id"], patient_id=row["id"],
            patient_name="Synthetic amended name", hospital_id=None, nhs_number=None, date_of_birth=None,
            fields_set={"patient_name"},
        )

    transition_capture(db_session, **scope, action="start")
    with pytest.raises(AppError) as active_patient:
        rename(patient_a)
    assert active_patient.value.code == "mdt_agenda_locked"
    db_session.commit()
    with pytest.raises(AppError) as wrong_patient:
        rename(patient_b)
    assert wrong_patient.value.code == "mdt_agenda_locked"
    with pytest.raises(AppError) as adding_during_discussion:
        add_mdt_patient(db_session, owner, transcript_id=scope["transcript_id"], patient_name="Synthetic C")
    assert adding_during_discussion.value.code == "mdt_agenda_locked"
    transition_capture(db_session, **scope, action="pause")
    assert rename(patient_a)["patient_name"] == "Synthetic amended name"

    select_mdt_patient(db_session, **scope, selected_patient_id=None)
    db_session.commit()
    assert rename(patient_b)["patient_name"] == "Synthetic amended name"
    assert add_mdt_patient(db_session, owner, transcript_id=scope["transcript_id"], patient_name="Synthetic C")["position"] == 3
