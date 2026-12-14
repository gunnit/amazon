"""Competitor tracking snapshot mapping and price-change alert logic."""
from decimal import Decimal

from app.services.competitor_tracking_service import (
    PRICE_CHANGE_ALERT_THRESHOLD_PCT,
    price_change_percent,
    snapshot_to_fields,
)


def test_snapshot_to_fields_maps_all_metrics():
    fields = snapshot_to_fields({
        "asin": "B0TEST12345",
        "title": "Chef Knife",
        "brand": "ZWILLING",
        "price": 49.99,
        "bsr": 1234,
        "review_count": 120,
        "rating": 4.5,
    })
    assert fields["title"] == "Chef Knife"
    assert fields["brand"] == "ZWILLING"
    assert fields["price"] == Decimal("49.99")
    assert fields["bsr"] == 1234
    assert fields["review_count"] == 120
    assert fields["rating"] == Decimal("4.5")


def test_snapshot_to_fields_keeps_missing_metrics_none():
    fields = snapshot_to_fields({"asin": "B0TEST12345", "title": "Knife"})
    assert fields["price"] is None
    assert fields["bsr"] is None
    assert fields["review_count"] is None
    assert fields["rating"] is None


def test_price_change_percent():
    assert price_change_percent(Decimal("10.00"), Decimal("11.00")) == 10.0
    assert price_change_percent(Decimal("10.00"), Decimal("9.00")) == -10.0
    assert price_change_percent(None, Decimal("9.00")) is None
    assert price_change_percent(Decimal("10.00"), None) is None
    assert price_change_percent(Decimal("0"), Decimal("9.00")) is None


def test_small_price_moves_stay_below_alert_threshold():
    change = price_change_percent(Decimal("25.00"), Decimal("25.50"))
    assert abs(change) < PRICE_CHANGE_ALERT_THRESHOLD_PCT

    change = price_change_percent(Decimal("25.00"), Decimal("23.00"))
    assert abs(change) >= PRICE_CHANGE_ALERT_THRESHOLD_PCT


def test_explicit_helium_review_lookup_is_scoped_and_fill_only(monkeypatch):
    import asyncio
    import os
    from datetime import date
    from uuid import uuid4

    import pytest
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.core import helium10
    from app.models.competitor import Competitor, CompetitorHistory
    from app.models.user import Organization
    from app.services.competitor_tracking_service import CompetitorTrackingService

    url = os.getenv("TEST_DATABASE_URL")
    if not url or not url.startswith("postgresql+asyncpg://"):
        pytest.skip("Needs a migrated PostgreSQL test database")
    org_id = uuid4()
    calls = []

    class Client:
        available = True

        def get_listing_details(self, asin, country, *, strict):
            calls.append((asin, country))
            return {"data": {"seed_data": {"review_count": 123, "reviews_rating": 4.8, "price": 87}}}

    monkeypatch.setattr(helium10, "get_brand_client", lambda oid: Client() if oid == org_id else None)

    async def verify():
        engine = create_async_engine(url)
        try:
            async with AsyncSession(engine) as db:
                other = uuid4()
                for oid in [org_id, other]:
                    db.add(Organization(id=oid, name="Test", slug=str(oid)))
                await db.flush()
                current = Competitor(organization_id=org_id, asin="B0TEST0001", marketplace="IT", rating=4.2)
                db.add_all([
                    current,
                    Competitor(organization_id=org_id, asin="B0TEST0002", marketplace="FR", is_tracking=False),
                    Competitor(organization_id=other, asin="B0TEST0003", marketplace="IT"),
                ])
                await db.flush()
                db.add(CompetitorHistory(competitor_id=current.id, date=date.today(), review_count=80, price=10))
                await db.flush()
                service = CompetitorTrackingService(db)
                first = await service.fill_missing_reviews(org_id)
                assert first == {"checked": 1, "updated": 1, "error": None}
                await db.refresh(current)
                assert current.rating == Decimal("4.20") and current.review_count == 123
                assert current.current_price is None
                point = await db.scalar(select(CompetitorHistory).where(CompetitorHistory.competitor_id == current.id))
                assert point.review_count == 80 and point.price == 10 and point.rating is None
                assert (await service.fill_missing_reviews(org_id))["checked"] == 0
                assert calls == [("B0TEST0001", "IT")]
                await db.rollback()
        finally:
            await engine.dispose()

    asyncio.run(verify())
