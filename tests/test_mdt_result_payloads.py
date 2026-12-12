import pytest

from app.services.mdt_assignment_ranges import AssignmentRange
from app.services.mdt_contribution_erasure import erase_mdt_contribution
from app.services.mdt_result_payloads import (
    InvalidMdtResultPayload, decode_result_payload, encode_erased_result,
)


def _turn(text):
    return {"text": text, "speaker_id": "speaker-1", "start_ms": 10, "end_ms": 20,
            "assignment_status": "needs_assignment"}


def _ranges(text):
    return {"version": 1, "ranges": [{
        "start": 0, "end": len(text), "kind": "needs_assignment",
    }]} if text else {"version": 1, "ranges": []}


def _erase(text, turns, selections):
    return erase_mdt_contribution(
        text, turns, _ranges(text),
        (AssignmentRange(0, len(text), None),) if text else (),
        erased_ranges=(), selections=selections,
    )


def test_v1_turn_boundaries_keep_legacy_single_space_semantics_and_reject_erasures():
    payload = {"version": 1, "turns": [_turn("one"), _turn("two")],
               "provisional_ranges": _ranges("one two")}
    decoded = decode_result_payload("one two", payload, ())
    assert decoded.version == 1
    assert decoded.turn_spans == ((0, 3), (4, 7))
    assert decoded.original_length == 7 and decoded.erased_ranges == ()
    with pytest.raises(InvalidMdtResultPayload):
        decode_result_payload("one two", payload, ((4, 7),))


def test_v2_explicit_spans_keep_adjacent_turns_after_separator_erasure():
    projection = _erase("ab cd", [_turn("ab"), _turn("cd")], [(2, 3)])
    payload = encode_erased_result(projection, original_length=5)
    assert payload["turn_spans"] == [[0, 2], [2, 4]]
    assert payload["turns"][0]["text"] == "ab"
    assert payload["turns"][1]["text"] == "cd"
    decoded = decode_result_payload(
        projection.text, payload, projection.projection.erased_original_ranges,
    )
    assert decoded.turn_spans == ((0, 2), (2, 4))
    assert decoded.original_length == 5
    assert decoded.erased_ranges == ((2, 3),)


@pytest.mark.parametrize("change", [
    lambda payload: payload.update(original_length=4),
    lambda payload: payload.update(turn_spans=[[0, 1], [2, 4]]),
    lambda payload: payload.update(extra="not permitted"),
    lambda payload: payload.update(provisional_ranges={"version": 1, "ranges": []}),
])
def test_v2_payload_rejects_inconsistent_length_spans_keys_and_partition(change):
    projection = _erase("ab cd", [_turn("ab"), _turn("cd")], [(2, 3)])
    payload = encode_erased_result(projection, original_length=5)
    change(payload)
    with pytest.raises(InvalidMdtResultPayload):
        decode_result_payload(
            projection.text, payload, projection.projection.erased_original_ranges,
        )


def test_v2_unions_overlapping_durable_ranges_before_checking_original_length():
    projection = _erase("abcdef", [_turn("abcdef")], [(1, 4)])
    payload = encode_erased_result(projection, original_length=6)
    decoded = decode_result_payload(projection.text, payload, ((1, 3), (2, 4)))
    assert decoded.original_length == 6
    assert decoded.erased_ranges == ((1, 4),)
    with pytest.raises(InvalidMdtResultPayload):
        decode_result_payload(projection.text, payload, ((1, 3),))


def test_v2_partial_unicode_turn_keeps_exact_canonical_text_and_fragment_spans():
    projection = _erase("a😀bc", [_turn("a😀bc")], [(1, 2)])
    payload = encode_erased_result(projection, original_length=4)
    decoded = decode_result_payload(projection.text, payload, ((1, 2),))
    assert projection.text == "abc"
    assert decoded.turn_spans == ((0, 1), (1, 3))
    assert [turn["text"] for turn in decoded.turns] == ["a", "bc"]


@pytest.mark.parametrize("speaker", ["speaker\u200d1", "speaker\u00a01"])
def test_erasure_keeps_speaker_labels_accepted_by_the_publication_contract(speaker):
    turns = [_turn("ab"), _turn("cd")]
    turns[1]["speaker_id"] = speaker
    projection = _erase("ab cd", turns, [(0, 1)])
    payload = encode_erased_result(projection, original_length=5)
    decoded = decode_result_payload(projection.text, payload, ((0, 1),))
    assert decoded.turns[-1]["speaker_id"] == speaker
