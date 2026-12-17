"""Use the published catalog SKU, or the latest monitored listing for the same account."""
from sqlalchemy import func, select

from app.models.catalog_monitor import ListingContentVersion as Listing
from app.models.product import Product


def catalog_sku():
    listing = (
        select(Listing.content["sku"].astext)
        .where(Listing.account_id == Product.account_id, Listing.asin == Product.asin)
        .order_by(Listing.last_seen_at.desc(), Listing.first_seen_at.desc(), Listing.id.desc())
        .limit(1).correlate(Product).scalar_subquery()
    )
    return func.coalesce(func.nullif(func.trim(Product.sku), ""), func.nullif(func.trim(listing), ""))
