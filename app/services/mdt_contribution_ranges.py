"""Pure Unicode mapping for immutable MDT contribution erasure coordinates.

Erasure intervals use offsets into the original canonical result. The current
text is the concatenation of characters not covered by earlier erasures. This
module maps current selections back to original offsets without reconstructing
removed content or joining text across erased gaps.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

MAX_CANONICAL_CODEPOINTS = 8_388_608
Interval = tuple[int, int]


class InvalidContributionRange(ValueError):
    """A canonical string or half-open erasure/selection interval is invalid."""


@dataclass(frozen=True, slots=True)
class MappedTextRun:
    """One contiguous surviving text run and both coordinate projections."""

    original_start: int
    original_end: int
    current_start: int
    current_end: int
    text: str


@dataclass(frozen=True, slots=True)
class ContributionRangeProjection:
    """Result of mapping selections and applying them to prior erasures."""

    selected_original_ranges: tuple[Interval, ...]
    erased_original_ranges: tuple[Interval, ...]
    current_original_runs: tuple[MappedTextRun, ...]
    surviving_text_runs: tuple[MappedTextRun, ...]


def _validate_text(text: str) -> None:
    if not isinstance(text, str) or len(text) > MAX_CANONICAL_CODEPOINTS:
        raise InvalidContributionRange("Canonical text is invalid or too large")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise InvalidContributionRange("Canonical text contains an invalid Unicode surrogate")


def _normalize_intervals(values: Iterable[Interval], *, max_end: int | None = None) -> tuple[Interval, ...]:
    intervals: list[Interval] = []
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise InvalidContributionRange("Intervals must be iterable") from exc
    for value in iterator:
        if (not isinstance(value, (tuple, list)) or len(value) != 2
                or type(value[0]) is not int or type(value[1]) is not int):
            raise InvalidContributionRange("Each interval must contain two integer offsets")
        start, end = value
        if start < 0 or end <= start or (max_end is not None and end > max_end):
            raise InvalidContributionRange("Interval is empty or outside its coordinate space")
        intervals.append((start, end))
    intervals.sort()
    normalized: list[Interval] = []
    for start, end in intervals:
        if normalized and start <= normalized[-1][1]:
            prior_start, prior_end = normalized[-1]
            normalized[-1] = (prior_start, max(prior_end, end))
        else:
            normalized.append((start, end))
    return tuple(normalized)


def ranges_intersect_original_interval(
    start: int, end: int, erased_ranges: Iterable[Interval],
) -> bool:
    """Return whether an original half-open provenance span was erased."""
    if type(start) is not int or type(end) is not int or start < 0 or end <= start:
        raise InvalidContributionRange("Provenance interval is invalid")
    intervals = _normalize_intervals(erased_ranges)
    return any(left < end and right > start for left, right in intervals)


def project_contribution_erasure(
    current_text: str,
    *,
    erased_ranges: Iterable[Interval],
    selections: Iterable[Interval],
) -> ContributionRangeProjection:
    """Map current-text selections to immutable original offsets.

    Earlier erasures are original-coordinate intervals. `current_text` is the
    remaining text with those intervals removed and concatenated. Selections
    use current Python code-point offsets. When one selection crosses a prior
    erased gap it maps to multiple original ranges. Returned surviving runs
    remain split at all erased gaps so callers cannot accidentally turn
    separated speech into a single clinical phrase.
    """
    _validate_text(current_text)
    old_erased = _normalize_intervals(erased_ranges)
    old_erased_length = sum(end - start for start, end in old_erased)
    original_length = len(current_text) + old_erased_length
    if original_length > MAX_CANONICAL_CODEPOINTS:
        raise InvalidContributionRange("Original canonical text is too large")
    if any(end > original_length for _, end in old_erased):
        raise InvalidContributionRange("Erasure interval exceeds original text")

    selected_current = _normalize_intervals(selections, max_end=len(current_text))
    original_runs: list[MappedTextRun] = []
    original_cursor = 0
    current_cursor = 0
    for erased_start, erased_end in old_erased:
        visible_length = erased_start - original_cursor
        if visible_length:
            current_end = current_cursor + visible_length
            original_runs.append(MappedTextRun(
                original_cursor, erased_start, current_cursor, current_end,
                current_text[current_cursor:current_end],
            ))
            current_cursor = current_end
        original_cursor = erased_end
    if original_cursor < original_length:
        current_end = current_cursor + (original_length - original_cursor)
        original_runs.append(MappedTextRun(
            original_cursor, original_length, current_cursor, current_end,
            current_text[current_cursor:current_end],
        ))
        current_cursor = current_end
    if current_cursor != len(current_text):
        raise InvalidContributionRange("Current text and original erasure map do not align")

    selected_original: list[Interval] = []
    for selection_start, selection_end in selected_current:
        for run in original_runs:
            left = max(selection_start, run.current_start)
            right = min(selection_end, run.current_end)
            if left < right:
                original_left = run.original_start + (left - run.current_start)
                original_right = original_left + (right - left)
                selected_original.append((original_left, original_right))
    selected_original_ranges = _normalize_intervals(selected_original)
    all_erased = _normalize_intervals((*old_erased, *selected_original_ranges))

    surviving_runs: list[MappedTextRun] = []
    for run in original_runs:
        cursor = run.current_start
        for selection_start, selection_end in selected_current:
            if selection_end <= cursor or selection_start >= run.current_end:
                continue
            left = max(selection_start, cursor)
            right = min(selection_end, run.current_end)
            if cursor < left:
                original_left = run.original_start + (cursor - run.current_start)
                original_right = original_left + (left - cursor)
                surviving_runs.append(MappedTextRun(
                    original_left, original_right, cursor, left,
                    current_text[cursor:left],
                ))
            cursor = max(cursor, right)
        if cursor < run.current_end:
            original_left = run.original_start + (cursor - run.current_start)
            original_right = run.original_end
            surviving_runs.append(MappedTextRun(
                original_left, original_right, cursor, run.current_end,
                current_text[cursor:run.current_end],
            ))

    return ContributionRangeProjection(
        selected_original_ranges=selected_original_ranges,
        erased_original_ranges=all_erased,
        current_original_runs=tuple(original_runs),
        surviving_text_runs=tuple(surviving_runs),
    )
