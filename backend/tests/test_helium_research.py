from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.v1.helium_research import ResearchRequest, normalize_research, research
from app.core import helium10


def request(mode="reverse", query="b07dyjj3tk", **kw):
    return ResearchRequest(mode=mode, market="IT", query=query, **kw)


@pytest.mark.parametrize("mode,query", [("score", "abc"), ("reverse", "0123456789!"),
                                       ("reviews", "a" * 11), ("related", "  "), ("edit", "fake")])
def test_bad_requests_never_get_to_helium(mode, query):
    with pytest.raises(ValidationError):
        request(mode, query)


def test_filters_are_bounded_and_do_not_accept_provider_fields():
    with pytest.raises(ValidationError):
        request("products", "rice", min_sales=-1)
    with pytest.raises(ValidationError):
        request("products", "rice", seller_id="any")
    with pytest.raises(ValidationError):
        request("related", "rice", max_reviews=10)
    r = request("products", " rice ", min_sales=20, max_reviews=0)
    method, args = r.request()
    assert method == "search_products"
    assert args["filters"] == {"title_include_keyword": "rice", "monthly_sales_from": 20, "review_count_to": 0}
    assert args["marketplace"] == "IT" and args["limit"] == 50
    result = normalize_research(r, {"products": [{"amazon_standard_identification_number": "B07DYJJ3TK",
        "reviews_rating": 4.5, "review_count": 0, "title": "Product", "monthly_revenue": None}]})
    assert result["rows"][0]["asin"] == "B07DYJJ3TK"
    assert result["rows"][0]["review_count"] == 0
    assert result["rows"][0]["monthly_revenue"] is None


def test_research_is_scoped_cached_and_limited(monkeypatch):
    client = Mock()
    client.call_tool.return_value = {"data": {"keywords": [{"phrase": "test", "organic_rank": 1,
        "search_volume": 0, "hidden_field": "sensitive"}] * 60, "pagination": {"total_count": 250,
        "next_cursor": "sensitive"}}}
    provider = Mock(return_value=client)
    monkeypatch.setattr(helium10, "get_brand_client", provider)
    org = SimpleNamespace(id=uuid4())
    result = research(request(), None, org)
    assert result["partial"] and result["total"] == 250 and len(result["rows"]) == 50
    assert "sensitive" not in str(result)
    assert result["rows"][0]["search_volume"] == 0 and result["rows"][0]["sponsored_rank"] is None
    assert client.call_tool.call_args.args[1]["asin"] == "B07DYJJ3TK"
    assert research(request(), None, org) == result
    assert client.call_tool.call_count == 1
    second = SimpleNamespace(id=uuid4())
    research(request(), None, second)
    assert client.call_tool.call_count == 2
    provider.assert_called_with(second.id)


def test_keyword_trends_reviews_listing_and_score():
    r = request("related", "seed")
    assert r.request()[0] == "get_keywords_by_keyword"
    assert normalize_research(r, {"keywords": []})["rows"] == []
    r = request("volume", "riso")
    rows = normalize_research(r, {"points": [{"date": "2026-07-14", "search_volume": 123}]})["rows"]
    assert rows == [{"date": "2026-07-14", "search_volume": 123}]
    r = request("reviews")
    with pytest.raises(ValueError):
        normalize_research(r, {"asin": "OTHER", "points": []})
    assert normalize_research(r, {"points": [{"date": "2026-07-14", "rating": 4.5}]})["rows"][0]["rating"] == 4.5
    score = normalize_research(request("score"), {"score_data": {r.query: {"lqs": 7.3,
        "metric_data": {"title_length": {"metric_title": "Title", "passed": False}}}}})
    assert score["score"] == 7.3 and score["rows"] == [{"criterion": "Title", "passed": False}]
    detail = normalize_research(request("listing"), {"seed_data": {"asin": r.query,
        "child_monthly_sales": 150, "monthly_sales": None}})
    assert detail["rows"][0]["child_monthly_sales"] == 150
    assert detail["rows"][0]["monthly_sales"] is None


@pytest.mark.parametrize("failure,code", [(helium10.Helium10QuotaError("private"), 429),
                                          (helium10.Helium10Error("private"), 502)])
def test_provider_errors_are_redacted(monkeypatch, failure, code):
    client = Mock()
    client.call_tool.side_effect = failure
    monkeypatch.setattr(helium10, "get_brand_client", lambda _: client)
    with pytest.raises(HTTPException) as exc:
        research(request(), None, SimpleNamespace(id=uuid4()))
    assert exc.value.status_code == code and "private" not in str(exc.value.detail)
