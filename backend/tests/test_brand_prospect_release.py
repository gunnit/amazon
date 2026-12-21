"""Regression tests for the prospect deck, using synthetic ASINs only."""
from io import BytesIO

import pandas as pd
import pytest
from pptx import Presentation
from pptx.util import Inches

from app.services.brand_analysis.deck.blocks.prospect import _fastest_area
from app.services.brand_analysis.prospect import OTHER_AREA, build_prospect_metrics
from app.services.brand_analysis_service import build_brand_analysis_pptx, validate_pptx_bytes


def _metrics(*, market=False):
    name = "Soup and stock cubes" if market else "Testbrand"
    rows = [
        {"asin": f"B0DEMO{i:04d}", "subcategory": group, "revenue": amount,
         "buy_box_owner": owner, "product_name": f"Product {i}", "units": amount / 5}
        for i, (group, amount, owner) in enumerate([
            ("Core", 800, "Amazon"), ("Large", 170.2, "Shop"), ("Small", 29.8, None),
            ("Core", 0, "Amazon"), ("Core", 0, None),
        ])
    ]
    earlier = [dict(row, revenue=v) for row, v in zip(rows, (750, 200, 10, 0, 0))]
    p = build_prospect_metrics(pd.DataFrame(earlier), pd.DataFrame(rows), brand_name=name)
    p["source"] = {"kind": "helium10_mt360", "market_name": name, "marketplace": "IT",
                   "currency": "EUR", "scope": "market" if market else "brand"}
    return {"brand_name": name, "prospect": p}


@pytest.mark.parametrize("lang,change", [("it", "+198,0%"), ("en", "+198.0%")])
def test_small_named_area_leads_every_growth_claim_and_table(lang, change):
    metrics = _metrics()
    assert metrics["prospect"]["areas"][2]["share"] == pytest.approx(2.98)
    deck = validate_pptx_bytes(build_brand_analysis_pptx(metrics, {}, language=lang))
    slides = deck["slide_texts"]
    assert sum(f"Small ({change})" in text for text in slides) == 3
    assert any(f"Small ({change})" in text and text.count(change) == 2 for text in slides)
    assert "5 ASIN" in slides[1] and "3 ASIN" in slides[1]
    channel = next(text for text in slides if "BUY BOX E VENDITORI" in text or "BUY BOX AND SELLERS" in text)
    assert "5 ASIN" in channel and "3 ASIN" in channel
    assert ("2 senza dato" if lang == "it" else "2 unknown") in channel
    assert ("sottocategorie" if lang == "it" else "subcategories") in slides[-1]


def test_growth_does_not_rank_other_zero_or_declining_segments_as_growing():
    areas = [{"name": key, "yoy_pct": pct, "share": 25} for key, pct in (
        ("Known", -10), ("Flat", 0), ("New", None), (OTHER_AREA, 500),
    )]
    assert _fastest_area(areas) is None


def test_growth_table_includes_last_named_area_even_when_other_grew_faster():
    current = pd.DataFrame([
        {"asin": f"B0DEMO{i:04d}", "subcategory": f"Group {i}", "revenue": amount}
        for i, amount in enumerate([120] * 8 + [25, 15], start=1)
    ])
    previous = current.assign(revenue=[120] * 8 + [10, 1])
    p = build_prospect_metrics(previous, current, brand_name="Testbrand")
    slides = validate_pptx_bytes(build_brand_analysis_pptx({"prospect": p}, {}, language="en"))["slide_texts"]
    assert p["areas"][-1]["name"] == OTHER_AREA
    assert p["areas"][-1]["yoy_pct"] > p["areas"][-2]["yoy_pct"]
    assert any(text.count("Group 9") == 2 and text.count("+150.0%") == 2 for text in slides)


def test_market_cover_and_method_only_describe_the_selected_market():
    pptx = build_brand_analysis_pptx(_metrics(market=True), {}, language="it")
    slides = validate_pptx_bytes(pptx)["slide_texts"]
    assert "tutti i marchi" in slides[0]
    assert all(word not in slides[-1].lower() for word in ("semafor", "listing", "farmaci", "multipack"))
    assert "sottocategorie" in slides[-1]
    boxes = [s for s in Presentation(BytesIO(pptx)).slides[0].shapes if s.has_text_frame and s.text]
    title, subtitle = boxes[1:3]
    assert "Soup and stock cubes" in title.text
    assert subtitle.top - (title.top + title.height) >= Inches(0.25)


def test_sparse_manual_export_has_no_empty_cards_or_unsupported_quality_claims():
    rows = pd.DataFrame([{"asin": "B0DEMO1234", "revenue": 100}])
    p = build_prospect_metrics(rows, rows, brand_name="Testbrand")
    deck = validate_pptx_bytes(build_brand_analysis_pptx({"prospect": p}, {}, language="it"))
    text = "\n".join(deck["slide_texts"])
    assert "B0DEMO1234" in text
    for unsupported in ("Chi produce", "0 aree", "Helium 10", "in rosso", "semafor"):
        assert unsupported not in text
