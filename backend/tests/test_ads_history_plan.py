"""Bound daily requests without losing or repeating an Amazon Ads reporting day."""
from datetime import date, timedelta

import pytest

from app.services.ads_history_plan import MAX_WINDOW_DAYS, earliest, gaps, windows


@pytest.mark.parametrize(("today", "start", "days"), [
    (date(2026, 12, 18), date(2024, 12, 18), 730),
    (date(2025, 3, 1), date(2023, 3, 1), 731),
    (date(2024, 2, 29), date(2022, 2, 28), 731),
])
def test_full_calendar_history(today, start, days):
    assert earliest(today) == start
    plan = windows(start, today - timedelta(days=1))
    assert MAX_WINDOW_DAYS == 120
    assert len(plan) == 7
    assert [(last - first).days + 1 for first, last in plan] == [120] * 6 + [days - 720]
    assert plan[0][0] == start
    assert plan[-1][1] == today - timedelta(days=1)
    assert all(left[1] + timedelta(days=1) == right[0] for left, right in zip(plan, plan[1:]))


def test_cross_year_and_custom_cap():
    assert windows(date(2023, 12, 30), date(2024, 1, 2), max_days=3) == [
        (date(2023, 12, 30), date(2024, 1, 1)),
        (date(2024, 1, 2), date(2024, 1, 2)),
    ]
    assert windows(date(2024, 1, 1), date(2024, 4, 29)) == [(date(2024, 1, 1), date(2024, 4, 29))]


def test_gaps_merge_touching_overlapping_and_duplicate_intervals():
    def day(n):
        return date(2026, 1, n)

    covered = [
        (day(17), day(25)), (day(5), day(7)), (day(8), day(10)),
        (day(1), day(3)), (day(6), day(9)), (day(6), day(9)),
        (day(15), day(15)), (day(23), day(27)),
    ]
    assert gaps(day(2), day(20), iter(covered), max_days=3) == [
        (day(4), day(4)), (day(11), day(13)), (day(14), day(14)), (day(16), day(16)),
    ]


def test_uncovered_edges_and_empty_ranges():
    first, middle, last = date(2024, 2, 28), date(2024, 2, 29), date(2024, 3, 1)
    assert gaps(first, last, [(date.min, first), (last, date.max)]) == [(middle, middle)]
    assert gaps(first, last, [(middle, middle)]) == [(first, first), (last, last)]
    assert gaps(first, last, [(date.min, date.max)]) == []
    assert gaps(first, last, [(date.min, date.min), (date.max, date.max)]) == [(first, last)]
    assert windows(last, first) == []
    assert windows(last, last, max_days=1) == [(last, last)]


@pytest.mark.parametrize("size", [-1, 0, 121, 3.5, True])
def test_invalid_request_size_is_rejected_even_without_work(size):
    day = date(2026, 1, 1)
    with pytest.raises(ValueError, match="max_days"):
        windows(day, day, max_days=size)
    with pytest.raises(ValueError, match="max_days"):
        gaps(day, day, [(day, day)], max_days=size)
