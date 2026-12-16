"""Review regressions use synthetic source rows in rolled-back PostgreSQL transactions."""
import csv
import io
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.advertising import AdvertisingReportRequest as Receipt, AdvertisingMetricsByAsin
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.order import Order
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.schemas.analytics import AdsVsOrganicResponse, CampaignProductSelection
from app.services.analytics_service import AnalyticsService
from app.services.campaign_detail import load_campaign_detail, load_campaign_history
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.history_coverage import audit, horizons, partition, span
from app.services.history_evidence import record_interval
from app.services.history_import import columns, import_archive, parse_export
from app.services.history_repair import plan
from app.services.order_hours import order_hours, vendor_hour_counts
from app.services.return_metrics import return_period_metrics

TODAY = date(2026, 12, 16)
DAY = date(2026, 11, 12)
ASIN = "B0TEST0001"
pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")


@pytest_asyncio.fixture
async def scope():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org = Organization(name="Test", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            accounts = [AmazonAccount(organization_id=org.id, account_type=kind, account_name="Test " + kind.value,
                                      marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT",
                                      advertising_profile_id="1234") for kind in (AccountType.SELLER, AccountType.VENDOR)]
            db.add_all(accounts)
            await db.flush()
            yield db, *accounts
            await db.rollback()
    finally:
        await engine.dispose()


def export(account, source, values):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns(source, account.account_type == AccountType.VENDOR))
    writer.writeheader()
    for row in values:
        writer.writerow(dict(account_id=account.id, marketplace="IT", **row))
    return out.getvalue().encode()


async def apply(db, account, source, rows):
    raw = export(account, source, rows)
    result = await import_archive(db, account, source, raw)
    return await import_archive(db, account, source, raw, confirm=result["sha256"])


@pytest.mark.asyncio
async def test_archive_reconciles_and_preserves_existing_totals(scope):
    db, seller, vendor = scope
    data = [dict(date="2024-01-02", asin=a, currency="EUR", sales="150.10", units=3, order_items=2)
            for a in (DAILY_TOTAL_ASIN, ASIN)]
    raw = export(seller, "seller", data)
    preview = await import_archive(db, seller, "seller", raw)
    assert not preview["applied"]
    count = select(func.count()).select_from(SalesData).where(SalesData.account_id == seller.id)
    assert await db.scalar(count) == 0
    with pytest.raises(ValueError, match="changed"):
        await import_archive(db, seller, "seller", raw, confirm="stale")
    assert (await apply(db, seller, "seller", data))["applied"]
    assert (await apply(db, seller, "seller", data))["duplicate"]
    assert await db.scalar(count) == 2
    with pytest.raises(ValueError, match="conflicting"):
        await apply(db, seller, "seller", [dict(r, sales=200) for r in data])
    with pytest.raises(ValueError, match="duplicate"):
        parse_export(raw + raw.splitlines(keepends=True)[1], seller, "seller", TODAY)
    with pytest.raises(ValueError, match="not reconcile"):
        parse_export(export(seller, "seller", [data[0], dict(data[1], sales=1)]), seller, "seller", TODAY)
    with pytest.raises(ValueError, match="mismatch"):
        parse_export(raw.replace(str(seller.id).encode(), str(vendor.id).encode()), seller, "seller", TODAY)
    row = dict(date="2024-01-02", asin=DAILY_TOTAL_ASIN, currency="EUR", sales="100.00", units=2)
    assert (await apply(db, vendor, "vendor_sourcing", [row]))["applied"]
    stored = await db.scalar(select(SalesData).where(SalesData.account_id == vendor.id))
    assert stored.shipped_revenue == 100 and stored.ordered_product_sales is None
    db.add(Product(account_id=vendor.id, asin=ASIN, title="Test"))
    await db.flush()
    assert (await apply(db, vendor, "vendor_sku", [dict(asin=ASIN, sku="M-1")]))["applied"]
    with pytest.raises(ValueError, match="conflicting mapping"):
        await apply(db, vendor, "vendor_sku", [dict(asin=ASIN, sku="M-2")])


@pytest.mark.asyncio
async def test_italy_november_14_day_detail_and_targeted_repair(scope):
    db, _, vendor = scope
    row = dict(date=DAY, currency="EUR", profile_id="1234", campaign_id="987", campaign_name="SP IT test",
               window="14d", impressions=103217, clicks=724, cost="400.25", sales="2101.31", units=65, orders=61,
               sales7d=1500, units7d=24, orders7d=22)
    for source, extra in [("sp_campaigns", {}), ("sp_advertised_product", {"asin": ASIN}),
                          ("sp_keyword_targeting", {"keyword": "borracce", "match_type": "EXACT"})]:
        assert (await apply(db, vendor, source, [dict(row, **extra)]))["applied"]
    period = (db, vendor.organization_id, vendor.id, "987", date(2026, 10, 1), TODAY)
    detail = await load_campaign_detail(*period)
    for metric in (detail.totals, detail.products[0], detail.keywords[0]):
        assert (metric.spend, metric.sales, metric.clicks, metric.orders) == (Decimal("400.25"), Decimal("2101.31"), 724, 61)
        assert round(metric.roas, 2) == Decimal("5.25")
    for n in (7, 14, 30):
        history = await load_campaign_history(*period[:4], DAY - timedelta(days=n-1), DAY,
                                              CampaignProductSelection(asin=ASIN))
        assert len(history) == 1 and history[0].orders == 61
    record = await db.scalar(select(AdvertisingMetricsByAsin).where(AdvertisingMetricsByAsin.account_id == vendor.id))
    record.attributed_orders_14d = record.attributed_sales_14d = None
    await db.flush()
    report = await audit(db, vendor, DAY, DAY, TODAY)
    assert plan(report, "sp_advertised_product", 3) == [[DAY, DAY]]
    assert plan(report, "sp_campaigns", 3) == []
    assert (await load_campaign_detail(*period)).products[0].sales is None
    with pytest.raises(ValueError, match="attribution"):
        await apply(db, vendor, "sp_campaigns", [dict(row, window="7d")])


@pytest.mark.asyncio
async def test_spend_gaps_are_not_retail_and_partial_overlap_is_explicit(scope):
    db, seller, _ = scope
    first = date(2026, 1, 1)
    last = date(2026, 12, 14)
    days = span(first, last)
    observed = days - span(first, date(2026, 4, 27)) - span(date(2026, 8, 12), date(2026, 10, 31))
    assert len(observed) == 150
    lo, hi = horizons(seller, "sp_campaigns", TODAY)
    evidence = partition(days, observed, set(), lo, hi)
    assert evidence["recoverable"] == [[date(2026, 9, 13), date(2026, 10, 31)]]
    assert evidence["archive"] == [[first, date(2026, 4, 27)], [date(2026, 8, 12), date(2026, 9, 12)]]
    # A synthetic distribution exercises spend and missing spans.
    # No daily amounts or expected totals are imported into the demo or live accounts.
    rows = [dict(date=day, currency="EUR", profile_id="1234", campaign_id=2,
                 campaign_name="Synthetic gaps", window="7d", impressions=80, clicks=1,
                 cost="30.20" if i < 149 else "31.45", sales=0, units=0, orders=0)
            for i, day in enumerate(sorted(observed))]
    await apply(db, seller, "sp_campaigns", rows)
    snapshot = await audit(db, seller, first, last, TODAY)
    assert snapshot["spend"] == Decimal("4531.25") and snapshot["spend_days"] == 150 and snapshot["expected"] == 348
    assert next(s for s in snapshot["sections"] if s["source"] == "sp_campaigns")["observed"] == 150
    values = await AnalyticsService(db).get_ads_vs_organic([seller.id], first, last)
    assert values["summary"]["ad_spend"]["value"] == 4531.25
    assert values["summary"]["total_sales"]["value"] is None
    october = date(2025, 10, 1)
    db.add(SalesData(account_id=seller.id, date=october, asin=DAILY_TOTAL_ASIN, ordered_product_sales=50))
    await db.flush()
    prior = await AnalyticsService(db).get_ads_vs_organic([seller.id], october, date(2025, 10, 31))
    assert prior["summary"]["total_sales"]["value"] == 50 and prior["summary"]["ad_spend"]["value"] is None
    assert prior["summary"]["organic_sales"]["value"] is None


@pytest.mark.asyncio
async def test_partial_overlap_ratios(scope):
    db, seller, _ = scope
    db.add_all([SalesData(account_id=seller.id, date=day, asin=DAILY_TOTAL_ASIN, currency="EUR",
                          ordered_product_sales=1000, units_ordered=10) for day in (DAY, DAY + timedelta(days=1))])
    await db.flush()
    await apply(db, seller, "sp_campaigns", [dict(date=DAY, currency="EUR", profile_id="1234", campaign_id=1,
                campaign_name="Test", window="7d", impressions=500, clicks=10, cost=60, sales=300, units=3, orders=3)])
    db.add_all([Receipt(account_id=seller.id, report_id=kind, report_type=kind, profile_id="1234",
                        status="completed", start_date=DAY, end_date=DAY) for kind in ("sb_campaigns", "sd_campaigns")])
    await db.flush()
    response = AdsVsOrganicResponse.model_validate(await AnalyticsService(db).get_ads_vs_organic(
        [seller.id], DAY, DAY + timedelta(days=1)))
    assert response.ads_coverage == "partial" and response.retail_coverage == "full"
    assert response.summary.organic_sales.value is None and response.comparable_days == 1
    summary = response.comparable_summary
    assert [getattr(summary, k).value for k in ("ad_share_pct", "organic_share_pct", "tacos", "acos", "roas")] == [30, 70, 6, 20, 5]
    assert summary.total_sales.value == 1000 and response.summary.total_sales.value == 2000


@pytest.mark.asyncio
async def test_hourly_seller_local_dst_and_missing_return_evidence(scope):
    db, seller, vendor = scope
    day = date(2026, 10, 25)
    stamp = datetime(2026, 10, 25, tzinfo=timezone.utc)
    for hour in (0, 1):
        db.add(Order(account_id=seller.id, purchase_date=stamp + timedelta(hours=hour),
                     amazon_order_id=uuid4().hex, order_status="Shipped"))
    await db.flush()
    result = await order_hours(db, [seller, vendor], day, day)
    assert result[2].orders == 2 and result[2].coverage == "partial"
    assert all(r.vendor_purchase_orders is None for r in result)
    await record_interval(db, seller.id, "orders", stamp - timedelta(hours=2), stamp + timedelta(hours=23))
    assert (await order_hours(db, [seller], day, day))[2].coverage == "full"
    po = {"purchaseOrderNumber": "123", "purchaseOrderDate": stamp.isoformat()}
    assert vendor_hour_counts([po, po], ZoneInfo("Europe/Rome"), day, day)[2] == 1
    await record_interval(db, seller.id, "mfn", day, day + timedelta(days=1))
    result = await return_period_metrics(db, [seller.id], day, day)
    assert result.coverage != "full" and result.return_rate is result.total_returns is None
    await record_interval(db, seller.id, "fba", day, day + timedelta(days=1))
    db.add(SalesData(account_id=seller.id, date=day, asin=DAILY_TOTAL_ASIN, units_ordered=12))
    await db.flush()
    result = await return_period_metrics(db, [seller.id], day, day)
    assert result.coverage == "full" and result.return_rate == 0
