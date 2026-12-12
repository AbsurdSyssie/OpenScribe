from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app.services.mdt_coverage_evidence import (
    CaptureWindowEvidence,
    PatientSwitch,
    ReceiptPair,
    ReceiptSpan,
    ReceiptTiming,
    derive_capture_coverage,
    intersect_gap_with_patient_timeline,
)

UTC = timezone.utc
BASE = datetime(2025, 1, 1, tzinfo=UTC)


def _fixture(*, discontinuity: bool = True):
    transcript_id, meeting_id, source_id = uuid4(), uuid4(), uuid4()
    generation_id = uuid4()
    first_id, second_id = uuid4(), uuid4()
    anchors = [
        {
            "challenge_id": str(uuid4()), "frame": 0,
            "issued_at": (BASE).isoformat().replace("+00:00", "Z"),
            "acknowledged_at": (BASE + timedelta(milliseconds=10)).isoformat().replace("+00:00", "Z"),
        },
        {
            "challenge_id": str(uuid4()), "frame": 16_000,
            "issued_at": (BASE + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
            "acknowledged_at": (BASE + timedelta(seconds=1, milliseconds=10)).isoformat().replace("+00:00", "Z"),
        },
    ]

    def receipt(receipt_id, seq, sample_offset, start_frame, end_frame):
        span = ReceiptSpan(0, end_frame - start_frame, start_frame, end_frame)
        intake = BASE + timedelta(seconds=6)
        from app.services.mdt_capture_clock import MDTClockAnchor, verify_mdt_turn_clock
        typed_anchors = tuple(
            MDTClockAnchor(source_id, 1, UUID(row["challenge_id"]),
                           datetime.fromisoformat(row["issued_at"].replace("Z", "+00:00")),
                           datetime.fromisoformat(row["acknowledged_at"].replace("Z", "+00:00")), row["frame"])
            for row in anchors
        )
        envelope = verify_mdt_turn_clock(
            source_id=source_id, capture_epoch=1, anchors=typed_anchors,
            turn_start_frame=start_frame, turn_end_frame=end_frame,
            recording_start_frame=0, recording_end_frame=end_frame,
            intake_at=intake, now=intake,
        )
        left = envelope.earliest.isoformat().replace("+00:00", "Z")
        right = envelope.latest.isoformat().replace("+00:00", "Z")
        timing = {
            "version": 1, "status": "server_verified",
            "recording_started_at": (BASE - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
            "source_mute_boundary": (BASE - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
            "intake_at": intake.isoformat().replace("+00:00", "Z"),
            "selection_revision": 1,
            "source_generation_id": str(generation_id),
            "source_activated_at": (BASE - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
            "calibration_anchors": anchors,
            "span_bounds": [{"file_start_sample": 0, "file_end_sample": end_frame - start_frame,
                             "frame_start": start_frame, "frame_end": end_frame,
                             "utc_earliest": left, "utc_latest": right}],
            "possible_utc_envelopes": [{"utc_earliest": left, "utc_latest": right}],
        }
        return ReceiptTiming(receipt_id, transcript_id, meeting_id, source_id, 1,
                             generation_id, generation_id, seq, sample_offset,
                             end_frame - start_frame, (span,), timing, True)

    first = receipt(first_id, 0, 0, 16_000, 32_000)
    second_start = 32_000 if not discontinuity else 48_000
    second = receipt(second_id, 1 if not discontinuity else 2,
                     16_000 if not discontinuity else 32_000,
                     second_start, second_start + 16_000)
    window = CaptureWindowEvidence(
        generation_id, transcript_id, meeting_id, source_id, 1, BASE - timedelta(seconds=1),
        first_id, first.sequence_no, first.first_sample_offset, first.spans[0].frame_start,
        second_id, second.sequence_no, second.first_sample_offset + second.sample_count,
        second.spans[-1].frame_end,
    )
    pair = ReceiptPair(first_id, second_id)
    return transcript_id, meeting_id, source_id, window, first, second, pair


def _reseal_spans(receipt, spans, *, generation_id=None, epoch=None,
                  clock_origin=BASE, activation=None):
    from dataclasses import replace
    from app.services.mdt_capture_clock import MDTClockAnchor, verify_mdt_turn_clock

    generation_id = generation_id or receipt.generation_id
    epoch = receipt.capture_epoch if epoch is None else epoch
    activation = activation or (BASE - timedelta(seconds=1))
    source = receipt.source_id
    anchors = (
        MDTClockAnchor(source, epoch, uuid4(), clock_origin,
                       clock_origin + timedelta(milliseconds=10), 0),
        MDTClockAnchor(source, epoch, uuid4(), clock_origin + timedelta(seconds=1),
                       clock_origin + timedelta(seconds=1, milliseconds=10), 16_000),
    )
    intake = BASE + timedelta(seconds=10)
    timing = dict(receipt.timing_evidence)
    timing.update({
        "source_generation_id": str(generation_id),
        "source_activated_at": activation.isoformat().replace("+00:00", "Z"),
        "intake_at": intake.isoformat().replace("+00:00", "Z"),
        "calibration_anchors": [
            {"challenge_id": str(item.challenge_id), "frame": item.frame,
             "issued_at": item.issued_at.isoformat().replace("+00:00", "Z"),
             "acknowledged_at": item.acknowledged_at.isoformat().replace("+00:00", "Z")}
            for item in anchors
        ],
    })
    latest_frame = max(span.frame_end for span in spans)
    bounds, possible = [], []
    for span in spans:
        envelope = verify_mdt_turn_clock(
            source_id=source, capture_epoch=epoch, anchors=anchors,
            turn_start_frame=span.frame_start, turn_end_frame=span.frame_end,
            recording_start_frame=0, recording_end_frame=latest_frame,
            intake_at=intake, now=intake,
        )
        left = envelope.earliest.isoformat().replace("+00:00", "Z")
        right = envelope.latest.isoformat().replace("+00:00", "Z")
        bounds.append({"file_start_sample": span.file_start_sample,
                       "file_end_sample": span.file_end_sample,
                       "frame_start": span.frame_start, "frame_end": span.frame_end,
                       "utc_earliest": left, "utc_latest": right})
        possible.append({"utc_earliest": left, "utc_latest": right})
    timing["span_bounds"], timing["possible_utc_envelopes"] = bounds, possible
    return replace(receipt, capture_epoch=epoch, generation_id=generation_id,
                   capture_window_id=generation_id, spans=tuple(spans),
                   sample_count=max(span.file_end_sample for span in spans),
                   timing_evidence=timing)


def _derive(fixture, *, windows=None, receipts=None, pairs=None, complete=True, version=1):
    transcript, meeting, _, window, first, second, pair = fixture
    return derive_capture_coverage(
        transcript_id=transcript, meeting_id=meeting, coverage_version=version,
        windows=tuple(windows if windows is not None else (window,)),
        receipts=tuple(receipts if receipts is not None else (first, second)),
        receipt_pairs=tuple(pairs if pairs is not None else (pair,)),
        input_complete=complete, bounds_exceeded=False,
    )


def test_explicit_frame_discontinuity_is_certain_but_continuity_is_not_a_gap():
    gap_result = _derive(_fixture())
    assert [row.kind for row in gap_result.findings].count("recording_gap") == 1
    gap = next(row for row in gap_result.findings if row.kind == "recording_gap")
    assert gap.confidence == "certain" and gap.end_at > gap.start_at
    assert gap_result.evaluation_complete

    continuous = _derive(_fixture(discontinuity=False))
    assert not any(row.kind == "recording_gap" for row in continuous.findings)
    assert continuous.evaluation_complete


def test_intra_receipt_gap_and_explicit_pair_only():
    fixture = _fixture()
    from dataclasses import replace
    _, _, _, window, first, _, _ = fixture
    spans = (ReceiptSpan(0, 8_000, 16_000, 24_000),
             ReceiptSpan(8_000, 16_000, 40_000, 48_000))
    two_spans = _reseal_spans(first, spans)
    one_receipt_window = replace(
        window, first_receipt_id=two_spans.receipt_id,
        first_sequence_no=two_spans.sequence_no,
        first_sample_offset=two_spans.first_sample_offset,
        first_frame=spans[0].frame_start,
        last_receipt_id=two_spans.receipt_id,
        last_sequence_no=two_spans.sequence_no,
        last_sample_end=two_spans.first_sample_offset + two_spans.sample_count,
        last_frame=spans[-1].frame_end,
    )
    result = derive_capture_coverage(
        transcript_id=window.transcript_id, meeting_id=window.meeting_id,
        coverage_version=1, windows=(one_receipt_window,), receipts=(two_spans,),
        receipt_pairs=(), input_complete=True, bounds_exceeded=False,
    )
    assert sum(row.kind == "recording_gap" for row in result.findings) == 1

    no_pair = _derive(fixture, pairs=())
    assert not any(row.kind == "recording_gap" for row in no_pair.findings)


def test_reconnect_uses_separate_utc_envelopes_not_device_frames():
    from dataclasses import replace
    for frame_start in (16_000, 20_000):  # equal and overlapping generation-local counters
        fixture = _fixture()
        _, _, _, old_window, first, second, _ = fixture
        new_generation = uuid4()
        second_spans = (ReceiptSpan(0, 16_000, frame_start, frame_start + 16_000),)
        second = _reseal_spans(second, second_spans, generation_id=new_generation,
                               clock_origin=BASE + timedelta(seconds=3),
                               activation=BASE + timedelta(seconds=3))
        old_window = replace(
            old_window, ended_at=BASE + timedelta(seconds=2, milliseconds=500),
            end_observed_at=BASE + timedelta(seconds=2, milliseconds=500),
            terminal_reason="reconnected", first_receipt_id=first.receipt_id,
            first_sequence_no=first.sequence_no, first_sample_offset=first.first_sample_offset,
            first_frame=first.spans[0].frame_start, last_receipt_id=first.receipt_id,
            last_sequence_no=first.sequence_no,
            last_sample_end=first.first_sample_offset + first.sample_count,
            last_frame=first.spans[-1].frame_end,
        )
        new_window = CaptureWindowEvidence(
            new_generation, old_window.transcript_id, old_window.meeting_id,
            old_window.source_id, 1, BASE + timedelta(seconds=3),
            second.receipt_id, second.sequence_no, second.first_sample_offset,
            second.spans[0].frame_start, second.receipt_id, second.sequence_no,
            second.first_sample_offset + second.sample_count, second.spans[-1].frame_end,
        )
        result = derive_capture_coverage(
            transcript_id=old_window.transcript_id, meeting_id=old_window.meeting_id,
            coverage_version=1, windows=(old_window, new_window), receipts=(first, second),
            receipt_pairs=(ReceiptPair(first.receipt_id, second.receipt_id),),
            input_complete=True, bounds_exceeded=False,
        )
        gaps = [row for row in result.findings if row.kind == "recording_gap"]
        assert len(gaps) == 1 and gaps[0].reason == "explicit_reconnect_time_discontinuity"
        incomplete = derive_capture_coverage(
            transcript_id=old_window.transcript_id, meeting_id=old_window.meeting_id,
            coverage_version=1, windows=(old_window, new_window), receipts=(first, second),
            receipt_pairs=(ReceiptPair(first.receipt_id, second.receipt_id),),
            input_complete=False, bounds_exceeded=False,
        )
        assert any(row.reason == "reconnect_window_chain_incomplete"
                   for row in incomplete.findings)


def test_reconnect_chain_observes_empty_mute_barrier_and_excludes_epoch_change():
    from dataclasses import replace
    fixture = _fixture()
    _, _, _, old_window, first, second, _ = fixture
    generation_b, generation_c = uuid4(), uuid4()
    old_window = replace(old_window, ended_at=BASE + timedelta(seconds=2, milliseconds=500),
                         end_observed_at=BASE + timedelta(seconds=2, milliseconds=500),
                         terminal_reason="reconnected", first_receipt_id=first.receipt_id,
                         first_sequence_no=first.sequence_no, first_sample_offset=first.first_sample_offset,
                         first_frame=first.spans[0].frame_start, last_receipt_id=first.receipt_id,
                         last_sequence_no=first.sequence_no,
                         last_sample_end=first.first_sample_offset + first.sample_count,
                         last_frame=first.spans[-1].frame_end)
    muted_empty = CaptureWindowEvidence(
        generation_b, old_window.transcript_id, old_window.meeting_id, old_window.source_id,
        1, BASE + timedelta(seconds=3), ended_at=BASE + timedelta(seconds=4),
        end_observed_at=BASE + timedelta(seconds=4), terminal_reason="muted",
    )
    current = _reseal_spans(
        second, (ReceiptSpan(0, 16_000, 16_000, 32_000),),
        generation_id=generation_c, clock_origin=BASE + timedelta(seconds=5),
        activation=BASE + timedelta(seconds=5),
    )
    window_c = CaptureWindowEvidence(
        generation_c, old_window.transcript_id, old_window.meeting_id, old_window.source_id,
        1, BASE + timedelta(seconds=5), current.receipt_id, current.sequence_no,
        current.first_sample_offset, current.spans[0].frame_start, current.receipt_id,
        current.sequence_no, current.first_sample_offset + current.sample_count,
        current.spans[-1].frame_end,
    )
    blocked = derive_capture_coverage(
        transcript_id=old_window.transcript_id, meeting_id=old_window.meeting_id,
        coverage_version=1, windows=(old_window, muted_empty, window_c),
        receipts=(first, current), receipt_pairs=(ReceiptPair(first.receipt_id, current.receipt_id),),
        input_complete=True, bounds_exceeded=False,
    )
    assert not any(row.kind == "recording_gap" for row in blocked.findings)
    assert any(row.kind == "source_unavailable" and row.reason == "muted" for row in blocked.findings)

    epoch_two_id = uuid4()
    epoch_two = _reseal_spans(
        second, (ReceiptSpan(0, 16_000, 16_000, 32_000),), generation_id=epoch_two_id,
        epoch=2, clock_origin=BASE + timedelta(seconds=5), activation=BASE + timedelta(seconds=5),
    )
    window_two = CaptureWindowEvidence(
        epoch_two_id, old_window.transcript_id, old_window.meeting_id, old_window.source_id,
        2, BASE + timedelta(seconds=5), epoch_two.receipt_id, epoch_two.sequence_no,
        epoch_two.first_sample_offset, epoch_two.spans[0].frame_start, epoch_two.receipt_id,
        epoch_two.sequence_no, epoch_two.first_sample_offset + epoch_two.sample_count,
        epoch_two.spans[-1].frame_end,
    )
    excluded = derive_capture_coverage(
        transcript_id=old_window.transcript_id, meeting_id=old_window.meeting_id,
        coverage_version=1, windows=(old_window, window_two), receipts=(first, epoch_two),
        receipt_pairs=(ReceiptPair(first.receipt_id, epoch_two.receipt_id),),
        input_complete=True, bounds_exceeded=False,
    )
    assert not any(row.kind == "recording_gap" for row in excluded.findings)


def test_valid_nine_span_receipt_and_unverified_or_inconsistent_seal_fail_closed():
    from dataclasses import replace
    fixture = _fixture()
    _, _, _, window, first, _, _ = fixture
    spans = tuple(ReceiptSpan(i * 1_000, (i + 1) * 1_000,
                              16_000 + i * 1_000, 17_000 + i * 1_000)
                  for i in range(9))
    many = _reseal_spans(first, spans)
    many_window = replace(
        window, first_receipt_id=many.receipt_id, first_sequence_no=many.sequence_no,
        first_sample_offset=many.first_sample_offset, first_frame=spans[0].frame_start,
        last_receipt_id=many.receipt_id, last_sequence_no=many.sequence_no,
        last_sample_end=many.first_sample_offset + many.sample_count, last_frame=spans[-1].frame_end,
    )
    accepted = derive_capture_coverage(
        transcript_id=window.transcript_id, meeting_id=window.meeting_id,
        coverage_version=1, windows=(many_window,), receipts=(many,), receipt_pairs=(),
        input_complete=True, bounds_exceeded=False,
    )
    assert accepted.evaluation_complete

    invalid_seal = replace(first, timing_seal_valid=False)
    rejected = _derive(fixture, receipts=(invalid_seal,))
    assert any(row.kind == "coverage_unknown" for row in rejected.findings)
    assert not any(row.kind == "recording_gap" for row in rejected.findings)

    altered = dict(first.timing_evidence)
    altered_bounds = [dict(row) for row in altered["span_bounds"]]
    altered_bounds[0]["utc_earliest"] = (BASE + timedelta(seconds=4)).isoformat().replace("+00:00", "Z")
    altered["span_bounds"] = altered_bounds
    inconsistent = replace(first, timing_evidence=altered)
    failed = _derive(fixture, receipts=(inconsistent,))
    assert any(row.kind == "coverage_unknown" for row in failed.findings)
    assert not any(row.kind == "recording_gap" for row in failed.findings)


def test_tail_unconfirmed_empty_capture_and_active_tail_semantics():
    fixture = _fixture()
    from dataclasses import replace
    _, _, _, window, first, second, pair = fixture
    terminal = replace(window, ended_at=BASE + timedelta(seconds=5),
                       end_observed_at=BASE + timedelta(seconds=5), terminal_reason="stopped",
                       finalization_outcome="incomplete")
    result = _derive(fixture, windows=(terminal,))
    assert any(row.kind == "unconfirmed_tail" for row in result.findings)

    empty_window = replace(terminal, first_receipt_id=None, first_sequence_no=None,
                           first_sample_offset=None, first_frame=None, last_receipt_id=None,
                           last_sequence_no=None, last_sample_end=None, last_frame=None)
    empty = _derive(fixture, windows=(empty_window,), receipts=(), pairs=())
    assert any(row.kind == "capture_unconfirmed" for row in empty.findings)

    active = _derive(fixture)
    assert not any(row.kind == "unconfirmed_tail" for row in active.findings)


def test_regressed_clock_legacy_history_incomplete_scope_and_explicit_barrier():
    fixture = _fixture()
    from dataclasses import replace
    _, _, _, window, _, _, _ = fixture
    regressed = replace(window, ended_at=BASE - timedelta(seconds=2),
                        end_observed_at=BASE + timedelta(seconds=5),
                        terminal_reason="stopped", clock_regressed=True)
    assert any(row.reason == "clock_regressed" for row in _derive(fixture, windows=(regressed,)).findings)
    assert any(row.reason == "legacy_history" for row in _derive(fixture, version=None).findings)
    assert not _derive(fixture, complete=False).evaluation_complete

    next_generation = replace(window, window_id=uuid4(), authorized_at=BASE + timedelta(seconds=7),
                              first_receipt_id=None, first_sequence_no=None, first_sample_offset=None,
                              first_frame=None, last_receipt_id=None, last_sequence_no=None,
                              last_sample_end=None, last_frame=None)
    barrier = replace(window, ended_at=BASE + timedelta(seconds=5),
                      end_observed_at=BASE + timedelta(seconds=5), terminal_reason="paused")
    rows = _derive(fixture, windows=(barrier, next_generation), receipts=(), pairs=())
    assert any(row.kind == "source_unavailable" for row in rows.findings)
    assert not any(row.kind == "recording_gap" for row in rows.findings)


def test_patient_overlap_is_cutoff_scoped_and_respects_no_patient_intervals():
    gap = next(row for row in _derive(_fixture()).findings if row.kind == "recording_gap")
    cutoff = gap.start_at + (gap.end_at - gap.start_at) / 2
    patient_a, patient_b = uuid4(), uuid4()
    rows = (
        PatientSwitch(uuid4(), gap.start_at - timedelta(milliseconds=1), 1, patient_a),
        PatientSwitch(uuid4(), gap.start_at + timedelta(milliseconds=100), 2, patient_b),
        PatientSwitch(uuid4(), gap.start_at + timedelta(milliseconds=200), 3, patient_a),
        PatientSwitch(uuid4(), cutoff + timedelta(seconds=1), 4, patient_b),
    )
    result = intersect_gap_with_patient_timeline(
        gap, switches=rows, timeline_valid=True, snapshot_cutoff_at=cutoff,
    )
    assert [item.patient_id for item in result.warnings] == [patient_a, patient_b, patient_a]
    assert all(item.overlap_end <= cutoff for item in result.warnings)
    assert result.warnings[-1].overlap_end == cutoff

    no_patient = intersect_gap_with_patient_timeline(
        gap, switches=(PatientSwitch(uuid4(), BASE, 1, None),),
        timeline_valid=True, snapshot_cutoff_at=cutoff,
    )
    assert no_patient.evaluation_complete and not no_patient.warnings

    empty_known = intersect_gap_with_patient_timeline(
        gap, switches=(), timeline_valid=True, snapshot_cutoff_at=cutoff,
    )
    assert empty_known.evaluation_complete and not empty_known.warnings

    malformed = intersect_gap_with_patient_timeline(
        gap, switches=rows, timeline_valid=False, snapshot_cutoff_at=cutoff,
    )
    assert not malformed.evaluation_complete and not malformed.warnings

    after_cutoff = intersect_gap_with_patient_timeline(
        gap, switches=(PatientSwitch(uuid4(), cutoff + timedelta(seconds=1), 1, patient_a),),
        timeline_valid=True, snapshot_cutoff_at=cutoff,
    )
    assert after_cutoff.evaluation_complete and not after_cutoff.warnings


def test_snapshot_candidates_ignore_later_window_endpoint_but_require_relevant_proof():
    from dataclasses import replace
    from app.services.mdt_coverage_evidence import CoverageBoundaryPair, derive_snapshot_capture_coverage
    fixture = _fixture()
    transcript, meeting, _, window, first, second, _ = fixture
    pair = CoverageBoundaryPair(first.receipt_id, second.receipt_id, 0, 0)
    cutoff = BASE + timedelta(seconds=2, milliseconds=500)
    # Current terminal/last-receipt state can belong to unrelated later work.
    future = replace(window, last_receipt_id=uuid4(), last_frame=999_999,
                     ended_at=BASE - timedelta(seconds=5), clock_regressed=True,
                     terminal_reason="stopped")
    def evaluate(receipts):
        return derive_snapshot_capture_coverage(
            transcript_id=transcript, meeting_id=meeting, coverage_version=1,
            windows=(future,), receipts=receipts, boundary_pairs=(pair,),
            snapshot_cutoff_at=cutoff, input_complete=True, bounds_exceeded=False)
    result = evaluate((first, second))
    assert result.evaluation_complete
    gap = next(row for row in result.findings if row.kind == "recording_gap")
    assert gap.start_at < cutoff < gap.end_at  # later right endpoint reveals earlier gap
    assert not evaluate((first,)).evaluation_complete
    bad = replace(second, timing_seal_valid=False)
    assert not evaluate((first, bad)).evaluation_complete
    assert not any(row.kind == "recording_gap" for row in evaluate((first, bad)).findings)


def test_snapshot_boundary_selection_does_not_verify_later_spans_in_same_receipt():
    from dataclasses import replace
    from app.services.mdt_coverage_evidence import CoverageBoundaryPair, derive_snapshot_capture_coverage
    transcript, meeting, _, window, first, _, _ = _fixture()
    spans = (ReceiptSpan(0, 4_000, 16_000, 20_000),
             ReceiptSpan(4_000, 8_000, 32_000, 36_000),
             ReceiptSpan(8_000, 12_000, 64_000, 68_000))
    receipt = _reseal_spans(first, spans)
    # HMAC-verified saved metadata is well shaped, but the unrelated later
    # span's clock proof cannot be recomputed consistently. It is outside the
    # caller's complete candidate-boundary prefix and must not poison it.
    evidence = dict(receipt.timing_evidence)
    bounds = [dict(row) for row in evidence["span_bounds"]]
    bounds[2]["utc_earliest"] = (BASE + timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    evidence["span_bounds"] = bounds
    possible = [dict(row) for row in evidence["possible_utc_envelopes"]]
    possible[2]["utc_earliest"] = bounds[2]["utc_earliest"]
    evidence["possible_utc_envelopes"] = possible
    receipt = replace(receipt, timing_evidence=evidence)
    args = dict(transcript_id=transcript, meeting_id=meeting, coverage_version=1,
                windows=(window,), receipts=(receipt,), snapshot_cutoff_at=BASE + timedelta(seconds=1, milliseconds=500),
                input_complete=True, bounds_exceeded=False)
    earlier = derive_snapshot_capture_coverage(**args, boundary_pairs=(
        CoverageBoundaryPair(receipt.receipt_id, receipt.receipt_id, 0, 1),))
    assert earlier.evaluation_complete
    assert sum(row.kind == "recording_gap" for row in earlier.findings) == 1
    relevant_bad = derive_snapshot_capture_coverage(**args, boundary_pairs=(
        CoverageBoundaryPair(receipt.receipt_id, receipt.receipt_id, 1, 2),))
    assert not relevant_bad.evaluation_complete


def test_snapshot_candidates_omit_known_gaps_starting_after_cutoff():
    from app.services.mdt_coverage_evidence import CoverageBoundaryPair, derive_snapshot_capture_coverage
    transcript, meeting, _, window, first, second, _ = _fixture()
    result = derive_snapshot_capture_coverage(
        transcript_id=transcript, meeting_id=meeting, coverage_version=1,
        windows=(window,), receipts=(first, second),
        boundary_pairs=(CoverageBoundaryPair(first.receipt_id, second.receipt_id, 0, 0),),
        snapshot_cutoff_at=BASE, input_complete=True, bounds_exceeded=False)
    assert result.evaluation_complete and not result.findings


def test_request_clock_cache_reuses_math_without_reusing_receipt_authorization():
    from copy import deepcopy
    from dataclasses import replace
    from unittest.mock import patch
    import app.services.mdt_coverage_evidence as evidence
    transcript, meeting, _, window, first, second, _ = _fixture()
    cache = evidence.CoverageProofCache()
    args = dict(transcript_id=transcript, meeting_id=meeting, coverage_version=1,
                windows=(window,), boundary_pairs=(evidence.CoverageBoundaryPair(
                    first.receipt_id, second.receipt_id, 0, 0),),
                snapshot_cutoff_at=BASE + timedelta(seconds=5),
                input_complete=True, bounds_exceeded=False, proof_cache=cache)
    with patch.object(evidence, "verify_mdt_turn_clock", wraps=evidence.verify_mdt_turn_clock) as clock:
        original = evidence.derive_snapshot_capture_coverage(**args, receipts=(first, second))
        calls = clock.call_count
        assert calls > 0 and original.evaluation_complete
        again = evidence.derive_snapshot_capture_coverage(**args, receipts=(first, second))
        assert again == original and clock.call_count == calls
        denied = evidence.derive_snapshot_capture_coverage(**args,
            receipts=(first, replace(second, timing_seal_valid=False)))
        assert not denied.evaluation_complete
        assert not any(row.kind == "recording_gap" for row in denied.findings)
        changed = deepcopy(second.timing_evidence)
        changed["span_bounds"][0]["utc_latest"] = (BASE + timedelta(seconds=5)).isoformat()
        changed["possible_utc_envelopes"][0]["utc_latest"] = changed["span_bounds"][0]["utc_latest"]
        altered = evidence.derive_snapshot_capture_coverage(**args,
            receipts=(first, replace(second, timing_evidence=changed)))
        assert not altered.evaluation_complete  # saved canonical bounds rechecked despite cached math
        rebound = evidence.derive_snapshot_capture_coverage(**args,
            receipts=(first, replace(second, source_id=uuid4())))
        assert not rebound.evaluation_complete
        fresh_args = {**args, "proof_cache": evidence.CoverageProofCache()}
        evidence.derive_snapshot_capture_coverage(**fresh_args, receipts=(first, second))
        assert clock.call_count > calls  # no cache crosses public request lifetimes


def test_clock_cache_does_not_accept_mapping_subclasses_or_bool_equivalent_inputs():
    from dataclasses import replace
    from unittest.mock import patch
    import app.services.mdt_coverage_evidence as evidence
    fixture = _fixture()
    transcript, meeting, source, window, first, second, _ = fixture
    class HostileCache(evidence.CoverageProofCache):
        def _clock(self, **kwargs):
            raise AssertionError("untrusted overriding cache was used")
    args = dict(transcript_id=transcript, meeting_id=meeting, coverage_version=1,
                windows=(window,), receipts=(first, second), boundary_pairs=(
                    evidence.CoverageBoundaryPair(first.receipt_id, second.receipt_id, 0, 0),),
                snapshot_cutoff_at=BASE + timedelta(seconds=5), input_complete=True, bounds_exceeded=False)
    assert evidence.derive_snapshot_capture_coverage(**args, proof_cache={}).evaluation_complete
    assert evidence.derive_snapshot_capture_coverage(**args, proof_cache=HostileCache()).evaluation_complete
    # Direct boundary users also cannot reuse a valid epoch=1 entry for True.
    from app.services.mdt_capture_clock import MDTClockAnchor
    from uuid import UUID
    anchors = tuple(MDTClockAnchor(source, 1, UUID(row["challenge_id"]),
        datetime.fromisoformat(row["issued_at"].replace("Z", "+00:00")),
        datetime.fromisoformat(row["acknowledged_at"].replace("Z", "+00:00")), row["frame"])
        for row in first.timing_evidence["calibration_anchors"])
    cache = evidence.CoverageProofCache()
    boundary = dict(source_id=source, capture_epoch=1, anchors=anchors, frame=16_000,
                    recording_end_frame=32_000, intake_at=BASE + timedelta(seconds=6), proof_cache=cache)
    evidence.recompute_capture_boundary_envelope(**boundary)
    try:
        evidence.recompute_capture_boundary_envelope(**{**boundary, "capture_epoch": True})
    except evidence.AppError:
        pass
    else:
        raise AssertionError("malformed boolean epoch reused cached integer proof")
