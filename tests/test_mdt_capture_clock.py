"""Synthetic clock reconciliation checks; no audio, provider or database."""
from datetime import datetime, timedelta, timezone, tzinfo
from uuid import uuid4

import pytest

from app.errors import AppError
from app.services.mdt_capture_clock import (
    MAX_CLOCK_ANCHORS,
    MDTClockAnchor,
    MDTUTCEnvelope,
    _cone_us,
    envelope_within_one_timeline_interval,
    verify_mdt_turn_clock,
)


BASE = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _anchors(*, first_latency=timedelta(milliseconds=20), second_latency=timedelta(milliseconds=20)):
    source_id = uuid4()
    return source_id, (
        MDTClockAnchor(source_id, 1, uuid4(), BASE, BASE + first_latency, 0),
        MDTClockAnchor(
            source_id, 1, uuid4(), BASE + timedelta(seconds=10),
            BASE + timedelta(seconds=10) + second_latency, 160_000,
        ),
    )


def _verify(source_id, anchors, **overrides):
    args = {
        "source_id": source_id,
        "capture_epoch": 1,
        "anchors": anchors,
        "turn_start_frame": 80_000,
        "turn_end_frame": 96_000,
        "recording_start_frame": 0,
        "recording_end_frame": 160_000,
        "intake_at": BASE + timedelta(seconds=12),
        "now": BASE + timedelta(seconds=13),
    }
    args.update(overrides)
    return verify_mdt_turn_clock(**args)


def test_two_anchors_return_conservative_server_envelope() -> None:
    source_id, anchors = _anchors()
    result = _verify(source_id, anchors)
    assert BASE + timedelta(seconds=4.9) < result.earliest < BASE + timedelta(seconds=5.1)
    assert BASE + timedelta(seconds=5.9) < result.latest < BASE + timedelta(seconds=6.1)
    assert result.half_width > timedelta(milliseconds=400)


def test_asymmetric_handshake_latency_uses_interval_cones_not_midpoint_fit() -> None:
    source_id, anchors = _anchors(
        first_latency=timedelta(milliseconds=200),
        second_latency=timedelta(milliseconds=10),
    )
    result = _verify(source_id, anchors)
    assert result.earliest >= BASE + timedelta(seconds=4.9)
    assert result.latest <= BASE + timedelta(seconds=6.1)


@pytest.mark.parametrize("changes", [
    {"turn_start_frame": 0, "turn_end_frame": 160_000, "intake_at": BASE + timedelta(seconds=9)},
    {"turn_start_frame": 150_000, "turn_end_frame": 160_001},
    {"turn_start_frame": 160_000, "turn_end_frame": 160_001},
    {"turn_start_frame": -1},
    {"turn_end_frame": 2**53},
])
def test_out_of_capture_or_after_intake_ranges_fail_closed(changes) -> None:
    source_id, anchors = _anchors()
    with pytest.raises(AppError) as exc:
        _verify(source_id, anchors, **changes)
    assert exc.value.code == "mdt_clock_invalid"


@pytest.mark.parametrize("mutate", ["replay", "backwards", "wrong_source", "wrong_epoch", "rtt", "reversed", "stale"])
def test_invalid_anchor_chain_fails_closed(mutate) -> None:
    source_id, anchors = _anchors()
    first, second = anchors
    if mutate == "replay":
        second = MDTClockAnchor(source_id, 1, first.challenge_id, second.issued_at, second.acknowledged_at, second.frame)
    elif mutate == "backwards":
        second = MDTClockAnchor(source_id, 1, uuid4(), second.issued_at, second.acknowledged_at, first.frame)
    elif mutate == "wrong_source":
        second = MDTClockAnchor(uuid4(), 1, uuid4(), second.issued_at, second.acknowledged_at, second.frame)
    elif mutate == "wrong_epoch":
        second = MDTClockAnchor(source_id, 2, uuid4(), second.issued_at, second.acknowledged_at, second.frame)
    elif mutate == "rtt":
        first = MDTClockAnchor(source_id, 1, first.challenge_id, first.issued_at, first.issued_at + timedelta(milliseconds=251), first.frame)
    elif mutate == "reversed":
        second = MDTClockAnchor(source_id, 1, uuid4(), second.acknowledged_at, second.issued_at, second.frame)
    elif mutate == "stale":
        first = MDTClockAnchor(source_id, 1, first.challenge_id, BASE - timedelta(seconds=31), BASE - timedelta(seconds=31), first.frame)
    with pytest.raises(AppError) as exc:
        _verify(source_id, (first, second))
    assert exc.value.code == "mdt_clock_invalid"


def test_clock_reversal_or_empty_intersection_fails_closed() -> None:
    source_id, anchors = _anchors()
    first, second = anchors
    inconsistent = MDTClockAnchor(
        source_id, 1, uuid4(), BASE + timedelta(seconds=11),
        BASE + timedelta(seconds=11, milliseconds=10), 160_000,
    )
    with pytest.raises(AppError):
        _verify(source_id, (first, inconsistent))


def test_global_anchor_reachability_rejects_inconsistent_middle_chain() -> None:
    source_id = uuid4()
    anchors = (
        MDTClockAnchor(source_id, 1, uuid4(), BASE, BASE, 0),
        MDTClockAnchor(
            source_id, 1, uuid4(), BASE + timedelta(milliseconds=900),
            BASE + timedelta(seconds=1, milliseconds=150), 16_000,
        ),
        MDTClockAnchor(
            source_id, 1, uuid4(), BASE + timedelta(seconds=2, milliseconds=4),
            BASE + timedelta(seconds=2, milliseconds=4), 32_000,
        ),
    )
    # Independent cones at +10 s intersect, but the +2.004 s anchor cannot be
    # reached from frame 0 within the +/-500 ppm rate bound.
    with pytest.raises(AppError) as exc:
        verify_mdt_turn_clock(
            source_id=source_id, capture_epoch=1, anchors=anchors,
            turn_start_frame=160_000, turn_end_frame=160_001,
            recording_start_frame=0, recording_end_frame=160_001,
            intake_at=BASE + timedelta(seconds=11), now=BASE + timedelta(seconds=13),
        )
    assert exc.value.code == "mdt_clock_invalid"


def test_turn_envelope_must_fit_wholly_inside_one_timeline_interval() -> None:
    source_id, anchors = _anchors()
    envelope = _verify(source_id, anchors)
    assert envelope_within_one_timeline_interval(
        envelope,
        ((BASE, BASE + timedelta(seconds=7)),),
    )
    assert not envelope_within_one_timeline_interval(
        envelope,
        (
            (BASE, BASE + timedelta(seconds=5, milliseconds=500)),
            (BASE + timedelta(seconds=5, milliseconds=500), BASE + timedelta(seconds=7)),
        ),
    )


def test_timeline_validation_checks_all_intervals_before_returning_true() -> None:
    envelope = MDTUTCEnvelope(BASE + timedelta(seconds=5), BASE + timedelta(seconds=6))
    assert not envelope_within_one_timeline_interval(
        envelope,
        (
            (BASE, BASE + timedelta(seconds=7)),
            (BASE + timedelta(seconds=6, milliseconds=500), BASE + timedelta(seconds=8)),
        ),
    )
    assert not envelope_within_one_timeline_interval(
        envelope,
        ((BASE + timedelta(seconds=7), BASE + timedelta(seconds=6)),),
    )
    assert not envelope_within_one_timeline_interval(
        MDTUTCEnvelope(BASE + timedelta(seconds=6), BASE + timedelta(seconds=5)),
        ((BASE, BASE + timedelta(seconds=7)),),
    )


def test_drift_uses_rate_bounds_and_rounds_outward_to_microseconds() -> None:
    source_id = uuid4()
    anchor = MDTClockAnchor(source_id, 1, uuid4(), BASE, BASE, 0)
    assert _cone_us(anchor, 16_000) == (
        _micros(BASE + timedelta(microseconds=999_500)),
        _micros(BASE + timedelta(microseconds=1_000_501)),
    )
    assert _cone_us(anchor, 0 - 16_000) == (
        _micros(BASE - timedelta(microseconds=1_000_501)),
        _micros(BASE - timedelta(microseconds=999_500)),
    )


def _micros(value: datetime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = value - epoch
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def test_uncertainty_accepts_exact_threshold_and_rejects_above_it() -> None:
    source_id = uuid4()
    anchors = (
        MDTClockAnchor(source_id, 1, uuid4(), BASE, BASE + timedelta(milliseconds=250), 0),
        MDTClockAnchor(
            source_id, 1, uuid4(), BASE + timedelta(seconds=10),
            BASE + timedelta(seconds=10, milliseconds=195), 160_000,
        ),
    )
    result = verify_mdt_turn_clock(
        source_id=source_id, capture_epoch=1, anchors=anchors,
        turn_start_frame=0, turn_end_frame=1,
        recording_start_frame=0, recording_end_frame=160_000,
        intake_at=BASE + timedelta(seconds=12), now=BASE + timedelta(seconds=13),
    )
    assert timedelta(milliseconds=100) <= result.half_width < timedelta(milliseconds=101)

    too_uncertain = (
        anchors[0],
        MDTClockAnchor(
            source_id, 1, uuid4(), BASE + timedelta(seconds=10),
            BASE + timedelta(seconds=10, milliseconds=201), 160_000,
        ),
    )
    with pytest.raises(AppError):
        verify_mdt_turn_clock(
            source_id=source_id, capture_epoch=1, anchors=too_uncertain,
            turn_start_frame=0, turn_end_frame=1,
            recording_start_frame=0, recording_end_frame=160_000,
            intake_at=BASE + timedelta(seconds=12), now=BASE + timedelta(seconds=13),
        )


def test_anchor_and_projection_bounds_prevent_quadratic_or_overflow_work() -> None:
    source_id, anchors = _anchors()
    excessive = tuple(
        MDTClockAnchor(source_id, 1, uuid4(), a.issued_at, a.acknowledged_at, a.frame)
        for a in anchors
    ) + tuple(
        MDTClockAnchor(source_id, 1, uuid4(), anchors[-1].issued_at, anchors[-1].acknowledged_at,
                       anchors[-1].frame + i + 1)
        for i in range(MAX_CLOCK_ANCHORS)
    )
    with pytest.raises(AppError):
        _verify(source_id, excessive)
    with pytest.raises(AppError):
        _verify(
            source_id, anchors,
            turn_start_frame=999_999, turn_end_frame=1_000_000,
            recording_end_frame=2**53 - 1,
        )


def test_naive_timezone_and_invalid_timeline_intervals_never_pass() -> None:
    class MissingOffset(tzinfo):
        def utcoffset(self, dt):
            return None

    source_id, anchors = _anchors()
    naive_anchor = MDTClockAnchor(source_id, 1, uuid4(), BASE.replace(tzinfo=None), BASE, 0)
    with pytest.raises(AppError):
        _verify(source_id, (naive_anchor, anchors[1]))
    invalid_zone_anchor = MDTClockAnchor(
        source_id, 1, uuid4(), BASE.replace(tzinfo=MissingOffset()), BASE, 0,
    )
    with pytest.raises(AppError):
        _verify(source_id, (invalid_zone_anchor, anchors[1]))
    bad_envelope = MDTUTCEnvelope(BASE, BASE + timedelta(seconds=1))
    assert not envelope_within_one_timeline_interval(bad_envelope, (None,))
    assert not envelope_within_one_timeline_interval(bad_envelope, ((BASE,),))
    assert not envelope_within_one_timeline_interval(
        bad_envelope,
        ((BASE.replace(tzinfo=None), BASE + timedelta(seconds=2)),),
    )
    assert not envelope_within_one_timeline_interval(
        bad_envelope,
        ((BASE.replace(tzinfo=MissingOffset()), BASE + timedelta(seconds=2)),),
    )


def test_missing_anchor_interval_cannot_map_turn() -> None:
    source_id, anchors = _anchors()
    with pytest.raises(AppError):
        _verify(source_id, anchors[:1])
