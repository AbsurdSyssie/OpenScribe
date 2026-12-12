"""Conservative mapping from receipt-bound provider turns to patient time."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from app.errors import AppError
from app.services.mdt_capture_clock import MDTClockAnchor, verify_mdt_turn_clock
from app.services.mdt_assignment_ranges import AssignmentRange, NoPatientSelected
from app.services.stt import normalize_speaker_id

_PROVIDER_TIMESTAMP_UNCERTAINTY_SAMPLES = 8  # +/- 0.5 ms at 16 kHz

def _datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if result.tzinfo is None or result.utcoffset() is None:
        return None
    return result.astimezone(timezone.utc)


def _anchors(evidence: object, source_id: UUID, capture_epoch: int) -> tuple[MDTClockAnchor, ...] | None:
    if not isinstance(evidence, dict) or evidence.get("version") != 1 or evidence.get("status") != "server_verified":
        return None
    raw = evidence.get("calibration_anchors")
    if not isinstance(raw, list) or not 2 <= len(raw) <= 16:
        return None
    rows: list[MDTClockAnchor] = []
    try:
        for item in raw:
            if not isinstance(item, dict) or set(item) != {"challenge_id", "frame", "issued_at", "acknowledged_at"}:
                return None
            rows.append(MDTClockAnchor(
                source_id=source_id, capture_epoch=capture_epoch,
                challenge_id=UUID(item["challenge_id"]), frame=item["frame"],
                issued_at=_datetime(item["issued_at"]), acknowledged_at=_datetime(item["acknowledged_at"]),
            ))
    except (ValueError, TypeError):
        return None
    if any(row.issued_at is None or row.acknowledged_at is None for row in rows):
        return None
    return tuple(rows)


def _intervals(events: tuple[tuple[datetime, int, UUID | None], ...], *, timeline_valid: bool) -> tuple[tuple[datetime, datetime, UUID | None], ...] | None:
    if not timeline_valid or not events or len(events) > 256:
        return None
    if any(not isinstance(row, tuple) or len(row) != 3 for row in events):
        return None
    if any(
        not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None
        or type(order) is not int or (patient_id is not None and not isinstance(patient_id, UUID))
        for at, order, patient_id in events
    ):
        return None
    rows = sorted(events, key=lambda row: (row[1], row[0]))
    if any(
        not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None
        or type(order) is not int or order != index + 1
        or (patient_id is not None and not isinstance(patient_id, UUID))
        or (index and at < rows[index - 1][0])
        for index, (at, order, patient_id) in enumerate(rows)
    ):
        return None
    result = []
    for index, (start, _order, patient_id) in enumerate(rows):
        end = rows[index + 1][0] if index + 1 < len(rows) else datetime.max.replace(tzinfo=timezone.utc)
        if end > start:
            result.append((start.astimezone(timezone.utc), end.astimezone(timezone.utc), patient_id))
    return tuple(result)


def map_provider_turns(
    *, source_id: UUID, capture_epoch: int, sample_count: int,
    timing_spans: object, timing_evidence: object, turns: list[dict[str, Any]],
    timeline_events: tuple[tuple[datetime, int, UUID | None], ...],
    timeline_valid: bool, now: datetime,
) -> tuple[list[dict[str, Any]], tuple[AssignmentRange, ...]]:
    """Keep turns unassigned unless the entire conservative envelope fits one state."""
    anchors = _anchors(timing_evidence, source_id, capture_epoch)
    evidence = timing_evidence if isinstance(timing_evidence, dict) else {}
    intake_at = _datetime(evidence.get("intake_at"))
    recording_started_at = _datetime(evidence.get("recording_started_at"))
    source_mute_boundary = _datetime(evidence.get("source_mute_boundary"))
    spans = timing_spans if isinstance(timing_spans, list) else []
    bounds = evidence.get("span_bounds") if isinstance(evidence.get("span_bounds"), list) else []
    possible = evidence.get("possible_utc_envelopes") if isinstance(evidence.get("possible_utc_envelopes"), list) else []
    spans_match = len(spans) == len(bounds) == len(possible) and all(
        isinstance(span, dict) and isinstance(bound, dict) and isinstance(envelope, dict)
        and span.get("file_start_sample") == bound.get("file_start_sample")
        and span.get("file_end_sample") == bound.get("file_end_sample")
        and span.get("timeline_start_frame") == bound.get("frame_start")
        and span.get("timeline_end_frame") == bound.get("frame_end")
        and envelope == {"utc_earliest": bound.get("utc_earliest"), "utc_latest": bound.get("utc_latest")}
        for span, bound, envelope in zip(spans, bounds, possible)
    )
    prior_file_end = prior_frame_end = -1
    for span in spans:
        if (
            not isinstance(span, dict)
            or any(type(span.get(key)) is not int or span[key] < 0 for key in (
                "file_start_sample", "file_end_sample", "timeline_start_frame", "timeline_end_frame",
            ))
            or span["file_end_sample"] <= span["file_start_sample"]
            or span["timeline_end_frame"] <= span["timeline_start_frame"]
            or span["file_start_sample"] < prior_file_end
            or span["timeline_start_frame"] < prior_frame_end
        ):
            spans_match = False
            break
        prior_file_end, prior_frame_end = span["file_end_sample"], span["timeline_end_frame"]
    selection_revision = evidence.get("selection_revision")
    if (type(selection_revision) is int and selection_revision >= 0
            and all(isinstance(event, tuple) and len(event) == 3 for event in timeline_events)):
        prefix = tuple(event for event in timeline_events if event[1] <= selection_revision)
        prefix_valid = (
            timeline_valid and len(prefix) == selection_revision
            and all(event[1] == index for index, event in enumerate(prefix, start=1))
        )
        if prefix_valid and intake_at is not None:
            prefix_valid = all(
                isinstance(event[0], datetime) and event[0].tzinfo is not None
                and event[0].utcoffset() is not None
                and event[0].astimezone(timezone.utc) <= intake_at
                for event in prefix
            )
    else:
        prefix, prefix_valid = (), False
    intervals = _intervals(prefix, timeline_valid=prefix_valid)
    latest_frame = max((item["timeline_end_frame"] for item in spans if isinstance(item, dict)
                        and type(item.get("timeline_end_frame")) is int), default=-1)
    publication_at = (
        now.astimezone(timezone.utc)
        if isinstance(now, datetime) and now.tzinfo is not None and now.utcoffset() is not None
        else None
    )
    intake_not_future = bool(intake_at and publication_at and intake_at <= publication_at)
    span_clock_match = bool(anchors and intake_at and intake_not_future and spans_match and latest_frame > 0)
    if span_clock_match:
        for span, bound in zip(spans, bounds, strict=True):
            try:
                expected = verify_mdt_turn_clock(
                    source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
                    turn_start_frame=span["timeline_start_frame"],
                    turn_end_frame=span["timeline_end_frame"],
                    recording_start_frame=0, recording_end_frame=latest_frame,
                    intake_at=intake_at, now=intake_at,
                )
            except (AppError, TypeError, ValueError, OverflowError):
                span_clock_match = False
                break
            if (
                _datetime(bound.get("utc_earliest")) != expected.earliest
                or _datetime(bound.get("utc_latest")) != expected.latest
            ):
                span_clock_match = False
                break
    verified = bool(anchors and intake_at and recording_started_at and source_mute_boundary
                    and intervals and spans and spans_match and span_clock_match)
    mapped: list[dict[str, Any]] = []
    labels: list[UUID | str | None] = []
    for turn in turns:
        item = dict(turn)
        label: UUID | str | None = None
        start_ms, end_ms = item.get("start_ms"), item.get("end_ms")
        item["start_ms"] = item["end_ms"] = None
        if verified and type(start_ms) is int and type(end_ms) is int and 0 <= start_ms < end_ms:
            start_sample = start_ms * 16 - _PROVIDER_TIMESTAMP_UNCERTAINTY_SAMPLES
            end_sample = end_ms * 16 + _PROVIDER_TIMESTAMP_UNCERTAINTY_SAMPLES
            if 0 <= start_sample < end_sample <= sample_count:
                containing = [(span_index, span) for span_index, span in enumerate(spans) if isinstance(span, dict) and (
                    type(span.get("file_start_sample")) is int
                    and type(span.get("file_end_sample")) is int
                    and type(span.get("timeline_start_frame")) is int
                    and type(span.get("timeline_end_frame")) is int
                    and span["file_start_sample"] <= start_sample
                    and end_sample <= span["file_end_sample"]
                    and span["timeline_end_frame"] - span["timeline_start_frame"]
                    == span["file_end_sample"] - span["file_start_sample"]
                )]
                if len(containing) == 1:
                    span_index, span = containing[0]
                    frame_start = span["timeline_start_frame"] + start_sample - span["file_start_sample"]
                    frame_end = span["timeline_start_frame"] + end_sample - span["file_start_sample"]
                    try:
                        envelope = verify_mdt_turn_clock(
                            source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
                            turn_start_frame=frame_start, turn_end_frame=frame_end,
                            recording_start_frame=0, recording_end_frame=latest_frame,
                            intake_at=intake_at, now=intake_at,
                        )
                    except (AppError, TypeError, ValueError, OverflowError):
                        envelope = None
                    if envelope is not None:
                        item["start_ms"], item["end_ms"] = start_ms, end_ms
                        span_envelope = _datetime(bounds[span_index].get("utc_earliest"))
                        span_latest = _datetime(bounds[span_index].get("utc_latest"))
                        if (envelope.earliest <= recording_started_at
                                or envelope.earliest <= source_mute_boundary
                                or span_envelope is None or span_latest is None
                                or envelope.earliest < span_envelope
                                or envelope.latest > span_latest):
                            matching = []
                        else:
                            matching = [patient_id for left, right, patient_id in intervals
                                        if left <= envelope.earliest and envelope.latest < right]
                        if len(matching) == 1:
                            label = matching[0] if matching[0] is not None else NoPatientSelected.value
        # Speaker identifiers are anonymous provider labels, scoped to the
        # receipt by the result row. Timing uncertainty affects patient
        # assignment, not a label attached to an otherwise valid segment.
        item["speaker_id"] = normalize_speaker_id(item.get("speaker_id"))
        if isinstance(label, UUID):
            item["assignment_status"] = "assigned"
        elif label == NoPatientSelected.value:
            item["assignment_status"] = "no_patient_selected"
        else:
            item["assignment_status"] = "needs_assignment"
        mapped.append(item)
        labels.append(label)

    ranges: list[AssignmentRange] = []
    cursor = 0
    for index, (turn, label) in enumerate(zip(mapped, labels, strict=True)):
        if index:
            separator_label = label if label == labels[index - 1] else None
            _append_range(ranges, cursor, cursor + 1, separator_label)
            cursor += 1
        end = cursor + len(turn["text"])
        _append_range(ranges, cursor, end, label)
        cursor = end
    return mapped, tuple(ranges)


def _append_range(ranges: list[AssignmentRange], start: int, end: int, label: UUID | str | None) -> None:
    if end <= start:
        return
    if ranges and ranges[-1].end == start and ranges[-1].label == label:
        prior = ranges[-1]
        ranges[-1] = AssignmentRange(prior.start, end, label)
    else:
        ranges.append(AssignmentRange(start, end, label))
