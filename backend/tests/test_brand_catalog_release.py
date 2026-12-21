"""Regression coverage for bilingual Amazon catalog and sales slides."""
from io import BytesIO

import pytest
from pptx import Presentation
from pptx.util import Inches

from app.services.brand_analysis.deck.blocks.catalog import ContentAuditBlock
from app.services.brand_analysis.deck.blocks.channel import OperationalGapBlock
from app.services.brand_analysis.deck.blocks.performance import ActiveInactiveBlock, CatalogHealthBlock
from app.services.brand_analysis.deck.context import DeckContext
from app.services.brand_analysis.deck.primitives import DeckBuilder


def _render(block, metrics, language, narrative=None):
    ctx = DeckContext(metrics, narrative or {}, language)
    deck = DeckBuilder(ctx.brand)
    assert block.is_available(ctx)
    assert block.render(ctx, deck, 4).rendered
    slide = Presentation(BytesIO(deck.to_bytes())).slides[0]
    text = "\n".join(shape.text for shape in slide.shapes if shape.has_text_frame)
    return slide, text


def _table(slide):
    shape, = [shape for shape in slide.shapes if shape.has_table]
    assert shape.top >= Inches(3.05)  # The KPI row ends above the table.
    assert shape.top + shape.height < Inches(6.5)  # The summary starts here.
    return [[cell.text for cell in row.cells] for row in shape.table.rows]


@pytest.mark.parametrize("language,field,limit,permission", [
    ("it", "Numero di offerte", "Quota stimata delle ricerche", "Autorizzazioni di accesso mancanti"),
    ("en", "Offer count", "Estimated share of searches", "Missing access permissions"),
])
def test_catalog_labels_cover_all_fields_and_deduplicate_limits(language, field, limit, permission):
    fields = ["price", "rating", "reviews", "images", "sellers", "offer_count", "buy_box_owner"]
    limits = [
        "market_revenue_share", "search_share_proxy", "fba_fees", "buy_box_owner_history",
        "buy_box_percentage", "optional_catalog_fields", "missing_permission", "missing_permission",
        "sales_data_2024", "sales_data_2025", "aplus_content", "new_internal_key",
    ]
    _, text = _render(CatalogHealthBlock(), {
        "total_asins_2025": 12,
        "data_completeness": {"missing_optional_fields_2025": fields},
        "limitations": {"items": [{"area": area} for area in limits]},
    }, language)
    assert field in text and limit in text and text.count(permission) == 1
    assert "Buy Box" in text and "2024" in text and "A+" in text
    assert "_" not in text and "discovery" not in text
    if language == "it":
        assert not any(word in text for word in ("price", "reviews", "rating", "sellers", "offer count"))


@pytest.mark.parametrize("language,account,units,label", [
    ("it", "vendor", "14.733", "Unità spedite nel 2025"),
    ("en", "vendor", "14,733", "Units shipped in 2025"),
    ("it", "seller", "14.733", "Unità nel 2025"),
    ("en", "seller", "14,733", "Units in 2025"),
])
def test_fixed_selection_shows_units_instead_of_inferring_launches(language, account, units, label):
    metrics = {"total_asins_2025": 12, "total_units_sold_2025": 14733, "new_asins_yoy": 0}
    _, text = _render(CatalogHealthBlock(), {
        **metrics, "report_scope": {"selection": "asin_list", "account_type": account},
    }, language)
    assert units in text and label in text
    assert "Nuovi rispetto" not in text and "New since" not in text
    _, catalog = _render(CatalogHealthBlock(), metrics, language)
    assert ("Nuovi rispetto" if language == "it" else "New since") in catalog


@pytest.mark.parametrize("language,summary", [
    ("it", "tutti gli ASIN analizzati hanno generato fatturato (12 su 12)"),
    ("en", "Every ASIN analyzed generated revenue in 2025 (12 of 12)"),
])
def test_full_activation_overrides_stale_opportunity(language, summary):
    _, text = _render(ActiveInactiveBlock(), {
        "active_asins_2025": 12, "inactive_asins_2025": 0, "percentage_inactive_asins": 0,
    }, language, {"blocks": {"active_inactive": {"insight": "latent value", "recommendation": "recover"}}})
    assert summary in text
    assert "latent" not in text and "recover" not in text


def test_inactive_catalog_uses_the_whole_catalog_as_denominator():
    _, text = _render(ActiveInactiveBlock(), {
        "active_asins_2025": 9, "inactive_asins_2025": 3, "total_asins_2025": 12,
    }, "it")
    assert "3 ASIN su 12 (25,0%)" in text


@pytest.mark.parametrize("language,issue,price", [
    ("it", "Meno di 5 immagini", "€ 33.013"),
    ("en", "Fewer than 5 images", "€33,013"),
])
def test_content_audit_distinguishes_catalog_counts_from_revenue_ranked_examples(language, issue, price):
    rows = [
        {"asin": f"B{idx:09d}", "product_name": "Example Product\nName",
         "issues": ["low_image_count", "short_title", "low_reviews"], "revenue_2025": 33013 - idx}
        for idx in range(10)
    ]
    slide, text = _render(ContentAuditBlock(), {
        "brand_name": "Example", "total_asins_2025": 12, "average_images_per_asin": 6.2,
        "asins_with_fewer_than_5_images": 10, "content_health": {"content_gap_asins": rows},
    }, language)
    table = _table(slide)
    assert len(table) == 8 and table[-1][0] == "B000000006"
    assert table[1][:3] == ["B000000000", "Product Name", price]
    assert issue in table[1][3] and "(+1)" in table[1][3] and "_" not in table[1][3]
    assert "10" in text and "12" in text


def test_review_only_legacy_records_keep_rating_and_review_evidence():
    slide, _ = _render(ContentAuditBlock(), {
        "content_health": {},
        "review_rating_weaknesses": {"weak_asins": [{
            "asin": "B000000001", "issues": ["low_rating"], "reviews": 17, "rating": 3.42,
        }]},
    }, "it")
    assert _table(slide)[1] == ["B000000001", "17", "3,42", "Valutazione sotto 4"]


@pytest.mark.parametrize("language,comparison,active,amount", [
    ("it", "1 su 11 ASIN comparabili (9,1%)", "ASIN attivi nel 2025 sono 12", "€ 14.295"),
    ("en", "1 of 11 comparable ASINs (9.1%)", "12 ASINs generated revenue", "€14,295"),
])
def test_declines_use_matched_asins_and_rank_only_categories_with_baselines(language, comparison, active, amount):
    categories = [
        {"subcategory": f"Category {i}", "revenue_2024": 100, "revenue_2025": 100 + i, "yoy_percent": i}
        for i in range(7)
    ] + [
        {"subcategory": "New", "revenue_2024": 0, "revenue_2025": 200, "yoy_percent": None},
        {"subcategory": "Herbs", "revenue_2024": 14295, "revenue_2025": 8532, "yoy_percent": -40.3},
    ]
    slide, text = _render(OperationalGapBlock(), {
        "active_asins_2025": 12, "comparable_active_asins_count": 11, "declining_asins_count": 1,
        "percentage_declining_asins_among_active": 8.3, "revenue_by_subcategory": categories,
    }, language, {"blocks": {"operational_gap": {"insight": "Wrong denominator"}}})
    assert comparison in text and active in text and "Wrong denominator" not in text
    table = _table(slide)
    assert len(table) == 7 and table[1][:2] == ["Herbs", amount]
    assert all(row[0] != "New" for row in table)


def test_missing_baseline_does_not_report_a_zero_decline_rate():
    _, text = _render(OperationalGapBlock(), {
        "active_asins_2025": 4, "comparable_active_asins_count": 0,
        "declining_asins_count": 0, "percentage_declining_asins_among_active": 0,
        "asins_with_more_than_1_seller": 2,
    }, "it")
    assert "Nessun ASIN ha generato fatturato in entrambi gli anni" in text
    assert "0,0%" not in text
