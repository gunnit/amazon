"""Normalize account-scoped daily CSV exports. Reject conflicts, never restate live totals."""
import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select, text, null

from app.config import settings
from app.models.amazon_account import AccountType
from app.models.advertising import (AdvertisingReportRequest as Receipt, AdvertisingCampaign as Campaign,
    AdvertisingMetrics, AdvertisingMetricsByAsin, AdvertisingKeywordMetrics)
from app.models.product import Product
from app.models.sales_data import SalesData
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
from app.services.data_extraction import ADS_CAMPAIGN_TYPES, DAILY_TOTAL_ASIN
from app.services.history_coverage import AD_REPORTS, pending_ads_days
from app.services.history_evidence import record_interval

SOURCES = ["seller", "vendor_sourcing", "vendor_sku", *AD_REPORTS]
MAX_ROWS = 50000


def columns(source, vendor=False):
    common = ["account_id", "marketplace"]
    if source == "vendor_sku":
        return common + ["asin", "sku"]
    common += ["date", "currency"]
    if source in AD_REPORTS:
        if vendor and source.startswith("sp_"):
            common += ["sales7d", "units7d", "orders7d"]
        return common + ["profile_id", "campaign_id", "campaign_name", "window", "impressions",
                         "clicks", "cost", "sales", "units", "orders"] + (
            ["asin"] if source.endswith("product") else ["keyword", "match_type"] if source.endswith("targeting") else [])
    return common + ["asin", "sales", "units"] + (["order_items"] if source == "seller" else [])


def parse_export(raw, account, source, today):
    vendor = account.account_type == AccountType.VENDOR
    if source not in SOURCES or (source not in AD_REPORTS and vendor != source.startswith("vendor")):
        raise ValueError("Source not compatible with this account")
    if len(raw) > 16000000:
        raise ValueError("Maximum CSV size is 16 MB")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if sorted(reader.fieldnames or []) != sorted(columns(source, vendor)):
        raise ValueError("Expected columns: " + ",".join(columns(source, vendor)))
    seen = set()
    empty_days = set()
    rows = defaultdict(dict)
    for index, row in enumerate(reader, 2):
        def check(ok, field):
            if not ok:
                raise ValueError(f"Line {index}: {field}")
        check(index <= MAX_ROWS + 1 and None not in row and None not in row.values(), "invalid row or file too large")
        row = {k: v.strip() for k, v in row.items()}
        check(row["account_id"] == str(account.id) and row["marketplace"] == account.marketplace_country,
              "account or marketplace mismatch")
        if "asin" in row and row.get("campaign_id") != "__EMPTY_REPORT__":
            check(re.fullmatch(r"[A-Z0-9]{10}", row["asin"]) or
                  (source in ("seller", "vendor_sourcing") and row["asin"] == DAILY_TOTAL_ASIN), "invalid ASIN")
        if source == "vendor_sku":
            sku = row["sku"]
            check(sku and sku[0] not in "=+-@" and len(sku) <= 100 and sku not in seen and
                  row["asin"] not in rows[today], "duplicate or invalid vendor SKU or ASIN")
            seen.add(sku)
            rows[today][row["asin"]] = sku
            continue
        check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"]), "use YYYY-MM-DD")
        day = date.fromisoformat(row["date"])
        check(day < today and row["currency"] == _CURRENCY_BY_MARKETPLACE.get(account.marketplace_country),
              "currency mismatch or day not closed")
        if source in AD_REPORTS:
            window = ("14d" if vendor else "7d") if source.startswith("sp_") else "native"
            check(row["window"] == window and row["profile_id"] and row["profile_id"] == account.advertising_profile_id,
                  "attribution window or profile mismatch")
            check(day not in empty_days, "data conflicts with an explicitly empty report")
            if row["campaign_id"] == "__EMPTY_REPORT__":
                scope = {"account_id", "marketplace", "date", "currency", "profile_id", "window", "campaign_id"}
                check(day not in rows and all(not row[key] for key in row.keys() - scope),
                      "empty reports must have no campaign metrics or dimension fields")
                rows[day] = {}
                empty_days.add(day)
                continue
        for field in ("sales7d", "orders7d", "units7d", "sales", "cost", "impressions", "clicks", "units", "orders", "order_items"):
            if field not in row:
                continue
            money = field in ("sales", "sales7d", "cost")
            check(re.fullmatch(r"\d{1,8}(?:\.\d{1,2})?" if money else r"\d{1,9}", row[field]),
                  f"invalid {field}, use nonnegative amounts in decimal point notation")
            row[field] = Decimal(row[field]) if money else int(row[field])
        if source in AD_REPORTS:
            check(re.fullmatch(r"[0-9]{1,50}", row["campaign_id"]) and 0 < len(row["campaign_name"]) <= 255,
                  "invalid campaign")
            if "keyword" in row:
                check(row["keyword"] and row["match_type"] in ("EXACT", "BROAD", "PHRASE"), "invalid target")
            key = (row["campaign_id"], row.get("asin"), row.get("keyword"), row.get("match_type"))
        else:
            key = row["asin"]
        check(key not in rows[day], "duplicate daily key")
        rows[day][key] = row
    if not rows:
        raise ValueError("No data")
    if source in ("seller", "vendor_sourcing"):
        for day, batch in rows.items():
            total = batch.get(DAILY_TOTAL_ASIN)
            if not total:
                raise ValueError(f"{day}: daily total missing")
            metrics = ("sales", "units", "order_items") if source == "seller" else ("sales", "units")
            for metric in metrics:
                if len(batch) > 1 and sum(r[metric] for k, r in batch.items() if k != DAILY_TOTAL_ASIN) != total[metric]:
                    raise ValueError(f"{day}: ASIN {metric} do not reconcile with daily total")
    return rows


async def _sku(db, account, batch):
    products = (await db.scalars(select(Product).where(Product.account_id == account.id).with_for_update())).all()
    by_asin = {p.asin: p for p in products}
    for asin, sku in batch.items():
        product = by_asin.get(asin)
        if not product or product.sku not in (None, "", sku) or any(p.sku == sku and p.asin != asin for p in products):
            raise ValueError(f"{asin}: unknown product or conflicting mapping")
        product.sku = sku


async def _retail(db, account, day, batch):
    vendor = account.account_type == AccountType.VENDOR
    stored = {r.asin: r for r in (await db.scalars(select(SalesData).where(
        SalesData.account_id == account.id, SalesData.date == day).with_for_update())).all()}
    if len(batch) == 1 and set(stored) - {DAILY_TOTAL_ASIN}:
        total = batch[DAILY_TOTAL_ASIN]
        children = [r for key, r in stored.items() if key != DAILY_TOTAL_ASIN]
        metrics = ({"sales": "shipped_revenue", "units": "shipped_units"} if vendor else
                   {"sales": "ordered_product_sales", "units": "units_ordered", "order_items": "total_order_items"})
        for field, attr in metrics.items():
            if (any(r.currency != total["currency"] or getattr(r, attr) is None for r in children)
                    or sum(getattr(r, attr) for r in children) != total[field]):
                raise ValueError(f"{day}: existing ASIN {field} do not reconcile with daily total")
    if len(batch) > 1 and set(stored) - batch.keys():
        raise ValueError(f"{day}: missing existing ASIN in this snapshot")
    for asin, row in batch.items():
        fields = (dict(shipped_units=row["units"], shipped_revenue=row["sales"]) if vendor else
                  dict(ordered_product_sales=row["sales"], units_ordered=row["units"], total_order_items=row["order_items"]))
        record = stored.get(asin)
        if record is None:
            record = SalesData(account_id=account.id, date=day, asin=asin, currency=row["currency"])
            if vendor:
                record.ordered_product_sales = record.units_ordered = record.total_order_items = null()
            db.add(record)
        elif record.currency != row["currency"]:
            raise ValueError(f"{day}: existing currency mismatch")
        for field, value in fields.items():
            if getattr(record, field) not in (None, value):
                raise ValueError(f"{day}: conflicting {field} for {asin}")
            setattr(record, field, value)
        if not vendor and asin == DAILY_TOTAL_ASIN and len(batch) > 1:
            record.asin_report_at = datetime.now(timezone.utc)


async def _ads(db, account, source, rows, digest):
    reserved = await pending_ads_days(db, account, min(rows), max(rows))
    if not reserved[source].isdisjoint(rows):
        raise ValueError("A matching Amazon report is pending. Recheck after it finishes.")
    profile = account.advertising_profile_id
    vendor_sp = source.startswith("sp_") and account.account_type == AccountType.VENDOR
    kind = ADS_CAMPAIGN_TYPES[source[:2]]

    def same_format(campaign):
        # Match ad_format() in the coverage and attribution queries.
        key = re.sub(r"[_ -]", "", (campaign.campaign_type or "").lower())
        return key in (source[:2], kind.lower())

    campaigns = {c.campaign_id: c for c in (await db.scalars(select(Campaign).where(
        Campaign.account_id == account.id))).all()}
    for batch in rows.values():
        for key, row in batch.items():
            ext = key[0]
            if ext not in campaigns:
                campaigns[ext] = Campaign(account_id=account.id, campaign_id=ext,
                                          campaign_name=row["campaign_name"], campaign_type=kind, state="unknown")
                db.add(campaigns[ext])
            if not same_format(campaigns[ext]):
                raise ValueError("Campaign format mismatch")
    await db.flush()
    model = (AdvertisingMetricsByAsin if source.endswith("product") else
             AdvertisingKeywordMetrics if source.endswith("targeting") else AdvertisingMetrics)
    existing = defaultdict(dict)
    query = select(model, Campaign.campaign_id).join(Campaign, model.campaign_id == Campaign.id).where(
        Campaign.account_id == account.id, model.date.in_(list(rows)))
    for record, ext in (await db.execute(query.with_for_update())).all():
        if same_format(campaigns[ext]):
            existing[record.date][(ext, getattr(record, "asin", None), getattr(record, "keyword", None),
                                    getattr(record, "match_type", None))] = record
    provider_days = set()
    for receipt in await db.scalars(select(Receipt).where(
        Receipt.account_id == account.id, Receipt.profile_id == profile, Receipt.report_type == source,
        Receipt.start_date <= max(rows), Receipt.end_date >= min(rows), Receipt.status.in_(("pending", "completed"))
    )):
        overlap = {d for d in rows if receipt.start_date <= d <= receipt.end_date}
        if overlap and receipt.status == "pending":
            raise ValueError("A matching Amazon report is pending. Recheck after it finishes.")
        provider_days.update(overlap)
    for day, batch in rows.items():
        if day in provider_days and set(existing[day]) != set(batch):
            raise ValueError(f"{day}: do not replace verified Amazon report keys")
        if set(existing[day]) - batch.keys():
            raise ValueError(f"{day}: incomplete snapshot, existing advertising keys missing")
        for key, row in batch.items():
            campaign, asin, keyword, match = key
            values = dict(impressions=row["impressions"], clicks=row["clicks"], cost=row["cost"])
            if vendor_sp:
                values.update(attributed_sales_7d=row["sales7d"], attributed_units_ordered_7d=row["units7d"],
                              attributed_orders=row["orders7d"], attributed_sales_14d=row["sales"], attributed_units_ordered_14d=row["units"],
                              attributed_orders_14d=row["orders"])
            else:
                values.update(attributed_sales_7d=row["sales"], attributed_units_ordered_7d=row["units"],
                              attributed_orders=row["orders"])
            if key in existing[day]:
                record = existing[day][key]
                for field, value in values.items():
                    if getattr(record, field) not in (None, value):
                        raise ValueError(f"{day}: conflicting advertising value in {field}")
                    setattr(record, field, value)
            else:
                if asin:
                    values.update(account_id=account.id, asin=asin)
                if keyword:
                    values.update(keyword=keyword, match_type=match)
                db.add(model(campaign_id=campaigns[campaign].id, date=day, **values))
        if day not in provider_days:
            db.add(Receipt(account_id=account.id, profile_id=profile, report_type=source, status="completed",
                           report_id=f"csv:{source}:{digest}:{day}", start_date=day, end_date=day))


async def import_archive(db, account, source, raw, *, confirm=None):
    """Call inside a dedicated transaction. Preview validates the same writes in a rolled-back savepoint."""
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise ValueError("Historical imports are disabled for simulated data")
    digest = hashlib.sha256(raw).hexdigest()
    if confirm is not None and confirm != digest:
        raise ValueError("The reviewed file has changed")
    rows = parse_export(raw, account, source, date.today())
    scope = f"ads-apply:{account.id}:{account.advertising_profile_id}" if source in AD_REPORTS else f"history:{account.id}"
    if source == "seller":
        scope = f"seller-asin:{account.id}"
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:scope,0))"), {"scope": scope})
    from app.services.history_evidence import HistoryEvidence
    previous = await db.scalar(select(HistoryEvidence).where(HistoryEvidence.account_id == account.id,
        HistoryEvidence.source == source, HistoryEvidence.digest == digest))
    result = dict(sha256=digest, source=source, rows=sum(map(len, rows.values())), days=len(rows),
                  empty_days=sum(not batch for batch in rows.values()),
                  start=min(rows), end=max(rows), applied=False, duplicate=previous is not None)
    if previous:
        return result
    async with db.begin_nested() as tx:
        if source == "vendor_sku":
            await _sku(db, account, next(iter(rows.values())))
        elif source in AD_REPORTS:
            await _ads(db, account, source, rows, digest)
        else:
            if source == "vendor_sourcing":
                from app.models.vendor_sales_report import PENDING_SALES_STATUSES, VendorSalesReportRequest as Vendor
                pending = await db.execute(select(Vendor.start_date, Vendor.end_date).where(
                    Vendor.account_id == account.id, Vendor.marketplace_id == account.marketplace_id,
                    Vendor.report_period == "DAY", Vendor.distributor_view == "SOURCING",
                    Vendor.retired_by_candidate_id.is_(None), Vendor.status.in_(PENDING_SALES_STATUSES),
                    Vendor.start_date <= max(rows), Vendor.end_date >= min(rows),
                ))
                if any(start <= d <= end for start, end in pending for d in rows):
                    raise ValueError("A matching Vendor report is pending. Recheck after it finishes.")
            for day, batch in rows.items():
                await _retail(db, account, day, batch)
        await db.flush()
        for day in rows:
            await record_interval(db, account.id, source, day, day + timedelta(days=1), digest)
        if confirm is None:
            await tx.rollback()
        else:
            result["applied"] = True
    return result
