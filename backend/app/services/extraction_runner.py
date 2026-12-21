"""In-process account sync runner.

Replaces the Celery-based sync pipeline for deployments without Redis.
Follows the same private-engine-per-thread pattern as
`market_research_service.process_report_background` because the shared
asyncpg pool is bound to the FastAPI event loop and cannot be reused
safely from a separate thread/loop.
"""
from __future__ import annotations

import asyncio
from calendar import monthrange
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
import logging
import threading
import time
from typing import Iterable, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.sync_health import classify_sync_exception
from app.db.session import db_url as _db_url
from app.models.amazon_account import (
    AccountType,
    AmazonAccount,
    BackfillStatus,
    SyncStatus,
)
from app.services.data_extraction import DataExtractionService

logger = logging.getLogger(__name__)

# A freshly connected account gets the maximum historical sales window Amazon
# allows so dashboards and forecasts have enough history immediately.
DEFAULT_BACKFILL_MONTHS = 24

# Vendor sales reports reach further back than the seller Sales & Traffic
# report's hard 2-year cap: Amazon serves ~4 years and rejects older ranges as
# prohibited (verified live: 48 months back returned data, 51 months FATALed).
# Windows past the sliding boundary fail per-window and are skipped cleanly.
VENDOR_BACKFILL_MAX_MONTHS = 48

# Prevent the daily full sync and the lighter intraday sales refresh from
# competing for the same Amazon Reports API quota.
_SCHEDULED_SYNC_LOCK = threading.Lock()

# The intraday job gets one child report per account. A temporarily incomplete
# day should yield to other candidates for up to twelve hours. This
# only changes ordering in the scheduler process and never edits report evidence.
_SELLER_CHILD_RETRY_SECONDS = 12 * 60 * 60
_SELLER_CHILD_RETRY_LIMIT = 1024
_seller_child_retry_after: OrderedDict[tuple[UUID, date], float] = OrderedDict()

# Orders API has its own quota, so the hourly orders refresh only needs to
# guard against overlapping with itself, not with the report-based syncs.
_ORDERS_SYNC_LOCK = threading.Lock()

# A backfill thread dies silently if the web process restarts; anything still
# `running` after this long is considered lost and marked as errored.
BACKFILL_STUCK_THRESHOLD_HOURS = 6

# An errored backfill is resumed automatically by the recovery sweep once it
# is at least this old; re-stamping last_backfill_started_at on each attempt
# makes this the natural retry rate limit.
BACKFILL_RESUME_MIN_AGE_HOURS = 1

# Sales gap repair: look this far back for missing daily-total rows (bounded
# per account by its first-ever data point), stay behind Amazon's publish lag,
# and cap re-pulled windows per account per run so one account with a
# long-dead range cannot exhaust the report quota.
SALES_GAP_LOOKBACK_DAYS = 730
SALES_GAP_PUBLISH_LAG_DAYS = 2
SALES_GAP_MAX_WINDOWS_PER_ACCOUNT = 5
VENDOR_GAP_RETRY_DAYS = 7


def _subtract_calendar_months(value: date, months: int) -> date:
    """Shift a date backward by calendar months, preserving the day when possible."""
    year = value.year
    month = value.month - months
    while month <= 0:
        month += 12
        year -= 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def _make_local_session_factory():
    engine = create_async_engine(
        _db_url,
        echo=False,
        pool_size=2,
        max_overflow=1,
    )
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return engine, session_factory


async def _persist_sync_failure_state(account_id: UUID, session_factory, exc: Exception) -> None:
    """Persist failure metadata for in-process syncs, which do not have Celery retries."""
    decision = classify_sync_exception(exc)
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return

        failure_at = datetime.utcnow()
        account.last_sync_failed_at = failure_at
        account.last_sync_heartbeat_at = failure_at
        account.sync_error_message = str(exc)
        account.sync_error_kind = decision.kind
        account.sync_error_code = decision.error_code
        account.sync_status = SyncStatus.ERROR
        await db.commit()


async def _sync_one(account_id: UUID, session_factory) -> None:
    async with session_factory() as db:
        service = DataExtractionService(db)
        try:
            result = await service.sync_account(account_id)
            await db.commit()
            logger.info(
                "In-process sync completed for %s: %s",
                account_id,
                {k: v for k, v in result.items() if k != "status"},
            )
        except Exception as exc:
            try:
                await db.rollback()
            except Exception:
                pass
            await _persist_sync_failure_state(account_id, session_factory, exc)
            logger.exception("In-process sync failed for %s", account_id)


def _run_sync(account_ids: List[UUID]) -> None:
    engine, session_factory = _make_local_session_factory()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for account_id in account_ids:
            loop.run_until_complete(_sync_one(account_id, session_factory))
    finally:
        try:
            loop.run_until_complete(engine.dispose())
        finally:
            loop.close()


def sync_account_in_thread(account_id: UUID) -> None:
    """Fire-and-forget sync of a single account in a daemon thread."""
    thread = threading.Thread(
        target=_run_sync,
        args=([account_id],),
        name=f"sync-{account_id}",
        daemon=True,
    )
    thread.start()


def sync_accounts_in_thread(account_ids: Iterable[UUID]) -> None:
    """Fire-and-forget sync of many accounts in a single daemon thread."""
    ids = list(account_ids)
    if not ids:
        return
    thread = threading.Thread(
        target=_run_sync,
        args=(ids,),
        name=f"sync-batch-{len(ids)}",
        daemon=True,
    )
    thread.start()


# ---------------------------------------------------------------------------
# Initial sync + historical backfill (first connect / on-demand re-backfill)
# ---------------------------------------------------------------------------


def _resolve_backfill_window(
    months: int,
    *,
    max_months: int = DEFAULT_BACKFILL_MONTHS,
    today: Optional[date] = None,
) -> Tuple[date, date]:
    """[start, end] for a backfill ``months`` deep, clamped to ``max_months``
    (sellers are capped at SP-API's 2 years; vendor reports reach further)."""
    end_date = today or date.today()
    earliest = _subtract_calendar_months(end_date, max_months)
    start_date = max(_subtract_calendar_months(end_date, months), earliest)
    return start_date, end_date


async def _mark_backfill_started(
    account_id: UUID, session_factory, start_date: date, end_date: date
) -> None:
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return
        account.last_backfill_status = BackfillStatus.RUNNING.value
        account.last_backfill_started_at = datetime.utcnow()
        account.last_backfill_completed_at = None
        account.last_backfill_records = None
        account.last_backfill_windows_skipped = None
        account.last_backfill_error = None
        account.last_backfill_range_start = start_date
        account.last_backfill_range_end = end_date
        await db.commit()


async def _mark_backfill_failed(account_id: UUID, session_factory, exc: Exception) -> None:
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return
        account.last_backfill_status = BackfillStatus.ERROR.value
        account.last_backfill_completed_at = datetime.utcnow()
        account.last_backfill_error = str(exc)[:2000]
        await db.commit()


async def _mark_backfill_degraded(
    account_id: UUID, session_factory, failed_sources: List[str]
) -> None:
    """Downgrade a finished backfill to PARTIAL when best-effort history
    sources failed, so the UI never reports a complete history it does not
    have. An errored backfill keeps its (more severe) status and message."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None or account.last_backfill_status == BackfillStatus.ERROR.value:
            return
        account.last_backfill_status = BackfillStatus.PARTIAL.value
        account.last_backfill_windows_skipped = (
            account.last_backfill_windows_skipped or 0
        ) + len(failed_sources)
        account.last_backfill_error = (
            f"History sources failed: {', '.join(failed_sources)}"
        )
        await db.commit()


async def _backfill_history_extras(
    account_id: UUID, session_factory, start_date: date, end_date: date
) -> List[str]:
    """Best-effort seller history extras: orders, economics, MFN returns.

    Each source runs in its own session and try/except, so one failure never
    affects the others. Returns the labels that failed, which the caller uses
    to downgrade the backfill status."""
    from app.services.economics_service import EconomicsService

    async def _orders(db, account, organization):
        return await DataExtractionService(db).backfill_orders_history(
            account, organization, start_date=start_date, end_date=end_date
        )

    async def _economics(db, account, organization):
        return await EconomicsService(db).backfill_economics_history(
            account, organization, start_date=start_date, end_date=end_date
        )

    async def _returns(db, account, organization):
        return await DataExtractionService(db).backfill_returns_history(
            account, organization, start_date=start_date, end_date=end_date
        )

    failed: List[str] = []
    for label, runner in (("orders", _orders), ("economics", _economics), ("returns", _returns)):
        async with session_factory() as db:
            result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
            account = result.scalar_one_or_none()
            if account is None:
                return failed
            # Capture before any rollback: the rollback expires ORM attributes
            # and a lazy refresh in the except path raises MissingGreenlet.
            account_name = account.account_name
            try:
                organization = await DataExtractionService(db)._load_organization(account)
                count = await runner(db, account, organization)
                await db.commit()
                logger.info(
                    "History backfill (%s) completed for %s: %d records",
                    label, account_name, count,
                )
            except Exception:
                try:
                    await db.rollback()
                except Exception:
                    pass
                logger.exception("History backfill (%s) failed for %s", label, account_name)
                failed.append(label)
    return failed


async def _backfill_ads_history(account_id: UUID, session_factory) -> List[str]:
    """Queue missing windows for a connected Ads profile independently of sales."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if (
            account is None
            or not account.is_active
            or not account.advertising_refresh_token_encrypted
            or not account.advertising_profile_id
        ):
            return []
        service = DataExtractionService(db)
        try:
            organization = await service._load_organization(account)
            # The queue tracks coverage per report type, including interior
            # holes that a campaign's first and last metric dates cannot show.
            count = await service.backfill_advertising_history(account, organization)
            await db.commit()
            logger.info("Queued %d new advertising history windows for account %s", count, account_id)
            return []
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.exception("Could not queue advertising history for account %s", account_id)
            return ["advertising"]


async def _run_sales_backfill(
    account_id: UUID, session_factory, start_date: date, end_date: date,
    *, vendor_gaps: Optional[List[Tuple[date, date]]] = None,
) -> None:
    """Run the historical sales backfill over [start_date, end_date] and record
    its outcome in the last_backfill_* fields; sellers then get the best-effort
    history extras, which downgrade the status to PARTIAL when they fail. The
    caller must already have stamped the backfill started."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return
        is_vendor = account.account_type == AccountType.VENDOR
        service = DataExtractionService(db)
        try:
            organization = await service._load_organization(account)
            if is_vendor:
                # Restart only missing spans. A four-year recovery should not
                # spend the quota reloading recent complete months after a deploy.
                spans = vendor_gaps if vendor_gaps is not None else [(start_date, end_date)]
                count = skipped = 0
                for index, (first, last) in enumerate(spans):
                    count += await service.backfill_vendor_sales_data(
                        account, organization, start_date=first, end_date=last
                    )
                    skipped += service.backfill_windows_skipped
                    if getattr(service, 'vendor_sales_marketplace_mismatch', False):
                        skipped += len(spans) - index - 1
                        break
            else:
                count = await service.backfill_sales_data(
                    account, organization, start_date=start_date, end_date=end_date
                )
                skipped = service.backfill_windows_skipped
            account.last_backfill_status = (
                BackfillStatus.PARTIAL.value if skipped else BackfillStatus.SUCCESS.value
            )
            account.last_backfill_completed_at = datetime.utcnow()
            account.last_backfill_records = count
            account.last_backfill_windows_skipped = skipped
            account.last_backfill_error = None
            await db.commit()
            logger.info(
                "Historical backfill completed for %s: %d records (%s..%s), %d windows skipped",
                account_id, count, start_date, end_date, skipped,
            )
        except Exception as exc:
            try:
                await db.rollback()
            except Exception:
                pass
            await _mark_backfill_failed(account_id, session_factory, exc)
            logger.exception("Historical sales backfill failed for %s", account_id)
            sales_ok = False
        else:
            sales_ok = True

    failed: List[str] = []
    if sales_ok and not is_vendor:
        failed += await _backfill_history_extras(account_id, session_factory, start_date, end_date)
    # Ads history is independent of the sales window (own API, own lookback
    # caps) and must run even when the sales backfill failed — e.g. ads-only
    # accounts that have no SP-API token at all.
    failed += await _backfill_ads_history(account_id, session_factory)
    if failed:
        await _mark_backfill_degraded(account_id, session_factory, failed)


async def _initial_sync_one(account_id: UUID, backfill_months: int, session_factory) -> None:
    """First-connect pipeline: a full current sync, then a historical backfill.
    Phase 1 stamps account status and fetches current
    inventory/orders/ads/products + recent sales; phase 2 fills older sales
    history for forecasting, plus orders/economics/returns history for sellers.
    The backfill is best-effort and never downgrades a successful sync; its
    outcome is tracked in the last_backfill_* fields."""
    # The window is resolved before phase 1 because vendors get a deeper one
    # than the seller report's 2-year cap allows.
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return
        if account.account_type == AccountType.VENDOR:
            backfill_months = max_months = VENDOR_BACKFILL_MAX_MONTHS
        else:
            max_months = DEFAULT_BACKFILL_MONTHS
    start_date, end_date = _resolve_backfill_window(backfill_months, max_months=max_months)
    # Stamped before phase 1 on purpose: a phase-1 failure used to leave
    # last_backfill_status NULL, and neither recovery sweep ever claims NULL,
    # so the account stayed on the rolling 30-day window forever.
    await _mark_backfill_started(account_id, session_factory, start_date, end_date)

    # Phase 1 — full current sync (also sets sync_status / error state).
    async with session_factory() as db:
        service = DataExtractionService(db)
        try:
            result = await service.sync_account(account_id)
            await db.commit()
            logger.info(
                "Initial sync completed for %s: %s",
                account_id,
                {k: v for k, v in result.items() if k != "status"},
            )
        except Exception as exc:
            try:
                await db.rollback()
            except Exception:
                pass
            await _persist_sync_failure_state(account_id, session_factory, exc)
            await _mark_backfill_failed(account_id, session_factory, exc)
            logger.exception(
                "Initial sync failed for %s; backfill left for the recovery sweep", account_id
            )
            return

    # Phase 2 — historical sales backfill (best-effort; commits per month).
    await _run_sales_backfill(account_id, session_factory, start_date, end_date)


def _run_initial_sync(account_ids: List[UUID], backfill_months: int) -> None:
    engine, session_factory = _make_local_session_factory()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for account_id in account_ids:
            loop.run_until_complete(
                _initial_sync_one(account_id, backfill_months, session_factory)
            )
    finally:
        try:
            loop.run_until_complete(engine.dispose())
        finally:
            loop.close()


def initial_sync_in_thread(
    account_id: UUID, backfill_months: int = DEFAULT_BACKFILL_MONTHS
) -> None:
    """Fire-and-forget first-connect sync + historical backfill in a daemon thread."""
    thread = threading.Thread(
        target=_run_initial_sync,
        args=([account_id], backfill_months),
        name=f"initial-sync-{account_id}",
        daemon=True,
    )
    thread.start()


def initial_sync_accounts_in_thread(
    account_ids: Iterable[UUID], backfill_months: int = DEFAULT_BACKFILL_MONTHS
) -> int:
    """Fire-and-forget sync + historical backfill for many accounts.

    Accounts are processed sequentially in a single daemon thread so a bulk
    backfill of already-connected accounts never runs N report pipelines
    against the same SP-API quota at once. Returns the number scheduled."""
    ids = list(account_ids)
    if not ids:
        return 0
    thread = threading.Thread(
        target=_run_initial_sync,
        args=(ids, backfill_months),
        name=f"initial-sync-batch-{len(ids)}",
        daemon=True,
    )
    thread.start()
    return len(ids)


async def list_active_account_ids(
    db: AsyncSession,
    organization_id: Optional[UUID] = None,
) -> List[UUID]:
    """Return ids of active accounts, optionally scoped to one organization."""
    stmt = select(AmazonAccount.id).where(AmazonAccount.is_active.is_(True))
    if organization_id is not None:
        stmt = stmt.where(AmazonAccount.organization_id == organization_id)
    result = await db.execute(stmt)
    return [row[0] for row in result.all()]


async def list_active_seller_account_ids(db: AsyncSession) -> List[UUID]:
    """Return active seller account ids for the lightweight sales refresh."""
    result = await db.execute(
        select(AmazonAccount.id).where(
            AmazonAccount.is_active.is_(True),
            AmazonAccount.account_type == AccountType.SELLER,
        )
    )
    return [row[0] for row in result.all()]


def _remember_failed_seller_day(account_id: UUID, day: date) -> None:
    key = account_id, day
    _seller_child_retry_after[key] = time.monotonic() + _SELLER_CHILD_RETRY_SECONDS
    _seller_child_retry_after.move_to_end(key)
    if len(_seller_child_retry_after) > _SELLER_CHILD_RETRY_LIMIT:
        _seller_child_retry_after.popitem(last=False)


def _recent_seller_failures(account_id: UUID) -> list[date]:
    # Entries are in expiry order, including days that have failed again.
    now = time.monotonic()
    while _seller_child_retry_after and next(iter(_seller_child_retry_after.values())) <= now:
        _seller_child_retry_after.popitem(last=False)
    return [day for aid, day in _seller_child_retry_after if aid == account_id]


async def _refresh_recent_seller_sales(account_id: UUID, session_factory) -> int:
    """Refresh the rolling seller Sales & Traffic window without a full account sync."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return 0
        # Capture before any rollback: see _with_account.
        account_name = account.account_name

        service = DataExtractionService(db)
        try:
            organization = await service._load_organization(account)
            count = await service.sync_sales_data(account, organization)
            await db.commit()
            # The rolling report contains daily totals, but its ASIN breakdown
            # spans the whole window. Fetch one published day's child detail
            # per refresh and gradually reconcile the recent order estimates.
            from app.models.sales_data import SalesData
            from app.services.data_extraction import DAILY_TOTAL_ASIN
            from app.services.seller_product_reports import current_seller_day
            settled = date.today() - timedelta(days=SALES_GAP_PUBLISH_LAG_DAYS)
            revised = SalesData.asin_report_at.is_not(None) & ~current_seller_day(SalesData)
            recent_failures = _recent_seller_failures(account_id)
            priority = [revised.desc(), SalesData.date.desc()]
            if recent_failures:
                # Retry immediately if there is no other day to reconcile.
                priority.insert(0, SalesData.date.in_(recent_failures).asc())
            day = await db.scalar(select(SalesData.date).where(
                SalesData.account_id == account.id, SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date.between(settled - timedelta(days=90), settled),
                ~current_seller_day(SalesData) |
                (func.date(SalesData.asin_report_at) < SalesData.date + SALES_GAP_PUBLISH_LAG_DAYS),
            ).order_by(*priority).limit(1))
            if day is not None:
                try:
                    count += await service.sync_sales_data(account, organization, day, day)
                    await db.commit()
                    _seller_child_retry_after.pop((account_id, day), None)
                except Exception:
                    await db.rollback()
                    _remember_failed_seller_day(account_id, day)
                    logger.exception("Seller child-ASIN refresh failed for %s on %s", account_name, day)
            logger.info(
                "Recent seller sales refresh completed for %s: %d records",
                account_name,
                count,
            )
            return count
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.exception("Recent seller sales refresh failed for %s", account_name)
            return 0


def run_recent_seller_sales_sync_all() -> dict:
    """Refresh recent seller sales several times daily as Amazon publishes them."""
    if not _SCHEDULED_SYNC_LOCK.acquire(blocking=False):
        logger.info("Recent seller sales refresh skipped: another scheduled sync is running")
        return {"status": "skipped", "accounts": 0, "records": 0}

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                return await list_active_seller_account_ids(db)

        account_ids = loop.run_until_complete(_collect())
        logger.info("Recent seller sales refresh: starting %d accounts", len(account_ids))
        records = 0
        for account_id in account_ids:
            records += loop.run_until_complete(
                _refresh_recent_seller_sales(account_id, session_factory)
            )
        logger.info(
            "Recent seller sales refresh: finished %d accounts, %d records",
            len(account_ids),
            records,
        )
        return {"status": "success", "accounts": len(account_ids), "records": records}
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()
            _SCHEDULED_SYNC_LOCK.release()


# ---------------------------------------------------------------------------
# Backfill recovery sweep
# ---------------------------------------------------------------------------


async def _recover_stuck_backfills(session_factory) -> int:
    """Mark backfills stuck in `running` (dead thread after a restart) as errored."""
    cutoff = datetime.utcnow() - timedelta(hours=BACKFILL_STUCK_THRESHOLD_HOURS)
    async with session_factory() as db:
        result = await db.execute(
            select(AmazonAccount).where(
                AmazonAccount.last_backfill_status == BackfillStatus.RUNNING.value,
                AmazonAccount.last_backfill_started_at < cutoff,
            )
        )
        accounts = result.scalars().all()
        for account in accounts:
            account.last_backfill_status = BackfillStatus.ERROR.value
            account.last_backfill_completed_at = datetime.utcnow()
            account.last_backfill_error = (
                f"Backfill did not report completion within "
                f"{BACKFILL_STUCK_THRESHOLD_HOURS}h; it was likely interrupted by a "
                f"process restart. It will be resumed automatically."
            )
        await db.commit()
        return len(accounts)


async def _claim_resumable_backfills(session_factory) -> List[UUID]:
    """Claim errored backfills that are due for an automatic resume.

    Claiming re-marks them as running and re-stamps last_backfill_started_at,
    so a resume that dies is re-claimed by a later sweep and retries are
    naturally rate-limited to one per BACKFILL_RESUME_MIN_AGE_HOURS."""
    cutoff = datetime.utcnow() - timedelta(hours=BACKFILL_RESUME_MIN_AGE_HOURS)
    async with session_factory() as db:
        result = await db.execute(
            select(AmazonAccount).where(
                AmazonAccount.is_active.is_(True),
                AmazonAccount.last_backfill_status == BackfillStatus.ERROR.value,
                AmazonAccount.last_backfill_started_at < cutoff,
                AmazonAccount.last_backfill_range_start.is_not(None),
                AmazonAccount.last_backfill_range_end.is_not(None),
            )
        )
        accounts = result.scalars().all()
        for account in accounts:
            account.last_backfill_status = BackfillStatus.RUNNING.value
            account.last_backfill_started_at = datetime.utcnow()
            account.last_backfill_completed_at = None
        await db.commit()
        return [account.id for account in accounts]


async def _resume_backfill_one(account_id: UUID, session_factory) -> None:
    """Resume missing Vendor shipment spans or the Seller range from the first gap."""
    from app.models.sales_data import SalesData
    from app.services.data_extraction import DAILY_TOTAL_ASIN, VENDOR_REPORT_LAG_DAYS

    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return
        account_name = account.account_name
        range_start = account.last_backfill_range_start
        range_end = account.last_backfill_range_end

        # Stay behind the publish lag so trailing not-yet-published days are
        # not treated as holes (that would re-pull the tail window every hour).
        lag_days = (
            VENDOR_REPORT_LAG_DAYS
            if account.account_type == AccountType.VENDOR
            else SALES_GAP_PUBLISH_LAG_DAYS
        )
        detect_end = min(range_end, date.today() - timedelta(days=lag_days))

        missing: List[Tuple[date, date]] = []
        vendor = account.account_type == AccountType.VENDOR
        if range_start <= detect_end:
            query = select(SalesData.date).where(
                SalesData.account_id == account.id,
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date >= range_start,
                SalesData.date <= detect_end,
            )
            if vendor:
                query = query.where(SalesData.shipped_units.is_not(None), SalesData.shipped_revenue.is_not(None))
            rows = await db.execute(query)
            existing = {row[0] for row in rows.all()}
            missing = _missing_date_windows(existing, range_start, detect_end)

        if not missing:
            account.last_backfill_status = BackfillStatus.SUCCESS.value
            account.last_backfill_completed_at = datetime.utcnow()
            account.last_backfill_error = None
            await db.commit()
            logger.info(
                "Backfill resume for %s: no missing dates in %s..%s, marked success",
                account_name, range_start, detect_end,
            )
            resume_start = None
        else:
            resume_start = min(start for start, _ in missing)

    if resume_start is None:
        # Sales are whole, but ads keep their own retention and their own
        # holes, and the sales gap repair never touches them.
        failed = await _backfill_ads_history(account_id, session_factory)
        if failed:
            await _mark_backfill_degraded(account_id, session_factory, failed)
        return

    logger.info(
        "Resuming backfill for %s from %s (recorded range %s..%s)",
        account_name, resume_start, range_start, range_end,
    )
    await _run_sales_backfill(account_id, session_factory, resume_start, range_end,
                              vendor_gaps=missing if vendor else None)


def _run_backfill_resume(account_ids: List[UUID]) -> None:
    engine, session_factory = _make_local_session_factory()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for account_id in account_ids:
            try:
                loop.run_until_complete(_resume_backfill_one(account_id, session_factory))
            except Exception:
                logger.exception("Backfill resume failed for %s", account_id)
    finally:
        try:
            loop.run_until_complete(engine.dispose())
        finally:
            loop.close()


def run_backfill_recovery_sweep() -> dict:
    """Entrypoint for the scheduler: recover backfills lost to process restarts
    and resume errored ones from their first missing date."""
    engine, session_factory = _make_local_session_factory()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        recovered = loop.run_until_complete(_recover_stuck_backfills(session_factory))
        if recovered:
            logger.warning("Backfill recovery sweep: marked %d stuck backfill(s) as error", recovered)
        resumable = loop.run_until_complete(_claim_resumable_backfills(session_factory))
        if resumable:
            logger.info("Backfill recovery sweep: resuming %d backfill(s)", len(resumable))
            thread = threading.Thread(
                target=_run_backfill_resume,
                args=(resumable,),
                name=f"backfill-resume-{len(resumable)}",
                daemon=True,
            )
            thread.start()
        return {"status": "success", "recovered": recovered, "resumed": len(resumable)}
    finally:
        try:
            loop.run_until_complete(engine.dispose())
        finally:
            loop.close()


def run_brand_analysis_recovery() -> dict:
    """Scheduler entrypoint: finalize brand-analysis jobs whose in-process
    thread was lost to a web-process restart (deploy mid-run).

    Uses a dedicated local engine — never the live app's shared engine — so it
    is safe to run inside the API process from the in-process scheduler.
    """
    from workers.tasks.brand_analysis import _recover_stuck_jobs

    engine, session_factory = _make_local_session_factory()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        result = loop.run_until_complete(_recover_stuck_jobs(session_factory))
        if result.get("failed") or result.get("cancelled"):
            logger.warning(
                "Brand analysis recovery: finalized %d failed, %d cancelled",
                result.get("failed", 0),
                result.get("cancelled", 0),
            )
        return result
    finally:
        try:
            loop.run_until_complete(engine.dispose())
        finally:
            loop.close()


# ---------------------------------------------------------------------------
# Sales gap detection + repair
# ---------------------------------------------------------------------------


def _missing_date_windows(
    existing: Set[date], start: date, end: date
) -> List[Tuple[date, date]]:
    """Group dates in [start, end] absent from ``existing`` into contiguous
    windows, most recent first (recent gaps matter more and the per-run window
    cap must not starve them behind an old unfixable range)."""
    windows: List[Tuple[date, date]] = []
    window_start: Optional[date] = None
    current = start
    while current <= end:
        if current not in existing:
            if window_start is None:
                window_start = current
        elif window_start is not None:
            windows.append((window_start, current - timedelta(days=1)))
            window_start = None
        current += timedelta(days=1)
    if window_start is not None:
        windows.append((window_start, end))
    windows.reverse()
    return windows


def _anchored_vendor_windows(first, last, shipments, existing, blocked, recent, start, end):
    """Include observed neighbors when Amazon returned an empty sparse interval."""
    from app.services.data_extraction import VENDOR_DAY_WINDOW_MAX_DAYS

    reach = timedelta(days=VENDOR_DAY_WINDOW_MAX_DAYS - 1)
    one = timedelta(days=1)
    before = max((d for d in shipments if first - reach <= d < first), default=None)
    after = min((d for d in shipments if last < d <= last + reach), default=None)
    # At most one attempt from either side. Use the closest shipment first
    # so a single request can cover as many missing dates as possible.
    anchors = sorted(
        (day for day in (after, before) if day is not None),
        key=lambda d: min(abs(first - d), abs(last - d)),
    )
    if not anchors and last - first < reach:
        # A wider DAY report can contain explicit totals even when every
        # neighboring shipment was zero. Both candidates span the whole gap,
        # so the first eligible window ends the search. Prefer earlier days.
        anchors = [day for day in (last - reach, first + reach) if start <= day <= end]
    for day in anchors:
        if first > last:
            break
        if day < first:
            left, right = day, min(last, day + reach)
        else:
            left, right = max(first, day - reach), day
        days = {left + timedelta(days=n) for n in range((right - left).days + 1)}
        if (left, right) in recent or days & blocked:
            continue
        # Do not bridge another gap, even if a shipment is nearby.
        if any(not first <= d <= last for d in days - existing):
            continue
        blocked.update(days)
        yield left, right
        if day < first:
            first = right + one
        else:
            last = left - one


async def _vendor_gap_windows(db, account, existing, shipments, start, end):
    """Leave pending reports to receipt recovery and pace repeat requests for the same gap."""
    from app.models.vendor_sales_report import PENDING_SALES_STATUSES, VendorSalesReportRequest as Receipt
    from app.services.data_extraction import VENDOR_DAY_WINDOW_MAX_DAYS

    retry_after = datetime.now(timezone.utc) - timedelta(days=VENDOR_GAP_RETRY_DAYS)
    receipts = await db.execute(select(
        Receipt.start_date, Receipt.end_date, Receipt.status, Receipt.last_error_code,
    ).where(
        Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
        Receipt.report_period == "DAY", Receipt.retired_by_candidate_id.is_(None),
        Receipt.start_date <= end, Receipt.end_date >= start,
        or_(Receipt.status.in_(PENDING_SALES_STATUSES), Receipt.requested_at >= retry_after),
    ))
    covered = set(existing)
    deferred = set()
    incomplete = set()
    recent = set()
    blocked = set()
    for first, last, status, code in receipts.all():
        recent.add((first, last))
        if status in PENDING_SALES_STATUSES:
            day = max(first, start)
            while day <= min(end, last):
                covered.add(day)
                blocked.add(day)
                day += timedelta(days=1)
        elif code != "VENDOR_SOURCING_ONLY" and (status == "failed" or code == "VENDOR_SALES_INCOMPLETE"):
            # A larger partial report may still be repaired by a narrower request.
            deferred.add((first, last))
            if code == "VENDOR_SALES_INCOMPLETE":
                incomplete.add((first, last))

    windows = []
    for first, last in _missing_date_windows(covered, start, end):
        while last >= first:
            left = max(first, last - timedelta(days=VENDOR_DAY_WINDOW_MAX_DAYS - 1))
            if (left, last) in incomplete:
                # Only bridge observed days. Other gaps get their own quota
                # and no request crosses a pending or already planned window.
                windows.extend(_anchored_vendor_windows(left, last, shipments, existing, blocked, recent, start, end))
            elif (left, last) not in deferred:
                windows.append((left, last))
            last = left - timedelta(days=1)
    return windows


async def _repair_sales_gaps_one(account_id: UUID, session_factory) -> int:
    """Find and re-pull missing daily-total sales dates for one account."""
    from app.models.sales_data import SalesData
    from app.services.data_extraction import DAILY_TOTAL_ASIN, VENDOR_MARKETPLACE_MISMATCH, VENDOR_REPORT_LAG_DAYS
    from app.core.exceptions import AmazonAPIError

    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return 0

        is_vendor = account.account_type == AccountType.VENDOR
        if is_vendor:
            from app.core.amazon.sp_api_client import resolve_marketplace

            if (not account.is_active or not account.sp_api_refresh_token_encrypted
                    or account.sync_error_code == VENDOR_MARKETPLACE_MISMATCH
                    or resolve_marketplace(account.marketplace_country).marketplace_id != account.marketplace_id):
                logger.warning("Skipping Vendor gap repair without a matching active grant for %s", account_id)
                return 0
        lag_days = VENDOR_REPORT_LAG_DAYS if is_vendor else SALES_GAP_PUBLISH_LAG_DAYS
        end = date.today() - timedelta(days=lag_days)
        start = date.today() - timedelta(days=SALES_GAP_LOOKBACK_DAYS)

        first_row = await db.execute(
            select(func.min(SalesData.date)).where(
                SalesData.account_id == account.id,
                SalesData.asin == DAILY_TOTAL_ASIN,
            )
        )
        earliest = first_row.scalar()
        if earliest is None:
            # No sales history at all: that is the backfill's job, not a gap.
            return 0
        # Never probe before the account's first-ever data point: Amazon has
        # nothing there, and unfillable windows would burn the nightly quota.
        start = max(start, earliest)

        observed = select(SalesData.date).where(
            SalesData.account_id == account.id,
            SalesData.asin == DAILY_TOTAL_ASIN,
            SalesData.date.between(start, end),
        )
        if is_vendor:
            # A MANUFACTURING total says nothing about SOURCING shipments.
            # Amazon's explicit zero is a complete observation.
            observed = observed.add_columns(SalesData.shipped_units > 0).where(
                SalesData.shipped_revenue.is_not(None), SalesData.shipped_units.is_not(None),
            )
        rows = (await db.execute(observed)).all()
        existing = {row[0] for row in rows}

        if is_vendor:
            shipments = {day for day, positive in rows if positive and start <= day <= end}
            windows = await _vendor_gap_windows(db, account, existing, shipments, start, end)
        else:
            windows = _missing_date_windows(existing, start, end)
        if not windows:
            return 0
        if len(windows) > SALES_GAP_MAX_WINDOWS_PER_ACCOUNT:
            logger.info(
                "Sales gap repair for %s: %d windows found, repairing the %d most recent",
                account.account_name, len(windows), SALES_GAP_MAX_WINDOWS_PER_ACCOUNT,
            )
            windows = windows[:SALES_GAP_MAX_WINDOWS_PER_ACCOUNT]

        service = DataExtractionService(db)
        organization = await service._load_organization(account)
        repaired = 0
        for window_start, window_end in windows:
            try:
                if is_vendor:
                    # Check once. Accepted documents are picked up by the 15-minute
                    # recovery job, without holding the scheduler through long polls.
                    count = await service.sync_vendor_sales_data(
                        account, organization,
                        start_date=window_start, end_date=window_end,
                        wait_for_reports=False,
                    )
                    if service.vendor_sales_marketplace_mismatch:
                        logger.warning("Vendor gap repair stopped after marketplace rejection for %s", account_id)
                        break
                else:
                    count = await service.sync_sales_data(
                        account, organization, window_start, window_end
                    )
            except AmazonAPIError as exc:
                # Report failures happen before any rows are written; skip the
                # window without a rollback (a rollback would expire the loaded
                # account/organization and break the remaining windows).
                logger.warning(
                    "Sales gap repair window %s..%s failed for %s: %s",
                    window_start, window_end, account.account_name, exc,
                )
                if is_vendor and exc.error_code == VENDOR_MARKETPLACE_MISMATCH:
                    break
                continue
            await db.commit()
            repaired += count
            logger.info(
                "Sales gap checked for %s: %s..%s (%d records)",
                account.account_name, window_start, window_end, count,
            )
        return repaired


def run_sales_gap_repair_all() -> dict:
    """Entrypoint for the scheduler: re-pull missing sales dates per account."""
    if not _SCHEDULED_SYNC_LOCK.acquire(blocking=False):
        logger.info("Sales gap repair skipped: another scheduled sync is running")
        return {"status": "skipped", "accounts": 0, "records": 0}

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                return await list_active_account_ids(db)

        account_ids = loop.run_until_complete(_collect())
        records = 0
        for account_id in account_ids:
            try:
                records += loop.run_until_complete(
                    _repair_sales_gaps_one(account_id, session_factory)
                )
            except Exception:
                logger.exception("Sales gap repair failed for %s", account_id)
        logger.info(
            "Sales gap repair: finished %d accounts, %d records repaired",
            len(account_ids), records,
        )
        return {"status": "success", "accounts": len(account_ids), "records": records}
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()
            _SCHEDULED_SYNC_LOCK.release()


# ---------------------------------------------------------------------------
# Hourly incremental orders refresh (near-real-time "today" metrics)
# ---------------------------------------------------------------------------


async def _refresh_recent_orders(account_id: UUID, session_factory) -> int:
    """Incrementally sync recent orders for one seller account."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None or account.account_type == AccountType.VENDOR:
            return 0
        # Capture before any rollback: see _with_account.
        account_name = account.account_name

        service = DataExtractionService(db)
        try:
            organization = await service._load_organization(account)
            count = await service.sync_orders(account, organization)
            await db.commit()
            return count
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.exception("Recent orders refresh failed for %s", account_name)
            return 0


def run_recent_orders_sync_all() -> dict:
    """Entrypoint for the scheduler: hourly incremental orders pull for sellers.

    Uses the Orders API (separate quota from the Reports API), so it only
    guards against overlapping with itself. Overlap with the daily full sync is
    harmless: orders are upserted by amazon_order_id."""
    if not _ORDERS_SYNC_LOCK.acquire(blocking=False):
        logger.info("Recent orders refresh skipped: previous run still in progress")
        return {"status": "skipped", "accounts": 0, "records": 0}

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                return await list_active_seller_account_ids(db)

        account_ids = loop.run_until_complete(_collect())
        records = 0
        for account_id in account_ids:
            records += loop.run_until_complete(
                _refresh_recent_orders(account_id, session_factory)
            )
        logger.info(
            "Recent orders refresh: finished %d accounts, %d records",
            len(account_ids), records,
        )
        return {"status": "success", "accounts": len(account_ids), "records": records}
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()
            _ORDERS_SYNC_LOCK.release()


# ---------------------------------------------------------------------------
# New data sources: economics, market snapshots, brand search terms,
# listing quality
# ---------------------------------------------------------------------------


def _run_seller_job(label: str, per_account, lock: Optional[threading.Lock] = None) -> dict:
    """Run an async per-account job for every active seller account.

    Same engine/loop lifecycle as the other scheduled entrypoints. When a lock
    is given (jobs on the shared Reports API quota) a busy lock skips the run."""
    return _run_per_account_job(label, per_account, list_active_seller_account_ids, lock)


def run_for_all_accounts(label: str, per_account, lock: Optional[threading.Lock] = None) -> dict:
    """Like ``_run_seller_job`` for every active account, Seller and Vendor."""
    return _run_per_account_job(label, per_account, list_active_account_ids, lock)


def _run_per_account_job(
    label: str, per_account, list_account_ids, lock: Optional[threading.Lock] = None
) -> dict:
    """Run ``per_account(account_id, session_factory)`` for each id from ``list_account_ids(db)``.

    A failing account is logged and the loop continues."""
    if lock is not None and not lock.acquire(blocking=False):
        logger.info("%s skipped: another scheduled sync is running", label)
        return {"status": "skipped", "accounts": 0, "records": 0}

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                return await list_account_ids(db)

        account_ids = loop.run_until_complete(_collect())
        records = 0
        for account_id in account_ids:
            try:
                records += loop.run_until_complete(per_account(account_id, session_factory))
            except Exception:
                logger.exception("%s failed for %s", label, account_id)
        logger.info("%s: finished %d accounts, %d records", label, len(account_ids), records)
        return {"status": "success", "accounts": len(account_ids), "records": records}
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()
            if lock is not None:
                lock.release()


async def _with_account(account_id: UUID, session_factory, runner) -> int:
    """Load the account, run `runner(db, account)`, commit; 0 on failure."""
    async with session_factory() as db:
        result = await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id))
        account = result.scalar_one_or_none()
        if account is None:
            return 0
        # Capture before any rollback: the rollback expires ORM attributes and a
        # lazy refresh in the except path raises MissingGreenlet.
        account_name = account.account_name
        try:
            count = await runner(db, account)
            await db.commit()
            return count
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.exception("Per-account job failed for %s", account_name)
            return 0


async def _resume_seller_returns(db, account):
    """Pick up reports completed after the daily job, without creating any new request."""
    from app.services.return_history import sync_window
    from app.services.seller_return_reports import SellerReturnReports, REPORTS

    if (not account.is_active or not account.sp_api_refresh_token_encrypted or
            account.account_type != AccountType.SELLER or account.sync_status == SyncStatus.SYNCING):
        return 0
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    start = end - timedelta(days=29)
    service = DataExtractionService(db)
    client = service._create_sp_api_client(account, await service._load_organization(account))
    queue = await asyncio.to_thread(SellerReturnReports, client, account)
    # fetch() would submit an absent channel. Only use matching terminal reports.
    statuses = [(queue.find(s, start, end)[0] or {}).get("processingStatus") for s in REPORTS]
    if "DONE" not in statuses or not set(statuses) <= {"DONE", "CANCELLED", "FATAL"}:
        return 0
    count, complete = await sync_window(service, account, client, start, end, queue=queue)
    if complete and account.last_sync_started_at:
        current = await db.scalar(select(AmazonAccount).where(
            AmazonAccount.id == account.id, AmazonAccount.is_active.is_(True),
            AmazonAccount.last_sync_started_at == account.last_sync_started_at,
            AmazonAccount.sync_status == SyncStatus.SUCCESS, AmazonAccount.sync_error_kind == "warning",
        ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if current is not None:
            _clear_recovered_returns_warning(current)
    return count


def _clear_recovered_returns_warning(account):
    from app.services.data_extraction import catalog_warning_code

    entries = (account.sync_error_message or "").split(" | ")
    prefix = f"Returns sync warning for {account.account_name}: "
    resolved = {
        "Seller returns incomplete. Amazon has not verified both channels.",
        prefix + "Seller returns pending at Amazon", prefix + "No verifiable Seller return reports",
    }
    left = [entry for entry in entries if entry not in resolved]
    if entries == left:
        return
    account.sync_error_message = " | ".join(left) or None
    if not left:
        account.sync_error_code = account.sync_error_kind = None
    elif entries[0] in resolved:
        account.sync_error_code = catalog_warning_code(left[0]) or "SYNC_WARNING"
        if left[0].startswith(f"Advertising sync warning for {account.account_name}: Advertising reports deferred"):
            account.sync_error_code = "ADS_REPORTS_DEFERRED"
        elif left[0].startswith(f"Advertising sync warning for {account.account_name}: All advertising reports failed"):
            account.sync_error_code = "ADS_ALL_REPORTS_FAILED"


def run_pending_seller_returns():
    async def candidates(db):
        from app.services.history_evidence import HistoryEvidence as Evidence, utc

        today = utc(datetime.now(timezone.utc).date())
        # A seller with only one verified channel may have a cancelled report on
        # the other. Check once per day, always retaining the missing coverage.
        verified = select(func.count(func.distinct(Evidence.source))).where(
            Evidence.account_id == AmazonAccount.id, Evidence.source.in_(("fba", "mfn")),
            Evidence.start_at <= today - timedelta(days=30), Evidence.end_at >= today,
        ).correlate(AmazonAccount).scalar_subquery()
        return list(await db.scalars(select(AmazonAccount.id).where(
            AmazonAccount.account_type == AccountType.SELLER, AmazonAccount.is_active.is_(True),
            AmazonAccount.sp_api_refresh_token_encrypted != "", AmazonAccount.sync_status != SyncStatus.SYNCING,
            AmazonAccount.last_sync_started_at >= today, verified < 2,
        )))

    async def resume(account_id, session_factory):
        return await _with_account(account_id, session_factory, _resume_seller_returns)

    return _run_per_account_job("Seller returns recovery", resume, candidates)


async def list_pending_advertising_account_ids(db: AsyncSession) -> List[UUID]:
    from app.config import settings
    from app.models.advertising import AdvertisingReportRequest, AdvertisingReportRetry as Retry

    profile = func.coalesce(func.nullif(AmazonAccount.advertising_profile_id, ""), settings.AMAZON_ADS_PROFILE_ID)
    pending = select(AdvertisingReportRequest.id).where(
        AdvertisingReportRequest.account_id == AmazonAccount.id,
        AdvertisingReportRequest.profile_id == profile,
        AdvertisingReportRequest.status == "pending",
    ).exists()
    due = select(Retry.account_id).where(
        Retry.account_id == AmazonAccount.id, Retry.profile_id == profile, Retry.retry_at <= func.now(),
    ).exists()
    return list(await db.scalars(select(AmazonAccount.id).where(
        AmazonAccount.is_active.is_(True),
        AmazonAccount.advertising_refresh_token_encrypted != "",
        or_(pending, due),
    ).order_by(select(func.min(Retry.retry_at)).where(
        Retry.account_id == AmazonAccount.id, Retry.profile_id == profile,
    ).correlate(AmazonAccount).scalar_subquery().asc().nulls_last(), AmazonAccount.id)))


def run_pending_advertising_reports() -> dict:
    """Collect delayed reports from Amazon for active accounts with outstanding requests."""

    async def resume(db, account):
        service = DataExtractionService(db)
        organization = await service._load_organization(account)
        return await service.resume_advertising_reports(account, organization)

    async def resume_one(account_id, session_factory):
        return await _with_account(account_id, session_factory, resume)

    return _run_per_account_job("Advertising report recovery", resume_one, list_pending_advertising_account_ids)


async def list_pending_vendor_inventory_account_ids(db: AsyncSession, *, limit: int = 10) -> List[UUID]:
    from app.models.vendor_inventory_report import VendorInventoryReportRequest as Receipt
    from app.services.vendor_inventory_receipts import due_inventory_requests

    due = func.coalesce(Receipt.poll_after, Receipt.requested_at)
    return list(await db.scalars(
        select(AmazonAccount.id).join(Receipt, Receipt.account_id == AmazonAccount.id).where(
            AmazonAccount.is_active.is_(True),
            AmazonAccount.account_type == AccountType.VENDOR,
            AmazonAccount.sp_api_refresh_token_encrypted != "",
            Receipt.marketplace_id == AmazonAccount.marketplace_id,
            due_inventory_requests(),
        ).group_by(AmazonAccount.id).order_by(func.min(due), AmazonAccount.id).limit(limit)
    ))


def run_pending_vendor_inventory_reports() -> dict:
    """Poll one stored ID or retry one unpublished week per account without awaiting generation."""
    from app.services.vendor_inventory_receipts import VendorInventoryReceipts

    async def resume(db, account):
        if (not account.is_active or account.account_type != AccountType.VENDOR
                or not account.sp_api_refresh_token_encrypted):
            return 0
        service = DataExtractionService(db)
        return await VendorInventoryReceipts(service).resume(account, await service._load_organization(account))

    async def resume_one(account_id, session_factory):
        return await _with_account(account_id, session_factory, resume)

    return _run_per_account_job("Vendor inventory report recovery", resume_one, list_pending_vendor_inventory_account_ids)


async def list_pending_vendor_sales_account_ids(db: AsyncSession, *, limit: int = 20) -> List[UUID]:
    """Discover pending Vendor sales requests across reporting windows and organizations."""
    from app.models.vendor_sales_report import PENDING_SALES_STATUSES, VendorSalesReportRequest as Receipt

    oldest_check = func.min(func.coalesce(Receipt.last_checked_at, Receipt.requested_at))
    query = (
        select(AmazonAccount.id)
        .join(Receipt, Receipt.account_id == AmazonAccount.id)
        .where(
            AmazonAccount.is_active.is_(True),
            AmazonAccount.account_type == AccountType.VENDOR,
            AmazonAccount.sp_api_refresh_token_encrypted != "",
            Receipt.marketplace_id == AmazonAccount.marketplace_id,
            Receipt.retired_by_candidate_id.is_(None),
            Receipt.report_period == "DAY",
            Receipt.status.in_(PENDING_SALES_STATUSES),
            or_(Receipt.poll_lease_until.is_(None), Receipt.poll_lease_until <= func.now()),
        )
        .group_by(AmazonAccount.id)
        .order_by(oldest_check, AmazonAccount.id)
        .limit(limit)
    )
    return list(await db.scalars(query))


def run_pending_vendor_sales_reports() -> dict:
    """Check stored Vendor report IDs once, independently of the daily sync."""
    async def resume(db, account):
        if (not account.is_active or account.account_type != AccountType.VENDOR
                or not account.sp_api_refresh_token_encrypted):
            return 0
        service = DataExtractionService(db)
        organization = await service._load_organization(account)
        return await service.resume_vendor_sales_reports(account, organization, limit=4)

    async def resume_one(account_id, session_factory):
        return await _with_account(account_id, session_factory, resume)

    return _run_per_account_job("Vendor sales report recovery", resume_one, list_pending_vendor_sales_account_ids)


async def _sync_economics_one(account_id: UUID, session_factory) -> int:
    from app.services.economics_service import EconomicsService

    async def _run(db, account):
        service = EconomicsService(db)
        organization = await DataExtractionService(db)._load_organization(account)
        return await service.sync_asin_economics(account, organization)

    return await _with_account(account_id, session_factory, _run)


async def _snapshot_market_one(account_id: UUID, session_factory) -> int:
    from app.services.market_snapshot_service import MarketSnapshotService

    async def _run(db, account):
        service = MarketSnapshotService(db)
        organization = await DataExtractionService(db)._load_organization(account)
        result = await service.snapshot_account(account, organization)
        return result["prices"] + result["fees"]

    return await _with_account(account_id, session_factory, _run)


def run_asin_economics_sync_all() -> dict:
    """Daily Data Kiosk economics pull (Data Kiosk quota, no report lock)."""
    return _run_seller_job("ASIN economics sync", _sync_economics_one)


def run_market_snapshot_all() -> dict:
    """Daily fee-estimate + price/Buy Box snapshots (Pricing/Fees quotas)."""
    return _run_seller_job("Market snapshot", _snapshot_market_one)


def run_brand_search_terms_sync_all() -> dict:
    """Keep the shared Reports quota lock, including during catch-up runs."""
    from app.services.brand_search_sync import sync_week

    if not _SCHEDULED_SYNC_LOCK.acquire(blocking=False):
        logger.info("Brand search terms deferred to next recovery slot: reports busy")
        return {"status": "skipped", "accounts": 0, "records": 0}
    try:
        return asyncio.run(sync_week())
    finally:
        _SCHEDULED_SYNC_LOCK.release()


async def _sync_competitors_org(org_id: UUID, session_factory) -> int:
    from app.services.competitor_tracking_service import CompetitorTrackingService

    async with session_factory() as db:
        try:
            count = await CompetitorTrackingService(db).sync_organization(org_id)
            await db.commit()
            return count
        except Exception:
            try:
                await db.rollback()
            except Exception:
                pass
            logger.exception("Competitor tracking sync failed for org %s", org_id)
            return 0


def run_competitor_tracking_all() -> dict:
    """Daily tracked-competitor snapshots (Catalog/Pricing quotas, no report lock)."""
    from app.models.competitor import Competitor

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                result = await db.execute(
                    select(Competitor.organization_id)
                    .where(Competitor.is_tracking.is_(True))
                    .distinct()
                )
                return [row[0] for row in result.all()]

        org_ids = loop.run_until_complete(_collect())
        records = 0
        for org_id in org_ids:
            records += loop.run_until_complete(_sync_competitors_org(org_id, session_factory))
        logger.info(
            "Competitor tracking: finished %d organizations, %d competitors updated",
            len(org_ids), records,
        )
        return {"status": "success", "organizations": len(org_ids), "records": records}
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()


def run_daily_sync_all() -> None:
    """Entrypoint for the scheduler: sync every active account once."""
    if not _SCHEDULED_SYNC_LOCK.acquire(blocking=False):
        logger.info("Daily sync skipped: another scheduled sync is running")
        return

    engine = None
    loop = None
    try:
        engine, session_factory = _make_local_session_factory()
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def _collect() -> List[UUID]:
            async with session_factory() as db:
                return await list_active_account_ids(db)

        account_ids = loop.run_until_complete(_collect())
        if not account_ids:
            logger.info("Daily sync: no active accounts")
            return
        logger.info("Daily sync: starting %d accounts", len(account_ids))
        for account_id in account_ids:
            loop.run_until_complete(_sync_one(account_id, session_factory))
        logger.info("Daily sync: finished")
    finally:
        try:
            if loop is not None and engine is not None:
                loop.run_until_complete(engine.dispose())
        finally:
            if loop is not None:
                loop.close()
            _SCHEDULED_SYNC_LOCK.release()
