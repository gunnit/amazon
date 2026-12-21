"""Incomplete MT360 results must never be used to calculate market share."""
import asyncio

import pytest

from app.core import helium10
from app.services.brand_analysis_service import (
    BrandAnalysisDataError, build_brand_analysis_pptx, calculate_brand_metrics,
    partial_market_metrics, validate_pptx_bytes,
)
from app.services.brand_analysis_sources import Helium10MarketDataSource


def product(n, amount):
    return {"asin": f"B0TEST{n:04d}", "totalRevenue": amount, "totalSales": amount,
            "brand": "Acme", "title": f"Product {n}"}


def provider(retry):
    client = helium10.Helium10Client(helium10.DEFAULT_MCP_URL, api_key="local")
    calls = []

    def fixture_call(name, args):
        assert name == "get_market_products"
        calls.append(args)
        first = [product(1, 123.000000000001), product(2, 45)]
        return {"data": {"data": retry if "sort" in args else first, "total": 3,
                         "has_more": False, "last_page": 1}}

    client.call_tool = fixture_call
    return client, calls


PARAMS = (42, "2025-01-01", "2025-12-31")


@pytest.fixture
def overlapping_pages(monkeypatch):
    monkeypatch.setattr(helium10, "MT360_PAGE_SIZE", 2)
    client = helium10.Helium10Client(helium10.DEFAULT_MCP_URL, api_key="local")
    calls = []
    primary = [
        {"data": [product(1, 120), product(2, 45)], "total": 4},
        {"data": [product(2, 45), product(3, 10)], "total": 4},
    ]
    alternate = [
        {"data": [product(4, 0), product(3, 10)], "total": 4},
        {"data": [product(2, 45), product(1, 120)], "total": 4},
    ]

    def fixture_call(name, args):
        assert name == "get_market_products"
        calls.append(args)
        pages = alternate if "sort" in args else primary
        page = args["page"]
        return {"data": {**pages[page - 1], "last_page": len(pages), "has_more": page < len(pages)}}

    client.call_tool = fixture_call
    return client, calls, primary, alternate


def test_overlap_recovers_complete_range_and_caches_only_verified_products(overlapping_pages):
    client, calls, _, _ = overlapping_pages
    rows = client.market_products(*PARAMS, parent_data_mode=True, max_pages=4)
    assert rows == [product(1, 120), product(2, 45), product(3, 10), product(4, 0)]
    assert client.market_products(*PARAMS, parent_data_mode=True) == rows
    assert [call["page"] for call in calls] == [1, 2, 1, 2]
    assert calls[0]["parent_data_mode"] == 1
    assert calls[2] == {**calls[0], "sort": "-createdAt"}
    assert calls[3] == {**calls[2], "page": 2}


@pytest.mark.parametrize("change", [
    {"data": [dict(product(2, 45), totalSales=44), product(3, 10)]},
    {"data": [dict(product(2, 45), totalRevenue=46), product(3, 10)]},
    {"data": [dict(product(2, 45), brand="Other"), product(3, 10)]},
    {"data": [product(3, 10), product(3, 10)]},
    {"data": [product(2, 45), dict(product(3, 10), asin="")]},
    {"total": 3},
    {"total": 5},
], ids=["conflicting-units", "conflicting-revenue", "brand", "same-page", "missing-asin", "total-down", "total-up"])
def test_invalid_pages_cannot_be_rescued_by_a_clean_alternate(overlapping_pages, change):
    client, calls, primary, _ = overlapping_pages
    primary[1].update(change)
    with pytest.raises(helium10.IncompleteMarketError) as error:
        client.market_products(*PARAMS)
    assert not isinstance(error.value, helium10.PartialMarketRows)
    assert len(calls) == 2


@pytest.mark.parametrize("change", [
    # Product 3 follows the repeated ASIN on the original second page.
    {"data": [product(4, 0), product(5, 10)]},
    {"data": [product(4, 0), dict(product(3, 10), totalRevenue=11)]},
    {"data": [product(4, 0), dict(product(3, 10), totalSales=11)]},
    {"data": [product(4, 0)]},
    {"data": [product(2, 45), product(3, 10)]},
    {"total": 3},
], ids=["known-row-lost", "changed-revenue", "changed-units", "short", "repeated", "total-drift"])
def test_unverified_alternate_never_returns_partial_products_or_populates_cache(overlapping_pages, change):
    client, calls, _, alternate = overlapping_pages
    alternate[0].update(change)
    for _ in range(2):
        before = len(calls)
        with pytest.raises(helium10.IncompleteMarketError) as error:
            client.market_products(*PARAMS, max_pages=4)
        assert not isinstance(error.value, helium10.PartialMarketRows)
        assert 3 <= len(calls) - before <= 4


def test_overlap_recovery_requires_budget_for_a_full_second_pass(overlapping_pages):
    client, calls, _, _ = overlapping_pages
    with pytest.raises(helium10.IncompleteMarketError) as error:
        client.market_products(*PARAMS, max_pages=3)
    assert not isinstance(error.value, helium10.PartialMarketRows)
    assert len(calls) == 2


def test_zero_sales_product_recovered_by_sort_and_cached():
    client, calls = provider([product(3, 0), product(1, 123), product(2, 45)])
    items = client.market_products(*PARAMS, parent_data_mode=True)
    assert [row["totalSales"] for row in items] == [123, 45, 0]
    assert client.market_products(*PARAMS, parent_data_mode=True) == items
    assert len(calls) == 2
    assert calls[1] == {**calls[0], "sort": "-createdAt"}
    assert calls[0]["parent_data_mode"] == 1


@pytest.mark.parametrize("retry", [
    [product(1, 123), product(2, 45)],
    [product(1, 123), product(2, 45.01), product(3, 0)],
    [product(1, 123), product(2, 45), product(3, float("nan"))],
    [product(1, 123), product(4, 45), product(3, 0)],
])
def test_short_or_inconsistent_results_cannot_be_cached_or_used_in_snapshots(retry):
    client, calls = provider(retry)
    for _ in range(2):
        with pytest.raises(helium10.PartialMarketRows) as info:
            client.market_products(*PARAMS)
        assert info.value.expected == 3 and len(info.value.rows) == 2
    assert len(calls) == 4


def test_recovery_respects_original_page_budget():
    client, calls = provider([product(3, 0), product(1, 123), product(2, 45)])
    with pytest.raises(helium10.PartialMarketRows):
        client.market_products(*PARAMS, max_pages=1)
    assert len(calls) == 1


def test_annual_shortfall_yields_only_product_observations_and_explicit_coverage():
    client, _ = provider([product(1, 123), product(2, 45)])
    adapter = Helium10MarketDataSource(42, client=client, market={"name": "Italian market", "marketplace": "IT"})
    years = [asyncio.run(adapter.fetch_year(year)) for year in [2024, 2025]]
    with pytest.raises(BrandAnalysisDataError, match="partial"):
        calculate_brand_metrics(*years, brand_name="Acme")
    metrics = partial_market_metrics(*years, brand_name="Acme", language="it", details=adapter.describe()["details"])
    assert metrics["partial_market"]["2025"]["received"] == 2
    assert metrics["partial_market"]["2025"]["expected"] == 3
    assert metrics["prospect"]["source"]["scope"] == "brand"
    assert metrics["limitations"]["has_limitations"]
    assert not {"market_share_2025", "total_revenue_2025", "yoy_percent"}.intersection(metrics)
    result = validate_pptx_bytes(build_brand_analysis_pptx(metrics, {}, "it"))
    assert result["slide_count"] == 4
    with pytest.raises(BrandAnalysisDataError, match="brand"):
        partial_market_metrics(*years, brand_name="Other", language="it", details=adapter.describe()["details"])
