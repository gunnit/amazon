"""Ranged Seller return reports. Only closed, fully parsed intervals prove coverage."""
from __future__ import annotations

import asyncio
import csv
import io
import logging
from datetime import date, datetime, time, timedelta, timezone

from app.core.exceptions import AmazonAPIError
from app.services.history_evidence import record_interval

logger = logging.getLogger(__name__)
REPORTS = {
    "fba": "GET_FBA_FULFILLMENT_CUSTOMER_RETURNS_DATA",
    "mfn": "GET_FLAT_FILE_RETURNS_DATA_BY_RETURN_DATE",
}


def _download(client, source: str, start: date, end: date) -> list[dict]:
    # The Reports client serializes each boundary with isoformat. Supplying
    # midnight of the last day would lose nearly all its events.
    payload = client.request_and_download_report(
        report_type=REPORTS[source],
        start_date=datetime.combine(start, time.min, timezone.utc),
        end_date=datetime.combine(end, time.max, timezone.utc),
    )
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
            day = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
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


async def sync_window(service, account, client, start: date, end: date) -> tuple[int, bool]:
    """Collect both fulfilment sources, using the existing return-event upsert once."""
    if start > end or end >= datetime.now(timezone.utc).date():
        raise ValueError("Seller return coverage requires a closed range")
    successes = []
    events = []
    for source in REPORTS:
        try:
            rows = await asyncio.to_thread(_download, client, source, start, end)
        except Exception as exc:
            # One channel can be cancelled for single-fulfilment sellers. Never
            # log report contents, or turn a cancelled report into a zero.
            logger.warning("Seller return report unavailable account=%s source=%s dates=%s..%s code=%s",
                           account.id, source, start, end, getattr(exc, "error_code", type(exc).__name__))
            continue
        events.extend((source, row) for row in rows)
        successes.append(source)

    if not successes:
        raise AmazonAPIError("No verifiable Seller return reports", error_code="RETURNS_UNAVAILABLE")

    # Preserve the existing identity for reruns and overlapping imports.
    # An inconsistent quantity for one identity must not produce evidence.
    unique = {}
    by_source = {}
    for source, event in events:
        identity = tuple(event[field] or "" for field in (
            "return_date", "amazon_order_id", "asin", "sku", "reason", "disposition", "detailed_disposition",
        ))
        if identity in unique and event != unique[identity]:
            raise AmazonAPIError("Conflicting return quantities", error_code="RETURNS_INCONSISTENT")
        # Two channels can repeat the same event with different descriptive
        # fields. Do not treat conflicting descriptions as two verified returns.
        order_line = (event["return_date"], event["amazon_order_id"], event["asin"] or event["sku"])
        if order_line in by_source and source != by_source[order_line] and identity not in unique:
            raise AmazonAPIError("Overlapping Seller return reports", error_code="RETURNS_INCONSISTENT")
        by_source.setdefault(order_line, source)
        unique[identity] = event

    count = await service._persist_return_rows(account, list(unique.values()))
    if count != len(unique):
        raise AmazonAPIError("Incomplete return persistence", error_code="RETURNS_INCOMPLETE")
    for source in successes:
        await record_interval(service.db, account.id, source, start, end + timedelta(days=1))
    return count, len(successes) == len(REPORTS)
