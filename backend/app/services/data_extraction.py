"""Data extraction service for Amazon data."""
from __future__ import annotations
from datetime import datetime, date, timedelta, timezone
from typing import Optional, List, Dict, Any
from uuid import UUID
from decimal import Decimal, InvalidOperation
import asyncio
import logging
import re
import time

import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, delete, func, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.models.amazon_account import AmazonAccount, SyncStatus
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingMetricsByAsin
from app.models.order import Order, OrderItem
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData
from app.models.inventory import InventoryData
from app.models.product import BSRHistory, Product
from app.core.amazon.catalog_metrics import catalog_fields, catalog_reference_price, marketplace_block
from app.core.exceptions import AmazonAPIError

logger = logging.getLogger(__name__)

# Sentinel ASIN used for daily aggregate records (from salesAndTrafficByDate).
# These rows carry accurate per-day totals and are used for dashboard KPIs,
# trends, and comparison queries.  Real per-ASIN rows use actual ASINs.
DAILY_TOTAL_ASIN = "__DAILY_TOTAL__"

CATALOG_WARNING = "Catalog details unavailable for {} ASIN(s)."


def catalog_warning_code(message: str) -> str | None:
    """Recognize only this service's warning when another sync step recovers."""
    count = re.search(r"[1-9][0-9]*", message)
    if count and message == CATALOG_WARNING.format(count.group()):
        return "CATALOG_INCOMPLETE"
    return None


VENDOR_MARKETPLACE_MISMATCH = "VENDOR_MARKETPLACE_MISMATCH"
VENDOR_PENDING_MESSAGE = "Amazon accepted Vendor Retail sales reports for automatic recovery after processing."
VENDOR_INVENTORY_PENDING_MESSAGE = "Amazon has not yet published the requested weekly inventory report."
VENDOR_INVENTORY_DELAY = "report data for the requested date range is not yet available"

# Vendor sales data settles with a few days of lag; the current (incomplete)
# reporting period is never requested.
VENDOR_REPORT_LAG_DAYS = 4


def _requires_sourcing_view(error: AmazonAPIError) -> bool:
    detail = "distributorView parameter contains an invalid value. Valid values are SOURCING"
    return getattr(error, "error_code", None) == "REPORT_FATAL" and str(error).rstrip(". ").endswith(detail)


def vendor_inventory_week(today: date) -> tuple[date, date]:
    """Last complete Sunday→Saturday week; GET_VENDOR_INVENTORY_REPORT with
    reportPeriod=WEEK rejects any other window as a prohibited date range."""
    days_back = (today.weekday() - 5) % 7 or 7
    end = today - timedelta(days=days_back)
    return end - timedelta(days=6), end


def vendor_inventory_quantities(row: dict) -> dict[str, int | None]:
    """Translate a Vendor snapshot, retaining Amazon's unreported quantities."""
    sellable = row.get("sellableOnHandInventoryUnits")
    unsellable = row.get("unsellableOnHandInventoryUnits")
    open_po = row.get("openPurchaseOrderUnits")
    for value in (sellable, unsellable, open_po):
        if value is not None and (type(value) is not int or value < 0):
            raise AmazonAPIError("Invalid Vendor inventory quantity", error_code="REPORT_DOCUMENT_INVALID")
    return {
        "afn_fulfillable_quantity": sellable,
        "afn_inbound_working_quantity": open_po,
        "afn_inbound_shipped_quantity": None,
        "afn_reserved_quantity": unsellable,
        "afn_total_quantity": sellable + unsellable if sellable is not None and unsellable is not None else None,
        "mfn_fulfillable_quantity": None,
    }


# Pause between windows during a historical backfill to avoid throttling the
# vendor sales report API with rapid back-to-back requests.
VENDOR_BACKFILL_WINDOW_PAUSE_SECONDS = 3.0
# GET_VENDOR_SALES_REPORT with reportPeriod=DAY accepts at most 15 days per
# request (Amazon FATALs on longer windows).
VENDOR_DAY_WINDOW_MAX_DAYS = 15
# Rolling window for the routine vendor sales sync. Daily vendor data settles
# within ~VENDOR_REPORT_LAG_DAYS, so re-pulling the last 35 days every sync
# absorbs restatements while keeping the report volume comparable to the old
# monthly scheme (3 windows x 2 distributor views).
VENDOR_SYNC_DEFAULT_DAYS = 35
# A throttled-out window during a vendor backfill gets one full quota-window
# cooldown before being retried, mirroring the seller backfill behaviour.
VENDOR_BACKFILL_THROTTLE_COOLDOWN_SECONDS = 65.0
VENDOR_BACKFILL_MAX_WINDOW_ATTEMPTS = 2

# Same idea for the seller Sales & Traffic backfill.
SELLER_BACKFILL_WINDOW_PAUSE_SECONDS = 2.0
# createReport defaults to roughly one request per minute. The SP-API client's
# short exponential retries handle brief contention, while a historical
# backfill needs a full quota-window cooldown before it gives up on the month.
SELLER_BACKFILL_THROTTLE_COOLDOWN_SECONDS = 65.0
SELLER_BACKFILL_MAX_WINDOW_ATTEMPTS = 3

# Keep the rolling refresh for late conversions independent of history windows.
ADS_REPORT_MAX_WINDOW_DAYS = 31
# History validates campaign/day uniqueness before writing. Keep multi-row
# statements bounded well below asyncpg's parameter limit.
ADS_HISTORY_WRITE_ROWS = 250
ADS_REPORTS_BY_PRODUCT = {
    "sp": ["sp_campaigns", "sp_advertised_product", "sp_keyword_targeting"],
    "sb": ["sb_campaigns", "sb_keyword_targeting"],
    "sd": ["sd_campaigns", "sd_advertised_product"],
}
ADS_CAMPAIGN_TYPES = {"sp": "sponsoredProducts", "sb": "sponsoredBrands", "sd": "sponsoredDisplay"}


def _ads_metric_updates(stmt, model, values):
    """A missing conversion window cannot restate an earlier Amazon measurement."""
    updates = {}
    for name in values:
        if name in {"campaign_id", "date", "asin", "keyword", "match_type"}:
            continue
        incoming = stmt.excluded[name]
        updates[name] = (func.coalesce(incoming, getattr(model, name))
                         if name.startswith("attributed_") else incoming)
    return updates


def _vendor_sp(report_type, account):
    return report_type.startswith("sp_") and getattr(account, "account_type", None) == "vendor"


def _day_windows(
    start_date: date, end_date: date, max_days: int = VENDOR_DAY_WINDOW_MAX_DAYS
) -> List[tuple]:
    """Return [(window_start, window_end), ...] covering [start_date, end_date]
    in chunks of at most ``max_days`` days.

    GET_VENDOR_SALES_REPORT with reportPeriod=DAY caps each request at 15 days,
    so long ranges are walked in 15-day steps. Windows need no calendar
    alignment."""
    windows: List[tuple] = []
    cursor = start_date
    while cursor <= end_date:
        window_end = min(cursor + timedelta(days=max_days - 1), end_date)
        windows.append((cursor, window_end))
        cursor = window_end + timedelta(days=1)
    return windows


def _month_windows(start_date: date, end_date: date) -> List[tuple]:
    """Return [(window_start, window_end), ...] covering [start_date, end_date]
    in calendar-month chunks, INCLUDING the trailing partial month up to
    end_date.

    Unlike the vendor day windows (capped at 15 days per report), seller
    Sales & Traffic data is available daily up to ~today, so the current
    incomplete month must be backfilled too. Chunking monthly keeps each request
    inside SP-API's recommended range and keeps the per-ASIN section — which the
    report aggregates over the whole request window — to a meaningful one-month
    snapshot, while daily totals come through for every day."""
    windows: List[tuple] = []
    cursor = start_date.replace(day=1)
    while cursor <= end_date:
        if cursor.month == 12:
            next_month = cursor.replace(year=cursor.year + 1, month=1)
        else:
            next_month = cursor.replace(month=cursor.month + 1)
        window_start = max(cursor, start_date)
        window_end = min(next_month - timedelta(days=1), end_date)
        windows.append((window_start, window_end))
        cursor = next_month
    return windows


def _valid_sales_asin(value):
    """Keep the daily total key reserved and reject unusable IDs before any writes."""
    return (
        isinstance(value, str) and 0 < len(value) <= 20 and value != DAILY_TOTAL_ASIN
        and "\x00" not in value and not any(ch.isspace() for ch in value)
    )


def _vendor_day_rows(aggregates, asin_rows, start, end, currency, *, shipped):
    """Accept only dated, single-currency ASIN detail that matches Amazon's day total."""
    money_fields = ("shippedRevenue", "shippedCogs") if shipped else ("orderedRevenue",)
    unit_field = "shippedUnits" if shipped else "orderedUnits"
    by_date = {}
    items = {}
    invalid = set()
    for rows, by_asin in ((aggregates, False), (asin_rows, True)):
        for row in rows:
            if not isinstance(row, dict):
                return [], []
            day = DataExtractionService._parse_report_date(row.get("startDate"))
            if not day:
                return [], []
            if not start <= day <= end:
                continue
            try:
                amounts = tuple(Decimal(str(row[field]["amount"])) for field in money_fields)
                units = row[unit_field]
                if (DataExtractionService._parse_report_date(row["endDate"]) != day
                        or any(row[field]["currencyCode"] != currency for field in money_fields)
                        or not all(amount.is_finite() for amount in amounts) or type(units) is not int):
                    raise ValueError
                metrics = (*amounts, units)
                if by_asin:
                    asin = row["asin"]
                    day_items = items.setdefault(day, {})
                    if not _valid_sales_asin(asin) or asin in day_items:
                        raise ValueError
                    day_items[asin] = (row, metrics)
                else:
                    if day in by_date:
                        raise ValueError
                    by_date[day] = (row, metrics)
            except (KeyError, ValueError, TypeError, InvalidOperation):
                invalid.add(day)

    accepted_aggregates = []
    accepted_items = []
    for day, (aggregate, totals) in by_date.items():
        if day in invalid:
            continue
        day_items = items.get(day, {})
        metrics = [values for _row, values in day_items.values()]
        if any(sum(row[i] for row in metrics) != total for i, total in enumerate(totals)):
            continue
        accepted_aggregates.append(aggregate)
        accepted_items.extend(row for row, _values in day_items.values())
    return accepted_aggregates, accepted_items


def _vendor_daily_report(report, start, end, currency, view):
    aggregates, items = _vendor_day_rows(
        report.get("salesAggregate") or [], report.get("salesByAsin") or [], start, end, currency,
        shipped=view == "SOURCING",
    )
    days = {date.fromisoformat(r["startDate"][:10]): {DAILY_TOTAL_ASIN: r} for r in aggregates}
    for item in items:
        days[date.fromisoformat(item["startDate"][:10])][item["asin"]] = item
    return days


def _vendor_return_evidence(rows):
    """Keep explicit ASIN counts and a consistent reported account total independently."""
    known = {
        asin: row["customerReturns"] for asin, row in rows.items()
        if asin != DAILY_TOTAL_ASIN and type(row.get("customerReturns")) is int and row["customerReturns"] >= 0
    }
    aggregate = rows.get(DAILY_TOTAL_ASIN, {}).get("customerReturns")
    known_total = sum(known.values())
    if type(aggregate) is not int or aggregate < known_total:
        return known, None
    complete_breakdown = bool(known) and len(known) == len(rows) - 1
    if complete_breakdown and aggregate != known_total:
        return known, None
    return known, aggregate


class DataExtractionService:
    """Service for extracting data from Amazon."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.catalog_details_missing = 0
        self._ads_deferred = set()
        self.seller_returns_partial = False
        # Each backfill reuses its extraction service across 15-day windows.
        self._sourcing_only_sales_accounts: set[UUID] = set()
        self.vendor_sales_marketplace_mismatch = False
        # Populated by the backfill methods: windows in the requested range that
        # had to be skipped (throttled past retries, failed report, no data).
        # The runner uses it to mark a backfill as partial instead of success.
        self.backfill_windows_skipped: int = 0
        # Reset per sync_vendor_sales_data call; counts months left untouched.
        self.vendor_sales_months_skipped: int = 0
        self.vendor_sales_windows_pending: int = 0

    async def _load_organization(self, account: AmazonAccount):
        """Load the organization for an account."""
        from app.models.user import Organization
        result = await self.db.execute(
            select(Organization).where(Organization.id == account.organization_id)
        )
        return result.scalar_one_or_none()

    def _create_sp_api_client(self, account: AmazonAccount, organization=None):
        """Create an SP-API client for the given account."""
        from app.core.amazon.credentials import resolve_credentials
        from app.core.amazon.sp_api_client import SPAPIClient, resolve_marketplace

        credentials = resolve_credentials(account, organization)
        marketplace = resolve_marketplace(account.marketplace_country)
        return SPAPIClient(credentials, marketplace, account_type=account.account_type.value)

    def _create_advertising_api_client(self, account: AmazonAccount, organization=None):
        """Create an Advertising API client for the given account."""
        from app.core.amazon.credentials import resolve_advertising_credentials
        from app.core.amazon.advertising_client import AdvertisingAPIClient

        credentials = resolve_advertising_credentials(account, organization)
        client = AdvertisingAPIClient(
            client_id=credentials["client_id"],
            client_secret=credentials["client_secret"],
            refresh_token=credentials["refresh_token"],
            marketplace_country=account.marketplace_country,
            base_url=credentials.get("base_url"),
        )
        client.configure_reporting(account.account_type)
        return client, credentials["profile_id"]

    async def _touch_sync(self, account: AmazonAccount) -> None:
        """Persist a heartbeat for long-running syncs."""
        account.last_sync_heartbeat_at = datetime.utcnow()
        await self.db.flush()

    @staticmethod
    def _normalize_utc_datetime(value: Optional[datetime]) -> Optional[datetime]:
        """Convert aware datetimes to naive UTC for safe comparisons."""
        if value is None:
            return None
        if value.tzinfo is None:
            return value
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    @staticmethod
    def _parse_sp_api_datetime(value: Any) -> Optional[datetime]:
        """Parse an SP-API timestamp."""
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_report_date(value: Any) -> Optional[date]:
        """Parse a report startDate/endDate string into a date, or None."""
        if not value:
            return None
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    @staticmethod
    def _parse_int(value: Any, default: int = 0) -> int:
        """Parse an integer-like value safely."""
        if value in (None, ""):
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _parse_decimal(value: Any) -> Optional[Decimal]:
        """Parse a decimal-like value safely."""
        if value in (None, ""):
            return None
        try:
            return Decimal(str(value))
        except Exception:
            return None

    @classmethod
    def _normalize_inventory_summary_item(cls, item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Map the Inventories API payload into the report row shape used by sync_inventory."""
        asin = (item.get("asin") or "").strip()
        if not asin:
            return None

        details = item.get("inventoryDetails") or {}
        reserved = details.get("reservedQuantity") or {}
        inbound_working = cls._parse_int(details.get("inboundWorkingQuantity"))
        inbound_shipped = cls._parse_int(details.get("inboundShippedQuantity"))
        inbound_receiving = cls._parse_int(details.get("inboundReceivingQuantity"))

        return {
            "asin": asin,
            "sku": item.get("sellerSku"),
            "fnsku": item.get("fnSku"),
            "fulfillment_channel": "AFN",
            "quantity": cls._parse_int(details.get("fulfillableQuantity")),
            "reserved_quantity": cls._parse_int(reserved.get("totalReservedQuantity")),
            "inbound_working_quantity": inbound_working + inbound_receiving,
            "inbound_shipped_quantity": inbound_shipped,
            "inbound_quantity": inbound_working + inbound_shipped + inbound_receiving,
        }

    @classmethod
    def _extract_money(cls, value: Any) -> tuple[Optional[Decimal], Optional[str]]:
        """Extract amount and currency from an SP-API money object."""
        if not isinstance(value, dict):
            return None, None

        amount = value.get("Amount")
        if amount is None:
            amount = value.get("amount")

        currency = value.get("CurrencyCode") or value.get("currencyCode")
        return cls._parse_decimal(amount), currency

    def _resolve_orders_sync_window(
        self,
        account: AmazonAccount,
        *,
        last_sync_started_at: Optional[datetime] = None,
        last_sync_succeeded_at: Optional[datetime] = None,
    ) -> tuple[datetime, datetime]:
        """Resolve the incremental sync window for Orders API calls."""
        created_before = datetime.utcnow() - timedelta(minutes=2)
        default_created_after = created_before - timedelta(days=7)
        previous_started_at = self._normalize_utc_datetime(
            last_sync_started_at if last_sync_started_at is not None else account.last_sync_started_at
        )
        previous_succeeded_at = self._normalize_utc_datetime(
            last_sync_succeeded_at
            if last_sync_succeeded_at is not None
            else (account.last_sync_succeeded_at or account.last_sync_at)
        )

        if previous_succeeded_at is None:
            return default_created_after, created_before

        if previous_started_at and previous_started_at <= previous_succeeded_at:
            created_after = previous_started_at
        else:
            # Orders sync runs before the full account sync completes, so using
            # the last successful completion timestamp directly can leave a gap.
            created_after = previous_succeeded_at - timedelta(minutes=30)

        return max(default_created_after, created_after), created_before

    async def _upsert_order_record(self, values: dict) -> int:
        """Insert or update an order row and return its primary key."""
        stmt = pg_insert(Order).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["amazon_order_id"],
            # The unique index is global. An overlapping authorization must
            # never move an existing order and its items to another account.
            where=(Order.account_id == stmt.excluded.account_id) & (
                Order.marketplace_id.is_(None) | (Order.marketplace_id == stmt.excluded.marketplace_id)
            ),
            set_={
                "purchase_date": stmt.excluded.purchase_date,
                "order_status": stmt.excluded.order_status,
                "fulfillment_channel": stmt.excluded.fulfillment_channel,
                "order_total": stmt.excluded.order_total,
                "currency": stmt.excluded.currency,
                "marketplace_id": stmt.excluded.marketplace_id,
                "number_of_items": stmt.excluded.number_of_items,
            },
        ).returning(Order.id)
        result = await self.db.execute(stmt)
        order_id = result.scalar_one_or_none()
        if order_id is None:
            raise AmazonAPIError("Seller order identity conflict", error_code="ORDER_SCOPE_MISMATCH")
        return order_id

    async def _replace_order_items(self, order_id: int, item_values: List[dict]) -> None:
        """Replace stored order items with the latest payload."""
        await self.db.execute(delete(OrderItem).where(OrderItem.order_id == order_id))
        if item_values:
            await self.db.execute(pg_insert(OrderItem).values(item_values))

    def _decimal(self, value: Any, default: str = "0") -> Decimal:
        """Normalize arbitrary numeric input to Decimal."""
        if value in (None, ""):
            return Decimal(default)
        return Decimal(str(value))

    def _int_value(self, value: Any, default: int = 0) -> int:
        """Normalize arbitrary numeric input to int."""
        if value in (None, ""):
            return default
        return int(self._decimal(value))

    def _metric_ratio(self, numerator: Decimal, denominator: Decimal) -> Decimal | None:
        """Keep the underlying measurements if a derived NUMERIC(8,4) does not fit."""
        if not denominator:
            return Decimal("0")
        try:
            ratio = (numerator / denominator).quantize(Decimal("0.0001"))
        except InvalidOperation:
            return None
        return ratio if ratio.is_finite() and abs(ratio) < 10000 else None

    def _normalize_campaign_id(self, payload: dict[str, Any]) -> str | None:
        """Extract the external campaign id from varying Ads API payloads."""
        campaign_id = payload.get("campaignId") or payload.get("campaign_id") or payload.get("id")
        if campaign_id in (None, ""):
            return None
        return str(campaign_id)

    async def _upsert_advertising_campaign(self, account: AmazonAccount, payload: dict[str, Any]) -> UUID | None:
        """Insert or update a campaign and return its internal id."""
        campaign_id = self._normalize_campaign_id(payload)
        if not campaign_id:
            return None

        # SP v3 nests the configured amount and period. SB v4 and SD put
        # them at the top level. Rule-adjusted effectiveBudget is separate.
        budget_type = payload.get("budgetType")
        budget = payload.get("dailyBudget")
        if budget in (None, ""):
            budget = payload.get("budget")
        if budget in (None, ""):
            budget = payload.get("budgetAmount")
        if isinstance(budget, dict):
            budget_type = budget.get("budgetType", budget_type)
            budget = budget.get("budget", budget.get("amount"))
        non_daily = str(budget_type or "").upper() not in ("", "DAILY")
        if non_daily:
            budget = None

        values = {
            "account_id": account.id,
            "campaign_id": campaign_id,
            "campaign_name": payload.get("campaignName") or payload.get("name"),
            "campaign_type": payload.get("campaignType") or payload.get("adProduct"),
            "state": (payload.get("state") or payload.get("campaignStatus") or payload.get("status") or "").lower() or None,
            "daily_budget": self._decimal(budget) if budget not in (None, "") else None,
            "targeting_type": payload.get("targetingType") or payload.get("targeting_type"),
        }

        # Breakdown reports can mention a campaign missing from the list feed
        # and omit its name/status. Preserve any metadata already on its row.
        supplied = {key for key, value in values.items() if value is not None}
        if non_daily:
            # Clear a previously imported lifetime amount on the next campaign sync.
            supplied.add("daily_budget")
        values["campaign_name"] = values["campaign_name"] or campaign_id
        values["campaign_type"] = values["campaign_type"] or "unknown"
        values["state"] = values["state"] or "unknown"
        stmt = pg_insert(AdvertisingCampaign).values(**values)
        updates = {key: stmt.excluded[key] for key in supplied - {"account_id", "campaign_id"}}
        stmt = stmt.on_conflict_do_update(
            constraint="uq_ad_campaign_account_campaign",
            set_=updates or {"campaign_name": AdvertisingCampaign.campaign_name},
        ).returning(AdvertisingCampaign.id)

        result = await self.db.execute(stmt)
        return result.scalar_one()

    async def _upsert_advertising_metrics(self, values: dict[str, Any] | list[dict[str, Any]]) -> None:
        """Insert or update campaign/day metrics."""
        stmt = pg_insert(AdvertisingMetrics).values(values)
        fields = values[0] if isinstance(values, list) else values
        stmt = stmt.on_conflict_do_update(
            index_elements=["campaign_id", "date"],
            set_=_ads_metric_updates(stmt, AdvertisingMetrics, fields),
        )
        await self.db.execute(stmt)

    async def _campaign_ids_by_external_id(self, account: AmazonAccount) -> dict[str, UUID]:
        """Load a map from external Ads campaign id to internal UUID."""
        rows = (
            await self.db.execute(
                select(AdvertisingCampaign.campaign_id, AdvertisingCampaign.id).where(
                    AdvertisingCampaign.account_id == account.id
                )
            )
        ).all()
        return {str(row.campaign_id): row.id for row in rows}

    async def _sync_advertising_campaigns(
        self,
        account: AmazonAccount,
        campaigns: list[dict[str, Any]],
    ) -> int:
        """Upsert campaigns returned by the Ads API."""
        count = 0
        for campaign in campaigns:
            campaign_id = await self._upsert_advertising_campaign(account, campaign)
            if campaign_id:
                count += 1
        return count

    async def sync_account(self, account_id: UUID) -> Dict[str, Any]:
        """Sync all data for an account."""
        from app.models.amazon_account import AccountType

        # Serialize account writers, but allow the independent Ads journal to
        # take FOR KEY SHARE for its account FK. FOR UPDATE blocks that insert
        # while this transaction is awaiting the journal's commit.
        result = await self.db.execute(
            select(AmazonAccount).where(AmazonAccount.id == account_id)
            .with_for_update(key_share=True).execution_options(populate_existing=True),
            # SQLAlchemy 2.0.25 shares a cache key for FOR UPDATE and FOR NO KEY UPDATE.
            execution_options={"compiled_cache": None},
        )
        account = result.scalar_one_or_none()

        if not account:
            raise ValueError(f"Account {account_id} not found")

        try:
            warning_messages: list[str] = []
            warning_codes: list[str] = []

            async def _run_optional_step(label: str, operation):
                """Run a best-effort sync step without aborting the full account sync."""
                try:
                    return await operation()
                except Exception as exc:
                    detail = getattr(exc, "message", str(exc))
                    warning_message = f"{label} sync warning for {account.account_name}: {detail}"
                    logger.warning(warning_message)
                    warning_messages.append(warning_message)
                    # error_code may be an int (e.g. HTTP 400 from the SP-API client);
                    # the column is VARCHAR, so coerce or asyncpg rejects the flush.
                    code = getattr(exc, "error_code", None)
                    warning_codes.append(str(code) if code is not None else type(exc).__name__)
                    account.last_sync_heartbeat_at = datetime.utcnow()
                    await self.db.flush()
                    return 0

            previous_sync_started_at = account.last_sync_started_at
            previous_sync_succeeded_at = account.last_sync_succeeded_at or account.last_sync_at
            started_at = datetime.utcnow()
            account.sync_status = SyncStatus.SYNCING
            account.last_sync_started_at = started_at
            account.last_sync_attempt_at = started_at
            account.last_sync_heartbeat_at = started_at
            account.sync_error_message = None
            account.sync_error_code = None
            account.sync_error_kind = None
            if account.account_type == AccountType.VENDOR:
                # Publish the claim before constructing the client and release the lock during Amazon I/O.
                await self.db.commit()
            else:
                await self.db.flush()

            # Load org for credential resolution
            organization = await self._load_organization(account)

            sales_count = 0
            inventory_count = 0
            orders_count = 0
            returns_count = 0
            advertising_count = 0
            products_count = 0

            sp_api_available = False
            try:
                # Validate SP-API auth before SP-backed sync steps.
                client = self._create_sp_api_client(account, organization)
                client.smoke_test()
                sp_api_available = True
                logger.info(f"SP-API auth validated for {account.account_name}")
                await self._touch_sync(account)
            except AmazonAPIError as exc:
                if exc.error_code != "MISSING_CREDENTIALS" or not account.advertising_refresh_token_encrypted:
                    raise
                warning_message = (
                    f"SP-API skipped for {account.account_name}: no SP-API refresh token configured"
                )
                logger.info(warning_message)
                warning_messages.append(warning_message)
                warning_codes.append(exc.error_code)

            if sp_api_available:
                # Sync different data types based on account type
                # Resolve the merchant token for seller accounts (needed for the
                # Listings write API). Best-effort: never abort the sync on failure.
                if account.account_type != AccountType.VENDOR and not account.seller_id:
                    try:
                        resolved = client.resolve_seller_id()
                        if resolved:
                            account.seller_id = resolved
                            await self.db.flush()
                            logger.info(
                                "Resolved seller_id for %s: %s",
                                account.account_name, resolved,
                            )
                        else:
                            logger.info(
                                "Could not resolve seller_id for %s from read APIs",
                                account.account_name,
                            )
                    except Exception as exc:  # best-effort
                        logger.warning(
                            "seller_id resolution errored for %s: %s",
                            account.account_name, exc,
                        )

                if account.account_type == AccountType.VENDOR:
                    sales_count = await self.sync_vendor_sales_data(account, organization)
                    if self.vendor_sales_marketplace_mismatch:
                        warning_messages.append("Amazon rejected the selected marketplace for this Vendor account.")
                        warning_codes.append(VENDOR_MARKETPLACE_MISMATCH)
                    elif self.vendor_sales_months_skipped and self.vendor_sales_months_skipped == self.vendor_sales_windows_pending:
                        warning_messages.append(VENDOR_PENDING_MESSAGE)
                        warning_codes.append("VENDOR_REPORT_PENDING")
                    elif self.vendor_sales_months_skipped:
                        warning_messages.append("Amazon did not supply all requested Vendor Retail sales dates.")
                        warning_codes.append("VENDOR_SALES_INCOMPLETE")
                    await self._touch_sync(account)
                    await self.db.commit()
                    if not self.vendor_sales_marketplace_mismatch:
                        inventory_count = await _run_optional_step(
                            "Inventory",
                            lambda: self.sync_vendor_inventory(account, organization),
                        )
                    await self._touch_sync(account)
                    await self.db.commit()
                    orders_count = 0
                    returns_count = 0
                    advertising_count = await _run_optional_step(
                        "Advertising",
                        lambda: self.sync_advertising(account, organization),
                    )
                    await self._touch_sync(account)
                    products_count = await _run_optional_step(
                        "Product",
                        lambda: self.sync_products(account, organization),
                    )
                else:
                    sales_count = await self.sync_sales_data(account, organization)
                    await self._touch_sync(account)
                    inventory_count = await _run_optional_step(
                        "Inventory",
                        lambda: self.sync_inventory(account, organization),
                    )
                    await self._touch_sync(account)
                    orders_count = await _run_optional_step(
                        "Orders",
                        lambda: self.sync_orders(
                            account,
                            organization,
                            last_sync_started_at=previous_sync_started_at,
                            last_sync_succeeded_at=previous_sync_succeeded_at,
                        ),
                    )
                    await self._touch_sync(account)
                    returns_count = await _run_optional_step(
                        "Returns",
                        lambda: self.sync_returns(account, organization),
                    )
                    if self.seller_returns_partial:
                        warning_messages.append("Seller returns incomplete. Amazon has not verified both channels.")
                        warning_codes.append("RETURNS_INCOMPLETE")
                    await self._touch_sync(account)
                    advertising_count = await _run_optional_step(
                        "Advertising",
                        lambda: self.sync_advertising(account, organization),
                    )
                    await self._touch_sync(account)
                    products_count = await _run_optional_step(
                        "Product",
                        lambda: self.sync_products(account, organization),
                    )
                if self.catalog_details_missing:
                    warning_messages.append(CATALOG_WARNING.format(self.catalog_details_missing))
                    warning_codes.append("CATALOG_INCOMPLETE")
            else:
                advertising_count = await _run_optional_step(
                    "Advertising",
                    lambda: self.sync_advertising(account, organization),
                )
                await self._touch_sync(account)

            completed_at = datetime.utcnow()
            account.sync_status = SyncStatus.SUCCESS
            account.last_sync_at = completed_at
            account.last_sync_succeeded_at = completed_at
            account.last_sync_heartbeat_at = completed_at
            account.sync_error_message = " | ".join(warning_messages) if warning_messages else None
            account.sync_error_code = warning_codes[0] if warning_codes else None
            account.sync_error_kind = "warning" if warning_messages else None
            await self.db.flush()
            if "VENDOR_INVENTORY_PENDING" in warning_codes:
                from app.services.vendor_inventory_receipts import reconcile_inventory_warning

                await reconcile_inventory_warning(self.db, account)
                warning_messages = account.sync_error_message.split(" | ") if account.sync_error_message else []
                await self.db.flush()
            if account.sync_error_code == "VENDOR_REPORT_PENDING":
                # Recovery can finish while the inventory / Ads steps are running.
                from app.services.vendor_sales_receipts import reconcile_pending_vendor_warning

                if await reconcile_pending_vendor_warning(self.db, account.id):
                    warning_messages = account.sync_error_message.split(" | ") if account.sync_error_message else []

            return {
                "status": "success",
                "sales_records": sales_count,
                "inventory_records": inventory_count,
                "order_records": orders_count,
                "return_records": returns_count,
                "products": products_count,
                "advertising_records": advertising_count,
                "warnings": warning_messages,
            }

        except Exception as e:
            logger.exception(f"Error syncing account {account_id}")
            account.last_sync_heartbeat_at = datetime.utcnow()
            await self.db.flush()
            raise

    # ---- Sales Data ----

    async def _upsert_sales_record(self, values: dict, *, seller_report_at: datetime | None = None) -> bool:
        """Insert or update a sales record using ON CONFLICT DO UPDATE."""
        stmt = pg_insert(SalesData).values(**values)
        columns = ("currency",)
        if values.get("shipped_revenue") is not None:
            columns += ("shipped_revenue", "shipped_units", "shipped_cogs")
        if "asin_report_at" in values:
            columns += ("asin_report_at",)
        # SOURCING provides no order or traffic metrics. Preserve previous
        # values on conflict; a new row's unknown ordered fields are NULL.
        if values.get("ordered_product_sales", 0) is not None:
            columns += (
                "sku", "units_ordered", "units_ordered_b2b", "ordered_product_sales",
                "ordered_product_sales_b2b", "total_order_items", "browser_sessions",
                "mobile_sessions", "page_views",
            )
        updates = {name: stmt.excluded[name] for name in columns if name in values}
        eligible = None
        if seller_report_at is not None:
            # Keep the original child report and its timestamp. A later total
            # invalidates daily and period detail until a fresh report arrives.
            changed = or_(*(
                getattr(SalesData, key).is_distinct_from(stmt.excluded[key])
                for key in ("units_ordered", "ordered_product_sales", "total_order_items", "currency")
            ))
            legacy_revision = (SalesData.asin_report_at <= SalesData.date) & SalesData.asin_revision_at.is_(None)
            updates["asin_revision_at"] = case(
                (changed | legacy_revision, seller_report_at), else_=SalesData.asin_revision_at,
            )
            # A slower overlapping request cannot replace a newer correction
            # or a day already reconciled by another worker.
            eligible = (
                or_(SalesData.asin_report_at.is_(None), SalesData.asin_report_at <= seller_report_at)
                & or_(SalesData.asin_revision_at.is_(None), SalesData.asin_revision_at <= seller_report_at)
            )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_sales_data_account_date_asin",
            set_=updates,
            where=eligible,
        )
        result = await self.db.execute(stmt)
        return result.rowcount != 0

    @staticmethod
    def _check_seller_day(report, day):
        """Only replace the day's ASINs when all rows reconcile with Amazon's own total."""
        try:
            aggregate, = report["by_date"]
            if aggregate["date"] != day.isoformat():
                raise ValueError
            summary = aggregate["salesByDate"]
            units = 0
            orders = 0
            revenue = Decimal(0)
            currency = summary["orderedProductSales"]["currencyCode"]
            if not currency or type(summary["unitsOrdered"]) is not int or type(summary["totalOrderItems"]) is not int:
                raise ValueError
            seen = set()
            for entry in report["by_asin"]:
                asin = entry["childAsin"]
                sales = entry["salesByAsin"]
                money = sales["orderedProductSales"]
                if (not _valid_sales_asin(asin) or asin in seen or
                        money["currencyCode"] != currency or type(sales["unitsOrdered"]) is not int or
                        type(sales["totalOrderItems"]) is not int):
                    raise ValueError
                seen.add(asin)
                units += sales["unitsOrdered"]
                orders += sales["totalOrderItems"]
                revenue += Decimal(str(money["amount"]))
            if (not revenue.is_finite() or units != summary["unitsOrdered"] or orders != summary["totalOrderItems"]
                    or revenue != Decimal(str(summary["orderedProductSales"]["amount"]))):
                raise ValueError
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise AmazonAPIError(f"Incomplete child-ASIN Sales and Traffic report for {day}",
                                 error_code="INCOMPLETE_SELLER_ASIN_REPORT") from exc

    async def _lock_seller_asin_sync(self, account_id):
        # Coordinate the separate workers which can replace these same daily rows.
        await self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
                              {"id": f"seller-asin:{account_id}"})

    async def store_seller_asin_period(self, account_id, start_date, end_date, captured_at, report) -> bool:
        from app.models.sales_data import SellerAsinPeriod

        # Amazon returns one CHILD row for the requested interval, independent
        # of its by-date publication lag. Store it without inventing sales dates.
        metrics = {}
        for row in report.get("by_asin", []):
            try:
                asin = row["childAsin"]
                sales = row["salesByAsin"]
                revenue = Decimal(str(sales["orderedProductSales"]["amount"]))
                units, orders = sales["unitsOrdered"], sales["totalOrderItems"]
                if (not _valid_sales_asin(asin) or asin in metrics or not revenue.is_finite()
                        or type(units) is not int or type(orders) is not int):
                    raise ValueError
                metrics[asin] = {"units": units, "revenue": str(revenue), "orders": orders,
                                 "currency": sales["orderedProductSales"].get("currencyCode")}
            except (TypeError, KeyError, ValueError, InvalidOperation):
                logger.warning("Incomplete seller ASIN period for %s %s..%s", account_id, start_date, end_date)
                return False
        # Compare completed periods with Amazon's own daily totals. The CHILD
        # section can arrive ahead of the last day(s), but partial data must
        # never understate the days Amazon has already published.
        try:
            days = report.get("by_date") or []
            span = (end_date - start_date).days + 1
            if span < 1 or not days or len(days) > span:
                return False
            seen = set()
            currencies = {row["currency"] for row in metrics.values()}
            units = orders = 0
            amount = Decimal(0)
            for entry in days:
                day = date.fromisoformat(entry["date"])
                if not start_date <= day <= end_date or day in seen:
                    return False
                seen.add(day)
                daily = entry["salesByDate"]
                money = daily["orderedProductSales"]
                currencies.add(money["currencyCode"])
                if type(daily["unitsOrdered"]) is not int or type(daily["totalOrderItems"]) is not int:
                    return False
                units += daily["unitsOrdered"]
                orders += daily["totalOrderItems"]
                amount += Decimal(str(money["amount"]))
            if (len(currencies) != 1 or not next(iter(currencies)) or not amount.is_finite()
                    or (not metrics and len(days) != span)):
                return False
            totals = (sum(r["units"] for r in metrics.values()),
                      sum(r["orders"] for r in metrics.values()),
                      sum(Decimal(r["revenue"]) for r in metrics.values()))
            if len(days) == span:
                if totals != (units, orders, amount):
                    return False
            elif any(total < published for total, published in zip(totals, (units, orders, amount))):
                return False
        except (TypeError, KeyError, ValueError, InvalidOperation):
            return False
        stmt = pg_insert(SellerAsinPeriod).values(account_id=account_id, start_date=start_date,
                    end_date=end_date, captured_at=captured_at, metrics=metrics)
        await self.db.execute(stmt.on_conflict_do_update(
            index_elements=["account_id", "start_date", "end_date"],
            set_={"metrics": stmt.excluded.metrics, "captured_at": stmt.excluded.captured_at},
            where=SellerAsinPeriod.captured_at <= stmt.excluded.captured_at,
        ))
        return True

    async def sync_sales_data(
        self,
        account: AmazonAccount,
        organization=None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> int:
        """Sync sales data from SP-API Reports API."""
        if not start_date:
            start_date = date.today() - timedelta(days=30)
        if not end_date:
            end_date = date.today()

        client = self._create_sp_api_client(account, organization)
        captured_at = datetime.now(timezone.utc)
        report = client.get_sales_report(start_date, end_date)

        count = 0
        single_day = start_date == end_date
        if single_day:
            self._check_seller_day(report, start_date)
        else:
            # Missing fields are not evidence of zero. Validate the entire
            # response before replacing a prior aggregate or period snapshot.
            days = set()
            try:
                for entry in report.get("by_date", []):
                    day = date.fromisoformat(entry["date"])
                    sales = entry["salesByDate"]
                    money = sales["orderedProductSales"]
                    if (not start_date <= day <= end_date or day in days or not money["currencyCode"]
                            or not Decimal(str(money["amount"])).is_finite()
                            or type(sales["unitsOrdered"]) is not int or type(sales["totalOrderItems"]) is not int):
                        raise ValueError
                    days.add(day)
            except (TypeError, KeyError, ValueError, InvalidOperation) as exc:
                raise AmazonAPIError("Incomplete Seller Sales and Traffic totals",
                                     error_code="INCOMPLETE_SELLER_TOTALS") from exc
        await self._lock_seller_asin_sync(account.id)
        if not single_day:
            await self.store_seller_asin_period(account.id, start_date, end_date, captured_at, report)

        # --- Daily aggregate rows (salesAndTrafficByDate) ---
        for entry in report.get("by_date", []):
            entry_date_str = entry.get("date")
            if not entry_date_str:
                continue
            entry_date = date.fromisoformat(entry_date_str)

            sales_by_date = entry.get("salesByDate", {})
            ordered_sales = sales_by_date.get("orderedProductSales", {})
            ordered_sales_b2b = sales_by_date.get("orderedProductSalesB2B", {})
            traffic_by_date = entry.get("trafficByDate", {})

            accepted = await self._upsert_sales_record({
                "account_id": account.id,
                "date": entry_date,
                "asin": DAILY_TOTAL_ASIN,
                "sku": None,
                "units_ordered": sales_by_date.get("unitsOrdered", 0),
                "units_ordered_b2b": sales_by_date.get("unitsOrderedB2B", 0),
                "ordered_product_sales": Decimal(str(ordered_sales.get("amount", 0))),
                "ordered_product_sales_b2b": Decimal(str(ordered_sales_b2b.get("amount", 0))),
                "total_order_items": sales_by_date.get("totalOrderItems", 0),
                "browser_sessions": traffic_by_date.get("browserSessions", 0),
                "mobile_sessions": traffic_by_date.get("mobileAppSessions", 0),
                "page_views": traffic_by_date.get("pageViews", 0),
                "currency": ordered_sales.get("currencyCode", "EUR"),
                **({"asin_report_at": captured_at} if single_day else {}),
            }, seller_report_at=captured_at)
            if not accepted:
                if single_day:
                    return 0
                continue
            if single_day:
                await self.db.execute(delete(SalesData).where(
                    SalesData.account_id == account.id, SalesData.date == start_date,
                    SalesData.asin != DAILY_TOTAL_ASIN,
                ))
            count += 1

        # --- Per-ASIN rows (salesAndTrafficByAsin) ---
        # This section carries no date: Amazon aggregates each ASIN over the
        # WHOLE requested window, so it can only be attributed to a date when the
        # window is a single day. Storing a 30-day window under end_date is what
        # made per-ASIN sums explode (~42x for a trailing-30-day nightly refresh).
        # Orders supply provisional detail until the daily report arrives.
        for entry in (report.get("by_asin", []) if single_day else []):
            asin = entry.get("childAsin") or entry.get("parentAsin")
            if not asin:
                continue

            sales_by_asin = entry.get("salesByAsin", {})
            ordered_sales = sales_by_asin.get("orderedProductSales", {})
            ordered_sales_b2b = sales_by_asin.get("orderedProductSalesB2B", {})
            traffic_by_asin = entry.get("trafficByAsin", {})

            await self._upsert_sales_record({
                "account_id": account.id,
                "date": end_date,
                "asin": asin,
                "sku": entry.get("sku"),
                "units_ordered": sales_by_asin.get("unitsOrdered", 0),
                "units_ordered_b2b": sales_by_asin.get("unitsOrderedB2B", 0),
                "ordered_product_sales": Decimal(str(ordered_sales.get("amount", 0))),
                "ordered_product_sales_b2b": Decimal(str(ordered_sales_b2b.get("amount", 0))),
                "total_order_items": sales_by_asin.get("totalOrderItems", 0),
                "browser_sessions": traffic_by_asin.get("browserSessions", 0),
                "mobile_sessions": traffic_by_asin.get("mobileAppSessions", 0),
                "page_views": traffic_by_asin.get("pageViews", 0),
                "currency": ordered_sales.get("currencyCode", "EUR"),
            })
            count += 1

        await self.db.flush()
        logger.info(
            f"Synced {count} sales records for {account.account_name} "
            f"({start_date} to {end_date})"
        )
        return count

    # ---- Vendor Sales Data ----

    async def _load_vendor_sales_document(self, client, account, start, end, view, *, wait, sourcing_only=False):
        from app.services.vendor_sales_receipts import VendorSalesReceipts

        return await VendorSalesReceipts(self).load(client, account, start, end, view, wait, sourcing_only)

    async def resume_vendor_sales_reports(self, account, organization=None, *, limit=20):
        from app.services.vendor_sales_receipts import VendorSalesReceipts, reconcile_pending_vendor_warning

        count = await VendorSalesReceipts(self).resume(account, organization, limit)
        await reconcile_pending_vendor_warning(self.db, account.id)
        return count

    async def sync_vendor_sales_data(
        self,
        account: AmazonAccount,
        organization=None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        *,
        wait_for_reports: bool | None = None,
        counted_rows: set[tuple[date, str]] | None = None,
    ) -> int:
        """Sync vendor sales from the SP-API Vendor Sales report.

        GET_VENDOR_SALES_REPORT is requested with reportPeriod=DAY (max 15 days
        per request), giving one row per ASIN per day plus a daily aggregate —
        the same granularity as seller accounts, so charts and forecasts see a
        uniform daily series. Vendor data settles with a few days of lag, so the
        trailing unsettled days are excluded. Missing reports leave gaps available
        for retry. Purchase orders measure wholesale procurement separately."""
        wait = (start_date is not None or end_date is not None) if wait_for_reports is None else wait_for_reports
        if not start_date:
            start_date = date.today() - timedelta(days=VENDOR_SYNC_DEFAULT_DAYS)
        if not end_date:
            end_date = date.today()

        # Vendor data settles with a few days of lag; never request up to today.
        end_date = min(end_date, date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS))

        client = self._create_sp_api_client(account, organization)

        self.vendor_sales_marketplace_mismatch = False
        self.vendor_sales_months_skipped = 0
        self.vendor_sales_windows_pending = 0

        count = 0
        for window_start, window_end in _day_windows(start_date, end_date):
            documents = {}
            sourcing_only = account.id in self._sourcing_only_sales_accounts
            if not sourcing_only:
                try:
                    documents["MANUFACTURING"] = await self._load_vendor_sales_document(
                        client, account, window_start, window_end, "MANUFACTURING", wait=wait)
                except AmazonAPIError as exc:
                    if _requires_sourcing_view(exc) or exc.error_code == "VENDOR_SOURCING_ONLY":
                        sourcing_only = True
                        self._sourcing_only_sales_accounts.add(account.id)
                    else:
                        logger.warning("Vendor sales report unavailable for %s %s..%s: %s",
                                       account.account_name, window_start, window_end, exc)
                        self.vendor_sales_months_skipped += 1
                        if exc.error_code == "VENDOR_REPORT_PENDING":
                            self.vendor_sales_windows_pending += 1
                        if (exc.error_code == "VENDOR_MARKETPLACE_MISMATCH" or
                                "requested marketplaceid did not match the marketplace associated with the selling partner account" in str(exc).casefold()):
                            self.vendor_sales_marketplace_mismatch = True
                            break
                        continue
            try:
                documents["SOURCING"] = await self._load_vendor_sales_document(
                    client, account, window_start, window_end, "SOURCING", wait=wait, sourcing_only=sourcing_only)
            except AmazonAPIError as exc:
                logger.warning("Vendor SOURCING report unavailable for %s %s..%s: %s",
                               account.account_name, window_start, window_end, exc)
                if exc.error_code == "VENDOR_REPORT_PENDING":
                    self.vendor_sales_windows_pending += 1
                elif exc.error_code == "VENDOR_MARKETPLACE_MISMATCH":
                    self.vendor_sales_marketplace_mismatch = True
            amount, complete = await self._store_vendor_sales_documents(
                account, window_start, window_end, documents, sourcing_only, counted_rows=counted_rows,
            )
            count += amount
            if not complete:
                self.vendor_sales_months_skipped += 1
            if self.vendor_sales_marketplace_mismatch:
                break
        return count

    async def _store_vendor_sales_documents(self, account, window_start, window_end, documents, sourcing_only,
                                            *, counted_rows=None):
        from app.models.vendor_sales_report import RETURN_EVIDENCE_STATUS, RETURN_REPLAY_STATUS
        from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
        from app.services.vendor_sales_receipts import VendorSalesReceipts

        market_currency = _CURRENCY_BY_MARKETPLACE.get(getattr(account, "marketplace_country", ""))
        queue = VendorSalesReceipts(self)
        by_view = {}
        accepted_dates = {}
        locked = {}
        protected_returns = {}
        protected_totals = {}
        return_days = {}
        applied_returns = {}
        applied_return_totals = {}
        return_view = "SOURCING" if sourcing_only else "MANUFACTURING"
        for view, (receipt, document, timestamp) in documents.items():
            spec = document.get("reportSpecification") or {}
            if "marketplaceIds" in spec and spec["marketplaceIds"] != [account.marketplace_id]:
                self.vendor_sales_marketplace_mismatch = True
                return 0, False
            opts = spec.get("reportOptions") or {}
            if not market_currency or opts.get("reportPeriod", "DAY") != "DAY" or opts.get("distributorView", view) != view:
                return 0, False
            days = _vendor_daily_report(document, window_start, window_end, market_currency, view)
            accepted_dates[view] = set(days)
            protected = set()
            if receipt is not None:
                current, protected, newer_returns, newer_totals = await queue.lock_snapshot(account, receipt, timestamp)
                if view == return_view:
                    protected_returns = newer_returns
                    protected_totals = newer_totals
                if current is None:
                    days = {}
                else:
                    locked[view] = current
            if view == return_view:
                # A newer sales day can omit its optional return fields.
                return_days = days
            by_view[view] = {day: rows for day, rows in days.items() if day.isoformat() not in protected}

        ordered, shipped = by_view.get("MANUFACTURING", {}), by_view.get("SOURCING", {})
        complete_dates = accepted_dates.get("SOURCING", set())
        if not sourcing_only:
            complete_dates = complete_dates & accepted_dates.get("MANUFACTURING", set())
        count = 0
        for day in sorted(ordered.keys() | shipped.keys()):
            day_orders, day_shipments = ordered.get(day, {}), shipped.get(day, {})
            # A missing ASIN means zero only in a reconciled view. Do not
            # change the other view's columns when its report was partial.
            reset = {}
            if day_orders:
                reset.update(units_ordered=0, ordered_product_sales=0, total_order_items=None)
            if day_shipments:
                reset.update(shipped_units=0, shipped_revenue=0, shipped_cogs=0)
            await self.db.execute(update(SalesData).where(
                SalesData.account_id == account.id, SalesData.date == day
            ).values(**reset))
            for asin in sorted(day_orders.keys() | day_shipments.keys()):
                order, shipment = day_orders.get(asin, {}), day_shipments.get(asin, {})
                await self._upsert_sales_record({
                    "account_id": account.id, "date": day, "asin": asin,
                    "units_ordered": order.get("orderedUnits", 0) if day_orders else None,
                    "ordered_product_sales": Decimal(str(order.get("orderedRevenue", {}).get("amount", 0))) if day_orders else None,
                    "units_ordered_b2b": None, "ordered_product_sales_b2b": None, "total_order_items": None,
                    "currency": market_currency,
                    "shipped_units": shipment.get("shippedUnits", 0) if day_shipments else None,
                    "shipped_revenue": Decimal(str(shipment.get("shippedRevenue", {}).get("amount", 0))) if day_shipments else None,
                    "shipped_cogs": Decimal(str(shipment.get("shippedCogs", {}).get("amount", 0))) if day_shipments else None,
                })
                # Missing views can arrive on a later attempt. Always apply
                # corrections, but count a date/ASIN only once per backfill.
                if counted_rows is None or (day, asin) not in counted_rows:
                    count += 1
                    if counted_rows is not None:
                        counted_rows.add((day, asin))
            if day_orders and not day_shipments:
                # A newly ordered ASIN absent from a previously stored
                # shipment day must not inflate that day's shipped totals.
                stored_shipped_day = select(SalesData.id).where(
                    SalesData.account_id == account.id, SalesData.date == day,
                    SalesData.asin == DAILY_TOTAL_ASIN, SalesData.shipped_revenue.is_not(None),
                ).correlate(None).exists()
                await self.db.execute(update(SalesData).where(
                    SalesData.account_id == account.id, SalesData.date == day,
                    SalesData.shipped_revenue.is_(None), stored_shipped_day,
                ).values(shipped_revenue=0, shipped_units=0, shipped_cogs=0))

        for day, returns_rows in return_days.items():
            known_returns, aggregate_returns = _vendor_return_evidence(returns_rows)
            date_key = day.isoformat()
            return_keys = set(known_returns) - protected_returns.get(date_key, set())
            if protected_totals.get(date_key) == 0:
                return_keys.clear()
            if aggregate_returns is not None and date_key not in protected_totals and not protected_returns.get(date_key):
                applied_return_totals[date_key] = aggregate_returns
            if return_keys:
                applied_returns[day.isoformat()] = sorted(return_keys)
                await self.db.execute(delete(ReturnData).where(
                    ReturnData.account_id == account.id, ReturnData.return_date == day, ReturnData.asin.in_(return_keys),
                    ReturnData.distributor_view == return_view,
                ))
            for asin in sorted(return_keys):
                if known_returns[asin] > 0:
                    await self._upsert_return_record({
                        "account_id": account.id, "amazon_order_id": None, "asin": asin,
                        "sku": None, "return_date": day, "quantity": known_returns[asin], "distributor_view": return_view,
                        "reason": None, "disposition": None, "detailed_disposition": None,
                    })

        expected = (window_end - window_start).days + 1
        for view, receipt in locked.items():
            if receipt.status == RETURN_REPLAY_STATUS and not accepted_dates[view]:
                receipt.status = RETURN_EVIDENCE_STATUS
                receipt.last_error_code = "VENDOR_SALES_INCOMPLETE"
                continue
            receipt.applied_dates = sorted(day.isoformat() for day in by_view[view])
            if view == return_view:
                receipt.applied_returns = applied_returns
                receipt.applied_return_totals = applied_return_totals
                receipt.sourcing_only = sourcing_only
            receipt.status = "completed" if accepted_dates[view] else "failed"
            receipt.last_error_code = None if len(accepted_dates[view]) == expected else "VENDOR_SALES_INCOMPLETE"
        await self.db.flush()
        if any(source[0] is not None for source in documents.values()):
            await self.db.commit()
        return count, len(complete_dates) == expected

    async def backfill_vendor_sales_data(
        self,
        account: AmazonAccount,
        organization=None,
        *,
        start_date: date,
        end_date: date,
    ) -> int:
        """Backfill historical vendor sales over an explicit date range.

        Reuses sync_vendor_sales_data one 15-day window at a time (the DAY
        report's maximum) so a long history can be rebuilt as daily rows without
        holding a single large transaction. Each window reuses the same upsert
        and DAILY_TOTAL sentinel logic, so the operation is idempotent:
        re-running clears and repopulates each window's rows rather than
        double-counting. A window that still fails after a throttle cooldown is
        skipped so one bad window does not abort the whole backfill."""
        # Clamp to settled data before windowing so the trailing window never
        # covers only unsettled days.
        self.backfill_windows_skipped = 0
        end_date = min(end_date, date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS))
        if start_date > end_date:
            return 0
        # Keep recent dates useful even if a long account import is interrupted.
        windows = list(reversed(_day_windows(start_date, end_date)))
        total = 0
        for index, (window_start, window_end) in enumerate(windows):
            counted_rows = set()  # windows never overlap, retain only the current 15 days
            if index > 0:
                # Pause between windows so a long historical backfill does not
                # hammer Amazon's report API and trigger throttling.
                await asyncio.sleep(VENDOR_BACKFILL_WINDOW_PAUSE_SECONDS)
            for attempt in range(1, VENDOR_BACKFILL_MAX_WINDOW_ATTEMPTS + 1):
                count = await self.sync_vendor_sales_data(
                    account, organization, window_start, window_end,
                    counted_rows=counted_rows,
                )
                await self.db.commit()
                total += count
                if self.vendor_sales_marketplace_mismatch:
                    # The same rejected grant applies to every remaining date.
                    self.backfill_windows_skipped += len(windows) - index
                    logger.warning("Vendor backfill stopped after marketplace rejection for %s", account.id)
                    return total
                if not self.vendor_sales_months_skipped:
                    logger.info(
                        "Backfilled vendor sales for %s %s..%s: %d records",
                        account.account_name, window_start, window_end, len(counted_rows),
                    )
                    break
                if attempt < VENDOR_BACKFILL_MAX_WINDOW_ATTEMPTS:
                    logger.warning(
                        "Vendor backfill window %s..%s incomplete for %s; "
                        "cooling down %.0fs before attempt %d/%d",
                        window_start, window_end, account.account_name,
                        VENDOR_BACKFILL_THROTTLE_COOLDOWN_SECONDS,
                        attempt + 1, VENDOR_BACKFILL_MAX_WINDOW_ATTEMPTS,
                    )
                    await asyncio.sleep(VENDOR_BACKFILL_THROTTLE_COOLDOWN_SECONDS)
                else:
                    self.backfill_windows_skipped += 1
                    logger.warning(
                        "Vendor backfill window %s..%s skipped for %s after %d attempt(s)",
                        window_start, window_end, account.account_name, attempt,
                    )
        return total

    async def backfill_sales_data(
        self,
        account: AmazonAccount,
        organization=None,
        *,
        start_date: date,
        end_date: date,
    ) -> int:
        """Backfill historical SELLER sales over an explicit date range.

        The seller counterpart of backfill_vendor_sales_data. Reuses
        sync_sales_data one calendar month at a time and commits per month so a
        long history is rebuilt across small transactions. Idempotent via the
        (account, date, asin) upsert. A window that fails on Amazon's side is
        rolled back, logged and skipped so one bad month does not abort the whole
        backfill. The default daily sync window is left untouched."""
        windows = _month_windows(start_date, end_date)
        total = 0
        self.backfill_windows_skipped = 0
        for index, (window_start, window_end) in enumerate(windows):
            if index > 0:
                # Pause between windows so a long backfill does not hammer the
                # report API and trigger throttling.
                await asyncio.sleep(SELLER_BACKFILL_WINDOW_PAUSE_SECONDS)
            for attempt in range(1, SELLER_BACKFILL_MAX_WINDOW_ATTEMPTS + 1):
                try:
                    count = await self.sync_sales_data(
                        account, organization, window_start, window_end
                    )
                except AmazonAPIError as exc:
                    # Amazon report failures happen before sync_sales_data writes
                    # any rows. Rolling back here expires the loaded account and
                    # organization objects, which breaks the retry under
                    # SQLAlchemy async sessions with MissingGreenlet.
                    should_retry = (
                        exc.error_code == "THROTTLED"
                        and attempt < SELLER_BACKFILL_MAX_WINDOW_ATTEMPTS
                    )
                    if should_retry:
                        logger.warning(
                            "Seller backfill window %s..%s throttled for %s; "
                            "cooling down %.0fs before attempt %d/%d",
                            window_start,
                            window_end,
                            account.account_name,
                            SELLER_BACKFILL_THROTTLE_COOLDOWN_SECONDS,
                            attempt + 1,
                            SELLER_BACKFILL_MAX_WINDOW_ATTEMPTS,
                        )
                        await asyncio.sleep(SELLER_BACKFILL_THROTTLE_COOLDOWN_SECONDS)
                        continue
                    logger.warning(
                        "Seller backfill window %s..%s failed for %s after %d attempt(s), "
                        "skipping: %s",
                        window_start,
                        window_end,
                        account.account_name,
                        attempt,
                        exc,
                    )
                    self.backfill_windows_skipped += 1
                    break
                else:
                    await self.db.commit()
                    total += count
                    logger.info(
                        "Backfilled seller sales for %s %s..%s: %d records",
                        account.account_name, window_start, window_end, count,
                    )
                    break
        return total

    # ---- Orders ----

    async def sync_orders(
        self,
        account: AmazonAccount,
        organization=None,
        *,
        last_sync_started_at: Optional[datetime] = None,
        last_sync_succeeded_at: Optional[datetime] = None,
    ) -> int:
        """Sync seller orders and order items from the SP-API Orders API."""
        from app.models.amazon_account import AccountType

        if account.account_type == AccountType.VENDOR:
            logger.info("Skipping Orders API sync for vendor account %s", account.account_name)
            return 0

        created_after, created_before = self._resolve_orders_sync_window(
            account,
            last_sync_started_at=last_sync_started_at,
            last_sync_succeeded_at=last_sync_succeeded_at,
        )
        if created_after >= created_before:
            logger.info(
                "Skipping Orders API sync for %s because the computed sync window is empty",
                account.account_name,
            )
            return 0

        client = self._create_sp_api_client(account, organization)
        raw_orders = await asyncio.to_thread(client.fetch_orders, created_after, created_before)

        # A purchase can be cancelled days after its creation window closed.
        # Finish both reads before this sync takes row locks. The change
        # feed can be throttled and does not prove purchase-time coverage.
        try:
            updates = await asyncio.to_thread(
                client.fetch_orders, created_before - timedelta(days=7), created_before, by_update=True,
            )
        except Exception as exc:
            logger.warning("Order status refresh unavailable for %s (%s)", account.id, type(exc).__name__)
            updates = []

        await self._touch_sync(account)
        synced_orders, synced_items = await self._persist_orders(account, raw_orders)
        if synced_orders == len(raw_orders):
            from app.services.history_evidence import record_interval
            await record_interval(self.db, account.id, "orders", created_after, created_before)
        if updates:
            await self._refresh_order_statuses(account, updates)
        await self.rebuild_asin_sales_from_orders(
            account, created_after.date(), created_before.date()
        )

        await self.db.flush()
        logger.info(
            "Synced %s orders and %s order items for %s (%s to %s)",
            synced_orders,
            synced_items,
            account.account_name,
            created_after.isoformat(),
            created_before.isoformat(),
        )
        return synced_orders

    async def _refresh_order_statuses(self, account, updates):
        batches = {}
        states = {}
        for row in updates:
            key = row.get("AmazonOrderId")
            state = row.get("OrderStatus")
            if not key or not state or row.get("MarketplaceId") != account.marketplace_id:
                continue
            if states.setdefault(key, state) != state:
                states[key] = None  # conflicting pages, leave it for the next refresh
        for key, state in states.items():
            if state:
                batches.setdefault(state, []).append(key)
        for state, keys in batches.items():
            for offset in range(0, len(keys), 1000):
                await self.db.execute(update(Order).where(
                    Order.account_id == account.id,
                    Order.marketplace_id == account.marketplace_id,
                    Order.amazon_order_id.in_(keys[offset:offset + 1000]),
                    Order.order_status != state,
                ).values(order_status=state))

    async def _persist_orders(
        self, account: AmazonAccount, raw_orders: List[Dict[str, Any]]
    ) -> tuple[int, int]:
        """Upsert headers and inline items from searchOrders together."""
        synced_orders = 0
        synced_items = 0

        for index, raw_order in enumerate(raw_orders, start=1):
            amazon_order_id = raw_order.get("AmazonOrderId") or raw_order.get("amazonOrderId")
            purchase_date = self._parse_sp_api_datetime(
                raw_order.get("PurchaseDate") or raw_order.get("purchaseDate")
            )

            if not amazon_order_id or purchase_date is None:
                logger.debug("Skipping order without required identifiers: %s", raw_order)
                continue

            if raw_order.get("MarketplaceId") != account.marketplace_id:
                raise AmazonAPIError("Seller order does not belong to this marketplace", error_code="ORDER_SCOPE_MISMATCH")
            raw_items = raw_order["OrderItems"]

            order_total, currency = self._extract_money(
                raw_order.get("OrderTotal") or raw_order.get("orderTotal")
            )

            item_values = []
            for raw_item in raw_items:
                item_price, _ = self._extract_money(
                    raw_item.get("ItemPrice") or raw_item.get("itemPrice")
                )
                item_tax, _ = self._extract_money(
                    raw_item.get("ItemTax") or raw_item.get("itemTax")
                )
                quantity = self._parse_int(
                    raw_item.get("QuantityOrdered") or raw_item.get("quantityOrdered")
                )
                if quantity == 0:
                    quantity = self._parse_int(
                        raw_item.get("QuantityShipped") or raw_item.get("quantityShipped")
                    )

                item_values.append({
                    "asin": raw_item.get("ASIN") or raw_item.get("asin"),
                    "sku": raw_item.get("SellerSKU") or raw_item.get("sellerSku"),
                    "title": raw_item.get("Title") or raw_item.get("title"),
                    "quantity": quantity,
                    "item_price": item_price,
                    "item_tax": item_tax,
                })

            number_of_items = sum(item["quantity"] for item in item_values)

            order_id = await self._upsert_order_record({
                "account_id": account.id,
                "amazon_order_id": amazon_order_id,
                "purchase_date": purchase_date,
                "order_status": raw_order.get("OrderStatus") or raw_order.get("orderStatus") or "Unknown",
                "fulfillment_channel": raw_order.get("FulfillmentChannel") or raw_order.get("fulfillmentChannel"),
                "order_total": order_total,
                "currency": currency,
                "marketplace_id": raw_order.get("MarketplaceId") or raw_order.get("marketplaceId") or account.marketplace_id,
                "number_of_items": number_of_items,
            })
            await self._replace_order_items(
                order_id,
                [{"order_id": order_id, **item_value} for item_value in item_values],
            )

            synced_orders += 1
            synced_items += len(item_values)

            if index % 10 == 0 or index == len(raw_orders):
                await self._touch_sync(account)

        return synced_orders, synced_items

    async def rebuild_asin_sales_from_orders(
        self,
        account: AmazonAccount,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> int:
        """Rebuild the seller per-ASIN daily sales_data rows from stored orders.

        The Sales & Traffic report cannot supply them: its ASIN section has no
        date. Orders can — purchase_date + asin + item_price reproduce the
        __DAILY_TOTAL__ sentinel within ~3% (pending/cancellation timing).
        Reads only the DB, so it costs no Amazon quota and is idempotent; with no
        window it rebuilds the account's whole history.

        ponytail: traffic columns stay 0 on these rows — Amazon exposes ASIN-level
        sessions only as a window aggregate. If real daily ASIN traffic is ever
        needed, request Sales & Traffic one day at a time (the sync_sales_data
        guard already makes those writes correct).
        """
        from app.models.amazon_account import AccountType

        if account.account_type == AccountType.VENDOR:
            return 0

        await self._lock_seller_asin_sync(account.id)
        params: Dict[str, Any] = {"acc": str(account.id), "sentinel": DAILY_TOTAL_ASIN}
        sales_window = ""
        orders_window = ""
        if start_date:
            params["win_start"] = start_date
            sales_window += " AND date >= :win_start"
            orders_window += " AND (o.purchase_date AT TIME ZONE 'UTC')::date >= :win_start"
        if end_date:
            params["win_end"] = end_date
            sales_window += " AND date <= :win_end"
            orders_window += " AND (o.purchase_date AT TIME ZONE 'UTC')::date <= :win_end"

        await self.db.execute(
            text(
                """DELETE FROM sales_data AS s WHERE s.account_id = :acc AND s.asin <> :sentinel
                   AND NOT EXISTS (
                       SELECT 1 FROM sales_data d WHERE d.account_id = s.account_id AND d.date = s.date
                         AND d.asin = :sentinel AND d.asin_report_at IS NOT NULL
                   )"""
                + sales_window
            ),
            params,
        )
        result = await self.db.execute(
            text(
                """
                INSERT INTO sales_data (
                    account_id, date, asin, sku, units_ordered, ordered_product_sales,
                    total_order_items, currency
                )
                SELECT o.account_id,
                       (o.purchase_date AT TIME ZONE 'UTC')::date,
                       i.asin,
                       MAX(i.sku),
                       SUM(i.quantity),
                       SUM(COALESCE(i.item_price, 0)),
                       COUNT(*),
                       COALESCE(MAX(o.currency), 'EUR')
                  FROM orders o
                  JOIN order_items i ON i.order_id = o.id
                 WHERE o.account_id = :acc
                   AND i.asin IS NOT NULL
                   AND o.order_status NOT IN ('Canceled', 'Cancelled')
                   AND NOT EXISTS (
                       SELECT 1 FROM sales_data d WHERE d.account_id = o.account_id
                         AND d.date = (o.purchase_date AT TIME ZONE 'UTC')::date
                         AND d.asin = :sentinel AND d.asin_report_at IS NOT NULL
                   )
                """
                + orders_window
                + """
                 GROUP BY 1, 2, 3
                ON CONFLICT ON CONSTRAINT uq_sales_data_account_date_asin DO UPDATE SET
                    sku = EXCLUDED.sku,
                    units_ordered = EXCLUDED.units_ordered,
                    ordered_product_sales = EXCLUDED.ordered_product_sales,
                    total_order_items = EXCLUDED.total_order_items,
                    currency = EXCLUDED.currency
                """
            ),
            params,
        )
        await self.db.flush()
        written = result.rowcount or 0
        logger.info(
            "Rebuilt %d per-ASIN sales rows from orders for %s (%s..%s)",
            written, account.account_name, start_date or "start", end_date or "today",
        )
        return written

    async def backfill_orders_history(
        self,
        account: AmazonAccount,
        organization=None,
        *,
        start_date: date,
        end_date: date,
    ) -> int:
        """Backfill historical seller orders over an explicit date range.

        The routine sync_orders window is clamped to the last 7 days, so this
        walks the range one calendar month at a time through the Orders API
        (its own quota, separate from the Reports API) and commits per window.
        Idempotent via the amazon_order_id upsert. Vendors have no Orders API."""
        from app.models.amazon_account import AccountType

        if account.account_type == AccountType.VENDOR:
            logger.info(
                "Skipping orders history backfill for vendor account %s",
                account.account_name,
            )
            return 0

        client = self._create_sp_api_client(account, organization)
        total = 0
        for window_start, window_end in _month_windows(start_date, end_date):
            window_start_dt = datetime.combine(window_start, datetime.min.time())
            # CreatedBefore must be at least 2 minutes in the past.
            window_end_dt = min(
                datetime.combine(window_end + timedelta(days=1), datetime.min.time()),
                datetime.utcnow() - timedelta(minutes=2),
            )
            if window_start_dt >= window_end_dt:
                continue
            raw_orders = await asyncio.to_thread(client.fetch_orders, window_start_dt, window_end_dt)
            synced_orders, synced_items = await self._persist_orders(account, raw_orders)
            if synced_orders == len(raw_orders):
                from app.services.history_evidence import record_interval
                await record_interval(self.db, account.id, "orders", window_start_dt, window_end_dt)
            await self.rebuild_asin_sales_from_orders(account, window_start, window_end)
            await self.db.commit()
            total += synced_orders
            logger.info(
                "Backfilled %d orders (%d items) for %s %s..%s",
                synced_orders, synced_items, account.account_name,
                window_start, window_end,
            )
        return total

    # ---- Returns ----

    async def _upsert_return_record(self, values: dict) -> None:
        """Insert or update a return event using a stable event identity."""
        # The COALESCE fallbacks must be inlined SQL literals (not bind params)
        # so the ON CONFLICT inference matches the uq_returns_data_account_event
        # expression index; a bound '' renders as a parameter that Postgres will
        # not match against the index expression.
        empty = text("''")
        stmt = pg_insert(ReturnData).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                ReturnData.account_id,
                ReturnData.return_date,
                func.coalesce(ReturnData.amazon_order_id, empty),
                func.coalesce(ReturnData.asin, empty),
                func.coalesce(ReturnData.sku, empty),
                func.coalesce(ReturnData.reason, empty),
                func.coalesce(ReturnData.disposition, empty),
                func.coalesce(ReturnData.detailed_disposition, empty),
                func.coalesce(ReturnData.distributor_view, empty),
            ],
            set_={
                "quantity": stmt.excluded.quantity,
                "amazon_order_id": stmt.excluded.amazon_order_id,
                "asin": stmt.excluded.asin,
                "sku": stmt.excluded.sku,
                "reason": stmt.excluded.reason,
                "disposition": stmt.excluded.disposition,
                "detailed_disposition": stmt.excluded.detailed_disposition,
            },
        )
        await self.db.execute(stmt)

    async def sync_returns(self, account: AmazonAccount, organization=None) -> int:
        """Import closed Seller return days from both fulfilment channels."""
        from app.models.amazon_account import AccountType

        self.seller_returns_partial = False
        if account.account_type == AccountType.VENDOR:
            logger.info("Skipping returns sync for vendor account %s", account.account_name)
            return 0

        client = self._create_sp_api_client(account, organization)
        if callable(getattr(client, "request_and_download_report", None)):
            from app.services.return_history import sync_window

            end = datetime.now(timezone.utc).date() - timedelta(days=1)
            count, complete = await sync_window(self, account, client, end - timedelta(days=29), end, daily=True)
            self.seller_returns_partial = not complete
            return count

        # Older clients expose only normalized events, without interval evidence.
        try:
            raw_rows = client.fetch_returns_report()
        except AmazonAPIError as exc:
            # Amazon CANCELS the FBA returns report for MFN-only sellers, so a
            # cancelled report means "wrong report", not a transient failure.
            if exc.error_code != "REPORT_CANCELLED":
                raise
            logger.info(
                "FBA returns report cancelled for %s; falling back to the MFN returns report",
                account.account_name,
            )
            end = date.today()
            raw_rows = client.fetch_mfn_returns_report(end - timedelta(days=60), end)

        return await self._persist_return_rows(account, raw_rows)

    async def _persist_return_rows(
        self, account: AmazonAccount, raw_rows: List[Dict[str, Any]]
    ) -> int:
        """Dedupe normalized return rows and upsert them; returns rows written."""
        deduped_rows: Dict[tuple[Any, ...], dict] = {}
        failed_rows = 0

        for raw_row in raw_rows:
            try:
                return_date = raw_row.get("return_date")
                quantity = self._parse_int(raw_row.get("quantity"))

                if return_date is None:
                    failed_rows += 1
                    logger.debug("Skipping return row without return_date: %s", raw_row)
                    continue
                if quantity <= 0:
                    logger.debug("Skipping return row with non-positive quantity: %s", raw_row)
                    continue

                values = {
                    "account_id": account.id,
                    "amazon_order_id": raw_row.get("amazon_order_id") or None,
                    "asin": (
                        raw_row.get("asin").strip().upper() or None
                        if isinstance(raw_row.get("asin"), str)
                        else raw_row.get("asin") or None
                    ),
                    "sku": raw_row.get("sku") or None,
                    "return_date": return_date,
                    "quantity": quantity,
                    "reason": raw_row.get("reason") or None,
                    "disposition": raw_row.get("disposition") or None,
                    "detailed_disposition": raw_row.get("detailed_disposition") or None,
                }
                dedupe_key = (
                    values["return_date"],
                    values["amazon_order_id"] or "",
                    values["asin"] or "",
                    values["sku"] or "",
                    values["reason"] or "",
                    values["disposition"] or "",
                    values["detailed_disposition"] or "",
                )

                existing = deduped_rows.get(dedupe_key)
                if existing:
                    existing["quantity"] = max(existing["quantity"], values["quantity"])
                    for field in (
                        "amazon_order_id",
                        "asin",
                        "sku",
                        "reason",
                        "disposition",
                        "detailed_disposition",
                    ):
                        if not existing.get(field) and values.get(field):
                            existing[field] = values[field]
                    continue

                deduped_rows[dedupe_key] = values
            except Exception:
                failed_rows += 1
                logger.exception("Failed to normalize return row for %s: %s", account.account_name, raw_row)

        for index, values in enumerate(deduped_rows.values(), start=1):
            await self._upsert_return_record(values)
            if index % 250 == 0 or index == len(deduped_rows):
                await self._touch_sync(account)

        await self.db.flush()
        logger.info(
            "Synced %s return rows for %s from %s report rows (%s failed)",
            len(deduped_rows),
            account.account_name,
            len(raw_rows),
            failed_rows,
        )
        return len(deduped_rows)

    async def backfill_returns_history(
        self,
        account: AmazonAccount,
        organization=None,
        *,
        start_date: date,
        end_date: date,
    ) -> int:
        """Reconcile closed Seller return windows, committing each successful window."""
        from app.models.amazon_account import AccountType

        if account.account_type == AccountType.VENDOR:
            logger.info(
                "Skipping returns history backfill for vendor account %s",
                account.account_name,
            )
            return 0

        client = self._create_sp_api_client(account, organization)
        total = 0
        ranged = callable(getattr(client, "request_and_download_report", None))
        queue = None
        if ranged:
            from app.services.return_history import sync_window
            from app.services.seller_return_reports import SellerReturnReports

            end_date = min(end_date, datetime.now(timezone.utc).date() - timedelta(days=1))
            if start_date <= end_date and getattr(client, "marketplace", None) is not None:
                queue = await asyncio.to_thread(SellerReturnReports, client, account)
        incomplete = False
        for index, (window_start, window_end) in enumerate(
            _day_windows(start_date, end_date, max_days=30 if ranged else 60)
        ):
            if index > 0:
                await asyncio.sleep(SELLER_BACKFILL_WINDOW_PAUSE_SECONDS)
            if ranged:
                try:
                    count, complete = await sync_window(self, account, client, window_start, window_end, queue=queue)
                except AmazonAPIError:
                    incomplete = True
                    continue
                await self.db.commit()
                total += count
                incomplete |= not complete
                continue
            try:
                raw_rows = client.fetch_mfn_returns_report(window_start, window_end)
            except AmazonAPIError as exc:
                logger.warning(
                    "MFN returns backfill window %s..%s failed for %s, skipping: %s",
                    window_start, window_end, account.account_name, exc,
                )
                continue
            count = await self._persist_return_rows(account, raw_rows)
            await self.db.commit()
            total += count
            logger.info(
                "Backfilled %d return rows for %s %s..%s",
                count, account.account_name, window_start, window_end,
            )
        if incomplete:
            raise AmazonAPIError("Seller return coverage is incomplete", error_code="RETURNS_INCOMPLETE")
        return total

    # ---- Inventory Data ----

    async def _upsert_inventory_record(self, values: dict) -> None:
        """Insert or update a single inventory snapshot row."""
        stmt = pg_insert(InventoryData).values(**values)
        set_values = {
            "afn_fulfillable_quantity": stmt.excluded.afn_fulfillable_quantity,
            "afn_inbound_working_quantity": stmt.excluded.afn_inbound_working_quantity,
            "afn_inbound_shipped_quantity": stmt.excluded.afn_inbound_shipped_quantity,
            "afn_reserved_quantity": stmt.excluded.afn_reserved_quantity,
            "afn_total_quantity": stmt.excluded.afn_total_quantity,
            "mfn_fulfillable_quantity": stmt.excluded.mfn_fulfillable_quantity,
            # Keep the original raw readings for audits after a verified reimport.
            "vendor_quantity_provenance": InventoryData.vendor_quantity_provenance.concat({"unverified_fields": []}),
        }
        if values.get("sku"):
            set_values["sku"] = stmt.excluded.sku
        if values.get("fnsku") is not None:
            set_values["fnsku"] = stmt.excluded.fnsku

        stmt = stmt.on_conflict_do_update(
            constraint="uq_inventory_account_date_asin",
            set_=set_values,
        )
        await self.db.execute(stmt)

    def _inventory_summary_fallback(self, client, account):
        registration_error = None
        try:
            rows = client.get_inventory_summaries()
        except AmazonAPIError as exc:
            if str(exc.error_code) != "400" or f"is not registered in marketplace: {account.marketplace_id}" not in str(exc):
                raise
            registration_error = exc
            rows = []
        if rows:
            return [
                normalized for row in rows
                if (normalized := self._normalize_inventory_summary_item(row))
            ]
        # Merchant-fulfilled sellers may have no FBA summaries at all. The
        # listings report distinguishes a real zero from an unreported quantity.
        merchant_stock = [
            {**row, "fulfillment_channel": "MFN"}
            for row in client.fetch_merchant_listings()
            if str(row.get("fulfillment_channel") or "").upper() in {"DEFAULT", "MFN"}
            and str(row.get("quantity")).isdecimal()
        ]
        if registration_error is not None and not merchant_stock:
            raise registration_error
        return merchant_stock

    async def sync_inventory(self, account: AmazonAccount, organization=None) -> int:
        """Sync available stock from Amazon's inventory or seller listings reports."""
        client = self._create_sp_api_client(account, organization)
        try:
            items = client.fetch_inventory_report()
        except AmazonAPIError as exc:
            if exc.error_code not in {"INVENTORY_REPORT_FATAL", "INVENTORY_REPORT_CANCELLED"}:
                raise
            items = self._inventory_summary_fallback(client, account)
            if not items:
                raise AmazonAPIError(
                    f"Inventory sync failed for {account.account_name}: {exc.message}. "
                    "The inventory summaries API returned 0 items.",
                    error_code="INVENTORY_NOT_AVAILABLE",
                ) from exc
        else:
            if not items:
                items = self._inventory_summary_fallback(client, account)

        snapshot_date = date.today()
        # The current schema stores one row per (account, date, asin), so
        # multiple report rows for the same ASIN are folded into a single snapshot.
        aggregated: Dict[str, dict] = {}

        for item in items:
            asin = item.get("asin")
            if not asin:
                continue

            quantity = int(item.get("quantity") or 0)
            reserved_quantity = int(item.get("reserved_quantity") or 0)
            inbound_working_quantity = int(item.get("inbound_working_quantity") or 0)
            inbound_shipped_quantity = int(item.get("inbound_shipped_quantity") or 0)
            inbound_quantity = int(
                item.get("inbound_quantity")
                or (inbound_working_quantity + inbound_shipped_quantity)
            )
            fulfillment_channel = str(item.get("fulfillment_channel") or "AFN").upper()

            values = aggregated.setdefault(
                asin,
                {
                    "account_id": account.id,
                    "snapshot_date": snapshot_date,
                    "asin": asin,
                    "sku": item.get("sku"),
                    "fnsku": item.get("fnsku"),
                    "afn_fulfillable_quantity": 0,
                    "afn_inbound_working_quantity": 0,
                    "afn_inbound_shipped_quantity": 0,
                    "afn_reserved_quantity": 0,
                    "afn_total_quantity": 0,
                    "mfn_fulfillable_quantity": 0,
                },
            )

            if not values.get("sku") and item.get("sku"):
                values["sku"] = item.get("sku")
            if not values.get("fnsku") and item.get("fnsku"):
                values["fnsku"] = item.get("fnsku")

            if fulfillment_channel == "MFN":
                values["mfn_fulfillable_quantity"] += quantity
                continue

            values["afn_fulfillable_quantity"] += quantity
            values["afn_inbound_working_quantity"] += inbound_working_quantity
            values["afn_inbound_shipped_quantity"] += inbound_shipped_quantity
            values["afn_reserved_quantity"] += reserved_quantity
            values["afn_total_quantity"] += quantity + reserved_quantity + inbound_quantity

        for values in aggregated.values():
            await self._upsert_inventory_record(values)

        await self.db.flush()
        logger.info(
            "Synced %d inventory records for %s from %d report rows",
            len(aggregated),
            account.account_name,
            len(items),
        )
        return len(aggregated)

    async def sync_inventory_data(self, account: AmazonAccount, organization=None) -> int:
        """Backward-compatible alias for inventory sync."""
        return await self.sync_inventory(account, organization)

    async def sync_vendor_inventory(self, account: AmazonAccount, organization=None) -> int:
        """Store the weekly request before checking it. The scheduler collects late responses."""
        from app.services.vendor_inventory_receipts import VendorInventoryReceipts

        _, end = vendor_inventory_week(date.today())
        journal = VendorInventoryReceipts(self)
        client = self._create_sp_api_client(account, organization)
        receipt = await journal.request(account, client, end)
        if receipt.status == "completed":
            return 0
        count = await journal.resume(account, organization, receipt_id=receipt.id)
        if count:
            return count
        raise AmazonAPIError(VENDOR_INVENTORY_PENDING_MESSAGE, error_code="VENDOR_INVENTORY_PENDING")

    # ---- Products ----

    @staticmethod
    def _catalog_listing(rows, existing_sku=None):
        """One displayed price and SKU must come from the same merchant listing."""
        return min(rows, key=lambda row: (
            str(row.get("status") or "").casefold() not in ("active", "attivo"),
            row.get("sku") != existing_sku,
            row.get("sku") or "",
        ), default={})

    @staticmethod
    def _listing_price(listing):
        raw = listing.get("price")
        try:
            price = Decimal(str(raw).strip().replace(",", "."))
        except InvalidOperation:
            return None
        return price if price.is_finite() and price > 0 else None

    async def _catalog_batches(self, client, account, asins: list[str], local_asins: set[str]):
        """Pace a single account's lookups and isolate missing items from successful ones."""
        last_request = None

        async def lookup(operation, arg):
            nonlocal last_request
            if last_request is not None:
                delay = 1.0 - (time.monotonic() - last_request)
                if delay > 0:
                    await asyncio.sleep(delay)
            try:
                # The SDK and its exponential backoff are synchronous.
                return await asyncio.to_thread(operation, arg)
            finally:
                last_request = time.monotonic()

        def matches(row, asin) -> bool:
            return (isinstance(row, dict) and row.get("asin") == asin
                    and bool(marketplace_block(row, "summaries", account.marketplace_id)))

        for start in range(0, len(asins), 20):
            batch = asins[start:start + 20]
            valid = [asin for asin in batch if re.fullmatch(r"[A-Z0-9]{10}", asin)]
            catalogs = {}
            try:
                response = await lookup(client.get_catalog_metrics_batch, valid) if valid else {}
            except Exception as exc:
                # Never turn an exhausted batch quota into twenty more requests.
                logger.warning("Catalog batch unavailable on %s: %s", account.id, type(exc).__name__)
                # Listing-only items normally need no per-item details, but a
                # failed batch also prevents us from refreshing their ranks.
                self.catalog_details_missing += sum(asin not in local_asins for asin in valid)
            else:
                for asin in valid:
                    item = response.get(asin)
                    if not matches(item, asin) and asin in local_asins:
                        item = await lookup(client.get_catalog_item_details, asin)
                    if matches(item, asin):
                        catalogs[asin] = item
            yield batch, catalogs

    async def sync_products(self, account: AmazonAccount, organization=None) -> int:
        """Sync product catalog from SP-API CatalogItems + Products API."""
        self.catalog_details_missing = 0
        # Gather distinct ASINs from sales and inventory data
        sales_asins = await self.db.execute(
            select(SalesData.asin)
            .where(SalesData.account_id == account.id)
            .distinct()
        )
        inv_asins = await self.db.execute(
            select(InventoryData.asin)
            .where(InventoryData.account_id == account.id)
            .distinct()
        )

        local_asins = set()
        for row in sales_asins:
            if row[0] and row[0] != DAILY_TOTAL_ASIN:
                local_asins.add(row[0])
        for row in inv_asins:
            if row[0]:
                local_asins.add(row[0])

        client = self._create_sp_api_client(account, organization)

        # Seller accounts: enumerate the full listings catalog so that ASINs
        # with no recent sales/inventory still become Product rows. Vendor
        # accounts have no merchant listings, so skip enumeration cleanly.
        listings_by_asin: Dict[str, List[Dict[str, Any]]] = {}
        if not client.is_vendor:
            for listing in client.fetch_merchant_listings():
                asin = listing.get("asin")
                if asin:
                    listings_by_asin.setdefault(asin, []).append(listing)

        all_asins = local_asins | set(listings_by_asin)
        if not all_asins:
            logger.info(f"No ASINs found for product sync on {account.account_name}")
            return 0

        # ASINs known only from the listings report (no sales/inventory) are
        # created directly from the listing, skipping the per-ASIN catalog call.
        count = 0
        async for batch, catalogs in self._catalog_batches(client, account, sorted(all_asins), local_asins):
            listing_only = [asin for asin in batch if asin not in local_asins]
            count += await self._sync_listing_only_products(
                account, listings_by_asin, listing_only, catalogs,
            )

            for asin in batch:
                if asin not in local_asins:
                    continue
                catalog_data = catalogs.get(asin)
                if not catalog_data:
                    self.catalog_details_missing += 1
                    if asin not in listings_by_asin:
                        continue

                fields = catalog_fields(catalog_data or {}, account.marketplace_id)
                title, brand = fields["title"], fields["brand"]
                category, bsr = fields["category"], fields["bsr"]
                rank_category = fields["bsr_category"]

                # Upsert: find existing product by (account_id, asin) or create new
                existing = (await self.db.execute(
                    select(Product).where(
                        Product.account_id == account.id,
                        Product.asin == asin,
                    )
                )).scalar_one_or_none()

                listing = self._catalog_listing(listings_by_asin.get(asin, []), existing.sku if existing else None)
                price = (catalog_reference_price(catalog_data or {}, account.marketplace_id)
                         if client.is_vendor else self._listing_price(listing))
                status = str(listing.get("status") or "").strip().lower()
                if existing:
                    existing.title = title or existing.title or listing.get("title")
                    existing.brand = brand or existing.brand
                    existing.category = category or existing.category
                    if listing or (client.is_vendor and catalog_data and existing.source != "manual_import"):
                        existing.current_price = price
                    existing.sku = listing.get("sku") or existing.sku
                    if catalog_data:
                        existing.current_bsr = bsr
                    if status:
                        existing.is_active = status in ("active", "attivo")
                    product_record = existing
                else:
                    product_record = Product(
                        account_id=account.id,
                        asin=asin,
                        title=title or listing.get("title"),
                        brand=brand,
                        category=category,
                        current_price=price,
                        sku=listing.get("sku"),
                        current_bsr=bsr,
                        review_count=None,
                        rating=None,
                        is_active=not status or status in ("active", "attivo"),
                    )
                    self.db.add(product_record)
                    await self.db.flush()

                # Backfill SKU from InventoryData if missing (seller accounts).
                # Vendor accounts don't expose seller-side SKUs.
                if not product_record.sku and not client.is_vendor:
                    inv_sku_row = (
                        await self.db.execute(
                            select(InventoryData.sku)
                            .where(
                                InventoryData.account_id == account.id,
                                InventoryData.asin == asin,
                                InventoryData.sku.isnot(None),
                            )
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if inv_sku_row:
                        product_record.sku = inv_sku_row

                if bsr is not None:
                    await self._store_rank_history(product_record.id, rank_category, bsr)
                if catalog_data:
                    count += 1

        await self.db.flush()
        if self.catalog_details_missing:
            logger.warning("Incomplete catalog for %s: %d ASINs unavailable",
                           account.account_name, self.catalog_details_missing)
        logger.info(f"Synced {count} products for {account.account_name}")
        return count

    async def _store_rank_history(self, product_id, category, rank):
        if not category:
            return
        stmt = pg_insert(BSRHistory).values(product_id=product_id, date=date.today(), category=category, bsr=rank)
        await self.db.execute(stmt.on_conflict_do_update(
            index_elements=["product_id", "date", "category"], set_={"bsr": stmt.excluded.bsr},
        ))

    async def _sync_listing_only_products(
        self,
        account: AmazonAccount,
        listings_by_asin: Dict[str, List[Dict[str, Any]]],
        asins: List[str],
        catalogs: Optional[dict] = None,
    ) -> int:
        """Upsert Product rows for ASINs that only appear in the listings report.

        Read ranks in batches. SKU, title and price come from the merchant listing and
        is_active reflects the listing status (Active vs Inactive/Incomplete)."""
        count = 0
        for asin in asins:
            existing = (await self.db.execute(
                select(Product).where(
                    Product.account_id == account.id,
                    Product.asin == asin,
                )
            )).scalar_one_or_none()

            listing = self._catalog_listing(listings_by_asin[asin], existing.sku if existing else None)
            sku = listing.get("sku")
            title = listing.get("title")
            price = self._listing_price(listing)
            is_active = str(listing.get("status") or "").strip().lower() in ("active", "attivo")
            catalog = (catalogs or {}).get(asin)
            if existing:
                existing.title = existing.title or title
                existing.sku = sku or existing.sku
                existing.current_price = price
                existing.is_active = is_active
            else:
                existing = Product(
                    account_id=account.id, asin=asin, title=title, sku=sku, current_price=price, is_active=is_active,
                )
                self.db.add(existing)
            if catalog:
                fields = catalog_fields(catalog, account.marketplace_id)
                existing.current_bsr = fields["bsr"]
                if fields["bsr"] is not None:
                    await self.db.flush()
                    await self._store_rank_history(existing.id, fields["bsr_category"], fields["bsr"])
            count += 1

        if count:
            await self.db.flush()
        return count

    async def backfill_missing_product_titles(
        self,
        account: AmazonAccount,
        organization=None,
        limit: Optional[int] = None,
    ) -> dict:
        """Fill in product titles that are still empty by re-querying the catalog.

        Best-effort: for each product whose ``title`` is NULL or blank we call the
        CatalogItems API and write the returned ``itemName``. ASINs for which
        Amazon returns no title are left untouched so the UI keeps showing its
        honest fallback rather than an invented name. Errors are handled per ASIN
        so a single bad lookup never aborts the batch.
        """
        rows = (
            await self.db.execute(
                select(Product)
                .where(
                    Product.account_id == account.id,
                    or_(Product.title.is_(None), func.btrim(Product.title) == ""),
                )
                .order_by(Product.asin)
            )
        ).scalars().all()

        if limit is not None:
            rows = rows[:limit]

        result = {"checked": 0, "filled": 0, "still_missing": 0, "errors": 0}
        if not rows:
            logger.info("No products missing titles for %s", account.account_name)
            return result

        client = self._create_sp_api_client(account, organization)

        for index, product in enumerate(rows):
            result["checked"] += 1
            try:
                catalog_data = client.get_catalog_item_details(product.asin)
            except Exception as exc:  # noqa: BLE001 - per-ASIN isolation
                result["errors"] += 1
                logger.warning(
                    "Title backfill failed for %s: %s", product.asin, exc
                )
                continue

            title = None
            if catalog_data:
                summaries = catalog_data.get("summaries", [])
                if summaries:
                    title = summaries[0].get("itemName")

            title = (title or "").strip()
            if title:
                product.title = title
                result["filled"] += 1
            else:
                result["still_missing"] += 1

            # Respect SP-API rate limits between lookups.
            if index + 1 < len(rows):
                time.sleep(1)

        await self.db.flush()
        logger.info(
            "Title backfill for %s: checked=%d filled=%d still_missing=%d errors=%d",
            account.account_name,
            result["checked"],
            result["filled"],
            result["still_missing"],
            result["errors"],
        )
        return result

    # ---- Advertising ----

    def _extract_report_rows(self, report_payload: Any) -> list[dict[str, Any]]:
        """Extract the row collection from a report response."""
        if isinstance(report_payload, list):
            return report_payload
        if isinstance(report_payload, dict):
            for key in ("rows", "report", "records", "data"):
                rows = report_payload.get(key)
                if isinstance(rows, list):
                    return rows
                if isinstance(rows, dict):
                    nested_rows = self._extract_report_rows(rows)
                    if nested_rows:
                        return nested_rows
        return []

    def _advertising_rows(self, report_type, payload, account):
        rows = self._extract_report_rows(payload)
        vendor_sp = _vendor_sp(report_type, account)
        # Validate the entire source before restating any historical row.
        window = ("14d" if vendor_sp else "7d") if report_type.startswith("sp_") else ""
        for row in rows:
            if not vendor_sp and not row.get("_reporting_v1"):
                continue
            try:
                sales = Decimal(str(row["sales" + window]))
                units = Decimal(str(row["unitsSoldClicks" + window if window else "unitsSold"]))
                orders = Decimal(str(row["purchases" + window]))
                if not all(value.is_finite() for value in (sales, units, orders)):
                    raise ValueError
                if units != int(units) or orders != int(orders):
                    raise ValueError
            except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                label = "14-day" if vendor_sp else "native"
                raise AmazonAPIError(f"{report_type} returned incomplete {label} conversions",
                                     error_code="INCOMPLETE_ADS_REPORT") from exc
        return rows

    def _extract_report_date(self, row: dict[str, Any]) -> date | None:
        """Normalize report row date fields to a date."""
        value = row.get("date") or row.get("reportDate") or row.get("startDate")
        if not value:
            return None
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    def _extract_units(self, row: dict[str, Any], window: str) -> int | None:
        """Read attributed units sold for a window across SP/SB/SD reports.

        Sponsored Products expose per-window ``unitsSoldClicks{window}``.
        Sponsored Brands/Display report a single unsuffixed total, which we fold
        into the 7d window only (so the 1d/14d/30d snapshots stay honest).
        """
        keys = [f"unitsSoldClicks{window}"]
        if window == "7d":
            keys += ["unitsSold", "unitsSoldClicks"]
        for key in keys:
            value = row.get(key)
            if value not in (None, ""):
                return self._int_value(value)
        return None

    def _extract_sales_amount(self, row: dict[str, Any], window: str) -> Decimal | None:
        """Read attributed sales for a window across SP/SB/SD reports.

        SP exposes ``sales{window}``; SB/SD report a single unsuffixed total
        (``sales``/``salesClicks``) folded into the 7d window only.
        """
        keys = [f"sales{window}", f"attributedSales{window}", f"purchasesSales{window}"]
        if window == "7d":
            keys += ["sales", "salesClicks"]
        for key in keys:
            value = row.get(key)
            if value not in (None, ""):
                return self._decimal(value)
        return None

    async def _upsert_advertising_asin_metrics(self, values: dict[str, Any] | list[dict[str, Any]]) -> None:
        """Insert or update ASIN-level advertising metrics."""
        stmt = pg_insert(AdvertisingMetricsByAsin).values(values)
        fields = values[0] if isinstance(values, list) else values
        stmt = stmt.on_conflict_do_update(
            index_elements=["campaign_id", "asin", "date"],
            set_=_ads_metric_updates(stmt, AdvertisingMetricsByAsin, fields),
        )
        await self.db.execute(stmt)

    async def _request_advertising_receipt(
        self, client, profile_id, account, report_type, start_date, end_date, *, retry_only=False,
    ):
        from app.models.advertising import AdvertisingReportRequest as Receipt, AdvertisingReportRetry as Retry

        # An account sync may roll back or the worker may exit before any report
        # completes. Commit Amazon's ID independently of the metric transaction.
        async with AsyncSession(bind=self.db.bind, expire_on_commit=False) as journal, journal.begin():
            await journal.execute(text("SET LOCAL lock_timeout = '10s'"))
            window = (Receipt.account_id == account.id, Receipt.profile_id == profile_id,
                      Receipt.report_type == report_type, Receipt.start_date == start_date, Receipt.end_date == end_date)
            scope = f"ads-request:{account.id}:{profile_id}:{report_type}:{start_date}:{end_date}"
            await journal.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"), {"scope": scope})
            # Recheck under the same advisory lock as ordinary submissions.
            # Two schedulers may have discovered the same deferred format.
            now = datetime.now(timezone.utc)
            key = (account.id, profile_id, report_type, start_date, end_date)
            retry = await journal.get(Retry, key)
            if retry_only and retry is None:
                return None
            if retry is not None and retry.retry_at > now:
                self._ads_deferred.add(report_type)
                return None
            reusable = Receipt.status == "pending"
            if retry is not None:
                # A parallel import can finish this exact window during the cooldown.
                # Earlier refreshes must not satisfy a new request for restated metrics.
                if retry.first_attempt_at is not None:
                    reusable = or_(reusable, (Receipt.status == "completed") &
                                   (Receipt.requested_at >= retry.first_attempt_at))
                await journal.delete(retry)
            existing = await journal.scalar(select(Receipt).where(*window, reusable)
                                            .order_by(Receipt.requested_at.desc(), Receipt.id.desc()).limit(1))
            if existing is not None:
                return existing
            # Acquire the FK lock before requesting a new provider ID. A
            # conflicting account change can then time out without losing it.
            (await journal.execute(
                text("SELECT id FROM amazon_accounts WHERE id = :id FOR KEY SHARE"),
                {"id": account.id},
            )).scalar_one()
            unified = getattr(client, "reporting_v1", None) is not None
            if retry_only:
                from app.config import settings

                active = await journal.scalar(select(AmazonAccount.id).where(
                    AmazonAccount.id == account.id, AmazonAccount.organization_id == account.organization_id,
                    AmazonAccount.is_active.is_(True), AmazonAccount.advertising_refresh_token_encrypted != "",
                    AmazonAccount.advertising_refresh_token_encrypted == account.advertising_refresh_token_encrypted,
                    func.coalesce(func.nullif(AmazonAccount.advertising_profile_id, ""),
                                  settings.AMAZON_ADS_PROFILE_ID) == profile_id,
                ).with_for_update(read=True))
                from app.services.ads_history_plan import earliest
                cutoff = earliest(now.date()) if unified else now.date() - timedelta(days=1)
                if not active or (start_date if unified else end_date) < cutoff:
                    return None
            requested_at = datetime.now(timezone.utc)
            daily = (end_date == now.date() and (end_date - start_date).days == ADS_REPORT_MAX_WINDOW_DAYS - 1)
            submit = client.request_report
            if daily or retry_only or unified:
                submit = getattr(client, "request_report_once", submit)
            try:
                report_id = await asyncio.to_thread(
                    submit, profile_id=profile_id, report_type=report_type, date_range=(start_date, end_date),
                )
            except (AmazonAPIError, httpx.HTTPError) as exc:
                code = getattr(exc, "error_code", None)
                throttled = code == "THROTTLED"
                transient = code == "ADS_CREATE_TEMPORARY" or isinstance(exc, httpx.TransportError)
                if not retry_only and not ((daily or unified) and throttled or unified and transient):
                    raise
                # Without a provider ID, defer instead of immediately replaying a POST
                # that Amazon may have accepted. Keep the journal independent of the sync.
                attempts = retry.attempts + 1 if retry else 1
                failures = (retry.transient_failures if retry else 0) + int(transient)
                # Shared 429 cooldowns must not consume the three transient retries.
                if attempts <= (96 if unified else 3) and (throttled or (transient and failures <= 3)):
                    if unified and throttled:
                        base_delay = min(900, 300 * attempts)
                    else:
                        base_delay = 900 * 2 ** ((failures if unified else attempts) - 1)
                    delay = max(base_delay, getattr(exc, "retry_after", None) or 0)
                    if delay <= 86400:
                        journal.add(Retry(account_id=account.id, profile_id=profile_id, report_type=report_type,
                                          start_date=start_date, end_date=end_date, attempts=attempts,
                                          first_attempt_at=(retry and retry.first_attempt_at) or requested_at,
                                          transient_failures=failures,
                                          retry_at=datetime.now(timezone.utc) + timedelta(seconds=delay)))
                        self._ads_deferred.add(report_type)
                        logger.warning("Deferred Ads submission %s for account %s (%s, retry in %.0fs)",
                                       report_type, account.id, code or type(exc).__name__, delay)
                        return None
                logger.warning("Ads submission retries stopped for %s on account %s (%s)",
                               report_type, account.id, code or type(exc).__name__)
                return None
            requested_at = getattr(client, "report_creation_times", {}).get(report_id, requested_at)
            await journal.execute(pg_insert(Receipt).values(
                account_id=account.id, profile_id=profile_id, report_type=report_type,
                start_date=start_date, end_date=end_date, requested_at=requested_at, report_id=report_id,
            ).on_conflict_do_nothing(constraint="uq_ads_request_provider_id"))
            receipt = (await journal.execute(select(Receipt).where(*window, Receipt.report_id == report_id))).scalar_one()
            return receipt

    async def _lock_advertising_import(self, account, profile_id):
        from app.config import settings

        # Re-read after the HTTP call. A reconnect/disconnect during generation
        # must take effect before any rows from the old profile are applied.
        eligible = await self.db.scalar(select(AmazonAccount.id).where(
            AmazonAccount.id == account.id, AmazonAccount.organization_id == account.organization_id,
            AmazonAccount.is_active.is_(True), AmazonAccount.advertising_refresh_token_encrypted != "",
            func.coalesce(func.nullif(AmazonAccount.advertising_profile_id, ""), settings.AMAZON_ADS_PROFILE_ID) == profile_id,
        ).with_for_update(read=True))
        if eligible is None:
            raise AmazonAPIError("The connected advertising account changed", error_code="ADS_PROFILE_CHANGED")
        # Campaign metadata and overlapping report windows must follow the same
        # lock order, including when a late report discovers a new campaign.
        scope = f"ads-apply:{account.id}:{profile_id}"
        await self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"), {"scope": scope})

    async def _lock_advertising_receipt(self, receipt, account):
        from app.models.advertising import AdvertisingReportRequest as Receipt

        await self._lock_advertising_import(account, receipt.profile_id)
        return (await self.db.execute(select(Receipt).where(Receipt.id == receipt.id).with_for_update()
                                      .execution_options(populate_existing=True))).scalar_one()

    async def _newer_advertising_days(self, receipt):
        from app.models.advertising import AdvertisingReportRequest as Receipt

        intervals = await self.db.execute(select(Receipt.start_date, Receipt.end_date).where(
            Receipt.account_id == receipt.account_id, Receipt.profile_id == receipt.profile_id,
            Receipt.report_type == receipt.report_type, Receipt.status == "completed",
            tuple_(Receipt.requested_at, Receipt.id) > tuple_(receipt.requested_at, receipt.id),
            Receipt.start_date <= receipt.end_date, Receipt.end_date >= receipt.start_date,
        ))
        protected = set()
        for start, end in intervals:
            day, last_day = max(start, receipt.start_date), min(end, receipt.end_date)
            while day <= last_day:
                protected.add(day)
                day += timedelta(days=1)
        return protected

    def _validate_advertising_snapshot(self, receipt, payload, account):
        """Only complete daily source rows can establish a newer coverage watermark."""
        if not isinstance(payload, list):
            raise AmazonAPIError("Expected daily rows from Amazon Ads", error_code="INCOMPLETE_ADS_REPORT")
        product, breakdown = receipt.report_type.split("_", 1)
        sales = "sales"
        if product == "sp":
            sales = "sales14d" if getattr(account, "account_type", None) == "vendor" else "sales7d"
        for row in payload:
            day = self._extract_report_date(row) if isinstance(row, dict) else None
            if not day or not receipt.start_date <= day <= receipt.end_date or not self._normalize_campaign_id(row):
                raise AmazonAPIError("Amazon Ads row lacks a valid campaign or date", error_code="INCOMPLETE_ADS_REPORT")
            dimension = True
            if breakdown == "advertised_product":
                dimension = row.get("promotedAsin") if product == "sd" else row.get("advertisedAsin") or row.get("asin")
            elif breakdown == "keyword_targeting":
                dimension = row.get("matchType") and (row.get("keywordText") if product == "sb" else row.get("keyword"))
            if not str(dimension or "").strip():
                raise AmazonAPIError("Amazon Ads row lacks its report dimension", error_code="INCOMPLETE_ADS_REPORT")
            try:
                for field in ("cost", "impressions", "clicks", sales):
                    number = Decimal(str(row[field]))
                    if not number.is_finite() or (field in {"clicks", "impressions"} and number != number.to_integral_value()):
                        raise ValueError
                # Orders may be absent from older Amazon formats; preserve that
                # distinction while rejecting malformed values actually supplied.
                for field, raw in row.items():
                    if raw is None or not field.startswith(("sales", "unitsSold", "purchases")):
                        continue
                    number = Decimal(str(raw))
                    if not number.is_finite() or (not field.startswith("sales") and number != number.to_integral_value()):
                        raise ValueError
            except (KeyError, ValueError, InvalidOperation) as exc:
                raise AmazonAPIError("Amazon Ads row has incomplete metrics", error_code="INCOMPLETE_ADS_REPORT") from exc

    async def _check_advertising_receipt(self, client, account, receipt, campaign_id_map):
        if receipt.status == "completed":
            return 0
        if receipt.status == "failed":
            raise AmazonAPIError("The provider report previously failed", error_code=receipt.last_error_code)
        try:
            # Do not hold a receipt lock while waiting for an HTTP response.
            payload = client.download_report_if_ready(profile_id=receipt.profile_id, report_id=receipt.report_id)
            current = await self._lock_advertising_receipt(receipt, account)
            if current.status != "pending":
                return 0
            current.last_checked_at = datetime.now(timezone.utc)
            current.last_error_code = None
            provider_time = getattr(client, "report_creation_times", {}).get(receipt.report_id)
            if provider_time is not None:
                current.requested_at = provider_time
            if payload is None:
                return 0
            self._validate_advertising_snapshot(current, payload, account)
            protected = await self._newer_advertising_days(current)
            report_campaigns = campaign_id_map.copy()
            async with self.db.begin_nested():
                if current.report_type.endswith("_campaigns"):
                    count = await self._process_campaign_report(current.report_type, payload, account, report_campaigns,
                                                                protected_days=protected)
                else:
                    count = await self._process_breakdown_report(current.report_type, payload, account, report_campaigns,
                                                                 current.start_date, current.end_date, protected_days=protected)
                current.status = "completed"
                await self.db.flush()
            campaign_id_map.update(report_campaigns)
            return count
        except (AmazonAPIError, httpx.HTTPError, SQLAlchemyError) as exc:
            if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                raise
            if getattr(exc, "error_code", None) == "ADS_PROFILE_CHANGED":
                raise
            current = await self._lock_advertising_receipt(receipt, account)
            if current.status == "pending":
                current.last_checked_at = datetime.now(timezone.utc)
                code = getattr(exc, "error_code", None) or type(exc).__name__
                current.last_error_code = code
                if code in {"REPORT_FAILED", "REPORT_FAILURE", "REPORT_CANCELLED", "REPORT_EXPIRED",
                            "INCOMPLETE_ADS_REPORT", "REPORT_PARSE_FAILED"}:
                    current.status = "failed"
            raise

    async def resume_advertising_reports(self, account, organization=None, *, limit=20) -> int:
        """Retry due submissions, then check pending IDs in order of last check."""
        from app.models.advertising import AdvertisingReportRequest as Receipt, AdvertisingReportRetry as Retry

        if not account.advertising_refresh_token_encrypted or limit <= 0:
            return 0
        if organization is None:
            organization = await self._load_organization(account)
        client, profile_id = self._create_advertising_api_client(account, organization)
        total = 0
        try:
            deferred = (await self.db.scalars(select(Retry).where(
                Retry.account_id == account.id, Retry.profile_id == profile_id, Retry.retry_at <= func.now(),
            ).order_by(Retry.retry_at, Retry.report_type).limit(min(limit, 2)))).all()
            for item in deferred:
                try:
                    await self._request_advertising_receipt(
                        client, profile_id, account, item.report_type, item.start_date, item.end_date, retry_only=True,
                    )
                except DBAPIError as exc:
                    if exc.connection_invalidated or getattr(exc.orig, "sqlstate", None) != "55P03":
                        raise
                    # The independent journal rolled back. Leave the format due
                    # and continue collecting IDs already accepted by Amazon.
                    logger.warning("Deferred Ads submission still locked for account %s", account.id)
            pending = (await self.db.scalars(select(Receipt).where(
                Receipt.account_id == account.id, Receipt.profile_id == profile_id, Receipt.status == "pending",
            ).order_by(Receipt.last_checked_at.asc().nulls_first(), Receipt.requested_at, Receipt.id)
              .limit(limit))).all()
            campaigns = await self._campaign_ids_by_external_id(account)
            for receipt in pending:
                try:
                    total += await self._check_advertising_receipt(client, account, receipt, campaigns)
                except (AmazonAPIError, httpx.HTTPError, SQLAlchemyError) as exc:
                    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                        raise
                    logger.warning("Advertising recovery for %s on account %s: %s", receipt.report_type,
                                   account.id, getattr(exc, "error_code", None) or type(exc).__name__)
                # Release this receipt's scope lock before checking another format.
                await self.db.commit()
            from app.services.ads_freshness import reconcile_recovered_ads
            if await reconcile_recovered_ads(self.db, account.id, profile_id):
                await self.db.commit()
        finally:
            client.close()
        return total

    async def _run_advertising_reports(
        self,
        client,
        profile_id: str,
        account: AmazonAccount,
        campaign_id_map: dict[str, UUID],
        start_date: date,
        end_date: date,
        report_types: list[str],
    ) -> tuple[int, list[str]]:
        """Request and process ad reports over one window.

        Returns (rows upserted, report types that failed). Failures are logged
        here; the caller decides whether they are fatal."""
        total = 0
        failed: list[str] = []
        receipts = []
        for report_type in report_types:
            try:
                receipt = await self._request_advertising_receipt(client, profile_id, account, report_type, start_date, end_date)
                if receipt is None:
                    failed.append(report_type)
                else:
                    receipts.append(receipt)
            except (AmazonAPIError, httpx.HTTPError) as exc:
                logger.warning(
                    "Advertising report %s (%s..%s) failed for %s: %s",
                    report_type, start_date, end_date, account.account_name, exc,
                )
                failed.append(report_type)

        # Every writer acquires format locks in the same order within a transaction.
        for receipt in sorted(receipts, key=lambda item: item.report_type):
            try:
                total += await self._check_advertising_receipt(client, account, receipt, campaign_id_map)
            except (AmazonAPIError, httpx.HTTPError, SQLAlchemyError) as exc:
                if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                    raise
                logger.warning("Could not ingest %s (%s..%s) for account %s: %s", receipt.report_type, start_date,
                               end_date, account.id, getattr(exc, "error_code", None) or type(exc).__name__)
                failed.append(receipt.report_type)
        return total, failed

    async def _process_campaign_report(
        self,
        report_type: str,
        report_payload: Any,
        account: AmazonAccount,
        campaign_id_map: dict[str, UUID],
        *, protected_days=frozenset(), bulk=False,
    ) -> int:
        """Download and process a campaign-level report. Returns count of metric rows."""
        campaign_type = ADS_CAMPAIGN_TYPES[report_type.split("_", 1)[0]]

        metric_count = 0
        pending = []
        for row in self._advertising_rows(report_type, report_payload, account):
            metric_date = self._extract_report_date(row)
            if not metric_date or metric_date in protected_days:
                continue
            external_campaign_id = self._normalize_campaign_id(row)
            if not external_campaign_id:
                continue

            internal_campaign_id = campaign_id_map.get(external_campaign_id)
            if internal_campaign_id is None:
                internal_campaign_id = await self._upsert_advertising_campaign(
                    account,
                    {
                        "campaignId": external_campaign_id,
                        "campaignName": row.get("campaignName") or row.get("name"),
                        "campaignType": campaign_type,
                        "campaignStatus": row.get("campaignStatus") or row.get("state"),
                    },
                )
                if internal_campaign_id is None:
                    continue
                campaign_id_map[external_campaign_id] = internal_campaign_id

            impressions = self._int_value(row.get("impressions"))
            clicks = self._int_value(row.get("clicks"))
            cost = self._decimal(row.get("cost"))
            sales_1d = self._extract_sales_amount(row, "1d")
            sales_7d = self._extract_sales_amount(row, "7d")
            sales_14d = self._extract_sales_amount(row, "14d")
            sales_30d = self._extract_sales_amount(row, "30d")
            units_1d = self._extract_units(row, "1d")
            units_7d = self._extract_units(row, "7d")
            units_14d = self._extract_units(row, "14d")
            units_30d = self._extract_units(row, "30d")
            purchases = row.get("purchases7d") if report_type == "sp_campaigns" else row.get("purchases")
            native_sales = (sales_14d if _vendor_sp(report_type, account) else sales_7d) or Decimal(0)

            ctr = self._metric_ratio(Decimal(clicks) * Decimal("100"), Decimal(impressions)) if impressions > 0 else Decimal("0")
            cpc = self._metric_ratio(cost, Decimal(clicks)) if clicks > 0 else Decimal("0")
            acos = self._metric_ratio(cost * Decimal("100"), native_sales) if native_sales > 0 else Decimal("0")
            roas = self._metric_ratio(native_sales, cost) if cost > 0 else Decimal("0")

            pending.append(
                {
                    "campaign_id": internal_campaign_id,
                    "date": metric_date,
                    "impressions": impressions,
                    "clicks": clicks,
                    "cost": cost,
                    "attributed_sales_1d": sales_1d,
                    "attributed_sales_7d": sales_7d,
                    "attributed_sales_14d": sales_14d,
                    "attributed_sales_30d": sales_30d,
                    "attributed_units_ordered_1d": units_1d,
                    "attributed_units_ordered_7d": units_7d,
                    "attributed_units_ordered_14d": units_14d,
                    "attributed_units_ordered_30d": units_30d,
                    "attributed_orders_14d": self._int_value(row["purchases14d"]) if row.get("purchases14d") not in (None, "") else None,
                    "attributed_orders": self._int_value(purchases) if purchases not in ("", None) else None,
                    "ctr": ctr,
                    "cpc": cpc,
                    "acos": acos,
                    "roas": roas,
                }
            )
            metric_count += 1
            if not bulk or len(pending) == ADS_HISTORY_WRITE_ROWS:
                await self._upsert_advertising_metrics(pending if bulk else pending[0])
                pending = []

        if pending:
            await self._upsert_advertising_metrics(pending)
        return metric_count

    async def _process_breakdown_report(
        self,
        report_type: str,
        report_payload: Any,
        account: AmazonAccount,
        campaign_id_map: dict[str, UUID],
        start_date: date,
        end_date: date,
        *, protected_days=frozenset(), preserve_unmatched=False, bulk=False,
    ) -> int:
        """Combine advertised products or targeted keywords across a campaign's ad groups."""
        from app.models.advertising import AdvertisingKeywordMetrics

        product, breakdown = report_type.split("_", 1)
        by_keyword = breakdown == "keyword_targeting"
        keyword_field = "keywordText" if product == "sb" else "keyword"
        asin_field = "promotedAsin" if product == "sd" else "advertisedAsin"
        orders_field = "purchases7d" if product == "sp" else "purchases"
        sales_field = "sales7d" if product == "sp" else "sales"
        units_field = "unitsSoldClicks7d" if product == "sp" else "unitsSold"
        grouped: dict[tuple, dict[str, Any]] = {}
        rows = self._advertising_rows(report_type, report_payload, account)
        if product != "sp":
            if not isinstance(report_payload, list):
                raise AmazonAPIError(f"{report_type} did not return the expected list of daily rows",
                                     error_code="INCOMPLETE_ADS_REPORT")
            if not rows:
                return 0
            dimension_fields = (keyword_field, "matchType") if by_keyword else (asin_field,)
            required = (*dimension_fields, "impressions", "clicks", "cost", sales_field, units_field)
            for row in rows:
                if not isinstance(row, dict) or any(not str(row.get(f, "")).strip() or row.get(f) is None for f in required):
                    raise AmazonAPIError(f"{report_type} returned an incomplete row", error_code="INCOMPLETE_ADS_REPORT")
                day = self._extract_report_date(row)
                if not self._normalize_campaign_id(row) or day is None or not start_date <= day <= end_date:
                    raise AmazonAPIError(f"{report_type} row has an invalid campaign or date",
                                         error_code="INCOMPLETE_ADS_REPORT")
            # Account and ad product scope every replacement. Overlapping app
            # syncs serialize in PostgreSQL; SQLite already serializes writers.
            if self.db.get_bind().dialect.name == "postgresql":
                await self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
                                      {"scope": f"ads-breakdown:{account.id}:{product}"})
        has_reportable_rows = False
        for row in rows:
            if by_keyword:
                keyword = (row.get(keyword_field) or "").strip()
                match_type = (row.get("matchType") or "").upper()
                if not keyword or match_type not in {"BROAD", "PHRASE", "EXACT"}:
                    continue
                dimension = {"keyword": keyword, "match_type": match_type}
            else:
                asin = row.get(asin_field)
                if not asin and product == "sp":
                    asin = row.get("asin")  # Older Sponsored Products exports.
                if not asin:
                    continue
                dimension = {"asin": asin}

            metric_date = self._extract_report_date(row)
            if not metric_date:
                continue

            external_campaign_id = self._normalize_campaign_id(row)
            if not external_campaign_id:
                continue
            has_reportable_rows = True
            if metric_date in protected_days:
                continue
            internal_campaign_id = campaign_id_map.get(external_campaign_id)
            if internal_campaign_id is None:
                internal_campaign_id = await self._upsert_advertising_campaign(
                    account,
                    {
                        "campaignId": external_campaign_id,
                        "campaignName": row.get("campaignName") or row.get("name"),
                        "campaignType": ADS_CAMPAIGN_TYPES[product],
                        "campaignStatus": row.get("campaignStatus") or row.get("state"),
                    },
                )
                if internal_campaign_id is None:
                    continue
                campaign_id_map[external_campaign_id] = internal_campaign_id

            key = (internal_campaign_id, metric_date, *dimension.values())
            metrics = grouped.setdefault(key, {
                "campaign_id": internal_campaign_id, "date": metric_date, **dimension,
                "impressions": 0, "clicks": 0, "cost": Decimal(0),
                "attributed_sales_7d": Decimal(0), "attributed_units_ordered_7d": 0,
                "attributed_orders": 0,
                "attributed_sales_14d": Decimal(0), "attributed_units_ordered_14d": 0, "attributed_orders_14d": 0,
            })
            # SB/SD native figures use the legacy unsuffixed/7d columns.
            # A total requires a measurement from every contributing ad group.
            for name, field, parse in (
                ("attributed_sales_7d", sales_field, self._decimal),
                ("attributed_units_ordered_7d", units_field, self._int_value),
                ("attributed_orders", orders_field, self._int_value),
                ("attributed_sales_14d", "sales14d", self._decimal),
                ("attributed_units_ordered_14d", "unitsSoldClicks14d", self._int_value),
                ("attributed_orders_14d", "purchases14d", self._int_value),
            ):
                if row.get(field) in (None, ""):
                    metrics[name] = None
                elif metrics[name] is not None:
                    metrics[name] += parse(row[field])
            metrics["impressions"] += self._int_value(row.get("impressions"))
            metrics["clicks"] += self._int_value(row.get("clicks"))
            metrics["cost"] += self._decimal(row.get("cost"))

        if has_reportable_rows and product != "sp" and not preserve_unmatched:
            # A complete populated report replaces the entire account/format/date
            # snapshot, including grains withdrawn by Amazon after reattribution.
            # An empty report provides no affirmative evidence to clear old rows.
            model = AdvertisingKeywordMetrics if by_keyword else AdvertisingMetricsByAsin
            campaigns = select(AdvertisingCampaign.id).where(
                AdvertisingCampaign.account_id == account.id,
                func.lower(func.replace(AdvertisingCampaign.campaign_type, "_", "")).in_(
                    [product, ADS_CAMPAIGN_TYPES[product].lower()]),
            )
            # Retain rows that will be updated by the upsert, so it can
            # preserve any historical window omitted by the new report.
            dimensions = (model.keyword, model.match_type) if by_keyword else (model.asin,)
            keys = (model.campaign_id, model.date, *dimensions)
            existing = select(*keys).where(model.campaign_id.in_(campaigns), model.date.between(start_date, end_date))
            if protected_days:
                existing = existing.where(model.date.not_in(protected_days))
            withdrawn = [tuple(key) for key in await self.db.execute(existing) if tuple(key) not in grouped]
            for offset in range(0, len(withdrawn), 500):
                await self.db.execute(delete(model).where(tuple_(*keys).in_(withdrawn[offset:offset + 500])))

        if by_keyword:
            rows = list(grouped.values())
            for start in range(0, len(rows), 500):
                stmt = pg_insert(AdvertisingKeywordMetrics).values(rows[start:start + 500])
                await self.db.execute(stmt.on_conflict_do_update(
                    index_elements=["campaign_id", "date", "keyword", "match_type"],
                    set_=_ads_metric_updates(stmt, AdvertisingKeywordMetrics, rows[start]),
                ))
        else:
            sales_key = "attributed_sales_14d" if _vendor_sp(report_type, account) else "attributed_sales_7d"
            pending = []
            for metrics in grouped.values():
                cost, sales = metrics["cost"], metrics[sales_key] or Decimal(0)
                clicks, impressions = metrics["clicks"], metrics["impressions"]
                pending.append({
                    **metrics, "account_id": account.id,
                    "ctr": self._metric_ratio(Decimal(clicks) * 100, Decimal(impressions)),
                    "cpc": self._metric_ratio(cost, Decimal(clicks)),
                    "acos": self._metric_ratio(cost * 100, sales),
                    "roas": self._metric_ratio(sales, cost),
                })
                if not bulk or len(pending) == ADS_HISTORY_WRITE_ROWS:
                    await self._upsert_advertising_asin_metrics(pending if bulk else pending[0])
                    pending = []
            if pending:
                await self._upsert_advertising_asin_metrics(pending)
        return len(grouped)

    async def sync_advertising(
        self,
        account: AmazonAccount,
        organization=None,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
    ) -> int:
        """Sync advertising campaigns and metrics (SP, SB, SD + ASIN-level)
        over [start_date, end_date], refreshing the trailing reporting window for late conversions."""
        if not account.advertising_refresh_token_encrypted:
            logger.info(
                "Skipping advertising sync for %s: missing refresh token",
                account.account_name,
            )
            return 0

        try:
            client, profile_id = self._create_advertising_api_client(account, organization)
        except AmazonAPIError as exc:
            if exc.error_code in {
                "MISSING_ADVERTISING_CLIENT_CREDENTIALS",
                "MISSING_ADVERTISING_REFRESH_TOKEN",
                "MISSING_ADVERTISING_PROFILE",
            }:
                logger.info("Skipping advertising sync for %s: %s", account.account_name, exc)
                return 0
            raise

        if end_date is None:
            end_date = date.today()
        if start_date is None:
            start_date = end_date - timedelta(days=ADS_REPORT_MAX_WINDOW_DAYS - 1)

        self._ads_deferred.clear()
        report_types = [report for reports in ADS_REPORTS_BY_PRODUCT.values() for report in reports]
        try:
            campaigns = client.list_campaigns(profile_id)
            if campaigns:
                await self._lock_advertising_import(account, profile_id)
            await self._sync_advertising_campaigns(account, campaigns)
            await self.db.flush()

            campaign_id_map = await self._campaign_ids_by_external_id(account)
            metric_count, failed = await self._run_advertising_reports(
                client, profile_id, account, campaign_id_map,
                start_date, end_date, report_types,
            )
        finally:
            client.close()

        if failed and len(failed) == len(report_types) and set(failed) == self._ads_deferred:
            raise AmazonAPIError(
                f"Advertising reports deferred for {account.account_name} "
                f"({start_date}..{end_date}): {', '.join(failed)}",
                error_code="ADS_REPORTS_DEFERRED",
            )
        if failed and len(failed) == len(report_types):
            # Partial failures are tolerable (upserts are idempotent and the
            # next sync re-covers the window); all reports failing means no
            # advertising data landed at all and must surface as a warning.
            raise AmazonAPIError(
                f"All advertising reports failed for {account.account_name} "
                f"({start_date}..{end_date}): {', '.join(failed)}",
                error_code="ADS_ALL_REPORTS_FAILED",
            )

        await self.db.flush()
        logger.info(
            "Synced advertising for %s (%s..%s): %d metric rows%s",
            account.account_name,
            start_date,
            end_date,
            metric_count,
            f", {len(failed)} report(s) failed" if failed else "",
        )
        return metric_count

    async def backfill_advertising_history(self, account: AmazonAccount, organization=None) -> int:
        """Queue missing daily reporting windows without tying up the initial sync."""
        if not account.advertising_refresh_token_encrypted or not account.advertising_profile_id or not account.is_active:
            return 0
        from app.services.ads_history import enqueue_accounts
        return await enqueue_accounts(self.db, [account])

    async def sync_advertising_data(self, account: AmazonAccount, organization=None) -> int:
        """Backward-compatible alias for advertising sync."""
        return await self.sync_advertising(account, organization)
