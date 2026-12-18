"""Competitive reviews keep account evidence separate from market estimates."""
import io
import os
import uuid
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from zipfile import ZipFile

import pytest
import pytest_asyncio
from pptx import Presentation

from app.services.quarterly_report.data import QuarterScope
from app.services.quarterly_report.strategy import _Deck, _growth, _sample, generate_strategy_deck
from app.services.quarterly_report.strategy_data import (
    Item, Observation, Review, _months, _number, collect_strategy,
)

JAN, FEB = date(2025, 1, 1), date(2025, 2, 1)
END = date(2025, 2, 28)


def _text(blob):
    with ZipFile(io.BytesIO(blob)) as archive:
        return "\n".join(archive.read(n).decode() for n in archive.namelist() if n.endswith(".xml"))


def test_complete_months_only():
    assert _months(JAN, END) == [JAN, FEB]
    for start, end in ((JAN, FEB), (END, JAN), (date(2022, 1, 1), END), (JAN, date(2100, 12, 31))):
        with pytest.raises(ValueError):
            _months(start, end)


@pytest.mark.parametrize("raw", [None, False, "NaN", "-7.5", "inf", {}, "not available", 4.5])
def test_invalid_or_unattributed_estimates_are_absent(raw):
    field = "estimated_monthly_sales"
    assert _number({"helium10_fields": [field], field: raw}, field) is None
    assert _number({field: 10}, field) is None
    assert _number({"helium10_fields": [field], field: 0}, field) == 0


def test_growth_requires_comparable_samples():
    review = Review([JAN, FEB], "EUR", "IT", False, "it", False)
    a, b = Item("B0OWN00001"), Item("B0OWN00002")
    a.sales[JAN] = Observation(JAN, Decimal("10"), 2)
    a.sales[FEB] = Observation(FEB, Decimal("15"), 3)
    assert _growth(review, [a], JAN, FEB) is None
    review.coverage = {JAN: 31, FEB: 28}
    assert _growth(review, [a], JAN, FEB) == 50
    b.sales[FEB] = Observation(FEB, Decimal("15"), 5)
    assert _growth(review, [a, b], JAN, FEB, estimated=True) is None
    assert _sample([a, b], FEB, estimated=True).revenue == 30
    b.sales[FEB] = Observation(END, Decimal("15"), 5)
    assert _sample([a, b], FEB, estimated=True).revenue is None
    a.sales[JAN] = Observation(JAN, Decimal(0), 0)
    assert _growth(review, [a], JAN, FEB) is None


def test_long_review_is_editable_paginated_and_can_be_anonymized():
    months = _months(date(2024, 1, 1), date(2025, 8, 31))
    review = Review(months, "EUR", "IT", True, "it", False, account="SampleAccount")
    for i in range(13):
        item = Item(f"B0OWN{i:05}", "SampleBrand", "WideCategory" * 15, "SampleTitle")
        item.sales = {m: Observation(m, Decimal("1234.99"), 89) for m in months}
        review.products[item.asin] = item
    rival = Item("B0RIVAL001", "OtherBrand")
    rival.sales[months[0]] = Observation(months[0], Decimal("543.21"), 4)
    review.rivals[rival.asin] = rival
    full = _Deck(review).build()
    text = _text(full)
    assert "B0OWN00012" in text and "B0RIVAL001" in text and "543,21" in text
    assert "08/25*" in text and "Helium 10" in text and "SAMPLEACCOUNT" in text
    assert "01/01/24" in text
    with ZipFile(io.BytesIO(full)) as archive:
        assert archive.testzip() is None
    deck = Presentation(io.BytesIO(full))
    assert sum(shape.has_table for slide in deck.slides for shape in slide.shapes) >= 10
    for slide in deck.slides:
        for shape in slide.shapes:
            assert shape.left >= 0 and shape.top >= 0
            assert shape.left + shape.width <= deck.slide_width + 12
            assert shape.top + shape.height <= deck.slide_height + 12
    hidden = _text(_Deck(replace(review, anonymous=True, language="en")).build())
    assert "Competitive review" in hidden
    for value in ("SAMPLEACCOUNT", "SampleBrand", "OtherBrand", "B0OWN", "B0RIVAL",
                  "WideCategory", "SampleTitle", "543.21"):
        assert value not in hidden


def test_missing_history_still_explains_coverage_and_does_not_invent_a_price():
    review = Review([JAN], "GBP", "GB", False, "en", False)
    review.rivals["B0RIVAL001"] = Item("B0RIVAL001", "Selected")
    text = _text(_Deck(review).build())
    assert "No verified ASIN sales" in text and "No verified monthly estimates" in text
    assert "B0RIVAL001" in text and "0 / 31" in text and "GBP 0" not in text


@pytest_asyncio.fixture
async def pg():
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL not set")
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
        await session.rollback()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("vendor", [True, False])
async def test_strategy_postgres_scope_sources_and_freshness(pg, vendor):
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.competitor import Competitor, CompetitorHistory
    from app.models.market_research import MarketResearchReport
    from app.models.product import Product
    from app.models.sales_data import SalesData
    from app.models.user import Organization
    from app.services.data_extraction import DAILY_TOTAL_ASIN

    org, other = [Organization(name="Sample", slug=uuid.uuid4().hex) for _ in range(2)]
    pg.add_all([org, other])
    await pg.flush()
    account, unrelated = [AmazonAccount(
        organization_id=org.id, account_name="Example", marketplace_id="APJ6JRA9NG5V4",
        marketplace_country="IT", account_type=AccountType.VENDOR if vendor else AccountType.SELLER
    ) for _ in range(2)]
    pg.add_all([account, unrelated])
    await pg.flush()
    own, rival = "B0OWN00001", "B0RIVAL001"
    pg.add_all([
        Product(account_id=account.id, asin=own, brand="Main", category="A"),
        Product(account_id=account.id, asin="B0OWN00002", brand="Excluded", category="B"),
        Product(account_id=unrelated.id, asin=own, brand="Private", category="A"),
    ])
    stamp = datetime(2025, 1, 20, tzinfo=timezone.utc)
    for day in (JAN, FEB):
        for asin in (own, DAILY_TOTAL_ASIN):
            # February is stale (Seller) or fails reconciliation (Vendor).
            pg.add(SalesData(account_id=account.id, asin=asin, date=day, currency="EUR",
                             ordered_product_sales=23, units_ordered=3,
                             shipped_revenue=(40 if asin == own and day == FEB else 10) if vendor else None,
                             shipped_units=2 if vendor else None, asin_report_at=stamp,
                             asin_revision_at=stamp.replace(month=2) if day == FEB else None))
    fields = ["estimated_revenue", "estimated_monthly_sales"]
    snapshot = {"asin": rival, "brand": "External", "estimated_revenue": 321,
                "estimated_monthly_sales": 11, "helium10_fields": fields}
    for ix, extra in enumerate(({}, {"account_id": unrelated.id}, {"marketplace": "DE"},
                                {"source_asin": "B0OWN00002"}, {"last_refreshed_at": stamp},
                                {"completed_at": stamp.replace(year=2024)})):
        base = dict(account_id=account.id, organization_id=org.id, marketplace="IT", source_asin=own,
                    status="completed", completed_at=stamp.replace(day=20+ix))
        base.update(extra)
        pg.add(MarketResearchReport(**base, competitor_data=[
            dict(snapshot, estimated_revenue=321+ix), dict(snapshot, asin="B0OWN00002")
        ]))
    for tenant, marketplace, price in ((org, "IT", 7), (other, "IT", 41), (org, "DE", 77)):
        comp = Competitor(organization_id=tenant.id, asin=rival, marketplace=marketplace, current_price=99)
        pg.add(comp)
        await pg.flush()
        pg.add_all([CompetitorHistory(competitor_id=comp.id, date=JAN, price=price),
                    CompetitorHistory(competitor_id=comp.id, date=date(2024, 3, 1), price=88)])
    await pg.flush()
    scope = QuarterScope(org.id, [account.id], 2025, 1, brand="main", category="A",
                         start_date=JAN, end_date=END, asins=[own])
    review = await collect_strategy(pg, scope)
    assert list(review.products) == [own] and review.coverage == {JAN: 1}
    assert review.products[own].sales == {JAN: Observation(JAN, 10 if vendor else 23, 2 if vendor else 3)}
    assert list(review.rivals) == [rival]
    assert review.rivals[rival].sales[JAN] == Observation(stamp.date(), 321, 11)
    assert [p.price for p in review.rivals[rival].prices] == [7]
    text = _text(await generate_strategy_deck(pg, scope))
    assert "External" in text and "Private" not in text and "Excluded" not in text
    one_month = _text(await generate_strategy_deck(pg, replace(scope, end_date=date(2025, 1, 31))))
    assert "20/01/25" in one_month and "321,00" in one_month
    assert "02/25" not in one_month
    with pytest.raises(ValueError):
        await collect_strategy(pg, replace(scope, organization_id=other.id))
    with pytest.raises(ValueError):
        await collect_strategy(pg, replace(scope, account_ids=[]))
    with pytest.raises(ValueError):
        await collect_strategy(pg, replace(scope, competitor_asins=["B0OWN00002"]))
    empty = await collect_strategy(pg, replace(scope, category="Missing"))
    assert not empty.products and not empty.rivals
    explicit = await collect_strategy(pg, replace(scope, competitor_asins=["B0RIVAL002"]))
    assert list(explicit.rivals) == ["B0RIVAL002"] and not explicit.rivals["B0RIVAL002"].sales
    pg.add(SalesData(account_id=account.id, asin="B0OWN00002", date=JAN,
                     currency="USD", ordered_product_sales=0, units_ordered=0,
                     shipped_revenue=0 if vendor else None, shipped_units=0 if vendor else None))
    await pg.flush()
    mixed = await collect_strategy(pg, scope)
    assert not mixed.coverage and not mixed.products[own].sales
    if not vendor:
        from app.models.sales_data import SellerAsinPeriod
        pg.add(SellerAsinPeriod(account_id=account.id, start_date=FEB, end_date=END,
                                captured_at=datetime(2025, 3, 3, tzinfo=timezone.utc),
                                metrics={own: {"revenue": "415.32", "units": 46, "currency": "EUR"}}))
        await pg.flush()
        monthly = await collect_strategy(pg, scope)
        assert monthly.receipts == {FEB} and monthly.full(FEB)
        assert monthly.products[own].sales == {FEB: Observation(FEB, Decimal("415.32"), 46)}
        assert "Mensile" in _text(await generate_strategy_deck(pg, scope))
