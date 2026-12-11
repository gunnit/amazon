import os
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import get_dashboard_kpis
from app.api.v1.reports import get_sales_aggregated
from app.models.amazon_account import AccountType, AmazonAccount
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
            exports = ExportService(db)
            summary = await exports._sales_summary(ids, begin, end)
            assert (summary["revenue"], summary["units"], summary["reported_account_days"]) == (100, 10, 2)
            products = await exports._sales_product_rows(ids, begin, end)
            assert [(r["revenue"], r["units"]) for r in products] == [(100, 10)]
            missing = await exports._sales_summary(ids, end, end)
            assert (missing["revenue"], missing["units"], missing["reported_account_days"]) == (None, None, 0)
    finally:
        await engine.dispose()
