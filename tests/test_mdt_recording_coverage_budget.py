"""Request-wide metadata/body budgets for batched MDT coverage projections."""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import event

from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.services import mdt_coverage_evidence as coverage_evidence
from app.services import mdt_recording_coverage as coverage_service
from app.services.mdt_recording_coverage import draft_recording_coverage, host_recording_coverage
from app.services.mdt_rooms import add_mdt_patient
from app.services.telehealth_audio import TelehealthSourceSpan
from tests.test_mdt_ingestion import _accept
from tests.test_mdt_recording_coverage_cutoff import (
    _accept_delayed_gap_receipts, _select, _setup_window, _snapshot,
)


def _request_budget_fixture(db_session, make_user, make_stt_config, make_stt_selection,
                            monkeypatch, *, suffix):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch, suffix,
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=30))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name=f"Synthetic {suffix}")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8, milliseconds=400), revision=1)
    _first, _second = _accept_delayed_gap_receipts(
        db_session, owner, room, source_id, started, now=now,
        generation_id=opened["generation_id"],
    )
    # The next pair starts continuously from receipt 2, then has a separate
    # verified frame discontinuity. It is a disjoint newly eligible candidate.
    third, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x60\x00" * 8_000,
        sequence=2, offset=16_000,
        spans=(TelehealthSourceSpan(0, 8_000, 56_000, 64_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=14),
    )
    assert not duplicate
    fourth, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x61\x00" * 8_000,
        sequence=3, offset=24_000,
        spans=(TelehealthSourceSpan(0, 8_000, 72_000, 80_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=15),
    )
    assert not duplicate

    early_snapshots = [
        _snapshot(db_session, room, patient,
                  cutoff=now + timedelta(seconds=9, milliseconds=600 + index))
        for index in range(49)
    ]
    latest_snapshot = _snapshot(db_session, room, patient,
                                cutoff=now + timedelta(seconds=11, milliseconds=600))
    return owner, room, source_id, started, opened, patient, now, early_snapshots, latest_snapshot


def _patch_sealed_work_counters(monkeypatch):
    hmac_counts: Counter = Counter()
    clock_counts: Counter = Counter()
    original_seal = coverage_service._verify_timing_evidence_fingerprint
    original_clock = coverage_evidence.verify_mdt_turn_clock

    def seal(db, *, owner_user_id, receipt):
        hmac_counts[receipt.id] += 1
        return original_seal(db, owner_user_id=owner_user_id, receipt=receipt)

    def clock(**kwargs):
        clock_counts[tuple(sorted(kwargs.items()))] += 1
        return original_clock(**kwargs)

    monkeypatch.setattr(coverage_service, "_verify_timing_evidence_fingerprint", seal)
    monkeypatch.setattr(coverage_evidence, "verify_mdt_turn_clock", clock)
    return hmac_counts, clock_counts


def test_fifty_snapshot_page_shares_unique_receipt_work_and_marks_only_new_overflow_unknown(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, _source_id, _started, _opened, _patient, _now, early, latest = _request_budget_fixture(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="coverage-fifty-version-budget",
    )
    monkeypatch.setattr(coverage_service, "MAX_PAGE_SELECTED_RECEIPTS", 2)
    monkeypatch.setattr(coverage_service, "MAX_PAGE_SELECTED_SPANS", 2)
    hmac_counts, clock_counts = _patch_sealed_work_counters(monkeypatch)

    snapshot_ids = [row.id for row in (*early, latest)]
    assert len(snapshot_ids) == 50
    projected = draft_recording_coverage(db_session, owner_id=owner.id, snapshot_ids=snapshot_ids)
    assert all(projected[row.id]["recording_coverage_status_unknown"] is False for row in early)
    assert all(len(projected[row.id]["recording_coverage_warnings"]) == 1 for row in early)
    assert projected[latest.id]["recording_coverage_status_unknown"] is True

    # Each sealed body is authenticated once for this request, and reused early
    # snapshot evidence does not trigger a 49-fold clock recomputation.
    assert hmac_counts
    assert max(hmac_counts.values()) == 1
    assert sum(hmac_counts.values()) <= 4
    assert clock_counts
    assert max(clock_counts.values()) <= 8


def test_snapshot_body_overflow_probe_and_host_predecessor_overflow_skip_audio_bodies(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, _source_id, _started, _opened, _patient, _now, early, _latest = _request_budget_fixture(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        suffix="coverage-body-probe-budget",
    )
    engine = db_session.get_bind()
    receipt_selects: list[str] = []

    def record_select(_conn, _cursor, statement, _parameters, _context, _many):
        normalized = statement.lower()
        if "from mdt_audio_receipts" in normalized:
            receipt_selects.append(normalized)

    event.listen(engine, "before_cursor_execute", record_select)
    try:
        monkeypatch.setattr(coverage_service, "MAX_PAGE_RECEIPT_BODIES", 1)
        hmac_counts, _clock_counts = _patch_sealed_work_counters(monkeypatch)
        projected = draft_recording_coverage(
            db_session, owner_id=owner.id, snapshot_ids=[early[0].id],
        )
        assert projected[early[0].id]["recording_coverage_status_unknown"] is True
        assert not hmac_counts
        # A count/probe selector may use safe IDs and index hints, but it must
        # never select timing JSON or audio-related request payload before
        # deciding that this request has exceeded its body budget.
        assert receipt_selects
        for statement in receipt_selects:
            select_clause = statement.split("select", 1)[1].split("from mdt_audio_receipts", 1)[0]
            # Scalar counts are acceptable metadata selectors; selecting raw
            # timing/evidence JSON or request fingerprints is not.
            select_clause = select_clause.replace(
                "json_array_length(mdt_audio_receipts.timing_spans_json)", "span_count",
            )
            assert "mdt_audio_receipts.timing_spans_json" not in select_clause
            assert "mdt_audio_receipts.timing_evidence_json" not in select_clause
            assert "mdt_audio_receipts.request_fingerprint" not in select_clause
    finally:
        event.remove(engine, "before_cursor_execute", record_select)

    # The current-room path has its own cap. Two gap candidates have two
    # disjoint canonical predecessors, so a cap of two must reject the whole
    # candidate set before timing/HMAC bodies are materialized.
    monkeypatch.setattr(coverage_service, "MAX_PAGE_RECEIPT_BODIES", 256)
    monkeypatch.setattr(coverage_service, "MAX_SNAPSHOT_RECEIPTS", 3)
    hmac_counts, _clock_counts = _patch_sealed_work_counters(monkeypatch)
    host = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert host["status_unknown"] is True
    assert not hmac_counts


def test_span_budget_accepts_maintained_128_span_receipt_and_fails_closed_at_127(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        "coverage-128-span-budget",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=30))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic span budget patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8), revision=1)
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=10))
    spans = tuple(
        TelehealthSourceSpan(index * 100, (index + 1) * 100,
                             32_000 + index * 100, 32_100 + index * 100)
        for index in range(128)
    )
    receipt, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x62\x00" * 12_800,
        sequence=0, offset=0, spans=spans,
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=12),
    )
    assert not duplicate
    assert len(receipt.timing_spans_json) == 128

    monkeypatch.setattr(coverage_service, "MAX_PAGE_SELECTED_RECEIPTS", 1)
    monkeypatch.setattr(coverage_service, "MAX_PAGE_RECEIPT_SPANS", 128)
    monkeypatch.setattr(coverage_service, "MAX_PAGE_SELECTED_SPANS", 128)
    accepted = draft_recording_coverage(db_session, owner_id=owner.id,
                                        snapshot_ids=[snapshot.id])
    assert accepted[snapshot.id]["recording_coverage_status_unknown"] is False

    monkeypatch.setattr(coverage_service, "MAX_PAGE_RECEIPT_SPANS", 127)
    hmac_counts, _clock_counts = _patch_sealed_work_counters(monkeypatch)
    engine = db_session.get_bind()
    body_selects: list[str] = []

    def record_body_select(_conn, _cursor, statement, _parameters, _context, _many):
        normalized = statement.lower()
        if "from mdt_audio_receipts" in normalized:
            selected = normalized.split("select", 1)[1].split("from mdt_audio_receipts", 1)[0]
            selected = selected.replace(
                "json_array_length(mdt_audio_receipts.timing_spans_json)", "span_count",
            )
            if "timing_evidence_json" in selected or "timing_spans_json" in selected:
                body_selects.append(selected)

    event.listen(engine, "before_cursor_execute", record_body_select)
    try:
        rejected = draft_recording_coverage(db_session, owner_id=owner.id,
                                           snapshot_ids=[snapshot.id])
    finally:
        event.remove(engine, "before_cursor_execute", record_body_select)
    assert rejected[snapshot.id]["recording_coverage_status_unknown"] is True
    assert not hmac_counts
    assert not body_selects


def test_host_v1_treats_windowless_unverified_receipt_as_unknown(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, _opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        "coverage-host-unverified-orphan",
    )
    receipt, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x63\x00" * 8_000,
        sequence=0, offset=0, timeline_start=32_000,
        require_verified_timing=False, now=now + timedelta(seconds=12),
    )
    assert not duplicate
    assert receipt.capture_window_id is None
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=20))
    projection = host_recording_coverage(
        db_session, owner=owner, transcript_id=room["transcript_id"],
        meeting_id=room["meeting_id"],
    )
    assert projection["status_unknown"] is True


def test_changed_future_span_bounds_cannot_hide_a_sealed_candidate(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        "coverage-future-bound-tamper",
    )
    monkeypatch.setattr("app.services.mdt_recording_coverage.utcnow",
                        lambda: now + timedelta(seconds=30))
    patient = add_mdt_patient(db_session, owner, transcript_id=room["transcript_id"],
                              patient_name="Synthetic tamper patient")["id"]
    _select(db_session, owner, room, started, patient, now + timedelta(seconds=8), revision=1)
    snapshot = _snapshot(db_session, room, patient, cutoff=now + timedelta(seconds=10))
    receipt, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x64\x00" * 16_000,
        spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),
               TelehealthSourceSpan(8_000, 16_000, 48_000, 56_000)),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=12),
    )
    assert not duplicate
    changed = deepcopy(receipt.timing_evidence_json)
    for index, bounds in enumerate(changed["span_bounds"]):
        future = now + timedelta(seconds=20 + index)
        bounds["utc_earliest"] = future.isoformat()
        bounds["utc_latest"] = (future + timedelta(milliseconds=10)).isoformat()
    receipt.timing_evidence_json = changed
    db_session.flush()

    projected = draft_recording_coverage(db_session, owner_id=owner.id,
                                         snapshot_ids=[snapshot.id])
    assert projected[snapshot.id]["recording_coverage_status_unknown"] is True
    assert projected[snapshot.id]["recording_coverage_warnings"] == []


def test_intake_does_not_seal_predecessor_hint_from_modified_span_body(
    db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
):
    owner, room, source_id, started, _scope, opened, now = _setup_window(
        db_session, make_user, make_stt_config, make_stt_selection, monkeypatch,
        "coverage-predecessor-hint-binding",
    )
    previous, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x65\x00" * 8_000,
        sequence=0, offset=0,
        spans=(TelehealthSourceSpan(0, 8_000, 32_000, 40_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=12),
    )
    assert not duplicate
    corrupted_spans = deepcopy(previous.timing_spans_json)
    corrupted_spans[-1]["timeline_end_frame"] = 39_000
    previous.timing_spans_json = corrupted_spans
    db_session.flush()

    following, _job, duplicate = _accept(
        db_session, owner, room, source_id, started, b"\x66\x00" * 8_000,
        sequence=1, offset=8_000,
        spans=(TelehealthSourceSpan(0, 8_000, 40_000, 48_000),),
        require_verified_timing=True, source_generation_id=opened["generation_id"],
        now=now + timedelta(seconds=13),
    )
    assert not duplicate
    assert following.coverage_predecessor_latest_at is None
