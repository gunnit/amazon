"""The selected ASIN must survive unavailable complementary metrics and related-product errors."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.v1.market_research import market_search
from app.core import helium10
from app.schemas.market_research import MarketSearchRequest

ASIN = "B0TEST0123"


class Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def all(self):
        return []


class Client:
    is_vendor = True
    available = True

    def __init__(self):
        self.calls = []
        self.payload = {"data": {"seed_data": {
            "asin": ASIN, "marketplace": "IT", "price": 16.9, "reviews_rating": 4.6, "review_count": 112
        }}}
        self.related_error = False

    def get_listing_details(self, asin, marketplace, *, strict):
        self.calls.append((asin, marketplace, strict))
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def search_catalog_by_keyword(self, query, max_results):
        if self.related_error:
            raise TimeoutError()
        return [{"asin": "B0RELATED1", "title": "Another product"}]


@pytest.fixture
def market(monkeypatch):
    client = Client()
    org = SimpleNamespace(id=uuid4())
    account = SimpleNamespace(id=uuid4(), account_type=SimpleNamespace(value="vendor"),
                              organization_id=org.id, marketplace_country="IT")
    product = {"asin": ASIN, "title": "Selected product"}
    monkeypatch.setattr("app.core.amazon.credentials.resolve_credentials", lambda *_: {})
    monkeypatch.setattr("app.core.amazon.sp_api_client.SPAPIClient", lambda *a, **k: client)
    monkeypatch.setattr("app.services.market_research_service._fetch_product_data", lambda *a, **k: dict(product))
    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: client if oid == org.id else None)
    monkeypatch.setattr(helium10.settings, "HELIUM10_MARKET_RESEARCH_FILL", False)

    async def execute(stmt):
        entity = stmt.column_descriptions[0]["name"]
        if entity == "id":
            return Result(getattr(client, "owned_id", None))
        return Result(account if entity == "AmazonAccount" else org)

    async def search(query=ASIN, kind="asin", opt=True, reference_only=False):
        data = MarketSearchRequest(account_id=str(account.id), search_type=kind, query=query, enrich_asin=opt, reference_only=reference_only)
        return await market_search(data, None, org, SimpleNamespace(execute=execute))
    return client, product, search


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["  b0test0123 ", "https://www.amazon.it/Prodotto/dp/B0TEST0123?ref=test"])
async def test_single_explicit_search_enriches_only_exact_asin(market, query):
    client, product, search = market
    result = await search(query, "keyword")
    assert (result.search_type, result.query) == ("asin", ASIN)
    assert client.calls == [(ASIN, "IT", True)]
    item, other = result.results
    assert (item.asin, item.price, item.rating, item.review_count) == (ASIN, 16.9, 4.6, 112)
    assert set(item.helium10_fields) == {"price", "review_count", "rating"}
    assert item.metric_sources["rating"] == "helium10" and not item.price_unavailable_reason
    assert item.missing_data == ["bsr"] and not other.helium10_fields


@pytest.mark.asyncio
async def test_keep_measured_zero_and_current_price_if_related_lookups_fail(market):
    client, product, search = market
    client.related_error = True
    product.update(price=13.5, review_count=0)
    item, = (await search()).results
    assert (item.price, item.review_count, item.rating) == (13.5, 0, 4.6)
    assert item.helium10_fields == ["rating"]
    assert item.metric_sources["price"] == "amazon"


@pytest.mark.asyncio
async def test_saved_metrics_prevent_unnecessary_lookups(monkeypatch, market):
    client, product, search = market
    product.update(price=14.95)
    async def fallback(db, account, item):
        item.update(review_count=56, rating=4.4, metric_dates={"rating": "2026-12-20"},
                    metric_sources={"review_count": "competitor_history", "rating": "competitor_history"})
    monkeypatch.setattr("app.services.market_search_evidence.fill_saved_metrics", fallback)
    item = (await search()).results[0]
    assert (item.price, item.review_count, item.rating) == (14.95, 56, 4.4)
    assert item.metric_dates["rating"] == "2026-12-20"
    assert not client.calls


@pytest.mark.asyncio
async def test_other_countries_and_quotas_never_invent_values(market):
    client, _, search = market
    for key, value in [("marketplace", "DE"), ("asin", "B012345678")]:
        client.payload = {"data": {"seed_data": {key: value, "rating": 4.1, "review_count": 11, "price": 5}}}
        item = (await search()).results[0]
        assert item.rating is item.review_count is item.price is None
        assert item.enrichment_status == "no_data"
    client.payload = helium10.Helium10QuotaError("quota")
    row = (await search()).results[0]
    assert row.enrichment_status == "quota_exceeded" and row.price is None


@pytest.mark.asyncio
async def test_no_single_lookup_for_keywords_or_when_disabled(market):
    client, product, search = market
    assert (await search("tavolo grande", "keyword")).search_type == "keyword"
    assert (await search(ASIN, "brand")).search_type == "brand"
    item = (await search(opt=False)).results[0]
    assert item.enrichment_status == "disabled" and item.price is None
    assert not client.calls


@pytest.mark.asyncio
async def test_automatic_fill_skips_own_catalog_even_if_enabled(monkeypatch, market):
    client, product, search = market
    client.owned_id = uuid4()
    monkeypatch.setattr(helium10.settings, "HELIUM10_MARKET_RESEARCH_FILL", True)
    item = (await search(opt=None)).results[0]
    assert not client.calls
    assert item.enrichment_status == "own_catalog" and item.rating is item.review_count is None


@pytest.mark.asyncio
async def test_explicit_product_preview_only_looks_up_the_requested_asin(market):
    client, product, search = market
    client.owned_id = uuid4()
    result = await search(opt=True, reference_only=True)
    item, = result.results
    assert result.total_found == 1 and client.calls == [(ASIN, "IT", True)]
    assert (item.price, item.review_count, item.rating) == (16.9, 112, 4.6)
    assert not (await search(opt=False, reference_only=True)).results[0].rating
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_related_vendor_results_use_dated_local_data_and_no_extra_paid_lookups(monkeypatch, market):
    client, product, search = market
    product.update(title="Acme Brodo vegetale", brand="Acme", category="Brodo")
    client.search_catalog_by_keyword = lambda *args, **kwargs: [
        {"asin": ASIN, "title": "Source"},
        {"asin": "B0WRONG001", "title": "Acme Contenitore per brodo", "category": "Barattoli"},
        {"asin": "B0WRONG002", "title": "Acme Batteria", "brand": "Acme"},
        {"asin": "B0RELATED1", "title": "Dado vegetale", "category": "brodo"},
        {"asin": "B0RELATED1", "title": "Duplicate", "category": "Brodo"},
    ]

    async def saved(db, account, items):
        if len(items) == 1 and items[0]["asin"] == "B0RELATED1":
            items[0].update(price=3.4, rating=4.5, review_count=0,
                            metric_sources={"price": "competitor_history"})

    monkeypatch.setattr("app.services.market_search_evidence.fill_saved_market_rows", saved)
    source, peer = (await search()).results
    assert source.asin == ASIN
    assert (peer.asin, peer.price, peer.rating, peer.review_count) == ("B0RELATED1", 3.4, 4.5, 0)
    assert peer.price_unavailable_reason is None and peer.missing_data == ["bsr"]
    assert client.calls == [(ASIN, "IT", True)]


@pytest.mark.asyncio
async def test_provider_estimates_are_optional_and_require_no_new_request(market):
    client, _, search = market
    client.payload["data"]["seed_data"].update(estimated_monthly_sales=844, estimated_revenue=19342.1)
    selected, other = (await search()).results
    assert (selected.estimated_monthly_sales, selected.estimated_revenue) == (844, 19342.1)
    assert {"estimated_monthly_sales", "estimated_revenue"}.issubset(selected.helium10_fields)
    assert other.estimated_monthly_sales is other.estimated_revenue is None
    assert len(client.calls) == 1
