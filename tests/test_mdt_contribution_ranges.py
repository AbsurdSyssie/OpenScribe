from app.services.mdt_contribution_ranges import (
    InvalidContributionRange,
    project_contribution_erasure,
    ranges_intersect_original_interval,
)


def _runs(rows):
    return [(row.original_start, row.original_end, row.text) for row in rows]


def test_prefix_middle_suffix_and_adjacent_erasure_keep_surviving_runs_separate():
    prefix = project_contribution_erasure("cdef", erased_ranges=[(0, 2)], selections=[(0, 1)])
    assert prefix.selected_original_ranges == ((2, 3),)
    assert prefix.erased_original_ranges == ((0, 3),)
    assert _runs(prefix.surviving_text_runs) == [(3, 6, "def")]

    middle = project_contribution_erasure("abef", erased_ranges=[(2, 4)], selections=[(1, 3)])
    assert middle.selected_original_ranges == ((1, 2), (4, 5))
    assert middle.erased_original_ranges == ((1, 5),)
    assert _runs(middle.surviving_text_runs) == [(0, 1, "a"), (5, 6, "f")]

    suffix = project_contribution_erasure("abcd", erased_ranges=[(4, 6)], selections=[(3, 4)])
    assert suffix.erased_original_ranges == ((3, 6),)
    assert _runs(suffix.surviving_text_runs) == [(0, 3, "abc")]

    adjacent = project_contribution_erasure("abcdef", erased_ranges=[], selections=[(1, 2), (2, 3)])
    assert adjacent.selected_original_ranges == ((1, 3),)
    assert _runs(adjacent.surviving_text_runs) == [(0, 1, "a"), (3, 6, "def")]


def test_unicode_offsets_are_python_code_points_and_prior_erasure_is_not_reapplied():
    first = project_contribution_erasure("A😀BC", erased_ranges=[], selections=[(1, 2)])
    assert first.selected_original_ranges == ((1, 2),)
    assert _runs(first.surviving_text_runs) == [(0, 1, "A"), (2, 4, "BC")]

    repeated = project_contribution_erasure(
        "abef", erased_ranges=[(2, 4)], selections=[(0, 1)],
    )
    assert repeated.selected_original_ranges == ((0, 1),)
    assert repeated.erased_original_ranges == ((0, 1), (2, 4))
    assert _runs(repeated.current_original_runs) == [(0, 2, "ab"), (4, 6, "ef")]
    assert _runs(repeated.surviving_text_runs) == [(1, 2, "b"), (4, 6, "ef")]


def test_full_deletion_empty_selection_and_original_range_intersections():
    full = project_contribution_erasure("abc", erased_ranges=[], selections=[(0, 3)])
    assert full.selected_original_ranges == ((0, 3),)
    assert full.erased_original_ranges == ((0, 3),)
    assert full.surviving_text_runs == ()

    unchanged = project_contribution_erasure("abef", erased_ranges=[(2, 4)], selections=[])
    assert unchanged.selected_original_ranges == ()
    assert unchanged.erased_original_ranges == ((2, 4),)
    assert _runs(unchanged.surviving_text_runs) == [(0, 2, "ab"), (4, 6, "ef")]

    assert ranges_intersect_original_interval(1, 2, [(2, 4)]) is False
    assert ranges_intersect_original_interval(1, 3, [(2, 4)]) is True
    assert ranges_intersect_original_interval(4, 5, [(2, 4)]) is False


def test_invalid_unicode_or_ranges_fail_closed():
    for text, erased, selected in (
        ("A\ud800B", [], [(0, 1)]),
        ("abc", [], [(0, 0)]),
        ("abc", [], [(0, 4)]),
        ("abc", [(2, 4), (6, 8)], []),
        ("abc", [(True, 2)], []),
    ):
        try:
            project_contribution_erasure(text, erased_ranges=erased, selections=selected)
        except InvalidContributionRange:
            pass
        else:
            raise AssertionError("invalid contribution coordinates were accepted")
