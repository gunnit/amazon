"""Verify a staged Vendor grant against Sales and Inventory without importing its data."""
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace

from sqlalchemy import and_, func, or_, select, update

from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
from app.services.data_extraction import DAILY_TOTAL_ASIN, DataExtractionService, _vendor_daily_report, vendor_inventory_week
from app.services.vendor_reconnect import clear_candidate, incumbent_matches
from app.services.vendor_sales_receipts import vendor_report_error_code

logger = logging.getLogger(__name__)


def inventory_document_matches(document, start, end):
    rows = document.get("inventoryByAsin")
    totals = document.get("inventoryAggregate")
    if not isinstance(rows, list) or not isinstance(totals, list) or len(totals) != 1:
        return False
    quantity_names = ("sellableOnHandInventoryUnits", "unsellableOnHandInventoryUnits", "openPurchaseOrderUnits")
    for row in [*totals, *rows]:
        if (not isinstance(row, dict) or str(row.get("startDate", ""))[:10] != start.isoformat()
                or str(row.get("endDate", ""))[:10] != end.isoformat()
                or not any(name in row for name in quantity_names)
                or any(row.get(name) is not None and (type(row[name]) is not int or row[name] < 0)
                       for name in quantity_names)):
            return False
    asins = [row.get("asin") for row in rows]
    if not all(isinstance(asin, str) and asin.strip() for asin in asins) or len(asins) != len(set(asins)):
        return False
    reported = {key: totals[0][key] for key in quantity_names if totals[0].get(key) is not None}
    if not reported:
        return False
    # Amazon can include ASINs with null quantities in a valid snapshot. Compare
    # only observed values to every published total, including explicit zeroes.
    return all(sum(row[key] for row in rows if row.get(key) is not None) == total
               for key, total in reported.items())


def _verified_sales_day(document, start, end, currency):
    rows = document.get("salesByAsin")
    if not currency or not isinstance(document.get("salesAggregate"), list) or not isinstance(rows, list):
        return None
    for row in [*document["salesAggregate"], *rows]:
        day = DataExtractionService._parse_report_date(row.get("startDate")) if isinstance(row, dict) else None
        if not day or not start <= day <= end:
            return None
    for row in rows:
        asin = row.get("asin")
        if not isinstance(asin, str) or not asin or asin != asin.strip() or asin == DAILY_TOTAL_ASIN:
            return None
    # Each day must independently reconcile to its own ASINs, including COGS.
    return max(_vendor_daily_report(document, start, end, currency, "SOURCING"), default=None)


def _terminal_error_code(error):
    code = vendor_report_error_code(error)
    if code.casefold().replace("_", "") in {"401", "403", "unauthorized", "forbidden", "accessdenied", "accessdeniedexception"}:
        return "VENDOR_REPORT_ACCESS_DENIED"
    if code in {"REPORT_FATAL", "REPORT_CANCELLED", "REPORT_DOCUMENT_INVALID", "REPORT_SCOPE_MISMATCH",
                "REPORT_STATUS_INVALID", "REPORT_NOT_FOUND", "MISSING_CREDENTIALS", "VENDOR_MARKETPLACE_MISMATCH",
                "VENDOR_SOURCING_ONLY", "REPORT_PREDATES_CONSENT"}:
        return code
    return None


async def list_candidates(db):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    return list(await db.scalars(select(Candidate.id).where(
        or_(Candidate.status == "pending", and_(Candidate.status == "verified", Candidate.expires_at <= func.now())),
        or_(Candidate.lease_until.is_(None), Candidate.lease_until <= func.now()),
    ).order_by(Candidate.last_checked_at.asc().nullsfirst(), Candidate.created_at).limit(30)))


async def verify_candidate(candidate_id, session_factory):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    now = datetime.now(timezone.utc)
    lease_until = now + timedelta(minutes=5)
    async with session_factory() as db, db.begin():
        candidate = await db.scalar(select(Candidate).where(Candidate.id == candidate_id).with_for_update(skip_locked=True))
        if not candidate or candidate.status not in {"pending", "verified"}:
            return 0
        if candidate.expires_at <= now:
            clear_candidate(candidate, "failed", "VENDOR_RECONNECT_EXPIRED")
            return 0
        if candidate.status == "verified" or (candidate.lease_until and candidate.lease_until > now):
            return 0
        account = await db.get(AmazonAccount, candidate.account_id)
        if (not account or candidate.organization_id != account.organization_id
                or not incumbent_matches(account, candidate.prior_partner_id, candidate.incumbent_token_fingerprint,
                                         candidate.marketplace_id, candidate.marketplace_country)):
            clear_candidate(candidate, "failed", "VENDOR_RECONNECT_STALE_BINDING")
            return 0
        organization = await db.get(Organization, candidate.organization_id)
        # A detached credential source prevents accidental writes to the live account.
        source = SimpleNamespace(account_name=account.account_name, account_type=AccountType.VENDOR,
                                 marketplace_country=candidate.marketplace_country,
                                 sp_api_refresh_token_encrypted=candidate.candidate_token_encrypted)
        try:
            client = DataExtractionService(db)._create_sp_api_client(source, organization)
        except AmazonAPIError as exc:
            if exc.error_code != "MISSING_CREDENTIALS":
                raise
            clear_candidate(candidate, "failed", "MISSING_CREDENTIALS")
            return 0
        if client.marketplace.marketplace_id != candidate.marketplace_id:
            clear_candidate(candidate, "failed", "REPORT_SCOPE_MISMATCH")
            return 0
        candidate.lease_until, candidate.last_checked_at = lease_until, now
        currency = _CURRENCY_BY_MARKETPLACE.get(candidate.marketplace_country)
        report_date = candidate.report_date
        consent_at = candidate.created_at.replace(microsecond=0)
        inventory_start, inventory_end = vendor_inventory_week(report_date)
        rejected_sales_id = candidate.rejected_sales_report_id
        sales_start = sales_end = report_date
        if rejected_sales_id:
            # Only Sales changes. Even across a Sunday, the Inventory proof
            # and any in-flight Inventory request keep their original week.
            sales_start, sales_end = report_date - timedelta(days=7), report_date - timedelta(days=1)
        receipts = {"sales": candidate.sales_report_id, "inventory": candidate.inventory_report_id}
        verified = {"sales": candidate.sales_verified_at, "inventory": candidate.inventory_verified_at}

    async def save(**fields):
        async with session_factory() as db, db.begin():
            saved = await db.execute(update(Candidate).where(
                Candidate.id == candidate_id, Candidate.status == "pending", Candidate.lease_until == lease_until,
                Candidate.expires_at > func.now(),
            ).values(**fields))
            return bool(saved.rowcount)

    try:
        for capability, start, end, submit, check in (
            ("sales", sales_start, sales_end, client.request_vendor_sales_report, client.check_vendor_sales_report),
            ("inventory", inventory_start, inventory_end, client.request_vendor_inventory_report, client.check_vendor_inventory_report),
        ):
            if verified[capability]:
                continue
            receipt = receipts[capability]
            if not receipt:
                receipt = submit(start, end, "SOURCING")
                if not await save(**{f"{capability}_report_id": receipt}):
                    return 0
                receipts[capability] = receipt
            if receipt == rejected_sales_id or receipts["sales"] == receipts["inventory"]:
                raise AmazonAPIError("Reused Vendor proof receipt", error_code="REPORT_SCOPE_MISMATCH")
            result = check(receipt, start, end, "SOURCING")
            if result is None:
                continue
            document, created = result
            if created < consent_at:
                raise AmazonAPIError("Vendor report predates this consent", error_code="REPORT_PREDATES_CONSENT")
            fields = {}
            if capability == "sales":
                fields["sales_verified_date"] = _verified_sales_day(document, start, end, currency)
                valid = fields["sales_verified_date"] is not None
            else:
                valid = inventory_document_matches(document, start, end)
            if not valid:
                raise AmazonAPIError("Missing or inconsistent Vendor report metrics", error_code="REPORT_DOCUMENT_INVALID")
            verified_at = datetime.now(timezone.utc)
            fields[f"{capability}_verified_at"] = verified_at
            if not await save(**fields):
                return 0
            verified[capability] = verified_at
    except AmazonAPIError as exc:
        code = _terminal_error_code(exc)
        if code == "REPORT_DOCUMENT_INVALID" and capability == "sales" and receipt and not rejected_sales_id:
            # One independent request on the next poll. The rejected document
            # is never proof. Expiry, scope, consent and activation gates still apply.
            await save(rejected_sales_report_id=receipt, sales_report_id=None, lease_until=None)
            return 0
        if code:
            await save(status="failed", failure_code=code, candidate_token_encrypted=None, lease_until=None)
            return 0
        # Provider outages and quota limits are retried against the same report IDs.
        logger.info("Vendor verification deferred for candidate %s", candidate_id)
    except Exception as exc:
        logger.warning("Vendor verification deferred for candidate %s (%s)", candidate_id, type(exc).__name__)

    if all(verified.values()):
        recorded = await save(status="verified", verified_at=datetime.now(timezone.utc), lease_until=None)
        return int(recorded)
    await save(lease_until=None)
    return 0


def run_vendor_reconnect_verification():
    from app.services.extraction_runner import _run_per_account_job

    return _run_per_account_job("Vendor connection verification", verify_candidate, list_candidates)
