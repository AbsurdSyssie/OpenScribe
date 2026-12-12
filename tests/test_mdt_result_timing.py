from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from app.services.mdt_capture_clock import MDTClockAnchor, verify_mdt_turn_clock
from app.services.mdt_result_timing import map_provider_turns


def _clock(now):
    base = now - timedelta(seconds=3)
    return base, [
        {"challenge_id": str(uuid4()), "frame": 0,
         "issued_at": base.isoformat().replace("+00:00", "Z"),
         "acknowledged_at": (base + timedelta(milliseconds=10)).isoformat().replace("+00:00", "Z")},
        {"challenge_id": str(uuid4()), "frame": 16_000,
         "issued_at": (base + timedelta(milliseconds=990)).isoformat().replace("+00:00", "Z"),
         "acknowledged_at": (base + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")},
    ]


def _evidence(base, raw_anchors, *, source_id, now, spans, selection_revision=1):
    intake_at = base + timedelta(seconds=2)
    anchors = tuple(MDTClockAnchor(
        source_id=source_id, capture_epoch=1, challenge_id=UUID(item["challenge_id"]), frame=item["frame"],
        issued_at=datetime.fromisoformat(item["issued_at"].replace("Z", "+00:00")),
        acknowledged_at=datetime.fromisoformat(item["acknowledged_at"].replace("Z", "+00:00")),
    ) for item in raw_anchors)
    latest_frame = max(item["timeline_end_frame"] for item in spans)
    span_bounds = []
    for span in spans:
        envelope = verify_mdt_turn_clock(
            source_id=source_id, capture_epoch=1, anchors=anchors,
            turn_start_frame=span["timeline_start_frame"], turn_end_frame=span["timeline_end_frame"],
            recording_start_frame=0, recording_end_frame=latest_frame,
            intake_at=intake_at, now=now,
        )
        span_bounds.append({
            "file_start_sample": span["file_start_sample"],
            "file_end_sample": span["file_end_sample"],
            "frame_start": span["timeline_start_frame"],
            "frame_end": span["timeline_end_frame"],
            "utc_earliest": envelope.earliest.isoformat().replace("+00:00", "Z"),
            "utc_latest": envelope.latest.isoformat().replace("+00:00", "Z"),
        })
    return {
        "version": 1, "status": "server_verified",
        "recording_started_at": (base - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "source_mute_boundary": (base - timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "intake_at": intake_at.isoformat().replace("+00:00", "Z"),
        "calibration_anchors": raw_anchors,
        "selection_revision": selection_revision,
        "span_bounds": span_bounds,
        "possible_utc_envelopes": [{
            "utc_earliest": row["utc_earliest"], "utc_latest": row["utc_latest"],
        } for row in span_bounds],
    }


def _span(start=0, end=16_000, frame_start=0):
    return {"file_start_sample": start, "file_end_sample": end,
            "timeline_start_frame": frame_start,
            "timeline_end_frame": frame_start + end - start}


def test_verified_turn_assigns_only_inside_one_no_patient_interval():
    now = datetime.now(timezone.utc)
    base, anchors = _clock(now)
    source_id = uuid4()
    spans = [_span()]
    turns, ranges = map_provider_turns(
        source_id=source_id, capture_epoch=1, sample_count=16_000,
        timing_spans=spans, timing_evidence=_evidence(base, anchors, source_id=source_id, now=now, spans=spans),
        turns=[{"text": "synthetic", "speaker_id": "ignored", "start_ms": 100, "end_ms": 300}],
        timeline_events=((base - timedelta(seconds=1), 1, None),),
        timeline_valid=True, now=now,
    )
    assert turns[0]["assignment_status"] == "no_patient_selected"
    assert turns[0]["speaker_id"] == "ignored"
    assert ranges[0].label == "no_patient_selected"
    delayed, delayed_ranges = map_provider_turns(
        source_id=source_id, capture_epoch=1, sample_count=16_000,
        timing_spans=spans,
        timing_evidence=_evidence(base, anchors, source_id=source_id, now=now, spans=spans),
        turns=[{"text": "synthetic", "start_ms": 100, "end_ms": 300}],
        timeline_events=((base - timedelta(seconds=1), 1, None),),
        timeline_valid=True, now=now + timedelta(seconds=60),
    )
    assert delayed[0]["assignment_status"] == "no_patient_selected"
    assert delayed_ranges[0].label == "no_patient_selected"
    future_selection, _ = map_provider_turns(
        source_id=source_id, capture_epoch=1, sample_count=16_000,
        timing_spans=spans,
        timing_evidence=_evidence(base, anchors, source_id=source_id, now=now, spans=spans),
        turns=[{"text": "synthetic", "start_ms": 100, "end_ms": 300}],
        timeline_events=((base + timedelta(seconds=3), 1, None),),
        timeline_valid=True, now=now,
    )
    assert future_selection[0]["assignment_status"] == "needs_assignment"


def test_unverified_cross_gap_and_uncertainty_crossing_switch_stay_unassigned():
    now = datetime.now(timezone.utc)
    base, anchors = _clock(now)
    source_id = uuid4()
    spans = [_span()]
    common = dict(
        source_id=source_id, capture_epoch=1, sample_count=16_000,
        timing_evidence=_evidence(base, anchors, source_id=source_id, now=now, spans=spans),
        timeline_events=((base - timedelta(seconds=1), 1, None),),
        timeline_valid=True, now=now,
    )
    unverified, _ = map_provider_turns(
        **{**common, "timing_evidence": {"version": 1, "status": "unverified_internal"}},
        timing_spans=[_span()],
        turns=[{"text": "x", "start_ms": 100, "end_ms": 300}],
    )
    gap, _ = map_provider_turns(
        **{**common, "timing_spans": [_span(0, 8_000, 0), _span(8_000, 16_000, 16_000)],
           "timing_evidence": _evidence(
               base, anchors, source_id=source_id, now=now,
               spans=[_span(0, 8_000, 0), _span(8_000, 16_000, 16_000)],
           )},
        turns=[{"text": "x", "start_ms": 400, "end_ms": 600}],
    )
    patient = uuid4()
    frozen_prefix, _ = map_provider_turns(
        **{**common, "timeline_events": (
            (base - timedelta(seconds=1), 1, None),
            (base + timedelta(milliseconds=200), 2, patient),
        )},
        timing_spans=spans,
        turns=[{"text": "x", "start_ms": 100, "end_ms": 300}],
    )
    crossing, _ = map_provider_turns(
        **{**common,
           "timing_evidence": _evidence(
               base, anchors, source_id=source_id, now=now, spans=spans,
               selection_revision=2,
           ),
           "timeline_events": (
            (base - timedelta(seconds=1), 1, None),
            (base + timedelta(milliseconds=200), 2, patient),
        )},
        timing_spans=spans,
        turns=[{"text": "x", "start_ms": 100, "end_ms": 300}],
    )
    assert unverified[0]["assignment_status"] == "needs_assignment"
    assert unverified[0]["start_ms"] is None
    assert gap[0]["assignment_status"] == "needs_assignment"
    assert frozen_prefix[0]["assignment_status"] == "no_patient_selected"
    assert crossing[0]["assignment_status"] == "needs_assignment"


def test_unusable_timing_keeps_valid_receipt_local_speaker_label():
    source_id = uuid4()
    turns, ranges = map_provider_turns(
        source_id=source_id, capture_epoch=4, sample_count=1600,
        timing_spans=[], timing_evidence={"version": 1, "status": "unverified_internal"},
        turns=[{"text": "synthetic", "speaker_id": "speaker-2", "start_ms": 10, "end_ms": 50}],
        timeline_events=(), timeline_valid=False, now=datetime.now(timezone.utc),
    )
    assert turns[0]["speaker_id"] == "speaker-2"
    assert turns[0]["start_ms"] is None and turns[0]["end_ms"] is None
    assert turns[0]["assignment_status"] == "needs_assignment"
    assert ranges[0].label is None
