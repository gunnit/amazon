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
