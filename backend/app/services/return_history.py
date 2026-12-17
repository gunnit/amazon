"""Ranged Seller return reports. Only closed, fully parsed intervals prove coverage."""
from __future__ import annotations

import asyncio
import csv
import io
import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select, text

from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.returns_data import ReturnData
from app.services.history_evidence import record_interval
from app.services.seller_return_reports import REPORTS, SellerReturnReports

logger = logging.getLogger(__name__)
IDENTITY = (
    "return_date", "amazon_order_id", "asin", "sku", "reason", "disposition", "detailed_disposition",
)


async def _check_existing(db, account, successes, unique):
    """Prevent replays with changed event labels from adding a second return."""
    account_id = account.id
    locked = await db.scalar(text(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"
    ), {"key": f"seller-returns:{account_id}"})
    if not locked:
        raise AmazonAPIError("Seller returns already being updated", error_code="RETURNS_BUSY")
    # Lock only after Amazon I/O. Reject a grant changed or disconnected in flight.
    current = await db.scalar(select(AmazonAccount.id).where(
        AmazonAccount.id == account_id, AmazonAccount.organization_id == account.organization_id,
        AmazonAccount.is_active.is_(True), AmazonAccount.account_type == AccountType.SELLER,
        AmazonAccount.marketplace_id == account.marketplace_id,
        AmazonAccount.sp_api_refresh_token_encrypted == account.sp_api_refresh_token_encrypted,
    ).with_for_update(key_share=True, skip_locked=True))
    if not current:
        raise AmazonAPIError("Seller grant changed or busy", error_code="RETURNS_SCOPE_UNAVAILABLE")
    first = min(pair[0] for pair in successes.values())
    last = max(pair[1] for pair in successes.values())
    previous = await db.scalars(select(ReturnData).where(
        ReturnData.account_id == account_id, ReturnData.return_date.between(first, last),
        ReturnData.distributor_view.is_(None),
    ))
    # A status change (or conflicting reason from the other channel) does not
    # identify a second event. Keep the existing observation and flag the gap.
    lines = {(key[0], key[1], field, key[field]) for key in unique for field in (2, 3) if key[field]}
    for event in previous:
        key = tuple(getattr(event, name) or "" for name in IDENTITY)
        if key in unique:
            continue
        covered = all(source in successes and successes[source][0] <= key[0] <= successes[source][1]
                      for source in REPORTS)
        if covered or any((key[0], key[1], field, key[field]) in lines for field in (2, 3) if key[field]):
            raise AmazonAPIError("Conflicting existing return", error_code="RETURNS_INCONSISTENT")


def _download(client, source, start, end, queue, daily):
    if queue is not None:
        payload, (first, last) = queue.fetch(source, start, end, daily)
        rows = _parse(client, source, first, last, payload)
        if last < end:
            # Retain yesterday's actual interval. It does not prove today's.
            return rows, (first, last)
        return [r for r in rows if start <= r["return_date"] <= end], (start, end)

    # Clients without a marketplace-specific Reports queue (e.g. fixtures).
    # The Reports client serializes each boundary with isoformat. Supplying
    # midnight of the last day would lose nearly all its events.
    payload = client.request_and_download_report(
        report_type=REPORTS[source],
        start_date=datetime.combine(start, time.min, timezone.utc),
        end_date=datetime.combine(end, time.max, timezone.utc),
    )
    return _parse(client, source, start, end, payload), (start, end)


def _parse(client, source: str, start: date, end: date, payload) -> list[dict]:
    text = client._extract_report_document_text(payload).lstrip("\ufeff")
    first = text.partition("\n")[0]
    delimiter = max(("\t", ",", ";"), key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    fields = [client._normalize_report_key(k) for k in next(reader, [])]
    fba = source == "fba"
    dates = ("return-date", "return-request-date") if fba else ("return-request-date", "return-date")
    amounts = ("quantity", "quantity-returned") if fba else ("return-quantity", "quantity")
    orders = ("amazon-order-id", "order-id") if fba else ("order-id", "amazon-order-id")
    skus = ("sku", "seller-sku") if fba else ("merchant-sku", "sku", "seller-sku")
    # A recognized header alone is a valid empty report. Blank documents,
    # error text, shifted columns and unknown schemas must not count as zero.
    if (len(set(fields)) != len(fields) or "" in fields or "\x00" in text
            or not all(set(fields).intersection(keys) for keys in (dates, amounts, orders, ("asin", *skus)))):
        raise ValueError("Invalid Seller returns header")

    result = []
    for row in reader:
        if not row:
            continue
        if len(row) != len(fields):
            raise ValueError("Invalid Seller returns row width")
        values = dict(zip(fields, (v.strip() for v in row)))

        def get(*keys):
            return client._pick_report_value(values, *keys)

        stamp = get(*dates)
        # The shared legacy parser accepts ISO day prefixes; evidence requires
        # the entire timestamp to be valid, including any UTC offset.
        if stamp and stamp[4:5] == "-":
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            day = (parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed).date()
        else:
            day = client._parse_report_date(stamp)
        qty = get(*amounts)
        order = client._normalize_text_label(get(*orders))
        asin = client._normalize_asin(get("asin"))
        sku = client._normalize_text_label(get(*skus))
        if (day is None or not start <= day <= end or not qty or not qty.isascii()
                or not qty.isdecimal() or not 0 < int(qty) <= 2147483647 or not order or not (asin or sku)):
            raise ValueError("Incomplete Seller return event")
        reason = client._normalize_return_reason(
            get("reason", "return-reason") if fba else get("return-reason", "reason")
        )
        disposition = client._normalize_text_label(get("disposition", "status") if fba else get("resolution"))
        detailed = client._normalize_text_label(get("detailed-disposition")) if fba else None
        if any(len(label or "") > maximum for label, maximum in (
            (order, 50), (asin, 20), (sku, 100), (reason, 255), (disposition, 255), (detailed, 255),
        )):
            raise ValueError("Oversized Seller return field")
        result.append(dict(
            amazon_order_id=order, asin=asin, sku=sku, return_date=day, quantity=int(qty),
            reason=reason, disposition=disposition, detailed_disposition=detailed,
        ))
    return result


async def sync_window(service, account, client, start: date, end: date, *,
                      daily=False, queue=None, outcomes=None) -> tuple[int, bool]:
    """Collect both fulfilment sources, using the existing return-event upsert once."""
    if start > end or end >= datetime.now(timezone.utc).date():
        raise ValueError("Seller return coverage requires a closed range")
    if queue is None and getattr(client, "marketplace", None) is not None:
        queue = await asyncio.to_thread(SellerReturnReports, client, account)
    if queue is not None and (queue.account_id != account.id or queue.client is not client):
        raise AmazonAPIError("Seller queue mismatch", error_code="REPORT_SCOPE_MISMATCH")
    if outcomes is None:
        outcomes = {}
    successes = {}
    events = []
    for source in REPORTS:
        try:
            rows, window = await asyncio.to_thread(_download, client, source, start, end, queue, daily)
        except Exception as exc:
            # One channel can be cancelled for single-fulfilment sellers. Never
            # log report contents, or turn a cancelled report into a zero.
            code = getattr(exc, "error_code", type(exc).__name__)
            outcomes[source] = code
            logger.warning("Seller return report unavailable account=%s source=%s dates=%s..%s code=%s",
                           account.id, source, start, end, code)
            continue
        events.extend((source, row) for row in rows)
        successes[source] = window
        outcomes[source] = "verified" if window == (start, end) else "prior_window"

    if not successes:
        if "REPORT_PENDING" in outcomes.values():
            raise AmazonAPIError("Seller returns pending at Amazon", error_code="RETURNS_PENDING")
        raise AmazonAPIError("No verifiable Seller return reports", error_code="RETURNS_UNAVAILABLE")

    # Preserve the existing identity for reruns and overlapping imports.
    # An inconsistent quantity for one identity must not produce evidence.
    unique = {}
    by_source = {}
    for source, event in events:
        identity = tuple(event[field] or "" for field in IDENTITY)
        if identity in unique and event != unique[identity]:
            raise AmazonAPIError("Conflicting return quantities", error_code="RETURNS_INCONSISTENT")
        # Two channels can repeat the same event with different descriptive
        # fields. Do not treat conflicting descriptions as two verified returns.
        for field in ("asin", "sku"):
            if not event[field]:
                continue
            order_line = (event["return_date"], event["amazon_order_id"], field, event[field])
            if order_line in by_source and source != by_source[order_line] and identity not in unique:
                raise AmazonAPIError("Overlapping Seller return reports", error_code="RETURNS_INCONSISTENT")
            by_source.setdefault(order_line, source)
        unique[identity] = event

    if queue is not None:
        await _check_existing(service.db, account, successes, unique)
    count = await service._persist_return_rows(account, list(unique.values()))
    if count != len(unique):
        raise AmazonAPIError("Incomplete return persistence", error_code="RETURNS_INCOMPLETE")
    for source, (lower, upper) in successes.items():
        await record_interval(service.db, account.id, source, lower, upper + timedelta(days=1))
    return count, all(successes.get(source) == (start, end) for source in REPORTS)
