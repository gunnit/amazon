"""Pure timing and budget checks. No Ads provider, credentials or scheduler."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from app.services.ads_automation.live_window import Slot, due, window
from app.services.ads_automation.review import Window

ROME = "Europe/Rome"
HOUR = timedelta(hours=1)
FRIDAY = datetime(2026, 12, 17, 23, tzinfo=timezone.utc)  # 18 Dec, midnight in Rome
RULE = Window(weekdays=[4, 5], start_hour=0, end_hour=2, action="pause")
SLOT = Slot(start=FRIDAY, end=FRIDAY + 2 * HOUR, local_day=date(2026, 12, 18))


def decide(now=FRIDAY, **overrides):
    fields = dict(
        applied=False, spent=D(20), max_spend=D(30), max_bid=D(2), before="ENABLED", after="PAUSED",
    )
    return due(SLOT, now, **(fields | overrides))


def test_pick_one_occurrence_including_late_local_approval_and_persist_utc_bounds():
    late = (FRIDAY + timedelta(minutes=80)).astimezone(ZoneInfo(ROME))
    for now in (FRIDAY - 3 * HOUR, FRIDAY, late):
        slot = window(RULE, ROME, now)
        assert slot == SLOT and slot.start.tzinfo == timezone.utc
        assert Slot.model_validate(slot.model_dump(mode="json")) == slot
    saturday = window(RULE, ROME, SLOT.end)
    assert saturday.start == FRIDAY + 24 * HOUR
    assert decide(saturday.start) == "expired"  # the Friday approval never rolls


def test_overnight_late_approval_uses_previous_local_day_and_whole_interval():
    rule = Window(weekdays=[3], start_hour=23, end_hour=2, action="resume")
    slot = window(rule, ROME, FRIDAY + timedelta(minutes=45))
    assert slot.local_day == date(2026, 12, 17)
    assert (slot.start, slot.end) == (FRIDAY - HOUR, FRIDAY + 2 * HOUR)


def test_both_folds_form_one_slot_and_do_not_restart_the_countdown():
    repeated = Window(weekdays=[6], start_hour=2, end_hour=3, action="pause")
    first = datetime(2026, 10, 25, tzinfo=timezone.utc)
    expected = Slot(start=first, end=first + 2 * HOUR, local_day=first.date())
    for offset in (-1, 0, 1):
        assert window(repeated, ROME, first + offset * HOUR) == expected


def test_skipped_hour_is_never_fabricated_and_end_stays_inside_horizon():
    missing = Window(weekdays=[6], start_hour=2, end_hour=3, action="pause")
    before = datetime(2026, 3, 28, 12, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        window(missing, ROME, before)
    shortened = Window(weekdays=[6], start_hour=1, end_hour=3, action="pause")
    slot = window(shortened, ROME, before)
    assert slot.end - slot.start == HOUR
    # A weekly slot can end one actual hour too late when the clocks move back.
    sunday = datetime(2026, 10, 18, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        window(missing, ROME, sunday)


def test_naive_clocks_unknown_and_unaligned_zones_and_corrupt_slots_fail_closed():
    naive = FRIDAY.replace(tzinfo=None)
    with pytest.raises(ValueError):
        window(RULE, ROME, naive)
    with pytest.raises(ValueError):
        decide(naive)
    for zone in ("Moon/Unknown", "Asia/Kolkata"):
        with pytest.raises(ValueError):
            window(RULE, zone, FRIDAY)
    for invalid in (
        {"start": naive}, {"start": SLOT.end}, {"end": FRIDAY + 25 * HOUR},
        {"start": FRIDAY + timedelta(minutes=1)}, {"local_day": date(2027, 1, 1)},
    ):
        with pytest.raises(ValueError):
            Slot(**(SLOT.model_dump() | invalid))


def test_late_application_cutoff_and_cancellation_before_apply():
    assert decide(FRIDAY - timedelta(seconds=1)) == "wait"
    assert decide(FRIDAY - HOUR, applied=True) == "blocked"
    assert decide(FRIDAY - HOUR, undo=True) == "expired"
    assert decide(FRIDAY, undo=True) == "expired"
    assert decide(SLOT.end - timedelta(minutes=5)) == "apply"
    assert decide(SLOT.end - timedelta(minutes=4, seconds=59)) == "expired"
    assert decide(SLOT.end) == "expired"


@pytest.mark.parametrize(("before", "after"), [
    ("PAUSED", "ENABLED"), ("ENABLED", "PAUSED"), ("1.00", "1.15"), ("1.00", "0.85"),
])
def test_exactly_one_application_then_hold_until_undo_or_expiry(before, after):
    values = {"before": before, "after": after}
    assert decide(**values) == "apply"
    assert decide(applied=True, **values) == "wait"
    assert decide(applied=True, undo=True, **values) == "restore"
    assert decide(SLOT.end, applied=True, **values) == "restore"
    assert decide(SLOT.end + HOUR, applied=True, **values) == "restore"


@pytest.mark.parametrize(("before", "after", "room"), [
    ("PAUSED", "ENABLED", D("2.00")), ("1.00", "1.10", D("1.10")),
])
def test_budget_must_cover_both_values_and_exhaustion_can_only_reduce_exposure(before, after, room):
    exact = D(30) - room
    for old, new in ((before, after), (after, before)):
        assert decide(before=old, after=new, spent=exact) == "apply"
        assert decide(before=old, after=new, spent=exact + D("0.000001")) == "blocked"
    for spent in (exact + D("0.01"), D(30), D(31)):
        assert decide(applied=True, before=before, after=after, spent=spent) == "restore"
        assert decide(applied=True, before=after, after=before, spent=spent) == "wait"
        assert decide(applied=True, before=after, after=before, spent=spent, undo=True) == "blocked"
        assert decide(SLOT.end, applied=True, before=after, after=before, spent=spent) == "blocked"


@pytest.mark.parametrize("changes", [
    {"spent": None}, {"spent": D("-1")}, {"spent": D("NaN")}, {"max_spend": D("Infinity")},
    {"max_bid": D("1.005")}, {"max_bid": D("101")}, {"applied": "false"},
    {"before": "PAUSED"}, {"after": "ARCHIVED"}, {"before": "1.10"},
    {"before": "1", "after": "1.16"}, {"before": "1.00", "after": "0.84"},
    {"before": "2.01", "after": "1.98"}, {"before": "2.00", "after": "2.01"},
    {"before": "NaN", "after": "1.00"}, {"before": "1.001", "after": "1.10"},
])
def test_malformed_spend_state_and_bids_cannot_start(changes):
    assert decide(**changes) == "blocked"
