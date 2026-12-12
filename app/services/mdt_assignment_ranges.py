"""Pure MDT timeline assignment and canonical character-range helpers.

These helpers do not persist or authorize changes. A later service must lock the
room/root, verify retention and source revision, then save their returned value.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, TypeAlias
from uuid import UUID


class AssignmentStatus(str, Enum):
    provisional = "provisional"
    no_patient = "no_patient"
    needs_assignment = "needs_assignment"


@dataclass(frozen=True)
class PatientSwitch:
    """A selected patient state at a meeting-timeline millisecond."""

    at_ms: int
    order: int
    patient_id: UUID | None


@dataclass(frozen=True)
class CaptureAssignment:
    status: AssignmentStatus
    patient_id: UUID | None = None
    reason: str | None = None


def resolve_capture_interval_assignment(
    start_ms: int,
    end_ms: int,
    *,
    initial_patient_id: UUID | None,
    initial_selection_known: bool,
    switches: Iterable[PatientSwitch],
    timing_verified: bool = True,
) -> CaptureAssignment:
    """Resolve one half-open ``[start_ms, end_ms)`` capture interval.

    Timestamps at the interval start have already taken effect; timestamps at
    its end have not. Any effective switch strictly inside the interval makes
    the whole turn needs-assignment, even for A→B→A or tied transitions.
    ``None`` in a known state means deliberate No patient selected; an unknown
    initial state is not treated as that deliberate choice.
    """
    needs = AssignmentStatus.needs_assignment
    if (type(start_ms) is not int or type(end_ms) is not int
            or start_ms < 0 or end_ms <= start_ms):
        return CaptureAssignment(needs, reason="invalid_interval")
    if not timing_verified:
        return CaptureAssignment(needs, reason="timing_unverified")
    if type(initial_selection_known) is not bool:
        return CaptureAssignment(needs, reason="invalid_initial_state")
    if initial_patient_id is not None and not isinstance(initial_patient_id, UUID):
        return CaptureAssignment(needs, reason="invalid_initial_state")

    events = list(switches)
    if any(
        not isinstance(event, PatientSwitch)
        or type(event.at_ms) is not int
        or type(event.order) is not int
        or event.at_ms < 0
        or (event.patient_id is not None and not isinstance(event.patient_id, UUID))
        for event in events
    ):
        return CaptureAssignment(needs, reason="invalid_switch")
    events.sort(key=lambda event: (event.at_ms, event.order))
    for previous, current in zip(events, events[1:]):
        if previous.at_ms == current.at_ms and previous.order == current.order:
            return CaptureAssignment(needs, reason="ambiguous_switch_order")

    known = initial_selection_known
    selected = initial_patient_id
    crosses_switch = False
    for event in events:
        if event.at_ms > start_ms:
            if event.at_ms >= end_ms:
                break
            if not known or event.patient_id != selected:
                crosses_switch = True
            known = True
            selected = event.patient_id
        elif event.at_ms == start_ms or event.at_ms < start_ms:
            known = True
            selected = event.patient_id

    if crosses_switch:
        return CaptureAssignment(needs, reason="crosses_switch")
    if not known:
        return CaptureAssignment(needs, reason="unknown_selection")
    if selected is None:
        return CaptureAssignment(AssignmentStatus.no_patient)
    return CaptureAssignment(AssignmentStatus.provisional, patient_id=selected)


class NotPatientRelated(str, Enum):
    value = "not_patient_related"


class NoPatientSelected(str, Enum):
    """A deliberate assignment to the room's No patient selected state."""

    value = "no_patient_selected"


AssignmentLabel: TypeAlias = UUID | None | str


@dataclass(frozen=True)
class AssignmentRange:
    """A canonical Python Unicode code-point interval, end-exclusive."""

    start: int
    end: int
    label: AssignmentLabel


class InvalidAssignmentPartition(ValueError):
    """The existing ranges are not a valid complete partition."""


class InvalidTextSelection(ValueError):
    """The selected text interval is empty or outside canonical text."""


class StaleAssignmentRevision(ValueError):
    """The selection was made against a different saved source revision."""


def _valid_label(label: object) -> bool:
    return label is None or isinstance(label, UUID) or label in (
        NotPatientRelated.value, NoPatientSelected.value,
    )


def validate_assignment_partition(text: str, ranges: Iterable[AssignmentRange]) -> tuple[AssignmentRange, ...]:
    """Require ordered, non-overlapping ranges covering every code point."""
    if not isinstance(text, str):
        raise InvalidAssignmentPartition("Canonical text must be a string")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise InvalidAssignmentPartition("Canonical text contains an invalid Unicode surrogate")
    rows = tuple(ranges)
    if not text:
        if rows:
            raise InvalidAssignmentPartition("Empty text cannot have assignment ranges")
        return rows
    cursor = 0
    for row in rows:
        if not isinstance(row, AssignmentRange) or not _valid_label(row.label):
            raise InvalidAssignmentPartition("Assignment range or label is invalid")
        if (type(row.start) is not int or type(row.end) is not int
                or row.start != cursor or row.end <= row.start or row.end > len(text)):
            raise InvalidAssignmentPartition("Assignment ranges must form a complete ordered partition")
        cursor = row.end
    if cursor != len(text):
        raise InvalidAssignmentPartition("Assignment ranges must cover all canonical text")
    return rows


def reassign_text_range(
    text: str,
    ranges: Iterable[AssignmentRange],
    *,
    start: int,
    end: int,
    new_label: AssignmentLabel,
    expected_revision: int,
    current_revision: int,
) -> tuple[AssignmentRange, ...]:
    """Replace labels on ``[start, end)`` and preserve every other character.

    Offsets are Python Unicode code-point indices into the exact canonical text.
    Adjacent equal labels coalesce. ``None`` means Needs assignment and
    ``NoPatientSelected.value`` records a deliberate live state;
    ``NotPatientRelated.value`` means a confirmed exclusion.
    """
    if (type(expected_revision) is not int or type(current_revision) is not int
            or expected_revision < 0 or current_revision < 0):
        raise StaleAssignmentRevision("Assignment revisions must be non-negative integers")
    if expected_revision != current_revision:
        raise StaleAssignmentRevision("The source revision changed")
    rows = validate_assignment_partition(text, ranges)
    if not _valid_label(new_label):
        raise InvalidTextSelection("The new assignment label is invalid")
    if (type(start) is not int or type(end) is not int
            or start < 0 or end <= start or end > len(text)):
        raise InvalidTextSelection("Selection must be a non-empty in-bounds code-point range")

    updated: list[AssignmentRange] = []
    for row in rows:
        cutpoints = sorted({row.start, row.end, *(point for point in (start, end) if row.start < point < row.end)})
        for left, right in zip(cutpoints, cutpoints[1:]):
            label = new_label if left >= start and right <= end else row.label
            if updated and updated[-1].end == left and updated[-1].label == label:
                prior = updated[-1]
                updated[-1] = AssignmentRange(prior.start, right, label)
            else:
                updated.append(AssignmentRange(left, right, label))
    return validate_assignment_partition(text, updated)
