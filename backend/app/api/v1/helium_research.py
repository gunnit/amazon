"""On-demand, read-only Helium 10 research for the current organization."""
from datetime import datetime, timezone
from math import isfinite
import threading
import time
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.deps import CurrentOrganization, CurrentUser
from app.core import helium10

router = APIRouter()
_cache = WeakKeyDictionary()
_lock = threading.Lock()
_LIMIT = 50


class ResearchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    mode: Literal["reverse", "related", "volume", "score", "reviews", "products", "listing"]
    market: Literal["IT", "FR", "DE", "ES", "UK", "NL", "US", "CA", "MX", "BR", "JP", "IN", "AU", "AE", "SA"]
    query: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")

    min_sales: int | None = Field(default=None, ge=0, le=10_000_000)
    max_reviews: int | None = Field(default=None, ge=0, le=10_000_000)

    @model_validator(mode="after")
    def validate_query(self):
        if self.mode != "products" and (self.min_sales is not None or self.max_reviews is not None):
            raise ValueError("Filters only apply to product searches")
        if self.mode in {"reverse", "score", "reviews", "listing"}:
            if len(self.query) != 10 or not self.query.isascii() or not self.query.isalnum():
                raise ValueError("A 10-character ASIN is required")
            self.query = self.query.upper()
        return self

    def request(self):
        q = self.query
        name, args = {
            "reverse": ("get_keywords_by_asin", {"asin": q, "limit": _LIMIT, "response_format": "inline"}),
            "related": ("get_keywords_by_keyword", {"seed_keyword": q, "limit": _LIMIT, "response_format": "inline"}),
            "volume": ("get_keywords_search_volume_history", {"keyword": q}),
            "reviews": ("get_asin_reviews_history", {"asin": q}),
            "score": ("get_listing_score", {"asin": q}),
            "products": ("search_products", {"filters": {"title_include_keyword": q},
                                             "limit": _LIMIT, "sort_by": "-monthly_sales"}),
            "listing": ("get_listing_details", {"asin": q}),
        }[self.mode]
        if self.mode == "products":
            if self.min_sales is not None:
                args["filters"]["monthly_sales_from"] = self.min_sales
            if self.max_reviews is not None:
                args["filters"]["review_count_to"] = self.max_reviews
        return name, {"marketplace": self.market, **args}


def _number(value):
    # A missing rank or price is not zero. Never return NaN in JSON.
    if type(value) in (float, int) and isfinite(value):
        return value
    return None


def _text(value):
    return value.strip()[:300] if isinstance(value, str) else ""


def _rows(data, field):
    values = data.get(field)
    if not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
        raise ValueError("Missing or invalid research data")
    return values


def normalize_research(request, data):
    """Expose only the fields used in the UI. Never return provider cursors or download links."""
    if not isinstance(data, dict):
        raise ValueError("Incomplete research response")
    mode = request.mode
    rows = []
    score = None
    if mode in {"reverse", "related"}:
        for item in _rows(data, "keywords"):
            phrase = _text(item.get("phrase"))
            if not phrase:
                continue
            rows.append({"keyword": phrase, **{k: _number(item.get(k)) for k in (
                "search_volume", "competing_products", "organic_rank", "sponsored_rank",
                "sponsored_brands_video_rank", "keyword_sales_weekly", "title_density",
            )}})
    elif mode == "score":
        result = data["score_data"][request.query]
        if result.get("asin", request.query) != request.query:
            raise ValueError("Different product")
        score = _number(result.get("lqs"))
        for key, spec in result["metric_data"].items():
            passed = spec.get("passed")
            rows.append({"criterion": _text(spec.get("metric_title")) or _text(key),
                         "passed": passed if isinstance(passed, bool) else None})
    elif mode in {"reviews", "volume"}:
        if mode == "reviews" and data.get("asin", request.query) != request.query:
            raise ValueError("Different product")
        for item in _rows(data, "points"):
            if not _text(item.get("date")):
                continue
            keys = ("rating", "review_count") if mode == "reviews" else ("search_volume",)
            rows.append({"date": _text(item["date"]), **{k: _number(item.get(k)) for k in keys}})
        rows.sort(key=lambda row: row["date"], reverse=True)
    else:
        items = [data["seed_data"]] if mode == "listing" else _rows(data, "products")
        for item in items:
            asin = _text(item.get("asin") or item.get("amazon_standard_identification_number"))
            if not asin or (mode == "listing" and asin != request.query):
                raise ValueError("Different or unknown product")
            rows.append({"asin": asin, "title": _text(item.get("title")),
                         "rating": _number(item.get("reviews_rating", item.get("rating"))),
                         **{k: _number(item.get(k)) for k in (
                             "price", "review_count", "sales_rank", "monthly_sales",
                             "monthly_revenue", "child_monthly_sales", "number_of_sellers", "number_of_videos", "number_of_images",
                         )}})
    page = data.get("pagination") or {}
    total = _number(page.get("total_count"))
    partial = len(rows) > _LIMIT or (total is not None and total > len(rows)) or bool(
        page.get("has_more") or page.get("truncated")
    )
    return {"mode": mode, "market": request.market, "query": request.query, "score": score,
            "rows": rows[:_LIMIT], "total": total, "partial": partial,
            "observed_at": datetime.now(timezone.utc).isoformat()}


def _lookup(client, organization_id, payload):
    key = (organization_id, payload.mode, payload.market, payload.query, payload.min_sales, payload.max_reviews)
    with _lock:
        cache = _cache.setdefault(client, {})
        cached = cache.get(key)
        if cached and time.monotonic() - cached[0] < 1800:
            return cached[1]
    method, params = payload.request()
    response = client.call_tool(method, params)
    result = normalize_research(payload, helium10.Helium10Client._data(response, method))
    with _lock:
        if len(cache) >= 32:
            cache.pop(next(iter(cache)))
        cache[key] = (time.monotonic(), result)
    return result


@router.post("/helium10/research")
def research(payload: ResearchRequest, current_user: CurrentUser, organization: CurrentOrganization):
    client = None
    try:
        client = helium10.get_brand_client(organization.id)
        if client is None:
            raise HTTPException(409, "helium10_auth")
        return _lookup(client, organization.id, payload)
    except HTTPException:
        raise
    except helium10.Helium10QuotaError:
        raise HTTPException(429, "helium10_quota") from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, "helium10_incomplete") from None
    except Exception:
        code = "helium10_auth" if client is not None and not client.available else "helium10_unavailable"
        raise HTTPException(502, code) from None
