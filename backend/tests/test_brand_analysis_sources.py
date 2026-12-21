"""Tests for the Brand Analysis data source adapters."""
import asyncio
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.brand_analysis_service import (  # noqa: E402
    BrandAnalysisService,
    InsufficientDataError,
    inspect_internal_sales_data_coverage,
)
from app.services.brand_analysis_sources import (  # noqa: E402
    AmazonAccountDataSource,
    ManualUploadDataSource,
)


class FakeResult:
    def __init__(self, *, rows=None, scalar=None, scalars=None, one=None):
        self._rows = rows or []
        self._scalar = scalar
        self._scalars = scalars or []
        self._one = one
        self._return_scalars = False

    def all(self):
        return self._scalars if self._return_scalars else self._rows

    def scalar_one_or_none(self):
        return self._scalar

    def one(self):
        return self._one if self._one is not None else (len(self._rows), len(self._rows), None, None)

    def scalars(self):
        self._return_scalars = True
        return self


class FakeDb:
    def __init__(self, rows, products=None, year_summary=None):
        self.rows = rows
        self.products = products or {}
        self.year_summary = year_summary
        self.execute_calls = 0

    async def execute(self, statement):
        self.execute_calls += 1
        statement_text = str(statement)
        if "count(" in statement_text.lower():
            if self.year_summary is not None:
                return FakeResult(one=self.year_summary)
            return FakeResult(one=(len(self.rows), len({row[0] for row in self.rows}), date(2025, 1, 1), date(2025, 12, 31)))
        if "FROM products" in statement_text:
            # The tests use one product snapshot unless they explicitly pass
            # an ASIN-keyed product map; SQLAlchemy bind values are not needed
            # because remote enrichment is monkeypatched below.
            if "products.asin =" in statement_text:
                product = self.products.get("__next__")
                return FakeResult(scalar=product)
            return FakeResult(scalars=self.products.get("__all__", []))
        return FakeResult(rows=self.rows)


def _csv_bytes(rows: list[dict]) -> bytes:
    return pd.DataFrame(rows).to_csv(index=False).encode("utf-8")


def _sample_rows() -> list[dict]:
    return [
        {"ASIN": "B001", "Product Name": "Knife", "Total Revenue": "100"},
        {"ASIN": "B002", "Product Name": "Pan", "Total Revenue": "50"},
    ]


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.asyncio
async def test_brand_year_totals_include_business_orders_once():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AmazonAccount, AccountType
    from app.models.sales_data import SalesData
    from app.models.user import Organization

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Test shop", slug=f"business-sales-{uuid4().hex}")
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_name="Example", account_type=AccountType.SELLER,
                                    marketplace_country="IT", marketplace_id="EXAMPLE", seller_id="EXAMPLE")
            db.add(account)
            await db.flush()
            asin = "B0EXAMPLE1"
            db.add(SalesData(account_id=account.id, asin=asin, date=date(2025, 6, 8),
                             ordered_product_sales=27.30, ordered_product_sales_b2b=27.30,
                             units_ordered=3, units_ordered_b2b=3))
            await db.flush()
            source = AmazonAccountDataSource(db, account.id, org.id, asin_list=[asin])
            source._catalog_cache[asin] = {"title": "Sample item"}
            record = (await source.fetch_year(2025)).rows.iloc[0]
            assert record["revenue"] == 27.3
            assert record["units"] == 3
    finally:
        await engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["B0EXAMPLE2", None])
async def test_brand_uses_current_seller_year_report_once_and_rejects_stale_receipts(other):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.sales_data import SalesData, SellerAsinPeriod
    from app.models.user import Organization
    from app.services.data_extraction import DAILY_TOTAL_ASIN

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Seller shop", slug=f"brand-seller-{uuid4().hex}")
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_name="Example", account_type=AccountType.SELLER,
                                    marketplace_country="IT", marketplace_id="EXAMPLE")
            db.add(account)
            await db.flush()
            asin = "B0EXAMPLE1"
            # The product was first sold in 2025. Only the annual CHILD reports prove this.
            for year, product in [(2024, other), (2025, asin)]:
                db.add(SellerAsinPeriod(
                    account_id=account.id, start_date=date(year, 1, 1), end_date=date(year, 12, 31),
                    captured_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    metrics={product: {"units": 5, "orders": 3, "revenue": "95.20", "currency": "EUR"}} if product else {},
                ))
            await db.flush()
            source = AmazonAccountDataSource(db, account.id, org.id, asin_list=[asin])
            source._fetch_catalog_via_market_research = AsyncMock(return_value={"title": "Sample item"})
            coverage = await inspect_internal_sales_data_coverage(db, account, now=datetime(2026, 6, 1))
            assert coverage["classifications"] == {"2024": "complete", "2025": "complete"}
            assert not coverage["needs_sync"]
            assert coverage["years"]["2024"]["annual_aggregate_only"] is True
            assert (await source.fetch_year(2024)).rows.iloc[0]["revenue"] == 0

            # Overlapping provisional data must never be added to period totals.
            db.add(SalesData(account_id=account.id, asin=asin, date=date(2025, 6, 8),
                             ordered_product_sales=10, units_ordered=1))
            await db.flush()
            record = (await source.fetch_year(2025)).rows.iloc[0]
            assert (record["revenue"], record["units"]) == (95.2, 5)
            assert source.year_diagnostics[2025]["complete_year"] is True

            db.add(SalesData(account_id=account.id, asin=DAILY_TOTAL_ASIN, date=date(2025, 6, 8),
                             asin_revision_at=datetime(2026, 1, 2, tzinfo=timezone.utc)))
            await db.flush()
            coverage = await inspect_internal_sales_data_coverage(db, account, now=datetime(2026, 6, 1))
            assert coverage["classifications"]["2025"] == "recoverable_gap"
            record = (await source.fetch_year(2025)).rows.iloc[0]
            assert (record["revenue"], record["units"]) == (10, 1)
    finally:
        await engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.asyncio
async def test_vendor_preflight_and_analysis_agree_on_shipped_data():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.sales_data import SalesData
    from app.models.user import Organization

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Vendor shop", slug=f"brand-vendor-{uuid4().hex}")
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_name="Example", account_type=AccountType.VENDOR,
                                    marketplace_country="IT", marketplace_id="EXAMPLE")
            db.add(account)
            await db.flush()
            asin = "B0EXAMPLE1"
            for month in range(1, 13):
                db.add(SalesData(account_id=account.id, asin=asin, date=date(2025, month, 10),
                                 ordered_product_sales=100, units_ordered=5))
            await db.flush()
            coverage = await inspect_internal_sales_data_coverage(db, account, years=(2025,), now=datetime(2026, 6, 1))
            assert coverage["years"]["2025"]["row_count"] == 0
            assert coverage["needs_sync"]
            source = AmazonAccountDataSource(db, account.id, org.id, asin_list=[asin])
            source._fetch_catalog_via_market_research = AsyncMock(return_value={"title": "Sample item"})
            with pytest.raises(InsufficientDataError):
                await source.fetch_year(2025)
            db.add(SalesData(account_id=account.id, asin=asin, date=date(2025, 2, 4),
                             ordered_product_sales=100, units_ordered=5, shipped_revenue=60, shipped_units=3))
            await db.flush()
            record = (await source.fetch_year(2025)).rows.iloc[0]
            assert (record["revenue"], record["units"]) == (60, 3)
    finally:
        await engine.dispose()


def test_manual_upload_data_source_parses_existing_files():
    files = {
        2024: (_csv_bytes(_sample_rows()), "2024.csv"),
        2025: (_csv_bytes(_sample_rows()), "2025.csv"),
    }
    source = ManualUploadDataSource(source_files=files)

    parsed = _run(source.fetch_year(2025))
    assert parsed.row_count == 2
    assert parsed.source_name == "manual_upload"
    assert parsed.year == 2025
    assert parsed.validation is not None
    assert "asin" in parsed.validation.detected_mapping


def test_manual_upload_data_source_raises_insufficient_when_year_missing():
    files = {2025: (_csv_bytes(_sample_rows()), "2025.csv")}
    source = ManualUploadDataSource(source_files=files)

    try:
        _run(source.fetch_year(2024))
    except InsufficientDataError as exc:
        assert exc.year == 2024
        assert exc.source_name == "manual_upload"
    else:
        raise AssertionError("Expected InsufficientDataError")


@pytest.mark.parametrize("country, currency", [("GB", "GBP"), ("US", "USD"), ("IT", "EUR"), ("ZZ", None)])
def test_brand_enrichment_uses_marketplace_currency_for_fba_fees(monkeypatch, country, currency):
    from app.services import market_research_service

    source = AmazonAccountDataSource(db=FakeDb([]), account_id=uuid4(), organization_id=uuid4())
    client = SimpleNamespace(
        is_vendor=False,
        marketplace=SimpleNamespace(name=country),
        estimate_fba_fee_for_asin=Mock(return_value=Decimal("2.50")),
    )
    monkeypatch.setattr(source, "_build_sp_api_client", AsyncMock(return_value=client))
    monkeypatch.setattr(market_research_service, "_fetch_product_data", lambda *_args, **_kw: {"price": 14.50})
    product = _run(source._fetch_catalog_via_market_research("B0TEST0001"))
    if currency:
        client.estimate_fba_fee_for_asin.assert_called_once_with("B0TEST0001", 14.50, currency=currency)
        assert product["estimated_fba_fees"] == 2.50
    else:
        client.estimate_fba_fee_for_asin.assert_not_called()
        assert product["fee_source"] == "unavailable"


def test_amazon_account_data_source_success_path_enriches_internal_rows():
    account_id = uuid4()
    org_id = uuid4()
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 12, Decimal("1234.50"))]),
        account_id=account_id,
        organization_id=org_id,
        brand_filter="Acme",
    )

    async def fake_catalog(asin: str):
        return {
            "asin": asin,
            "title": "Chef Knife",
            "brand": "Acme",
            "category": "Kitchen",
            "subcategory": "Knives",
            "price": 102.88,
            "rating": 4.7,
            "review_count": 31,
            "images_count": 8,
            "sellers_count": 2,
            "buy_box_owner": "Seller A",
            "bsr": 12345,
            "status": "active",
        }

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))
    row = parsed.rows.iloc[0]

    assert parsed.source_name == "internal"
    assert row["asin"] == "B001"
    assert row["product_name"] == "Chef Knife"
    assert row["brand"] == "Acme"
    assert row["category"] == "Kitchen"
    assert row["subcategory"] == "Knives"
    assert row["revenue"] == 1234.5
    assert row["units"] == 12
    assert row["image_count"] == 8
    assert row["seller_count"] == 2
    assert row["reseller_count"] == 2
    assert row["buy_box_seller"] == "Seller A"
    assert row["status"] == "active"


def test_amazon_account_data_source_filters_by_brand_from_market_research():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 1, Decimal("10")), ("B002", 1, Decimal("20"))]),
        account_id=uuid4(),
        organization_id=uuid4(),
        brand_filter="Acme",
    )

    async def fake_catalog(asin: str):
        return {
            "asin": asin,
            "title": asin,
            "brand": "Acme" if asin == "B001" else "Other Brand",
            "category": "Kitchen",
        }

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))
    assert list(parsed.rows["asin"]) == ["B001"]


def test_job_scope_cannot_collapse_to_all_sales_on_whitespace():
    from app.schemas.brand_analysis import BrandAnalysisCreate

    db = SimpleNamespace(add=Mock(), flush=AsyncMock(), refresh=AsyncMock())
    service = BrandAnalysisService(db)

    def create(**fields):
        return _run(service.create_job(org_id=uuid4(), user_id=uuid4(), data=BrandAnalysisCreate(**fields)))

    with pytest.raises(ValueError, match="brand_name"):
        create(brand_name="   ")
    with pytest.raises(ValueError, match="asin_list"):
        create(brand_name="Acme", market_type="asin", asin_list=[" "])
    db.add.assert_not_called()
    assert create(brand_name=" Acme ", market_query=" ").market_query == "Acme"


def test_failed_brand_discovery_never_attributes_unidentified_account_sales():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 1, Decimal("10")), ("B002", 1, Decimal("20"))]),
        account_id=uuid4(), organization_id=uuid4(), brand_filter="Acme",
    )
    source._fetch_catalog_via_market_research = AsyncMock(return_value={})
    with pytest.raises(InsufficientDataError, match="No ASIN matched brand filter") as error:
        _run(source.fetch_year(2025))
    assert error.value.error_code == "insufficient_yearly_data"


def test_known_brand_requires_2024_history_and_accepts_title_only_matches():
    db = FakeDb(rows=[], products={"__all__": [SimpleNamespace(asin="B001", title="Acme kitchen knife")]})
    source = AmazonAccountDataSource(
        db=db, account_id=uuid4(), organization_id=uuid4(), brand_filter="Acme",
    )
    source._fetch_catalog_via_market_research = AsyncMock(return_value={})
    with pytest.raises(InsufficientDataError) as error:
        _run(source.fetch_year(2024))
    assert error.value.year == 2024
    source._fetch_catalog_via_market_research.assert_not_awaited()

    db.rows = [("B001", 2, Decimal("20")), ("B002", 1, Decimal("40"))]
    parsed = _run(source.fetch_year(2025))
    assert list(parsed.rows["asin"]) == ["B001"]
    assert parsed.rows.iloc[0]["revenue"] == 20


def test_catalog_checkpoints_allow_cancellation_during_enrichment(monkeypatch):
    from app.services import brand_analysis_sources

    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 1, Decimal("10")), ("B002", 1, Decimal("20"))]),
        account_id=uuid4(), organization_id=uuid4(), asin_list=["B001", "B002"],
    )
    source._fetch_catalog_via_market_research = AsyncMock(return_value={"title": "Sample"})
    source.catalog_checkpoint = AsyncMock(side_effect=[None, asyncio.CancelledError()])
    monkeypatch.setattr(brand_analysis_sources, "monotonic", Mock(side_effect=[0, 20]))
    with pytest.raises(asyncio.CancelledError):
        _run(source.fetch_year(2025))
    source.catalog_checkpoint.assert_awaited_with(2025, 1, 2)
    source._fetch_catalog_via_market_research.assert_awaited_once_with("B001")


def test_amazon_account_data_source_filters_by_explicit_asin_list():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 1, Decimal("10")), ("B002", 1, Decimal("20"))]),
        account_id=uuid4(),
        organization_id=uuid4(),
        asin_list=["b002"],
    )

    async def fake_catalog(asin: str):
        return {"asin": asin, "title": asin, "brand": "Acme", "category": "Kitchen"}

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))
    assert list(parsed.rows["asin"]) == ["B002"]


def test_amazon_account_data_source_includes_local_brand_asins_without_sales_as_zero():
    product_1 = SimpleNamespace(
        asin="B001",
        title="Acme Knife",
        brand="Acme",
        category="Kitchen",
        subcategory="Knives",
        current_price=Decimal("19.99"),
        current_bsr=321,
        review_count=44,
        rating=Decimal("4.4"),
        is_active=True,
        is_available=True,
    )
    product_2 = SimpleNamespace(
        asin="B002",
        title="Acme Pan",
        brand="Acme",
        category="Kitchen",
        subcategory="Pans",
        current_price=Decimal("29.99"),
        current_bsr=654,
        review_count=8,
        rating=Decimal("4.1"),
        is_active=True,
        is_available=True,
    )
    source = AmazonAccountDataSource(
        db=FakeDb(
            rows=[("B001", 3, Decimal("60"))],
            products={"__all__": [product_1, product_2]},
        ),
        account_id=uuid4(),
        organization_id=uuid4(),
        brand_filter="Acme",
    )

    async def fake_catalog(asin: str):
        return source._catalog_cache.get(asin, {"asin": asin, "brand": "Acme", "title": asin})

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))

    by_asin = {row.asin: row for row in parsed.rows.itertuples(index=False)}
    assert set(by_asin) == {"B001", "B002"}
    assert by_asin["B001"].revenue == 60
    assert by_asin["B002"].revenue == 0
    assert by_asin["B002"].status == "inactive"
    assert source.year_diagnostics[2025]["zero_revenue_asins_count"] == 1


def test_amazon_account_data_source_discovers_brand_asins_via_market_research_search():
    class FakeClient:
        def search_catalog_by_keyword(self, query, max_results=80, brand_names=None):
            assert query == "Acme"
            assert brand_names == ["Acme"]
            return [
                {"asin": "B001", "title": "Acme Knife", "brand": "Acme", "category": "Kitchen"},
                {"asin": "B003", "title": "Acme Spoon", "brand": "ACME", "category": "Kitchen"},
                {"asin": "B004", "title": "Other Spoon", "brand": "Other", "category": "Kitchen"},
            ]

    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 2, Decimal("40"))]),
        account_id=uuid4(),
        organization_id=uuid4(),
        brand_filter="Acme",
    )

    async def fake_client():
        return FakeClient()

    async def fake_catalog(asin: str):
        return source._catalog_cache.get(asin, {"asin": asin, "brand": "Acme", "title": asin})

    source._build_sp_api_client = fake_client  # type: ignore[method-assign]
    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))

    assert list(parsed.rows["asin"]) == ["B001", "B003"]
    assert parsed.rows.loc[parsed.rows["asin"] == "B003", "revenue"].iloc[0] == 0
    assert source.discovered_asins == {"B001", "B003"}


def test_amazon_account_data_source_raises_for_missing_year_data():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[]),
        account_id=uuid4(),
        organization_id=uuid4(),
    )

    try:
        _run(source.fetch_year(2024))
    except InsufficientDataError as exc:
        assert exc.year == 2024
        assert exc.source_name == "internal"
        assert "no synced sales_data" in str(exc)
    else:
        raise AssertionError("Expected InsufficientDataError")


def test_amazon_account_data_source_raises_for_missing_2025_data():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[]),
        account_id=uuid4(),
        organization_id=uuid4(),
    )

    try:
        _run(source.fetch_year(2025))
    except InsufficientDataError as exc:
        assert exc.year == 2025
        assert exc.source_name == "internal"
    else:
        raise AssertionError("Expected InsufficientDataError")


def test_amazon_account_data_source_uses_local_product_snapshot_when_available():
    product = SimpleNamespace(
        title="Local Knife",
        account=SimpleNamespace(account_type="seller"),
        brand="Acme",
        category="Kitchen",
        subcategory="Knives",
        current_price=Decimal("19.99"),
        current_bsr=321,
        review_count=44,
        rating=Decimal("4.4"),
        is_active=True,
        is_available=True,
    )
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 2, Decimal("40"))], products={"__next__": product}),
        account_id=uuid4(),
        organization_id=uuid4(),
    )

    async def fake_catalog(_asin: str):
        return {}

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    parsed = _run(source.fetch_year(2025))
    row = parsed.rows.iloc[0]
    assert row["product_name"] == "Local Knife"
    assert row["price"] == 19.99
    assert row["reviews"] == 44
    assert row["bsr"] == 321


def test_amazon_account_data_source_marks_partial_catalog_enrichment():
    source = AmazonAccountDataSource(
        db=FakeDb(rows=[("B001", 1, Decimal("10")), ("B002", 1, Decimal("20"))]),
        account_id=uuid4(),
        organization_id=uuid4(),
    )

    async def fake_catalog(asin: str):
        return {"asin": asin, "title": "Good", "brand": "Acme"} if asin == "B001" else {"asin": asin}

    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]

    _run(source.fetch_year(2025))
    assert source.enrichment_partial is True


class FakeDbWithHistory(FakeDb):
    """FakeDb whose "has this account ever sold the scope" probe has its own rows."""

    def __init__(self, rows, ever_sold_rows, **kwargs):
        super().__init__(rows, **kwargs)
        self.ever_sold_rows = ever_sold_rows

    async def execute(self, statement):
        statement_text = str(statement)
        if "FROM sales_data" in statement_text and "LIMIT" in statement_text:
            self.execute_calls += 1
            return FakeResult(rows=self.ever_sold_rows)
        return await super().execute(statement)


class _BrandSearchClient:
    def __init__(self, brand):
        self.brand = brand

    def search_catalog_by_keyword(self, query, max_results=80, brand_names=None):
        return [
            {"asin": "B010", "title": f"{self.brand} Paste", "brand": self.brand, "category": "Baby"},
            {"asin": "B011", "title": f"{self.brand} Wipes", "brand": self.brand, "category": "Baby"},
        ]


def _brand_source(db, brand):
    source = AmazonAccountDataSource(
        db=db,
        account_id=uuid4(),
        organization_id=uuid4(),
        brand_filter=brand,
    )
    catalog_calls: list[str] = []

    async def fake_client():
        return _BrandSearchClient(brand)

    async def fake_catalog(asin: str):
        catalog_calls.append(asin)
        return source._catalog_cache.get(asin, {"asin": asin, "brand": brand, "title": asin})

    source._build_sp_api_client = fake_client  # type: ignore[method-assign]
    source._fetch_catalog_via_market_research = fake_catalog  # type: ignore[method-assign]
    return source, catalog_calls


def test_amazon_account_data_source_refuses_brand_the_account_never_sold():
    # The account has plenty of its own sales, but none for the analysed
    # brand: its revenue is unknown, not zero, so the job must stop and ask
    # for external data instead of building a "€0, 100% inactive" deck.
    account_with_sales = (500, 40, date(2025, 1, 1), date(2025, 12, 31))
    db = FakeDbWithHistory(rows=[], ever_sold_rows=[], year_summary=account_with_sales)
    source, catalog_calls = _brand_source(db, "Fiocchi")

    try:
        _run(source.fetch_year(2024))
    except InsufficientDataError as exc:
        assert exc.error_code == "brand_not_sold_by_account"
        assert exc.year == 2024
        assert exc.source_name == "internal"
        assert "Fiocchi" in str(exc)
    else:
        raise AssertionError("Expected InsufficientDataError")
    assert catalog_calls == []


def test_amazon_account_data_source_keeps_zero_year_for_brand_sold_in_other_years():
    # An own brand with no sales in one year still gets zero-revenue rows:
    # the account did sell it, so zero is a real figure for that year.
    account_with_sales = (500, 40, date(2025, 1, 1), date(2025, 12, 31))
    db = FakeDbWithHistory(rows=[], ever_sold_rows=[("B010",)], year_summary=account_with_sales)
    source, _ = _brand_source(db, "Acme")

    parsed = _run(source.fetch_year(2024))

    assert sorted(parsed.rows["asin"]) == ["B010", "B011"]
    assert set(parsed.rows["revenue"]) == {0}
