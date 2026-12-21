"""Dated local evidence for the explicitly requested market-search ASIN."""
from datetime import date, timedelta

from sqlalchemy import Date, case, cast, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.competitor import Competitor, CompetitorHistory
from app.models.market_snapshot import PriceSnapshot
from app.models.product import Product
from app.services.market_research_service import _metric_value
from app.services.market_snapshot_service import _currency_for_country


async def fill_saved_metrics(db: AsyncSession, account: AmazonAccount, item: dict) -> None:
    """Fill gaps from recent local records, preferring dated observations on ties."""
    asin = (item.get("asin") or "").strip().upper()
    country = (account.marketplace_country or "").strip().upper()
    missing = {key for key in ("price", "rating", "review_count") if item.get(key) is None}
    if not asin or not country or not missing:
        return

    today = date.today()
    price_since = today - timedelta(days=7)
    reviews_since = today - timedelta(days=30)
    seller = account.account_type == AccountType.SELLER

    # Competitor tracking is organization-wide within a single marketplace.
    # The current competitor record can contain older, undated values.
    history = select(
        literal("competitor_history").label("source"),
        CompetitorHistory.date.label("observed"),
        CompetitorHistory.price, CompetitorHistory.rating, CompetitorHistory.review_count,
    ).join(Competitor).where(
        Competitor.organization_id == account.organization_id,
        Competitor.marketplace == country,
        Competitor.asin == asin,
        Competitor.is_tracking.is_(True),
        CompetitorHistory.date.between(reviews_since, today),
    )

    # The catalog date is its last update. Vendor current_price can be MSRP.
    updated = cast(func.timezone("UTC", Product.updated_at), Date)
    catalog = select(
        literal("catalog"), updated,
        case((Product.is_available, Product.current_price)) if seller else None,
        Product.rating, Product.review_count,
    ).where(
        Product.account_id == account.id,
        Product.asin == asin,
        Product.source == "amazon_sync",
        Product.is_active.is_(True),
        updated.between(reviews_since, today),
    )

    queries = [history, catalog]
    if seller and "price" in missing:
        # our_price is copied from the catalog, not observed on this date.
        queries.append(select(
            literal("price_snapshot"), PriceSnapshot.snapshot_date,
            PriceSnapshot.buy_box_price, None, None,
        ).where(
            PriceSnapshot.account_id == account.id,
            PriceSnapshot.asin == asin,
            PriceSnapshot.currency == _currency_for_country(country),
            PriceSnapshot.snapshot_date.between(price_since, today),
            PriceSnapshot.buy_box_price > 0,
        ))

    records = union_all(*queries).subquery()
    priority = case({"price_snapshot": 0, "competitor_history": 1}, value=records.c.source, else_=2)
    rows = await db.execute(select(records).order_by(records.c.observed.desc(), priority))
    for row in rows.all():
        for field in tuple(missing):
            if field == "price" and row.observed < price_since:
                continue
            value = _metric_value(field, getattr(row, field))
            if value is None:
                continue
            item[field] = value
            item["metric_sources"] = {**(item.get("metric_sources") or {}), field: row.source}
            item["metric_dates"] = {**(item.get("metric_dates") or {}), field: row.observed.isoformat()}
            missing.remove(field)
        if not missing:
            break
