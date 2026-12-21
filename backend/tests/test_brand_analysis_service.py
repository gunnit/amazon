from io import BytesIO
import asyncio
from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services.brand_analysis_service import (  # noqa: E402
    BrandAnalysisDataError,
    BrandAnalysisNarrativeService,
    MissingColumnError,
    _canonical_mode,
    assess_data_completeness,
    brand_deck_for_download,
    build_brand_analysis_pptx,
    build_brand_analysis_section_manifest,
    build_fallback_narrative,
    build_limitation_summary,
    build_metric_source_registry,
    build_metric_provenance,
    classify_sales_year_coverage,
    calculate_brand_metrics,
    parse_brand_export,
    validate_metric_provenance_for_deck,
    validate_pptx_bytes,
    yoy_percent,
)
from app.services.brand_analysis_capabilities import detect_brand_analysis_capabilities  # noqa: E402


def _csv_bytes(rows: list[dict]) -> bytes:
    return pd.DataFrame(rows).to_csv(index=False).encode("utf-8")


def _xlsx_bytes(rows: list[dict]) -> bytes:
    output = BytesIO()
    pd.DataFrame(rows).to_excel(output, index=False)
    return output.getvalue()


def _source_rows_2024() -> list[dict]:
    return [
        {
            "ASIN": "B001",
            "Product Name": "Chef Knife",
            "Subcategory": "Knives",
            "Total Revenue": "1000",
            "Units Sold": "10",
            "Price": "100",
            "Rating": "4.5",
            "Reviews": "20",
            "Images": "6",
            "Seller Count": "1",
            "Buy Box Seller": "Amazon",
        },
        {
            "ASIN": "B002",
            "Product Name": "Pan Set",
            "Subcategory": "Pans",
            "Total Revenue": "500",
            "Units Sold": "5",
            "Price": "100",
            "Rating": "4.0",
            "Reviews": "10",
            "Images": "3",
            "Seller Count": "2",
            "Buy Box Seller": "Reseller A",
        },
        {
            "ASIN": "B004",
            "Product Name": "Old Cutlery",
            "Subcategory": "Cutlery",
            "Total Revenue": "300",
            "Units Sold": "3",
            "Price": "100",
            "Rating": "4.2",
            "Reviews": "30",
            "Images": "5",
            "Seller Count": "1",
            "Buy Box Seller": "Amazon",
        },
    ]


def _source_rows_2025() -> list[dict]:
    return [
        {
            "ASIN": "B001",
            "Product Name": "Chef Knife",
            "Subcategory": "Knives",
            "Total Revenue": "1500",
            "Units Sold": "15",
            "Price": "100",
            "Rating": "4.6",
            "Reviews": "25",
            "Images": "7",
            "Seller Count": "1",
            "Buy Box Seller": "Amazon",
        },
        {
            "ASIN": "B002",
            "Product Name": "Pan Set",
            "Subcategory": "Pans",
            "Total Revenue": "0",
            "Units Sold": "0",
            "Price": "100",
            "Rating": "4.1",
            "Reviews": "12",
            "Images": "4",
            "Seller Count": "3",
            "Buy Box Seller": "Reseller A",
        },
        {
            "ASIN": "B003",
            "Product Name": "Pot Set",
            "Subcategory": "Pots",
            "Total Revenue": "400",
            "Units Sold": "4",
            "Price": "100",
            "Rating": "5.0",
            "Reviews": "5",
            "Images": "2",
            "Seller Count": "1",
            "Buy Box Seller": "Amazon",
        },
    ]


def _metrics() -> dict:
    parsed_2024 = parse_brand_export(_csv_bytes(_source_rows_2024()), "2024.csv")
    parsed_2025 = parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv")
    return calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")


def _run(coro):
    return asyncio.run(coro)


def test_parse_brand_export_csv_and_xlsx_like_inputs():
    parsed_csv = parse_brand_export(_csv_bytes(_source_rows_2025()), "products.csv")
    parsed_xlsx = parse_brand_export(_xlsx_bytes(_source_rows_2025()), "products.xlsx")

    assert parsed_csv.row_count == 3
    assert parsed_xlsx.row_count == 3
    assert list(parsed_csv.rows["asin"]) == ["B001", "B002", "B003"]
    assert parsed_csv.rows.loc[0, "revenue"] == 1500
    assert parsed_xlsx.rows.loc[2, "product_name"] == "Pot Set"


def test_export_preserves_localized_revenue_and_explicit_zeroes():
    raw = "ASIN;Fatturato\nB001;€ 1.234,56\n;\nB002;0,00 €\nB003;(€ 2,50)\n".encode()
    parsed = parse_brand_export(raw, "prodotti.csv")
    assert parsed.rows["revenue"].tolist() == [1234.56, 0.0, -2.5]


@pytest.mark.parametrize("amount", ["", "N/A", "invalid", "inf"])
def test_invalid_export_amount_does_not_count_as_zero(amount):
    data = f"ASIN,Revenue\nB001,20\nB002,{amount}\n".encode()
    with pytest.raises(BrandAnalysisDataError, match="revenue.*B002"):
        parse_brand_export(data, "2025.csv")


def test_damaged_workbook_returns_an_actionable_input_error():
    broken = _xlsx_bytes(_source_rows_2025())[:100]
    with pytest.raises(BrandAnalysisDataError, match="XLSX.*CSV"):
        parse_brand_export(broken, "broken.xlsx")


def test_manual_export_never_attributes_unrelated_brands_to_the_selected_brand():
    rows = [{"ASIN": "B001", "Brand": "Other", "Revenue": 250}]
    parsed = parse_brand_export(_csv_bytes(rows), "products.csv")
    with pytest.raises(BrandAnalysisDataError, match="brand"):
        calculate_brand_metrics(parsed, parsed, brand_name="Acme")


def test_unlabelled_year_does_not_inherit_other_years_market_coverage():
    before = parse_brand_export(b"ASIN,Revenue\nB001,125\n", "2024.csv")
    after = parse_brand_export(
        b"ASIN,Marchio,Revenue\nB001, ACME  Home ,200\nB002,Acme Home Plus,600\n", "2025.csv"
    )
    metrics = calculate_brand_metrics(before, after, brand_name="Acme Home")
    assert metrics["total_revenue_2024"] == 125
    assert metrics["market_share_2024"] is None
    assert metrics["total_revenue_2025"] == 200
    assert metrics["market_share_2025"] == 25


def test_brand_metric_calculations_and_inactive_asin_logic():
    metrics = _metrics()

    assert metrics["total_revenue_2024"] == 1800
    assert metrics["total_revenue_2025"] == 1900
    assert metrics["yoy_percent"] == 5.6
    assert metrics["total_units_sold_2025"] == 19
    assert metrics["total_asins_2025"] == 3
    assert metrics["active_asins_2025"] == 2
    assert metrics["inactive_asins_2025"] == 1
    assert metrics["new_asins_yoy"] == 1
    assert metrics["percentage_inactive_asins"] == 33.3
    assert metrics["asins_with_more_than_1_seller"] == 1
    assert metrics["asins_with_fewer_than_5_images"] == 2
    assert metrics["asins_with_fewer_than_15_reviews"] == 2
    assert metrics["top_5_asins"][0]["asin"] == "B001"
    assert metrics["reseller_buy_box_distribution"][0]["reseller"] == "Amazon"


def test_yoy_percent_handles_zero_and_absent_previous_revenue():
    assert yoy_percent(100, 0) is None
    assert yoy_percent(100, None) is None
    assert yoy_percent(0, 0) == 0
    assert yoy_percent(75, 100) == -25.0


def test_legacy_external_provider_modes_are_not_normal_internal_flow():
    assert _canonical_mode("internal") == "internal"
    assert _canonical_mode("amazon_sp_api") == "internal"
    assert _canonical_mode("helium10_api") == "manual"
    assert _canonical_mode("helium10") == "manual"


def test_vine_suppression_rule_for_low_revenue_brand():
    metrics = _metrics()
    assert metrics["total_revenue_2025"] < 100000
    assert metrics["rules"]["can_mention_vine"] is False

    narrative = BrandAnalysisNarrativeService(api_key=None).generate(metrics, "en")
    serialized = str(narrative).lower()

    assert "vine" not in serialized


def _section_present(manifest, section_id) -> bool:
    entry = next((s for s in manifest if s["section_id"] == section_id), None)
    return bool(entry and entry["present"])


def test_pptx_generation_is_dynamic_and_placeholder_free():
    """The deck is composed from gated blocks: it opens as a real PPTX, carries
    its always-on front matter, and validate_pptx_bytes (which rejects any
    header-only / empty-placeholder table) passes. Slide count is data-driven,
    so we assert the section contract, not a magic number."""
    metrics = _metrics()
    narrative = build_fallback_narrative(metrics)
    pptx_bytes = build_brand_analysis_pptx(metrics, narrative)

    from pptx import Presentation

    deck = Presentation(BytesIO(pptx_bytes))
    assert pptx_bytes[:2] == b"PK"
    # Always-on front matter (cover, exec summary, agenda) plus a methodology
    # appendix mean a valid deck is never trivially short.
    assert len(deck.slides) >= 5
    # The validator is the real contract: it raises on empty placeholders.
    validate_pptx_bytes(pptx_bytes)


@pytest.mark.parametrize("language,heading", [("it", "Salute del catalogo"), ("en", "Catalog Health")])
def test_brand_download_refreshes_only_decks_with_retired_section(language, heading):
    from pptx import Presentation
    from app.services.brand_analysis.deck.blocks.performance import CatalogHealthBlock
    from app.services.brand_analysis.deck.composer import DeckComposer
    from app.services.brand_analysis.deck.context import DeckContext
    from app.services.brand_analysis.deck.registry import default_blocks

    metrics = _metrics()
    narrative = build_fallback_narrative(metrics)
    blocks = default_blocks()
    blocks.insert(3, CatalogHealthBlock())
    legacy = DeckComposer(DeckContext(metrics, narrative, language), blocks).build()
    old = validate_pptx_bytes(legacy)
    assert heading in old["slide_texts"][3]
    current = build_brand_analysis_pptx(metrics, narrative, language)
    refreshed = brand_deck_for_download(legacy, metrics, narrative, language)
    new = validate_pptx_bytes(refreshed)
    assert new == validate_pptx_bytes(current)
    assert new["slide_count"] == old["slide_count"] - 1
    assert heading not in "\n".join(new["slide_texts"])
    for n, slide in enumerate(list(Presentation(BytesIO(refreshed)).slides)[1:], 2):
        assert [s.text for s in slide.shapes if s.has_text_frame and s.text][1] == str(n)
    assert brand_deck_for_download(current, metrics, narrative, language) is current
    assert brand_deck_for_download(legacy, {"prospect": True}, narrative, language) is legacy
    assert brand_deck_for_download(legacy, None, None, language) is legacy


def test_pptx_section_manifest_tracks_data_presence():
    metrics = _metrics()
    narrative = build_fallback_narrative(metrics)
    manifest = build_brand_analysis_section_manifest(metrics, narrative)

    by_id = {s["section_id"]: s for s in manifest}
    # The Acme sample has revenue, catalog and channel data but no external
    # market export, so those sections render and market does not.
    assert _section_present(manifest, "performance")
    assert _section_present(manifest, "catalog")
    assert _section_present(manifest, "strategy")
    assert by_id["market"]["present"] is False
    # A skipped section carries a human reason for the methodology appendix.
    assert by_id["market"]["reason"]

    fingerprint = validate_pptx_bytes(build_brand_analysis_pptx(metrics, narrative))
    cover = fingerprint["slide_texts"][0].upper()
    assert "ACME" in cover and "AMAZON" in cover
    deck_text = "\n".join(fingerprint["slide_texts"]).upper()
    assert "SEO & CONTENT" in deck_text


def test_pptx_renders_full_strategic_arc_when_data_supports_it():
    """A data-complete deck must read like a strategy report, not a data export:
    approach pillars, priority actions, roadmap, growth scenarios and
    conclusions all render (the agency-reference back half)."""
    metrics = _metrics()
    narrative = build_fallback_narrative(metrics)
    fingerprint = validate_pptx_bytes(build_brand_analysis_pptx(metrics, narrative))
    deck_text = "\n".join(fingerprint["slide_texts"])

    for marker in ("Our Approach", "Priority actions", "Operational Roadmap",
                   "Growth Scenarios", "Conclusions"):
        assert marker in deck_text, f"strategic slide missing: {marker}"
    # Scenario cards show this brand's revenue base, not generic copy.
    assert "Estimated revenue at 12 months" in deck_text
    # Growth bands stay honestly framed in both bases.
    assert "not a forecast" in deck_text

    # Without a narrative the approach slide skips instead of rendering empty,
    # and without scenario metrics the growth slide skips too.
    bare_metrics = {k: v for k, v in metrics.items() if k != "growth_projection_scenarios"}
    bare = validate_pptx_bytes(
        build_brand_analysis_pptx(bare_metrics, {"overview": "x", "roadmap": [], "conclusions": {}})
    )
    bare_text = "\n".join(bare["slide_texts"])
    assert "Our Approach" not in bare_text
    assert "Growth Scenarios" not in bare_text


def test_sparse_data_yields_fewer_slides_with_no_empty_placeholders():
    """The core dynamic-composition guarantee: a near-empty metrics dict
    produces strictly fewer slides than a full one, and never an empty/
    header-only slide (validate_pptx_bytes would raise)."""
    full_metrics = _metrics()
    full_narrative = build_fallback_narrative(full_metrics)
    full_count = validate_pptx_bytes(
        build_brand_analysis_pptx(full_metrics, full_narrative)
    )["slide_count"]

    sparse_metrics = {
        "brand_name": "Sparse",
        "total_revenue_2025": 0,
        "total_revenue_2024": 0,
        "total_asins_2025": 0,
        "active_asins_2025": 0,
        "inactive_asins_2025": 0,
        "top_5_asins": [],
        "revenue_by_subcategory": [],
        "content_health": {},
        "review_rating_weaknesses": {},
        "seller_buy_box_summary": {},
        "market_analysis": {"status": "not_available"},
        "metric_source_registry": {},
    }
    sparse_narrative = {"overview": "Limited data.", "roadmap": [], "conclusions": {}}
    sparse_count = validate_pptx_bytes(
        build_brand_analysis_pptx(sparse_metrics, sparse_narrative)
    )["slide_count"]

    assert sparse_count < full_count
    manifest = build_brand_analysis_section_manifest(sparse_metrics, sparse_narrative)
    assert not _section_present(manifest, "performance")
    assert not _section_present(manifest, "catalog")
    assert not _section_present(manifest, "market")


def test_pptx_includes_market_share_section_when_external_market_export_present():
    metrics = _metrics()
    narrative = build_fallback_narrative(metrics)
    before = build_brand_analysis_section_manifest(metrics, narrative)
    assert _section_present(before, "market") is False

    market = metrics["market_analysis"]
    market["status"] = "calculated_from_external_market_export"
    market["market_size_2025"] = 800.0
    market["market_share_2025"] = 25.0
    market["market_share_2024"] = 20.0
    market["competitive_brand_distribution"] = [
        {"brand": "Competitor", "asin_count": 3, "revenue": 600.0, "market_share_percent": 75.0},
    ]

    after = build_brand_analysis_section_manifest(metrics, narrative)
    assert _section_present(after, "market") is True

    fingerprint = validate_pptx_bytes(build_brand_analysis_pptx(metrics, narrative))
    deck_text = "\n".join(fingerprint["slide_texts"]).upper()
    assert "MARKET SHARE" in deck_text


def test_validate_pptx_bytes_rejects_corrupted_artifact():
    """Pipeline validation must reject bytes that don't open as a deck.

    Guards against silently storing a broken artifact and handing it to
    the user. The processor wraps validate_pptx_bytes in a BrandAnalysisDataError
    so the job fails loudly instead.
    """
    try:
        validate_pptx_bytes(b"not a real pptx file")
    except Exception:
        return
    raise AssertionError("Expected validate_pptx_bytes to reject garbage bytes")


def test_pptx_pipeline_from_sample_2024_2025_data_produces_downloadable_artifact():
    """End-to-end: parse year exports, calculate metrics, build narrative,
    build PPTX, then validate the deck. Mirrors the process_brand_analysis_job
    pipeline without spinning up Celery or a real DB.
    """
    parsed_2024 = parse_brand_export(_csv_bytes(_source_rows_2024()), "sample_2024.csv", year=2024)
    parsed_2025 = parse_brand_export(_csv_bytes(_source_rows_2025()), "sample_2025.csv", year=2025)

    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")
    completeness = assess_data_completeness(parsed_2024, parsed_2025)
    metrics["data_completeness"] = completeness
    metrics["limitations"] = build_limitation_summary(metrics, capability_matrix=None, data_coverage=None)
    metrics["metric_source_registry"] = build_metric_source_registry(metrics, "manual_upload")

    narrative = build_fallback_narrative(metrics)
    pptx_bytes = build_brand_analysis_pptx(metrics, narrative)

    fingerprint = validate_pptx_bytes(pptx_bytes)
    # Slide count is data-driven; the contract is a valid, placeholder-free deck
    # with at least the always-on front matter.
    assert fingerprint["slide_count"] >= 5
    # The artifact bytes are what the API hands back from /download — make
    # sure they're a real OOXML zip and not, say, an HTML error page.
    assert pptx_bytes[:2] == b"PK"
    assert len(pptx_bytes) > 5_000


def test_column_validation_error_message_includes_available_columns():
    bad_rows = [{"ASIN": "B001", "Title": "X"}]  # missing revenue
    try:
        parse_brand_export(_csv_bytes(bad_rows), "2025.csv", year=2025)
    except MissingColumnError as exc:
        message = str(exc).lower()
        assert "revenue" in message
        assert "available columns" in message
        assert exc.year == 2025
    else:
        raise AssertionError("Expected MissingColumnError")


def test_column_validation_report_records_detected_mapping():
    parsed = parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv", year=2025)
    assert parsed.validation is not None
    assert "asin" in parsed.validation.detected_mapping
    assert "revenue" in parsed.validation.detected_mapping
    assert "asin" in parsed.validation.required_found
    assert parsed.validation.required_missing == []
    assert parsed.year == 2025


def test_generic_manual_upload_aliases_support_external_export_formats():
    rows = [
        {
            "Child ASIN": "b00alias1",
            "Item Name": "Alias Knife",
            "Brand Name": "Acme",
            "Product Category": "Kitchen",
            "Sub Category": "Knives",
            "Ordered Product Sales": "EUR 1.234,50",
            "Quantity Sold": "12",
            "Average Rating": "4.7",
            "Review Count": "31",
            "Image Count": "8",
            "Reseller Count": "2",
            "Buy Box Owner": "Seller A",
            "Best Sellers Rank": "12345",
            "Listing Status": "active",
        }
    ]

    parsed = parse_brand_export(_csv_bytes(rows), "external_export.csv", year=2025)

    row = parsed.rows.iloc[0]
    assert row["asin"] == "B00ALIAS1"
    assert row["brand"] == "Acme"
    assert row["category"] == "Kitchen"
    assert row["subcategory"] == "Knives"
    assert row["revenue"] == 1234.5
    assert row["images"] == 8
    assert row["sellers"] == 2
    assert row["buy_box_owner"] == "Seller A"
    assert row["bsr"] == 12345
    assert row["status"] == "active"


def test_data_completeness_reports_missing_optional_fields_without_blocking_metrics():
    parsed_2024 = parse_brand_export(
        _csv_bytes([{"ASIN": "B001", "Total Revenue": "100"}]),
        "external_2024.csv",
        year=2024,
    )
    parsed_2025 = parse_brand_export(
        _csv_bytes([{"ASIN": "B001", "Total Revenue": "150"}]),
        "external_2025.csv",
        year=2025,
    )

    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")
    completeness = assess_data_completeness(parsed_2024, parsed_2025)

    assert metrics["total_revenue_2025"] == 150
    assert completeness["optional_fields_complete"] is False
    assert "reviews" in completeness["missing_optional_fields_2025"]
    assert "buy_box_owner" in completeness["missing_optional_fields_2025"]


def test_market_share_is_na_without_reliable_market_base():
    parsed_2024 = parse_brand_export(_csv_bytes(_source_rows_2024()), "2024.csv", year=2024)
    parsed_2025 = parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv", year=2025)

    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")

    assert metrics["market_share_2025"] is None
    assert metrics["market_analysis"]["status"] == "not_available"
    assert "does not expose reliable revenue" in metrics["market_analysis"]["limitation"]


def test_market_share_uses_broad_external_export_when_brand_revenue_is_present():
    rows_2024 = [
        {"ASIN": "B001", "Brand Name": "Acme", "Product Name": "Knife", "Total Revenue": "100"},
        {"ASIN": "C001", "Brand Name": "Competitor", "Product Name": "Other", "Total Revenue": "300"},
    ]
    rows_2025 = [
        {"ASIN": "B001", "Brand Name": "Acme", "Product Name": "Knife", "Total Revenue": "200"},
        {"ASIN": "C001", "Brand Name": "Competitor", "Product Name": "Other", "Total Revenue": "600"},
    ]
    parsed_2024 = parse_brand_export(_csv_bytes(rows_2024), "market_2024.csv", year=2024)
    parsed_2025 = parse_brand_export(_csv_bytes(rows_2025), "market_2025.csv", year=2025)

    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")

    assert metrics["total_revenue_2025"] == 200
    assert metrics["market_size_2025"] == 800
    assert metrics["market_share_2025"] == 25.0
    assert metrics["market_analysis"]["competitive_brand_distribution"][0]["brand"] == "Competitor"


def test_content_and_seller_metrics_remain_na_when_source_fields_are_absent():
    parsed_2024 = parse_brand_export(_csv_bytes([{"ASIN": "B001", "Total Revenue": "100"}]), "2024.csv", year=2024)
    parsed_2025 = parse_brand_export(_csv_bytes([{"ASIN": "B001", "Total Revenue": "200"}]), "2025.csv", year=2025)

    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")

    assert metrics["content_health"]["asins_missing_bullets"] is None
    assert metrics["seller_buy_box_summary"]["buy_box_owner_available"] is False
    assert metrics["seller_buy_box_summary"]["asins_missing_buy_box_owner"] is None


def test_metric_provenance_includes_source_columns_and_formula():
    parsed_2024 = parse_brand_export(_csv_bytes(_source_rows_2024()), "2024.csv", year=2024)
    parsed_2025 = parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv", year=2025)
    provenance = build_metric_provenance(parsed_2024, parsed_2025)

    assert provenance["total_revenue_2025"]["source_years"] == [2025]
    assert any("Total Revenue" in entry for entry in provenance["total_revenue_2025"]["source_columns"])
    assert "sum(revenue)" in provenance["total_revenue_2025"]["formula"]
    assert provenance["yoy_percent"]["source_years"] == [2024, 2025]
    assert "total_revenue_2025" in provenance["yoy_percent"]["formula"]
    assert "rating" in (provenance["weighted_average_rating"]["formula"] + provenance["weighted_average_rating"]["source_columns"][0])


def test_sales_coverage_classifies_complete_and_recoverable_gap():
    complete = classify_sales_year_coverage(
        year=2025,
        row_count=12,
        asin_count=3,
        dates=[date(2025, month, 15) for month in range(1, 13)],
        recoverable_start=date(2024, 5, 20),
        recoverable_end=date(2026, 5, 19),
    )
    assert complete["classification"] == "complete"
    assert complete["missing_months"] == []

    recoverable = classify_sales_year_coverage(
        year=2025,
        row_count=0,
        asin_count=0,
        dates=[],
        recoverable_start=date(2024, 5, 20),
        recoverable_end=date(2026, 5, 19),
    )
    assert recoverable["classification"] == "recoverable_gap"
    assert recoverable["recoverable_window"] == {"start_date": "2025-01-01", "end_date": "2025-12-31"}


def test_sales_coverage_marks_partial_usable_and_unavailable():
    partial = classify_sales_year_coverage(
        year=2024,
        row_count=4,
        asin_count=2,
        dates=[date(2024, 1, 15), date(2024, 2, 15), date(2024, 3, 15), date(2024, 4, 15)],
        recoverable_start=date(2025, 1, 1),
        recoverable_end=date(2026, 5, 19),
    )
    assert partial["classification"] == "partial_but_usable"
    assert "2024-05" in partial["missing_months"]

    unavailable = classify_sales_year_coverage(
        year=2024,
        row_count=0,
        asin_count=0,
        dates=[],
        recoverable_start=date(2025, 1, 1),
        recoverable_end=date(2026, 5, 19),
    )
    assert unavailable["classification"] == "unavailable"


def test_product_fees_estimate_is_marked_estimated_and_actual_overrides():
    estimated_rows = [
        {"ASIN": "B001", "Total Revenue": "100", "Estimated FBA Fees": "3.40"},
    ]
    actual_rows = [
        {"ASIN": "B001", "Total Revenue": "100", "Actual FBA Fees": "2.10", "Estimated FBA Fees": "3.40"},
    ]
    parsed_estimated = parse_brand_export(_csv_bytes(estimated_rows), "estimated.csv", year=2025)
    parsed_actual = parse_brand_export(_csv_bytes(actual_rows), "actual.csv", year=2025)
    parsed_2024 = parse_brand_export(_csv_bytes([{"ASIN": "B001", "Total Revenue": "90"}]), "2024.csv", year=2024)

    estimated_metrics = calculate_brand_metrics(parsed_2024, parsed_estimated, brand_name="Acme")
    actual_metrics = calculate_brand_metrics(parsed_2024, parsed_actual, brand_name="Acme")

    assert estimated_metrics["fee_summary"]["estimated_fba_fees"] == 3.4
    assert estimated_metrics["fee_summary"]["fee_confidence"] == "estimated"
    assert actual_metrics["fee_summary"]["actual_fba_fees"] == 2.1
    assert actual_metrics["fee_summary"]["fee_confidence"] == "actual"
    assert actual_metrics["average_fba_fees"] == 2.1


def test_brand_analytics_search_share_is_proxy_only_not_revenue_share():
    metrics = _metrics()
    registry = build_metric_source_registry(metrics, "internal")

    assert registry["market_revenue_share"]["quality"] == "unavailable"
    assert registry["search_purchase_share"]["quality"] == "unavailable"
    assert "never used as revenue share" in registry["search_purchase_share"]["formula"]


def test_metric_provenance_validation_fails_missing_numeric_family():
    metrics = _metrics()
    provenance = build_metric_provenance(
        parse_brand_export(_csv_bytes(_source_rows_2024()), "2024.csv", year=2024),
        parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv", year=2025),
    )
    try:
        validate_metric_provenance_for_deck(metrics, provenance)
    except Exception as exc:
        assert "market_revenue_share" in str(exc)
    else:
        raise AssertionError("Expected provenance validation to fail")


def test_limitation_summary_includes_missing_roles_and_unavailable_market():
    metrics = _metrics()
    limitations = build_limitation_summary(
        metrics,
        {"missing_roles": ["Product Fees: 403 Forbidden"]},
        {"years": {"2024": {"classification": "partial_but_usable", "limitations": ["Partial year"]}}},
    )
    messages = " ".join(item["message"] for item in limitations["items"])
    assert limitations["has_limitations"] is True
    assert "403 Forbidden" in messages
    assert "Partial year" in messages


class _FakeResult:
    def __init__(self, *, scalar=None, row=None):
        self._scalar = scalar
        self._row = row

    def scalar_one(self):
        return self._scalar

    def scalar_one_or_none(self):
        return self._scalar

    def first(self):
        return self._row


class _FakeDb:
    catalog_capability = None

    async def execute(self, statement):
        statement_text = str(statement)
        if "FROM catalog_api_capabilities" in statement_text:
            return _FakeResult(scalar=self.catalog_capability)
        if "FROM products" in statement_text:
            return _FakeResult(row=SimpleNamespace(asin="B001", sku="SKU1", current_price=10.0))
        return _FakeResult(scalar=1)

    async def flush(self):
        return None


class _PayloadApi:
    def __init__(self, payload=None, exc=None):
        self.payload = payload or {}
        self.exc = exc

    def get_reports(self, **kwargs):
        if self.exc and "GET_BRAND_ANALYTICS" in str(kwargs.get("reportTypes")):
            raise self.exc
        return SimpleNamespace(payload=self.payload)

    def list_financial_event_groups(self, **kwargs):
        return SimpleNamespace(payload=self.payload)

    def get_queries(self, **kwargs):
        return SimpleNamespace(payload=self.payload)

    def get_catalog_item(self, **kwargs):
        return SimpleNamespace(payload=self.payload)

    def get_item_offers(self, **kwargs):
        return SimpleNamespace(payload=self.payload)

    def get_product_fees_estimate_for_asin(self, *args, **kwargs):
        if self.exc:
            raise self.exc
        return SimpleNamespace(payload=self.payload)

    def search_content_documents(self, **kwargs):
        if self.exc:
            raise self.exc
        return SimpleNamespace(payload=self.payload)

    def get_listings_item(self, **kwargs):
        return SimpleNamespace(payload=self.payload)


class _FakeCapabilityClient:
    is_vendor = False
    marketplace = SimpleNamespace(marketplace_id="APJ6JRA9NG5V4")

    def __init__(self, *, product_fees_exc=None, aplus_exc=None, reports_exc=None):
        self.product_fees_exc = product_fees_exc
        self.aplus_exc = aplus_exc
        self.reports_exc = reports_exc

    def _reports_api(self):
        return _PayloadApi({"reports": []}, exc=self.reports_exc)

    def _finances_api(self):
        return _PayloadApi({"groups": []})

    def _data_kiosk_api(self):
        return _PayloadApi({"queries": []})

    def _catalog_api(self):
        return _PayloadApi({"asin": "B001"})

    def _products_api(self):
        return _PayloadApi({"Offers": []})

    def _product_fees_api(self):
        return _PayloadApi({"FeesEstimateResult": {}}, exc=self.product_fees_exc)

    def _aplus_content_api(self):
        return _PayloadApi({"contentMetadataRecords": []}, exc=self.aplus_exc)

    def _listings_api(self):
        return _PayloadApi({"sku": "SKU1"})


def _fake_account():
    return SimpleNamespace(
        id=uuid4(),
        organization_id=uuid4(),
        marketplace_id="APJ6JRA9NG5V4",
        marketplace_country="IT",
        account_type=SimpleNamespace(value="seller"),
        seller_id="SELLER1",
    )


def test_capability_detection_all_permissions_available():
    account = _fake_account()
    result = _run(
        detect_brand_analysis_capabilities(
            _FakeDb(),
            account,
            client_factory=lambda _account, _org: _FakeCapabilityClient(),
            force_refresh=True,
            persist=False,
        )
    )
    assert result.capabilities["sales_and_traffic_available"] is True
    assert result.capabilities["product_fees_available"] is True
    assert result.capabilities["aplus_available"] is True
    assert result.missing_roles == []


def test_seller_capability_probes_use_current_settlement_report_and_marketplace_currency():
    account = _fake_account()
    account.marketplace_country = "UK"
    account.marketplace_id = "A1F83G8C2ARO7P"
    client = _FakeCapabilityClient()
    client.marketplace = SimpleNamespace(marketplace_id=account.marketplace_id)
    reports = Mock(wraps=client._reports_api())
    fees = Mock(wraps=client._product_fees_api())
    aplus = Mock(wraps=client._aplus_content_api())
    client._reports_api = lambda: reports
    client._product_fees_api = lambda: fees
    client._aplus_content_api = lambda: aplus

    result = _run(detect_brand_analysis_capabilities(
        _FakeDb(), account, client_factory=lambda *_: client, force_refresh=True, persist=False,
    ))

    assert {name for call in reports.get_reports.call_args_list for name in call.kwargs["reportTypes"]} == {
        "GET_SALES_AND_TRAFFIC_REPORT",
        "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
        "GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE_V2",
    }
    assert result.capabilities["settlement_reports_available"]
    assert result.capabilities["finance_reports_available"]
    assert fees.get_product_fees_estimate_for_asin.call_args.kwargs["currency"] == "GBP"
    aplus.search_content_documents.assert_called_once_with(marketplaceId=account.marketplace_id)


def test_vendor_capability_probes_use_retail_analytics_and_skip_seller_only_endpoints():
    account = _fake_account()
    account.account_type = SimpleNamespace(value="vendor")
    client = _FakeCapabilityClient()
    client.is_vendor = True
    reports = Mock(wraps=client._reports_api())
    client._reports_api = lambda: reports
    client._finances_api = Mock()
    client._product_fees_api = Mock()
    client._products_api = Mock()
    client._listings_api = Mock()

    result = _run(detect_brand_analysis_capabilities(
        _FakeDb(), account, client_factory=lambda *_: client, force_refresh=True, persist=False,
    ))

    assert {name for call in reports.get_reports.call_args_list for name in call.kwargs["reportTypes"]} == {
        "GET_VENDOR_SALES_REPORT", "GET_VENDOR_TRAFFIC_REPORT", "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT",
    }
    client._finances_api.assert_not_called()
    client._products_api.assert_not_called()
    client._product_fees_api.assert_not_called()
    assert not result.capabilities["settlement_reports_available"]
    assert not result.capabilities["finance_reports_available"]
    assert result.capabilities["sales_and_traffic_available"]
    client._listings_api.assert_not_called()
    assert not result.capabilities["listings_available"]
    assert result.missing_roles == []


def test_vendor_listing_probe_uses_account_specific_vendor_code():
    account = _fake_account()
    account.account_type = SimpleNamespace(value="vendor")
    client = _FakeCapabilityClient()
    client.is_vendor = True
    listings = Mock(wraps=client._listings_api())
    client._listings_api = lambda: listings
    db = _FakeDb()
    db.catalog_capability = SimpleNamespace(vendor_code="V1234")
    result = _run(detect_brand_analysis_capabilities(
        db, account, client_factory=lambda *_: client, force_refresh=True, persist=False,
    ))
    assert result.capabilities["listings_available"]
    assert listings.get_listings_item.call_args.kwargs["sellerId"] == "V1234"


def test_capability_detection_stores_exact_missing_role_reason():
    account = _fake_account()
    result = _run(
        detect_brand_analysis_capabilities(
            _FakeDb(),
            account,
            client_factory=lambda _account, _org: _FakeCapabilityClient(
                product_fees_exc=Exception("403 Forbidden: Product Fees role missing"),
                aplus_exc=Exception("403 Forbidden: A+ Content role missing"),
                reports_exc=Exception("403 Forbidden: Brand Analytics role missing"),
            ),
            force_refresh=True,
            persist=False,
        )
    )
    assert result.capabilities["product_fees_available"] is False
    assert result.capabilities["aplus_available"] is False
    assert result.capabilities["brand_analytics_available"] is False
    joined = " ".join(result.missing_roles)
    assert "Product Fees role missing" in joined
    assert "A+ Content role missing" in joined
    assert "Brand Analytics role missing" in joined


def test_listing_reports_without_completed_week_is_not_brand_analytics_evidence():
    result = _run(detect_brand_analysis_capabilities(_FakeDb(), _fake_account(),
                  client_factory=lambda *_: _FakeCapabilityClient(), force_refresh=True, persist=False))
    assert result.capabilities["brand_analytics_available"] is False
    assert result.raw_diagnostics["brand_analytics_report_evidence"] == "unconfirmed"


def test_growth_projection_scenarios_derive_from_yoy_history():
    from app.services.brand_analysis_service import build_growth_projection_scenarios

    scenarios = build_growth_projection_scenarios(1900.0, 5.6, 10.0)
    assert scenarios["basis"] == "derived_from_yoy_history"
    assert scenarios["anchor_yoy_percent"] == 5.6
    assert scenarios["risk_adjustment_pp"] == 0
    assert (
        scenarios["conservative"]["growth_low"]
        < scenarios["realistic"]["growth_low"]
        < scenarios["optimistic"]["growth_low"]
    )
    realistic = scenarios["realistic"]
    assert realistic["growth_low"] <= scenarios["anchor_yoy_percent"] <= realistic["growth_high"]
    assert realistic["revenue_low"] == round(1900.0 * (1 + realistic["growth_low"] / 100), 2)


def test_growth_projection_scenarios_fall_back_to_illustrative_without_baseline():
    from app.services.brand_analysis_service import build_growth_projection_scenarios

    scenarios = build_growth_projection_scenarios(1900.0, None, None)
    assert scenarios["basis"] == "illustrative_default"
    assert scenarios["realistic"]["growth_low"] == 25
    assert scenarios["optimistic"]["growth_high"] == 55


def test_growth_projection_risk_drag_applies_when_many_asins_decline():
    from app.services.brand_analysis_service import build_growth_projection_scenarios

    base = build_growth_projection_scenarios(1000.0, 20.0, 10.0)
    dragged = build_growth_projection_scenarios(1000.0, 20.0, 60.0)
    assert dragged["risk_adjustment_pp"] == 5
    assert dragged["realistic"]["growth_low"] == base["realistic"]["growth_low"] - 5


def test_metrics_growth_scenarios_are_brand_specific_not_fixed_bands():
    metrics = _metrics()  # fixture has a real 2024 baseline (YoY ~ +5.6%)
    scenarios = metrics["growth_projection_scenarios"]
    assert scenarios["basis"] == "derived_from_yoy_history"
    assert scenarios["realistic"]["growth_low"] != 25
    registry = build_metric_source_registry(metrics, "manual")
    assert registry["growth_projection_scenarios"]["quality"] == "estimated"
    assert "YoY" in registry["growth_projection_scenarios"]["formula"]


def test_prompt_truncation_caps_lists_and_strings():
    from app.services.brand_analysis_service import (
        PROMPT_JSON_CHAR_BUDGET,
        _prompt_json,
        _truncate_for_prompt,
    )

    payload = {
        "big_list": list(range(100)),
        "text": "x" * 1000,
        "nested": {"items": [{"k": "v"}] * 50},
    }
    out = _truncate_for_prompt(payload)
    assert len(out["big_list"]) == 13  # 12 kept + truncation marker
    assert "truncated" in out["big_list"][-1]
    assert len(out["text"]) <= 280
    assert len(out["nested"]["items"]) == 13

    huge = {f"key_{i}": ["y" * 200] * 12 for i in range(400)}
    text = _prompt_json(huge)
    assert len(text) <= PROMPT_JSON_CHAR_BUDGET * 1.1


def test_search_visibility_block_lights_market_section_without_market_export():
    metrics = _metrics()
    narrative = build_fallback_narrative(metrics, "en")
    before = build_brand_analysis_section_manifest(metrics, narrative)
    assert _section_present(before, "market") is False

    market = metrics["market_analysis"]
    market["search_share_source"] = "brand_analytics_search_terms"
    market["search_click_share"] = 12.5
    market["search_purchase_share"] = 8.0
    market["search_terms_total"] = 10
    market["terms_with_competitor_top_click"] = 4
    market["search_share_period"] = {"start_date": "2026-06-01", "end_date": "2026-06-07"}
    market["search_term_competitors"] = [
        {
            "search_term": "chef knife",
            "search_frequency_rank": 2,
            "top_clicked_asins": [
                {"asin": "B999", "product_title": "Rival Knife", "click_share": 9.9}
            ],
            "top_click_is_competitor": True,
        }
    ]
    after = build_brand_analysis_section_manifest(metrics, narrative)
    assert _section_present(after, "market") is True

    pptx_bytes = build_brand_analysis_pptx(metrics, narrative, language="en")
    assert pptx_bytes[:2] == b"PK"


def test_search_term_competitor_annotation_marks_own_vs_competitor_asins():
    parsed_2024 = parse_brand_export(_csv_bytes(_source_rows_2024()), "2024.csv")
    parsed_2025 = parse_brand_export(_csv_bytes(_source_rows_2025()), "2025.csv")
    parsed_2025.brand_analytics = {
        "source": "brand_analytics_search_terms",
        "term_count": 2,
        "aggregate_click_share": 0.3,
        "aggregate_conversion_share": 0.2,
        "terms": [
            {
                "search_term": "chef knife",
                "search_frequency_rank": 1,
                "top_clicked_asins": [{"asin": "B001", "click_share": 0.4}],
            },
            {
                "search_term": "pan set",
                "search_frequency_rank": 2,
                "top_clicked_asins": [{"asin": "B999", "click_share": 0.5}],
            },
        ],
    }
    metrics = calculate_brand_metrics(parsed_2024, parsed_2025, brand_name="Acme")
    market = metrics["market_analysis"]
    terms = {t["search_term"]: t for t in market["search_term_competitors"]}
    assert terms["chef knife"]["top_click_is_competitor"] is False
    assert terms["chef knife"]["top_clicked_asins"][0]["is_brand_asin"] is True
    assert terms["pan set"]["top_click_is_competitor"] is True
    assert market["terms_with_competitor_top_click"] == 1
    assert market["search_terms_total"] == 2


def test_brand_download_refreshes_ambiguous_v2_chart_labels(monkeypatch):
    from app.services.brand_analysis.deck import charts
    from app.services.brand_analysis.deck.blocks import performance

    metrics = _metrics()
    rows = metrics["top_5_asins"]
    for index, item in enumerate(rows):
        item["asin"] = f"B0DEMO{index:04d}"
        item["product_name"] = f"Acme Premium stainless steel kitchen and dining set {index}"
    metrics["pptx_fingerprint"] = {"layout_version": 2}
    narrative = build_fallback_narrative(metrics)

    with monkeypatch.context() as old:
        old.setattr(performance, "_product_bar_label", lambda item, brand: item["product_name"][:34])
        legacy = build_brand_analysis_pptx(metrics, narrative, language="it")
    captured = []
    render = charts.hbar

    def capture(labels, *args, **kwargs):
        captured.extend(labels)
        return render(labels, *args, **kwargs)

    monkeypatch.setattr(charts, "hbar", capture)
    refreshed = brand_deck_for_download(legacy, metrics, narrative, "it")
    assert refreshed != legacy
    assert validate_pptx_bytes(refreshed)["slide_count"] == validate_pptx_bytes(legacy)["slide_count"]
    assert all(any(label.startswith(item["asin"]) for label in captured) for item in rows)
    metrics["pptx_fingerprint"]["layout_version"] = 3
    assert brand_deck_for_download(refreshed, metrics, narrative, "it") is refreshed
