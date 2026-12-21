"""Prospect deck from a Helium 10 Market Tracker 360 market (no network).

Synthetic rows only: made-up brands ("Testbrand", "Otherbrand") and B0TEST
ASINs in the shape ``get_market_products`` returns.
"""
import asyncio
from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas.brand_analysis import BrandAnalysisCreate  # noqa: E402
from app.services.brand_analysis.prospect import build_prospect_metrics  # noqa: E402
from app.services.brand_analysis_service import (  # noqa: E402
    BrandAnalysisDataError,
    assess_data_completeness,
    brand_rows,
    build_brand_analysis_pptx,
    calculate_brand_metrics,
    validate_pptx_bytes,
)
from app.services.brand_analysis_sources import (  # noqa: E402
    EXPORT_ROW_KEYS,
    Helium10MarketDataSource,
    mt360_latest_end,
    mt360_row,
)

MARKET = {"id": 42, "name": "Testbrand", "marketplace": "IT", "type": 2, "parentDataMode": False}


def _item(n, revenue, units, *, brand="Testbrand", bb="Amazon", best="2025-07", pack=1, title=None):
    return {
        "asin": f"B0TEST{n:04d}",
        "title": title or f"Testbrand, Pasta di legumi {n}, Confezione da 250 g",
        "brand": brand,
        "manufacturer": "Testbrand Spa",
        "totalRevenue": revenue,
        "totalSales": units,
        "price": round(revenue / units, 2) if units else None,
        "rating": 4.5,
        "reviews": 120 + n,
        "numberOfImages": 7,
        "sellersQty": 2,
        "bbSeller": bb,
        "bsr": 1000 + n,
        "FBA": "AMZ",
        "fbaFee": 3.5,
        "bestMonth": best,
        "packageQuantity": pack,
        "subCategories": [
            {"nodeId": "1", "title": "Pasta corta", "pathByName": ["Alimentari e cura della casa", "Pasta"]}
        ],
    }


YEARS = {
    2025: [
        _item(1, 30000.0, 10000),
        _item(2, 12000.0, 4000, bb="Farmacia Test"),
        _item(3, 6000.0, 1000, pack=6, title="Testbrand Pasta 6 confezioni da 250 g"),
        _item(4, 0.0, 0),
        _item(9, 50000.0, 20000, brand="Otherbrand"),
    ],
    2024: [
        _item(1, 20000.0, 7000),
        _item(2, 10000.0, 3500, bb="Farmacia Test"),
        _item(9, 40000.0, 16000, brand="Otherbrand"),
    ],
}


class FakeClient:
    def __init__(self, years=YEARS, markets=(MARKET,)):
        self.years = years
        self.markets = list(markets)
        self.calls = []

    def list_markets(self):
        self.calls.append(("list_markets",))
        return self.markets

    def market_products(self, market_id, date_from, date_to, *, parent_data_mode=False):
        self.calls.append(("market_products", market_id, date_from, date_to, parent_data_mode))
        return self.years.get(int(date_from[:4]), [])


def _source(client=None, today=date(2026, 11, 17)):
    return Helium10MarketDataSource(market_id=42, client=client or FakeClient(), today=today)


def test_fractional_estimates_and_zero_revenue_competitors_match_the_deck():
    client = FakeClient(years={
        2024: [_item(1, 80, 18.2), _item(2, 20, 6, brand="Competitor")],
        2025: [_item(1, 60, 10.45), _item(3, 80, 11.48), _item(2, 0, 0, brand="Competitor")],
    })
    source = _source(client)
    before, after = (asyncio.run(source.fetch_year(year)) for year in (2024, 2025))
    metrics = calculate_brand_metrics(before, after, brand_name="Testbrand")
    prospect = build_prospect_metrics(
        brand_rows(before.rows, "Testbrand", exact=True), brand_rows(after.rows, "Testbrand", exact=True),
        brand_name="Testbrand",
    )
    assert metrics["total_units_sold_2025"] == round(prospect["units_2025"]) == 22
    assert metrics["market_share_2024"] == 80
    assert metrics["market_share_2025"] is None
    assert metrics["market_size_2025"] is None
    assert metrics["market_analysis"]["status"] == "not_available"
    assert "SP-API" not in metrics["market_analysis"]["limitation"]
    assert metrics["seller_buy_box_summary"]["offer_count_available"] is False
    assert assess_data_completeness(before, after)["optional_fields_complete"] is True
    after.rows["sellers"] = None
    assert assess_data_completeness(before, after)["missing_optional_fields_2025"] == ["sellers"]


def test_latest_end_follows_the_saturday_cutoff():
    assert mt360_latest_end(date(2026, 11, 17)) == date(2026, 11, 7)  # Tuesday
    assert mt360_latest_end(date(2026, 11, 14)) == date(2026, 11, 14)  # Saturday
    assert mt360_latest_end(date(2026, 11, 15)) == date(2026, 11, 14)  # Sunday


def test_row_mapping_matches_the_export_shape():
    row = mt360_row(_item(3, 6000.0, 1000, pack=6))
    assert set(row) == set(EXPORT_ROW_KEYS)
    assert row["asin"] == "B0TEST0003"
    assert row["revenue"] == 6000.0 and row["units"] == 1000.0
    assert row["subcategory"] == "Pasta corta"
    assert row["category"] == "Alimentari e cura della casa"
    assert row["buy_box_owner"] == "Amazon"
    assert row["best_sales_period"] == "2025-07"
    assert row["unit_count"] == 6.0


def test_fetch_year_reads_the_calendar_year_of_the_market():
    client = FakeClient()
    parsed = asyncio.run(_source(client).fetch_year(2025))
    assert parsed.source_name == "helium10_mt360"
    assert parsed.row_count == 5
    assert ("market_products", 42, "2025-01-01", "2025-12-31", False) in client.calls
    assert parsed.rows["revenue"].sum() == pytest.approx(98000.0)


def test_unknown_market_is_a_clear_error():
    source = _source(FakeClient(markets=()))
    with pytest.raises(BrandAnalysisDataError, match="not in the connected Helium 10 account"):
        asyncio.run(source.fetch_year(2025))


def test_missing_provider_amount_does_not_make_zero_sales():
    item = _item(3, 60.0, 3)
    item.pop("totalRevenue")
    client = FakeClient(years={2025: [item, _item(4, 99.0, 5)]})
    with pytest.raises(BrandAnalysisDataError, match="totalRevenue"):
        asyncio.run(_source(client).fetch_year(2025))


def test_non_euro_market_uses_provider_marketplace_and_currency():
    metrics = _deck_metrics()
    metrics["prospect"]["source"].update(marketplace="US", currency="USD", market_id=73)
    rendered = validate_pptx_bytes(build_brand_analysis_pptx(metrics, {}, language="it"))
    content = "\n".join(rendered["slide_texts"])
    assert "Amazon.com" in content
    assert "USD" in content
    assert "Amazon.it" not in content and "€" not in content


def test_unmatched_custom_brand_cannot_inherit_the_selected_market_total():
    from app.services.brand_analysis_service import mt360_brand_scope
    before = asyncio.run(_source().fetch_year(2024))
    after = asyncio.run(_source().fetch_year(2025))
    with pytest.raises(BrandAnalysisDataError, match="brand"):
        mt360_brand_scope(before, after, "Unrelated brand", "Example market")
    _, _, scope = mt360_brand_scope(before, after, "Example market", "Example market")
    assert scope == "market"
    before.rows = before.rows[before.rows["brand"] != "Testbrand"]
    one, two, scope = mt360_brand_scope(before, after, "Testbrand", "Example market")
    assert scope == "brand" and one.empty and len(two) == 4


def test_whole_market_deck_labels_all_brands_and_omits_brand_specific_buy_box_claims():
    metrics = _deck_metrics()
    metrics["prospect"]["source"].update(scope="market", marketplace="IT", currency="EUR", market_name="Example")
    result = validate_pptx_bytes(build_brand_analysis_pptx(metrics, {}, language="it"))
    assert "tutti i marchi" in result["slide_texts"][0].lower()
    assert all("Buy Box del marchio o di Amazon su" not in slide for slide in result["slide_texts"])
    from app.services.brand_analysis_service import build_fallback_narrative, build_metric_source_registry
    narrative = build_fallback_narrative(metrics, "it")
    assert "tutti i marchi" in narrative["overview"]
    assert "€" in narrative["overview"]
    assert build_metric_source_registry(metrics, "helium10_mt360")["total_revenue_2025"]["quality"] == "estimated"


def test_year_without_sales_is_a_clear_error():
    source = _source(FakeClient(years={2025: [_item(1, 0.0, 0)]}))
    with pytest.raises(BrandAnalysisDataError, match="no 2025 sales"):
        asyncio.run(source.fetch_year(2025))


def test_brand_rows_only_include_verified_labels():
    parsed = asyncio.run(_source().fetch_year(2025))
    assert set(brand_rows(parsed.rows, "testbrand")["brand"]) == {"Testbrand"}
    assert brand_rows(parsed.rows, "Nobrand").empty


def _deck_metrics(language="it"):
    source = _source()
    parsed_2024 = asyncio.run(source.fetch_year(2024))
    parsed_2025 = asyncio.run(source.fetch_year(2025))
    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Testbrand", language=language)
    metrics["prospect"] = build_prospect_metrics(
        brand_rows(parsed_2024.rows, "Testbrand"), brand_rows(parsed_2025.rows, "Testbrand"),
        brand_name="Testbrand",
    )
    metrics["prospect"]["source"] = {"kind": "helium10_mt360", "market_name": "Testbrand"}
    return metrics


def test_prospect_metrics_exclude_other_brands_in_the_market():
    prospect = _deck_metrics()["prospect"]
    assert prospect["revenue_2025"] == pytest.approx(48000.0)
    assert prospect["revenue_2024"] == pytest.approx(30000.0)


def test_deck_names_helium10_as_the_source():
    deck = validate_pptx_bytes(build_brand_analysis_pptx(_deck_metrics(), {}, language="it"))
    text = "\n".join(deck["slide_texts"])
    assert "Helium 10 Market Tracker 360" in text
    assert "export di prodotto caricati" not in text


def test_create_payload_accepts_a_market_id():
    payload = BrandAnalysisCreate(brand_name="Testbrand", mode="helium10_mt360", helium10_market_id=42)
    assert payload.helium10_market_id == 42
    with pytest.raises(ValueError):
        BrandAnalysisCreate(brand_name="Testbrand", mode="helium10_mt360", helium10_market_id=0)


def test_markets_endpoint_lists_and_caches(monkeypatch):
    from app.api.v1 import brand_analysis as api
    from app.core import helium10

    client = FakeClient()
    monkeypatch.setattr(helium10, "get_brand_client", lambda org_id: client)
    monkeypatch.setattr(api, "_markets_cache", {})

    organization = SimpleNamespace(id=uuid4())
    first = asyncio.run(api.list_helium10_markets(current_user=None, organization=organization))
    second = asyncio.run(api.list_helium10_markets(current_user=None, organization=organization))

    assert first == second
    assert first["connected"] is True
    assert first["markets"] == [
        {"id": 42, "name": "Testbrand", "marketplace": "IT", "type": "brands", "products": None}
    ]
    assert client.calls.count(("list_markets",)) == 1  # second call served from cache


def test_markets_endpoint_when_not_connected(monkeypatch):
    from app.api.v1 import brand_analysis as api
    from app.core import helium10

    monkeypatch.setattr(helium10, "get_brand_client", lambda org_id: None)
    result = asyncio.run(api.list_helium10_markets(current_user=None, organization=SimpleNamespace(id=uuid4())))
    assert result == {"connected": False, "markets": [], "error": None}


def test_amazon_held_buy_box_counts_with_the_brand_on_every_slide():
    deck = validate_pptx_bytes(build_brand_analysis_pptx(_deck_metrics(), {}, language="it"))
    text = "\n".join(deck["slide_texts"])
    # Testbrand rows: Amazon holds the Buy Box on 3 ASINs, a pharmacy on 1.
    assert "Buy Box del marchio o di Amazon su 3 ASIN" in text
    assert "Buy Box del marchio su 0 ASIN" not in text


@pytest.mark.parametrize("days,start", [(28, "2026-11-08"), (91, "2026-09-06")])
def test_market_snapshot_uses_complete_weeks_and_all_brands(days, start):
    rows = [
        {**_item(1, 150.25, 30), "reviews": 0, "rating": 6, "unrelated": "private"},
        {**_item(2, 650, 200, brand="Other"), "reviews": None},
    ]
    client = FakeClient(years={2026: rows}, markets=[{**MARKET, "parentDataMode": "false"}])
    result = _source(client, today=date(2026, 12, 14)).recent_market(days)
    assert result["total_revenue"] == 800.25
    assert result["total_units"] == 230
    assert result["currency"] == "EUR"
    assert result["source"] == "helium10_mt360"
    assert result["start_date"] == start and result["end_date"] == "2026-12-05"
    assert client.calls[-1] == ("market_products", 42, start, "2026-12-05", False)
    first, second = result["products"]
    assert first["brand"] == "Other" and first["reviews"] is None
    assert second["reviews"] == 0 and second["rating"] is None and "unrelated" not in second


def test_market_snapshot_empty_is_unknown_and_duplicates_do_not_inflate_totals():
    assert _source(FakeClient(years={})).recent_market(28)["total_revenue"] is None
    row = _item(3, 10.25, 5)
    with pytest.raises(BrandAnalysisDataError, match="repeated ASIN"):
        _source(FakeClient(years={2026: [row, row]})).recent_market(28)
    with pytest.raises(BrandAnalysisDataError, match="totalSales"):
        _source(FakeClient(years={2026: [{**row, "totalSales": False}]})).recent_market(28)


def test_mt360_excludes_similar_brand_names_even_when_present_both_years():
    from app.services.brand_analysis_service import mt360_brand_scope
    rows = [_item(1, 12, 2, brand="  TestBRAND "), _item(2, 50, 7, brand="Testbrand Plus")]
    source = _source(FakeClient(years={2024: rows, 2025: rows}))
    a, b = [asyncio.run(source.fetch_year(year)) for year in (2024, 2025)]
    before, after, scope = mt360_brand_scope(a, b, "Testbrand", "Mixed market")
    assert scope == "brand" and len(before) == len(after) == 1
    metrics = calculate_brand_metrics(a, b, brand_name="Testbrand", language="it")
    assert metrics["total_revenue_2025"] == 12


def test_market_snapshot_authorized_scope_uses_same_grant_cache_and_safe_errors(monkeypatch):
    from app.api.v1 import brand_analysis as api
    from app.core import helium10
    from fastapi import HTTPException

    org = SimpleNamespace(id=uuid4())
    client = FakeClient()
    client.available = True
    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: client if oid == org.id else None)
    monkeypatch.setattr(api, "_markets_cache", {})
    asyncio.run(api.list_helium10_markets(None, org))
    request = api.MarketSnapshotRequest(market_id=42)
    api.helium10_market_snapshot(request, None, org)
    assert client.calls.count(("list_markets",)) == 1
    asyncio.run(api.list_helium10_markets(None, org, refresh=True))
    assert client.calls.count(("list_markets",)) == 2
    with pytest.raises(ValueError):
        api.MarketSnapshotRequest(market_id=42, days=40)
    with pytest.raises(ValueError):
        api.MarketSnapshotRequest(market_id=42, account_id="unknown")
    with pytest.raises(HTTPException) as err:
        api.helium10_market_snapshot(api.MarketSnapshotRequest(market_id=78), None, org)
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        api.helium10_market_snapshot(request, None, SimpleNamespace(id=uuid4()))
    assert err.value.status_code == 409
    assert sum(c[0] == "market_products" for c in client.calls) == 1

    def over_quota(*args, **kwargs):
        raise helium10.Helium10QuotaError("untrusted response body")

    monkeypatch.setattr(client, "market_products", over_quota)
    with pytest.raises(HTTPException) as err:
        api.helium10_market_snapshot(request, None, org)
    assert err.value.status_code == 429 and err.value.detail == "helium10_quota"
