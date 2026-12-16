"""Verify the standalone partial MT360 deck in both languages and scopes."""
from io import BytesIO

import pytest
from pptx import Presentation

from app.services.brand_analysis.deck.partial_market import build_partial_market_deck
from app.services.brand_analysis_service import validate_pptx_bytes


def _metrics(scope):
    years = {}
    for year, expected, received in (("2024", 24, 24), ("2025", 27, 26)):
        products = [
            {"asin": f"B{year}{i:05d}", "product_name": f"Item {i}", "revenue": 12345 - i, "units": 1234 - i}
            for i in range(8)
        ]
        years[year] = dict(expected=expected, received=received, matched=received, products=products)
    return {
        "brand_name": "Example",
        "prospect": {"source": {
            "kind": "helium10_mt360", "scope": scope, "market_name": "Pasta",
            "marketplace": "IT", "currency": "EUR",
        }},
        "partial_market": years,
    }


@pytest.mark.parametrize("language,warning,amount,units", [
    ("it", "COPERTURA PARZIALE", "€ 12.345", "1.234"),
    ("en", "PARTIAL COVERAGE", "€12,345", "1,234"),
])
def test_market_deck_separates_observed_products_and_labels_every_slide(language, warning, amount, units):
    metrics = _metrics("market")
    metrics["partial_market"]["2024"]["products"][0]["product_name"] = "Long\nname " + "W" * 150
    deck = build_partial_market_deck(metrics, language)
    slides = validate_pptx_bytes(deck)["slide_texts"]
    assert len(slides) == 4
    for text in slides:
        assert warning in text and "Helium 10 Market Tracker 360" in text
        assert "%" not in text and "Example" not in text
    assert "Pasta" in slides[0] and "24 / 24" in slides[0] and "26 / 27" in slides[0]
    assert "Long name " in slides[1] and "…" in slides[1] and "W" * 44 not in slides[1]
    for year, other, text in (("2024", "2025", slides[1]), ("2025", "2024", slides[2])):
        assert text.index(f"B{year}00000") < text.index(f"B{year}00007")
        assert f"B{other}" not in text
        assert amount in text and units in text
    assert "2025\n27\n26\n26\n8" in slides[3]
    prs = Presentation(BytesIO(deck))
    for slide in prs.slides:
        for shape in slide.shapes:
            assert 0 <= shape.left <= shape.left + shape.width <= prs.slide_width + 1
            assert 0 <= shape.top <= shape.top + shape.height <= prs.slide_height + 1


@pytest.mark.parametrize("language,empty", [
    ("it", "Nessun ASIN ricevuto"),
    ("en", "No returned ASIN"),
])
def test_brand_deck_does_not_infer_zero_sales_or_show_other_products(language, empty):
    metrics = _metrics("brand")
    metrics["partial_market"]["2024"].update(matched=0, products=[])
    metrics["partial_market"]["2025"].update(matched=1, products=[
        {"asin": "B000000001", "product_name": "Example pasta", "revenue": 400, "units": 0}
    ])
    deck = build_partial_market_deck(metrics, language)
    slides = validate_pptx_bytes(deck)["slide_texts"]
    assert "Example" in slides[0]
    assert empty in slides[1] and "€" not in slides[1]
    assert "B000000001" in slides[2] and "Example pasta" in slides[2]
    assert "2024\n24\n24\n0\n0" in slides[3]
    assert "2025\n27\n26\n1\n1" in slides[3]
