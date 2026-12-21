"""Recent, marketplace-specific evidence for an explicit market search."""
import os
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.competitor import Competitor, CompetitorHistory
from app.models.market_snapshot import PriceSnapshot
from app.models.product import Product
from app.models.user import Organization
from app.services.market_search_evidence import fill_saved_metrics


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]
ASIN = "B0TEST0001"
TODAY = date.today()


@pytest_asyncio.fixture
async def accounts():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org, other = [Organization(name="Test", slug=uuid4().hex) for _ in range(2)]
            db.add_all([org, other])
            await db.flush()
            seller, vendor, outsider = [
                AmazonAccount(organization_id=owner.id, account_name=kind.value, account_type=kind,
                              marketplace_country="UK", marketplace_id="A1F83G8C2ARO7P")
                for owner, kind in ((org, AccountType.SELLER), (org, AccountType.VENDOR), (other, AccountType.SELLER))
            ]
            db.add_all([seller, vendor, outsider])
            await db.flush()
            yield db, seller, vendor, outsider
    finally:
        await engine.dispose()


async def test_fills_each_metric_from_its_latest_valid_observation(accounts):
    db, seller, _, _ = accounts
    previous = TODAY - timedelta(days=2)
    tracked = Competitor(organization_id=seller.organization_id, marketplace="UK", asin=ASIN)
    db.add_all([
        Product(account_id=seller.id, asin=ASIN, current_price=35, rating=3, review_count=1,
                updated_at=datetime.now(timezone.utc) - timedelta(days=4)),
        PriceSnapshot(account_id=seller.id, asin=ASIN, snapshot_date=TODAY, currency="GBP",
                      our_price=99, buy_box_price=17.25),
        tracked,
    ])
    await db.flush()
    db.add_all([
        CompetitorHistory(competitor_id=tracked.id, date=previous, price=19, rating=4.6, review_count=100),
        CompetitorHistory(competitor_id=tracked.id, date=TODAY, price=20, review_count=101),
    ])
    item = {"asin": ASIN.lower(), "price": None, "metric_sources": None, "metric_dates": None}
    await fill_saved_metrics(db, seller, item)
    assert item == {
        "asin": ASIN.lower(), "price": 17.25, "rating": 4.6, "review_count": 101,
        "metric_sources": {"price": "price_snapshot", "rating": "competitor_history", "review_count": "competitor_history"},
        "metric_dates": {"price": str(TODAY), "rating": str(previous), "review_count": str(TODAY)},
    }


async def test_preserves_live_values_and_accepts_zero_reviews(accounts):
    db, seller, _, _ = accounts
    db.add(Product(account_id=seller.id, asin=ASIN, current_price=16.45, rating=4, review_count=0))
    item = {"asin": ASIN, "rating": 4.8, "metric_sources": {"rating": "amazon"}}
    await fill_saved_metrics(db, seller, item)
    assert item == {
        "asin": ASIN, "rating": 4.8, "price": 16.45, "review_count": 0,
        "metric_sources": {"rating": "amazon", "price": "catalog", "review_count": "catalog"},
        "metric_dates": {"price": str(TODAY), "review_count": str(TODAY)},
    }
    live = {"asin": ASIN, "price": 14.2, "review_count": 0}
    await fill_saved_metrics(db, seller, live)
    assert live["price"] == 14.2 and live["review_count"] == 0
    assert live["metric_sources"] == {"rating": "catalog"}


async def test_vendor_cannot_use_list_price_other_accounts_or_other_markets(accounts):
    db, seller, vendor, outsider = accounts
    db.add_all([
        Product(account_id=vendor.id, asin=ASIN, current_price=125),
        Product(account_id=seller.id, asin=ASIN, current_price=102, rating=3),
        Product(account_id=vendor.id, asin="B0TEST0002", current_price=10, rating=5),
        PriceSnapshot(account_id=seller.id, asin=ASIN, snapshot_date=TODAY, currency="GBP", buy_box_price=13),
    ])
    for account, country in ((vendor, "FR"), (outsider, "UK")):
        db.add(Competitor(organization_id=account.organization_id, marketplace=country, asin=ASIN,
                          history=[CompetitorHistory(date=TODAY, price=70, rating=3.7, review_count=33)]))
    item = {"asin": ASIN}
    await fill_saved_metrics(db, vendor, item)
    assert item == {"asin": ASIN}


async def test_rejects_invalid_unobserved_stale_future_and_wrong_currency_values(accounts):
    db, seller, _, _ = accounts
    db.add_all([
        Product(account_id=seller.id, asin=ASIN, current_price=19.9, rating=4.7, review_count=23,
                updated_at=datetime.now(timezone.utc) - timedelta(days=40)),
        PriceSnapshot(account_id=seller.id, asin=ASIN, snapshot_date=TODAY, currency="EUR", buy_box_price=9),
        PriceSnapshot(account_id=seller.id, asin=ASIN, snapshot_date=TODAY - timedelta(days=1),
                      currency="GBP", our_price=10),
        Competitor(organization_id=seller.organization_id, marketplace="UK", asin=ASIN, current_price=40,
                   history=[
                       CompetitorHistory(date=TODAY + timedelta(days=1), price=11, rating=4, review_count=12),
                       CompetitorHistory(date=TODAY, price=0, rating=5.3, review_count=-1),
                       CompetitorHistory(date=TODAY - timedelta(days=8), price=13),
                       CompetitorHistory(date=TODAY - timedelta(days=31), rating=4, review_count=22),
                   ]),
    ])
    item = {"asin": ASIN}
    await fill_saved_metrics(db, seller, item)
    assert item == {"asin": ASIN}


async def test_vendor_can_use_dated_competitor_price_and_recent_review_history(accounts):
    db, _, vendor, _ = accounts
    previous = TODAY - timedelta(days=20)
    db.add(Competitor(organization_id=vendor.organization_id, marketplace="UK", asin=ASIN,
                      history=[CompetitorHistory(date=TODAY, price=19.9),
                               CompetitorHistory(date=previous, rating=4.5, review_count=10)]))
    item = {"asin": ASIN}
    await fill_saved_metrics(db, vendor, item)
    assert (item["price"], item["rating"], item["review_count"]) == (19.9, 4.5, 10)
    assert item["metric_sources"]["price"] == "competitor_history"
    assert item["metric_dates"] == {"price": str(TODAY), "rating": str(previous), "review_count": str(previous)}


async def test_vendor_batch_preserves_field_provenance_for_distinct_market_products(accounts):
    from app.services.market_search_evidence import fill_saved_market_rows

    db, _, vendor, _ = accounts
    for asin, price, rating in ((ASIN, 8.25, 3.2), ("B0TEST0002", 12.40, 4.9)):
        db.add(Competitor(organization_id=vendor.organization_id, marketplace="UK", asin=asin,
                          history=[CompetitorHistory(date=TODAY, price=price, rating=rating)]))
    rows = [{"asin": ASIN}, {"asin": "B0TEST0002", "price": 13.7}, {"asin": "B0TEST0003"}]
    await fill_saved_market_rows(db, vendor, rows)
    assert rows[0]["price"] == 8.25 and rows[0]["rating"] == 3.2
    assert rows[1]["price"] == 13.7 and rows[1]["rating"] == 4.9
    assert rows[1]["metric_sources"] == {"rating": "competitor_history"}
    assert rows[2] == {"asin": "B0TEST0003"}
