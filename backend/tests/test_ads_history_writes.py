"""Regression tests for bounded campaign and advertised-product history upserts."""
from datetime import date, timedelta
from decimal import Decimal
import os
from uuid import uuid4

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingMetricsByAsin
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.services import data_extraction as extraction


@pytest.mark.parametrize("raw,expected", [
    ("9999.99994", Decimal("9999.9999")), ("9999.99996", None), ("-9999.99996", None),
    ("10000", None), ("-20000", None), ("0", Decimal("0.0000")),
])
def test_ratio_must_fit_numeric_8_4_after_rounding(raw, expected):
    service = extraction.DataExtractionService(None)
    assert service._metric_ratio(Decimal(raw), Decimal(1)) == expected


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Requires migrated test PostgreSQL")
@pytest.mark.parametrize("kind,role", [
    ("sp_campaigns", AccountType.VENDOR),
    ("sb_campaigns", AccountType.SELLER),
    ("sp_advertised_product", AccountType.VENDOR),
    ("sd_advertised_product", AccountType.SELLER),
])
async def test_bulk_writes_preserve_windows_and_source_amounts_on_ratio_overflow(monkeypatch, kind, role):
    monkeypatch.setattr(extraction, "ADS_HISTORY_WRITE_ROWS", 2)
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    campaigns = kind.endswith("campaigns")
    model = AdvertisingMetrics if campaigns else AdvertisingMetricsByAsin
    statements = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(f"INSERT INTO {model.__tablename__} "):
            statements.append(statement)

    first = date(2025, 3, 3)
    last = first + timedelta(days=4)
    vendor_sp = role == AccountType.VENDOR and kind.startswith("sp_")
    native = model.attributed_sales_14d if vendor_sp else model.attributed_sales_7d
    other = model.attributed_sales_7d if vendor_sp else model.attributed_sales_14d
    try:
        async with AsyncSession(engine) as db:
            org = Organization(name="Example", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_name="Example", account_type=role,
                                    marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT")
            db.add(account)
            await db.flush()
            campaign = AdvertisingCampaign(account_id=account.id, campaign_id="1", state="enabled",
                                           campaign_type=extraction.ADS_CAMPAIGN_TYPES[kind[:2]])
            db.add(campaign)
            await db.flush()
            service = extraction.DataExtractionService(db)
            scope = account, {"1": campaign.id}

            async def ingest(reset=False):
                rows = []
                for i in range(5):
                    # Both the ROAS and ACoS edge are attainable on small amounts.
                    cost, sales = ("0.01", "125.00") if i == 0 else ("125.50", "1.00")
                    if reset:
                        sales = "0.00"
                    fields = (dict(sales14d=sales, purchases14d=1, unitsSoldClicks14d=1) if vendor_sp
                              else dict(sales=sales, purchases=1, unitsSold=1))
                    item = dict(_reporting_v1=True, date=str(first + timedelta(days=i)), campaignId="1",
                                impressions=200, clicks=3, cost=cost, **fields)
                    if campaigns:
                        rows.append(item)
                    else:
                        # Distinct ad groups roll up to one campaign/product/day.
                        for group in ["g1", "g2"]:
                            rows.append(dict(item, adGroupId=group, advertisedAsin="B000000001",
                                             promotedAsin="B000000001"))
                options = dict(protected_days={first} if reset else set(), bulk=True)
                if campaigns:
                    return await service._process_campaign_report(kind, rows, *scope, **options)
                return await service._process_breakdown_report(
                    kind, rows, *scope, first, last, preserve_unmatched=True, **options,
                )

            query = select(model.cost, native, other, model.acos, model.roas).where(
                model.campaign_id == campaign.id).order_by(model.date)
            assert await ingest() == 5
            assert len(statements) == 3  # 2 + 2 + 1 unique rows
            results = (await db.execute(query)).all()
            scale = 1 if campaigns else 2
            assert len(results) == 5
            assert results[0][:3] == (Decimal("0.01") * scale, Decimal("125.00") * scale, None)
            assert results[0].roas is None and results[0].acos == Decimal("0.0080")
            assert results[1].acos is None and results[1].roas == Decimal("0.0080")
            await db.execute(update(model).where(model.campaign_id == campaign.id).values({other: 37}))
            statements.clear()
            assert await ingest(reset=True) == 4
            assert len(statements) == 2
            revised = (await db.execute(query)).all()
            assert len(revised) == 5
            assert revised[0][1] == Decimal("125.00") * scale
            assert all(row[1] == 0 for row in revised[1:])
            assert all(row[2] == 37 for row in revised)
            await db.rollback()
    finally:
        await engine.dispose()
