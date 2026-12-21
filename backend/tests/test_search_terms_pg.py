"""Product search visibility uses the selected account's own catalog and complete BA weeks."""
from datetime import date, timedelta
import os
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import deps
from app.api.v1.analytics import router
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.brand_search_term import BrandSearchTerm
from app.models.product import Product
from app.models.user import Organization
from app.services.product_search_terms import product_search_terms

START = date(2026, 12, 6)
END = START + timedelta(days=6)
ASIN = "B0TEST0001"
OTHER = "B0TEST0002"


@pytest.mark.asyncio
@pytest.mark.parametrize("include_inactive", [False, True])
async def test_search_status_filter_keeps_catalog_join_account_scoped(include_inactive):
    account_id = uuid4()
    result = Mock()
    result.mappings.return_value.all.return_value = [{
        "account_id": account_id, "marketplace_country": "IT", "is_active": not include_inactive,
        "week_start": START, "week_end": END, "department": "Casa", "search_term": "Luce",
        "search_frequency_rank": 3, "asin": ASIN, "rank": 1, "click_share": "0.1",
        "conversion_share": None, "total": 1,
    }]
    db = Mock(execute=AsyncMock(return_value=result))
    response = await product_search_terms(
        db, [account_id], START, END, None, None, 0, 15, include_inactive=include_inactive,
    )
    query = str(db.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
    assert "products.account_id = brand_search_terms.account_id" in query
    assert ("products.is_active IS true" in query) == (not include_inactive)
    assert response.items[0].is_active is not include_inactive


@pytest_asyncio.fixture
async def api():
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires PostgreSQL")
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org, outsider = [Organization(name="Test", slug=uuid4().hex) for _ in range(2)]
            db.add_all([org, outsider])
            await db.flush()
            it, de, foreign = [AmazonAccount(organization_id=owner.id, marketplace_country=country,
                               marketplace_id=country, account_name=country, account_type=AccountType.SELLER)
                               for owner, country in ((org, "IT"), (org, "DE"), (outsider, "IT"))]
            db.add_all([it, de, foreign])
            await db.flush()
            db.add_all([Product(account_id=a.id, asin=ASIN) for a in (it, de, foreign)])
            db.add(Product(account_id=de.id, asin=OTHER, is_active=False))

            def term(account, text, clicked, frequency=42, dept="Casa", weeks=0):
                shift = timedelta(weeks=weeks)
                db.add(BrandSearchTerm(account_id=account.id, week_start=START + shift, week_end=END + shift,
                                       search_term=text, department=dept, search_frequency_rank=frequency,
                                       top_clicked=clicked, contains_account_asin=True))

            own = {"asin": ASIN, "rank": 2, "click_share": 0.1825, "conversion_share": 0}
            peer = {"asin": OTHER, "rank": 1, "click_share": 1}
            term(it, "Luce 10%", [peer, dict(own, rank=3, click_share=.01), own])
            term(it, "Luce 10%", [dict(own, click_share=None, conversion_share=-1)], None, "All")
            term(it, "Luce 100", [own], 13)
            term(it, "old", [own], 1, weeks=-1)
            term(it, "new", [own], 99, weeks=1)
            term(it, "unrelated", [peer])
            term(it, "missing", None)
            term(de, "Luce 10%", [peer, own])
            term(foreign, "private", [own], 1)
            await db.flush()

            app = FastAPI()
            app.include_router(router, prefix="/api/v1/analytics")
            app.dependency_overrides[deps.get_db] = lambda: db
            app.dependency_overrides[deps.get_user_organization] = lambda: org
            app.dependency_overrides[deps.get_current_user] = lambda: object()
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                async def get(**params):
                    query = dict(start_date=START, end_date=END)
                    return await client.get("/api/v1/analytics/search-terms", params=query | params)
                yield get, str(it.id), str(de.id), str(foreign.id)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_only_owned_clicks_and_complete_weeks_with_normalized_shares(api):
    get, it, _, foreign = api
    result = await get(account_ids=[it], start_date=START - timedelta(days=1),
                       end_date=END + timedelta(days=1), q="luCE 10%", asin=ASIN.lower())
    assert result.status_code == 200
    data = result.json()
    assert data["total"] == 2
    first, other = data["items"]
    assert first == dict(account_id=it, is_active=True, marketplace_country="IT", week_start=str(START), week_end=str(END),
                         department="Casa", search_term="Luce 10%", search_frequency_rank=42, asin=ASIN,
                         rank=2, click_share=18.25, conversion_share=0)
    assert other["department"] == "All" and other["search_frequency_rank"] is None
    assert other["click_share"] is other["conversion_share"] is None
    assert (await get(account_ids=[it], asin=OTHER)).json() == {"items": [], "total": 0}
    assert (await get(account_ids=[it, foreign])).status_code == 404
    assert (await get(end_date=START - timedelta(days=1))).status_code == 422
    assert (await get(limit=101)).status_code == 422


@pytest.mark.asyncio
async def test_pagination_keeps_accounts_products_and_weeks_distinct(api):
    get, it, de, _ = api
    query = dict(end_date=END + timedelta(days=7))
    all_rows = (await get(**query)).json()
    rows = all_rows["items"]
    assert all_rows["total"] == len(rows) == 6
    assert [r["search_term"] for r in rows[:2]] == ["new", "Luce 100"]
    assert [(r["asin"], r["click_share"]) for r in rows if r["account_id"] == de] == [
        (OTHER, 100), (ASIN, 18.25)
    ]
    assert next(row for row in rows if row["asin"] == OTHER)["is_active"] is False
    active = (await get(**query, include_inactive=False, account_ids=[it, de])).json()
    assert active == {"items": [row for row in rows if row["asin"] != OTHER], "total": 5}
    for offset in (0, 2, 4, 6):
        result = await get(**query, account_ids=[de, it], offset=offset, limit=2)
        assert result.json() == {"items": rows[offset:offset + 2], "total": 6}
