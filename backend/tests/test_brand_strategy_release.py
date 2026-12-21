"""Brand recommendations and scenario copy must agree with the selected sample."""
from copy import deepcopy
import json
import sys
from types import SimpleNamespace

import pytest

from app.services.brand_analysis_service import (
    BrandAnalysisNarrativeService,
    build_brand_analysis_pptx,
    build_fallback_narrative,
    build_growth_projection_scenarios,
    build_priority_actions,
    validate_pptx_bytes,
)


def _sample():
    return {
        "brand_name": "Example",
        "total_asins_2025": 12, "active_asins_2025": 12, "inactive_asins_2025": 0,
        "percentage_inactive_asins": 0, "declining_asins_count": 1, "comparable_active_asins_count": 11,
        "total_revenue_2024": 40000, "total_revenue_2025": 66000, "yoy_percent": 65,
        "asins_with_fewer_than_5_images": 7, "top_5_revenue_share": 86.1,
        "content_health": {
            "short_title_count": 1,
            "content_gap_asins": [
                {"asin": "B000000001", "revenue_2025": 4000, "issues": ["low_image_count"]},
                {"asin": "B000000002", "revenue_2025": 5000, "issues": ["short_title"]},
            ],
        },
        "growth_projection_scenarios": build_growth_projection_scenarios(66000, 65, 9.1),
        "rules": {"can_mention_vine": False},
    }


@pytest.mark.parametrize("language", ["it", "en"])
def test_all_active_sample_prioritizes_images_and_labels_the_scenario_baseline(language):
    metrics = _sample()
    narrative = build_fallback_narrative(metrics, language)
    actions = build_priority_actions(metrics, language)
    by_field = json.dumps(narrative, ensure_ascii=False).lower()
    assert all(word not in by_field for word in ("inattiv", "riattiv", "inactive", "reactivat", "buy box", "a+"))
    assert "7 ASIN" in narrative["overview"] and "7 ASIN" in actions[0]
    assert "b000000001" in by_field and "1 ASIN" in actions[2]
    assert ("1 titolo" if language == "it" else "1 short title") in actions[1]
    assert ("su 11" if language == "it" else "of 11") in by_field
    slides = validate_pptx_bytes(build_brand_analysis_pptx(metrics, narrative, language))["slide_texts"]
    scenarios = next(t for t in slides if ("Scenari di crescita" if language == "it" else "Growth Scenarios") in t)
    assert "2025" in scenarios and "2026" in scenarios and "12 ASIN" in scenarios
    assert ("campione" if language == "it" else "sample") in scenarios.lower()
    assert ("non è una previsione" if language == "it" else "not a forecast") in scenarios.lower()
    assert all(word not in scenarios.lower() for word in ("attuale", "current", "realistico", "realistic"))
    conclusions = next(t for t in slides if ("Conclusioni" if language == "it" else "Conclusions") in t)
    assert "7 ASIN" in conclusions and "urgen" not in conclusions.lower()


def test_unavailable_fields_cannot_become_gaps_or_assurances():
    metrics = {"brand_name": "Sparse", "content_health": {"aplus_content_available": False}}
    narrative = build_fallback_narrative(metrics)
    assert build_priority_actions(metrics) == []
    assert narrative["roadmap"] == []
    assert "0 ASIN" not in narrative["overview"] and "—" not in narrative["overview"]
    assert not narrative["weaknesses"] and not narrative["strengths"]
    metrics.update({"inactive_asins_2025": 1, "asins_with_fewer_than_5_images": None})
    it = build_fallback_narrative(metrics, "it")
    assert "riattivazione" in str(it["roadmap"]).lower()
    assert "1 ASIN" in it["overview"] and "immagini" not in str(it)


@pytest.mark.parametrize("malformed", [True, False])
def test_model_can_rank_evidence_but_cannot_invent_actions_or_override_the_summary(monkeypatch, malformed):
    metrics = _sample()
    expected = build_fallback_narrative(metrics)
    result = {"strengths": list(reversed(range(len(expected["strengths"])))),
              "weaknesses": list(reversed(range(len(expected["weaknesses"]))))}
    if malformed:
        result.update(overview="Reactivate 99 ASINs", blocks={"exec_summary": {"headline": "False"}},
                      weaknesses=["Unsafe"], roadmap=[{"title": "False"}])
    called = []

    def create(**kwargs):
        called.append(True)
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(result))])

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(
        Anthropic=lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=create)),
    ))
    actual = BrandAnalysisNarrativeService(api_key="test").generate(deepcopy(metrics))
    assert called
    if not malformed:
        expected["weaknesses"].reverse()
        expected["strengths"].reverse()
        expected["conclusions"]["strengths"].reverse()
        slides = validate_pptx_bytes(build_brand_analysis_pptx(metrics, actual))["slide_texts"]
        conclusions = next(t for t in slides if "Conclusions" in t)
        assert conclusions.index("86.1%") < conclusions.index("+65.0%")
    assert actual == expected


@pytest.mark.parametrize("scope", ["market", "brand"])
def test_prospect_decks_do_not_call_the_ranker(monkeypatch, scope):
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(
        Anthropic=lambda **kw: pytest.fail("Prospect slides do not use this ranking"),
    ))
    metrics = _sample()
    metrics["prospect"] = {"source": {"kind": "helium10_mt360", "scope": scope, "currency": "EUR"}}
    assert BrandAnalysisNarrativeService(api_key="test").generate(metrics) == build_fallback_narrative(metrics)
