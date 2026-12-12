from uuid import uuid4

import pytest

from app.services.mdt_contribution_ranges import InvalidContributionRange
from app.services.mdt_contribution_provenance import (
    _affected_snapshot_ids_from_segments,
    build_result_coordinate_projection,
    live_to_original,
    original_to_live,
)


def test_original_live_projection_keeps_ranges_disjoint_across_removed_gaps():
    result_id, source_id = uuid4(), uuid4()
    projection = build_result_coordinate_projection(
        result_id=result_id, source_id=source_id,
        erased_ranges=[(2, 4)], live_run_lengths=[2, 2],
    )
    assert projection.original_length == 6
    assert original_to_live(projection, 1, 5) == ((1, 2), (2, 3))
    assert original_to_live(projection, 2, 4) == ()
    assert live_to_original(projection, 1, 3) == ((1, 2), (4, 5))
    assert live_to_original(projection, 0, 4) == ((0, 2), (4, 6))


def test_erasure_rows_and_sanitized_lengths_must_form_exact_original_partition():
    projection = build_result_coordinate_projection(
        result_id=uuid4(), source_id=uuid4(), erased_ranges=[(2, 4), (3, 5)],
        live_run_lengths=[2, 1],
    )
    assert projection.erased_ranges == ((2, 5),)
    assert [(r.original_start, r.original_end, r.live_start, r.live_end) for r in projection.runs] == [
        (0, 2, 0, 2), (5, 6, 2, 3),
    ]
    with pytest.raises(InvalidContributionRange):
        build_result_coordinate_projection(
            result_id=uuid4(), source_id=uuid4(), erased_ranges=[(2, 4)],
            live_run_lengths=[1, 2],
        )


def test_snapshot_impact_projection_uses_half_open_spans_and_preserves_query_order():
    source_id, other_source_id = uuid4(), uuid4()
    first, second, boundary_only = uuid4(), uuid4(), uuid4()
    segments = [
        (first, source_id, 0, 3),
        (second, source_id, 2, 4),
        (boundary_only, source_id, 4, 7),
    ]
    affected = _affected_snapshot_ids_from_segments(
        segments, expected_source_id=source_id, erased_ranges=[(1, 2)],
    )
    assert affected == (first,)

    with pytest.raises(InvalidContributionRange):
        _affected_snapshot_ids_from_segments(
            [(first, other_source_id, 0, 3)], expected_source_id=source_id,
            erased_ranges=[(1, 2)],
        )
