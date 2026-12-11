import os
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import null
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.reports import get_sales_aggregated
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_performance_preserves_missing_fields_zeroes_and_currency_coverage():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            seller, vendor = [
                AmazonAccount(organization_id=org.id, account_type=kind, account_name=country,
                              marketplace_id=country, marketplace_country=country)
                for kind, country in [(AccountType.SELLER, "GB"), (AccountType.VENDOR, "FR")]
            ]
            db.add_all([seller, vendor])
            await db.flush()
            day = date(2026, 1, 1)
            def reported(account, when, **metrics):
                return SalesData(account_id=account.id, date=when, asin=DAILY_TOTAL_ASIN, **metrics)

            db.add_all([
                reported(vendor, day, shipped_revenue=0, shipped_units=0, currency="EUR"),
                reported(seller, day, ordered_product_sales=15, units_ordered=2, total_order_items=1, currency="GBP"),
                reported(seller, date(2026, 3, 5), ordered_product_sales=null(), units_ordered=null(),
                         total_order_items=null(), currency="GBP"),
            ])
            await db.flush()
            rows = await get_sales_aggregated(None, org, db, day, date(2026, 3, 31), [seller.id, vendor.id], "month")
            assert {(r.date, r.currency): (r.total_sales, r.total_units, r.total_orders,
                    r.reported_account_days, r.shipped_account_days) for r in rows} == {
                (day, "EUR"): (0, 0, None, 1, 1),
                (day, "GBP"): (15, 2, 1, 1, 0),
                (date(2026, 3, 1), "GBP"): (None, None, None, 0, 0),
            }
    finally:
        await engine.dispose()
