"""Pure dayparting contracts. All data is generated locally."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from pydantic import ValidationError

from app.services.ads_automation.daypart import (
    Hour, Marker, Rule, hourly, occurrence_day, planned_value, transition,
)

ROME = "Europe/Rome"
HOUR = timedelta(hours=1)
FRIDAY = datetime(2026, 12, 17, 23, tzinfo=timezone.utc)  # midnight, Friday in Rome
PAUSE = Rule(weekdays=[4], start_hour=0, end_hour=2, action="pause")
BID = Rule(weekdays=[4], start_hour=0, end_hour=2, action="bid", percent=-10)
RESUME = Rule(weekdays=[4], start_hour=0, end_hour=2, action="resume")


def tick(rule=PAUSE, now=FRIDAY, **overrides):
    baseline = {"resume": "PAUSED", "pause": "ENABLED", "bid": "1.00"}[rule.action]
    fields = dict(
        current=baseline, baseline=baseline, marker=None, ready=True, fresh=True,
        max_bid=D("2"), max_daily_spend=D("25"), spent=D("3"),
    )
    return transition(rule, ROME, now, **(fields | overrides))


def week(end=FRIDAY):
    return [
        Hour(start=end - HOUR * n, source="fixture", complete=True, clicks=1, spend="1.25", sales=5)
        for n in range(1, 169)
    ]


@pytest.mark.parametrize("invalid", [
    {"weekdays": []}, {"weekdays": [4, 4]}, {"weekdays": [7]}, {"weekdays": [True]},
    {"start_hour": -1}, {"end_hour": 24}, {"end_hour": 0}, {"start_hour": 1.5},
    {"action": "archive"}, {"action": "bid"}, {"action": "bid", "percent": 16},
    {"action": "bid", "percent": -16}, {"percent": 1}, {"unchecked": True},
])
def test_invalid_rules(invalid):
    with pytest.raises(ValidationError):
        Rule(**(PAUSE.model_dump() | invalid))


def test_local_weekday_and_half_open_boundaries():
    assert occurrence_day(PAUSE, ROME, FRIDAY - timedelta(seconds=1)) is None
    assert occurrence_day(PAUSE, ROME, FRIDAY) == date(2026, 12, 18)
    assert occurrence_day(PAUSE, ROME, FRIDAY + 2 * HOUR - timedelta(seconds=1)) == date(2026, 12, 18)
    assert occurrence_day(PAUSE, ROME, FRIDAY + 2 * HOUR) is None
    assert occurrence_day(PAUSE, ROME, FRIDAY + 24 * HOUR) is None
    assert occurrence_day(PAUSE, "UTC", FRIDAY) is None


def test_overnight_rule_is_owned_by_previous_sunday_even_on_monday():
    rule = Rule(weekdays=[6], start_hour=23, end_hour=2, action="pause")
    sunday = datetime(2026, 12, 20, 22, tzinfo=timezone.utc)
    for offset in range(3):
        assert occurrence_day(rule, ROME, sunday + offset * HOUR) == date(2026, 12, 20)
    assert occurrence_day(rule, ROME, sunday + 3 * HOUR) is None
    assert occurrence_day(rule, ROME, sunday - 22 * HOUR) is None


def test_dst_repeated_hour_applies_once_and_spring_gap_is_skipped():
    rule = Rule(weekdays=[6], start_hour=2, end_hour=3, action="pause")
    autumn = datetime(2026, 10, 25, tzinfo=timezone.utc)
    first = tick(rule, autumn)
    assert first.kind == "apply"
    assert first.marker.day == date(2026, 10, 25)
    previous = {"marker": first.marker, "current": first.value}
    assert tick(rule, autumn + HOUR, **previous).kind == "idle"
    assert tick(rule, autumn + 2 * HOUR, **previous).kind == "restore"
    spring = datetime(2026, 3, 29, tzinfo=timezone.utc)
    assert tick(rule, spring).kind == tick(rule, spring + HOUR).kind == "idle"


def test_missing_zone_and_naive_time_are_never_defaulted():
    with pytest.raises(ValueError):
        occurrence_day(PAUSE, "Moon/Unknown", FRIDAY)
    with pytest.raises(ValueError):
        occurrence_day(PAUSE, ROME, FRIDAY.replace(tzinfo=None))


def test_hourly_conserves_totals_and_uses_weighted_roas_in_local_time():
    rows = week()
    rows[0] = rows[0].model_copy(update={"spend": D("2.50"), "sales": D(0)})
    for index in range(1, 168, 24):
        rows[index] = rows[index].model_copy(update={"spend": D(0), "sales": D(0)})
    buckets = hourly(rows, ROME, FRIDAY, "fixture")
    assert [b.hour for b in buckets] == list(range(24))
    assert all(b.samples == 7 for b in buckets)
    assert buckets[23].roas == D("3.00")
    assert buckets[22].roas is None
    assert sum(b.clicks for b in buckets) == 168
    assert sum(b.spend for b in buckets) == sum(row.spend for row in rows)
    assert sum(b.sales for b in buckets) == sum(row.sales for row in rows)


@pytest.mark.parametrize(("month", "expected"), [(3, 6), (10, 8)])
def test_dst_uses_actual_completed_hours_without_filling_gaps(month, expected):
    end = datetime(2026, month, 31, tzinfo=timezone.utc)
    buckets = hourly(week(end), ROME, end + 2 * HOUR, "fixture")
    assert buckets[2].samples == expected
    assert sum(b.samples for b in buckets) == 168


def test_hourly_rejects_bad_coverage_or_source_instead_of_showing_zero():
    rows = week()
    for invalid in (
        rows[1:], rows[1:] + [rows[-1]], rows[:1] + rows[2:] + [week(FRIDAY - HOUR)[-1]],
        [rows[0].model_copy(update={"source": "ads"})] + rows[1:],
        [rows[0].model_copy(update={"complete": False})] + rows[1:],
        week(FRIDAY - 3 * HOUR), week(FRIDAY + HOUR), week(FRIDAY - timedelta(minutes=5)),
    ):
        with pytest.raises(ValueError):
            hourly(invalid, ROME, FRIDAY, "fixture")
    with pytest.raises(ValueError):
        hourly(rows, ROME, FRIDAY, "ads")
    with pytest.raises(ValueError):
        hourly(rows, "Asia/Kolkata", FRIDAY, "fixture")


@pytest.mark.parametrize("bad", [
    {"source": "retail"}, {"spend": -1}, {"sales": None}, {"clicks": True},
    {"sales": "NaN"}, {"start": FRIDAY.replace(tzinfo=None)}, {"complete": "yes"},
])
def test_hourly_requires_explicit_attributed_fields(bad):
    with pytest.raises(ValidationError):
        Hour(**(week()[0].model_dump() | bad))


@pytest.mark.parametrize(("rule", "expected", "initial"), [
    (PAUSE, "PAUSED", "ENABLED"), (RESUME, "ENABLED", "PAUSED"), (BID, "0.90", "1.00"),
])
def test_apply_hold_restore_and_disable_preserve_exact_approved_value(rule, expected, initial):
    first = tick(rule)
    assert first.kind == "apply" and first.value == expected
    assert first.marker == Marker(day=date(2026, 12, 18), before=initial, after=expected)
    previous = dict(current=first.value, marker=first.marker, ready=False)
    held = tick(rule, FRIDAY + HOUR, **previous)
    assert held.kind == "idle" and held.value is None and held.marker == first.marker
    for result in (
        tick(rule, FRIDAY + 2 * HOUR, **previous),
        tick(rule, disabled=True, **previous),
        tick(rule, FRIDAY + 7 * 24 * HOUR, **previous),
    ):
        assert result.kind == "restore" and result.marker is None and result.value == initial
    assert tick(rule, FRIDAY + 2 * HOUR).kind == "idle"
    assert tick(rule, disabled=True).kind == "idle"


def test_new_occurrence_requires_current_and_historical_readiness_and_approved_baseline():
    for bad in (
        {"ready": False}, {"fresh": False}, {"spent": D("-1")}, {"spent": D("NaN")},
        {"max_daily_spend": D("Infinity")}, {"spent": D(25)},
    ):
        assert tick(**bad).kind == "blocked"
    assert tick(BID, current="1.12").kind == "conflict"
    assert tick(PAUSE, baseline="PAUSED", current="PAUSED").kind == "blocked"
    assert tick(RESUME, baseline="ARCHIVED", current="ARCHIVED").kind == "blocked"


def test_operator_change_stale_state_and_inconsistent_markers_never_restore():
    first = tick(BID)
    after = FRIDAY + 2 * HOUR
    assert tick(BID, after, current="1.01", marker=first.marker).kind == "conflict"
    stale = tick(BID, after, current=first.value, marker=first.marker, fresh=False)
    assert stale.kind == "blocked" and stale.marker == first.marker
    for changed in (
        {"day": date(2026, 12, 25)}, {"day": date(2026, 12, 17)}, {"before": "1.11"}, {"after": "0.89"},
    ):
        mismatch = first.marker.model_copy(update=changed)
        result = tick(BID, after, current=first.value, marker=mismatch)
        assert result.kind == "conflict" and result.value is None


def test_increase_and_resume_require_headroom_and_restore_early_when_exhausted():
    increase = BID.model_copy(update={"percent": 15})
    for rule in (increase, RESUME):
        assert tick(rule, spent=D(24)).kind == "blocked"
        first = tick(rule)
        stop = tick(rule, current=first.value, marker=first.marker, spent=D(25))
        assert stop.kind == "restore" and stop.value == first.marker.before
    for rule in (BID, PAUSE):
        assert tick(rule, spent=D("24.10")).kind == "blocked"  # not enough left for the restore
        first = tick(rule)
        end = FRIDAY + 2 * HOUR
        waiting = tick(rule, end, current=first.value, marker=first.marker, spent=D("24.50"))
        assert waiting.kind == "blocked" and waiting.marker == first.marker
        retry = tick(rule, end, current=first.value, marker=waiting.marker, spent=D(20))
        assert retry.kind == "restore" and retry.value == first.marker.before


def test_bid_preview_respects_cap_on_both_sides_and_cannot_round_past_step():
    increase = BID.model_copy(update={"percent": 15})
    assert planned_value(increase, "0.11", D(1)) == "0.12"
    assert planned_value(BID, "0.19", D(1)) == "0.18"
    for rule, bid in ((increase, "0.04"), (increase, "0.90"), (BID, "1.01"), (BID, "0.999"),
                      (BID, "unknown"), (BID, "NaN")):
        with pytest.raises(ValueError):
            planned_value(rule, bid, D(1))
