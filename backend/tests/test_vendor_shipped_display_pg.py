import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import get_dashboard_kpis
from app.api.v1.reports import get_sales_aggregated
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.export_service import ExportService


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_ordered_only_vendor_day_does_not_inflate_shipped_sales_or_coverage():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            vendor = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR,
                                   account_name="Vendor ES", marketplace_id="market", marketplace_country="ES")
            db.add(vendor)
            await db.flush()
            begin, end = date(2026, 5, 1), date(2026, 5, 3)
            for day, shipped, ordered in [(begin, 100, 120), (date(2026, 5, 2), 0, 200), (end, None, 300)]:
                for asin in [DAILY_TOTAL_ASIN, "B00EXAMPLE"]:
                    db.add(SalesData(account_id=vendor.id, date=day, asin=asin, currency="EUR",
                                     shipped_revenue=shipped, shipped_units=None if shipped is None else shipped // 10,
                                     ordered_product_sales=ordered, units_ordered=ordered // 10))
            await db.flush()
            ids = [vendor.id]
            month, = await get_sales_aggregated(None, org, db, begin, end, ids, "month")
            assert (month.total_sales, month.total_units, month.reported_account_days, month.shipped_account_days) == (100, 10, 2, 2)
            dashboard = await get_dashboard_kpis(None, org, db, begin, end, ids, None, None)
            assert (dashboard.total_revenue.value, dashboard.total_units.value) == (100, 10)
            assert dashboard.conversion_rate.unavailable_reason == "vendor_traffic_unsupported"
            # The confirmed zero counts in the daily average, the missing day does not.
            assert dashboard.average_unit_revenue == 10
            assert dashboard.units_per_reporting_day == 5
            unpublished = await get_dashboard_kpis(None, org, db, end, end, ids, None, None)
            assert unpublished.active_asins == 0
            confirmed_zero = await get_dashboard_kpis(None, org, db, end - timedelta(days=1), end - timedelta(days=1), ids, None, None)
            assert confirmed_zero.total_units.value == 0 and confirmed_zero.total_units.change_percent == -100
            assert confirmed_zero.total_revenue.value == 0 and confirmed_zero.total_revenue.change_percent == -100
            assert confirmed_zero.average_unit_revenue is None
            assert confirmed_zero.units_per_reporting_day == 0
            assert unpublished.units_per_reporting_day is None
            # A shipment with only a revenue value cannot supply either denominator.
            db.add(SalesData(account_id=vendor.id, date=end + timedelta(days=1), asin=DAILY_TOTAL_ASIN,
                             shipped_revenue=30, shipped_units=None, currency="EUR"))
            await db.flush()
            missing_units = await get_dashboard_kpis(None, org, db, begin, end + timedelta(days=1), ids, None, None)
            assert missing_units.average_unit_revenue is None and missing_units.units_per_reporting_day is None
            exports = ExportService(db)
            summary = await exports._sales_summary(ids, begin, end)
            assert (summary["revenue"], summary["units"], summary["reported_account_days"]) == (100, 10, 2)
            products = await exports._sales_product_rows(ids, begin, end)
            assert [(r["revenue"], r["units"]) for r in products] == [(100, 10)]
            missing = await exports._sales_summary(ids, end, end)
            assert (missing["revenue"], missing["units"], missing["reported_account_days"]) == (None, None, 0)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_dashboard_conversion_requires_matching_seller_units_and_traffic():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Dashboard", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            seller, other, vendor = [
                AmazonAccount(organization_id=org.id, account_type=kind, account_name=country,
                              marketplace_id=country, marketplace_country=country)
                for kind, country in (
                    (AccountType.SELLER, "IT"), (AccountType.SELLER, "DE"), (AccountType.VENDOR, "FR"),
                )
            ]
            db.add_all([seller, other, vendor])
            await db.flush()
            today = date(2026, 11, 12)
            before = today - timedelta(days=1)
            for account in (seller, other, vendor):
                db.add(Product(account_id=account.id, asin="ONE", brand="Example", category="Shoes"))
            for asin in [DAILY_TOTAL_ASIN, "ONE"]:
                db.add_all([
                    SalesData(account_id=seller.id, date=today, asin=asin, units_ordered=4,
                              browser_sessions=10, mobile_sessions=30),
                    SalesData(account_id=seller.id, date=before, asin=asin, units_ordered=2,
                              browser_sessions=10, mobile_sessions=0),
                    SalesData(account_id=other.id, date=today, asin=asin, units_ordered=6),
                    SalesData(account_id=other.id, date=before, asin=asin, units_ordered=0, browser_sessions=10),
                    SalesData(account_id=vendor.id, date=today, asin=asin, units_ordered=999,
                              shipped_units=50, shipped_revenue=500, browser_sessions=100),
                ])
            await db.flush()
            for brand, category in [(None, None), ("Example", None), (None, "Shoes")]:
                async def dashboard(ids, start=today, end=today):
                    return await get_dashboard_kpis(None, org, db, start, end, ids, brand, category)

                current = (await dashboard([seller.id])).conversion_rate
                assert current.is_available and current.value == 10 and current.previous_value == 20
                assert current.change_percent == -50
                zero = (await dashboard([other.id], before, before)).conversion_rate
                assert zero.is_available and zero.value == 0
                missing = (await dashboard([other.id])).conversion_rate
                assert not missing.is_available and missing.unavailable_reason == "missing_traffic_data"
                assert missing.previous_value == 0 and missing.change_percent is None
                for ids, start in [([seller.id, other.id], today), ([other.id], before)]:
                    partial = (await dashboard(ids, start)).conversion_rate
                    assert not partial.is_available and partial.unavailable_reason == "incomplete_traffic_data"
                mixed = await dashboard(None)
                assert mixed.average_unit_revenue is None and mixed.units_per_reporting_day is None
                assert mixed.total_units.value == 60 and mixed.total_units.change_percent is None
                assert not mixed.conversion_rate.is_available and mixed.conversion_rate.previous_value is None
                assert mixed.conversion_rate.unavailable_reason == "mixed_seller_vendor_traffic"
                assert (await dashboard([vendor.id])).conversion_rate.unavailable_reason == "vendor_traffic_unsupported"
                # A missing Vendor day must not turn a mixed selection into a Seller-only result.
                prior = await dashboard([seller.id, vendor.id], before, before)
                assert not prior.conversion_rate.is_available
                assert prior.conversion_rate.unavailable_reason == "mixed_seller_vendor_traffic"
            db.add(SalesData(account_id=other.id, date=today + timedelta(days=1), asin=DAILY_TOTAL_ASIN,
                             units_ordered=1, browser_sessions=20))
            await db.flush()
            next_day = today + timedelta(days=1)
            recovered = await get_dashboard_kpis(None, org, db, next_day, next_day, [other.id], None, None)
            assert recovered.conversion_rate.value == 5 and recovered.conversion_rate.previous_value is None
            assert recovered.conversion_rate.change_percent is None
            gap = await get_dashboard_kpis(None, org, db, today, next_day, [seller.id], None, None)
            assert gap.units_per_reporting_day == 4
            assert gap.conversion_rate.unavailable_reason == "incomplete_traffic_data"
            for offset, units in [(2, 0), (3, 5)]:
                db.add(SalesData(account_id=other.id, date=today + timedelta(days=offset), asin=DAILY_TOTAL_ASIN,
                                 units_ordered=units, ordered_product_sales=units * 2,
                                 total_order_items=units, browser_sessions=20))
            await db.flush()
            last = today + timedelta(days=3)
            changed = await get_dashboard_kpis(None, org, db, last, last, [other.id], None, None)
            assert changed.conversion_rate.value == 25
            for metric in (changed.total_units, changed.total_orders, changed.total_revenue, changed.conversion_rate):
                assert metric.is_available and metric.previous_value == 0 and metric.change_percent is None
    finally:
        await engine.dispose()
