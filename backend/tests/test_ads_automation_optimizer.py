"""Fixture-only tests for single-ASIN Sponsored Products keyword proposals."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.services.ads_automation.optimizer import Day, Policy, Snapshot, blocker, optimize

NOW = datetime(2026, 12, 16, 11, tzinfo=timezone.utc)
ROME = ZoneInfo("Europe/Rome")
ROAS = Policy(metric="roas", goal=4, max_bid=2, max_daily_spend=50)
ACOS = Policy(metric="acos", goal=25, max_bid=2, max_daily_spend=50)
TARGET = dict(
    campaign_id="1001", ad_group_id="2001", keyword_id="3001",
    keyword="scarpe da corsa", match_type="EXACT", asin="B00000TEST",
)


def snapshot(*, now=NOW, vendor=False, sales="6", clicks=4, spend="1", **changes):
    attribution = 14 if vendor else 7
    today = now.astimezone(ROME).date()
    days = [
        Day(**TARGET, date=today - timedelta(days=attribution + offset),
            clicks=clicks, sales=sales, spend=spend, attribution_days=attribution)
        for offset in range(1, 15)
    ]
    data = dict(
        **TARGET, account_id="a", profile_id="p", account_type="vendor" if vendor else "seller",
        timezone="Europe/Rome", currency="EUR", bid="1.00", campaign_state="ENABLED",
        daily_spend="30", state_at=now, report_at=now, history=days,
    )
    return Snapshot(**{**data, **changes})


@pytest.mark.parametrize("vendor", [False, True])
@pytest.mark.parametrize("sales,expected", [("6", "1.10"), ("2", "0.90"), ("4", None), ("0", "0.90")])
def test_equivalent_objectives_and_attribution(vendor, sales, expected):
    data = snapshot(vendor=vendor, sales=sales)
    for policy in (ROAS, ACOS):
        decision = optimize(data, policy, NOW)
        assert decision.proposed_bid == (Decimal(expected) if expected else None)
        assert decision.spend == 14
        assert decision.sales == 14 * Decimal(sales)
        assert decision.clicks == 56
        assert "56 clic" in decision.reason
        if policy == ACOS and sales == "0":
            assert "Nessuna vendita" in decision.reason
        else:
            assert ("ACoS" if policy == ACOS else "ROAS") in decision.reason


def test_uses_totals_instead_of_averaging_daily_ratios():
    data = snapshot()
    data.history[0] = data.history[0].model_copy(update={"spend": Decimal("20")})
    # 84 € on 33 € is well below target despite 13 high-ROAS days.
    decision = optimize(data, ROAS, NOW)
    assert decision.proposed_bid == Decimal("0.90")
    assert "ROAS 2,55" in decision.reason


def test_smaller_samples_are_damped_and_thresholds_enforced():
    assert optimize(snapshot(sales="5", clicks=3), ROAS, NOW).proposed_bid == Decimal("1.05")
    assert optimize(snapshot(sales="5", clicks=9), ROAS, NOW).proposed_bid == Decimal("1.10")
    for data in (snapshot(clicks=2), snapshot(spend="0.35"), snapshot(spend="0", sales="0")):
        decision = optimize(data, ROAS, NOW)
        assert decision.proposed_bid is None
        assert "30 clic" in decision.reason


@pytest.mark.parametrize("sales", ["3.60", "4", "4.40"])
def test_tolerance_is_inclusive(sales):
    assert optimize(snapshot(sales=sales), ROAS, NOW).proposed_bid is None


@pytest.mark.parametrize("sales", ["0", "100"])
def test_rounding_cannot_exceed_ten_percent_or_the_absolute_ceiling(sales):
    for cents in (2, 9, 10, 15, 99, 100, 184, 199, 200):
        bid = Decimal(cents) / 100
        proposed = optimize(snapshot(bid=bid, sales=sales), ROAS, NOW).proposed_bid
        if cents < 10 or (sales == "100" and cents == 200):
            assert proposed is None
        else:
            assert proposed is not None
            assert proposed * 100 == int(proposed * 100)
            assert 0 < abs(proposed - bid) <= bid / 10
            assert Decimal("0.02") <= proposed <= ROAS.max_bid


@pytest.mark.parametrize("changes,reason", [
    ({"campaign_state": "PAUSED"}, "Stato"),
    ({"campaign_state": "ARCHIVED"}, "Stato"),
    ({"daily_spend": "50"}, "Limite"),
    ({"daily_spend": "49"}, "residua"),
    ({"bid": "2.01"}, "limiti"),
    ({"bid": "0.01"}, "limiti"),
    ({"currency": "USD"}, "euro"),
    ({"timezone": "missing/zone"}, "Fuso"),
    ({"state_at": NOW - timedelta(seconds=901)}, "15 minuti"),
    ({"state_at": NOW + timedelta(seconds=1)}, "15 minuti"),
    ({"report_at": NOW + timedelta(seconds=1)}, "report"),
    ({"report_at": NOW - timedelta(days=1, seconds=1)}, "report"),
])
def test_no_proposals_on_ineligible_campaign_or_stale_snapshot(changes, reason):
    decision = optimize(snapshot(**changes), ROAS, NOW)
    assert decision.proposed_bid is None
    assert reason in decision.reason


def test_resume_opt_in_does_not_permit_archived_campaigns():
    assert blocker(snapshot(campaign_state="PAUSED"), ROAS, NOW, allow_paused=True) is None
    assert blocker(snapshot(campaign_state="ARCHIVED"), ROAS, NOW, allow_paused=True)


def test_local_midnight_resets_spend_and_maturity_even_inside_age_limits():
    just_after_midnight = datetime(2026, 12, 15, 23, 1, tzinfo=timezone.utc)
    yesterday = just_after_midnight - timedelta(minutes=2)
    assert optimize(snapshot(now=just_after_midnight), ROAS, just_after_midnight).proposed_bid
    for key in ("state_at", "report_at"):
        data = snapshot(now=just_after_midnight, **{key: yesterday})
        assert optimize(data, ROAS, just_after_midnight).proposed_bid is None


def test_autumn_repeat_hour_does_not_mask_old_state_or_report():
    second_occurrence = datetime(2026, 10, 25, 2, 15, tzinfo=ROME, fold=1)
    data = snapshot(now=second_occurrence, state_at=second_occurrence.replace(fold=0))
    assert "15 minuti" in blocker(data, ROAS, second_occurrence)
    evening = datetime(2026, 10, 25, 23, 30, tzinfo=ROME)
    data = snapshot(now=evening, report_at=evening.replace(hour=0, minute=0))
    assert "report" in blocker(data, ROAS, evening)


@pytest.mark.parametrize("changes", [
    {"asin": "B00000DIFF"}, {"ad_group_id": "2002"}, {"campaign_id": "1002"},
    {"keyword_id": "3002"}, {"keyword": "stivali"}, {"match_type": "BROAD"},
    {"attribution_days": 14}, {"clicks": 0},
    {"date": NOW.date() - timedelta(days=7)},  # attribution still open
    {"date": NOW.date() - timedelta(days=9)},  # duplicate
    {"date": NOW.date() - timedelta(days=22)},  # stale
])
def test_one_mismatched_day_blocks_entire_recommendation(changes):
    data = snapshot()
    data.history[0] = data.history[0].model_copy(update=changes)
    decision = optimize(data, ROAS, NOW)
    assert decision.proposed_bid is None
    assert decision.spend == decision.sales == decision.clicks == 0


def test_never_impute_missing_days_or_double_count_overlapping_receipts():
    data = snapshot()
    for rows in ([], data.history[:-1], data.history + data.history[:1]):
        assert optimize(snapshot(history=rows), ROAS, NOW).proposed_bid is None


@pytest.mark.parametrize("changes", [
    {"keyword_id": ""}, {"profile_id": " "}, {"ad_group_id": "?"}, {"keyword": "  "},
    {"asin": "UNKNOWN"}, {"daily_spend": "-1"}, {"daily_spend": "NaN"},
    {"sales": None}, {"clicks": True}, {"spend": "-1"}, {"bid": "0.555"},
    {"state_at": NOW.replace(tzinfo=None)}, {"retail_sales": 25},
])
def test_invalid_or_incomplete_metrics_cannot_form_snapshot(changes):
    with pytest.raises(ValidationError):
        snapshot(**changes)


@pytest.mark.parametrize("changes", [
    {"metric": "cpc"}, {"goal": 0}, {"goal": "Infinity"}, {"goal": "1000.01"},
    {"max_bid": "0.01"}, {"max_bid": "100.01"}, {"max_daily_spend": "100000.01"},
    {"max_daily_spend": "0.001"}, {"override": True},
])
def test_rejects_unsafe_policy(changes):
    with pytest.raises(ValidationError):
        Policy(**{**ROAS.model_dump(), **changes})
