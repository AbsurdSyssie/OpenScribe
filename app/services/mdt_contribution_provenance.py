"""Read-only content-free projections for persisted MDT contribution erasures."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models_mdt_deletion import MDTContributionErasedRange
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import MDTPatientSnapshotSegment
from app.services.mdt_contribution_ranges import (
    MAX_CANONICAL_CODEPOINTS,
    InvalidContributionRange,
    ranges_intersect_original_interval,
)

Interval = tuple[int, int]


@dataclass(frozen=True, slots=True)
class CoordinateRun:
    """One disjoint live run with its immutable original and compact offsets."""

    original_start: int
    original_end: int
    live_start: int
    live_end: int


@dataclass(frozen=True, slots=True)
class ResultCoordinateProjection:
    """Content-free map between original and live coordinates for one result."""

    result_id: UUID
    source_id: UUID
    original_length: int
    erased_ranges: tuple[Interval, ...]
    runs: tuple[CoordinateRun, ...]


def _normalize_erased_ranges(values: Iterable[Interval]) -> tuple[Interval, ...]:
    normalized: list[Interval] = []
    try:
        rows = list(values)
    except TypeError as exc:
        raise InvalidContributionRange("Erased ranges must be iterable") from exc
    for row in rows:
        if (not isinstance(row, (tuple, list)) or len(row) != 2
                or type(row[0]) is not int or type(row[1]) is not int
                or row[0] < 0 or row[1] <= row[0]):
            raise InvalidContributionRange("Saved erased range is invalid")
        normalized.append((row[0], row[1]))
    normalized.sort()
    merged: list[Interval] = []
    for start, end in normalized:
        if merged and start <= merged[-1][1]:
            old_start, old_end = merged[-1]
            merged[-1] = (old_start, max(old_end, end))
        else:
            merged.append((start, end))
    return tuple(merged)


def build_result_coordinate_projection(
    *, result_id: UUID, source_id: UUID, erased_ranges: Iterable[Interval],
    live_run_lengths: Sequence[int],
) -> ResultCoordinateProjection:
    """Build offsets from sanitized integer lengths and original erasures.

    live_run_lengths contains one surviving length per original-order run. No
    text is accepted or decrypted by this helper.
    """
    if not isinstance(result_id, UUID) or not isinstance(source_id, UUID):
        raise InvalidContributionRange("Result and source IDs are invalid")
    if not isinstance(live_run_lengths, (list, tuple)):
        raise InvalidContributionRange("Live run lengths must be ordered")
    if any(type(length) is not int or length <= 0 for length in live_run_lengths):
        if live_run_lengths:
            raise InvalidContributionRange("Live run lengths must be positive integers")
    erased = _normalize_erased_ranges(erased_ranges)
    live_length = sum(live_run_lengths)
    erased_length = sum(end - start for start, end in erased)
    original_length = live_length + erased_length
    if original_length > MAX_CANONICAL_CODEPOINTS:
        raise InvalidContributionRange("Original result exceeds the supported length")
    if any(end > original_length for _, end in erased):
        raise InvalidContributionRange("Erased range exceeds the result")

    expected_run_lengths: list[int] = []
    cursor = 0
    for start, end in erased:
        if cursor < start:
            expected_run_lengths.append(start - cursor)
        cursor = end
    if cursor < original_length:
        expected_run_lengths.append(original_length - cursor)
    if tuple(expected_run_lengths) != tuple(live_run_lengths):
        raise InvalidContributionRange("Sanitized run lengths do not match saved erasures")

    runs: list[CoordinateRun] = []
    original_cursor = live_cursor = 0
    for start, end in erased:
        if original_cursor < start:
            length = start - original_cursor
            runs.append(CoordinateRun(original_cursor, start, live_cursor, live_cursor + length))
            live_cursor += length
        original_cursor = end
    if original_cursor < original_length:
        length = original_length - original_cursor
        runs.append(CoordinateRun(original_cursor, original_length, live_cursor, live_cursor + length))
        live_cursor += length
    if live_cursor != live_length:
        raise InvalidContributionRange("Coordinate projection is inconsistent")
    return ResultCoordinateProjection(
        result_id=result_id, source_id=source_id, original_length=original_length,
        erased_ranges=erased, runs=tuple(runs),
    )


def read_mdt_result_coordinate_projection(
    db: Session, *, transcript_id: UUID, meeting_id: UUID, result_id: UUID,
    live_run_lengths: Sequence[int],
) -> ResultCoordinateProjection:
    """Read durable erased offsets under exact result/root/room scope."""
    result_row = db.execute(select(
        MDTTranscriptionResult.id, MDTTranscriptionResult.source_id,
    ).where(
        MDTTranscriptionResult.id == result_id,
        MDTTranscriptionResult.transcript_id == transcript_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    )).one_or_none()
    if result_row is None:
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    source_id = result_row.source_id
    persisted_ranges = db.execute(select(
        MDTContributionErasedRange.start_offset,
        MDTContributionErasedRange.end_offset,
    ).where(
        MDTContributionErasedRange.result_id == result_id,
        MDTContributionErasedRange.transcript_id == transcript_id,
        MDTContributionErasedRange.meeting_id == meeting_id,
        MDTContributionErasedRange.source_id == source_id,
    ).order_by(
        MDTContributionErasedRange.start_offset,
        MDTContributionErasedRange.end_offset,
        MDTContributionErasedRange.id,
    )).all()
    return build_result_coordinate_projection(
        result_id=result_id, source_id=source_id,
        erased_ranges=tuple((row.start_offset, row.end_offset) for row in persisted_ranges),
        live_run_lengths=live_run_lengths,
    )


def _validate_span(start: int, end: int, *, upper: int) -> None:
    if (type(start) is not int or type(end) is not int
            or start < 0 or end <= start or end > upper):
        raise InvalidContributionRange("Selected span is outside its coordinate space")


def original_to_live(
    projection: ResultCoordinateProjection, start: int, end: int,
) -> tuple[Interval, ...]:
    """Project an original span to zero or more live half-open runs."""
    _validate_span(start, end, upper=projection.original_length)
    mapped: list[Interval] = []
    for run in projection.runs:
        left, right = max(start, run.original_start), min(end, run.original_end)
        if left < right:
            live_left = run.live_start + (left - run.original_start)
            mapped.append((live_left, live_left + (right - left)))
    return tuple(mapped)


def live_to_original(
    projection: ResultCoordinateProjection, start: int, end: int,
) -> tuple[Interval, ...]:
    """Project a compact live span to one or more immutable original runs."""
    live_length = projection.runs[-1].live_end if projection.runs else 0
    _validate_span(start, end, upper=live_length)
    mapped: list[Interval] = []
    for run in projection.runs:
        left, right = max(start, run.live_start), min(end, run.live_end)
        if left < right:
            original_left = run.original_start + (left - run.live_start)
            mapped.append((original_left, original_left + (right - left)))
    return tuple(mapped)


def affected_snapshot_ids_for_result_erasure(
    db: Session, *, transcript_id: UUID, meeting_id: UUID,
    result_id: UUID, erased_ranges: Iterable[Interval],
) -> tuple[UUID, ...]:
    """Return same-root snapshot IDs whose saved segments overlap erasure.

    The query selects only opaque IDs, source IDs, and integer offsets. It never
    reads encrypted payloads or accepts patient content.
    """
    ranges = _normalize_erased_ranges(erased_ranges)
    result_row = db.execute(select(
        MDTTranscriptionResult.id, MDTTranscriptionResult.source_id,
    ).where(
        MDTTranscriptionResult.id == result_id,
        MDTTranscriptionResult.transcript_id == transcript_id,
        MDTTranscriptionResult.meeting_id == meeting_id,
    )).one_or_none()
    if result_row is None:
        raise AppError(404, "mdt_result_unavailable", "Transcription result is unavailable")
    expected_source_id = result_row.source_id
    rows = db.execute(select(
        MDTPatientSnapshotSegment.snapshot_id,
        MDTPatientSnapshotSegment.source_id,
        MDTPatientSnapshotSegment.start_offset,
        MDTPatientSnapshotSegment.end_offset,
    ).where(
        MDTPatientSnapshotSegment.result_id == result_id,
        MDTPatientSnapshotSegment.transcript_id == transcript_id,
        MDTPatientSnapshotSegment.meeting_id == meeting_id,
        MDTPatientSnapshotSegment.source_id == expected_source_id,
    ).order_by(
        MDTPatientSnapshotSegment.segment_order,
        MDTPatientSnapshotSegment.snapshot_id,
        MDTPatientSnapshotSegment.id,
    )).all()
    return _affected_snapshot_ids_from_segments(
        rows, expected_source_id=expected_source_id, erased_ranges=ranges,
    )


def _affected_snapshot_ids_from_segments(
    segments: Iterable[object], *, expected_source_id: UUID,
    erased_ranges: Iterable[Interval],
) -> tuple[UUID, ...]:
    """Pure projection over ordered, content-free snapshot segment rows."""
    affected: list[UUID] = []
    seen: set[UUID] = set()
    ranges = _normalize_erased_ranges(erased_ranges)
    for row in segments:
        try:
            snapshot_id, source_id, start, end = row
        except (TypeError, ValueError) as exc:
            raise InvalidContributionRange("Snapshot provenance row is invalid") from exc
        if (not isinstance(snapshot_id, UUID) or source_id != expected_source_id
                or type(start) is not int or type(end) is not int or start < 0 or end <= start):
            raise InvalidContributionRange("Snapshot provenance row is invalid")
        if (snapshot_id not in seen and any(
            ranges_intersect_original_interval(start, end, (erased,)) for erased in ranges
        )):
            seen.add(snapshot_id)
            affected.append(snapshot_id)
    return tuple(affected)
