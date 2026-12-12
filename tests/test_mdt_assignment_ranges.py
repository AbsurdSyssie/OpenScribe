from __future__ import annotations

from uuid import uuid4

import pytest

from app.services.mdt_assignment_ranges import (
    AssignmentRange,
    AssignmentStatus,
    InvalidAssignmentPartition,
    InvalidTextSelection,
    NotPatientRelated,
    PatientSwitch,
    StaleAssignmentRevision,
    reassign_text_range,
    resolve_capture_interval_assignment,
    validate_assignment_partition,
)


def test_capture_intervals_follow_a_to_b_to_a_and_cross_switches_fail_closed():
    patient_a, patient_b = uuid4(), uuid4()
    switches = [PatientSwitch(100, 1, patient_b), PatientSwitch(200, 1, patient_a)]

    before = resolve_capture_interval_assignment(
        20, 100, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    middle = resolve_capture_interval_assignment(
        100, 200, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    after = resolve_capture_interval_assignment(
        200, 250, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    crossing = resolve_capture_interval_assignment(
        90, 110, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    wide_crossing = resolve_capture_interval_assignment(
        90, 210, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )

    assert (before.status, before.patient_id) == (AssignmentStatus.provisional, patient_a)
    assert (middle.status, middle.patient_id) == (AssignmentStatus.provisional, patient_b)
    assert (after.status, after.patient_id) == (AssignmentStatus.provisional, patient_a)
    assert crossing.reason == "crosses_switch"
    assert wide_crossing.reason == "crosses_switch"


def test_capture_interval_boundary_switches_and_ordered_ties_are_deterministic():
    patient_a, patient_b, patient_c = uuid4(), uuid4(), uuid4()
    switches = [
        PatientSwitch(50, 1, patient_b),
        PatientSwitch(50, 2, patient_c),
        PatientSwitch(100, 1, patient_a),
    ]
    before = resolve_capture_interval_assignment(
        40, 50, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    after = resolve_capture_interval_assignment(
        50, 75, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    crossing = resolve_capture_interval_assignment(
        49, 51, initial_patient_id=patient_a, initial_selection_known=True, switches=switches,
    )
    ambiguous_tie = resolve_capture_interval_assignment(
        40, 60, initial_patient_id=patient_a, initial_selection_known=True,
        switches=[PatientSwitch(50, 1, patient_b), PatientSwitch(50, 1, patient_c)],
    )

    assert before.patient_id == patient_a
    assert after.patient_id == patient_c
    assert crossing.reason == "crosses_switch"
    assert ambiguous_tie.reason == "ambiguous_switch_order"


def test_no_patient_state_is_distinct_from_unknown_and_unverified_timing():
    patient_a = uuid4()
    deliberate_none = resolve_capture_interval_assignment(
        10, 20, initial_patient_id=None, initial_selection_known=True, switches=[],
    )
    unknown = resolve_capture_interval_assignment(
        10, 20, initial_patient_id=None, initial_selection_known=False, switches=[],
    )
    selected_none = resolve_capture_interval_assignment(
        60, 90, initial_patient_id=patient_a, initial_selection_known=True,
        switches=[PatientSwitch(50, 1, None)],
    )
    crosses_no_patient = resolve_capture_interval_assignment(
        40, 60, initial_patient_id=patient_a, initial_selection_known=True,
        switches=[PatientSwitch(50, 1, None)],
    )
    unverified = resolve_capture_interval_assignment(
        10, 20, initial_patient_id=patient_a, initial_selection_known=True,
        switches=[], timing_verified=False,
    )

    assert deliberate_none.status == AssignmentStatus.no_patient
    assert selected_none.status == AssignmentStatus.no_patient
    assert unknown.reason == "unknown_selection"
    assert crosses_no_patient.reason == "crosses_switch"
    assert unverified.reason == "timing_unverified"


def test_invalid_capture_intervals_and_switch_events_fail_closed():
    patient = uuid4()
    invalid_interval = resolve_capture_interval_assignment(
        20, 20, initial_patient_id=patient, initial_selection_known=True, switches=[],
    )
    invalid_event = resolve_capture_interval_assignment(
        10, 20, initial_patient_id=patient, initial_selection_known=True,
        switches=[PatientSwitch(-1, 1, None)],
    )

    assert invalid_interval.reason == "invalid_interval"
    assert invalid_event.reason == "invalid_switch"


def test_assignment_partition_must_be_complete_ordered_and_nonoverlapping():
    patient_a, patient_b = uuid4(), uuid4()
    valid = [AssignmentRange(0, 2, patient_a), AssignmentRange(2, 4, patient_b)]
    assert validate_assignment_partition("abcd", valid) == tuple(valid)
    for invalid in (
        [AssignmentRange(0, 1, patient_a), AssignmentRange(2, 4, patient_b)],
        [AssignmentRange(0, 3, patient_a), AssignmentRange(2, 4, patient_b)],
        [AssignmentRange(1, 4, patient_a)],
    ):
        with pytest.raises(InvalidAssignmentPartition):
            validate_assignment_partition("abcd", invalid)
    assert validate_assignment_partition("", []) == ()
    with pytest.raises(InvalidAssignmentPartition):
        validate_assignment_partition("", [AssignmentRange(0, 1, patient_a)])


def test_reassignment_changes_only_selected_characters_and_coalesces_equal_neighbors():
    patient_a, patient_b = uuid4(), uuid4()
    text = "abcdefgh"
    ranges = [AssignmentRange(0, 3, patient_a), AssignmentRange(3, 6, None), AssignmentRange(6, 8, patient_a)]
    updated = reassign_text_range(
        text, ranges, start=2, end=7, new_label=patient_b, expected_revision=4, current_revision=4,
    )

    assert updated == (
        AssignmentRange(0, 2, patient_a),
        AssignmentRange(2, 7, patient_b),
        AssignmentRange(7, 8, patient_a),
    )
    assert "".join(text[row.start:row.end] for row in updated) == text


def test_exclusion_and_undo_are_labels_on_the_same_canonical_partition():
    patient = uuid4()
    text = "A😀B"
    ranges = [AssignmentRange(0, len(text), patient)]
    excluded = reassign_text_range(
        text, ranges, start=1, end=2, new_label=NotPatientRelated.value,
        expected_revision=7, current_revision=7,
    )
    restored = reassign_text_range(
        text, excluded, start=1, end=2, new_label=patient,
        expected_revision=8, current_revision=8,
    )

    assert excluded == (AssignmentRange(0, 1, patient), AssignmentRange(1, 2, NotPatientRelated.value), AssignmentRange(2, 3, patient))
    assert restored == (AssignmentRange(0, 3, patient),)


def test_stale_revisions_invalid_offsets_and_surrogate_text_are_rejected():
    patient = uuid4()
    text = "A😀B"
    ranges = [AssignmentRange(0, len(text), patient)]
    with pytest.raises(StaleAssignmentRevision):
        reassign_text_range(text, ranges, start=0, end=1, new_label=None, expected_revision=1, current_revision=2)
    for start, end in ((-1, 1), (1, 1), (0, 4)):
        with pytest.raises(InvalidTextSelection):
            reassign_text_range(text, ranges, start=start, end=end, new_label=None,
                                expected_revision=2, current_revision=2)
    with pytest.raises(InvalidAssignmentPartition):
        validate_assignment_partition("\ud83d\ude00", [AssignmentRange(0, 2, patient)])
