"""Scoped, on-demand market comparisons with no writes to stored reports."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.v1.market_research import complete_market_metrics
from app.core import helium10
from app.models.amazon_account import AccountType
from app.schemas.market_research import MarketMetricRequest
from app.services.market_research_service import MarketResearchService


ASINS = ["B0CB8Z5STV", "B0TARGET01", "B0TARGET02", "B0TARGET03", "B0TARGET04", "B0TARGET05"]
FIELDS = ("price", "review_count", "rating")


@pytest.fixture
def batch(monkeypatch):
    org = SimpleNamespace(id=uuid4())
    account = SimpleNamespace(id=uuid4(), organization_id=org.id, account_type=AccountType.VENDOR,
                              marketplace_country="IT")
    report = SimpleNamespace(id=uuid4(), account_id=account.id, status="completed", marketplace="IT",
                             product_snapshot={"asin": ASINS[0], "price": 99, "review_count": 20},
                             competitor_data=[{"asin": ASINS[1], "rating": 2}])
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: account)))
    provider = Mock(available=True)

    def listing(asin, country, *, strict):
        assert country == "IT" and strict
        return {"data": {"seed_data": {"asin": asin, "marketplace": country, "price": 11.29,
                                        "reviews_rating": 4.4, "review_count": 33}}}

    provider.get_listing_details.side_effect = listing
    saved = AsyncMock()
    get_report = AsyncMock(return_value=report)
    monkeypatch.setattr(MarketResearchService, "get_report", get_report)
    monkeypatch.setattr("app.services.market_search_evidence.fill_saved_market_rows", saved)
    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: provider if oid == org.id else None)
    monkeypatch.setattr(helium10.settings, "HELIUM10_MARKET_RESEARCH_FILL", False)

    async def run(asins=ASINS[:2], *, fields=FIELDS, historical=False):
        request = MarketMetricRequest(
            account_id=account.id, report_id=report.id if historical else None,
            targets=[dict(asin=asin, fields=fields) for asin in asins],
        )
        return await complete_market_metrics(request, None, org, db)

    return SimpleNamespace(**locals())


@pytest.mark.asyncio
async def test_recent_view_checks_report_ownership_and_never_reuses_or_rewrites_snapshots(batch):
    old = deepcopy(batch.report)
    rows = await batch.run(historical=True)
    batch.get_report.assert_awaited_once_with(batch.report.id, batch.org.id)
    assert batch.report == old
    assert [row.asin for row in rows] == ASINS[:2]
    for row in rows:
        assert (row.price, row.rating, row.review_count) == (11.29, 4.4, 33)
        assert row.metric_sources == {field: "helium10" for field in FIELDS}
        assert not row.missing_data and not row.enrichment_status


@pytest.mark.asyncio
async def test_batch_is_bounded_distinct_and_marketplace_scoped(batch):
    for asins in ([], ASINS, ["INVALID"]):
        with pytest.raises(ValidationError):
            await batch.run(asins)
    for asins in ([ASINS[0], ASINS[0]], [ASINS[2]]):
        with pytest.raises(HTTPException):
            await batch.run(asins, historical=True)
    batch.report.marketplace = "DE"
    with pytest.raises(HTTPException):
        await batch.run(historical=True)
    batch.report.account_id = uuid4()
    with pytest.raises(HTTPException):
        await batch.run(historical=True)
    batch.db.execute.return_value = SimpleNamespace(scalar_one_or_none=lambda: None)
    with pytest.raises(HTTPException):
        await batch.run()
    batch.provider.get_listing_details.assert_not_called()


@pytest.mark.asyncio
async def test_only_missing_metrics_trigger_provider_and_zeros_are_preserved(batch):
    async def local(db, account, rows):
        rows[0].update(review_count=0, rating=4.2, metric_dates={"rating": "2026-12-15"},
                       metric_sources={"rating": "competitor_history"})
        rows[1].update(review_count=0)

    batch.saved.side_effect = local
    first, second = await batch.run(fields=["review_count", "rating"])
    assert first.price is None and first.rating == 4.2 and first.review_count == 0
    assert first.metric_dates["rating"] == "2026-12-15" and first.metric_sources["rating"] == "competitor_history"
    assert second.rating == 4.4 and second.review_count == 0
    batch.provider.get_listing_details.assert_called_once_with(ASINS[1], "IT", strict=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason", [
    (helium10.Helium10QuotaError("quota"), "quota_exceeded"),
    (TimeoutError("offline"), "unavailable"),
])
async def test_batch_stops_after_provider_failure_and_returns_partial_evidence(batch, failure, reason):
    batch.provider.get_listing_details.side_effect = [
        {"asin": ASINS[0], "marketplace": "IT", "price": 8.75},
        failure,
    ]
    rows = await batch.run(ASINS[:5])
    assert batch.provider.get_listing_details.call_count == 2
    assert rows[0].price == 8.75 and rows[0].enrichment_status == "no_data"
    for row in rows[1:]:
        assert row.price is row.review_count is row.rating is None
        assert row.enrichment_status == reason


@pytest.mark.asyncio
async def test_disconnected_and_cross_listing_responses_are_honest(batch, monkeypatch):
    batch.provider.get_listing_details.side_effect = [
        {"asin": ASINS[1], "price": 22, "rating": 4.6},
        {"asin": ASINS[1], "marketplace": "DE", "review_count": 15},
    ]
    rows = await batch.run()
    assert all(row.enrichment_status == "no_data" and set(row.missing_data) == set(FIELDS) for row in rows)
    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: None)
    assert all(row.enrichment_status == "not_connected" for row in await batch.run())


@pytest.mark.asyncio
async def test_seller_uses_one_batch_of_amazon_prices_before_provider(batch, monkeypatch):
    batch.account.account_type = AccountType.SELLER
    client = Mock()
    client.get_market_prices_for_asins.return_value = {ASINS[0]: 7.25, ASINS[1]: 8.5}
    monkeypatch.setattr("app.core.amazon.credentials.resolve_credentials", lambda *_: {})
    monkeypatch.setattr("app.core.amazon.sp_api_client.SPAPIClient", lambda *a, **k: client)
    rows = await batch.run(fields=["price"])
    client.get_market_prices_for_asins.assert_called_once_with(ASINS[:2])
    assert [row.price for row in rows] == [7.25, 8.5]
    assert all(row.metric_sources == {"price": "amazon"} for row in rows)
    batch.provider.get_listing_details.assert_not_called()
