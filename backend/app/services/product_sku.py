"""Read-only product identifiers for analytics. Never populate a listing from sales history."""
import asyncio
from datetime import datetime, timedelta, timezone
from time import monotonic

from sqlalchemy import Text, cast, func, literal, select, union
from sqlalchemy.dialects.postgresql import ARRAY

from app.config import settings
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.catalog_monitor import CatalogApiCapability
from app.models.catalog_monitor import ListingContentVersion as Listing
from app.models.inventory import InventoryData
from app.models.order import Order, OrderItem
from app.models.product import Product
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData


def catalog_sku():
    listing = (
        select(Listing.content["sku"].astext)
        .where(Listing.account_id == Product.account_id, Listing.asin == Product.asin)
        .order_by(Listing.last_seen_at.desc(), Listing.first_seen_at.desc(), Listing.id.desc())
        .limit(1).correlate(Product).scalar_subquery()
    )
    return func.coalesce(func.nullif(func.trim(Product.sku), ""), func.nullif(func.trim(listing), ""))


def historical_skus(account_ids, *, extra_observations=None):
    """Keep only one-to-one mappings in the full history of the selected account.

    Older Vendor PO imports stored vendorProductIdentifier here. It can identify
    the item in reports, but does not establish a current SKU for listing writes.
    """
    def observations(account, model, sku):
        return select(account, model.asin, func.trim(sku).label("sku")).where(
            account.in_(account_ids), model.asin.is_not(None), model.asin != "",
            ~model.asin.startswith("__", autoescape=True),
            sku.is_not(None), func.trim(sku) != "",
        )

    # Deduplicate across sources before counting associations. A Seller order
    # line may be the only place Amazon supplies a SKU for a sold ASIN.
    sources = [
        observations(SalesData.account_id, SalesData, SalesData.sku),
        observations(InventoryData.account_id, InventoryData, InventoryData.sku),
        observations(ReturnData.account_id, ReturnData, ReturnData.sku),
        observations(Listing.account_id, Listing, Listing.content["sku"].astext),
        observations(Order.account_id, OrderItem, OrderItem.sku)
        .join_from(Order, OrderItem, OrderItem.order_id == Order.id),
    ]
    if extra_observations is not None:
        sources.append(extra_observations)
    pairs = union(*sources).subquery()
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


async def vendor_po_scope(db, organization_id, account_id):
    """Require a uniquely assigned, previously probed selling party. No network calls."""
    from app.core.amazon.sp_api_client import resolve_marketplace
    from app.core.exceptions import AmazonAPIError

    if settings.DEV_FIXTURE_AMAZON_DIR:
        return None
    row = (await db.execute(
        select(AmazonAccount, CatalogApiCapability.vendor_code)
        .join(CatalogApiCapability, CatalogApiCapability.account_id == AmazonAccount.id)
        .where(AmazonAccount.id == account_id, AmazonAccount.organization_id == organization_id,
               AmazonAccount.account_type == AccountType.VENDOR, AmazonAccount.is_active,
               CatalogApiCapability.vendor_code.is_not(None))
    )).one_or_none()
    if not row:
        return None
    account, code = row
    if not account.sp_api_refresh_token_encrypted or not code.strip() or code != code.strip():
        return None
    try:
        market = resolve_marketplace(account.marketplace_country)
    except AmazonAPIError:
        return None
    if market.marketplace_id != account.marketplace_id:
        return None
    other = await db.scalar(
        select(CatalogApiCapability.id)
        .join(AmazonAccount, AmazonAccount.id == CatalogApiCapability.account_id)
        .where(AmazonAccount.organization_id == organization_id, AmazonAccount.id != account_id,
               func.upper(func.trim(CatalogApiCapability.vendor_code)) == code.upper()).limit(1)
    )
    return None if other else (account, market, code)


async def vendor_po_identifiers(db, organization, scope):
    """Read only identifiers. Raw orders and inferred values are never persisted."""
    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient

    account, market, code = scope
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=59)
    deadline = monotonic() + 12
    client = SPAPIClient(resolve_credentials(account, organization), market, account_type="vendor")
    orders = await asyncio.wait_for(
        asyncio.to_thread(client.get_vendor_purchase_orders, start, end, deadline=deadline),
        deadline - monotonic(),
    )
    pairs = set()
    for order in orders:
        details = order.get("orderDetails") or {}
        if (details.get("sellingParty") or {}).get("partyId") != code:
            continue
        for item in details.get("items") or []:
            asin, sku = item.get("amazonProductIdentifier"), item.get("vendorProductIdentifier")
            if isinstance(asin, str) and asin.strip() and isinstance(sku, str) and sku.strip():
                pairs.add((asin.strip().upper(), sku.strip()))
    result = {"start_date": start, "end_date": end, "identifiers": {}}
    if not pairs:
        return result
    # Include even out-of-catalog ASINs in the uniqueness test. A shared
    # identifier does not become safe just because one product is missing.
    asins, identifiers = zip(*pairs)
    po = func.unnest(cast(asins, ARRAY(Text)), cast(identifiers, ARRAY(Text))).table_valued(
        "asin", "sku"
    ).render_derived()
    history = historical_skus(
        [account.id], extra_observations=select(literal(account.id), po.c.asin, po.c.sku)
    )
    rows = (await db.execute(
        select(history.c.asin, history.c.sku).join(
            Product, (Product.account_id == history.c.account_id) & (Product.asin == history.c.asin)
        ).where(catalog_sku().is_(None))
    )).all()
    result["identifiers"] = {asin: sku for asin, sku in rows if (asin, sku) in pairs}
    return result
