"""Advertising history backfill: window chunking and failure surfacing."""
from datetime import date, timedelta
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import AmazonAPIError
from app.services.data_extraction import (
    ADS_LOOKBACK_DAYS,
    ADS_REPORT_MAX_WINDOW_DAYS,
    DataExtractionService,
)


class FakeDb:
    def __init__(self):
        self.commits = 0
        self.flushes = 0

    async def commit(self):
        self.commits += 1

    async def flush(self):
        self.flushes += 1

    def begin_nested(self):
        return nullcontext()


def _account(**overrides):
    base = dict(
        id=uuid4(),
        account_name="Dialcos",
        advertising_refresh_token_encrypted="enc-token",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _stub_receipt_storage(service):
    """Keep these format/parser tests isolated; PostgreSQL exercises the real receipt lifecycle."""
    async def request(client, profile_id, account, report_type, start_date, end_date):
        report_id = client.request_report(profile_id=profile_id, report_type=report_type, date_range=(start_date, end_date))
        return SimpleNamespace(report_type=report_type, report_id=report_id, profile_id=profile_id,
                               start_date=start_date, end_date=end_date, status="pending")

    async def lock(receipt, _account):
        return receipt

    service._request_advertising_receipt = request
    service._lock_advertising_receipt = lock
    service._newer_advertising_days = AsyncMock(return_value=set())


def _prepare(service, monkeypatch, client=None):
    """Stub the client factory, campaign upsert, and campaign-id map."""
    if client is None:
        client = SimpleNamespace(list_campaigns=lambda _p: [], close=lambda: None)
    _stub_receipt_storage(service)
    monkeypatch.setattr(
        service, "_create_advertising_api_client", lambda *_a, **_k: (client, "profile-1")
    )

    async def fake_sync_campaigns(_account, _campaigns):
        return 0

    async def fake_map(_account):
        return {}

    monkeypatch.setattr(service, "_sync_advertising_campaigns", fake_sync_campaigns)
    monkeypatch.setattr(service, "_campaign_ids_by_external_id", fake_map)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,expected,replace", [
    ({"budget": {"budget": 12.5, "effectiveBudget": 25, "budgetType": "DAILY"}}, 12.5, True),
    ({"budget": 100, "budgetType": "DAILY"}, 100, True),
    ({"budget": 15, "budgetType": "daily"}, 15, True),
    ({"budget": {"amount": 8}}, 8, True),
    ({"budget": 500, "budgetType": "LIFETIME"}, None, True),
    ({"campaignName": "Partial report"}, None, False),
])
async def test_ads_campaign_budget_uses_configured_daily_value_and_clears_lifetime(payload, expected, replace):
    execute = AsyncMock(return_value=SimpleNamespace(scalar_one=uuid4))
    service = DataExtractionService(SimpleNamespace(execute=execute))
    await service._upsert_advertising_campaign(_account(), {"campaignId": "123", **payload})
    statement = execute.await_args.args[0].compile()
    assert statement.params["daily_budget"] == expected
    # Keep an existing budget for partial rows, clear it when explicitly non-daily.
    assert ("daily_budget = excluded.daily_budget" in str(statement)) is replace


@pytest.mark.asyncio
async def test_backfill_windows_respect_cap_and_lookback(monkeypatch):
    db = FakeDb()
    service = DataExtractionService(db)
    _prepare(service, monkeypatch)
    calls = []

    async def fake_run_reports(_client, _profile, _account, _map, start, end, report_types):
        calls.append((start, end, tuple(report_types)))
        return 1, []

    monkeypatch.setattr(service, "_run_advertising_reports", fake_run_reports)

    total = await service.backfill_advertising_history(_account())

    today = date.today()
    yesterday = today - timedelta(days=1)
    by_types = {}
    for start, end, report_types in calls:
        assert start <= end
        assert (end - start).days + 1 <= ADS_REPORT_MAX_WINDOW_DAYS
        by_types.setdefault(report_types, []).append((start, end))

    expected = {
        ("sp_campaigns", "sp_advertised_product", "sp_keyword_targeting"): "sp",
        ("sb_campaigns", "sb_keyword_targeting"): "sb",
        ("sd_campaigns", "sd_advertised_product"): "sd",
    }
    assert set(by_types) == set(expected)
    for report_types, product in expected.items():
        windows = sorted(by_types[report_types])
        assert windows[0][0] == today - timedelta(days=ADS_LOOKBACK_DAYS[product] - 1)
        assert windows[-1][1] == yesterday
        for (_s1, e1), (s2, _e2) in zip(windows, windows[1:]):
            assert s2 == e1 + timedelta(days=1)  # contiguous: no gaps, no overlaps

    assert total == len(calls)
    assert db.commits == len(calls)


@pytest.mark.asyncio
async def test_backfill_skips_account_without_ads_token(monkeypatch):
    service = DataExtractionService(FakeDb())

    def explode(*_a, **_k):
        raise AssertionError("must not create an ads client without a token")

    monkeypatch.setattr(service, "_create_advertising_api_client", explode)

    count = await service.backfill_advertising_history(
        _account(advertising_refresh_token_encrypted=None)
    )
    assert count == 0


@pytest.mark.asyncio
async def test_sync_advertising_raises_when_all_reports_fail(monkeypatch):
    service = DataExtractionService(FakeDb())

    def failing_request(**_kwargs):
        raise AmazonAPIError("report request rejected", error_code="400")

    client = SimpleNamespace(
        list_campaigns=lambda _p: [],
        request_report=failing_request,
        close=lambda: None,
    )
    _prepare(service, monkeypatch, client=client)

    with pytest.raises(AmazonAPIError) as excinfo:
        await service.sync_advertising(_account())

    assert "All advertising reports failed" in str(excinfo.value)
    assert excinfo.value.error_code == "ADS_ALL_REPORTS_FAILED"


@pytest.mark.asyncio
async def test_sync_advertising_tolerates_partial_failures_and_defaults_window(monkeypatch):
    db = FakeDb()
    service = DataExtractionService(db)
    requested = []

    def request_report(profile_id, report_type, date_range):
        requested.append((report_type, date_range))
        if report_type != "sp_campaigns":
            raise AmazonAPIError("report unavailable", error_code="404")
        return "report-1"

    client = SimpleNamespace(
        list_campaigns=lambda _p: [],
        request_report=request_report,
        download_report_if_ready=lambda **_: [],
        close=lambda: None,
    )
    _prepare(service, monkeypatch, client=client)

    async def fake_process_campaign(_rt, _rows, _account, _map, **kwargs):
        return 3

    monkeypatch.setattr(service, "_process_campaign_report", fake_process_campaign)

    count = await service.sync_advertising(_account())

    assert count == 3
    today = date.today()
    assert requested[0][1] == (today - timedelta(days=30), today)
    assert {"sb_keyword_targeting", "sd_advertised_product"}.issubset({r[0] for r in requested})


@pytest.mark.asyncio
async def test_brands_keywords_and_display_products_import_and_restate_from_native_reports():
    day = date(2026, 11, 9)
    common = dict(date=day.isoformat(), impressions=100, clicks=10, cost="4.25", sales="20.50",
                  purchases=2, unitsSold=3)
    keyword = dict(common, campaignId="sb1", adGroupId="1", keywordText="desk", matchType="EXACT")
    product = dict(common, campaignId="sd1", promotedAsin="PRODUCT01")
    reports = {
        "sb_keyword_targeting": [keyword, dict(keyword, adGroupId="2"),
                                 dict(keyword, matchType="TARGETING_EXPRESSION", keywordText="asin=A")],
        "sd_advertised_product": [product, dict(product, purchases=None)],
    }
    client = SimpleNamespace(
        request_report=lambda **kwargs: kwargs["report_type"],
        download_report_if_ready=lambda **kwargs: reports[kwargs["report_id"]],
    )
    account = _account()
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE advertising_campaigns (id TEXT, account_id TEXT, campaign_type TEXT)")
        # SQLite substitutes an integer rowid for PostgreSQL's partitioned product-row sequence.
        conn.exec_driver_sql(
            "CREATE TABLE advertising_metrics_by_asin (id INTEGER PRIMARY KEY, campaign_id TEXT, account_id TEXT, "
            "date TEXT, asin TEXT, impressions INT, clicks INT, cost NUMERIC, attributed_sales_7d NUMERIC, "
            "attributed_sales_14d NUMERIC, attributed_units_ordered_14d INT, attributed_orders_14d INT, "
            "attributed_units_ordered_7d INT, attributed_orders INT, ctr NUMERIC, cpc NUMERIC, acos NUMERIC, "
            "roas NUMERIC, created_at TEXT, UNIQUE (campaign_id, asin, date))"
        )
        conn.exec_driver_sql(
            "CREATE TABLE advertising_keyword_metrics (campaign_id TEXT, date TEXT, keyword TEXT, match_type TEXT, "
            "impressions INT, clicks INT, cost NUMERIC, attributed_sales_7d NUMERIC, "
            "attributed_sales_14d NUMERIC, attributed_units_ordered_14d INT, attributed_orders_14d INT, "
            "attributed_units_ordered_7d INT, attributed_orders INT, PRIMARY KEY (campaign_id,date,keyword,match_type))"
        )
        @asynccontextmanager
        async def nested():
            with conn.begin_nested():
                yield

        def make_campaign(owner, payload):
            key = uuid4()
            conn.exec_driver_sql("INSERT INTO advertising_campaigns VALUES (?, ?, ?)",
                                 (key.hex, owner.id.hex, payload["campaignType"]))
            return key

        service = DataExtractionService(SimpleNamespace(
            execute=AsyncMock(side_effect=conn.execute), flush=AsyncMock(), begin_nested=nested, get_bind=lambda: conn,
        ))
        _stub_receipt_storage(service)
        service._upsert_advertising_campaign = AsyncMock(side_effect=make_campaign)
        campaigns = {}
        args = (client, "profile", account, campaigns, day, day, list(reports))
        assert await service._run_advertising_reports(*args) == (2, [])
        assert [call.args[1]["campaignType"] for call in service._upsert_advertising_campaign.await_args_list] == [
            "sponsoredBrands", "sponsoredDisplay",
        ]
        assert conn.exec_driver_sql(
            "SELECT keyword,match_type,cost,attributed_sales_7d,attributed_units_ordered_7d,attributed_orders "
            "FROM advertising_keyword_metrics"
        ).all() == [("desk", "EXACT", 8.5, 41, 6, 4)]
        assert conn.exec_driver_sql(
            "SELECT asin,cost,attributed_sales_7d,attributed_units_ordered_7d,attributed_orders "
            "FROM advertising_metrics_by_asin"
        ).all() == [("PRODUCT01", 8.5, 41, 6, None)]
        reports["sb_keyword_targeting"][0] = dict(keyword, purchases=0)
        reports["sd_advertised_product"][1] = dict(product, purchases=0)
        assert await service._run_advertising_reports(*args) == (2, [])
        for table in ("advertising_metrics_by_asin", "advertising_keyword_metrics"):
            assert conn.exec_driver_sql(f"SELECT clicks,attributed_orders FROM {table}").all() == [(20, 2)]
        # Invalid native metrics must not overwrite a good period with measured zero.
        reports["sd_advertised_product"][1] = dict(product, sales=None)
        assert await service._run_advertising_reports(*args) == (1, ["sd_advertised_product"])
        assert conn.exec_driver_sql("SELECT attributed_sales_7d FROM advertising_metrics_by_asin").scalar_one() == 41

        reports["sd_advertised_product"] = [dict(product, date="2026-11-10")]
        assert await service._run_advertising_reports(*args) == (1, ["sd_advertised_product"])
        reports["sd_advertised_product"] = []
        assert await service._run_advertising_reports(*args) == (1, [])
        assert conn.exec_driver_sql("SELECT asin FROM advertising_metrics_by_asin").all() == [("PRODUCT01",)]

        reports["sd_advertised_product"] = [dict(product, promotedAsin="PRODUCT02")]
        reports["sb_keyword_targeting"] = [dict(keyword, keywordText="new desk")]
        assert await service._run_advertising_reports(*args) == (2, [])
        assert conn.exec_driver_sql("SELECT asin FROM advertising_metrics_by_asin").all() == [("PRODUCT02",)]
        assert conn.exec_driver_sql("SELECT keyword FROM advertising_keyword_metrics").all() == [("new desk",)]

        # A write error following the SD deletion rolls that report back, while
        # the independent SB revision in the very same import still succeeds.
        service._upsert_advertising_asin_metrics = AsyncMock(side_effect=IntegrityError("insert", {}, None))
        reports["sb_keyword_targeting"] = [dict(keyword, keywordText="standing desk")]
        assert await service._run_advertising_reports(*args[:-1], list(reversed(reports))) == (1, ["sd_advertised_product"])
        assert conn.exec_driver_sql("SELECT asin FROM advertising_metrics_by_asin").all() == [("PRODUCT02",)]
        assert conn.exec_driver_sql("SELECT keyword FROM advertising_keyword_metrics").all() == [("standing desk",)]
