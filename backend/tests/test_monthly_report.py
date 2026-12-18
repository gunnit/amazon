"""Monthly report regressions. All source rows in this module are fictional."""
import io
import os
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from pptx import Presentation
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.advertising import (
    AdvertisingCampaign, AdvertisingKeywordMetrics, AdvertisingMetrics, AdvertisingReportRequest,
)
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.product import Product
from app.models.sales_data import SalesData, SellerAsinPeriod
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.quarterly_report.data import QuarterScope
from app.services.quarterly_report.monthly import Month, Review, collect_monthly_data, generate_monthly_deck

FIRST = date(2024, 11, 1)
LAST = date(2024, 11, 30)
BEFORE = date(2024, 10, 1)


def scope():
    return QuarterScope(uuid4(), [uuid4()], 2024, 4, start_date=FIRST, end_date=LAST)


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [
    {"account_ids": []}, {"account_ids": [uuid4(), uuid4()]}, {"brand": "Test"},
    {"competitor_asins": ["B0TEST1234"]}, {"end_date": FIRST}, {"start_date": None},
    {"start_date": date(2099, 1, 1), "end_date": date(2099, 1, 31)},
])
async def test_monthly_scope_rejected_before_queries(fields):
    with pytest.raises(ValueError):
        await collect_monthly_data(None, replace(scope(), **fields))


def test_ratios_require_verified_denominators_and_source_days():
    complete = Month(FIRST, 30, "full", Decimal(100), 20, Decimal(10), 25, 2, Decimal(60))
    assert complete.totals() == dict(revenue=100, units=20, sales=60, orders=2, spend=10, clicks=25,
                                     cpc=Decimal("0.4"), roas=6, organic=40, share=Decimal("0.6"))
    assert replace(complete, spend=0).totals()["roas"] is None
    assert replace(complete, clicks=0).totals()["cpc"] is None
    for partial in (replace(complete, sales=101), replace(complete, sales=None), replace(complete, sales=-1),
                    replace(complete, retail_days=29), replace(complete, ads_coverage="partial")):
        assert partial.totals()["organic"] is None and partial.totals()["share"] is None
    assert replace(complete, retail_days=29).totals()["revenue"] is None
    assert replace(complete, ads_coverage="partial").totals()["spend"] is None


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.parametrize("vendor", [True, False])
async def test_account_isolation_attribution_and_product_sources(vendor):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org = Organization(name="Fixture", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            accounts = [AmazonAccount(
                organization_id=org.id, account_type=AccountType.VENDOR if vendor else AccountType.SELLER,
                account_name=name, marketplace_country="IT", marketplace_id="APJ6JRA9NG5V4",
                advertising_profile_id=profile,
            ) for name, profile in (("Fixture", "123"), ("Unrelated", "456"))]
            db.add_all(accounts)
            await db.flush()
            main, other = accounts
            req = replace(scope(), organization_id=org.id, account_ids=[main.id])
            with pytest.raises(ValueError, match="Account"):
                await collect_monthly_data(db, replace(req, organization_id=uuid4()))
            for a in accounts:
                db.add(Product(account_id=a.id, asin="B0TEST1234", title=a.account_name))
                c = AdvertisingCampaign(account_id=a.id, campaign_name=a.account_name,
                                        campaign_id="100", state="enabled", campaign_type="sponsoredProducts")
                db.add(c)
                await db.flush()
                metrics = dict(campaign_id=c.id, date=FIRST, clicks=10, impressions=80, cost=Decimal(5),
                               attributed_sales_7d=10, attributed_sales_14d=30, attributed_orders=1,
                               attributed_orders_14d=3, attributed_units_ordered_7d=4)
                db.add(AdvertisingMetrics(**metrics))
                db.add(AdvertisingKeywordMetrics(**metrics, keyword=a.account_name, match_type="EXACT"))
                for day in range(1, 31):
                    for asin in (DAILY_TOTAL_ASIN, "B0TEST1234"):
                        db.add(SalesData(account_id=a.id, date=FIRST.replace(day=day), asin=asin, currency="EUR",
                                         ordered_product_sales=8, units_ordered=4,
                                         shipped_revenue=6 if vendor else None, shipped_units=2 if vendor else None))
            if not vendor:
                db.add(SellerAsinPeriod(account_id=main.id, start_date=FIRST, end_date=LAST,
                                        captured_at=datetime.now(timezone.utc),
                                        metrics={"B0TEST1234": {"units": 16, "revenue": 32, "currency": "EUR"}}))
            db.add(SalesData(account_id=main.id, date=BEFORE, asin=DAILY_TOTAL_ASIN, currency="USD",
                             ordered_product_sales=12, shipped_revenue=12))
            for kind in ("sp_campaigns", "sb_campaigns", "sd_campaigns"):
                db.add(AdvertisingReportRequest(
                    account_id=main.id, profile_id="999" if kind == "sd_campaigns" else "123",
                    report_id=uuid4().hex, report_type=kind, start_date=FIRST, end_date=LAST, status="completed",
                ))
            await db.flush()
            partial = await collect_monthly_data(db, req)
            assert partial.current.ads_coverage == "partial"
            assert partial.current.totals()["spend"] is None
            db.add(AdvertisingReportRequest(
                account_id=main.id, profile_id="123", report_type="sd_campaigns", report_id=uuid4().hex,
                start_date=FIRST, end_date=LAST, status="completed",
            ))
            await db.flush()
            data = await collect_monthly_data(db, req)
            assert data.current.totals()["revenue"] == (180 if vendor else 240)
            assert data.current.totals()["units"] == (60 if vendor else 120)
            assert data.current.totals()["sales"] == (30 if vendor else 10)
            assert data.current.totals()["orders"] == (3 if vendor else 1)
            assert data.current.totals()["spend"] == 5
            assert data.previous.first == BEFORE and data.previous.retail_days == 0
            assert len(data.campaigns) == len(data.targets) == len(data.products) == 1
            assert data.targets[0].sales == data.campaigns[0].sales == data.current.sales
            assert data.targets[0].orders == data.campaigns[0].orders == data.current.orders
            assert data.products[0].revenue == (180 if vendor else 32)
            assert data.products[0].title == "Fixture"
            sanitized = await collect_monthly_data(db, replace(req, presentation_mode=True))
            assert sanitized.name is None and not any((sanitized.targets, sanitized.campaigns, sanitized.products))
            from app.api.v1.reports import generate_quarterly_report
            from app.schemas.report import QuarterlyReportRequest

            request = QuarterlyReportRequest(account_ids=[main.id], year=FIRST.year, quarter=4,
                                             start_date=FIRST, end_date=LAST, report_mode="monthly",
                                             presentation_mode=not vendor)
            response = await generate_quarterly_report(request, None, org, db)
            assert "report-monthly-" in response.headers["content-disposition"]
            assert response.media_type.endswith("presentationml.presentation")
            count, xml = inspect_deck(response.body)
            assert count == (9 if vendor else 6)
            assert ("Fixture" in xml) == vendor and "Unrelated" not in xml
            await db.rollback()
    finally:
        await engine.dispose()


def sample(language="it"):
    month = Month(FIRST, 30, "full", Decimal("750.25"), 106, Decimal("24.99"), 85, 11, Decimal("105.40"))
    prior = replace(month, first=BEFORE, retail_days=31, sales=Decimal("72.25"), revenue=Decimal("565.00"))
    rank = SimpleNamespace(name="Private fixture", kind="sponsoredProducts", clicks=3,
                           spend=Decimal("3.01"), orders=2, sales=Decimal("32.98"))
    product = SimpleNamespace(asin="B0TEST1234", title="Private title", units=43, revenue=Decimal("128.04"))
    return Review(language, "IT", "EUR", True, "Private account", month, prior,
                  [rank] * 8, [rank] * 8, [product] * 8)


def inspect_deck(binary):
    deck = Presentation(io.BytesIO(binary))
    for slide in deck.slides:
        for shape in slide.shapes:
            assert shape.left >= 0 and shape.top >= 0
            assert shape.left + shape.width <= deck.slide_width + 2
            assert shape.top + shape.height <= deck.slide_height + 2
    with ZipFile(io.BytesIO(binary)) as package:
        text = "\n".join(package.read(k).decode() for k in package.namelist() if k.endswith(".xml"))
    return len(deck.slides), text


@pytest.mark.parametrize("language", ["it", "en"])
def test_editable_monthly_export_and_redaction(language):
    from app.services.quarterly_report.monthly_deck import render

    data = sample(language)
    count, text = inspect_deck(render(data))
    assert count == 9
    assert "B0TEST1234" in text and "Private fixture" in text and "Private title" in text
    assert "Private account" in text and "Sell-in" in text and "Sell-out" in text
    assert ("Ottobre 2024" if language == "it" else "October 2024") in text
    assert ("644,85" if language == "it" else "644.85") in text
    assert ("ricerche effettive" if language == "it" else "Actual customer search queries") in text
    assert "TACoS" in text and ("Costo per ordine Ads" if language == "it" else "Cost per ad order") in text
    assert ("Costo per clic" if language == "it" else "Cost per click") in text
    count, text = inspect_deck(render(replace(data, name=None)))
    assert count == 6 and "Private" not in text and "B0TEST1234" not in text


@pytest.mark.asyncio
async def test_empty_month_and_incompatible_attribution(monkeypatch):
    from app.services.quarterly_report import monthly

    async def fixture(db, req):
        return Review("en", "GB", "GBP", False, "Fixture",
                      Month(FIRST, 30, "full", Decimal(14), 7, Decimal(8), 0, None, Decimal(25)),
                      Month(BEFORE, 0, "none"))

    monkeypatch.setattr(monthly, "collect_monthly_data", fixture)
    count, text = inspect_deck(await generate_monthly_deck(None, scope()))
    assert count == 9 and "exceed retail revenue" in text and "Sell-in" not in text
    assert "GBP 14.00" in text and "No detail available" in text and ">None<" not in text
    assert ">nan<" not in text.lower() and "GBP -11.00" not in text
