"""On-demand Vendor reports. Only an explicit POST can submit a new report."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import json
import logging

from sqlalchemy import select

from app.core.amazon.sp_api_client import resolve_marketplace
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.vendor_insight import VendorInsight as Receipt
from app.services.data_extraction import DataExtractionService, VENDOR_MARKETPLACE_MISMATCH
from app.services.vendor_reconnect import token_fingerprint

logger = logging.getLogger(__name__)

READY_TTL = timedelta(hours=12)
ERROR_COOLDOWN = timedelta(minutes=15)
LEASE = timedelta(minutes=5)
FIRST_POLL = timedelta(seconds=30)
POLL_INTERVAL = timedelta(minutes=2)
MAX_AGE = timedelta(hours=24)
POLL_TIMEOUT = 30
TRANSIENT = {"THROTTLED", "429", "500", "502", "503", "504", "REPORT_TIMEOUT", "REPORT_UNAVAILABLE"}
TERMINAL = {
    "REPORT_SCOPE_MISMATCH", "REPORT_DOCUMENT_INVALID", "REPORT_FATAL", "REPORT_CANCELLED",
    "REPORT_STATUS_INVALID", "REPORT_CREATE_FAILED", "REPORT_EXPIRED", "REPORT_NOT_FOUND",
    "MISSING_CREDENTIALS", "AUTH_FAILED", "INVALID_MARKETPLACE", VENDOR_MARKETPLACE_MISMATCH,
}


def _now():
    return datetime.now(timezone.utc)


def _valid_window(kind, start, end):
    if kind == "forecast":
        return start is None and end is None
    return (kind in ("traffic", "margin") and type(start) is date and type(end) is date
            and 0 <= (end - start).days < 15)


def _response(kind, receipt=None, *, error=None):
    """Only public statuses, approved error codes and normalized business rows."""
    return {
        "kind": kind,
        "status": "error" if error else receipt.status if receipt else "none",
        "updated_at": receipt.updated_at if receipt else None,
        "error": error or (receipt.error if receipt and receipt.status == "error" else None),
        "rows": receipt.rows if receipt and receipt.status == "ready" else [],
    }


def _error_code(exc, submitting):
    if isinstance(exc, TimeoutError):
        return "REPORT_TIMEOUT"
    code = str(exc.error_code) if isinstance(exc, AmazonAPIError) else ""
    if code in {"401", "403", "Unauthorized", "Forbidden", "AccessDenied", "invalid_grant"}:
        return "AUTH_FAILED"
    if code in {"404", "NotFound", "ResourceNotFound"}:
        return "REPORT_NOT_FOUND"
    if code in TERMINAL or code in TRANSIENT:
        return code
    return "REPORT_CREATE_FAILED" if submitting else "REPORT_UNAVAILABLE"


async def _grant(db, account, organization, *, lock):
    """Compare the caller's grant with the actual current owner, market and authorization."""
    if (not organization or account.organization_id != organization.id or not account.is_active
            or account.account_type != AccountType.VENDOR or not account.sp_api_refresh_token_encrypted):
        return None
    try:
        if resolve_marketplace(account.marketplace_country).marketplace_id != account.marketplace_id:
            return None
    except AmazonAPIError:
        return None
    query = select(
        AmazonAccount.sp_api_refresh_token_encrypted, AmazonAccount.sync_error_code,
    ).where(
        AmazonAccount.id == account.id, AmazonAccount.organization_id == organization.id,
        AmazonAccount.account_type == AccountType.VENDOR, AmazonAccount.is_active.is_(True),
        AmazonAccount.marketplace_id == account.marketplace_id,
        AmazonAccount.marketplace_country == account.marketplace_country,
    )
    if lock:
        query = query.with_for_update()
    current = (await db.execute(query)).one_or_none()
    if (not current or current.sp_api_refresh_token_encrypted != account.sp_api_refresh_token_encrypted
            or current.sync_error_code == VENDOR_MARKETPLACE_MISMATCH):
        return None
    return token_fingerprint(current.sp_api_refresh_token_encrypted)


def _scope(account, grant, kind, start, end):
    return (
        Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
        Receipt.grant_fingerprint == grant, Receipt.kind == kind,
        Receipt.start_date == start, Receipt.end_date == end,
    )


async def _latest(db, scope):
    return await db.scalar(
        select(Receipt).where(*scope).order_by(Receipt.requested_at.desc(), Receipt.id.desc())
        .limit(1).execution_options(populate_existing=True)
    )


async def _recent(db, account, grant, today):
    """Keep the latest request per selectable window before limiting the list."""
    window = (Receipt.kind, Receipt.start_date, Receipt.end_date)
    latest = (
        select(*window, Receipt.status, Receipt.requested_at, Receipt.id)
        .where(Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
               Receipt.grant_fingerprint == grant, Receipt.kind.in_(("traffic", "margin")),
               Receipt.start_date >= today - timedelta(days=1460), Receipt.end_date < today)
        .distinct(*window).order_by(*window, Receipt.requested_at.desc(), Receipt.id.desc())
        .subquery()
    )
    c = latest.c
    rows = await db.execute(select(c.kind, c.start_date, c.end_date, c.status)
                            .order_by(c.requested_at.desc(), c.id.desc()).limit(12))
    return [dict(kind=kind, start_date=start.isoformat(), end_date=end.isoformat(), status=status)
            for kind, start, end, status in rows]


def _fail(receipt, code, now):
    receipt.status, receipt.error = "error", code
    receipt.updated_at, receipt.poll_after = now, None


async def _exchange(db, account, organization, kind, start, end, report_id):
    from app.services import vendor_insight_documents as documents

    client = DataExtractionService(db)._create_sp_api_client(account, organization)
    if client.marketplace.marketplace_id != account.marketplace_id:
        raise AmazonAPIError("Vendor marketplace mismatch", error_code=VENDOR_MARKETPLACE_MISMATCH)
    if report_id is None:
        # The SDK bounds the POST itself. Cancelling its thread on an outer
        # timeout would abandon an accepted ID and risk another submission.
        rid = await asyncio.to_thread(documents.submit, client, kind, start, end)
        if not isinstance(rid, str) or not rid or rid.strip() != rid or len(rid) > 128:
            raise AmazonAPIError("Missing Vendor report ID", error_code="REPORT_CREATE_FAILED")
        return rid
    rows = await asyncio.wait_for(
        asyncio.to_thread(documents.poll, client, kind, start, end, report_id), POLL_TIMEOUT,
    )
    if rows is None:
        return None
    private = {"report_id", "reportId", "reportDocumentId", "grant_fingerprint", "refresh_token"}
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or private.intersection(row) for row in rows
    ):
        raise AmazonAPIError("Malformed Vendor data", error_code="REPORT_DOCUMENT_INVALID")
    try:
        json.dumps(rows, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise AmazonAPIError("Malformed Vendor data", error_code="REPORT_DOCUMENT_INVALID") from exc
    return rows


async def _process(db, account, organization, kind, start, end, *, request, due_id=None, recent_as_of=None):
    if not _valid_window(kind, start, end):
        return _response(kind, error="REPORT_SCOPE_MISMATCH")

    # The account lock serializes even an empty scope (including NULL forecast
    # dates). Commit the reservation and release it before any Amazon call.
    grant = await _grant(db, account, organization, lock=request)
    if not grant:
        if request:
            await db.commit()
        return _response(kind, error=VENDOR_MARKETPLACE_MISMATCH)
    scope = _scope(account, grant, kind, start, end)
    latest = await _latest(db, scope)
    if not request:
        report = _response(kind, latest)
        if recent_as_of:
            report["recent"] = await _recent(db, account, grant, recent_as_of)
        # Recheck after both reads, even when only historical windows were found.
        if (latest or recent_as_of) and await _grant(db, account, organization, lock=False) != grant:
            return _response(kind, error=VENDOR_MARKETPLACE_MISMATCH)
        return report
    now = _now()
    if due_id is not None and (not latest or latest.id != due_id or latest.status != "pending"):
        await db.commit()
        return _response(kind)

    if latest and latest.status == "pending":
        if latest.poll_after and latest.poll_after > now:
            await db.commit()
            return _response(kind, latest)
        if not latest.report_id or now - latest.requested_at >= MAX_AGE:
            _fail(latest, "REPORT_EXPIRED" if latest.report_id else "REPORT_CREATE_FAILED", now)
            await db.commit()
            return _response(kind, latest)
    elif latest and now - latest.updated_at < (READY_TTL if latest.status == "ready" else ERROR_COOLDOWN):
        await db.commit()
        return _response(kind, latest)
    else:
        latest = Receipt(
            account_id=account.id, marketplace_id=account.marketplace_id, grant_fingerprint=grant,
            kind=kind, start_date=start, end_date=end, requested_at=now, updated_at=now, status="pending",
        )
        db.add(latest)

    lease = now + LEASE
    latest.poll_after = lease
    await db.commit()
    receipt_id, report_id = latest.id, latest.report_id
    try:
        result = await _exchange(db, account, organization, kind, start, end, report_id)
        code = None
    except Exception as exc:
        code = _error_code(exc, report_id is None)
        logger.warning("Vendor %s report request for %s failed (%s)", kind, account.id, code)

    # Reacquire the account lock first, in the same order used for submission.
    # An expired worker may never overwrite a replacement grant or newer result.
    if await _grant(db, account, organization, lock=True) != grant:
        await db.commit()
        return _response(kind, error=VENDOR_MARKETPLACE_MISMATCH)
    current = await _latest(db, scope)
    now = _now()
    if (not current or current.id != receipt_id or current.status != "pending"
            or current.report_id != report_id or current.poll_after != lease or now >= lease):
        await db.commit()
        return _response(kind, current)
    current.updated_at = now
    if code:
        if report_id and code in TRANSIENT:
            current.poll_after = now + POLL_INTERVAL
        else:
            _fail(current, code, now)
    elif report_id is None:
        existing = await db.scalar(select(Receipt.id).where(
            Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
            Receipt.report_id == result,
        ))
        if existing:
            _fail(current, "REPORT_SCOPE_MISMATCH", now)
        else:
            current.report_id, current.poll_after = result, now + FIRST_POLL
    elif result is None:
        current.poll_after = now + POLL_INTERVAL
    else:
        current.status, current.rows, current.poll_after = "ready", result, None
    await db.commit()
    return _response(kind, current)


async def vendor_insights(db, account, organization, kind, start, end, *, request=False, recent_as_of=None):
    """A read never contacts Amazon. An explicit request starts or polls one exact scope."""
    report = await _process(db, account, organization, kind, start, end,
                            request=request, recent_as_of=recent_as_of)
    if recent_as_of and not request:
        report.setdefault("recent", [])
    return report


async def resume_vendor_insights(db, account, organization) -> int:
    """Poll at most three due receipts for this authorization, never create replacements."""
    grant = await _grant(db, account, organization, lock=False)
    if not grant:
        return 0
    due = (await db.execute(select(
        Receipt.id, Receipt.kind, Receipt.start_date, Receipt.end_date,
    ).where(
        Receipt.account_id == account.id, Receipt.marketplace_id == account.marketplace_id,
        Receipt.grant_fingerprint == grant, Receipt.status == "pending", Receipt.poll_after <= _now(),
    ).order_by(Receipt.poll_after, Receipt.id).limit(3))).all()
    count = 0
    for row in due:
        result = await _process(db, account, organization, row.kind, row.start_date, row.end_date,
                                request=True, due_id=row.id)
        count += len(result["rows"])
    return count
