import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import get_dashboard_kpis, get_returns_analysis
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.product import Product
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt
from app.services.data_extraction import DAILY_TOTAL_ASIN


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]
DAY = date(2026, 8, 21)


@pytest_asyncio.fixture
async def accounts():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Test organization", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            it, fr = [
                AmazonAccount(
                    organization_id=org.id,
                    account_name=country,
                    account_type=AccountType.VENDOR,
                    marketplace_country=country,
                    marketplace_id=country,
                )
                for country in ("IT", "FR")
            ]
            db.add_all([it, fr])
            await db.flush()
            for asin, brand in [("A", "One"), ("B", "Two")]:
                db.add(Product(account_id=it.id, asin=asin, brand=brand, category=brand))
            for day, quantities in [(DAY, [2, 3]), (DAY - timedelta(days=1), [0, 0])]:
                db.add(
                    Receipt(
                        account_id=it.id,
                        marketplace_id=it.marketplace_id,
                        report_id=str(day),
                        start_date=day,
                        end_date=day,
                        distributor_view="SOURCING",
                        sourcing_only=True,
                        status="completed",
                        applied_dates=[str(day)],
                        applied_returns={str(day): ["A", "B"]},
                        applied_return_totals={str(day): sum(quantities)},
                    )
                )
                for asin, units in [(DAILY_TOTAL_ASIN, 10), ("A", 8), ("B", 2)]:
                    db.add(
                        SalesData(
                            account_id=it.id, asin=asin, date=day, shipped_units=units, shipped_revenue=units
                        )
                    )
                for asin, count in zip(("A", "B"), quantities):
                    if count:
                        db.add(
                            ReturnData(
                                account_id=it.id,
                                asin=asin,
                                return_date=day,
                                quantity=count,
                                distributor_view="SOURCING",
                            )
                        )
            await db.flush()
            yield db, org, it, fr
    finally:
        await engine.dispose()


async def test_dashboard_uses_verified_scoped_return_rate_and_previous_zero(accounts):
    db, org, it, _ = accounts
    source = await get_returns_analysis(None, org, db, it.id, None, DAY, DAY, None, 10, "en")
    overview = await get_dashboard_kpis(None, org, db, DAY, DAY, [it.id], None, None)
    assert overview.return_rate.is_available
    assert overview.return_rate.value == source.summary.return_rate == 50
    assert overview.return_rate.previous_value == 0
    next_day = DAY + timedelta(days=1)
    unpublished = await get_dashboard_kpis(None, org, db, next_day, next_day, [it.id], None, None)
    assert not unpublished.return_rate.is_available
    assert unpublished.return_rate.previous_value == 50 and unpublished.return_rate.change_percent is None
    for brand, category in [("One", None), (None, "One")]:
        filtered = await get_dashboard_kpis(None, org, db, DAY, DAY, [it.id], brand, category)
        assert filtered.return_rate.is_available and filtered.return_rate.value == 25


async def test_partial_coverage_and_no_observed_units_do_not_create_a_rate(accounts):
    db, org, it, fr = accounts
    summary = (await get_returns_analysis(None, org, db, fr.id, None, DAY, DAY, None, 10, "en")).summary
    assert summary.total_ordered_units is None and summary.denominator_sources == []
    overview = await get_dashboard_kpis(None, org, db, DAY, DAY, [it.id, fr.id], None, None)
    assert not overview.return_rate.is_available and overview.return_rate.change_percent is None
    db.add(SalesData(account_id=fr.id, asin=DAILY_TOTAL_ASIN, date=DAY, shipped_units=0, shipped_revenue=0))
    await db.flush()
    observed = (await get_returns_analysis(None, org, db, fr.id, None, DAY, DAY, None, 10, "en")).summary
    assert observed.total_ordered_units == 0 and observed.return_rate is None
