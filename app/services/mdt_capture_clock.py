"""Pure, conservative clock reconciliation for MDT source timing.

Each authenticated issue/ack exchange binds one epoch-local 16 kHz monotonic
frame sample to a server UTC interval. The caller is responsible for
authenticating and persisting the source, epoch, challenge nonce and timestamps
in the same authorization boundary. Client wall-clock timestamps are never
accepted here.

Initial synthetic-verification limits (real-device validation remains pending):
250 ms maximum handshake RTT, 30 s maximum anchor age, 100 ms maximum output
uncertainty half-width, +/-500 ppm source-clock drift, at most 16 anchors, and
at most 31 seconds of projection from any anchor. Every anchor creates a
conservative UTC cone; envelopes are the intersection of all cones, never a
fit to anchor midpoints alone. These are synthetic assumptions pending device
validation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.errors import AppError
from app.services.mdt_capture import MDT_PCM_SAMPLE_RATE, MDT_MAX_SAMPLE_OFFSET

MAX_HANDSHAKE_RTT = timedelta(milliseconds=250)
MAX_ANCHOR_AGE = timedelta(seconds=30)
MAX_ENVELOPE_HALF_WIDTH = timedelta(milliseconds=100)
MAX_DRIFT_PPM = 500
MAX_CLOCK_ANCHORS = 16
_MICROS_PER_SECOND = 1_000_000
_MAX_FRAME_DELTA = MDT_PCM_SAMPLE_RATE * 31
_MAX_RTT_US = 250_000
_MAX_AGE_US = 30_000_000
_MAX_HALF_WIDTH_US = 100_000
_SLOW_RATE_DENOMINATOR = MDT_PCM_SAMPLE_RATE * (1_000_000 - MAX_DRIFT_PPM)
_FAST_RATE_DENOMINATOR = MDT_PCM_SAMPLE_RATE * (1_000_000 + MAX_DRIFT_PPM)


@dataclass(frozen=True, slots=True)
class MDTClockAnchor:
    """One authenticated challenge response; `frame` is an epoch-local tick."""

    source_id: UUID
    capture_epoch: int
    challenge_id: UUID
    issued_at: datetime
    acknowledged_at: datetime
    frame: int


@dataclass(frozen=True, slots=True)
class MDTUTCEnvelope:
    earliest: datetime
    latest: datetime

    @property
    def half_width(self) -> timedelta:
        delta = self.latest - self.earliest
        micros = (delta.days * 86_400 + delta.seconds) * _MICROS_PER_SECOND + delta.microseconds
        return timedelta(microseconds=(micros + 1) // 2)


def _utc(value: datetime) -> datetime:
    try:
        valid_zone = isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None
        if not valid_zone:
            raise _invalid()
        return value.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        raise AppError(422, "mdt_clock_invalid", "Capture clock verification failed")


def _invalid() -> AppError:
    return AppError(422, "mdt_clock_invalid", "Capture clock verification failed")


def _datetime_us(value: datetime) -> int:
    normalized = _utc(value)
    delta = normalized - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86_400 + delta.seconds) * _MICROS_PER_SECOND + delta.microseconds


def _from_datetime_us(value: int) -> datetime:
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value)
    except (OverflowError, ValueError):
        raise _invalid() from None


def _floor_ratio(numerator: int, denominator: int) -> int:
    return numerator // denominator


def _ceil_ratio(numerator: int, denominator: int) -> int:
    return -((-numerator) // denominator)


def _cone_us(anchor: MDTClockAnchor, frame: int) -> tuple[int, int]:
    # A source clock running faster yields less UTC time per frame; when
    # projecting backwards, rate bounds swap roles. Use exact integer ratios
    # and round outward to the nearest representable UTC microsecond.
    delta = frame - anchor.frame
    if abs(delta) > _MAX_FRAME_DELTA:
        raise _invalid()
    return _project_bounds_us(
        (_datetime_us(anchor.issued_at), _datetime_us(anchor.acknowledged_at)), delta,
    )


def _project_bounds_us(bounds: tuple[int, int], delta_frames: int) -> tuple[int, int]:
    if abs(delta_frames) > _MAX_FRAME_DELTA:
        raise _invalid()
    numerator = delta_frames * _MICROS_PER_SECOND * 1_000_000
    if delta_frames >= 0:
        lower_denominator, upper_denominator = _FAST_RATE_DENOMINATOR, _SLOW_RATE_DENOMINATOR
    else:
        lower_denominator, upper_denominator = _SLOW_RATE_DENOMINATOR, _FAST_RATE_DENOMINATOR
    lower = bounds[0] + _floor_ratio(numerator, lower_denominator)
    upper = bounds[1] + _ceil_ratio(numerator, upper_denominator)
    if lower > upper:
        raise _invalid()
    return lower, upper


def _intersect_us(envelopes: list[tuple[int, int]]) -> tuple[int, int]:
    earliest = max(item[0] for item in envelopes)
    latest = min(item[1] for item in envelopes)
    if earliest > latest:
        raise _invalid()
    return earliest, latest


def _envelope(bounds: tuple[int, int]) -> MDTUTCEnvelope:
    return MDTUTCEnvelope(_from_datetime_us(bounds[0]), _from_datetime_us(bounds[1]))


def validate_mdt_clock_anchor_chain(
    *, source_id: UUID, capture_epoch: int,
    anchors: tuple[MDTClockAnchor, ...], now: datetime,
) -> None:
    """Reject malformed or globally unreachable persisted/candidate anchors."""
    current = _datetime_us(now)
    if (
        not isinstance(source_id, UUID)
        or type(capture_epoch) is not int or capture_epoch < 1
        or not isinstance(anchors, tuple) or not 1 <= len(anchors) <= MAX_CLOCK_ANCHORS
    ):
        raise _invalid()
    seen_challenges: set[UUID] = set()
    previous_frame = -1
    prepared: list[tuple[MDTClockAnchor, int, int]] = []
    for anchor in anchors:
        if (
            not isinstance(anchor, MDTClockAnchor)
            or anchor.source_id != source_id
            or type(anchor.capture_epoch) is not int or anchor.capture_epoch != capture_epoch
            or not isinstance(anchor.challenge_id, UUID)
            or anchor.challenge_id in seen_challenges
            or type(anchor.frame) is not int or not 0 <= anchor.frame <= MDT_MAX_SAMPLE_OFFSET
            or anchor.frame <= previous_frame
        ):
            raise _invalid()
        issued, acknowledged = _datetime_us(anchor.issued_at), _datetime_us(anchor.acknowledged_at)
        if acknowledged < issued or acknowledged - issued > _MAX_RTT_US:
            raise _invalid()
        if issued > current or current - acknowledged > _MAX_AGE_US:
            raise _invalid()
        seen_challenges.add(anchor.challenge_id)
        previous_frame = anchor.frame
        prepared.append((anchor, issued, acknowledged))

    reachable = (prepared[0][1], prepared[0][2])
    previous_frame = prepared[0][0].frame
    for anchor, issued, acknowledged in prepared[1:]:
        reachable = _project_bounds_us(reachable, anchor.frame - previous_frame)
        reachable = (max(reachable[0], issued), min(reachable[1], acknowledged))
        if reachable[0] > reachable[1]:
            raise _invalid()
        previous_frame = anchor.frame


def verify_mdt_turn_clock(
    *,
    source_id: UUID,
    capture_epoch: int,
    anchors: tuple[MDTClockAnchor, ...],
    turn_start_frame: int,
    turn_end_frame: int,
    recording_start_frame: int,
    recording_end_frame: int,
    intake_at: datetime,
    now: datetime,
) -> MDTUTCEnvelope:
    """Map a whole source-frame turn to a conservative server UTC envelope.

    `recording_end_frame` is the last captured/accepted frame, and `intake_at`
    is the server time the corresponding bounded media became durable. Gaps
    have no anchors and therefore must be represented as separate intervals by
    the caller; a turn spanning a gap must not be passed as one assignment.
    """
    intake, current = _datetime_us(intake_at), _datetime_us(now)
    if (
        not isinstance(source_id, UUID)
        or type(capture_epoch) is not int or capture_epoch < 1
        or not isinstance(anchors, tuple) or not 2 <= len(anchors) <= MAX_CLOCK_ANCHORS
        or any(type(value) is not int or value < 0 or value > MDT_MAX_SAMPLE_OFFSET for value in (
            turn_start_frame, turn_end_frame, recording_start_frame, recording_end_frame,
        ))
        or turn_end_frame <= turn_start_frame
        or recording_end_frame < recording_start_frame
        or turn_start_frame < recording_start_frame
        or turn_end_frame > recording_end_frame
        or intake > current
    ):
        raise _invalid()

    validate_mdt_clock_anchor_chain(
        source_id=source_id, capture_epoch=capture_epoch, anchors=anchors, now=now,
    )
    prepared = [(anchor, _datetime_us(anchor.issued_at), _datetime_us(anchor.acknowledged_at))
                for anchor in anchors]
    if any(acknowledged > intake for _, _, acknowledged in prepared):
        # An anchor observed after durable intake cannot justify earlier
        # captured timing for this accepted media.
        raise _invalid()

    start_bounds = _intersect_us([_cone_us(anchor, turn_start_frame) for anchor, _, _ in prepared])
    end_bounds = _intersect_us([_cone_us(anchor, turn_end_frame) for anchor, _, _ in prepared])
    # A whole turn must have one interval envelope. Monotonicity means the
    # conservative start lower bound and end upper bound bound every frame.
    whole_bounds = (start_bounds[0], end_bounds[1])
    if (
        whole_bounds[1] < whole_bounds[0]
        or whole_bounds[1] > intake
        or start_bounds[1] - start_bounds[0] > 2 * _MAX_HALF_WIDTH_US
        or end_bounds[1] - end_bounds[0] > 2 * _MAX_HALF_WIDTH_US
    ):
        raise _invalid()
    return _envelope(whole_bounds)


def envelope_within_one_timeline_interval(
    envelope: MDTUTCEnvelope,
    intervals: tuple[tuple[datetime, datetime], ...],
) -> bool:
    """Return true only when one patient-state interval contains the full turn."""
    if (
        not isinstance(envelope, MDTUTCEnvelope)
        or not isinstance(intervals, tuple)
        or len(intervals) > 256
    ):
        return False
    try:
        envelope_start, envelope_end = _datetime_us(envelope.earliest), _datetime_us(envelope.latest)
    except (AppError, AttributeError, TypeError):
        return False
    if envelope_start > envelope_end:
        return False
    previous_end: int | None = None
    normalized: list[tuple[int, int]] = []
    for interval in intervals:
        if not isinstance(interval, tuple) or len(interval) != 2:
            return False
        start, end = interval
        try:
            lower, upper = _datetime_us(start), _datetime_us(end)
        except (AppError, AttributeError, TypeError):
            return False
        if lower >= upper or (previous_end is not None and lower < previous_end):
            return False
        previous_end = upper
        normalized.append((lower, upper))
    return any(lower <= envelope_start and envelope_end <= upper for lower, upper in normalized)
