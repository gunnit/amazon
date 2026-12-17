"""Read-only product identifiers for analytics. Never populate a listing from sales history."""
from sqlalchemy import func, select

from app.models.catalog_monitor import ListingContentVersion as Listing
from app.models.product import Product
from app.models.sales_data import SalesData


def catalog_sku():
    listing = (
        select(Listing.content["sku"].astext)
        .where(Listing.account_id == Product.account_id, Listing.asin == Product.asin)
        .order_by(Listing.last_seen_at.desc(), Listing.first_seen_at.desc(), Listing.id.desc())
        .limit(1).correlate(Product).scalar_subquery()
    )
    return func.coalesce(func.nullif(func.trim(Product.sku), ""), func.nullif(func.trim(listing), ""))


def historical_skus(account_ids):
    """Keep only one-to-one mappings in the full history of the selected account.

    Older Vendor PO imports stored vendorProductIdentifier here. It can identify
    the item in reports, but does not establish a current SKU for listing writes.
    """
    sku = func.trim(SalesData.sku)
    pairs = select(SalesData.account_id, SalesData.asin, sku.label("sku")).where(
        SalesData.account_id.in_(account_ids), SalesData.sku.is_not(None), sku != "",
        ~SalesData.asin.startswith("__", autoescape=True),
    ).distinct().subquery()
    # Check uniqueness before filtering placeholders. A contradictory second
    # value must not make the remaining value look trustworthy.
    counts = select(
        pairs,
        func.count().over(partition_by=(pairs.c.account_id, pairs.c.asin)).label("sku_count"),
        func.count().over(partition_by=(pairs.c.account_id, func.upper(pairs.c.sku))).label("asin_count"),
    ).subquery()
    key = func.upper(counts.c.sku)
    other = Product.__table__.alias("other_sku")
    conflict = select(1).select_from(other).where(
        other.c.account_id == counts.c.account_id, other.c.asin != counts.c.asin,
        func.upper(func.trim(other.c.sku)) == key,
    ).exists()
    return select(counts.c.account_id, counts.c.asin, counts.c.sku).where(
        counts.c.sku_count == 1, counts.c.asin_count == 1, ~conflict,
        key != func.upper(counts.c.asin),
        ~key.regexp_match(
            r"^(__.*|[^[:alnum:]]+|0+|N[ ./_-]?[AD]|NONE|NULL|UNKNOWN|MISSING|SKU|ASIN|"
            r"UNDEFINED|NOT AVAILABLE|NON DISPONIBILE|SCONOSCIUTO|PLACEHOLDER|"
            r"(SKU|ASIN)?[ :_-]*B[0-9A-Z]{9})$|^[=+@-]|[[:cntrl:]]"
        ),
    ).subquery()
