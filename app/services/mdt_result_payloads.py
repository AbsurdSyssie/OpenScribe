"""Versioned codecs for encrypted MDT transcription result payloads."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable
from uuid import UUID

from app.services.mdt_assignment_ranges import (
    AssignmentRange, NoPatientSelected, NotPatientRelated,
    validate_assignment_partition,
)
from app.services.mdt_contribution_erasure import ContributionErasureResult
from app.services.mdt_contribution_provenance import ResultCoordinateProjection, build_result_coordinate_projection
from app.services.mdt_contribution_ranges import MAX_CANONICAL_CODEPOINTS, InvalidContributionRange
from app.services.stt import normalize_speaker_id

_TURN_KEYS = {"text", "speaker_id", "start_ms", "end_ms", "assignment_status"}
_ASSIGNMENT_STATUS = {"assigned", "needs_assignment", "no_patient_selected", "not_patient_related"}


class InvalidMdtResultPayload(ValueError):
    """Encrypted transcript result representations disagree or are malformed."""


@dataclass(frozen=True, slots=True)
class DecodedResultPayload:
    turns: tuple[dict[str, object], ...]
    turn_spans: tuple[tuple[int, int], ...]
    original_length: int
    erased_ranges: tuple[tuple[int, int], ...]
    provisional_ranges: dict[str, object] | None
    version: int


def _normalize_erased_ranges(values: Iterable[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    try:
        intervals = list(values)
    except TypeError as exc:
        raise InvalidMdtResultPayload("Erased result ranges are invalid") from exc
    normalized: list[tuple[int, int]] = []
    checked: list[tuple[int, int]] = []
    for value in intervals:
        if (not isinstance(value, (tuple, list)) or len(value) != 2
                or type(value[0]) is not int or type(value[1]) is not int
                or value[0] < 0 or value[1] <= value[0]):
            raise InvalidMdtResultPayload("Erased result ranges are invalid")
        checked.append((value[0], value[1]))
    for start, end in sorted(checked):
        if normalized and start <= normalized[-1][1]:
            normalized[-1] = (normalized[-1][0], max(normalized[-1][1], end))
        else:
            normalized.append((start, end))
    return tuple(normalized)


def _provisional_partition(text: str, value: object) -> dict[str, object]:
    if (not isinstance(value, dict) or set(value) != {"version", "ranges"}
            or type(value.get("version")) is not int or value["version"] != 1
            or not isinstance(value.get("ranges"), list)):
        raise InvalidMdtResultPayload("Provisional result ranges are invalid")
    rows: list[AssignmentRange] = []
    for item in value["ranges"]:
        if not isinstance(item, dict):
            raise InvalidMdtResultPayload("Provisional result range is invalid")
        kind = item.get("kind")
        if not isinstance(kind, str):
            raise InvalidMdtResultPayload("Provisional result range label is invalid")
        expected_keys = {
            "needs_assignment": {"start", "end", "kind"},
            "no_patient_selected": {"start", "end", "kind"},
            "not_patient_related": {"start", "end", "kind"},
            "patient": {"start", "end", "kind", "patient_id"},
        }.get(kind)
        if expected_keys is None or set(item) != expected_keys:
            raise InvalidMdtResultPayload("Provisional result range label is invalid")
        if kind == "needs_assignment":
            label = None
        elif kind == "no_patient_selected":
            label = NoPatientSelected.value
        elif kind == "not_patient_related":
            label = NotPatientRelated.value
        else:
            try:
                label = UUID(item["patient_id"])
            except (TypeError, ValueError, AttributeError) as exc:
                raise InvalidMdtResultPayload("Provisional patient label is invalid") from exc
        try:
            rows.append(AssignmentRange(item["start"], item["end"], label))
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidMdtResultPayload("Provisional result range is invalid") from exc
    try:
        validate_assignment_partition(text, rows)
    except (TypeError, ValueError) as exc:
        raise InvalidMdtResultPayload("Provisional result ranges do not match canonical text") from exc
    return value


def _validate_turns(value: object, *, strict: bool) -> tuple[dict[str, object], ...]:
    if not isinstance(value, list) or len(value) > 100_000:
        raise InvalidMdtResultPayload("Saved result turns are invalid")
    turns: list[dict[str, object]] = []
    for turn in value:
        if not isinstance(turn, dict) or not isinstance(turn.get("text"), str):
            raise InvalidMdtResultPayload("Saved result turn is invalid")
        if strict:
            if set(turn) != _TURN_KEYS or not turn["text"] or "\x00" in turn["text"]:
                raise InvalidMdtResultPayload("Saved result turn is invalid")
            if (not isinstance(turn["assignment_status"], str)
                    or turn["assignment_status"] not in _ASSIGNMENT_STATUS):
                raise InvalidMdtResultPayload("Saved result turn status is invalid")
            speaker = turn["speaker_id"]
            if speaker is not None and normalize_speaker_id(speaker) is None:
                raise InvalidMdtResultPayload("Saved result speaker label is invalid")
            for key in ("start_ms", "end_ms"):
                timing = turn[key]
                if timing is not None and (type(timing) is not int or timing < 0):
                    raise InvalidMdtResultPayload("Saved result turn timing is invalid")
            if ((turn["start_ms"] is None) != (turn["end_ms"] is None)
                    or (turn["start_ms"] is not None and turn["end_ms"] <= turn["start_ms"])):
                raise InvalidMdtResultPayload("Saved result turn timing is invalid")
        turns.append(dict(turn))
    return tuple(turns)


def _validate_v2_spans(
    text: str, turns: tuple[dict[str, object], ...], value: object,
) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, list) or len(value) != len(turns):
        raise InvalidMdtResultPayload("Saved turn spans are invalid")
    spans: list[tuple[int, int]] = []
    previous_end = 0
    for turn, span in zip(turns, value, strict=True):
        if (not isinstance(span, list) or len(span) != 2
                or type(span[0]) is not int or type(span[1]) is not int):
            raise InvalidMdtResultPayload("Saved turn span is invalid")
        start, end = span
        if (start < previous_end or end <= start or end > len(text)
                or text[start:end] != turn["text"]
                or any(char != " " for char in text[previous_end:start])):
            raise InvalidMdtResultPayload("Saved turn span does not match canonical text")
        spans.append((start, end))
        previous_end = end
    if turns:
        if any(char != " " for char in text[previous_end:]):
            raise InvalidMdtResultPayload("Saved turn spans do not cover canonical text")
    elif text and not text.isspace():
        raise InvalidMdtResultPayload("Saved result turns do not match canonical text")
    return tuple(spans)


def decode_result_payload(
    text: str, payload: object, erased_ranges: Iterable[tuple[int, int]],
) -> DecodedResultPayload:
    """Decode legacy v1 or explicit-span v2 result payload without rebuilding text."""
    if (not isinstance(text, str) or len(text) > MAX_CANONICAL_CODEPOINTS
            or "\x00" in text or any(0xD800 <= ord(char) <= 0xDFFF for char in text)):
        raise InvalidMdtResultPayload("Canonical result text is invalid")
    erased = _normalize_erased_ranges(erased_ranges)
    if not isinstance(payload, dict) or type(payload.get("version")) is not int:
        raise InvalidMdtResultPayload("Saved result payload is invalid")
    version = payload["version"]
    if version == 1:
        if erased:
            raise InvalidMdtResultPayload("Erased result is missing its explicit turn spans")
        if set(payload) - {"version", "turns", "provisional_ranges"}:
            raise InvalidMdtResultPayload("Saved result payload is invalid")
        turns = _validate_turns(payload.get("turns"), strict=False)
        if any(not turn["text"] for turn in turns):
            raise InvalidMdtResultPayload("Legacy result turn is empty")
        spans = []
        cursor = 0
        for index, turn in enumerate(turns):
            if index:
                cursor += 1
            start = cursor
            cursor += len(str(turn["text"]))
            spans.append((start, cursor))
        if " ".join(str(turn["text"]) for turn in turns) != text:
            raise InvalidMdtResultPayload("Legacy result turns do not match canonical text")
        provisional = payload.get("provisional_ranges")
        if provisional is not None:
            provisional = _provisional_partition(text, provisional)
        return DecodedResultPayload(
            turns=turns, turn_spans=tuple(spans), original_length=len(text),
            erased_ranges=(), provisional_ranges=provisional, version=1,
        )
    if version != 2 or set(payload) != {
        "version", "turns", "turn_spans", "original_length", "provisional_ranges",
    }:
        raise InvalidMdtResultPayload("Saved result payload version is invalid")
    turns = _validate_turns(payload["turns"], strict=True)
    spans = _validate_v2_spans(text, turns, payload["turn_spans"])
    original_length = payload["original_length"]
    if (type(original_length) is not int or original_length < len(text)
            or original_length > MAX_CANONICAL_CODEPOINTS
            or any(end > original_length for _start, end in erased)
            or original_length != len(text) + sum(end - start for start, end in erased)):
        raise InvalidMdtResultPayload("Saved result original length does not match erasure history")
    provisional = _provisional_partition(text, payload["provisional_ranges"])
    return DecodedResultPayload(
        turns=turns, turn_spans=spans, original_length=original_length,
        erased_ranges=erased, provisional_ranges=provisional, version=2,
    )


def encode_erased_result(
    result: ContributionErasureResult, *, original_length: int,
) -> dict[str, object]:
    """Encode a pure erasure projection as the exact encrypted v2 payload."""
    if not isinstance(result, ContributionErasureResult):
        raise InvalidMdtResultPayload("Erasure result is invalid")
    turns = [dict(turn) for turn in result.turns]
    payload: dict[str, object] = {
        "version": 2,
        "turns": turns,
        "turn_spans": [[start, end] for start, end in result.turn_spans],
        "original_length": original_length,
        "provisional_ranges": result.provisional_ranges,
    }
    decode_result_payload(result.text, payload, result.projection.erased_original_ranges)
    return payload


def coordinate_projection_for_result(
    *, result_id: UUID, source_id: UUID, text: str, original_length: int,
    erased_ranges: Iterable[tuple[int, int]],
) -> ResultCoordinateProjection:
    """Validate the saved original/live length relation and build its span map."""
    erased = _normalize_erased_ranges(erased_ranges)
    if (type(original_length) is not int or original_length < len(text)
            or original_length > MAX_CANONICAL_CODEPOINTS
            or any(end > original_length for _start, end in erased)
            or original_length != len(text) + sum(end - start for start, end in erased)):
        raise InvalidMdtResultPayload("Saved result original length does not match erasure history")
    lengths: list[int] = []
    cursor = 0
    for start, end in erased:
        if cursor < start:
            lengths.append(start - cursor)
        cursor = end
    if cursor < original_length:
        lengths.append(original_length - cursor)
    if sum(lengths) != len(text):
        raise InvalidMdtResultPayload("Saved result erasures do not match live text length")
    try:
        return build_result_coordinate_projection(
            result_id=result_id, source_id=source_id, erased_ranges=erased,
            live_run_lengths=lengths,
        )
    except InvalidContributionRange as exc:
        raise InvalidMdtResultPayload("Saved result coordinate map is invalid") from exc
