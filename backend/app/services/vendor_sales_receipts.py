"""Durable delivery of official Vendor Sales documents."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, or_, select, update

from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount, SyncStatus
from app.models.sales_data import SalesData
from app.models.vendor_sales_report import (
    PENDING_SALES_STATUSES, RETURN_EVIDENCE_STATUSES, RETURN_EVIDENCE_STATUS, RETURN_REPLAY_STATUS,
    VendorSalesReportRequest as Receipt,
)
from app.services.data_extraction import (
    DAILY_TOTAL_ASIN, VENDOR_PENDING_MESSAGE, VENDOR_REPORT_LAG_DAYS, VENDOR_SYNC_DEFAULT_DAYS,
    VENDOR_INVENTORY_DELAY, VENDOR_INVENTORY_PENDING_MESSAGE, VENDOR_MARKETPLACE_MISMATCH,
    _day_windows, _requires_sourcing_view, catalog_warning_code,
)


def _now():
    return datetime.now(timezone.utc)


async def reconcile_pending_vendor_warning(db, account_id) -> bool:
    """Reconcile the current daily sync, preserving independent warnings."""
    from app.core.amazon.sp_api_client import resolve_marketplace

    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.is_active.is_(True),
        AmazonAccount.account_type == AccountType.VENDOR, AmazonAccount.sp_api_refresh_token_encrypted != "",
        AmazonAccount.sync_status == SyncStatus.SUCCESS, AmazonAccount.sync_error_kind == "warning",
        AmazonAccount.sync_error_code == "VENDOR_REPORT_PENDING",
        AmazonAccount.sync_error_message.startswith(VENDOR_PENDING_MESSAGE),
        AmazonAccount.last_sync_started_at <= AmazonAccount.last_sync_succeeded_at,
        AmazonAccount.last_sync_at == AmazonAccount.last_sync_succeeded_at,
        or_(AmazonAccount.last_sync_failed_at.is_(None),
            AmazonAccount.last_sync_failed_at < AmazonAccount.last_sync_started_at),
    ).with_for_update(key_share=True, skip_locked=True).execution_options(populate_existing=True))
    if account is None:
        return False
    pending, *other = account.sync_error_message.split(" | ")
    if pending != VENDOR_PENDING_MESSAGE:
        return False
    try:
        if resolve_marketplace(account.marketplace_country).marketplace_id != account.marketplace_id:
            return False
    except AmazonAPIError:
        return False

    # Reconstruct the original rolling windows. Yesterday's recovery must not
    # silently substitute today's report or a previous backfill of the same dates.
    anchor = account.last_sync_started_at.astimezone(timezone.utc).date()
    start = anchor - timedelta(days=VENDOR_SYNC_DEFAULT_DAYS)
    end = anchor - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    receipts = await db.scalars(select(Receipt).where(
        Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
        Receipt.report_period == "DAY", Receipt.retired_by_candidate_id.is_(None),
        Receipt.requested_at.between(account.last_sync_started_at, account.last_sync_succeeded_at),
        Receipt.start_date >= start, Receipt.end_date <= end,
    ).execution_options(populate_existing=True))
    by_scope = {}
    for receipt in receipts:
        key = (receipt.start_date, receipt.end_date, receipt.distributor_view)
        if key in by_scope:  # no unambiguous link to this sync
            return False
        by_scope[key] = receipt

    # A provider refusal can arrive after the initial sync has returned.
    # Require explicit evidence from the exact daily windows of this sync.
    expected = {(first, last, view) for first, last in _day_windows(start, end)
                for view in ("MANUFACTURING", "SOURCING")}
    if expected == set(by_scope) and all(
        r.status == "failed" and r.last_error_code == VENDOR_MARKETPLACE_MISMATCH
        for r in by_scope.values()
    ):
        account.sync_error_code = VENDOR_MARKETPLACE_MISMATCH
        account.sync_error_message = " | ".join([
            "Amazon rejected the selected marketplace for this Vendor account.", *other,
        ])
        await db.flush()
        return True

    remaining_code = catalog_warning_code(other[0]) if other else None
    if other and not remaining_code:
        # Promote only known warnings. Never clear or relabel an unrelated
        # warning based on a successful sales import.
        prefix = f"Inventory sync warning for {account.account_name}: "
        if not (other[0].startswith(prefix) and (
            other[0] == prefix + VENDOR_INVENTORY_PENDING_MESSAGE
            or VENDOR_INVENTORY_DELAY in other[0][len(prefix):].casefold()
        )):
            return False
        other[0] = prefix + VENDOR_INVENTORY_PENDING_MESSAGE
        remaining_code = "VENDOR_INVENTORY_PENDING"

    for first, last in _day_windows(start, end):
        days = {str(first + timedelta(days=n)) for n in range((last - first).days + 1)}
        shipped = by_scope.get((first, last, "SOURCING"))
        ordered = by_scope.get((first, last, "MANUFACTURING"))
        if shipped is None or (not shipped.sourcing_only and ordered is None):
            return False
        if shipped.sourcing_only and ordered and ordered.status == "failed" and ordered.last_error_code == "VENDOR_SOURCING_ONLY":
            ordered = None
        for receipt in (shipped, ordered):
            if receipt and (receipt.status != "completed" or receipt.last_error_code
                            or set(receipt.applied_dates or []) != days):
                return False
    observed = await db.scalars(select(SalesData.date).where(
        SalesData.account_id == account.id, SalesData.asin == DAILY_TOTAL_ASIN,
        SalesData.date.between(start, end), SalesData.shipped_revenue.is_not(None),
        SalesData.shipped_units.is_not(None),
    ))
    if len(set(observed)) != (end - start).days + 1:
        return False
    if other:
        account.sync_error_code = remaining_code
        account.sync_error_message = " | ".join(other)
    else:
        account.sync_error_code = account.sync_error_kind = account.sync_error_message = None
    await db.flush()
    return True


def vendor_report_error_code(error):
    if _requires_sourcing_view(error):
        return "VENDOR_SOURCING_ONLY"
    if "requested marketplaceid did not match the marketplace associated with the selling partner account" in str(error).casefold():
        return "VENDOR_MARKETPLACE_MISMATCH"
    code = str(error.error_code or "")
    if code.casefold().replace("_", "") in {"404", "notfound", "resourcenotfound", "resourcenotfoundexception"}:
        return "REPORT_NOT_FOUND"
    return code or "VENDOR_REPORT_UNAVAILABLE"


async def lock_current_vendor_grant(db, account, marketplace):
    """Keep the persisted marketplace and grant stable through a scoped import."""
    current = (await db.execute(
        select(AmazonAccount.marketplace_id, AmazonAccount.sp_api_refresh_token_encrypted)
        .where(
            AmazonAccount.id == account.id,
            AmazonAccount.is_active.is_(True),
            AmazonAccount.account_type == AccountType.VENDOR,
        )
        .with_for_update()
    )).one_or_none()
    if (
        not current or current.marketplace_id != marketplace
        or not current.sp_api_refresh_token_encrypted
        or current.sp_api_refresh_token_encrypted != account.sp_api_refresh_token_encrypted
    ):
        raise AmazonAPIError("Vendor account or marketplace changed", error_code="VENDOR_MARKETPLACE_MISMATCH")


class VendorSalesReceipts:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    async def _lock_market(self, account, marketplace):
        # Serialize submissions and imports per account. Do not retain this lock while polling Amazon.
        try:
            await lock_current_vendor_grant(self.db, account, marketplace)
        except AmazonAPIError:
            await self.db.commit()
            raise

    async def _register(self, client, account, start, end, view, sourcing_only=False, *, only_if_missing=False):
        if client.marketplace.marketplace_id != account.marketplace_id:
            raise AmazonAPIError("SP-API client marketplace differs from the Vendor account", error_code="VENDOR_MARKETPLACE_MISMATCH")
        await self._lock_market(account, account.marketplace_id)
        now = _now()
        scope = (Receipt.retired_by_candidate_id.is_(None), Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
                 Receipt.start_date == start, Receipt.end_date == end, Receipt.report_period == "DAY",
                 Receipt.distributor_view == view)
        query = select(Receipt).where(*scope, Receipt.status != RETURN_EVIDENCE_STATUS)
        if not only_if_missing:
            today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            query = query.where(or_(
                Receipt.status.in_(PENDING_SALES_STATUSES),
                (Receipt.requested_at >= today) & (
                    ((Receipt.status == "completed") & Receipt.last_error_code.is_(None)) |
                    ((Receipt.status == "failed") & (Receipt.last_error_code == "VENDOR_SOURCING_ONLY"))
                ),
            ))
        existing = (await self.db.scalars(query.order_by(Receipt.requested_at.desc(), Receipt.id.desc()).limit(1))).first()
        if existing is None:
            try:
                rid = client.request_vendor_sales_report(start, end, view)
            except Exception:
                await self.db.commit()  # release the account lock before handling the provider response
                raise
            existing = await self.db.scalar(select(Receipt).where(
                Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
                Receipt.report_id == rid,
            ))
            if existing is None:
                existing = Receipt(account_id=account.id, marketplace_id=account.marketplace_id, start_date=start,
                                   end_date=end, distributor_view=view, report_period="DAY", report_id=rid,
                                   requested_at=now, sourcing_only=sourcing_only)
                self.db.add(existing)
            elif (existing.retired_by_candidate_id is not None or existing.start_date != start
                  or existing.end_date != end or existing.report_period != "DAY" or existing.distributor_view != view):
                await self.db.commit()
                raise AmazonAPIError("Reissued Vendor Sales request differs from its stored scope",
                                     error_code="REPORT_SCOPE_MISMATCH")
            elif existing.status == RETURN_EVIDENCE_STATUS:
                # The same immutable document still needs sales processing. Keep
                # its independently verified returns visible while recovery runs.
                existing.status = RETURN_REPLAY_STATUS
                existing.last_error_code = None
                existing.poll_lease_until = None
        elif sourcing_only and existing.status in PENDING_SALES_STATUSES:
            existing.sourcing_only = True
        await self.db.commit()
        return existing

    async def _mark_error(self, receipt_id, lease, code, terminal=False):
        values = {"last_error_code": code, "last_checked_at": _now()}
        if terminal:
            values["status"] = case((Receipt.status == RETURN_REPLAY_STATUS, RETURN_EVIDENCE_STATUS), else_="failed")
        await self.db.execute(update(Receipt).where(Receipt.id == receipt_id, Receipt.retired_by_candidate_id.is_(None), Receipt.status.in_(PENDING_SALES_STATUSES),
                                                    Receipt.poll_lease_until == lease).values(**values))
        await self.db.commit()

    async def _read(self, client, receipt):
        if receipt.retired_by_candidate_id is not None:
            return None
        if client.marketplace.marketplace_id != receipt.marketplace_id:
            raise AmazonAPIError("SP-API client marketplace differs from the Vendor request", error_code="VENDOR_MARKETPLACE_MISMATCH")
        if receipt.status == "failed":
            raise AmazonAPIError("Vendor Sales request previously failed", error_code=receipt.last_error_code)
        now = _now()
        lease = now + timedelta(minutes=5)
        if receipt.status in PENDING_SALES_STATUSES:
            claimed = await self.db.scalar(update(Receipt).where(
                Receipt.id == receipt.id, Receipt.retired_by_candidate_id.is_(None), Receipt.status.in_(PENDING_SALES_STATUSES),
                or_(Receipt.poll_lease_until.is_(None), Receipt.poll_lease_until <= now),
            ).values(last_checked_at=now, poll_lease_until=lease).returning(Receipt.id)
              .execution_options(synchronize_session=False))
            await self.db.commit()
            if claimed is None:
                return None
        try:
            result = client.check_vendor_sales_report(receipt.report_id, receipt.start_date, receipt.end_date,
                                                     receipt.distributor_view)
        except AmazonAPIError as exc:
            code = vendor_report_error_code(exc)
            await self._mark_error(receipt.id, lease, code, terminal=code in {
                "VENDOR_SOURCING_ONLY", "VENDOR_MARKETPLACE_MISMATCH", "REPORT_FATAL", "REPORT_CANCELLED",
                "REPORT_SCOPE_MISMATCH", "REPORT_STATUS_INVALID", "REPORT_DOCUMENT_INVALID", "REPORT_NOT_FOUND",
            })
            raise AmazonAPIError("Vendor Sales report unavailable", error_code=code) from exc
        finally:
            await self.db.execute(update(Receipt).where(Receipt.id == receipt.id, Receipt.retired_by_candidate_id.is_(None), Receipt.poll_lease_until == lease)
                                  .values(poll_lease_until=None).execution_options(synchronize_session=False))
            await self.db.commit()
        return (receipt, *result) if result is not None else None

    async def load(self, client, account, start, end, view, wait, sourcing_only):
        receipt = await self._register(client, account, start, end, view, sourcing_only)
        # Persist the companion request even if MANUFACTURING outlasts this pass.
        if view == "MANUFACTURING" and receipt.status != "failed":
            await self._register(client, account, start, end, "SOURCING")
        attempts = settings.SP_API_REPORT_POLL_MAX_ATTEMPTS if wait else 1
        for attempt in range(attempts):
            if attempt:
                await asyncio.sleep(settings.SP_API_REPORT_POLL_INTERVAL_SECONDS)
            result = await self._read(client, receipt)
            if result is not None:
                return result
        raise AmazonAPIError("Vendor Sales request queued for recovery", error_code="VENDOR_REPORT_PENDING")

    async def lock_snapshot(self, account, receipt, created):
        expected = (receipt.report_id, receipt.report_period, receipt.start_date, receipt.end_date, receipt.distributor_view)
        await self._lock_market(account, receipt.marketplace_id)
        current = (await self.db.scalars(select(Receipt).where(Receipt.id == receipt.id,
            Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id
        ).with_for_update().execution_options(populate_existing=True))).one()
        scope = (current.report_id, current.report_period, current.start_date, current.end_date, current.distributor_view)
        if scope != expected:
            raise AmazonAPIError("Vendor Sales request scope changed during download", error_code="REPORT_SCOPE_MISMATCH")
        if current.retired_by_candidate_id is not None or current.status not in PENDING_SALES_STATUSES:
            return None, set(), {}, {}
        current.requested_at = created
        newer = (await self.db.execute(select(Receipt.status, Receipt.distributor_view, Receipt.applied_dates,
                Receipt.applied_returns, Receipt.applied_return_totals).where(
            Receipt.account_id == current.account_id, Receipt.marketplace_id == current.marketplace_id,
            Receipt.report_period == current.report_period,
            Receipt.retired_by_candidate_id.is_(None), Receipt.status.in_(("completed", *RETURN_EVIDENCE_STATUSES)), Receipt.id != current.id, Receipt.requested_at >= created,
            Receipt.start_date <= current.end_date, Receipt.end_date >= current.start_date,
        ).order_by(Receipt.requested_at, Receipt.id))).all()
        protected_days = {day for status, view, days, _, _ in newer
                          if status == "completed" and view == current.distributor_view for day in days}
        protected_returns = {}
        protected_totals = {}
        for _, _, _, returns, totals in newer:
            for day, asins in (returns or {}).items():
                protected_returns.setdefault(day, set()).update(asins)
            protected_totals.update(totals or {})
        return current, protected_days, protected_returns, protected_totals

    async def _sourcing_policy(self, receipt):
        if receipt.distributor_view != "SOURCING" or receipt.sourcing_only:
            return receipt.sourcing_only
        manufacturing = (await self.db.scalars(select(Receipt).where(
            Receipt.account_id == receipt.account_id, Receipt.marketplace_id == receipt.marketplace_id,
            Receipt.retired_by_candidate_id.is_(None), Receipt.status != RETURN_EVIDENCE_STATUS,
            Receipt.distributor_view == "MANUFACTURING", Receipt.report_period == receipt.report_period,
            Receipt.start_date == receipt.start_date, Receipt.end_date == receipt.end_date,
        ).order_by(Receipt.requested_at.desc(), Receipt.id.desc()).limit(1))).first()
        if manufacturing is not None and manufacturing.status in PENDING_SALES_STATUSES:
            # The original document's terminal result determines which view owns return counts.
            return None
        return manufacturing is not None and manufacturing.last_error_code == "VENDOR_SOURCING_ONLY"

    async def resume(self, account, organization, limit):
        query = select(Receipt).where(
            Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
            Receipt.report_period == "DAY", Receipt.retired_by_candidate_id.is_(None), Receipt.status.in_(PENDING_SALES_STATUSES),
            or_(Receipt.poll_lease_until.is_(None), Receipt.poll_lease_until <= _now()),
        ).order_by(Receipt.last_checked_at.nullsfirst(), Receipt.requested_at, Receipt.id).limit(limit)
        pending = list((await self.db.scalars(query)).all())
        if not pending:
            return 0
        # Credential failures also yield their place in the recovery queue.
        await self.db.execute(update(Receipt).where(Receipt.id.in_([r.id for r in pending]), Receipt.retired_by_candidate_id.is_(None), Receipt.status.in_(PENDING_SALES_STATUSES))
                              .values(last_checked_at=_now()))
        await self.db.commit()
        client = self.service._create_sp_api_client(account, organization)
        count = 0
        for receipt in pending:
            try:
                if receipt.distributor_view == "MANUFACTURING":
                    await self._register(client, account, receipt.start_date, receipt.end_date, "SOURCING",
                                         only_if_missing=True)
                sourcing_only = await self._sourcing_policy(receipt)
                if sourcing_only is None:
                    continue
                result = await self._read(client, receipt)
                if result is None:
                    continue
                inserted, _ = await self.service._store_vendor_sales_documents(
                    account, receipt.start_date, receipt.end_date, {receipt.distributor_view: result}, sourcing_only)
                count += inserted
            except AmazonAPIError:
                continue
        return count
