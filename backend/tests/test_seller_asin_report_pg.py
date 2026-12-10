"""Verify daily Seller Central reports survive subsequent order refreshes."""
import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN, DataExtractionService


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")
async def test_daily_report_replaces_estimates_and_survives_order_refresh():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER,
                                    account_name=tag, marketplace_id="APJ6JRA9NG5V4",
                                    marketplace_country="IT")
            db.add(account)
            await db.flush()
            day = date(2026, 11, 12)
            for asin, units in (("B0TEST0001", 53), ("B0OLD", 5)):
                db.add(SalesData(account_id=account.id, date=day, asin=asin, units_ordered=units))
            await db.flush()
            asin_sales = {"unitsOrdered": 41, "totalOrderItems": 21,
                          "orderedProductSales": {"amount": 820, "currencyCode": "EUR"}}
            report = {"by_date": [{"date": day.isoformat(), "salesByDate": asin_sales}],
                      "by_asin": [{"childAsin": "B0TEST0001", "salesByAsin": asin_sales}]}
            service = DataExtractionService(db)
            service._create_sp_api_client = lambda *_: SimpleNamespace(get_sales_report=lambda *_: report)
            await service.sync_sales_data(account, None, day, day)
            await service.rebuild_asin_sales_from_orders(account, day, day)

            totals = dict((await db.execute(select(SalesData.asin, SalesData.units_ordered)
                                            .where(SalesData.account_id == account.id))).all())
            assert totals == {DAILY_TOTAL_ASIN: 41, "B0TEST0001": 41}

            next_day = date(2026, 11, 13)
            db.add(SalesData(account_id=account.id, date=next_day, asin="B0TEST0001",
                             units_ordered=12, ordered_product_sales=240))
            await db.flush()
            from app.api.v1.analytics import get_per_product_performance
            page = await get_per_product_performance(None, org, db, day, next_day, [account.id],
                                                     0, 50, "revenue", "desc", None, None)
            assert page.items[0].total_units == 41
            assert page.items[0].estimated_units == 12
            assert page.items[0].total_revenue == 820
            assert page.items[0].estimated_revenue == 240
            assert (page.reported_seller_days, page.expected_seller_days) == (1, 2)

            # Amazon's period-level ASIN section can be fresher than its
            # account-level daily section. Consume the requested range directly.
            report["by_asin"] = [{"childAsin": "B0TEST0001", "salesByAsin": {
                "unitsOrdered": 43, "totalOrderItems": 23,
                "orderedProductSales": {"amount": "1100.00", "currencyCode": "EUR"},
            }}]
            report["by_asin"].append({"childAsin": "B0UNSOLD01", "salesByAsin": {
                "unitsOrdered": 0, "totalOrderItems": 0,
                "orderedProductSales": {"amount": 0, "currencyCode": "EUR"},
            }})
            await service.sync_sales_data(account, None, day, next_day)
            page = await get_per_product_performance(None, org, db, day, next_day, [account.id],
                                                     0, 50, "revenue", "desc", None, None)
            assert (page.items[0].total_units, page.items[0].estimated_units) == (43, 0)
            assert page.items[0].avg_price == Decimal("25.58")
            assert page.items[1].avg_price is None
            assert page.exact_seller_accounts == 1
            for report_day, count in [(day, 41), (next_day, 4)]:
                sales = {"unitsOrdered": count, "totalOrderItems": count,
                         "orderedProductSales": {"amount": 20 * count, "currencyCode": "EUR"}}
                report["by_date"] = [{"date": report_day.isoformat(), "salesByDate": sales}]
                report["by_asin"] = [{"childAsin": "B0TEST0001", "salesByAsin": sales}]
                await service.sync_sales_data(account, None, report_day, report_day)
            page = await get_per_product_performance(None, org, db, day, next_day, [account.id],
                                                     0, 50, "revenue", "desc", None, None)
            assert page.items[0].total_units == 45
            assert (page.exact_seller_accounts, page.reported_seller_days) == (0, 2)
    finally:
        await engine.dispose()
