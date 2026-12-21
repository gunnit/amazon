"""Read-only product identifiers for analytics. Never populate a listing from sales history."""
import asyncio
import re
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
    return _unambiguous_skus(union(*sources).subquery())


def _unambiguous_skus(pairs):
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


async def _assigned_elsewhere(db, account, code):
    return await db.scalar(
        select(CatalogApiCapability.id)
        .join(AmazonAccount, AmazonAccount.id == CatalogApiCapability.account_id)
        .where(AmazonAccount.organization_id == account.organization_id, AmazonAccount.id != account.id,
               func.upper(func.trim(CatalogApiCapability.vendor_code)) == code.upper()).limit(1)
    )


async def vendor_identifier_scope(db, organization_id, account_id, *, allow_discovery=False):
    """Validate the local account and marketplace without contacting Amazon."""
    from app.core.amazon.sp_api_client import resolve_marketplace
    from app.core.exceptions import AmazonAPIError

    if settings.DEV_FIXTURE_AMAZON_DIR:
        return None
    row = (await db.execute(
        select(AmazonAccount, CatalogApiCapability.vendor_code)
        .outerjoin(CatalogApiCapability, CatalogApiCapability.account_id == AmazonAccount.id)
        .where(AmazonAccount.id == account_id, AmazonAccount.organization_id == organization_id,
               AmazonAccount.account_type == AccountType.VENDOR, AmazonAccount.is_active)
    )).one_or_none()
    if not row:
        return None
    account, code = row
    if not account.sp_api_refresh_token_encrypted:
        return None
    try:
        market = resolve_marketplace(account.marketplace_country)
    except AmazonAPIError:
        return None
    if market.marketplace_id != account.marketplace_id:
        return None
    if code is None:
        if not allow_discovery:
            return None
        history = historical_skus([account.id])
        if len((await db.execute(select(history.c.asin).limit(2))).all()) < 2:
            return None
    elif not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", code) or await _assigned_elsewhere(db, account, code):
        return None
    return account, market, code


def _po_pairs(orders, code):
    pairs = set()
    for order in orders:
        details = order.get("orderDetails") or {}
        if (details.get("sellingParty") or {}).get("partyId") != code:
            continue
        for item in details.get("items") or []:
            asin, sku = item.get("amazonProductIdentifier"), item.get("vendorProductIdentifier")
            if isinstance(asin, str) and asin.strip() and isinstance(sku, str) and sku.strip():
                pairs.add((asin.strip().upper(), sku.strip()))
    return pairs


def _remote_observations(account_id, pairs):
    asins, identifiers = zip(*pairs)
    values = func.unnest(cast(asins, ARRAY(Text)), cast(identifiers, ARRAY(Text))).table_valued(
        "asin", "sku"
    ).render_derived()
    # asyncpg returns its own UUID subclass. Without an explicit bind type a
    # standalone observation can become text before it joins the UUID column.
    owner = literal(account_id, type_=AmazonAccount.id.type).label("account_id")
    return select(owner, values.c.asin, values.c.sku)


async def _corroborated_party(db, account, orders):
    """A missing vendor code can be inferred for this read only, never for writes."""
    parties = {((order.get("orderDetails") or {}).get("sellingParty") or {}).get("partyId")
               for order in orders}
    if len(parties) != 1:
        return None
    code = parties.pop()
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", code):
        return None
    if await _assigned_elsewhere(db, account, code):
        return None
    pairs = _po_pairs(orders, code)
    if len(pairs) < 2:
        return None
    # Both sources must be independently unambiguous. An order carrying
    # several ASINs still needs two distinct, exact local identifier matches.
    history = historical_skus([account.id])
    observations = _remote_observations(account.id, pairs).subquery()
    recent = _unambiguous_skus(observations)
    matches = (await db.execute(
        select(history.c.asin).join(
            recent, (history.c.asin == recent.c.asin) & (history.c.sku == recent.c.sku)
        ).limit(2)
    )).all()
    return code if len(matches) == 2 else None


async def vendor_listing_identifiers(db, organization, account_id, asins):
    """Return only current marketplace SKUs, keeping historical PO codes separate."""
    deadline = monotonic() + 16
    scope = await vendor_identifier_scope(db, organization.id, account_id, allow_discovery=True)
    if scope is None:
        return None
    account = scope[0]
    selected = (await db.scalars(
        select(Product.asin).where(Product.account_id == account.id, Product.asin.in_(asins),
                                   catalog_sku().is_(None)).order_by(Product.asin)
    )).all()
    if not selected:
        return {}
    items = await read_vendor_listings(db, organization, scope, selected, deadline)
    if items is None:
        return None
    return await scoped_listing_skus(db, account, selected, items)


async def read_vendor_listings(db, organization, scope, selected, deadline):
    """Read Listings for this account only. An inferred party never leaves this helper."""
    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient

    account, market, code = scope
    client = SPAPIClient(resolve_credentials(account, organization), market, account_type="vendor")
    if code is None:
        end = datetime.now(timezone.utc).date()
        orders = await asyncio.to_thread(
            client.get_vendor_purchase_orders, end - timedelta(days=59), end,
            deadline=deadline, max_pages=24,
        )
        code = await _corroborated_party(db, account, orders)
        if code is None:
            return None
    return await asyncio.to_thread(
        client.search_listings_by_asins, code, selected, deadline=deadline, max_pages=20,
    )


async def scoped_listing_skus(db, account, selected, items):
    """Reject ambiguous mappings across the live response and stored catalogue."""
    pairs = set()
    for item in items:
        sku = item.get("sku")
        if not isinstance(sku, str) or not sku.strip():
            continue
        for summary in item.get("summaries") or []:
            asin = summary.get("asin")
            if (summary.get("marketplaceId") == account.marketplace_id
                    and isinstance(asin, str) and asin.strip()):
                pairs.add((asin.strip().upper(), sku.strip()))
    if not pairs:
        return {}
    # Check collisions across all returned ASINs before restricting the result.
    # Historical order identifiers have a separate namespace from listing SKUs.
    listings = _remote_observations(account.id, pairs)
    existing = select(Product.account_id, Product.asin, catalog_sku().label("sku")).where(
        Product.account_id == account.id, catalog_sku().is_not(None)
    )
    safe = _unambiguous_skus(union(listings, existing).subquery())
    rows = (await db.execute(select(safe.c.asin, safe.c.sku).where(safe.c.asin.in_(selected)))).all()
    return {asin: sku for asin, sku in rows if (asin, sku) in pairs}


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
    pairs = _po_pairs(orders, code)
    result = {"start_date": start, "end_date": end, "identifiers": {}}
    if not pairs:
        return result
    # Include even out-of-catalog ASINs in the uniqueness test. A shared
    # identifier does not become safe just because one product is missing.
    history = historical_skus([account.id], extra_observations=_remote_observations(account.id, pairs))
    rows = (await db.execute(
        select(history.c.asin, history.c.sku).join(
            Product, (Product.account_id == history.c.account_id) & (Product.asin == history.c.asin)
        ).where(catalog_sku().is_(None))
    )).all()
    result["identifiers"] = {asin: sku for asin, sku in rows if (asin, sku) in pairs}
    return result
