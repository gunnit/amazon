"""Verify daily Seller Central reports survive subsequent order refreshes."""
import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, select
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
            assert (page.total, page.sold_asin_count) == (2, 1)
            assert page.items[0].total_orders == 23
            last = await get_per_product_performance(None, org, db, day, next_day, [account.id],
                                                     1, 1, "revenue", "desc", None, None)
            assert (last.total, last.sold_asin_count, last.items[0].asin) == (2, 1, "B0UNSOLD01")
            zero = await get_per_product_performance(None, org, db, day, next_day, [account.id],
                                                     0, 1, "revenue", "desc", "UNSOLD", None)
            assert (zero.total, zero.sold_asin_count, zero.items[0].total_units) == (1, 0, 0)
            assert page.exact_seller_accounts == 1
            from app.services.export_service import ExportService
            exports = ExportService(db)
            products = await exports._sales_product_rows([account.id], day, next_day)
            assert {p["asin"]: (p["units"], p["revenue"], p["orders"]) for p in products} == {
                "B0TEST0001": (43, 1100, 23), "B0UNSOLD01": (0, 0, 0),
            }
            categories = await exports._sales_category_rows([account.id], day, next_day)
            assert [(r["units"], r["revenue"], r["orders"]) for r in categories] == [(43, 1100, 23)]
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

@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_performance_currency_scope_and_top_rankings():
    from app.api.v1.analytics import get_per_product_performance, get_top_performers
    from app.models.product import Product
    from app.models.sales_data import SellerAsinPeriod
    from datetime import datetime, timezone

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            accounts = [AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER,
                        account_name=f"{tag}-{code}", marketplace_id=code, marketplace_country=code)
                        for code in ("GB", "US")]
            db.add_all(accounts)
            await db.flush()
            day = date(2026, 11, 12)
            first, second, third = "B0EXAMPLE1", "B0EXAMPLE2", "B0EXAMPLE3"
            for account, currency, rank in zip(accounts, ["GBP", "USD"], [40, 90]):
                db.add(Product(account_id=account.id, asin=first, current_bsr=rank))
                db.add(SalesData(account_id=account.id, date=day, asin=first, units_ordered=1,
                                 ordered_product_sales=999, currency=currency))
                db.add(SellerAsinPeriod(account_id=account.id, start_date=day, end_date=day,
                       captured_at=datetime.now(timezone.utc), metrics={
                           first: {"units": 6, "orders": 3, "revenue": "18", "currency": currency},
                           second: {"units": 2, "orders": 1, "revenue": "40", "currency": currency},
                           third: {"units": 2, "orders": 1, "revenue": "5", "currency": currency},
                       }))
            await db.flush()
            async def page(account_ids):
                return await get_per_product_performance(None, org, db, day, day, account_ids,
                                                         0, 50, "revenue", "desc", None, None)
            solo = await page([accounts[0].id])
            assert solo.currency == "GBP"
            assert [(r.asin, r.total_revenue) for r in solo.items] == [(second, 40), (first, 18), (third, 5)]
            assert solo.items[1].current_bsr == 40
            # When the two winners differ, retrieving both rankings must not
            # re-run the product report after the first page fills up.

            async def ranked(limit):
                queries = 0

                def count_query(*args):
                    nonlocal queries
                    queries += 1

                event.listen(engine.sync_engine, "before_cursor_execute", count_query)
                try:
                    top = await get_top_performers(None, org, db, day, day, [accounts[0].id], limit)
                    return top, queries
                finally:
                    event.remove(engine.sync_engine, "before_cursor_execute", count_query)

            full, full_queries = await ranked(3)
            solo_top, limited_queries = await ranked(1)
            assert full.by_revenue == solo.items
            assert [r.asin for r in full.by_units] == [first, second, third]
            assert limited_queries <= full_queries
            assert solo_top.by_revenue == [solo.items[0]]
            assert solo_top.by_units == [solo.items[1]]
            # The third ASIN contributes to revenue share even though it won neither ranking.
            assert solo_top.by_revenue[0].revenue_share == pytest.approx(40 / 63 * 100)
            ids = [a.id for a in accounts]
            mixed = await page(ids)
            assert mixed.currency is None
            row = next(item for item in mixed.items if item.asin == first)
            assert (row.total_units, row.total_orders) == (12, 6)
            assert all(value is None for value in (row.total_revenue, row.avg_price, row.estimated_revenue,
                                                   row.revenue_share, row.ad_spend, row.ad_sales, row.current_bsr))
            mixed_top = await get_top_performers(None, org, db, day, day, ids, 1)
            assert mixed_top.by_revenue == []
            assert (mixed_top.by_units[0].asin, mixed_top.by_units[0].total_units) == (first, 12)
    finally:
        await engine.dispose()

@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.usefixtures("immediate_vendor_documents")
async def test_two_vendor_views_replace_only_valid_source_days():
    from datetime import timedelta

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR,
                account_name=tag, marketplace_id="synthetic", marketplace_country="GB")
            db.add(account)
            await db.flush()
            days = [date(2026, 3, 5) + timedelta(days=n) for n in range(4)]
            asin = "B0EXAMPLE1"
            for day in days:
                for key in [asin, DAILY_TOTAL_ASIN]:
                    db.add(SalesData(account_id=account.id, date=day, asin=key, units_ordered=11,
                           ordered_product_sales=110, shipped_revenue=90, shipped_units=9, shipped_cogs=45, currency="GBP"))
            await db.flush()

            def entry(day):
                def money(value):
                    return {"amount": value, "currencyCode": "GBP"}
                return {"startDate": day.isoformat(), "endDate": day.isoformat(), "orderedRevenue": money(120),
                        "orderedUnits": 12, "shippedRevenue": money(140), "shippedUnits": 14,
                        "shippedCogs": money(70), "customerReturns": 0}

            def fetch(start, end, distributor_view="MANUFACTURING"):
                all_rows = [entry(day) for day in days]
                valid_days = (0, 3) if distributor_view == "MANUFACTURING" else (1, 3)
                details = [dict(all_rows[i], asin=asin) for i in valid_days]
                if distributor_view == "MANUFACTURING":
                    details[0]["orderedUnits"] = 11
                    details[0]["orderedRevenue"] = {"amount": 110, "currencyCode": "GBP"}
                    details.append(dict(details[0], asin="B0NEWASIN1", orderedUnits=1,
                                        orderedRevenue={"amount": 10, "currencyCode": "GBP"}))
                return {"reportSpecification": {"marketplaceIds": [account.marketplace_id],
                        "reportOptions": {"distributorView": distributor_view, "reportPeriod": "DAY"}},
                        "salesAggregate": all_rows, "salesByAsin": details}

            svc = DataExtractionService(db)
            svc._create_sp_api_client = lambda *_: SimpleNamespace(get_vendor_sales_report=fetch)
            for _ in range(2):
                await svc.sync_vendor_sales_data(account, None, days[0], days[2])
            rows = (await db.execute(select(SalesData.asin, SalesData.date, SalesData.ordered_product_sales,
                            SalesData.shipped_revenue).where(SalesData.account_id == account.id))).all()
            by_row = {(r.asin, r.date): (r.ordered_product_sales, r.shipped_revenue) for r in rows}
            assert [by_row.get((asin, day)) for day in days] == [(110, 90), (110, 140), (110, 90), (110, 90)]
            assert [by_row.get((DAILY_TOTAL_ASIN, day)) for day in days] == [(120, 90), (110, 140), (110, 90), (110, 90)]
            assert by_row[("B0NEWASIN1", days[0])] == (10, 0)
            assert svc.vendor_sales_months_skipped == 1
    finally:
        await engine.dispose()
