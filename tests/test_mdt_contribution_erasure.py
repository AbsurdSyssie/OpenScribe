from uuid import UUID, uuid4

import pytest

from app.services.mdt_assignment_ranges import AssignmentRange, NotPatientRelated
from app.services.mdt_contribution_erasure import erase_mdt_contribution
from app.services.mdt_contribution_ranges import InvalidContributionRange


def _turn(text, *, start=0, end=10, speaker="speaker-a", status="needs_assignment"):
    return {"text": text, "speaker_id": speaker, "start_ms": start, "end_ms": end,
            "assignment_status": status}


def _provisional(text, labels):
    rows = []
    cursor = 0
    for value, label in labels:
        if value:
            item = {"start": cursor, "end": cursor + len(value)}
            if label is None:
                item["kind"] = "needs_assignment"
            elif label == "no_patient_selected":
                item["kind"] = "no_patient_selected"
            elif label == "not_patient_related":
                item["kind"] = "not_patient_related"
            else:
                item.update(kind="patient", patient_id=str(label))
            rows.append(item)
            cursor += len(value)
    assert cursor == len(text)
    return {"version": 1, "ranges": rows}


def _erase(text, turns, selection, *, labels=None, erased=()):
    labels = labels or [(text, None)]
    provisional = _provisional(text, labels)
    assignment = tuple(
        AssignmentRange(row["start"], row["end"],
                        None if row["kind"] == "needs_assignment" else
                        UUID(row["patient_id"]) if row["kind"] == "patient" else row["kind"])
        for row in provisional["ranges"]
    )
    return erase_mdt_contribution(
        text, turns, provisional, assignment,
        erased_ranges=erased, selections=selection,
    )


def test_unicode_partial_turn_erasure_clears_timing_and_preserves_other_turn():
    patient = uuid4()
    text = "A😀BC next"
    result = _erase(
        text, [_turn("A😀BC"), _turn("next", start=20, end=30, speaker="speaker-b")],
        [(1, 2)], labels=[("A😀BC", patient), (" ", None), ("next", "not_patient_related")],
    )
    assert result.text == "ABC next"
    assert result.projection.selected_original_ranges == ((1, 2),)
    assert [turn["text"] for turn in result.turns] == ["A", "BC", "next"]
    assert result.turns[0]["start_ms"] is result.turns[0]["end_ms"] is None
    assert result.turns[1]["start_ms"] is result.turns[1]["end_ms"] is None
    assert result.turns[2]["start_ms"] == 20 and result.turns[2]["speaker_id"] == "speaker-b"
    assert result.assignment_ranges == (
        AssignmentRange(0, 1, patient), AssignmentRange(1, 3, patient),
        AssignmentRange(3, 4, None), AssignmentRange(4, 8, NotPatientRelated.value),
    )


def test_cross_turn_selection_removes_separator_without_coalescing_turns():
    text = "one two"
    result = _erase(text, [_turn("one"), _turn("two", speaker="speaker-b")], [(2, 5)])
    assert result.text == "onwo"
    assert [row["text"] for row in result.turns] == ["on", "wo"]
    assert all(row["start_ms"] is None and row["end_ms"] is None for row in result.turns)
    assert result.projection.selected_original_ranges == ((2, 5),)


def test_different_patient_ranges_keep_labels_and_erasure_gaps_distinct():
    first, second = uuid4(), uuid4()
    text = "aa bb cc"
    result = _erase(
        text, [_turn("aa"), _turn("bb"), _turn("cc")], [(3, 5)],
        labels=[("aa", first), (" ", None), ("bb", second), (" ", None), ("cc", first)],
    )
    assert result.text == "aa  cc"
    assert result.projection.erased_original_ranges == ((3, 5),)
    assert result.assignment_ranges == (
        AssignmentRange(0, 2, first), AssignmentRange(2, 3, None),
        AssignmentRange(3, 4, None), AssignmentRange(4, 6, first),
    )
    # Repeating a later deletion consumes current coordinates while retaining
    # original-coordinate provenance from both operations.
    again = erase_mdt_contribution(
        result.text, list(result.turns), result.provisional_ranges,
        result.assignment_ranges, erased_ranges=result.projection.erased_original_ranges,
        selections=[(4, 6)], current_turn_spans=result.turn_spans,
    )
    assert again.text == "aa  "
    assert again.projection.selected_original_ranges == ((6, 8),)
    assert again.projection.erased_original_ranges == ((3, 5), (6, 8))


def test_adjacent_and_repeated_erasure_normalizes_original_offsets():
    initial = _erase("abcdef", [_turn("abcdef")], [(1, 2), (2, 3)])
    assert initial.text == "adef"
    again = erase_mdt_contribution(
        initial.text, list(initial.turns), initial.provisional_ranges,
        initial.assignment_ranges, erased_ranges=initial.projection.erased_original_ranges,
        selections=[(1, 2)], current_turn_spans=initial.turn_spans,
    )
    assert again.text == "aef"
    assert again.projection.selected_original_ranges == ((3, 4),)
    assert again.projection.erased_original_ranges == ((1, 4),)


def test_repeated_unicode_split_and_separator_erasure_uses_live_turn_spans():
    initial = _erase("A😀 B", [_turn("A😀"), _turn("B", start=20, end=30)], [(1, 3)])
    assert initial.text == "AB"
    assert [turn["text"] for turn in initial.turns] == ["A", "B"]
    assert initial.turn_spans == ((0, 1), (1, 2))
    again = erase_mdt_contribution(
        initial.text, list(initial.turns), initial.provisional_ranges,
        initial.assignment_ranges, erased_ranges=initial.projection.erased_original_ranges,
        selections=[(1, 2)], current_turn_spans=initial.turn_spans,
    )
    assert again.text == "A"
    assert again.projection.selected_original_ranges == ((3, 4),)
    assert again.projection.erased_original_ranges == ((1, 4),)


def test_repeated_erasure_accepts_whitespace_only_turn_and_separator_survivors():
    one_turn = _erase("a b", [_turn("a b")], [(0, 1), (2, 3)])
    assert one_turn.text == " " and [turn["text"] for turn in one_turn.turns] == [" "]
    removed_space = erase_mdt_contribution(
        one_turn.text, list(one_turn.turns), one_turn.provisional_ranges,
        one_turn.assignment_ranges, erased_ranges=one_turn.projection.erased_original_ranges,
        selections=[(0, 1)], current_turn_spans=one_turn.turn_spans,
    )
    assert removed_space.text == "" and removed_space.turns == ()

    two_turns = _erase("a b", [_turn("a"), _turn("b")], [(0, 1), (2, 3)])
    assert two_turns.text == " " and two_turns.turns == () and two_turns.turn_spans == ()
    removed_separator = erase_mdt_contribution(
        two_turns.text, list(two_turns.turns), two_turns.provisional_ranges,
        two_turns.assignment_ranges, erased_ranges=two_turns.projection.erased_original_ranges,
        selections=[(0, 1)], current_turn_spans=two_turns.turn_spans,
    )
    assert removed_separator.text == "" and removed_separator.turns == ()


def test_full_erasure_returns_empty_content_and_no_ranges():
    result = _erase("REMOVED", [_turn("REMOVED")], [(0, 7)])
    assert result.text == ""
    assert result.turns == ()
    assert result.provisional_ranges == {"version": 1, "ranges": []}
    assert result.assignment_ranges == ()
    assert result.projection.erased_original_ranges == ((0, 7),)
    assert "REMOVED" not in repr(result)


@pytest.mark.parametrize("bad", [
    None,
    [{"text": "x"}],
    [_turn("y")],
    [_turn("x", start=True)],
    [_turn("x", start=3, end=2)],
    [{**_turn("x"), "extra": True}],
])
def test_malformed_turn_payload_fails_closed(bad):
    with pytest.raises(InvalidContributionRange):
        erase_mdt_contribution(
            "x", bad, {"version": 1, "ranges": [{"start": 0, "end": 1, "kind": "needs_assignment"}]},
            [AssignmentRange(0, 1, None)], erased_ranges=[], selections=[(0, 1)],
        )


def test_misaligned_ranges_or_selection_fail_closed():
    with pytest.raises(InvalidContributionRange):
        erase_mdt_contribution("ab", [_turn("ab")], {"version": 1, "ranges": []},
                               [AssignmentRange(0, 2, None)], erased_ranges=[], selections=[(0, 1)])
    with pytest.raises(InvalidContributionRange):
        _erase("abc", [_turn("abc")], [(0, 4)])
