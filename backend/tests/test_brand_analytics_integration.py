"""Tests for the Brand Analytics fetch + metric wiring (P0-7 / P1-11)."""
import asyncio
import gzip
import json
import io
from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.amazon.sp_api_client import SPAPIClient  # noqa: E402
from app.core.exceptions import AmazonAPIError  # noqa: E402
from app.services.brand_analysis_capabilities import (  # noqa: E402
    INTEGRATED_CAPABILITIES,
    CapabilityProbeResult,
)
from app.services.brand_analysis_service import (  # noqa: E402
    ParsedBrandExport,
    calculate_brand_metrics,
)
from app.services.brand_analysis_sources import AmazonAccountDataSource  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------
# Parser + report-poller reuse
# --------------------------------------------------------------------------

def test_search_terms_parser_normalizes_asins_and_aggregates_shares():
    payload = {
        "dataByDepartmentAndSearchTerm": [
            {
                "departmentName": "Kitchen",
                "searchTerm": "cast iron skillet",
                "searchFrequencyRank": "12",
                "clickedAsin1": "b001",
                "clickShare1": "0.18",
                "conversionShare1": "0.22",
            },
            {
                "searchTerm": "dutch oven",
                "searchFrequencyRank": "40",
                "clickedAsin1": "B999",
                "clickShare1": "0.30",
                "conversionShare1": "0.40",
            },
            {"searchTerm": ""},  # dropped: no term
        ]
    }
    out = SPAPIClient._parse_brand_analytics_search_terms(payload)
    assert out["source"] == "brand_analytics_search_terms"
    assert out["term_count"] == 2
    assert out["terms"][0]["top_clicked_asins"][0]["asin"] == "B001"  # upper-cased
    assert out["aggregate_click_share"] == pytest.approx((0.18 + 0.30) / 2, rel=1e-3)
    assert out["aggregate_conversion_share"] == pytest.approx((0.22 + 0.40) / 2, rel=1e-3)


def test_official_one_row_per_clicked_asin_preserves_department_competitors_and_owned_zero():
    def row(dept, asin, rank, click, purchase):
        return dict(searchTerm="lamp", departmentName=dept, clickedAsin=asin, clickShareRank=rank,
                    searchFrequencyRank=3, clickShare=click, conversionShare=purchase)
    sample = [row("Home", "OTHER", 1, .6, .7), row("All", "OWN", 1, .2, None),
              row("Home", "OWN", 2, .15, 0), row("Home", "OWN2", 3, .05, 0)]
    raw = io.BytesIO(json.dumps({"dataByDepartmentAndSearchTerm": sample}).encode())
    result = SPAPIClient._parse_brand_analytics_search_terms_stream(raw, keep_asins={"OWN", "OWN2"})
    assert result["term_count"] == 2
    by_dept = {t["department"]: t for t in result["terms"]}
    assert [r["asin"] for r in by_dept["Home"]["top_clicked_asins"]] == ["OTHER", "OWN", "OWN2"]
    assert result["aggregate_click_share"] == pytest.approx(.2)
    assert result["aggregate_conversion_share"] == 0
    assert by_dept["All"]["top_clicked_asins"][0]["conversion_share"] is None
    assert by_dept["All"]["top_clicked_asins"][0]["is_brand_asin"] is True


def test_search_visibility_counts_competitors_beyond_the_displayed_samples():
    terms = [dict(search_term=f"sample {n}", department="Home", top_clicked_asins=[
        dict(asin="OLD", is_brand_asin=n == 0, rank=1)]) for n in range(30)]
    metrics = calculate_brand_metrics(_export(2024), _export(2025, {"terms": terms, "term_count": 30}), brand_name="Example")
    assert metrics["market_analysis"]["terms_with_competitor_top_click"] == 29
    assert metrics["market_analysis"]["search_term_competitors"][0]["department"] == "Home"


def test_on_demand_uses_settled_amazon_week_and_never_uses_an_unscoped_marketplace():
    from app.services.brand_analytics_ingest_service import resolve_last_settled_ba_week
    from unittest.mock import AsyncMock

    adapter = _adapter(brand_analytics_available=True)
    provider = Mock()
    provider.get_brand_analytics_search_terms.return_value = {"terms": []}
    adapter._build_sp_api_client = AsyncMock(return_value=provider)
    adapter._resolve_scope_asins = AsyncMock(return_value={"OWN"})
    signal = _run(adapter._fetch_brand_analytics())
    assert provider.get_brand_analytics_search_terms.call_args.args == resolve_last_settled_ba_week()
    assert signal["period"]["start_date"] == resolve_last_settled_ba_week()[0].isoformat()
    empty = _adapter(brand_analytics_available=True)
    empty._build_sp_api_client = AsyncMock(return_value=provider)
    empty._resolve_scope_asins = AsyncMock(return_value=set())
    assert _run(empty._fetch_brand_analytics()) is None
    assert provider.get_brand_analytics_search_terms.call_count == 1


def test_missing_click_share_is_unavailable_in_quarterly_data():
    from app.services.quarterly_report.data import _shape_search_terms
    r = SimpleNamespace(top_clicked=[{"rank": 1, "asin": "OWN", "click_share": None}],
                        account_id="one", search_term="lamp", department="Home", search_frequency_rank=2,
                        week_start=date(2026, 6, 7), week_end=date(2026, 6, 13))
    result = _shape_search_terms([r], {"one": "IT"}, {"one": {"OWN"}})
    assert result[0]["own_click_share"] is None


def test_brand_deck_formats_amazon_fraction_as_percentage_once():
    from app.services.brand_analysis.deck.format import Formatter
    fmt = Formatter("en")
    assert fmt.fraction(.0771) == "7.7%"
    assert fmt.fraction(0.0) == "0.0%"
    assert fmt.fraction(None) == "—"


def test_search_term_identity_includes_amazon_department():
    from app.models.brand_search_term import BrandSearchTerm
    constraint = next(c for c in BrandSearchTerm.__table__.constraints
                      if c.name and c.name.startswith("uq_brand_search_terms"))
    assert "department" in constraint.columns


def test_market_basket_parser_collects_copurchased_asins():
    payload = {
        "dataByAsin": [
            {
                "asin": "B100",
                "purchasedWithAsin1": "b200",
                "purchasedWithRate1": "0.15",
            }
        ]
    }
    out = SPAPIClient._parse_brand_analytics_market_basket(payload)
    assert out["basket_count"] == 1
    basket = out["baskets"][0]
    assert basket["asin"] == "B100"
    assert basket["purchased_with"][0]["asin"] == "B200"


def _report(rows, market="EXAMPLE"):
    # Amazon JSON object field order is immaterial.
    return json.dumps({
        "dataByDepartmentAndSearchTerm": rows,
        "reportSpecification": {
            "marketplaceIds": [market], "reportType": "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
            "reportOptions": {"reportPeriod": "WEEK"}, "dataStartTime": "2026-05-31",
            "dataEndTime": "2026-06-06",
        },
    }).encode()


def _downloads(monkeypatch, handler):
    client = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(**kw, transport=transport))


@pytest.mark.parametrize("market,accepted", [("EXAMPLE", True), ("OTHER", False)])
def test_get_brand_analytics_search_terms_streams_document(monkeypatch, market, accepted):
    client = SPAPIClient.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="EXAMPLE")
    captured = {}

    def fake_meta(report_type, start_date, end_date, report_options=None):
        captured["report_type"] = report_type
        captured["report_options"] = report_options
        return {"url": "https://example.test/doc", "compressionAlgorithm": None}

    # A display limit must not skip the scope check, even when the scope is last.
    payload = _report([
        {"searchTerm": "widget", "clickedAsin1": "B1", "clickShare1": "0.5"},
        {"searchTerm": "other", "clickedAsin1": "B2", "clickShare1": "0.7"},
    ], market)
    _downloads(monkeypatch, lambda _: httpx.Response(200, stream=httpx.ByteStream(payload)))
    client._request_report_document_meta = fake_meta  # type: ignore[assignment]
    args = date(2026, 5, 31), date(2026, 6, 6)
    if not accepted:
        with pytest.raises(AmazonAPIError, match="scope"):
            client.get_brand_analytics_search_terms(*args, max_terms=1)
        return
    out = client.get_brand_analytics_search_terms(*args, max_terms=1)
    assert captured["report_type"] == "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT"
    assert captured["report_options"] == {"reportPeriod": "WEEK"}
    assert out["term_count"] == 1
    assert out["terms_scanned"] == 2


def test_search_report_streams_gzip_and_renews_only_the_expired_document_url(monkeypatch):
    client = SPAPIClient.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="EXAMPLE")
    rows = [{"searchTerm": "lamp", "clickedAsin": "PEER", "clickShareRank": 1}]
    rows.extend([{"searchTerm": "other", "clickedAsin": "OTHER", "clickShareRank": 1}] * 4500)
    rows.append({"searchTerm": "lamp", "clickedAsin": "OWN", "clickShareRank": 2})
    payload = gzip.compress(_report(rows))
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if len(calls) == 2:
            return httpx.Response(403)
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    _downloads(monkeypatch, serve)
    client._reports_api = Mock()
    renew = client._reports_api.return_value.get_report_document
    renew.side_effect = [
        SimpleNamespace(payload={"url": "https://example.test/original", "compressionAlgorithm": "GZIP"}),
        SimpleNamespace(payload={"url": "https://example.test/renewed", "compressionAlgorithm": "GZIP"}),
    ]
    client._poll_report_document_id = Mock(return_value="DOC")
    result = client.get_brand_analytics_search_terms(date(2026, 5, 31), date(2026, 6, 6), keep_asins={"OWN"}, max_terms=None)
    assert calls == ["/original", "/original", "/renewed"]
    client._poll_report_document_id.assert_called_once()
    assert [call.args for call in renew.call_args_list] == [("DOC",), ("DOC",)]
    assert result["terms_scanned"] == len(rows)
    assert [a["asin"] for a in result["terms"][0]["top_clicked_asins"]] == ["PEER", "OWN"]


@pytest.mark.parametrize("invalid", ["truncated", "changed"])
def test_search_report_rejects_corrupted_or_mismatched_downloads(monkeypatch, invalid):
    client = SPAPIClient.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="EXAMPLE")
    doc = gzip.compress(_report([{"searchTerm": "kettle", "clickedAsin1": "OWN"}]))
    replay = doc[:-3] if invalid == "truncated" else gzip.compress(_report([]))
    payloads = iter([doc, replay])
    _downloads(monkeypatch, lambda _: httpx.Response(200, stream=httpx.ByteStream(next(payloads))))
    meta = {"url": "https://example.test/doc", "compressionAlgorithm": "GZIP"}
    with pytest.raises(AmazonAPIError, match="incomplete" if invalid == "truncated" else "changed"):
        client.read_brand_search_document(meta, date(2026, 5, 31), date(2026, 6, 6), "WEEK", {"OWN"}, None)


def test_search_report_refuses_partial_http_response_and_does_not_expose_signed_url(monkeypatch):
    client = SPAPIClient.__new__(SPAPIClient)
    _downloads(monkeypatch, lambda _: httpx.Response(206))
    with pytest.raises(AmazonAPIError, match="HTTP 206") as exc:
        client.read_brand_search_document(
            {"url": "https://example.test/doc?token=signed"}, date(2026, 5, 31), date(2026, 6, 6), "WEEK", {"OWN"}, None
        )
    assert "token=" not in str(exc.value)


def test_search_terms_stream_parser_filters_and_caps():
    import io

    records = [
        {"searchTerm": f"term {i}", "clickedAsin1": f"B{i:03d}", "clickShare1": "0.10"}
        for i in range(50)
    ]
    fh = io.BytesIO(json.dumps({"dataByDepartmentAndSearchTerm": records}).encode())

    out = SPAPIClient._parse_brand_analytics_search_terms_stream(
        fh, keep_asins={"b001", "B005"}, max_terms=1
    )
    assert out["terms_scanned"] == 50
    # Only the two matching terms survive the filter; max_terms caps the list.
    assert out["term_count"] == 1
    assert out["terms"][0]["top_clicked_asins"][0]["asin"] == "B001"
    # Aggregates cover all KEPT terms (2), not just the capped list.
    assert out["aggregate_click_share"] == pytest.approx(0.10, rel=1e-3)


# --------------------------------------------------------------------------
# Sources adapter gating
# --------------------------------------------------------------------------

def _adapter(brand_analytics_available: bool) -> AmazonAccountDataSource:
    return AmazonAccountDataSource(
        db=SimpleNamespace(),
        account_id=uuid4(),
        organization_id=uuid4(),
        asin_list=["B001"],
        brand_analytics_available=brand_analytics_available,
    )


def test_brand_analytics_not_fetched_when_capability_absent():
    adapter = _adapter(brand_analytics_available=False)

    async def _fail_client():
        raise AssertionError("must not build a client when capability is absent")

    adapter._build_sp_api_client = _fail_client  # type: ignore[assignment]
    assert _run(adapter._fetch_brand_analytics()) is None


def test_brand_analytics_fetched_once_when_capability_present():
    adapter = _adapter(brand_analytics_available=True)
    calls = {"count": 0}

    class _Client:
        def get_brand_analytics_search_terms(self, start, end, report_period="WEEK", **kwargs):
            calls["count"] += 1
            return {
                "source": "brand_analytics_search_terms",
                "term_count": 1,
                "terms": [{"search_term": "widget", "top_clicked_asins": []}],
                "aggregate_click_share": 0.4,
                "aggregate_conversion_share": 0.25,
            }

    async def _client():
        return _Client()

    adapter._build_sp_api_client = _client  # type: ignore[assignment]
    first = _run(adapter._fetch_brand_analytics())
    second = _run(adapter._fetch_brand_analytics())
    assert first is second  # cached, fetched once
    assert calls["count"] == 1
    assert first["period"]["report_period"] == "WEEK"


def test_brand_analytics_failure_degrades_to_none():
    adapter = _adapter(brand_analytics_available=True)

    class _Client:
        def get_brand_analytics_search_terms(self, *args, **kwargs):
            raise RuntimeError("403 Forbidden: Brand Analytics role missing")

    async def _client():
        return _Client()

    adapter._build_sp_api_client = _client  # type: ignore[assignment]
    assert _run(adapter._fetch_brand_analytics()) is None
    assert "Brand Analytics role missing" in (adapter.brand_analytics_error or "")


# --------------------------------------------------------------------------
# Metric population
# --------------------------------------------------------------------------

def _export(year: int, brand_analytics=None) -> ParsedBrandExport:
    df = pd.DataFrame(
        [
            {
                "asin": "B001",
                "product_name": "Acme Skillet",
                "brand": "Acme",
                "subcategory": "Skillets",
                "revenue": 1000.0,
                "units": 50.0,
            }
        ]
    )
    return ParsedBrandExport(
        rows=df,
        columns=list(df.columns),
        row_count=len(df),
        source_name="internal",
        year=year,
        brand_analytics=brand_analytics,
    )


def test_search_shares_remain_none_without_brand_analytics():
    metrics = calculate_brand_metrics(_export(2024), _export(2025), brand_name="Acme")
    market = metrics["market_analysis"]
    assert market["search_purchase_share"] is None
    assert market["search_click_share"] is None
    assert market["search_cart_add_share"] is None
    assert market["search_share_source"] is None
    assert market["search_share_limitation"]


def test_search_shares_populated_from_brand_analytics_signal():
    signal = {
        "source": "brand_analytics_search_terms",
        "term_count": 2,
        "aggregate_click_share": 0.31,
        "aggregate_conversion_share": 0.24,
        "period": {"report_period": "WEEK", "start_date": "2026-06-01", "end_date": "2026-06-07"},
        "terms": [
            {"search_term": "skillet", "search_frequency_rank": 3, "top_clicked_asins": [{"asin": "B900"}]},
        ],
    }
    metrics = calculate_brand_metrics(
        _export(2024), _export(2025, brand_analytics=signal), brand_name="Acme"
    )
    market = metrics["market_analysis"]
    assert market["search_click_share"] == 0.31
    assert market["search_purchase_share"] == 0.24
    # Cart-add share is not in the search-terms report → stays N/A (no fabrication).
    assert market["search_cart_add_share"] is None
    assert market["search_share_source"] == "brand_analytics_search_terms"
    assert market["search_share_limitation"] is None
    assert market["search_term_competitors"][0]["search_term"] == "skillet"


def test_brand_analytics_search_share_never_proxies_revenue_market_share():
    signal = {
        "term_count": 1,
        "aggregate_click_share": 0.5,
        "aggregate_conversion_share": 0.5,
        "terms": [{"search_term": "x"}],
    }
    metrics = calculate_brand_metrics(
        _export(2024), _export(2025, brand_analytics=signal), brand_name="Acme"
    )
    market = metrics["market_analysis"]
    # Search share present but revenue market share stays unavailable.
    assert market["search_click_share"] == 0.5
    assert market["status"] == "not_available"
    assert market["market_share_2025"] is None


# --------------------------------------------------------------------------
# Capability detected-vs-integrated honesty (backward-compatible)
# --------------------------------------------------------------------------

def test_capability_to_dict_is_backward_compatible_and_adds_integration_status():
    result = CapabilityProbeResult(
        organization_id="org",
        account_id="acc",
        marketplace_id="APJ6JRA9NG5V4",
        checked_at=__import__("datetime").datetime(2026, 6, 9),
    )
    result.capabilities["brand_analytics_available"] = True
    result.capabilities["data_kiosk_available"] = True  # detected but not integrated

    out = result.to_dict()

    # Existing flat booleans preserved (the shape the frontend already reads).
    assert out["brand_analytics_available"] is True
    assert out["data_kiosk_available"] is True

    # New additive fields.
    assert out["capability_status"]["brand_analytics_available"] == {
        "detected": True,
        "integrated": True,
    }
    # Detected but not consumed → integrated False.
    assert out["capability_status"]["data_kiosk_available"] == {
        "detected": True,
        "integrated": False,
    }
    assert out["integrated_capabilities"]["brand_analytics_available"] is True
    assert out["integrated_capabilities"]["data_kiosk_available"] is False
    assert "brand_analytics_available" in INTEGRATED_CAPABILITIES
    assert "data_kiosk_available" not in INTEGRATED_CAPABILITIES
