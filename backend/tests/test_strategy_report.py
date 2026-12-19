"""Competitive reviews keep account evidence separate from market estimates."""
import io
import os
import uuid
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import pytest_asyncio
from pptx import Presentation

from app.services.quarterly_report.data import QuarterScope
from app.services.quarterly_report.strategy import _Deck, _growth, _sample, generate_strategy_deck
from app.services.quarterly_report.strategy_data import (
    Item, Observation, Review, _compare_search, _months, _number, _snapshot, collect_strategy,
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
    assert "Pricing and rank" not in text


def test_search_comparison_retains_dated_query_evidence_but_masks_listing_and_query_labels():
    review = Review([JAN], "EUR", "IT", False, "en", False)
    own, sibling, rival = "B0OWN00001", "B0OWN00002", "B0RIVAL001"
    review.products[own] = Item(own, "InternalBrand", "PrivateCategory")
    row = SimpleNamespace(
        week_start=date(2025, 1, 5), week_end=date(2025, 1, 11),
        search_term="Sample Query", department="PrivateDept",
        top_clicked=[
            {"asin": sibling, "click_share": 0.34},
            {"asin": own, "click_share": "0.18", "conversion_share": 0},
            {"asin": rival, "click_share": "0.25", "conversion_share": None, "product_title": "Other Name"},
        ],
    )
    _compare_search(review, row, {own, sibling}, set())
    assert list(review.rivals) == [rival]
    assert len(review.comparisons) == 1
    text = _text(_Deck(review).build())
    assert "Competition in search" in text and "05/01/2025" in text and "11/01/2025" in text
    assert "Sample Query" in text and own in text and rival in text and sibling not in text
    assert "Pricing and rank" not in text and "18.0%" in text and "25.0%" in text
    assert "0.0%" in text and "1 / 1" in text
    hidden = _text(_Deck(replace(review, anonymous=True)).build())
    for sensitive in (own, sibling, rival, "Sample Query", "PrivateDept", "PrivateCategory", "Other Name", "InternalBrand"):
        assert sensitive not in hidden
    assert "Competition in search" in hidden and "Ahead" in hidden and "Behind" in hidden
    assert "18.0%" not in hidden and "25.0%" not in hidden


def test_market_snapshot_excludes_unreliable_prices_invalid_metrics_and_unscoped_rank():
    invalid = {"price": 123456, "price_unreliable": True, "bsr": 123,
               "rating": "NaN", "review_count": -10}
    assert _snapshot(invalid, "B0OWN00001", JAN, "EUR") is None
    assert _snapshot({"price": 1, "currency": "GBP"}, "B0OWN00001", JAN, "EUR") is None
    candidate = _snapshot({"price": 0, "rating": 0, "review_count": 0, "bsr": 1.5, "bsr_category": "A"},
                          "B0OWN00001", JAN, "EUR")
    assert candidate.reviews == 0 and candidate.rating is None and candidate.bsr is None and candidate.price is None


def test_single_price_observation_hides_empty_metrics_and_keeps_client_details_out_of_presentation():
    review = Review([JAN], "EUR", "IT", True, "en", False)
    own, rival = "B0OWN00001", "B0RIVAL001"
    review.products[own], review.rivals[rival] = Item(own), Item(rival)
    hit = {"price": 4.25}
    for ref in ({"asin": "B0OTHER001", "price": 5.99}, {"asin": own, "price": 5.99, "price_unreliable": True},
                {"asin": own, "price": 5.99, "helium10_fields": ["price"]}, {"asin": own, "price": 5.99, "currency_code": "GBP"}):
        assert _snapshot(hit, own, JAN, "EUR", ref).reference_price is None
    review.snapshots[rival] = _snapshot(hit, own, JAN, "EUR")
    text = _text(_Deck(review).build())
    assert "Competitors by product" in text and "4.25" in text and "1 / 1" in text
    assert "Our price" not in text and "BSR and category" not in text and "Reviews" not in text
    hidden = _text(_Deck(replace(review, anonymous=True)).build())
    assert "Market research coverage" in hidden
    assert own not in hidden and rival not in hidden and "4.25" not in hidden


@pytest.mark.parametrize("raw", [float('inf'), 'NaN', -0.01, 2, True, None])
def test_missing_or_impossible_click_share_cannot_enter_the_comparison(raw):
    review = Review([JAN], "EUR", "IT", True, "it", False)
    own, rival = "B0OWN00001", "B0RIVAL001"
    review.products[own] = Item(own)
    row = SimpleNamespace(top_clicked=[{"asin": own, "click_share": raw}, {"asin": rival, "click_share": .03}])
    _compare_search(review, row, {own}, set())
    assert not review.comparisons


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
async def test_selected_product_uses_last_eligible_week_and_filters_rivals_before_ranking(pg):
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.brand_search_term import BrandSearchTerm
    from app.models.product import Product
    from app.models.user import Organization

    org = Organization(name="Example", slug=uuid.uuid4().hex)
    pg.add(org)
    await pg.flush()
    account = AmazonAccount(organization_id=org.id, account_name="Product sample", marketplace_id="APJ6JRA9NG5V4",
                            marketplace_country="IT", account_type=AccountType.SELLER)
    pg.add(account)
    await pg.flush()
    own, sibling, rival = "B0OWN00001", "B0OWN00002", "B0RIVAL001"
    pg.add_all([Product(account_id=account.id, asin=own, brand="Main", category="Line"),
                Product(account_id=account.id, asin=sibling, brand="Other", category="Excluded")])
    for n, left, right in ((5, own, rival), (12, own, "B0RIVAL002"), (19, sibling, rival)):
        pg.add(BrandSearchTerm(
            account_id=account.id, week_start=date(2025, 1, n), week_end=date(2025, 1, n + 6),
            search_term="sample", search_frequency_rank=8, contains_account_asin=True,
            top_clicked=[{"asin": left, "rank": 1, "click_share": .4},
                         {"asin": right, "rank": 2, "click_share": .2}],
        ))
    await pg.flush()
    scope = QuarterScope(org.id, [account.id], 2025, 1, brand="main", category="Line",
                         start_date=JAN, end_date=END)
    current = await collect_strategy(pg, scope)
    assert list(current.rivals) == ["B0RIVAL002"] and current.comparisons[0].start.day == 12
    chosen = await collect_strategy(pg, replace(scope, competitor_asins=[rival]))
    assert list(chosen.rivals) == [rival] and chosen.comparisons[0].start.day == 5
    assert chosen.comparisons[0].own == own
    assert chosen.rivals[rival].title == ""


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
    snapshot = {"asin": rival, "brand": "External", "estimated_revenue": 321, "price": 28.45,
                "bsr": 304, "bsr_category": "ExampleDept", "rating": 4.6, "review_count": 1237,
                "estimated_monthly_sales": 11, "helium10_fields": fields + ["rating"]}
    for ix, extra in enumerate(({}, {"account_id": unrelated.id}, {"marketplace": "DE"},
                                {"source_asin": "B0OWN00002"}, {"last_refreshed_at": stamp},
                                {"completed_at": stamp.replace(year=2024)}, {"completed_at": stamp.replace(day=2)})):
        base = dict(account_id=account.id, organization_id=org.id, marketplace="IT", source_asin=own,
                    product_snapshot={"asin": own, "price": 31.37},
                    status="completed", completed_at=stamp.replace(day=20+ix))
        base.update(extra)
        pg.add(MarketResearchReport(**base, competitor_data=[
            dict(snapshot, estimated_revenue=321+ix), dict(snapshot, asin="B0OWN00002"),
            dict(snapshot, asin="B0OTHER001", marketplace="DE")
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
    assert list(review.snapshots) == [rival]
    assert review.snapshots[rival].day == stamp.date()
    assert review.snapshots[rival].reference == own
    assert review.snapshots[rival].reference_price == Decimal("31.37")
    text = _text(await generate_strategy_deck(pg, scope))
    assert "External" in text and "Private" not in text and "Excluded" not in text
    assert "Concorrenti per prodotto" in text and "28,45" in text and "4,6*" in text and "ExampleDept" in text
    hidden = _text(await generate_strategy_deck(pg, replace(scope, presentation_mode=True)))
    for marker in ("External", "Private", "28,45", "31,37", "4,6*", "ExampleDept", own, rival):
        assert marker not in hidden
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
    assert not explicit.snapshots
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
