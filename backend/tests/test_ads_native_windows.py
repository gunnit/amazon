"""Verify native Ads attribution against actual inserts and conflicting updates."""
from datetime import date
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import Column, MetaData, Table, Uuid, create_engine, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.exceptions import AmazonAPIError
from app.models.advertising import (
    AdvertisingCampaign, AdvertisingKeywordMetrics, AdvertisingMetrics, AdvertisingMetricsByAsin,
)
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.services.data_extraction import ADS_CAMPAIGN_TYPES, DataExtractionService


DAY = date(2026, 12, 10)
MODELS = {
    "campaigns": AdvertisingMetrics,
    "keyword_targeting": AdvertisingKeywordMetrics,
    "advertised_product": AdvertisingMetricsByAsin,
}


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def storage(request):
    account_id = uuid4()
    if request.param == "postgres":
        if not os.getenv("TEST_DATABASE_URL"):
            pytest.skip("Requires a migrated test database")
        engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
        try:
            async with AsyncSession(engine) as db:
                org = Organization(name="Synthetic", slug=uuid4().hex)
                db.add(org)
                await db.flush()
                await db.execute(AmazonAccount.__table__.insert().values(
                    id=account_id, organization_id=org.id, account_type=AccountType.VENDOR,
                    account_name="Synthetic", marketplace_id="IT", marketplace_country="IT",
                ))
                yield db, account_id
                await db.rollback()
        finally:
            await engine.dispose()
        return

    engine = create_engine("sqlite://")
    metadata = MetaData()
    Table("amazon_accounts", metadata, Column("id", Uuid, primary_key=True))
    for model in (AdvertisingCampaign, *MODELS.values()):
        table = model.__table__.to_metadata(metadata)
        for column in table.c:
            if isinstance(column.type, Uuid):
                column.type = Uuid(native_uuid=False)
        if model in (AdvertisingMetrics, AdvertisingMetricsByAsin):
            # SQLite cannot autoincrement a composite key.
            table.c.id.autoincrement = False
            table.c.id.nullable = True
    metadata.create_all(engine)
    with engine.begin() as conn:
        yield SimpleNamespace(execute=AsyncMock(side_effect=conn.execute), get_bind=lambda: conn), account_id
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,report", [
    (kind, "sp_" + suffix) for kind in (AccountType.VENDOR, AccountType.SELLER) for suffix in MODELS
] + [(AccountType.VENDOR, report) for report in (
    "sb_campaigns", "sd_campaigns", "sb_keyword_targeting", "sd_advertised_product",
)])
async def test_native_zeros_replace_observations_and_missing_windows_survive(storage, kind, report):
    db, account_id = storage
    service = DataExtractionService(db)
    account = SimpleNamespace(id=account_id, account_type=kind)
    product, suffix = report.split("_", 1)
    model = MODELS[suffix]
    campaign = uuid4()
    await db.execute(AdvertisingCampaign.__table__.insert().values(
        id=campaign, account_id=account.id, campaign_id="C", state="enabled", campaign_type=ADS_CAMPAIGN_TYPES[product],
    ))
    vendor_sp = kind == AccountType.VENDOR and product == "sp"
    native, other = ("14d", "7d") if vendor_sp else ("7d", "14d")
    order_key = "attributed_orders_14d" if vendor_sp else "attributed_orders"
    other_key = "attributed_orders" if vendor_sp else "attributed_orders_14d"
    sales, purchases, units = (("sales" + native, "purchases" + native, "unitsSoldClicks" + native)
                               if product == "sp" else ("sales", "purchases", "unitsSold"))
    row = dict(_reporting_v1=True, date=DAY.isoformat(), campaignId="C", keyword="desk", keywordText="desk",
               matchType="EXACT", advertisedAsin="B000000001", promotedAsin="B000000001",
               impressions=20, clicks=5, cost=5)
    row.update({sales: 20, purchases: 2, units: 3})

    async def ingest():
        scope = (account, {"C": campaign})
        if suffix == "campaigns":
            await service._process_campaign_report(report, [row], *scope)
        else:
            await service._process_breakdown_report(report, [row, row.copy()], *scope, DAY, DAY)
        return (await db.execute(select(model.__table__).where(
            model.campaign_id == campaign, model.date == DAY,
        ))).mappings().one()

    first = await ingest()
    factor = 1 if suffix == "campaigns" else 2
    assert first["attributed_sales_" + native] == 20 * factor
    assert first["attributed_units_ordered_" + native] == 3 * factor
    assert first[order_key] == 2 * factor
    if suffix != "keyword_targeting":
        assert (first["acos"], first["roas"]) == (25, 4)
    archive = {"attributed_sales_" + other: 81, "attributed_units_ordered_" + other: 9, other_key: 7}
    if suffix == "campaigns":
        archive.update(attributed_sales_1d=8, attributed_sales_30d=103,
                       attributed_units_ordered_1d=1, attributed_units_ordered_30d=12)
    assert all(first[k] is None for k in archive)
    await db.execute(update(model.__table__).where(model.campaign_id == campaign).values(**archive))
    row.update({sales: 0, purchases: 0, units: 0})
    latest = await ingest()
    assert all(latest[k] == value for k, value in archive.items())
    assert latest["attributed_sales_" + native] == latest["attributed_units_ordered_" + native] == latest[order_key] == 0
    if suffix != "keyword_targeting":
        assert latest["acos"] == latest["roas"] == 0


@pytest.mark.parametrize("report", ["sp_campaigns", "sp_advertised_product", "sp_keyword_targeting",
                                    "sb_campaigns", "sd_advertised_product"])
def test_missing_native_metric_does_not_establish_coverage(report):
    service = DataExtractionService(None)
    row = dict(_reporting_v1=True, sales7d=2, purchases7d=0, sales=1, purchases=0)
    with pytest.raises(AmazonAPIError, match="incomplete"):
        service._advertising_rows(report, [row], SimpleNamespace(account_type=AccountType.SELLER))
