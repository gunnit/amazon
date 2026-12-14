"""Persist weekly Vendor inventory requests before polling, including SOURCING-only grants."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased

from app.core.exceptions import AmazonAPIError
from app.core.sync_health import to_utc_naive
from app.models.amazon_account import AccountType, AmazonAccount, SyncStatus
from app.models.inventory import InventoryData
from app.models.vendor_inventory_report import VendorInventoryReportRequest as Receipt
from app.services.data_extraction import (
    DAILY_TOTAL_ASIN, VENDOR_INVENTORY_DELAY, VENDOR_INVENTORY_PENDING_MESSAGE, VENDOR_MARKETPLACE_MISMATCH,
    catalog_warning_code, vendor_inventory_quantities, vendor_inventory_week,
)
from app.services.vendor_reconnect import token_fingerprint
from app.services.vendor_reconnect_verification import inventory_document_matches
from app.services.vendor_sales_receipts import lock_current_vendor_grant, vendor_report_error_code

logger = logging.getLogger(__name__)

MAX_AGE = timedelta(hours=24)
POLL_INTERVAL = timedelta(minutes=5)
PUBLICATION_RETRY = timedelta(hours=6)
CALL_TIMEOUT = 30
PENDING = "VENDOR_INVENTORY_PENDING"
TERMINAL = {
    VENDOR_MARKETPLACE_MISMATCH, "VENDOR_SOURCING_ONLY", "REPORT_FATAL", "REPORT_CANCELLED",
    "REPORT_SCOPE_MISMATCH", "REPORT_STATUS_INVALID", "REPORT_DOCUMENT_INVALID", "REPORT_NOT_FOUND",
    "REPORT_EXPIRED", "REPORT_STALE", "AUTH_FAILED", "MISSING_CREDENTIALS", "INVALID_MARKETPLACE",
    "401", "403", "Unauthorized", "Forbidden", "AccessDenied", "invalid_grant",
}


def _now():
    return datetime.now(timezone.utc)


def inventory_records(document, account_id, end):
    """Validate all ASINs and aggregate readings before starting an atomic import."""
    if not isinstance(document, dict) or not inventory_document_matches(document, end - timedelta(days=6), end):
        raise AmazonAPIError("Invalid weekly Vendor inventory report", error_code="REPORT_DOCUMENT_INVALID")
    records = []
    observed = False
    for row in document["inventoryByAsin"]:
        asin = row["asin"]
        quantities = vendor_inventory_quantities(row)
        values = [value for value in quantities.values() if value is not None]
        if asin != asin.strip() or len(asin) > 20 or asin == DAILY_TOTAL_ASIN or any(v > 2147483647 for v in values):
            raise AmazonAPIError("Invalid weekly Vendor inventory row", error_code="REPORT_DOCUMENT_INVALID")
        observed |= bool(values)
        records.append({"account_id": account_id, "snapshot_date": end, "asin": asin,
                        "sku": None, "fnsku": None, **quantities})
    if not observed:
        raise AmazonAPIError("No observed weekly Vendor inventory", error_code="REPORT_DOCUMENT_INVALID")
    return records


def _scope(account, end):
    return (Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
            Receipt.week_end == end)


def _due_publication(now, *, lease=None):
    """Only the newest, explicitly unpublished week of a recent successful sync.

    Applied at discovery, claim, and again under the account lock before POST.
    Historical failures have no poll_after, so their original request controls
    the first retry. A six-hour interval within 24h bounds each sync's retries.
    """
    _, end = vendor_inventory_week(now.date())
    week_closed = datetime.combine(end + timedelta(days=1), datetime.min.time(), timezone.utc)
    newer = aliased(Receipt)
    warning = "Inventory sync warning for " + AmazonAccount.account_name + ": " + VENDOR_INVENTORY_PENDING_MESSAGE
    return and_(
        AmazonAccount.is_active.is_(True),
        AmazonAccount.account_type == AccountType.VENDOR,
        AmazonAccount.sp_api_refresh_token_encrypted != "",
        AmazonAccount.sync_status == SyncStatus.SUCCESS,
        AmazonAccount.sync_error_kind == "warning",
        AmazonAccount.sync_error_code.in_((PENDING, "VENDOR_REPORT_PENDING", "VENDOR_SALES_INCOMPLETE")),
        func.strpos(" | " + AmazonAccount.sync_error_message + " | ", " | " + warning + " | ") > 0,
        AmazonAccount.last_sync_at == AmazonAccount.last_sync_succeeded_at,
        AmazonAccount.last_sync_succeeded_at.between(now - MAX_AGE, now),
        AmazonAccount.last_sync_started_at.between(week_closed, AmazonAccount.last_sync_succeeded_at),
        or_(AmazonAccount.last_sync_failed_at.is_(None),
            AmazonAccount.last_sync_failed_at < AmazonAccount.last_sync_started_at),
        Receipt.account_id == AmazonAccount.id,
        Receipt.marketplace_id == AmazonAccount.marketplace_id,
        Receipt.grant_fingerprint == func.encode(
            func.sha256(func.convert_to(AmazonAccount.sp_api_refresh_token_encrypted, "UTF8")), "hex",
        ),
        Receipt.week_end == end,
        Receipt.distributor_view.in_(("MANUFACTURING", "SOURCING")),
        Receipt.status == "failed", Receipt.last_error_code == PENDING,
        Receipt.requested_at.between(week_closed, now - PUBLICATION_RETRY),
        Receipt.requested_at > AmazonAccount.last_sync_started_at - MAX_AGE,
        (or_(Receipt.poll_after.is_(None), Receipt.poll_after <= now)
         if lease is None else Receipt.poll_after == lease),
        ~select(newer.id).where(
            newer.account_id == Receipt.account_id, newer.id != Receipt.id,
            newer.requested_at >= Receipt.requested_at,
        ).exists(),
    )


def due_inventory_requests():
    now = _now()
    return or_(
        and_(Receipt.status == "pending", Receipt.poll_after <= now),
        _due_publication(now),
    )


async def reconcile_inventory_warning(db, account):
    """Remove only the inventory delay for the latest verified week of this successful sync."""
    if (account.sync_status != SyncStatus.SUCCESS or account.sync_error_kind != "warning"
            or not account.last_sync_started_at or not account.last_sync_succeeded_at
            or account.last_sync_at != account.last_sync_succeeded_at):
        return
    messages = (account.sync_error_message or "").split(" | ")
    warning = f"Inventory sync warning for {account.account_name}: {VENDOR_INVENTORY_PENDING_MESSAGE}"
    if warning not in messages:
        return
    _, end = vendor_inventory_week(account.last_sync_started_at.date())
    latest = await db.scalar(select(Receipt).where(*_scope(account, end))
                             .order_by(Receipt.requested_at.desc()).limit(1))
    # A second sync can reuse yesterday's still-processing ID for this exact week.
    if (not latest or latest.grant_fingerprint != token_fingerprint(account.sp_api_refresh_token_encrypted)
            or to_utc_naive(latest.requested_at) + MAX_AGE <= to_utc_naive(account.last_sync_started_at)):
        return
    if latest.status == "failed" and latest.last_error_code not in {PENDING, "VENDOR_SOURCING_ONLY"}:
        messages[messages.index(warning)] = (
            f"Inventory sync warning for {account.account_name}: Vendor inventory report unavailable "
            f"({latest.last_error_code})."
        )
        account.sync_error_message = " | ".join(messages)
        if account.sync_error_code == PENDING:
            account.sync_error_code = latest.last_error_code
        return
    if latest.status != "completed":
        return
    messages.remove(warning)
    account.sync_error_message = " | ".join(messages) or None
    if not messages:
        account.sync_error_code = account.sync_error_kind = None
    elif account.sync_error_code == PENDING:
        # Keep independent warnings visible even when the primary code was the inventory delay.
        account.sync_error_code = catalog_warning_code(messages[0])


class VendorInventoryReceipts:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    async def request(self, account, client, end, view="MANUFACTURING", *, retry=None):
        """Serialize submissions per grant. Release the account lock before any status check."""
        if client.marketplace.marketplace_id != account.marketplace_id:
            raise AmazonAPIError("Vendor marketplace mismatch", error_code=VENDOR_MARKETPLACE_MISMATCH)
        await lock_current_vendor_grant(self.db, account, account.marketplace_id)
        now = _now()
        fingerprint = token_fingerprint(account.sp_api_refresh_token_encrypted)
        prior = await self.db.scalar(select(Receipt).where(
            *_scope(account, end), Receipt.grant_fingerprint == fingerprint,
        ).order_by(Receipt.requested_at.desc()).limit(1).execution_options(populate_existing=True))
        if retry is not None:
            receipt_id, lease = retry
            if not prior or prior.id != receipt_id or not await self.db.scalar(
                select(Receipt.id).join(AmazonAccount, AmazonAccount.id == Receipt.account_id).where(
                    Receipt.id == receipt_id, Receipt.distributor_view == view, _due_publication(now, lease=lease),
                )
            ):
                await self.db.commit()
                return None
        elif prior and prior.status == "failed" and prior.last_error_code == PENDING:
            # A regular sync overlapping the recovery sweep must not submit
            # the same week again or reset a confirmed SOURCING subscription.
            if (prior.poll_after or prior.requested_at + PUBLICATION_RETRY) > now:
                await self.db.commit()
                return prior
            if prior.distributor_view in ("MANUFACTURING", "SOURCING"):
                view = prior.distributor_view
        if prior and prior.status == "pending":
            if now - prior.requested_at < MAX_AGE:
                await self.db.commit()
                return prior
            prior.status, prior.last_error_code, prior.poll_after = "failed", "REPORT_EXPIRED", None
        if prior and prior.status == "completed" and prior.requested_at.date() == now.date():
            await self.db.commit()
            return prior
        if prior and prior.last_error_code == "VENDOR_SOURCING_ONLY":
            view = "SOURCING"
        try:
            # Never abandon the submitting thread while it can still return a
            # provider ID. The SDK bounds the POST and retries only throttles.
            rid = await asyncio.to_thread(
                client.request_vendor_inventory_report, end - timedelta(days=6), end, view,
            )
            if not isinstance(rid, str) or not rid.strip() or len(rid) > 128:
                raise AmazonAPIError("Missing Vendor inventory ID", error_code="REPORT_CREATE_FAILED")
            existing = await self.db.scalar(select(Receipt).where(
                Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
                Receipt.report_id == rid,
            ))
            if existing:
                if (retry is not None or existing.week_end != end or existing.distributor_view != view
                        or existing.grant_fingerprint != fingerprint or existing.status == "failed"):
                    raise AmazonAPIError("Reissued Vendor inventory ID", error_code="REPORT_SCOPE_MISMATCH")
                return existing
            receipt = Receipt(account_id=account.id, marketplace_id=account.marketplace_id,
                              grant_fingerprint=fingerprint, report_id=rid, distributor_view=view,
                              week_end=end, requested_at=now, poll_after=now)
            self.db.add(receipt)
            return receipt
        finally:
            await self.db.commit()

    async def _retry_unpublished(self, account, organization, now):
        failed = await self.db.scalar(
            select(Receipt).join(AmazonAccount, AmazonAccount.id == Receipt.account_id)
            .where(Receipt.account_id == account.id, _due_publication(now))
            .with_for_update(of=Receipt, skip_locked=True).execution_options(populate_existing=True)
        )
        if not failed or failed.grant_fingerprint != token_fingerprint(account.sp_api_refresh_token_encrypted):
            return
        # Reserve a retry before any external action. A competing worker, an
        # uncertain network result or a restart cannot trigger a five-minute loop.
        lease = now + PUBLICATION_RETRY
        failed.poll_after = lease
        await self.db.commit()
        try:
            client = self.service._create_sp_api_client(account, organization)
            await self.request(account, client, failed.week_end, failed.distributor_view, retry=(failed.id, lease))
        except AmazonAPIError as exc:
            code = vendor_report_error_code(exc)
            if code in {"THROTTLED", "429", "500", "502", "503", "504", "REPORT_TIMEOUT"}:
                return
            if code not in TERMINAL and code != "400":
                code = "REPORT_CREATE_FAILED"
            # Never keep retrying a rejected grant, scope, or reissued ID.
            await self.db.refresh(account, with_for_update=True)
            current = await self.db.scalar(
                select(Receipt).join(AmazonAccount, AmazonAccount.id == Receipt.account_id)
                .where(Receipt.id == failed.id, _due_publication(_now(), lease=lease))
                .with_for_update(of=Receipt).execution_options(populate_existing=True)
            )
            if current:
                current.last_error_code, current.poll_after = code, None
                await self.db.flush()
                await reconcile_inventory_warning(self.db, account)
            await self.db.commit()
        except TimeoutError:
            logger.warning("Vendor inventory resubmission timed out for %s", account.id)

    async def resume(self, account, organization=None, *, receipt_id=None):
        """Claim a single due ID. A crash or transient response releases it after five minutes."""
        now = _now()
        query = select(Receipt).where(
            Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
            Receipt.status == "pending", Receipt.poll_after <= now,
        )
        if receipt_id is not None:
            query = query.where(Receipt.id == receipt_id)
        receipt = await self.db.scalar(query.order_by(Receipt.poll_after, Receipt.requested_at)
                                       .limit(1).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if receipt is None:
            if receipt_id is None:
                await self._retry_unpublished(account, organization, now)
            return 0
        lease = now + POLL_INTERVAL
        receipt.poll_after = lease
        await self.db.commit()
        try:
            if now - receipt.requested_at >= MAX_AGE:
                raise AmazonAPIError("Vendor inventory request expired", error_code="REPORT_EXPIRED")
            if receipt.week_end.weekday() != 5 or receipt.week_end >= now.date() or receipt.distributor_view not in (
                "MANUFACTURING", "SOURCING",
            ):
                raise AmazonAPIError("Invalid inventory scope", error_code="REPORT_SCOPE_MISMATCH")
            if (receipt.grant_fingerprint != token_fingerprint(account.sp_api_refresh_token_encrypted)
                    or account.sync_error_code == VENDOR_MARKETPLACE_MISMATCH):
                raise AmazonAPIError("Vendor grant changed", error_code=VENDOR_MARKETPLACE_MISMATCH)
            client = self.service._create_sp_api_client(account, organization)
            if client.marketplace.marketplace_id != receipt.marketplace_id:
                raise AmazonAPIError("Vendor marketplace mismatch", error_code=VENDOR_MARKETPLACE_MISMATCH)
            end = receipt.week_end
            result = await asyncio.wait_for(asyncio.to_thread(
                client.check_vendor_inventory_report, receipt.report_id, end - timedelta(days=6),
                end, receipt.distributor_view,
            ), CALL_TIMEOUT)
            if result is None:
                return 0
            return await self._publish(account, receipt, lease, *result)
        except (AmazonAPIError, asyncio.TimeoutError) as exc:
            code = vendor_report_error_code(exc) if isinstance(exc, AmazonAPIError) else "REPORT_TIMEOUT"
            unpublished = code == "REPORT_FATAL" and VENDOR_INVENTORY_DELAY in str(exc).casefold()
            current = await self._owned(receipt, lease)
            if current is None:
                return 0
            current.last_error_code = PENDING if unpublished else code[:80]
            if code in TERMINAL:
                current.status = "failed"
                current.poll_after = _now() + PUBLICATION_RETRY if unpublished else None
            await self.db.commit()
            if code == "VENDOR_SOURCING_ONLY" and receipt.distributor_view == "MANUFACTURING":
                await self.request(account, client, receipt.week_end, "SOURCING")
            elif unpublished:
                logger.info("Vendor inventory week not yet published for %s", account.id)
            else:
                logger.warning("Vendor inventory recovery for %s: %s", account.id, code)
                if receipt_id is not None and code in TERMINAL:
                    raise AmazonAPIError("Vendor inventory report unavailable", error_code=code) from exc
                if code in TERMINAL:
                    await self.db.refresh(account, with_for_update=True)
                    await reconcile_inventory_warning(self.db, account)
            return 0

    async def _owned(self, receipt, lease):
        return await self.db.scalar(select(Receipt).where(
            Receipt.id == receipt.id, Receipt.status == "pending", Receipt.poll_after == lease,
            Receipt.report_id == receipt.report_id, Receipt.account_id == receipt.account_id,
            Receipt.marketplace_id == receipt.marketplace_id, Receipt.grant_fingerprint == receipt.grant_fingerprint,
            Receipt.requested_at == receipt.requested_at,
            Receipt.week_end == receipt.week_end, Receipt.distributor_view == receipt.distributor_view,
        ).with_for_update().execution_options(populate_existing=True))

    async def _publish(self, account, receipt, lease, document, created):
        records = inventory_records(document, account.id, receipt.week_end)
        if (created < receipt.requested_at - timedelta(minutes=2)
                or created > _now() + timedelta(minutes=2)):
            raise AmazonAPIError("Unexpected report creation time", error_code="REPORT_STALE")
        await lock_current_vendor_grant(self.db, account, receipt.marketplace_id)
        await self.db.refresh(account)
        if account.sync_error_code == VENDOR_MARKETPLACE_MISMATCH:
            raise AmazonAPIError("Vendor marketplace rejected", error_code=VENDOR_MARKETPLACE_MISMATCH)
        current = await self._owned(receipt, lease)
        if current is None:
            return 0
        if await self.db.scalar(select(Receipt.id).where(
            *_scope(account, receipt.week_end), Receipt.id != receipt.id,
            (Receipt.requested_at >= receipt.requested_at) | (Receipt.provider_created_at >= created),
        ).limit(1)):
            raise AmazonAPIError("Newer Vendor inventory request exists", error_code="REPORT_STALE")
        existing = (await self.db.execute(select(InventoryData.asin, InventoryData.created_at).where(
            InventoryData.account_id == account.id, InventoryData.snapshot_date == receipt.week_end,
        ))).all()
        asins = {row["asin"] for row in records}
        if any(asin not in asins or inserted > created for asin, inserted in existing):
            raise AmazonAPIError("Stale or incomplete inventory replacement", error_code="REPORT_STALE")
        # The routine sync continues after an optional step fails. A savepoint
        # prevents its next commit from publishing part of this snapshot.
        async with self.db.begin_nested():
            for record in records:
                await self.service._upsert_inventory_record(record)
            current.provider_created_at = created
            current.status, current.last_error_code, current.poll_after = "completed", None, None
            await self.db.flush()
            await reconcile_inventory_warning(self.db, account)
        await self.db.commit()
        return len(records)
