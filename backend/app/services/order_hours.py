"""Read the fully paginated Seller import. Vendor purchase orders are a separate series."""
import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.models.amazon_account import AccountType
from app.models.order import Order
from app.schemas.analytics import HourlyOrdersData
from app.services.history_evidence import HistoryEvidence, covers, utc

_ZONES = {"IT": "Europe/Rome", "ES": "Europe/Madrid", "FR": "Europe/Paris", "DE": "Europe/Berlin",
          "NL": "Europe/Amsterdam", "GB": "Europe/London", "UK": "Europe/London", "BE": "Europe/Brussels",
          "US": "America/Los_Angeles", "PL": "Europe/Warsaw", "SE": "Europe/Stockholm", "JP": "Asia/Tokyo"}


def vendor_hour_counts(orders, tz, start, end, *, seen=None):
    counts = [0] * 24
    if seen is None:
        seen = set()
    for order in orders:
        details = order.get("orderDetails") or {}
        key = ((details.get("sellingParty") or {}).get("partyId"), order["purchaseOrderNumber"])
        if key in seen:
            continue
        stamp = details.get("purchaseOrderDate") or order.get("purchaseOrderDate")
        value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        local = value.astimezone(tz)
        if start <= local.date() <= end:
            seen.add(key)
            counts[local.hour] += 1
    return counts


async def vendor_hours(accounts, organization, start, end):
    from app.config import settings
    from app.core.amazon.credentials import resolve_credentials
    from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace
    if not accounts or settings.DEV_FIXTURE_AMAZON_DIR or not organization:
        return None
    counts = [0] * 24
    deadline = monotonic() + 12
    # Vendor Orders is scoped to the grant's vendor group. Separate account
    # connections can expose the same PO, including across marketplaces.
    seen = set()
    # Never substitute POs for sell-through or an inaccessible marketplace for a zero.
    for a in accounts:
        if not a.sp_api_refresh_token_encrypted:
            return None
        try:
            market = resolve_marketplace(a.marketplace_country)
            if market.marketplace_id != a.marketplace_id:
                return None
            client = SPAPIClient(resolve_credentials(a, organization), market, account_type="vendor")
            tz = ZoneInfo(_ZONES.get(a.marketplace_country.upper(), "UTC"))
            lower = utc(datetime.combine(start, time.min, tz)).date()
            upper = utc(datetime.combine(end, time.max, tz)).date()
            orders = await asyncio.wait_for(
                asyncio.to_thread(client.get_vendor_purchase_orders, lower, upper, deadline=deadline),
                deadline - monotonic(),
            )
            series = vendor_hour_counts(orders, tz, start, end, seen=seen)
            counts = [x + y for x, y in zip(counts, series)]
        except Exception as exc:
            logging.getLogger(__name__).warning("Vendor PO hours unavailable for %s (%s)", a.id, type(exc).__name__)
            return None
    return counts


async def order_hours(db, accounts, start, end, organization=None):
    counts = [0] * 24
    sellers = [a for a in accounts if a.account_type == AccountType.SELLER]
    complete = bool(sellers)
    zones = set()
    for account in sellers:
        zone = _ZONES.get(account.marketplace_country.upper(), "UTC")
        zones.add(zone)
        tz = ZoneInfo(zone)
        lower = utc(datetime.combine(start, time.min, tz))
        upper = utc(datetime.combine(end + timedelta(days=1), time.min, tz))
        hour = func.date_trunc("hour", Order.purchase_date)
        for h, n in (await db.execute(select(hour, func.count()).where(
            Order.account_id == account.id, Order.purchase_date >= lower, Order.purchase_date < upper,
            func.lower(Order.order_status).notin_(["canceled", "cancelled"])
        ).group_by(hour))).all():
            counts[h.astimezone(tz).hour] += n
        windows = (await db.execute(select(HistoryEvidence.start_at, HistoryEvidence.end_at).where(
            HistoryEvidence.account_id == account.id, HistoryEvidence.source == "orders",
            HistoryEvidence.start_at < upper, HistoryEvidence.end_at > lower
        ))).all()
        complete &= covers(windows, lower, upper)
    seller_available = complete or any(counts)
    vendors = [a for a in accounts if a.account_type == AccountType.VENDOR]
    try:
        # Bound the entire live Vendor lookup, including multi-market scopes.
        purchase_orders = await asyncio.wait_for(vendor_hours(vendors, organization, start, end), 12)
    except asyncio.TimeoutError:
        purchase_orders = None
    if purchase_orders is not None:
        zones.update(_ZONES.get(a.marketplace_country.upper(), "UTC") for a in vendors)
    if not seller_available and purchase_orders is None:
        state = "none"
    elif (sellers and not complete) or (vendors and purchase_orders is None):
        state = "partial"
    else:
        state = "full"
    label = next(iter(zones)) if len(zones) == 1 else "marketplace"
    return [HourlyOrdersData(hour=h, orders=n if seller_available else None, coverage=state, timezone=label,
                             vendor_purchase_orders=purchase_orders[h] if purchase_orders is not None else None)
            for h, n in enumerate(counts)]
