"""Lifecycle boundaries for owner recording-coverage projections and warnings."""
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.models import Transcript, TranscriptIngestionJob, TranscriptIngestionJobStatus
from app.models_mdt import MDTMeeting
from app.models_mdt_capture import MDTSource
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_coverage_warnings import MDTPatientCoverageWarning
from app.models_mdt_deletion import MDTContributionDeletion, MDTContributionErasedAudioRange
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.services.mdt_access import authorize_guest, revoke_participant
from app.services.mdt_capture import create_mdt_source
from app.services.mdt_recording_coverage import host_recording_coverage, reconcile_snapshot_recording_coverage
from app.services.mdt_rooms import add_mdt_patient, create_mdt_meeting
from app.services.mdt_source_connections import open_mdt_source_connection
from app.services.mdt_control import acquire_host_controller, transition_capture
from tests.test_mdt_access import _admit_guest
from tests.test_mdt_ingestion import _accept
from tests.test_mdt_recording_coverage_cutoff import (
    _accept_delayed_gap_receipts, _select, _setup_window, _snapshot, _warning_rows,
)


def test_current_processing_counts_are_scoped_and_separate_from_coverage_warnings(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-processing-lifecycle",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=30))
    first, second = _accept_delayed_gap_receipts(
        db_session, owner, room, source_id, started, now=now,
        generation_id=opened["generation_id"],
    )
    first_job = db_session.get(TranscriptIngestionJob, first.ingestion_job_id)
    second_job = db_session.get(TranscriptIngestionJob, second.ingestion_job_id)
    first_job.status = TranscriptIngestionJobStatus.processing
    second_job.status = TranscriptIngestionJobStatus.failed
    db_session.flush()

    other_owner = make_user(
        email=f"coverage-processing-other-{uuid4()}@example.com", team=owner.team,
    )
    other_room = create_mdt_meeting(
        db_session, other_owner, name="Synthetic other coverage room", meeting_date=now.date(),
    )
    other_controller = acquire_host_controller(
        db_session, actor_user_id=other_owner.id, transcript_id=other_room["transcript_id"],
        meeting_id=other_room["meeting_id"], now=now + timedelta(seconds=20),
    )
    other_source = create_mdt_source(
        db_session, transcript_id=other_room["transcript_id"], meeting_id=other_room["meeting_id"],
        source_kind="host", source_label="Synthetic other room mic", actor_user_id=other_owner.id,
        controller_epoch=other_controller["controller_epoch"], now=now + timedelta(seconds=21),
    )
    other_capture = transition_capture(
        db_session, actor_user_id=other_owner.id, transcript_id=other_room["transcript_id"],
        meeting_id=other_room["meeting_id"], controller_epoch=other_controller["controller_epoch"],
        action="start", now=now + timedelta(seconds=22),
    )
    other_started = {**other_capture, "controller_epoch": other_controller["controller_epoch"]}
    _other_receipt, other_job, _duplicate = _accept(
        db_session, other_owner, other_room, other_source["source_id"], other_started,
        b"\x50\x00" * 8_000, now=now + timedelta(seconds=23),
    )
    other_job.status = TranscriptIngestionJobStatus.failed
    db_session.flush()

    # A snapshot receives only persisted coverage warnings. Processing remains
    # a room-current projection and is never copied into the snapshot summary.
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic processing patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=400), revision=1)
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=15))
    snapshot_state = reconcile_snapshot_recording_coverage(
        db_session, owner_id=owner.id, header=snapshot,
    )
    assert {"processing", "pending_count", "failed_count"}.isdisjoint(snapshot_state)
    assert not hasattr(snapshot, "processing")

    current = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    assert current["status_unknown"] is False
    assert any(item["kind"] == "recording_gap" and item["source_id"] == source_id
               for item in current["warnings"])
    assert current["processing"] == [{
        "source_id": source_id,
        "source_label": "Synthetic host mic",
        "pending_count": 1,
        "failed_count": 1,
    }]
    assert other_source["source_id"] not in {item["source_id"] for item in current["processing"]}

    # Projection integration only: seed the same content-free audio fence
    # created by deletion service, without claiming the deletion workflow was
    # exercised here. Erased receipts no longer contribute processing counts.
    operation_id = uuid4()
    db_session.add(MDTContributionDeletion(
        id=operation_id, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        request_id=uuid4(), selection_digest="d" * 64,
    ))
    db_session.flush()
    db_session.add(MDTContributionErasedAudioRange(
        operation_id=operation_id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], receipt_id=first.id, source_id=source_id,
        start_sample_offset=first.first_sample_offset,
        end_sample_offset=first.first_sample_offset + 1,
    ))
    db_session.flush()
    after_erasure = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    assert after_erasure["processing"] == [{
        "source_id": source_id,
        "source_label": "Synthetic host mic",
        "pending_count": 0,
        "failed_count": 1,
    }]
    assert any(item["kind"] == "recording_gap" for item in after_erasure["warnings"])


def test_revoked_participant_source_history_remains_visible_to_owner_under_root(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, _host_source_id, started, _scope, _opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-revoked-history",
    )
    browser = f"coverage-revoke-{uuid4()}"
    waiting, guest_grant = _admit_guest(
        db_session, owner, room, display_name="Synthetic revoked attendee",
        browser=browser,
    )
    guest = authorize_guest(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        selector=guest_grant.selector, token=guest_grant.token, browser_binding=browser,
    )
    assert guest.waiting_entry_id == guest_grant.waiting_entry_id
    participant_source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="participant", source_label="Synthetic participant source", guest=guest,
        now=now + timedelta(seconds=5),
    )
    generation = open_mdt_source_connection(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=participant_source["source_id"], capture_epoch=started["capture_epoch"],
        guest=guest, now=now + timedelta(seconds=6),
    )
    revoke_participant(
        db_session, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], waiting_entry_id=waiting.waiting_entry_id,
        now=now + timedelta(seconds=7),
    )
    source_row = db_session.get(MDTSource, participant_source["source_id"])
    assert source_row is not None
    window = db_session.get(MDTCaptureWindow, generation["generation_id"])
    assert window is not None and window.terminal_reason == "revoked"

    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    projection = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
    )
    historical = [item for item in projection["warnings"]
                  if item["source_id"] == participant_source["source_id"]]
    assert len(historical) == 1
    assert historical[0]["kind"] == "capture_unconfirmed"
    assert historical[0]["source_label"] == "Synthetic participant source"


def test_persisted_coverage_warning_scope_and_root_cascade_use_real_gap(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-warning-cascade",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic cascade patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=400), revision=1)
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=10))
    _accept_delayed_gap_receipts(
        db_session, owner, room, source_id, started, now=now,
        generation_id=opened["generation_id"],
    )
    state = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=snapshot)
    assert state["unknown"] is False
    rows = _warning_rows(db_session, snapshot.id)
    assert rows
    assert all(row.snapshot_id == snapshot.id
               and row.transcript_id == room["transcript_id"]
               and row.meeting_id == room["meeting_id"]
               and row.source_id == source_id
               and row.kind == "recording_gap"
               for row in rows)

    # Deleting the retention root cascades through the room/snapshot warning FK
    # chain. This exercises real persisted rows and constraints in the DB suite.
    db_session.delete(db_session.get(Transcript, room["transcript_id"]))
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(MDTPatientCoverageWarning).where(
        MDTPatientCoverageWarning.snapshot_id == snapshot.id,
    )) == 0
