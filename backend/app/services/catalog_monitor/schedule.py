"""UTC catch-up times shared by the in-process scheduler and Celery."""


def recovery_slots(hour: int, minute: int) -> list[tuple[int, int]]:
    # Two independent cron slots survive an API restart. Never roll a late
    # retry into tomorrow's snapshot day or run before the primary scan.
    start = hour * 60 + minute
    return [divmod(start + delay, 60) for delay in (50, 160) if start + delay < 24 * 60]
