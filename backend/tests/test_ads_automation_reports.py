"""Provider boundaries use only synthetic, in-memory receipts."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from app.core.amazon.advertising_client import DEFAULT_REPORT_CONFIGS, AdvertisingAPIClient
from app.services.ads_automation.optimizer import Policy, optimize
from app.services.ads_automation.reports import Bundle, request_reports, snapshots

NOW = datetime(2026, 12, 16, 11, tzinfo=timezone.utc)
POLICY = Policy(metric="roas", goal=4, max_bid="1.50", max_daily_spend=50)
ASIN = "B00000TEST"


def fixture(vendor=False):
    end = NOW.date() - timedelta(days=15 if vendor else 8)
    scope = dict(account_id="amazon-account-1", profile_id="111")
    receipt = dict(**scope, start_date=end - timedelta(days=13), end_date=end, created_at=NOW)
    targeting, products = [], []
    for offset in range(14):
        metrics = dict(
            campaignId=123, adGroupId="321", date=(end - timedelta(days=offset)).isoformat(),
            clicks=5, cost="1.000001", sales7d="6", sales14d="8",
        )
        targeting.append(dict(**metrics, keywordId=9007199254740993, keyword="zaino", matchType="EXACT"))
        products.append(dict(**metrics, advertisedAsin=ASIN))
    return dict(
        **scope, campaign_id="123", marketplace_id="APJ6JRA9NG5V4", timezone="Europe/Rome",
        account_type="vendor" if vendor else "seller", currency="EUR", campaign_state="ENABLED",
        state_at=NOW, daily_spend="25.07",
        groups=[dict(
            ad_group_id="321", state="ENABLED", advertised_asins=[ASIN],
            keywords=[dict(keyword_id="9007199254740993", state="ENABLED", bid="0.80",
                           keyword="zaino", match_type="EXACT")],
        )],
        targeting=dict(**receipt, report_type="spTargeting", report_id="t", rows=targeting),
        products=dict(**receipt, report_type="spAdvertisedProduct", report_id="p", rows=products),
    )


@pytest.mark.parametrize("vendor", [False, True])
def test_scoped_report_join_and_sales_window(vendor):
    data = fixture(vendor)
    for report in ("products", "targeting"):
        rows = data[report]["rows"]
        rows.append({**rows[0], "campaignId": 456, "cost": "50"})
    # A product total need not equal the active keyword subset.
    data["products"]["rows"][0]["sales14d"] = "500"
    data["products"]["created_at"] = NOW - timedelta(minutes=45)
    result, = snapshots(Bundle(**data))
    assert result.report_at == data["products"]["created_at"]
    assert result.keyword_id == "9007199254740993"
    assert result.asin == ASIN
    assert result.history[0].date == data["targeting"]["start_date"]
    decision = optimize(result, POLICY, NOW)
    assert decision.sales == (112 if vendor else 84)
    assert decision.spend == Decimal("14.000014")
    assert decision.proposed_bid == Decimal(".88")


def test_identical_keyword_text_in_two_groups_is_not_a_join_key():
    data = fixture()
    group = deepcopy(data["groups"][0])
    group.update(ad_group_id="322", advertised_asins=["B00000MORE"])
    group["keywords"][0].update(keyword_id="12", bid="1")
    data["groups"].append(group)
    for report, change in (
        ("targeting", {"keywordId": 12}), ("products", {"advertisedAsin": "B00000MORE"})
    ):
        rows = data[report]["rows"]
        rows.extend([{**r, **change, "adGroupId": 322, "sales7d": "1"} for r in rows])
    first, second = snapshots(Bundle(**data))
    assert first.keyword == second.keyword
    assert (first.asin, second.asin) == (ASIN, "B00000MORE")
    assert optimize(first, POLICY, NOW).proposed_bid == Decimal("0.88")
    assert optimize(second, POLICY, NOW).proposed_bid == Decimal("0.90")


@pytest.mark.parametrize("report", ["targeting", "products"])
@pytest.mark.parametrize("change", [
    {"account_id": "other"}, {"profile_id": "555"}, {"start_date": NOW.date()},
    {"end_date": NOW.date()}, {"report_type": "spSearchTerm"},
    {"created_at": NOW + timedelta(minutes=1)},
])
def test_requires_matching_provenance(report, change):
    data = fixture()
    data[report].update(change)
    with pytest.raises(ValueError):
        snapshots(Bundle(**data))


@pytest.mark.parametrize("report", ["targeting", "products"])
def test_either_stale_document_blocks_proposal(report):
    data = fixture()
    data[report]["created_at"] = NOW - timedelta(hours=25)
    result, = snapshots(Bundle(**data))
    assert optimize(result, POLICY, NOW).proposed_bid is None


@pytest.mark.parametrize("report", ["targeting", "products"])
@pytest.mark.parametrize("duplicate", [True, False])
def test_missing_or_duplicate_history_is_never_imputed(report, duplicate):
    data = fixture()
    rows = data[report]["rows"]
    if duplicate:
        rows.append(rows[0])
    else:
        rows.pop()
    with pytest.raises(ValueError):
        snapshots(Bundle(**data))


@pytest.mark.parametrize("report,change", [
    ("products", {"advertisedAsin": "B00000DIFF"}), ("products", {"cost": "1"}),
    ("products", {"clicks": 4}), ("products", {"sales7d": "5.99"}),
    ("products", {"adGroupId": 322}), ("products", {"date": NOW.date()}),
    ("targeting", {"keywordId": 999}), ("targeting", {"keywordId": 15.0}),
    ("targeting", {"adGroupId": 322}), ("targeting", {"campaignId": 124}),
    ("targeting", {"keyword": "altro"}), ("targeting", {"matchType": "BROAD"}),
    ("targeting", {"sales7d": None}), ("targeting", {"date": NOW.date()}),
    ("targeting", {"sales": 500}), ("targeting", {"retail_sales": 800}),
])
def test_invalid_or_unmatched_daily_data_rejected(report, change):
    data = fixture()
    data[report]["rows"][0].update(change)
    with pytest.raises(ValueError):
        snapshots(Bundle(**data))


@pytest.mark.parametrize("change", [
    {"advertised_asins": []}, {"advertised_asins": [ASIN, "B00000DIFF"]},
    {"ad_group_id": "placeholder"}, {"state": "PAUSED"}, {"keywords": []},
])
def test_inventory_must_deterministically_identify_one_advertised_asin(change):
    data = fixture()
    data["groups"][0].update(change)
    with pytest.raises(ValueError):
        snapshots(Bundle(**data))


def test_keyword_requires_current_enabled_state_and_unique_id():
    data = fixture()
    keywords = data["groups"][0]["keywords"]
    keywords[0]["state"] = "PAUSED"
    with pytest.raises(ValueError):
        snapshots(Bundle(**data))
    keywords[0]["state"] = "ENABLED"
    keywords.append(keywords[0])
    with pytest.raises(ValueError, match="duplicati"):
        snapshots(Bundle(**data))


def test_missing_vendor_sales_cannot_fall_back_to_seller_window():
    data = fixture(vendor=True)
    del data["targeting"]["rows"][0]["sales14d"]
    with pytest.raises(ValueError, match="14 giorni"):
        snapshots(Bundle(**data))


def test_distinct_receipts_required():
    data = fixture()
    data["products"]["report_id"] = data["targeting"]["report_id"]
    with pytest.raises(ValueError, match="duplicato"):
        snapshots(Bundle(**data))


def test_two_keywords_must_reconcile_to_one_products_daily_totals():
    data = fixture()
    keywords = data["groups"][0]["keywords"]
    keywords.append({**keywords[0], "keyword_id": "8", "keyword": "borsa"})
    rows = data["targeting"]["rows"]
    rows.extend([{**r, "keywordId": 8, "keyword": "borsa"} for r in rows])
    with pytest.raises(ValueError, match="Totali"):
        snapshots(Bundle(**data))


@pytest.mark.parametrize("change", [
    {"profile_id": "0"}, {"account_type": "unknown"}, {"timezone": "missing/zone"},
    {"now": NOW.replace(tzinfo=None)},
])
def test_invalid_scope_never_requests_a_report(change):
    client = Mock()
    scope = dict(profile_id="111", account_type="seller", timezone="Europe/Rome", now=NOW)
    with pytest.raises(ValueError):
        request_reports(client, **{**scope, **change})
    client.request_report.assert_not_called()


@pytest.mark.parametrize("account_type,end_date", [("seller", "2026-12-08"), ("vendor", "2026-12-01")])
def test_read_only_request_configs_and_mature_local_calendar(monkeypatch, account_type, end_date):
    original = deepcopy(DEFAULT_REPORT_CONFIGS)
    client = AdvertisingAPIClient.__new__(AdvertisingAPIClient)
    mock = Mock(side_effect=[
        Mock(status_code=200, json=lambda: {"reportId": "t"}),
        Mock(status_code=200, json=lambda: {"reportId": "p"}),
    ])
    monkeypatch.setattr(client, "_request", mock)
    request_time = datetime(2026, 12, 15, 23, 1, tzinfo=timezone.utc)
    receipts = request_reports(client, profile_id="111", account_type=account_type,
                               timezone="Europe/Rome", now=request_time)
    assert receipts == {"spTargeting": "t", "spAdvertisedProduct": "p"}
    assert DEFAULT_REPORT_CONFIGS == original
    assert mock.call_count == 2
    for call in mock.call_args_list:
        assert call.args == ("POST", "/reporting/reports")
        assert call.kwargs["profile_id"] == "111"
        body = call.kwargs["json_body"]
        assert body["endDate"] == end_date
        config = body["configuration"]
        assert config["timeUnit"] == "DAILY"
        assert config["adProduct"] == "SPONSORED_PRODUCTS"
        assert {"date", "campaignId", "adGroupId", "cost", "clicks", "sales7d", "sales14d"} <= set(config["columns"])
        if config["reportTypeId"] == "spTargeting":
            assert {"keywordId", "keyword", "matchType"} <= set(config["columns"])
            assert config["filters"] == [{"field": "keywordType", "values": ["BROAD", "PHRASE", "EXACT"]}]
        else:
            assert "advertisedAsin" in config["columns"]
