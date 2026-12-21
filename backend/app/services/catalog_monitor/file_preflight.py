"""A read-only Vendor Listings check. Never attach recovered identifiers to an ORM row."""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter, defaultdict
from time import monotonic

from app.models.catalog_monitor import CatalogChangeRequest
from app.services.catalog_monitor.changes import build_listings_feed, is_file_only, variation_patches
from app.services.product_sku import read_vendor_listings, scoped_listing_skus, vendor_identifier_scope

logger = logging.getLogger(__name__)
_ASIN = re.compile(r"[A-Z0-9]{10}")
_TYPE = re.compile(r"[A-Z0-9_]{1,100}")


def _parent(row):
    return (row.summary or {}).get("parent_asin") if row.kind == "variation_restore" else None


def _listing_matches(items, safe, marketplace):
    """Both the SKU and type must come from the exact marketplace/ASIN summary."""
    matches = defaultdict(set)
    for item in items:
        sku = item.get("sku")
        for summary in item.get("summaries") or []:
            asin = summary.get("asin")
            if summary.get("marketplaceId") != marketplace or asin not in safe:
                continue
            if not sku or sku != safe[asin] or re.fullmatch(r"\d{8}|\d{13}", sku):
                continue
            kind = summary.get("productType")
            matches[asin].add((sku, kind if isinstance(kind, str) and _TYPE.fullmatch(kind) else None))
    return {asin: next(iter(values)) for asin, values in matches.items() if len(values) == 1}


async def _lookup(db, organization, account, asins):
    deadline = monotonic() + 16
    scope = await vendor_identifier_scope(db, organization.id, account.id, allow_discovery=True)
    if not scope:
        return {}, None, "identity"
    items = await read_vendor_listings(db, organization, scope, asins, deadline)
    if items is None:
        return {}, None, "identity"
    safe = await scoped_listing_skus(db, account, asins, items)
    # A PO-derived party can scope a read. Only a stored, scoped Vendor code can address a feed.
    return _listing_matches(items, safe, account.marketplace_id), scope[2], None


def _market_matches(value, marketplace):
    if isinstance(value, dict):
        return all(
            child == marketplace if key in ("marketplace_id", "marketplaceId") else _market_matches(child, marketplace)
            for key, child in value.items()
        )
    return not isinstance(value, list) or all(_market_matches(child, marketplace) for child in value)


def _patches(row, parent_sku, marketplace):
    patches = (row.payload or {}).get("patches")
    summary = row.summary or {}
    if row.operation != "PATCH" or not patches or not isinstance(patches, list):
        return None
    if row.kind == "variation_restore":
        # Only substitute the placeholder in the exact relationship that was reviewed.
        previous = summary.get("parent_sku") or _parent(row)
        theme = summary.get("variation_theme")
        if not parent_sku or patches != variation_patches(previous, theme, marketplace):
            return None
        return variation_patches(parent_sku, theme, marketplace)
    if row.kind not in {"bulk_update", "content_restore"} or summary.get("parent_sku_missing"):
        return None
    for patch in patches:
        if (not isinstance(patch, dict) or patch.get("op") != "replace"
                or not re.fullmatch(r"/attributes/[A-Za-z0-9_]+", patch.get("path") or "")
                or patch["path"] in {"/attributes/child_parent_sku_relationship", "/attributes/parentage_level"}
                or not isinstance(patch.get("value"), list) or not patch["value"]
                or not _market_matches(patch, marketplace)):
            return None
    return patches


def _prepare(row, matches, code, marketplace, problem):
    sku, product_type = matches.get(row.asin, (None, None))
    parent_sku = matches.get(_parent(row), (None, None))[0]
    summary = row.summary or {}
    result = {"id": str(row.id), "sku": sku, "product_type": product_type, "parent_sku": parent_sku}
    if problem:
        return {**result, "reason": problem}, None
    if not sku:
        return {**result, "reason": "sku"}, None
    if not product_type:
        return {**result, "reason": "type"}, None
    if row.kind == "variation_restore" and (not parent_sku or parent_sku == sku):
        return {**result, "reason": "parent"}, None
    if any(old and old != new for old, new in (
        (row.sku, sku), (row.product_type, product_type), (summary.get("parent_sku"), parent_sku),
    )):
        return {**result, "reason": "conflict"}, None
    patches = _patches(row, parent_sku, marketplace)
    if not patches:
        return {**result, "reason": "manual"}, None
    if not code:
        return {**result, "reason": "identity"}, None
    if row.status != "approved":
        return {**result, "reason": "approval"}, None
    # A fresh transient object prevents accidental persistence or mutation of approved content.
    message = CatalogChangeRequest(id=row.id, sku=sku, product_type=product_type,
                                   operation="PATCH", payload={"patches": patches})
    return {**result, "reason": None}, message


async def vendor_file_preflight(db, organization, account, rows):
    rows = [r for r in rows if r.account_id == account.id and is_file_only(r)
            and r.status in {"approved", "file_only"} and r.kind != "new_item"]
    asins = sorted({a for r in rows for a in (r.asin, _parent(r))
                    if isinstance(a, str) and _ASIN.fullmatch(a)})
    matches, code, problem = {}, None, "sku"
    if asins:
        try:
            matches, code, problem = await asyncio.wait_for(_lookup(db, organization, account, asins), 16)
        except Exception as exc:
            logger.warning("Vendor file preflight unavailable: %s", type(exc).__name__)
            problem = "unavailable"

    approved_counts = Counter(r.asin for r in rows if r.status == "approved")
    checks, verified = [], []
    for row in rows:
        check, message = _prepare(row, matches, code, account.marketplace_id, problem)
        if message is not None and approved_counts[row.asin] > 1:
            check["reason"], message = "duplicate", None
        checks.append(check)
        if message is not None:
            verified.append(message)
    feed = build_listings_feed(verified, code, account.marketplace_id) if verified and code else None
    return {"checks": checks, "feed": feed.document if feed else None}
