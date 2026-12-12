"""Pure erasure projection over the existing encrypted MDT result payload.

This module performs no persistence or authorization. Offsets are Unicode
code-point offsets in the current canonical result text; the returned
``projection.erased_original_ranges`` are the durable provenance to persist.
Turn fragments and their live spans are transient projection data: this helper
does not define a new persisted payload or make them directly compatible with
the current version-1 turn reader.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence
from uuid import UUID

from app.services.mdt_assignment_ranges import (
    AssignmentRange, NotPatientRelated, NoPatientSelected,
    validate_assignment_partition,
)
from app.services.mdt_contribution_ranges import (
    ContributionRangeProjection, InvalidContributionRange, MappedTextRun,
    project_contribution_erasure,
)


@dataclass(frozen=True, slots=True)
class PersistableErasureProjection:
    """Content-safe projection metadata; selected source text is omitted."""

    selected_original_ranges: tuple[tuple[int, int], ...]
    erased_original_ranges: tuple[tuple[int, int], ...]
    surviving_text_runs: tuple[MappedTextRun, ...]


@dataclass(frozen=True, slots=True)
class ContributionErasureResult:
    """Sanitized values for the atomic deletion service to consume.

    ``text`` is the exact surviving canonical text. ``turns`` contains each
    surviving turn fragment in original turn order; fragments created by a
    partial deletion have unknown timing. ``provisional_ranges`` and
    ``assignment_ranges`` are rebased over ``text`` and remain split at every
    erased original-coordinate gap, including when adjacent labels match.
    Persist ``projection.erased_original_ranges`` with the operation. The
    returned turn fragments/spans are transient and are not a replacement for
    the existing version-1 encrypted turn payload.
    """

    text: str
    turns: tuple[dict[str, object], ...]
    turn_spans: tuple[tuple[int, int], ...]
    provisional_ranges: dict[str, object]
    assignment_ranges: tuple[AssignmentRange, ...]
    projection: PersistableErasureProjection


def _label_from_payload(row: object) -> UUID | None | str:
    if not isinstance(row, dict):
        raise InvalidContributionRange("Saved provisional range is invalid")
    kind = row.get("kind")
    if kind == "needs_assignment" and set(row) == {"start", "end", "kind"}:
        return None
    if kind == "no_patient_selected" and set(row) == {"start", "end", "kind"}:
        return NoPatientSelected.value
    if kind == "not_patient_related" and set(row) == {"start", "end", "kind"}:
        return NotPatientRelated.value
    if kind == "patient" and set(row) == {"start", "end", "kind", "patient_id"}:
        try:
            return UUID(row["patient_id"])
        except (TypeError, ValueError, AttributeError) as exc:
            raise InvalidContributionRange("Saved provisional patient label is invalid") from exc
    raise InvalidContributionRange("Saved provisional range label is invalid")


def _read_provisional_ranges(value: object, text: str) -> tuple[AssignmentRange, ...]:
    if (not isinstance(value, dict) or set(value) != {"version", "ranges"}
            or value.get("version") != 1 or not isinstance(value.get("ranges"), list)):
        raise InvalidContributionRange("Saved provisional ranges are invalid")
    rows = []
    for item in value["ranges"]:
        if not isinstance(item, dict) or "start" not in item or "end" not in item:
            raise InvalidContributionRange("Saved provisional range is invalid")
        rows.append(AssignmentRange(item["start"], item["end"], _label_from_payload(item)))
    try:
        return validate_assignment_partition(text, rows)
    except (TypeError, ValueError) as exc:
        raise InvalidContributionRange("Saved provisional ranges do not match canonical text") from exc


def _encode_ranges(rows: Sequence[AssignmentRange]) -> dict[str, object]:
    encoded = []
    for row in rows:
        if row.label is None:
            label = {"kind": "needs_assignment"}
        elif row.label == NoPatientSelected.value:
            label = {"kind": "no_patient_selected"}
        elif row.label == NotPatientRelated.value:
            label = {"kind": "not_patient_related"}
        else:
            label = {"kind": "patient", "patient_id": str(row.label)}
        encoded.append({"start": row.start, "end": row.end, **label})
    return {"version": 1, "ranges": encoded}


def _project_ranges(
    rows: Sequence[AssignmentRange], projection: ContributionRangeProjection,
) -> tuple[AssignmentRange, ...]:
    output: list[AssignmentRange] = []
    live_cursor = 0
    for live_run in projection.surviving_text_runs:
        for row in rows:
            left = max(live_run.current_start, row.start)
            right = min(live_run.current_end, row.end)
            if left < right:
                start = live_cursor + left - live_run.current_start
                end = start + right - left
                output.append(AssignmentRange(start, end, row.label))
        live_cursor += live_run.current_end - live_run.current_start
    try:
        return validate_assignment_partition(
            "".join(run.text for run in projection.surviving_text_runs), output,
        )
    except (TypeError, ValueError) as exc:
        raise InvalidContributionRange("Projected assignments do not match surviving text") from exc


def erase_mdt_contribution(
    text: str,
    turns: object,
    provisional_ranges: object,
    assignment_ranges: Iterable[AssignmentRange],
    *,
    erased_ranges: Iterable[tuple[int, int]],
    selections: Iterable[tuple[int, int]],
    current_turn_spans: Sequence[tuple[int, int]] | None = None,
) -> ContributionErasureResult:
    """Erase current-text selections from version-1 result representations.

    Initial turn text must reconstruct ``text`` with the established single
    spaces. For successive calls, pass the preceding ``result.turn_spans`` as
    ``current_turn_spans``; they retain turn boundaries if an erasure removes
    a separator. Turn metadata is preserved only for wholly untouched turns.
    A partially erased turn is emitted as one or more text fragments
    with ``start_ms``/``end_ms`` cleared, since partial timing cannot be
    inferred. The flat canonical text and turn fragments are separate
    projections: a selected inter-turn separator is removed from canonical
    text while turn boundaries remain explicit in the turn list.
    """
    if not isinstance(text, str) or "\x00" in text:
        raise InvalidContributionRange("Canonical result text is invalid")
    try:
        prior_erased = tuple(erased_ranges)
        selected_current = tuple(selections)
    except TypeError as exc:
        raise InvalidContributionRange("Saved erased ranges are invalid") from exc
    try:
        projection = project_contribution_erasure(
            text, erased_ranges=prior_erased, selections=selected_current,
        )
    except InvalidContributionRange:
        raise
    except (TypeError, ValueError) as exc:
        raise InvalidContributionRange("Contribution selection is invalid") from exc

    explicit_turn_projection = current_turn_spans is not None
    if not isinstance(turns, list):
        raise InvalidContributionRange("Saved result turns are invalid")
    turn_spans: list[tuple[int, int, dict[str, object]]] = []
    allowed = {"text", "speaker_id", "start_ms", "end_ms", "assignment_status"}
    for turn in turns:
        if (not isinstance(turn, dict) or set(turn) != allowed
                or not isinstance(turn.get("text"), str) or not turn["text"]
                or (not explicit_turn_projection and not turn["text"].strip())
                or "\x00" in turn["text"]):
            raise InvalidContributionRange("Saved result turn is invalid")
        turn_spans.append((0, 0, turn))
    if current_turn_spans is None:
        if prior_erased:
            raise InvalidContributionRange("Successive erasure requires the preceding turn spans")
        if " ".join(turn["text"] for _start, _end, turn in turn_spans) != text:
            raise InvalidContributionRange("Saved result turns do not match canonical text")
        cursor = 0
        positioned = []
        for index, (_start, _end, turn) in enumerate(turn_spans):
            if index:
                cursor += 1
            start = cursor
            cursor += len(turn["text"])
            positioned.append((start, cursor, turn))
        turn_spans = positioned
    else:
        if (not isinstance(current_turn_spans, (tuple, list)) or len(current_turn_spans) != len(turns)
                or any(not isinstance(span, (tuple, list)) or len(span) != 2
                       or type(span[0]) is not int or type(span[1]) is not int
                       for span in current_turn_spans)):
            raise InvalidContributionRange("Saved turn spans are invalid")
        positioned = []
        prior_end = 0
        for turn, span in zip(turns, current_turn_spans, strict=True):
            start, end = span
            if (start < prior_end or end <= start or end > len(text)
                    or text[start:end] != turn["text"]
                    or any(char != " " for char in text[prior_end:start])):
                raise InvalidContributionRange("Saved turn spans do not match canonical text")
            positioned.append((start, end, turn))
            prior_end = end
        if any(char != " " for char in text[prior_end:]):
            raise InvalidContributionRange("Saved turn spans do not cover canonical text")
        turn_spans = positioned
    if ((text and not turns and not (explicit_turn_projection and text.isspace()))
            or (not text and turns)):
        raise InvalidContributionRange("Saved result turns do not match canonical text")
    if any(turn.get("assignment_status") not in {
        "needs_assignment", "no_patient_selected", "not_patient_related", "provisional", "assigned",
    } for turn in turns):
        raise InvalidContributionRange("Saved result turn assignment is invalid")
    for turn in turns:
        for key in ("start_ms", "end_ms"):
            value = turn[key]
            if value is not None and (type(value) is not int or value < 0):
                raise InvalidContributionRange("Saved result turn timing is invalid")
        if ((turn["start_ms"] is None) != (turn["end_ms"] is None)
                or (turn["start_ms"] is not None and turn["end_ms"] <= turn["start_ms"])):
            raise InvalidContributionRange("Saved result turn timing is invalid")
        if turn["speaker_id"] is not None and not isinstance(turn["speaker_id"], str):
            raise InvalidContributionRange("Saved result speaker attribution is invalid")

    provisional = _read_provisional_ranges(provisional_ranges, text)
    try:
        assignments = validate_assignment_partition(text, tuple(assignment_ranges))
    except (TypeError, ValueError) as exc:
        raise InvalidContributionRange("Saved assignments do not match canonical text") from exc

    fragments: list[dict[str, object]] = []
    fragment_spans: list[tuple[int, int]] = []
    for start, end, turn in turn_spans:
        overlaps = any(left < end and right > start for left, right in selected_current)
        for run in projection.surviving_text_runs:
            left, right = max(start, run.current_start), min(end, run.current_end)
            if left >= right:
                continue
            fragment = dict(turn)
            fragment["text"] = run.text[left - run.current_start:right - run.current_start]
            if overlaps:
                fragment["start_ms"] = fragment["end_ms"] = None
            fragments.append(fragment)
            live_start = sum(item.current_end - item.current_start
                             for item in projection.surviving_text_runs
                             if item.current_start < run.current_start)
            fragment_spans.append((live_start + left - run.current_start,
                                   live_start + right - run.current_start))

    surviving_text = "".join(run.text for run in projection.surviving_text_runs)
    projected_provisional = _project_ranges(provisional, projection)
    projected_assignments = _project_ranges(assignments, projection)
    safe_projection = PersistableErasureProjection(
        selected_original_ranges=projection.selected_original_ranges,
        erased_original_ranges=projection.erased_original_ranges,
        surviving_text_runs=projection.surviving_text_runs,
    )
    return ContributionErasureResult(
        text=surviving_text,
        turns=tuple(fragments),
        turn_spans=tuple(fragment_spans),
        provisional_ranges=_encode_ranges(projected_provisional),
        assignment_ranges=projected_assignments,
        projection=safe_projection,
    )
