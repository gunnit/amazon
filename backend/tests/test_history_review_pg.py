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
from app.schemas.analytics import AdsVsOrganicResponse, CampaignKeywordSelection, CampaignProductSelection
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


@pytest.mark.asyncio
async def test_order_changes_exclude_late_cancellations_from_customer_hours(scope):
    from app.services.data_extraction import DataExtractionService

    db, seller, other = scope
    stamp = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
    rows = [Order(account_id=a.id, amazon_order_id=uuid4().hex, purchase_date=stamp, order_status="Pending",
                  marketplace_id=seller.marketplace_id) for a in (seller, seller, other, seller)]
    db.add_all(rows)
    await db.flush()
    def update_for(index, state, market=seller.marketplace_id):
        return {"AmazonOrderId": rows[index].amazon_order_id, "MarketplaceId": market, "OrderStatus": state}
    await DataExtractionService(db)._refresh_order_statuses(seller, [
        update_for(0, "Canceled"), update_for(1, "Shipped", "another-market"), update_for(2, "Shipped"),
        update_for(3, "Shipped"), update_for(3, "Canceled"),
    ])
    assert [row.order_status for row in rows] == ["Canceled", "Pending", "Pending", "Pending"]
    hours = await order_hours(db, [seller], DAY, DAY)
    assert hours[13].orders == 2 and hours[13].coverage == "partial"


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
    with pytest.raises(ValueError, match="order_items do not reconcile"):
        parse_export(export(seller, "seller", [data[0], dict(data[1], order_items=1)]), seller, "seller", TODAY)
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
@pytest.mark.parametrize("label", ["Sponsored Products", "sponsored-products", "sponsored_products", "SP"])
async def test_archive_preserves_existing_campaign_rows_across_format_aliases(scope, label):
    from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics

    db, seller, _ = scope
    campaign = AdvertisingCampaign(account_id=seller.id, campaign_id="987", campaign_type=label, state="enabled")
    db.add(campaign)
    await db.flush()
    db.add(AdvertisingMetrics(campaign_id=campaign.id, date=DAY, impressions=100, clicks=3, cost=2,
                              attributed_sales_7d=8, attributed_units_ordered_7d=1, attributed_orders=1))
    await db.flush()
    scope_fields = dict(date=DAY, currency="EUR", profile_id="1234", window="7d")
    empty = dict(scope_fields, campaign_id="__EMPTY_REPORT__")
    with pytest.raises(ValueError, match="existing advertising keys missing"):
        await apply(db, seller, "sp_campaigns", [empty])
    assert not await db.scalar(select(Receipt).where(Receipt.account_id == seller.id))
    row = dict(scope_fields, campaign_id="987", campaign_name="SP IT", impressions=100,
               clicks=3, cost=2, sales=8, units=1, orders=1)
    assert (await apply(db, seller, "sp_campaigns", [row]))["applied"]
    assert await db.scalar(select(func.count()).select_from(AdvertisingMetrics).where(
        AdvertisingMetrics.campaign_id == campaign.id)) == 1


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
    with pytest.raises(ValueError, match="conflicting advertising value"):
        await apply(db, vendor, "sp_advertised_product", [dict(row, asin=ASIN, sales7d=1)])
    record.attributed_orders = None
    await db.flush()
    await apply(db, vendor, "sp_advertised_product", [dict(row, asin=ASIN, campaign_name="SP IT updated")])
    assert (record.attributed_orders, record.attributed_orders_14d) == (22, 61)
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
    assert evidence["recoverable"] == [[first, date(2026, 4, 27)], [date(2026, 8, 12), date(2026, 10, 31)]]
    assert evidence["archive"] == []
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
    assert plan(snapshot, "sp_campaigns", 2) == evidence["recoverable"]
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
    for kind in ("sb_campaigns", "sd_campaigns"):
        confirmed = await apply(db, seller, kind, [dict(date=DAY, currency="EUR", profile_id="1234",
                                campaign_id="__EMPTY_REPORT__", window="native")])
        assert confirmed["empty_days"] == 1
    await db.flush()
    response = AdsVsOrganicResponse.model_validate(await AnalyticsService(db).get_ads_vs_organic(
        [seller.id], DAY, DAY + timedelta(days=1)))
    assert response.ads_coverage == "partial" and response.retail_coverage == "full"
    assert response.summary.organic_sales.value is None and response.comparable_days == 1
    summary = response.comparable_summary
    assert [getattr(summary, k).value for k in ("ad_share_pct", "organic_share_pct", "tacos", "acos", "roas")] == [30, 70, 6, 20, 5]
    assert summary.total_sales.value == 1000 and response.summary.total_sales.value == 2000


@pytest.mark.asyncio
async def test_vendor_product_sku_and_attribution_are_scoped_and_consistent(scope):
    from app.api.v1.analytics import _product_performance_page, get_advertising_insights
    from app.models.catalog_monitor import ListingContentVersion

    db, seller, vendor = scope
    stamp = datetime(2026, 11, 12, tzinfo=timezone.utc)
    product = Product(account_id=vendor.id, asin=ASIN, title="Vendor item")
    db.add_all([product, SalesData(account_id=vendor.id, date=DAY, asin=ASIN, currency="EUR",
                                  shipped_revenue=100, shipped_units=5)])
    for account, sku, days in [(seller, "OTHER", 3), (vendor, "OLD", 1), (vendor, "MT-42", 2)]:
        db.add(ListingContentVersion(account_id=account.id, asin=ASIN, content_hash=sku,
                                     content={"sku": sku}, last_seen_at=stamp + timedelta(days=days)))
    await db.flush()
    row = dict(date=DAY, currency="EUR", profile_id="1234", campaign_id="987", campaign_name="SP IT",
               window="14d", impressions=250, clicks=35, cost=10, sales=40, units=5, orders=3,
               sales7d=15, units7d=2, orders7d=1, asin=ASIN)
    await apply(db, vendor, "sp_advertised_product", [row, dict(row, asin="B0TEST0002", cost=20, sales=90)])
    org = await db.get(Organization, vendor.organization_id)
    ads = await get_advertising_insights(None, org, db, DAY, DAY, [vendor.id], ASIN.lower())
    assert (ads.total_spend, ads.total_sales, ads.total_orders, ads.overall_roas) == (10, 40, 3, 4)
    assert ads.ads_data_from == ads.ads_data_until == DAY
    assert len(ads.campaigns) == 1 and ads.campaigns[0]["orders"] == 3
    assert ads.campaigns[0]["sales"] == 40

    async def page(search=None):
        return await _product_performance_page(db, vendor.organization_id, DAY, DAY, [vendor.id],
                                               0, 10, "revenue", "desc", search, None)

    results = await page("mt-42")
    assert results.vendor_only and results.total == 1
    item, = results.items
    assert item.sku == "MT-42" and item.total_orders is None
    assert (item.ad_spend, item.ad_sales, item.ad_orders, item.acos, item.roas) == (10, 40, 3, 25, 4)
    assert (await page("OTHER")).total == (await page("OLD")).total == 0
    assert (await audit(db, vendor, DAY, DAY, TODAY))["missing_sku"] == 0
    product.sku = "VERIFIED"
    metric = await db.scalar(select(AdvertisingMetricsByAsin).where(
        AdvertisingMetricsByAsin.account_id == vendor.id, AdvertisingMetricsByAsin.asin == ASIN))
    metric.attributed_orders_14d = None
    await db.flush()
    item, = (await page()).items
    assert item.sku == "VERIFIED" and item.ad_orders is None and item.roas == 4


@pytest.mark.asyncio
async def test_vendor_po_lookup_requires_verified_party_and_excludes_conflicts(scope, monkeypatch):
    from time import monotonic
    from fastapi import HTTPException
    from app.api.v1.analytics import get_vendor_po_identifiers, _product_performance_page
    from app.config import settings
    from app.models.catalog_monitor import CatalogApiCapability

    db, seller, vendor = scope
    org = await db.get(Organization, vendor.organization_id)
    vendor.sp_api_refresh_token_encrypted = "test"
    calls = []

    def order(code, pairs):
        return {"orderDetails": {"sellingParty": {"partyId": code}, "items": [
            {"amazonProductIdentifier": f"B0TEST{i:04d}", "vendorProductIdentifier": sku} for i, sku in pairs
        ]}}

    class ReadOnly:
        def __init__(self, credentials, market, account_type):
            assert account_type == "vendor" and market.marketplace_id == vendor.marketplace_id

        def get_vendor_purchase_orders(self, start, end, *, deadline):
            calls.append((start, end))
            assert (end - start).days == 59 and 0 < deadline - monotonic() <= 12
            return [order("OTHER", [(1, "MISMATCH"), (8, "WRONG")]),
                    order("OWN", [(1, "OK"), (1, "OK"), (2, "X"), (2, "Y"), (3, "REUSED"),
                                  (10, "reused"), (4, "CAT"), (5, "OLD"), (6, "CONFLICT"),
                                  (7, "N/A"), (11, "OUTSIDE")])]

    monkeypatch.setattr("app.core.amazon.credentials.resolve_credentials", lambda *_: {})
    monkeypatch.setattr("app.core.amazon.sp_api_client.SPAPIClient", ReadOnly)
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", None)
    products = [Product(account_id=vendor.id, asin=f"B0TEST{i:04d}", sku="CAT" if i == 5 else None)
                for i in range(1, 9)]
    db.add_all(products)
    db.add(SalesData(account_id=vendor.id, asin="B0TEST0006", date=DAY, sku="HISTORY",
                     currency="EUR", shipped_revenue=100, shipped_units=5))
    await db.flush()

    async def check_unavailable(account_id=vendor.id, status=409):
        with pytest.raises(HTTPException) as exc:
            await get_vendor_po_identifiers(None, org, db, account_id)
        assert exc.value.status_code == status

    await check_unavailable()
    await check_unavailable(seller.id)
    await check_unavailable(uuid4(), 404)
    db.add(CatalogApiCapability(account_id=vendor.id, vendor_code="OWN", results={}))
    vendor.marketplace_country = "DE"
    await db.flush()
    await check_unavailable()
    vendor.marketplace_country = "IT"
    await db.flush()
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", "simulated")
    await check_unavailable()
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", None)
    page = await _product_performance_page(db, org.id, DAY, DAY, [vendor.id],
                                           0, 10, "revenue", "desc", None, None)
    assert page.vendor_po_available and not calls
    result = await get_vendor_po_identifiers(None, org, db, vendor.id)
    assert result["identifiers"] == {ASIN: "OK"}
    assert products[0].sku is None and products[4].sku == "CAT"
    db.add(CatalogApiCapability(account_id=seller.id, vendor_code="OWN", results={}))
    await db.flush()
    await check_unavailable()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_historical_sku_requires_one_unambiguous_identifier_in_the_same_account(scope):
    from app.api.v1.analytics import _product_performance_page
    from app.models.catalog_monitor import ListingContentVersion

    db, seller, vendor = scope
    identifiers = [
        [" H-1 ", "H-1"], ["H-2", "H-3"], ["__DAILY_TOTAL__"], ["N/A"],
        ["B0TEST0005"], ["B0OTHER111"], ["H-4"], ["H-4"], ["H-5"], ["H-6"], ["H-7"], [None],
    ]
    for i, series in enumerate(identifiers, 1):
        asin = f"B0TEST{i:04d}"
        db.add(Product(account_id=vendor.id, asin=asin, title="Example", sku="H-5" if i == 10 else None))
        if i == 11:
            db.add(ListingContentVersion(account_id=vendor.id, asin=asin, content_hash="live", content={"sku": "LIVE"}))
        for days, sku in enumerate(series):
            db.add(SalesData(account_id=vendor.id, asin=asin, date=DAY - timedelta(days=days), sku=sku,
                             shipped_units=1, shipped_revenue=10, currency="EUR"))
    db.add(SalesData(account_id=seller.id, date=DAY, asin="B0TEST0012", sku="H-1"))
    await db.flush()
    result = await _product_performance_page(db, vendor.organization_id, DAY, DAY, [vendor.id],
                                             0, 20, "revenue", "desc", None, None)
    assert result.total == len(identifiers)
    assert {p.asin: (p.sku, p.historical_sku) for p in result.items if p.sku} == {
        "B0TEST0001": ("H-1", True), "B0TEST0010": ("H-5", False), "B0TEST0011": ("LIVE", False),
    }


@pytest.mark.asyncio
async def test_missing_catalog_sku_uses_consistent_account_history_and_is_searchable(scope):
    from app.api.v1.analytics import _product_performance_page
    from app.models.catalog_monitor import ListingContentVersion
    from app.models.inventory import InventoryData
    from app.models.order import OrderItem
    from app.models.returns_data import ReturnData

    db, seller, other = scope
    # Sold items can predate the first catalog scan. Three sources agree
    # for the first item, disagree for the second and only orders know the third.
    order = Order(account_id=seller.id, amazon_order_id=uuid4().hex,
                  purchase_date=datetime(2026, 11, 1, tzinfo=timezone.utc),
                  marketplace_id=seller.marketplace_id, order_status="Shipped")
    db.add(order)
    await db.flush()
    for i in range(1, 8):
        asin = f"B0TEST{i:04d}"
        db.add(SalesData(account_id=seller.id, date=DAY, asin=asin, currency="EUR",
                         units_ordered=1, ordered_product_sales=10))
        if i <= 3:
            db.add(OrderItem(order_id=order.id, asin=asin, sku=f" ORD-{i} "))
        if i in (1, 2, 4):
            db.add(InventoryData(account_id=seller.id, snapshot_date=DAY, asin=asin,
                                 sku="OTHER" if i == 2 else f"ORD-{i}"))
        if i in (1, 5):
            db.add(ReturnData(account_id=seller.id, return_date=DAY, asin=asin, sku=f"ORD-{i}"))
        if i == 6:
            db.add(ListingContentVersion(account_id=seller.id, asin=asin, content_hash="v1", content={"sku": "ORD-6"}))
        if i == 7:
            db.add(OrderItem(order_id=order.id, asin=asin, sku="ORD-7"))
            db.add(ListingContentVersion(account_id=seller.id, asin="B0OTHER111", content_hash="v2",
                                         content={"sku": "ord-7"}))
    db.add(InventoryData(account_id=other.id, snapshot_date=DAY, asin=ASIN, sku="OTHER-ACCOUNT"))
    await db.flush()

    async def page(ids, search=None):
        return await _product_performance_page(db, seller.organization_id, DAY, DAY, ids,
                                               0, 20, "revenue", "desc", search, None)

    result = await page([seller.id])
    assert result.total == 7
    assert {p.asin: p.sku for p in result.items if p.historical_sku} == {
        f"B0TEST{i:04d}": f"ORD-{i}" for i in (1, 3, 4, 5, 6)
    }
    assert (await page([seller.id], "ord-3")).items[0].asin == "B0TEST0003"
    assert (await page([seller.id], "ord-2")).total == 0
    assert (await page([seller.id, other.id], "ord-3")).total == 0
    assert not await db.scalar(select(Product).where(Product.account_id == seller.id))


@pytest.mark.asyncio
async def test_legacy_native_orders_prompt_only_matching_format_repair(scope):
    from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics

    db, _, vendor = scope
    row = dict(date=DAY, currency="EUR", profile_id="1234", campaign_id="765", campaign_name="SB IT",
               window="native", impressions=250, clicks=35, cost=10, sales=40, units=5, orders=3)
    await apply(db, vendor, "sb_campaigns", [row])
    assert not plan(await audit(db, vendor, DAY, DAY, TODAY), "sb_campaigns", 1)
    metric = await db.scalar(select(AdvertisingMetrics).join(
        AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id
    ).where(AdvertisingCampaign.account_id == vendor.id))
    metric.attributed_orders = None
    await db.flush()
    report = await audit(db, vendor, DAY, DAY, TODAY)
    assert plan(report, "sb_campaigns", 1) == [[DAY, DAY]]
    missing = {s["source"] for s in report["sections"] if s["missing_conversions"]}
    assert missing == {"sb_campaigns"}


@pytest.mark.asyncio
async def test_hourly_seller_absence_does_not_hide_reported_vendor_orders(scope, monkeypatch):
    from unittest.mock import AsyncMock
    db, seller, vendor = scope
    monkeypatch.setattr("app.services.order_hours.vendor_hours", AsyncMock(return_value=[1] + [0] * 23))
    result = await order_hours(db, [seller, vendor], DAY, DAY)
    assert result[0].vendor_purchase_orders == 1 and result[0].coverage == "partial"
    assert all(r.orders is None for r in result)
    assert (await order_hours(db, [vendor], DAY, DAY))[0].coverage == "full"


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
    sections = {s["source"]: s for s in (await audit(db, seller, day, day, TODAY))["sections"]}
    assert sections["orders"]["observed"] == 1 and sections["returns"]["observed"] == 0
    assert plan({"sections": list(sections.values()), "kind": "seller"}, "returns", 1) == [[day, day]]
    result = await return_period_metrics(db, [seller.id], day, day)
    assert result.coverage != "full" and result.return_rate is result.total_returns is None
    await record_interval(db, seller.id, "fba", day, day + timedelta(days=1))
    db.add(SalesData(account_id=seller.id, date=day, asin=DAILY_TOTAL_ASIN, units_ordered=12))
    await db.flush()
    result = await return_period_metrics(db, [seller.id], day, day)
    assert result.coverage == "full" and result.return_rate == 0


@pytest.mark.asyncio
async def test_vendor_return_replay_is_pending_in_coverage_and_archive(scope):
    from app.models.vendor_sales_report import RETURN_REPLAY_STATUS, VendorSalesReportRequest

    db, _, vendor = scope
    db.add(VendorSalesReportRequest(
        account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id="replay",
        start_date=DAY, end_date=DAY, distributor_view="SOURCING", status=RETURN_REPLAY_STATUS,
    ))
    await db.flush()
    report = await audit(db, vendor, DAY, DAY, today=TODAY)
    sections = {section["source"]: section for section in report["sections"]}
    for source in ("retail", "asin"):
        assert sections[source]["pending"] == 1
        assert sections[source]["recoverable"] == []
    with pytest.raises(ValueError, match="Vendor report is pending"):
        await apply(db, vendor, "vendor_sourcing", [
            dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN, sales=120, units=4)
        ])


@pytest.mark.asyncio
async def test_history_uses_only_its_own_linked_ads_profile(scope, monkeypatch):
    from app.config import settings

    db, seller, _ = scope
    monkeypatch.setattr(settings, "AMAZON_ADS_PROFILE_ID", "1234")
    db.add(Receipt(account_id=seller.id, profile_id="1234", report_id="empty", report_type="sp_campaigns",
                   start_date=DAY, end_date=DAY, status="completed"))
    await db.flush()

    async def coverage():
        report = await audit(db, seller, DAY, DAY, TODAY)
        section = next(s for s in report["sections"] if s["source"] == "sp_campaigns")
        return report["ads_connected"], section["observed"]

    assert await coverage() == (False, 1)
    seller.advertising_refresh_token_encrypted = "synthetic"
    assert await coverage() == (True, 1)
    seller.advertising_profile_id = None
    assert await coverage() == (False, 0)
    seller.advertising_profile_id = "5678"
    assert await coverage() == (True, 0)


@pytest.mark.asyncio
async def test_verified_inactive_campaign_days_do_not_reopen_legacy_order_gaps(scope):
    from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics

    db, seller, _ = scope
    stamp = datetime(2026, 12, 12, tzinfo=timezone.utc)
    fields = {f"attributed_{name}_{n}d": 0 for n in (1, 7, 14, 30) for name in ("sales", "units_ordered")}
    campaign = AdvertisingCampaign(account_id=seller.id, campaign_id="123", campaign_type="sponsoredProducts",
                                   state="paused")
    db.add(campaign)
    await db.flush()
    inactive = AdvertisingMetrics(campaign_id=campaign.id, date=DAY, created_at=stamp,
                                  impressions=0, clicks=0, cost=0, **fields)
    receipt = Receipt(account_id=seller.id, profile_id="1234", report_id="legacy", report_type="sp_campaigns",
                      start_date=DAY, end_date=DAY, status="completed", requested_at=stamp + timedelta(days=1))
    db.add_all([inactive, receipt])

    async def counts():
        await db.flush()
        data = await audit(db, seller, DAY, DAY, TODAY)
        section = next(s for s in data["sections"] if s["source"] == "sp_campaigns")
        return section["observed"], section["missing_conversions"]

    assert await counts() == (0, 1)
    receipt.report_id = "history:sp_campaigns:example"
    receipt.status = "pending"
    assert await counts() == (0, 1)
    receipt.status = "completed"
    receipt.profile_id = "other"
    assert await counts() == (0, 1)
    receipt.profile_id = "1234"
    receipt.requested_at = stamp - timedelta(hours=1)
    assert await counts() == (0, 1)
    receipt.requested_at = stamp + timedelta(hours=1)
    assert await counts() == (1, 0)
    assert inactive.attributed_orders is None and inactive.attributed_orders_14d is None
    for field, value in [("impressions", 1), ("clicks", 1), ("cost", 1), ("attributed_sales_30d", 3),
                         ("attributed_units_ordered_1d", 2), ("attributed_sales_7d", None),
                         ("attributed_orders_14d", 1)]:
        previous = getattr(inactive, field)
        setattr(inactive, field, value)
        assert await counts() == (0, 1), field
        setattr(inactive, field, previous)
    assert await counts() == (1, 0)
    child = AdvertisingMetricsByAsin(account_id=seller.id, campaign_id=campaign.id, date=DAY, asin=ASIN, clicks=1)
    db.add(child)
    assert await counts() == (0, 1)
    await db.delete(child)
    assert await counts() == (1, 0)
    # A second active campaign with a real gap on the same date must still be flagged.
    other = AdvertisingCampaign(account_id=seller.id, campaign_id="456", campaign_type="sponsoredProducts",
                                state="enabled")
    db.add(other)
    await db.flush()
    db.add(AdvertisingMetrics(campaign_id=other.id, date=DAY, created_at=stamp, clicks=1, **fields))
    assert await counts() == (0, 1)


@pytest.mark.asyncio
async def test_queued_ads_history_reserves_exact_sources_without_hiding_completed_days(scope):
    from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics
    from app.models.ads_history import AdsHistoryBatch

    db, seller, vendor = scope
    one = timedelta(days=1)
    seller.advertising_refresh_token_encrypted = "synthetic"
    member = [str(seller.id), seller.advertising_profile_id, "IT", "seller", seller.marketplace_id]
    org = Organization(name="Test", slug=uuid4().hex)
    db.add(org)
    await db.flush()

    def batch(source, status, binding=member, org_id=seller.organization_id):
        return AdsHistoryBatch(organization_id=org_id, members=[binding], fingerprint=uuid4().hex,
                               source=source, start_date=DAY - one, end_date=DAY + one, status=status)

    db.add_all([
        batch("campaigns", "queued"),
        batch("sp_keyword_targeting", "waiting"),
        batch("sb_keyword_targeting", "completed"),
        batch("sb_keyword_targeting", "failed"),
        batch("sp_advertised_product", "queued", [member[0], "old", *member[2:]]),
        batch("sp_advertised_product", "waiting", org_id=org.id),
        batch("sd_advertised_product", "waiting", [*member[:4], "another-market"]),
        Receipt(account_id=seller.id, profile_id=seller.advertising_profile_id, report_id="completed",
                report_type="sp_campaigns", start_date=DAY, end_date=DAY + one, status="completed"),
    ])
    campaign = AdvertisingCampaign(account_id=seller.id, campaign_id="123", campaign_type="sponsoredProducts", state="enabled")
    db.add(campaign)
    await db.flush()
    db.add(AdvertisingMetrics(campaign_id=campaign.id, date=DAY + one, cost=1,
                              attributed_sales_7d=0, attributed_units_ordered_7d=0, attributed_orders=None))
    await db.flush()
    snapshot = await audit(db, seller, DAY, DAY + 2 * one, TODAY)
    sections = {row["source"]: row for row in snapshot["sections"]}
    assert (sections["sp_campaigns"]["pending"], sections["sp_campaigns"]["observed"]) == (1, 1)
    assert sections["sp_campaigns"]["missing_conversions"] == 1
    for source in ("sb_campaigns", "sd_campaigns", "sp_keyword_targeting"):
        assert sections[source]["pending"] == 2
    for source in ("sp_campaigns", "sb_campaigns", "sd_campaigns", "sp_keyword_targeting"):
        assert plan(snapshot, source, 1) == [[DAY + 2 * one, DAY + 2 * one]]
    for source in ("sb_keyword_targeting", "sp_advertised_product", "sd_advertised_product"):
        assert sections[source]["pending"] == 0
    other = await audit(db, vendor, DAY, DAY + one, TODAY)
    assert all(s["pending"] == 0 for s in other["sections"])

    empty = dict(date=DAY + one, currency="EUR", profile_id="1234", campaign_id="__EMPTY_REPORT__", window="native")
    with pytest.raises(ValueError, match="pending"):
        await apply(db, seller, "sb_campaigns", [empty])
    assert (await apply(db, seller, "sb_keyword_targeting", [empty]))["applied"]
    assert (await apply(db, seller, "sb_campaigns", [dict(empty, date=DAY + 2 * one)]))["applied"]


@pytest.mark.asyncio
async def test_protect_pending_and_verified_empty_days(scope):
    db, seller, vendor = scope
    row = dict(date=DAY, currency="EUR", profile_id="1234", campaign_id="2", campaign_name="Synthetic",
               window="7d", impressions=10, clicks=1, cost=1, sales=2, units=1, orders=1)
    receipt = Receipt(account_id=seller.id, report_id="src", report_type="sp_campaigns", profile_id="1234",
                      status="pending", start_date=DAY, end_date=DAY)
    db.add(receipt)
    await db.flush()
    with pytest.raises(ValueError, match="pending"):
        await apply(db, seller, "sp_campaigns", [row])
    receipt.status = "completed"
    await db.flush()
    with pytest.raises(ValueError, match="verified"):
        await apply(db, seller, "sp_campaigns", [row])
    from app.models.vendor_sales_report import VendorSalesReportRequest
    pending = VendorSalesReportRequest(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id="src",
                                       start_date=DAY, end_date=DAY, distributor_view="SOURCING")
    db.add(pending)
    await db.flush()
    with pytest.raises(ValueError, match="Vendor report is pending"):
        await apply(db, vendor, "vendor_sourcing", [dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN, sales=120, units=4)])
    pending.status = "failed"
    await db.flush()
    # Vendor totals alone must not qualify missing ASINs as measured zero.
    await apply(db, vendor, "vendor_sourcing", [dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN, sales=120, units=4)])
    service = AnalyticsService(db)
    assert (await service.retail_period_day_counts([vendor.id], DAY, DAY, DAY, by_asin=True))[0] == 0
    assert (await service.retail_period_day_counts([vendor.id], DAY, DAY, DAY, by_asin=False))[0] == 1


@pytest.mark.asyncio
async def test_history_import_rejects_demo_before_accessing_data(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", "demo")
    with pytest.raises(ValueError, match="disabled"):
        await import_archive(None, None, "sp_campaigns", b"")


@pytest.mark.asyncio
async def test_proof_and_money_match_the_marketplace_and_vendor_children(scope):
    db, seller, vendor = scope
    vendor_child = SalesData(account_id=vendor.id, date=DAY, asin=ASIN, currency="EUR",
                             shipped_revenue=150, shipped_units=3)
    db.add_all([vendor_child, SalesData(account_id=seller.id, date=DAY, asin=ASIN,
                                        currency="GBP", ordered_product_sales=120, units_ordered=1),
                SalesData(account_id=seller.id, date=DAY, asin=DAILY_TOTAL_ASIN, currency="EUR",
                          ordered_product_sales=120, units_ordered=1, asin_report_at=datetime.now(timezone.utc))])
    await db.flush()
    with pytest.raises(ValueError, match="existing ASIN"):
        await apply(db, vendor, "vendor_sourcing", [dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN,
                                                         sales=100, units=3)])
    await apply(db, vendor, "vendor_sourcing", [dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN,
                                                     sales=150, units=3)])
    assert (await audit(db, vendor, DAY, DAY, TODAY))["sections"][1]["observed"] == 1
    vendor_child.shipped_units = 1
    await db.flush()
    assert (await audit(db, vendor, DAY, DAY, TODAY))["sections"][1]["observed"] == 0
    assert (await audit(db, seller, DAY, DAY, TODAY))["sections"][1]["observed"] == 0
    by_product = await AnalyticsService(db).get_ads_vs_organic([seller.id], DAY, DAY, asin=ASIN)
    assert by_product["retail_coverage"] == "none"
    assert by_product["summary"]["total_sales"]["value"] is None


@pytest.mark.asyncio
async def test_november_italy_breakdowns_reconcile_without_double_counting(scope):
    """Use synthetic totals and redistribute them by day and target."""
    db, _, vendor = scope
    amounts = dict(impressions=103217, clicks=724, cost=40025, sales=210131,
                   orders=61, units=65, sales7d=150000, orders7d=22, units7d=24)
    def distribute(amount, n, index):
        share, remainder = divmod(amount, n)
        return share + int(index < remainder)
    for source, width in (("sp_campaigns", 1), ("sp_advertised_product", 3), ("sp_keyword_targeting", 14)):
        rows = []
        for n in range(30):
            for i in range(width):
                data = {}
                for field, amount in amounts.items():
                    value = distribute(distribute(amount, 30, n), width, i)
                    data[field] = Decimal(value) / 100 if field in ("sales", "cost", "sales7d") else value
                if width == 3:
                    data["asin"] = f"B0TEST{i + 1:04d}"
                elif width == 14:
                    data.update(keyword=f"test {i // 2}", match_type="EXACT" if i % 2 == 0 else "BROAD")
                rows.append(dict(date=date(2026, 11, n + 1), currency="EUR", profile_id="1234", campaign_id="987",
                                 campaign_name="Synthetic campaign breakdown", window="14d", **data))
        await apply(db, vendor, source, rows)
    scope_args = (db, vendor.organization_id, vendor.id, "987")
    last = date(2026, 11, 30)
    for start, end in [(date(2026, 11, 1), last), (date(2026, 10, 1), TODAY)]:
        detail = await load_campaign_detail(*scope_args, start, end)
        assert [len(detail.products), len(detail.keywords), len(detail.daily)] == [3, 14, 30]
        assert round(detail.totals.roas, 2) == Decimal("5.25")
        for group in (detail.daily, detail.products, detail.keywords):
            for key, expected in (("sales", Decimal("2101.31")), ("spend", Decimal("400.25")), ("clicks", 724),
                                  ("orders", 61), ("units", 65)):
                assert sum(getattr(item, key) for item in group) == getattr(detail.totals, key) == expected
    for n in (7, 14, 30):
        for selected in (CampaignProductSelection(asin=ASIN), CampaignKeywordSelection(keyword="test 0", match_type="EXACT")):
            daily = await load_campaign_history(*scope_args, last - timedelta(days=n-1), last, selected)
            assert len(daily) == n and daily[-1].date == last


@pytest.mark.asyncio
async def test_history_admin_api_uses_real_role_checks_and_rollback(scope, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api.deps import get_current_user, get_db
    from app.api.v1.history import router
    from app.config import settings
    from app.models.user import User, UserRole, OrganizationMember

    db, seller, _ = scope
    user = User(email=f"{uuid4().hex}@example.test", hashed_password="invalid")
    db.add(user)
    await db.flush()
    role = OrganizationMember(user_id=user.id, organization_id=seller.organization_id, role=UserRole.MEMBER)
    db.add(role)
    await db.flush()
    app = FastAPI()
    app.include_router(router, prefix="/history")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    path = f"/history/{seller.id}/archive"
    file = export(seller, "seller", [dict(date=DAY, currency="EUR", asin=DAILY_TOTAL_ASIN, sales=50,
                                          units=3, order_items=3)])
    params = {"source": "seller"}
    query = {"account_ids": str(seller.id), "start": str(DAY), "end": str(DAY)}
    req = dict(files={"file": ("file.csv", file, "text/csv")}, params=params)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
        async def observed():
            response = await api.get("/history/coverage", params=query)
            assert response.status_code == 200 and len(response.json()) == 1
            return response.json()[0]["sections"][0]["observed"]

        assert await observed() == 0
        assert (await api.get(path)).status_code == 403
        assert (await api.post(path, **req)).status_code == 403
        recovery = f"/history/{seller.id}/recover"
        window = dict(source="retail", start=str(DAY), end=str(DAY))
        assert (await api.post(recovery, params=window)).status_code == 403
        role.role = UserRole.ADMIN
        await db.flush()
        assert (await api.get(f"/history/{uuid4()}/archive")).status_code == 404
        assert (await api.get(path)).json()["seller"] == columns("seller")
        preview = await api.post(path, **req)
        assert not preview.json()["applied"] and await observed() == 0
        params["confirm"] = preview.json()["sha256"]
        assert (await api.post(path, **req)).json()["applied"]
        assert await observed() == 1
        assert (await api.post(recovery, params=window)).status_code == 409
        monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", "demo")
        assert (await api.post(path, **req)).status_code == 403
        assert (await api.post(recovery, params=window)).status_code == 403


@pytest.mark.asyncio
async def test_spend_by_month_respects_profile_boundaries_and_partial_periods(scope):
    from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics

    db, seller, other = scope
    first, last = date(2026, 9, 30), date(2026, 10, 2)
    for account, kind, cost in [(seller, "Sponsored Products", "25.10"), (seller, "sp", "4.90"),
                                (seller, "SB", "20.01"), (other, "SD", "999.00")]:
        campaign = AdvertisingCampaign(account_id=account.id, campaign_type=kind, campaign_id=uuid4().hex, state="enabled")
        db.add(campaign)
        await db.flush()
        db.add(AdvertisingMetrics(campaign_id=campaign.id, date=first, cost=Decimal(cost),
                                  attributed_orders=1, attributed_sales_7d=Decimal("21")))
    for src in ("sp_campaigns", "sb_campaigns", "sd_campaigns"):
        db.add(Receipt(account_id=seller.id, profile_id=seller.advertising_profile_id,
                       report_type=src, report_id=uuid4().hex, start_date=first,
                       end_date=last if src != "sd_campaigns" else first, status="completed"))
    db.add(Receipt(account_id=seller.id, profile_id="previous", report_type="sd_campaigns",
                   report_id=uuid4().hex, start_date=first, end_date=last, status="completed"))
    await db.flush()
    result = await audit(db, seller, first, last)
    assert result["spend"] == Decimal("50.01") and result["spend_days"] == 1
    sept, oct_ = result["spend_months"]
    assert sept == dict(start=first, end=first, verified=1,
                        amounts={"sp": Decimal("30.00"), "sb": Decimal("20.01"), "sd": 0})
    assert oct_ == dict(start=date(2026, 10, 1), end=last, verified=0, amounts={})
    assert (await audit(db, seller, last, last))["spend"] is None
