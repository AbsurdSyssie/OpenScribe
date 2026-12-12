"""Database-backed recording coverage reconciliation with real sealed receipts."""
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select
import pytest

from app.models_mdt import MDTMeeting
from app.models_mdt_coverage_warnings import MDTPatientCoverageWarning
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.services.mdt_capture import create_mdt_source
from app.services.mdt_source_connections import open_mdt_source_connection
from app.services.mdt_recording_coverage import host_recording_coverage, reconcile_snapshot_recording_coverage
from app.services.mdt_rooms import add_mdt_patient
from app.services.mdt_timeline import select_mdt_patient
from app.services.telehealth_audio import TelehealthSourceSpan
from tests.test_mdt_ingestion import _accept, _seed_clock_anchors, _setup

def _setup_window(db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix):
    owner, room, source_id, started, _config, _written, now = _setup(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix=suffix,
    )
    scope = {
        "transcript_id": room["transcript_id"], "meeting_id": room["meeting_id"],
        "source_id": source_id, "capture_epoch": started["capture_epoch"],
        "actor_user_id": owner.id, "controller_epoch": started["controller_epoch"],
    }
    opened = open_mdt_source_connection(db_session, **scope, now=now + timedelta(seconds=4))
    _seed_clock_anchors(db_session, owner, room, source_id, started, now + timedelta(seconds=4),
                        source_generation_id=opened["generation_id"])
    return owner, room, source_id, started, scope, opened, now


def _snapshot(db, room, patient_id, *, cutoff, coverage_version=1):
    row = MDTPatientSourceSnapshot(
        id=uuid4(), transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        patient_id=patient_id, source_revision=1, patient_source_change_revision=0,
        recording_coverage_version=coverage_version, source_fingerprint="a" * 64,
        created_at=cutoff,
    )
    db.add(row)
    db.flush()
    return row


def _select(db, owner, room, started, patient_id, selected_at, *, revision):
    return select_mdt_patient(
        db, actor_user_id=owner.id, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"], controller_epoch=started["controller_epoch"],
        selected_patient_id=patient_id, expected_revision=revision, now=selected_at,
    )


def _warning_rows(db, snapshot_id):
    return db.scalars(select(MDTPatientCoverageWarning).where(
        MDTPatientCoverageWarning.snapshot_id == snapshot_id,
    ).order_by(MDTPatientCoverageWarning.interval_start, MDTPatientCoverageWarning.id)).all()


def _accept_delayed_gap_receipts(db, owner, room, source_id, started, *, now,
                                 generation_id, first_timeline_frame=32_000,
                                 first_offset=0, first_sequence=0):
    first, _job1, duplicate1 = _accept(
        db, owner, room, source_id, started, b"\x20\x00" * 8_000,
        sequence=first_sequence, offset=first_offset,
        spans=(TelehealthSourceSpan(0, 8_000, first_timeline_frame, first_timeline_frame + 8_000),),
        require_verified_timing=True, source_generation_id=generation_id,
        now=now + timedelta(seconds=12),
    )
    second, _job2, duplicate2 = _accept(
        db, owner, room, source_id, started, b"\x21\x00" * 8_000,
        sequence=first_sequence + 1, offset=first_offset + 8_000,
        spans=(TelehealthSourceSpan(0, 8_000, first_timeline_frame + 16_000,
                                    first_timeline_frame + 24_000),),
        require_verified_timing=True, source_generation_id=generation_id,
        now=now + timedelta(seconds=13),
    )
    assert not duplicate1 and not duplicate2
    return first, second


def test_late_sealed_receipts_reconcile_gap_per_snapshot_with_cutoff_and_idempotency(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-cutoff",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    overlapping_source = create_mdt_source(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_kind="host", source_label="Synthetic overlapping mic", actor_user_id=owner.id,
        controller_epoch=started["controller_epoch"], now=now + timedelta(seconds=4),
    )["source_id"]
    other_window = open_mdt_source_connection(
        db_session, transcript_id=room["transcript_id"], meeting_id=room["meeting_id"],
        source_id=overlapping_source, capture_epoch=started["capture_epoch"],
        actor_user_id=owner.id, controller_epoch=started["controller_epoch"],
        now=now + timedelta(seconds=4, milliseconds=100),
    )
    _seed_clock_anchors(
        db_session, owner, room, overlapping_source, started, now + timedelta(seconds=4, milliseconds=100),
        source_generation_id=other_window["generation_id"],
    )
    patient_a = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                patient_name="Synthetic A")["id"]
    patient_b = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                                patient_name="Synthetic B")["id"]
    _select(db_session, owner, room, started, patient_a, now + timedelta(seconds=8, milliseconds=400), revision=0)
    _select(db_session, owner, room, started, patient_b, now + timedelta(seconds=8, milliseconds=600), revision=1)
    _select(db_session, owner, room, started, patient_a, now + timedelta(seconds=8, milliseconds=700), revision=2)
    clipped_cutoff = now + timedelta(seconds=8, milliseconds=750)
    clipped_snapshot = _snapshot(db_session, room, patient_a, cutoff=clipped_cutoff)
    _select(db_session, owner, room, started, None, now + timedelta(seconds=8, milliseconds=800), revision=3)
    _select(db_session, owner, room, started, patient_a, now + timedelta(seconds=8, milliseconds=900), revision=4)
    full_cutoff = now + timedelta(seconds=9, milliseconds=600)
    full_snapshot = _snapshot(db_session, room, patient_a, cutoff=full_cutoff)

    # Audio timing falls before both snapshot cutoffs, but durable acceptance
    # happens afterward. The real intake path creates the HMAC seal and hints.
    first, second = _accept_delayed_gap_receipts(
        db_session, owner, room, source_id, started, now=now,
        generation_id=opened["generation_id"],
    )
    assert first.timing_evidence_json["status"] == "server_verified"
    assert second.timing_evidence_fingerprint
    assert second.coverage_predecessor_latest_at == first.coverage_last_latest_at
    overlap_receipt, _job, duplicate = _accept(
        db_session, owner, room, overlapping_source, started, b"\x23\x00" * 8_000,
        spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),),
        require_verified_timing=True, source_generation_id=other_window["generation_id"],
        now=now + timedelta(seconds=13, milliseconds=500),
    )
    assert not duplicate and overlap_receipt.timing_evidence_json["status"] == "server_verified"

    state = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=full_snapshot)
    rows = _warning_rows(db_session, full_snapshot.id)
    assert state["unknown"] is False
    assert len(rows) == 3
    assert all(row.kind == "recording_gap" and row.confidence == "certain" for row in rows)
    assert {row.source_id for row in rows} == {source_id}
    assert all(row.snapshot_id == full_snapshot.id for row in rows)
    assert len({row.evidence_id for row in rows}) == len(rows)
    assert all(row.interval_start is not None and row.interval_end is not None for row in rows)
    b_start, b_end = now + timedelta(seconds=8, milliseconds=600), now + timedelta(seconds=8, milliseconds=700)
    no_patient_start, no_patient_end = now + timedelta(seconds=8, milliseconds=800), now + timedelta(seconds=8, milliseconds=900)
    assert all(not (row.interval_start < b_end and row.interval_end > b_start) for row in rows)
    assert all(not (row.interval_start < no_patient_end and row.interval_end > no_patient_start)
               for row in rows)
    original = [(row.evidence_id, row.interval_start, row.interval_end) for row in rows]

    again = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=full_snapshot)
    assert again["unknown"] is False
    assert [(row.evidence_id, row.interval_start, row.interval_end)
            for row in _warning_rows(db_session, full_snapshot.id)] == original

    clipped = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=clipped_snapshot)
    clipped_rows = _warning_rows(db_session, clipped_snapshot.id)
    assert clipped["unknown"] is False
    assert len(clipped_rows) == 2
    assert all(row.snapshot_id == clipped_snapshot.id for row in clipped_rows)
    assert all(not (row.interval_start < b_end and row.interval_end > b_start)
               for row in clipped_rows)
    assert clipped_rows[-1].interval_end == clipped_cutoff

    # Add a later, separately gapped range in the same still-open generation.
    # Its verified UTC gap is wholly after the old immutable cutoff.
    third, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x22\x00" * 16_000,
        sequence=2, offset=16_000,
        spans=(TelehealthSourceSpan(0, 8_000, 56_000, 64_000),
               TelehealthSourceSpan(8_000, 16_000, 72_000, 80_000)),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=14),
    )
    assert not duplicate and third.timing_evidence_json["status"] == "server_verified"
    after_later_range = reconcile_snapshot_recording_coverage(
        db_session, owner_id=owner.id, header=full_snapshot,
    )
    assert after_later_range["unknown"] is False
    assert [(row.evidence_id, row.interval_start, row.interval_end)
            for row in _warning_rows(db_session, full_snapshot.id)] == original


@pytest.mark.parametrize("empty_intermediate", [False, True], ids=["direct", "empty-intermediate"])
def test_late_reconnect_endpoint_after_cutoff_is_clipped_to_old_patient_interval(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
    empty_intermediate,
):
    owner, room, source_id, started, scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-late-reconnect",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic late endpoint patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=400), revision=0)
    cutoff = now + timedelta(seconds=8, milliseconds=800)
    snapshot = _snapshot(db_session, room, patient, cutoff=cutoff)
    first, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x30\x00" * 8_000,
        sequence=0, offset=0,
        spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=10),
    )
    assert not duplicate

    # The next generation and its right endpoint are not authorized until after
    # this immutable snapshot cutoff. The later receipt can reveal only the
    # pre-cutoff portion of a source gap; it cannot extend the old warning.
    if empty_intermediate:
        empty_generation = open_mdt_source_connection(
            db_session, **scope, now=now + timedelta(seconds=10, milliseconds=250),
        )
        assert empty_generation["first_timeline_frame"] == first.timing_spans_json[-1]["timeline_end_frame"]
    later_generation = open_mdt_source_connection(
        db_session, **scope, now=now + timedelta(seconds=10, milliseconds=500),
    )
    _seed_clock_anchors(
        db_session, owner, room, source_id, started, now + timedelta(seconds=10, milliseconds=500),
        first_frame=later_generation["first_timeline_frame"],
        second_frame=later_generation["first_timeline_frame"] + 16_000,
        source_generation_id=later_generation["generation_id"],
    )
    later, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x31\x00" * 8_000,
        sequence=later_generation["next_sequence_no"],
        offset=later_generation["next_sample_offset"],
        spans=(TelehealthSourceSpan(0, 8_000, later_generation["first_timeline_frame"],
                                    later_generation["first_timeline_frame"] + 8_000),),
        require_verified_timing=True, source_generation_id=later_generation["generation_id"],
        now=now + timedelta(seconds=16),
    )
    assert not duplicate and later.created_at > cutoff
    assert later.gap_json is None
    assert later.timing_spans_json[0]["timeline_start_frame"] == first.timing_spans_json[-1]["timeline_end_frame"]

    state = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=snapshot)
    rows = _warning_rows(db_session, snapshot.id)
    assert state["unknown"] is False
    assert len(rows) == 1 and rows[0].kind == "recording_gap"
    assert rows[0].interval_end == cutoff
    assert rows[0].interval_start < cutoff


def test_unverified_receipt_is_unknown_and_does_not_create_a_warning(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-invalid-proof",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic unknown patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8), revision=0)
    unverified, _job, _duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x40\x00" * 8_000,
        sequence=0, offset=0, spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),),
        require_verified_timing=False,
        now=now + timedelta(seconds=10),
    )
    assert unverified.capture_window_id is None
    unverified_snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=11))
    unknown = reconcile_snapshot_recording_coverage(
        db_session, owner_id=owner.id, header=unverified_snapshot,
    )
    assert unknown["unknown"] is True
    assert _warning_rows(db_session, unverified_snapshot.id) == []


@pytest.mark.parametrize("tamper", ["timing_seal", "index_hint"])
def test_tampered_sealed_timing_or_index_hint_is_unknown_not_a_certain_warning(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, tamper,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-tampered-proof",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=25))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic tamper patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=600), revision=0)
    _first, second = _accept_delayed_gap_receipts(
        db_session, owner, room, source_id, started, now=now,
        generation_id=opened["generation_id"],
    )
    assert second.timing_evidence_fingerprint
    if tamper == "timing_seal":
        changed = deepcopy(second.timing_evidence_json)
        changed["source_mute_boundary"] = (now - timedelta(days=1)).isoformat()
        second.timing_evidence_json = changed
    else:
        second.coverage_predecessor_latest_at = second.coverage_predecessor_latest_at + timedelta(seconds=1)
    db_session.flush()
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=10))
    result = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=snapshot)
    assert result["unknown"] is True
    assert _warning_rows(db_session, snapshot.id) == []


def test_tampered_internal_span_bound_is_unknown_not_silently_skipped(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-span-bound-tamper",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic span bound patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=600), revision=0)
    spans = (TelehealthSourceSpan(0, 8_000, 32_000, 40_000),
             TelehealthSourceSpan(8_000, 16_000, 48_000, 56_000))
    receipt, _job, _duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x42\x00" * 16_000,
        spans=spans, require_verified_timing=True,
        source_generation_id=opened["generation_id"], now=now + timedelta(seconds=12),
    )
    changed = deepcopy(receipt.timing_evidence_json)
    changed["span_bounds"][1]["utc_earliest"] = (now + timedelta(seconds=20)).isoformat()
    receipt.timing_evidence_json = changed
    db_session.flush()
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=14))
    result = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=snapshot)
    assert result["unknown"] is True
    assert _warning_rows(db_session, snapshot.id) == []


def test_legacy_markers_remain_unknown_and_active_empty_window_has_no_sticky_warning(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, _opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, "coverage-legacy-open",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic legacy patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=5), revision=0)
    active = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=6))
    state = reconcile_snapshot_recording_coverage(db_session, owner_id=owner.id, header=active)
    assert state["unknown"] is False
    assert _warning_rows(db_session, active.id) == []

    legacy_snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=7),
                                 coverage_version=None)
    assert reconcile_snapshot_recording_coverage(
        db_session, owner_id=owner.id, header=legacy_snapshot,
    )["unknown"] is True
    assert _warning_rows(db_session, legacy_snapshot.id) == []

    meeting = db_session.get(MDTMeeting, room["meeting_id"])
    meeting.capture_coverage_version = None
    db_session.flush()
    current = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert current["status_unknown"] is True
    legacy_meeting_snapshot = _snapshot(db_session, room, patient,
                                        cutoff=now + timedelta(seconds=8), coverage_version=1)
    assert reconcile_snapshot_recording_coverage(
        db_session, owner_id=owner.id, header=legacy_meeting_snapshot,
    )["unknown"] is True
    assert _warning_rows(db_session, legacy_meeting_snapshot.id) == []
