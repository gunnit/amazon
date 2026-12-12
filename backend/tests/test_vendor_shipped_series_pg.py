import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import get_trends
from app.api.v1.forecasts import _fetch_historical
from app.services.brand_analysis_service import InsufficientDataError
from app.services.brand_analysis_sources import AmazonAccountDataSource
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.forecast_export_service import ForecastExportService
from app.services.forecast_service import ForecastService
from app.services.product_trends_service import ProductTrendsService
from app.services.quarterly_report.data import fetch_asin_sales, fetch_daily_sales
from app.services.strategic_recommendations_service import StrategicRecommendationsService


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]


@pytest_asyncio.fixture
async def series():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            euro, pound = [
                AmazonAccount(
                    organization_id=org.id,
                    account_type=AccountType.VENDOR,
                    account_name=country,
                    marketplace_id=country,
                    marketplace_country=country,
                )
                for country in ("IT", "GB")
            ]
            db.add_all([euro, pound])
            await db.flush()
            end = date.today() - timedelta(days=1)
            first = end - timedelta(days=2)
            for account, currency, when, shipped in (
                (euro, "EUR", first, 20),
                (euro, "EUR", first + timedelta(days=1), 0),
                (euro, "EUR", end, None),
                (pound, "GBP", end, None),
            ):
                for asin in [DAILY_TOTAL_ASIN, "SAMPLE"]:
                    db.add(
                        SalesData(
                            account_id=account.id,
                            asin=asin,
                            date=when,
                            currency=currency,
                            units_ordered=5,
                            ordered_product_sales=50,
                            shipped_units=None if shipped is None else shipped // 10,
                            shipped_revenue=shipped,
                        )
                    )
            await db.flush()
            yield db, org, euro.id, pound.id, first, end
    finally:
        await engine.dispose()


async def test_chart_currency_and_trend_dates_use_observed_shipments(series):
    db, org, euro, pound, first, end = series
    revenue, units = await get_trends(
        None, org, db, ["revenue", "units"], first, end, [euro, pound], None, None
    )
    observed_dates = [first, first + timedelta(days=1)]
    for metric, expected in ((revenue, [20, 0]), (units, [2, 0])):
        assert [p.date for p in metric.data_points] == observed_dates
        assert [p.value for p in metric.data_points] == expected


@pytest.mark.parametrize("consumer", ["chart", "model", "export"])
async def test_forecast_history_uses_reported_revenue(series, consumer):
    db, _, euro, _, first, end = series
    if consumer == "model":
        rows = await ForecastService(db)._get_historical_data(euro, None)
        actual = [(r["date"], r["value"]) for r in rows]
    else:
        rows = (
            await _fetch_historical(db, euro, None)
            if consumer == "chart"
            else await ForecastExportService(db)._fetch_historical(account_id=euro, asin=None)
        )
        actual = [(r.date, r.value) for r in rows]
    assert actual == [(first, 20), (first + timedelta(days=1), 0)]


async def test_quarterly_queries_distinguish_missing_and_reported_zero(series):
    db, _, euro, pound, first, end = series
    daily = await fetch_daily_sales(db, [euro, pound], first, end, None)
    assert [(r.day, r.revenue, r.units) for r in daily] == [(first, 20, 2), (first + timedelta(days=1), 0, 0)]
    assert await fetch_asin_sales(db, [euro, pound], end, end, ["SAMPLE"]) == []


async def test_product_trends_have_no_sparkline_or_point_without_shipments(series):
    db, _, euro, pound, first, end = series
    service = ProductTrendsService(db)
    points = await service._sales_timeseries(account_ids=[euro], start_date=first, end_date=end)
    assert set(points["SAMPLE"]) == {first, first + timedelta(days=1)}
    trends = await service.get_product_trends(account_ids=[pound], start_date=first, end_date=end, asin="SAMPLE")
    assert trends["products"] == []


async def test_annual_brand_analysis_uses_only_observed_vendor_shipments(series):
    db, org, euro, pound, first, end = series
    absent = AmazonAccountDataSource(db, pound, org.id, asin_list=["SAMPLE"])
    assert not (await absent._year_sales_summary(end.year))["has_sales"]
    assert not await absent._scope_ever_sold({"SAMPLE"})
    with pytest.raises(InsufficientDataError):
        await absent.fetch_year(end.year)
    observed = await AmazonAccountDataSource(db, euro, org.id)._year_sales_summary(end.year)
    assert observed["account_sales_rows"] == 2
    assert observed["last_sales_date"] == str(first + timedelta(days=1))


async def test_strategic_rankings_ignore_demand_only_vendor_asins(series):
    db, org, euro, pound, first, end = series
    db.add(
        SalesData(
            account_id=euro,
            asin="DEMANDONLY",
            date=end,
            currency="EUR",
            units_ordered=10,
            ordered_product_sales=100,
        )
    )
    await db.flush()
    service = StrategicRecommendationsService(db)
    assert await service._latest_sales_date([euro, pound]) == first + timedelta(days=1)
    snapshot = await service._build_org_snapshot(org.id, 30)
    assert [row["asin"] for row in snapshot["top_asins_by_revenue"]] == ["SAMPLE"]
    accounts = {row["account_id"]: row for row in snapshot["accounts"]}
    assert accounts[str(euro)]["sales"]["revenue"] == 20
    assert accounts[str(pound)]["sales"]["revenue"] is None
