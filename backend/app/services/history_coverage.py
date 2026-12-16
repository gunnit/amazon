"""Plan bounded gap repair from observations, never from first/last campaign dates."""
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func, or_, select

from app.config import settings
from app.models.advertising import (AdvertisingReportRequest as Receipt, AdvertisingCampaign as Campaign,
                                    AdvertisingMetrics, AdvertisingMetricsByAsin, AdvertisingKeywordMetrics)
from app.models.amazon_account import AccountType
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.vendor_sales_report import VendorSalesReportRequest as VendorReceipt
from app.services.catalog_service import _marketplace_currency
from app.services.data_extraction import (ADS_LOOKBACK_DAYS, ADS_REPORTS_BY_PRODUCT, DAILY_TOTAL_ASIN,
                                          VENDOR_REPORT_LAG_DAYS)
from app.services.seller_product_reports import current_seller_day

ONE = timedelta(days=1)
AD_REPORTS = [kind for kinds in ADS_REPORTS_BY_PRODUCT.values() for kind in kinds]


def span(first, last):
    return {first + timedelta(days=n) for n in range((last - first).days + 1)}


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
        return today - (ADS_LOOKBACK_DAYS[source[:2]] - 1) * ONE, today - ONE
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


async def audit(db, account, first, last, today=None):
    today = today or date.today()
    vendor = account.account_type == AccountType.VENDOR
    days = span(first, last)
    valid = defaultdict(set)
    pending = defaultdict(set)
    latest_error = {}
    spend = (await db.execute(select(
        func.sum(AdvertisingMetrics.cost), func.count(func.distinct(AdvertisingMetrics.date))
    ).join(Campaign, Campaign.id == AdvertisingMetrics.campaign_id).where(
        Campaign.account_id == account.id, AdvertisingMetrics.date.between(first, last)
    ))).one()
    daily = (await db.execute(select(
        SalesData.date, SalesData.ordered_product_sales, SalesData.shipped_revenue,
        SalesData.shipped_units, current_seller_day(SalesData)
    ).where(SalesData.account_id == account.id, SalesData.date.between(first, last),
            SalesData.asin == DAILY_TOTAL_ASIN))).all()
    for day, ordered, shipped, units, reported in daily:
        if (vendor and shipped is not None and units is not None) or (not vendor and ordered is not None):
            valid["retail"].add(day)
            if reported and not vendor:
                valid["asin"].add(day)
    if vendor:
        valid["asin"] = set(await db.scalars(select(SalesData.date).where(
            SalesData.account_id == account.id, SalesData.date.between(first, last),
            SalesData.asin != DAILY_TOTAL_ASIN, SalesData.shipped_revenue.is_not(None)
        ).distinct()))
        for row in (await db.scalars(select(VendorReceipt).where(
            VendorReceipt.account_id == account.id, VendorReceipt.marketplace_id == account.marketplace_id,
            VendorReceipt.distributor_view == "SOURCING", VendorReceipt.retired_by_candidate_id.is_(None),
            VendorReceipt.start_date <= last, VendorReceipt.end_date >= first, VendorReceipt.report_period == "DAY",
        ).order_by(VendorReceipt.requested_at))).all():
            if row.status == "pending":
                for src in ("retail", "asin"):
                    pending[src].update(span(max(first, row.start_date), min(last, row.end_date)))
            if row.last_error_code:
                latest_error["retail"] = row.last_error_code
    profile = account.advertising_profile_id or settings.AMAZON_ADS_PROFILE_ID
    for row in (await db.scalars(select(Receipt).where(
        Receipt.account_id == account.id, Receipt.profile_id == profile, Receipt.start_date <= last,
        Receipt.end_date >= first, Receipt.report_type.in_(AD_REPORTS)
    ).order_by(Receipt.requested_at, Receipt.id))).all():
        src = row.report_type
        scope = span(max(first, row.start_date), min(last, row.end_date))
        if row.status == "completed":
            valid[src].update(scope)
            pending[src] -= scope
        elif row.status == "pending":
            pending[src].update(scope)
        elif row.last_error_code:
            latest_error[src] = row.last_error_code
    # A legacy, otherwise completed report can lack conversions for just one day.
    incomplete = defaultdict(set)
    for model, suffix in [(AdvertisingMetrics, "campaigns"), (AdvertisingMetricsByAsin, "advertised_product"),
                          (AdvertisingKeywordMetrics, "keyword_targeting")]:
        checks = [model.attributed_orders.is_(None), model.attributed_sales_7d.is_(None)]
        if vendor:
            checks = [model.attributed_orders_14d.is_(None), model.attributed_sales_14d.is_(None),
                      model.attributed_units_ordered_14d.is_(None)]
        query = select(model.date).join(Campaign, Campaign.id == model.campaign_id).where(
            Campaign.account_id == account.id, model.date.between(first, last),
            func.lower(func.replace(Campaign.campaign_type, "_", "")).in_(["sp", "sponsoredproducts"]),
            or_(*checks)).distinct()
        src = "sp_" + suffix
        incomplete[src] = set(await db.scalars(query))
        valid[src] -= incomplete[src]
    sections = []
    for src in ["retail", "asin", *AD_REPORTS]:
        lo, hi = horizons(account, src, today)
        sections.append(dict(source=src, earliest=lo, settled=hi, error=latest_error.get(src),
                             missing_conversions=len(incomplete[src]), **partition(
                                 days, valid[src], pending[src] - valid[src], lo, hi)))
    no_sku = await db.scalar(select(func.count()).select_from(Product).where(
        Product.account_id == account.id, Product.is_active.is_(True), func.coalesce(Product.sku, "") == ""))
    return dict(account_id=account.id, name=account.account_name, market=account.marketplace_country,
                currency=_marketplace_currency(account.marketplace_country),
                spend=spend[0], spend_days=spend[1], expected=len(days),
                kind=account.account_type.value, missing_sku=no_sku,
                ads_connected=bool(profile), sync_error=account.sync_error_code, sections=sections)
