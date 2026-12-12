"""Verify trend reads, scheduled alerts and digest output with real PostgreSQL observations."""

import os
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.alert import Alert, AlertRule
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.inventory import InventoryData
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.user import Organization, OrganizationMember, User
from app.services.alert_check_service import check_alerts_once, send_daily_digests_once
from app.services.analytics_service import AnalyticsService
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.notification_service import NotificationService
from app.services.product_trends_service import ProductTrendsService
from app.services.scheduled_report_utils import utcnow


pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")]


@pytest_asyncio.fixture
async def dataset():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            sessions = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
            async with sessions() as db:
                token = uuid4().hex
                org = Organization(name=token, slug=token)
                db.add(org)
                await db.flush()
                seller = AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER,
                                       account_name="Seller & Co", marketplace_country="IT", marketplace_id="it")
                vendor = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR,
                                       account_name="Vendor UK", marketplace_country="UK", marketplace_id="uk")
                db.add_all([seller, vendor])
                await db.commit()
                yield db, sessions, org, seller, vendor
            await transaction.rollback()
    finally:
        await engine.dispose()


def _sale(account, day, value, units, *, asin=DAILY_TOTAL_ASIN, published=True, currency=None):
    row = SalesData(account_id=account.id, date=day, asin=asin)
    if account.account_type == AccountType.VENDOR:
        row.currency = currency or "GBP"
        row.shipped_revenue = value
        row.shipped_units = units
    else:
        row.currency = currency or "EUR"
        row.ordered_product_sales = value
        row.units_ordered = units
        if published and asin == DAILY_TOTAL_ASIN:
            row.asin_report_at = datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc)
    return row


async def test_balanced_calendar_days_and_actual_cover_denominator(dataset):
    db, _, _, seller, _ = dataset
    start = date(2026, 8, 1)
    for offset in range(30):
        day = start + timedelta(days=offset)
        db.add_all([_sale(seller, day, 100, 10), _sale(seller, day, 100, 10, asin="STEADY")])
    db.add(InventoryData(account_id=seller.id, snapshot_date=start + timedelta(days=29), asin="STEADY",
                         afn_fulfillable_quantity=140, mfn_fulfillable_quantity=0))
    await db.flush()
    service = ProductTrendsService(db)
    for length in (1, 7, 15, 30):
        results = await service.get_product_trends(account_ids=[seller.id], start_date=start,
                                                   end_date=start + timedelta(days=length - 1))
        assert results["comparison_window_days"] == length // 2
        if length == 1:
            assert results["products"] == []
            continue
        product, = results["products"]
        assert product["observed_window_days"] == length // 2
        assert product["trend_class"] == "stable"
        assert product["sales_delta_percent"] == 0
        assert product["current_revenue"] == product["previous_revenue"] == 100 * (length // 2)
        if length == 30:
            assert product["inventory_days_of_cover"] == 14
            assert not any("days of cover" in line for line in product["supporting_signals"])


async def test_paired_dates_ignore_provisional_days_and_keep_proven_zero(dataset):
    db, _, _, seller, vendor = dataset
    start = date(2026, 8, 1)
    for i in range(6):
        day = start + timedelta(days=i)
        db.add(_sale(seller, day, 100, 10, published=i != 4))
        if i != 5:  # Zero for this ASIN on an otherwise reported product day.
            db.add(_sale(seller, day, 900 if i == 4 else 100, 10, asin="FIRST"))
        db.add(_sale(seller, day, 100, 10, asin="MIXED"))
        db.add(_sale(vendor, day, 100, 10))
        db.add(_sale(vendor, day, 100, 10, asin="MIXED"))
    await db.flush()
    results = await ProductTrendsService(db).get_product_trends(
        account_ids=[seller.id, vendor.id], start_date=start, end_date=start + timedelta(days=5),
    )
    product, = results["products"]
    assert results["summary"]["incomplete_products"] == 1
    assert results["summary"]["mixed_currency_products"] == 1
    assert product["currency"] == "EUR"
    assert product["observed_window_days"] == 2
    assert (product["previous_revenue"], product["current_revenue"]) == (200, 100)
    assert product["data_quality"] == "low"
    assert [point["revenue"] for point in product["recent_sales"]] == [100, 100, 100, 0]
    assert "2 matched days" in product["supporting_signals"][0]


async def test_reads_cannot_create_or_resolve_alerts_and_jobs_hold_through_gaps(dataset, monkeypatch):
    db, sessions, org, seller, _ = dataset
    end = date.today() - timedelta(days=2)
    start = end - timedelta(days=13)
    for i in range(14):
        day = start + timedelta(days=i)
        amount = 100 if i < 7 else 50
        db.add(_sale(seller, day, amount, 10))
        db.add(_sale(seller, day, amount, 10, asin="DOWN"))
    db.add(Product(account_id=seller.id, asin="DOWN", brand="Focus"))
    await db.commit()
    service = ProductTrendsService(db)
    args = dict(organization_id=org.id, account_ids=[seller.id], start_date=start, end_date=end)
    assert (await service.get_product_trends(**args, brand="Focus"))["products"][0]["trend_class"] == "declining_fast"
    assert (await db.scalars(select(AlertRule).where(AlertRule.organization_id == org.id))).all() == []
    await db.commit()
    monkeypatch.setattr("app.services.alert_check_service._deliver_pending_alerts", AsyncMock(return_value=0))
    assert (await check_alerts_once(sessions))["triggered"] == 1
    alert = (await db.scalars(select(Alert).where(Alert.account_id == seller.id))).one()
    assert alert.asin == "DOWN" and alert.organization_id == org.id
    last_seen = alert.last_seen_at
    await service.get_product_trends(**args, asin="DOWN")
    await service.get_product_trends(**args, brand="Another brand")
    await db.refresh(alert)
    assert alert.last_seen_at == last_seen and alert.resolved_at is None
    day_total = (await db.scalars(select(SalesData).where(
        SalesData.account_id == seller.id, SalesData.asin == DAILY_TOTAL_ASIN, SalesData.date == end,
    ))).one()
    day_total.asin_revision_at = day_total.asin_report_at + timedelta(hours=1)
    await db.commit()
    assert (await check_alerts_once(sessions))["triggered"] == 0
    await db.refresh(alert)
    assert alert.last_seen_at == last_seen and alert.resolved_at is None
    day_total.asin_report_at = day_total.asin_revision_at + timedelta(hours=1)
    for row in (await db.scalars(select(SalesData).where(SalesData.account_id == seller.id))).all():
        row.ordered_product_sales = 100
    await db.commit()
    await check_alerts_once(sessions)
    await db.refresh(alert)
    assert alert.resolved_at


async def test_digest_sends_once_per_opted_in_user_with_native_dates_and_currencies(dataset, monkeypatch):
    db, sessions, org, seller, vendor = dataset
    today = utcnow().date()
    for n in (1, 2, 3):
        user = User(email=f"{uuid4().hex}@example.invalid", hashed_password="unused")
        db.add(user)
        await db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id))
        if n == 3:
            org.settings = {f"notification_prefs_{user.id}": {"daily_digest": False}}
    seller_day = today - timedelta(days=1)
    vendor_day = today - timedelta(days=4)
    db.add_all([
        _sale(seller, seller_day, 125, 8),
        _sale(seller, seller_day - timedelta(days=1), 100, 10),
        _sale(vendor, vendor_day, 50, 3),
        _sale(vendor, vendor_day - timedelta(days=1), 0, 0),
    ])
    await db.commit()
    transport = AsyncMock(return_value=True)
    monkeypatch.setattr(NotificationService, "send_email", transport)
    assert (await send_daily_digests_once(sessions))["sent"] == 2
    assert transport.await_count == 2
    for call in transport.await_args_list:
        html = call.kwargs["html_content"]
        assert "Seller &amp; Co" in html and "Vendor UK" in html
        assert seller_day.strftime("%d/%m/%Y") in html and vendor_day.strftime("%d/%m/%Y") in html
        assert "125,00 €" in html and "50,00 £" in html
        assert "+25,0%" in html and "-20,0%" in html and "+100,0%" not in html


async def test_digest_missing_rows_and_mismatched_currencies_are_not_real_zeroes(dataset):
    db, _, org, seller, vendor = dataset
    today = date(2026, 8, 31)
    db.add_all([
        _sale(seller, today - timedelta(days=2), 1000, 5),
        _sale(vendor, today - timedelta(days=4), 0, 0),
        _sale(vendor, today - timedelta(days=5), 10, 4, currency="EUR"),
    ])
    await db.flush()
    metrics = {row["account_name"]: row for row in await AnalyticsService(db).daily_digest_metrics(org.id, today)}
    assert metrics[seller.account_name]["revenue"] is None
    assert metrics[seller.account_name]["units_change"] is None
    assert metrics[vendor.account_name]["revenue"] == 0
    assert metrics[vendor.account_name]["revenue_change"] is None
    assert metrics[vendor.account_name]["units_change"] == -100
