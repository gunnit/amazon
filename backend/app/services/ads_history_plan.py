"""Plan inclusive daily Amazon Ads Reporting v1 intervals."""
from collections.abc import Iterable
from datetime import date

MAX_WINDOW_DAYS = 120


def earliest(today: date) -> date:
    """Return the start of the 24-calendar-month retention period."""
    if today.month == 2 and today.day == 29:
        return today.replace(year=today.year - 2, day=28)
    return today.replace(year=today.year - 2)


def windows(start: date, end: date, max_days: int = MAX_WINDOW_DAYS) -> list[tuple[date, date]]:
    """Split an inclusive interval into requests in chronological order."""
    return gaps(start, end, (), max_days)


def gaps(
    start: date,
    end: date,
    covered: Iterable[tuple[date, date]],
    max_days: int = MAX_WINDOW_DAYS,
) -> list[tuple[date, date]]:
    """Return bounded windows outside the union of completed and pending intervals."""
    if type(max_days) is not int or not 1 <= max_days <= MAX_WINDOW_DAYS:
        raise ValueError(f"max_days must be an integer from 1 to {MAX_WINDOW_DAYS}")

    result = []
    cursor, stop = start.toordinal(), end.toordinal() + 1

    def append_until(limit: int) -> None:
        for day in range(cursor, limit, max_days):
            result.append((date.fromordinal(day), date.fromordinal(min(day + max_days, limit) - 1)))

    for first, last in sorted(covered):
        if first > end:
            break
        if last.toordinal() < cursor or last < first:
            continue
        append_until(first.toordinal())
        cursor = last.toordinal() + 1
    append_until(stop)
    return result
