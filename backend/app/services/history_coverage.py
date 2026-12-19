"""Plan bounded gap repair from observations, never from first/last campaign dates."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, null, or_, select

from app.models.advertising import (AdvertisingReportRequest as Receipt, AdvertisingCampaign as Campaign,
                                    AdvertisingMetrics, AdvertisingMetricsByAsin, AdvertisingKeywordMetrics)
from app.models.ads_history import AdsHistoryBatch
from app.models.amazon_account import AccountType
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.vendor_sales_report import PENDING_SALES_STATUSES, VendorSalesReportRequest as VendorReceipt
from app.services.catalog_service import _marketplace_currency
from app.services.ads_attribution import ad_format
from app.services.ads_history_plan import earliest
from app.services.data_extraction import ADS_CAMPAIGN_TYPES, ADS_REPORTS_BY_PRODUCT, VENDOR_REPORT_LAG_DAYS
from app.services.product_sku import catalog_sku
from app.services.analytics_service import AnalyticsService

ONE = timedelta(days=1)
SELLER_REPORTS = ["orders", "returns"]
AD_REPORTS = [kind for kinds in ADS_REPORTS_BY_PRODUCT.values() for kind in kinds]


def has_ads_grant(account):
    return bool((account.advertising_profile_id or "").strip()
                and (account.advertising_refresh_token_encrypted or "").strip())


def span(first, last):
    return {first + timedelta(days=n) for n in range((last - first).days + 1)}


async def pending_ads_days(db, account, first, last):
    """Reserve only active batches for the exact profile, market and account type."""
    pending = defaultdict(set)
    if not account.advertising_profile_id:
        return pending
    batch = AdsHistoryBatch
    member = batch.member(account)
    query = select(batch.members, batch.source, batch.start_date, batch.end_date).where(
        batch.organization_id == account.organization_id,
        batch.status.in_(("queued", "waiting")),
        batch.start_date <= last, batch.end_date >= first,
    )
    for members, source, start, end in await db.execute(query):
        if member not in members:
            continue
        days = span(max(first, start), min(last, end))
        for report in AD_REPORTS:
            if source == report or (source == "campaigns" and report.endswith("_campaigns")):
                pending[report].update(days)
    return pending


def runs(days, limit=5000):
    windows = []
    for day in sorted(days):
        if not windows or day != windows[-1][1] + ONE or (day - windows[-1][0]).days >= limit:
            windows.append([day, day])
        else:
            windows[-1][1] = day
    return windows


def horizons(account, source, today):
    if source in AD_REPORTS:
        return earliest(today), today - ONE
    vendor = account.account_type == AccountType.VENDOR
    year = today.year - (4 if vendor else 2)
    try:
        start = today.replace(year=year)
    except ValueError:
        start = today.replace(year=year, day=28)
    return start, today - (VENDOR_REPORT_LAG_DAYS if vendor else 2) * ONE


def partition(days, complete, pending, earliest, settled):
    gaps = days - complete - pending
    return dict(observed=len(complete & days), expected=len(days), pending=len(pending & days),
                recoverable=runs({d for d in gaps if earliest <= d <= settled}),
                archive=runs({d for d in gaps if d < earliest}),
                recent=len({d for d in gaps if d > settled}))


def _legacy_inactive_since():
    """Only the old all-zero campaign shape can be superseded by a verified report."""
    m = AdvertisingMetrics
    inactive = and_(
        m.impressions == 0, m.clicks == 0, m.cost == 0,
        m.attributed_orders.is_(None), m.attributed_orders_14d.is_(None),
        *(getattr(m, f"attributed_{field}_{window}d") == 0
          for field in ("sales", "units_ordered") for window in (1, 7, 14, 30)),
        *(~select(1).where(child.campaign_id == m.campaign_id, child.date == m.date).exists()
          for child in (AdvertisingMetricsByAsin, AdvertisingKeywordMetrics)),
    )
    return case((inactive, m.created_at))


async def audit(db, account, first, last, today=None):
    today = today or date.today()
    vendor = account.account_type == AccountType.VENDOR
    days = span(first, last)
    valid = defaultdict(set)
    pending = defaultdict(set)
    latest_error = {}
    # Aggregate only campaign rows, never add overlapping ASIN / keyword reports.
    # Keep every observed format (even a legacy unknown label) in the grand total.
    spend_rows = (await db.execute(select(
        AdvertisingMetrics.date, ad_format(Campaign.campaign_type), func.sum(AdvertisingMetrics.cost)
    ).join(Campaign, Campaign.id == AdvertisingMetrics.campaign_id).where(
        Campaign.account_id == account.id, AdvertisingMetrics.date.between(first, last)
    ).group_by(AdvertisingMetrics.date, Campaign.campaign_type))).all()
    currency = _marketplace_currency(account.marketplace_country)
    service = AnalyticsService(db)
    for src in ("retail", "asin"):
        valid[src] = set(await db.scalars(select(SalesData.date).where(
            SalesData.account_id == account.id, SalesData.date.between(first, last),
            service._retail_proof([account.id], first, last, src == "asin", currency),
            *([SalesData.shipped_units.is_not(None)] if vendor else []),
        )))
    if not vendor:
        from app.services.history_evidence import HistoryEvidence, covers, seller_return_days, utc
        from app.services.order_hours import _ZONES
        valid["returns"] = {day for _, day in await seller_return_days(db, [account.id], first, last)}
        zone = ZoneInfo(_ZONES.get(account.marketplace_country.upper(), "UTC"))
        def midnight(day):
            return utc(datetime.combine(day, time.min, zone))
        proof = (await db.execute(select(HistoryEvidence.start_at, HistoryEvidence.end_at).where(
            HistoryEvidence.account_id == account.id, HistoryEvidence.source == "orders",
            HistoryEvidence.start_at < midnight(last + ONE), HistoryEvidence.end_at > midnight(first)
        ).order_by(HistoryEvidence.start_at))).all()
        # Merge overlapping incremental syncs once before testing local calendar days.
        intervals = []
        for lower, upper in proof:
            if intervals and lower <= intervals[-1][1]:
                intervals[-1][1] = max(upper, intervals[-1][1])
            else:
                intervals.append([lower, upper])
        valid["orders"] = {d for d in days if covers(intervals, midnight(d), midnight(d + ONE))}
    if vendor:
        for row in (await db.scalars(select(VendorReceipt).where(
            VendorReceipt.account_id == account.id, VendorReceipt.marketplace_id == account.marketplace_id,
            VendorReceipt.distributor_view == "SOURCING", VendorReceipt.retired_by_candidate_id.is_(None),
            VendorReceipt.start_date <= last, VendorReceipt.end_date >= first, VendorReceipt.report_period == "DAY",
        ).order_by(VendorReceipt.requested_at))).all():
            if row.status in PENDING_SALES_STATUSES:
                for src in ("retail", "asin"):
                    pending[src].update(span(max(first, row.start_date), min(last, row.end_date)))
            if row.last_error_code:
                latest_error["retail"] = row.last_error_code
    # Only the profile explicitly linked to this account can prove its coverage.
    profile = account.advertising_profile_id or None
    verified_at = {}
    for row in (await db.scalars(select(Receipt).where(
        Receipt.account_id == account.id, Receipt.profile_id == profile, Receipt.start_date <= last,
        Receipt.end_date >= first, Receipt.report_type.in_(AD_REPORTS)
    ).order_by(Receipt.requested_at, Receipt.id))).all():
        src = row.report_type
        scope = span(max(first, row.start_date), min(last, row.end_date))
        if row.status == "completed":
            valid[src].update(scope)
            pending[src] -= scope
            if src.endswith("_campaigns"):
                verified = row.report_id.startswith((f"history:{src}:", f"v1:{src}:"))
                for day in scope:
                    verified_at[src, day] = row.requested_at if verified else None
        elif row.status == "pending":
            pending[src].update(scope)
        elif row.last_error_code:
            latest_error[src] = row.last_error_code
    # A legacy, otherwise completed report can lack conversions for just one day.
    incomplete = defaultdict(set)
    formats = {name.lower(): code for code, name in ADS_CAMPAIGN_TYPES.items()}
    format_key = ad_format(Campaign.campaign_type)
    for model, suffix in [(AdvertisingMetrics, "campaigns"), (AdvertisingMetricsByAsin, "advertised_product"),
                          (AdvertisingKeywordMetrics, "keyword_targeting")]:
        missing = or_(model.attributed_orders.is_(None), model.attributed_sales_7d.is_(None))
        if vendor:
            sp = format_key.in_(["sp", "sponsoredproducts"])
            missing_14d = or_(model.attributed_orders_14d.is_(None), model.attributed_sales_14d.is_(None),
                              model.attributed_units_ordered_14d.is_(None))
            missing = (sp & missing_14d) | (~sp & missing)
        legacy = _legacy_inactive_since() if model is AdvertisingMetrics else null()
        query = select(model.date, format_key, legacy).join(Campaign, Campaign.id == model.campaign_id).where(
            Campaign.account_id == account.id, model.date.between(first, last), missing).distinct()
        for day, key, created in await db.execute(query):
            src = f"{formats.get(key, key)}_{suffix}"
            if src in AD_REPORTS:
                # A complete later v1 file also covers inactive days. Leave
                # unknown orders untouched and still check every active row.
                checked = verified_at.get((src, day))
                if created and checked and checked > created:
                    continue
                incomplete[src].add(day)
                valid[src].discard(day)
    # An older completed receipt may still lack conversions. Keep a queued
    # replacement pending for those dates, and prefer all fully verified days.
    for src, reserved in (await pending_ads_days(db, account, first, last)).items():
        pending[src].update(reserved)
    sections = []
    sources = ["retail", "asin", *AD_REPORTS]
    if not vendor:
        sources.extend(SELLER_REPORTS)
    for src in sources:
        lo, hi = horizons(account, src, today)
        sections.append(dict(source=src, earliest=lo, settled=hi, error=latest_error.get(src),
                             missing_conversions=len(incomplete[src]), **partition(
                                 days, valid[src], pending[src] - valid[src], lo, hi)))
    no_sku = await db.scalar(select(func.count()).select_from(Product).where(
        Product.account_id == account.id, Product.is_active.is_(True), catalog_sku().is_(None)))
    spend, spend_days, spend_months = _spend_summary(spend_rows, days, valid, formats)
    return dict(account_id=account.id, name=account.account_name, market=account.marketplace_country,
                currency=_marketplace_currency(account.marketplace_country),
                spend=spend, spend_days=spend_days, spend_months=spend_months, expected=len(days),
                kind=account.account_type.value, missing_sku=no_sku,
                ads_connected=has_ads_grant(account), sync_error=account.sync_error_code, sections=sections)


def _spend_summary(rows, days, valid, formats):
    """Distinguish a confirmed inactive day from a missing campaign report."""
    months = {}
    for day in sorted(days):
        key = day.replace(day=1)
        bucket = months.setdefault(key, dict(start=day, end=day, verified=0, amounts={}))
        bucket["end"] = day
        bucket["verified"] += int(all(day in valid[src] for src in AD_REPORTS if src.endswith("_campaigns")))
    observed = set()
    total = None
    for day, kind, amount in rows:
        if amount is None:
            continue
        key = formats.get(kind, kind)
        if key not in ("sp", "sb", "sd"):
            key = "other"
        observed.add(day)
        amounts = months[day.replace(day=1)]["amounts"]
        amounts[key] = amounts.get(key, 0) + amount
        total = (total or 0) + amount
    for item in months.values():
        if item["verified"] == (item["end"] - item["start"]).days + 1:
            for key in ("sp", "sb", "sd"):
                item["amounts"].setdefault(key, 0)
    if total is None and days and sum(m["verified"] for m in months.values()) == len(days):
        total = 0
    return total, len(observed), list(months.values())
