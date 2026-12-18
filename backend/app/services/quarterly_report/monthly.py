"""Monthly activity review for a single account, using only stored Amazon observations."""
from __future__ import annotations

import asyncio
import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, func, select

from app.models.advertising import AdvertisingCampaign as Campaign, AdvertisingKeywordMetrics, AdvertisingMetrics
from app.models.product import Product
from app.models.sales_data import SalesData
from app.services.ads_attribution import complete_sum, console_orders, console_sales
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.quarterly_report.data import EURO_MARKETPLACES, QuarterScope, fetch_accounts, ratio
from app.services.sales_metrics import display_revenue_expr, display_units_expr
from app.services.seller_product_reports import export_product_source

TOP = 8


@dataclass(frozen=True)
class Month:
    first: date
    retail_days: int
    ads_coverage: str
    revenue: Decimal | None = None
    units: int | None = None
    spend: Decimal | None = None
    clicks: int | None = None
    orders: int | None = None
    sales: Decimal | None = None

    @property
    def days(self):
        return calendar.monthrange(self.first.year, self.first.month)[1]

    def totals(self):
        """Never promote a measured subset to a monthly KPI or calculate ratios on it."""
        revenue = self.revenue if self.retail_days == self.days else None
        ads = self.ads_coverage == "full"
        sales, spend = (self.sales, self.spend) if ads else (None, None)
        split = revenue is not None and sales is not None and 0 <= sales <= revenue
        return {
            "revenue": revenue, "units": self.units if self.retail_days == self.days else None,
            "sales": sales, "spend": spend, "clicks": self.clicks if ads else None,
            "orders": self.orders if ads else None, "roas": ratio(sales, spend),
            "cpc": ratio(spend, self.clicks), "organic": revenue - sales if split else None,
            "share": ratio(sales, revenue) if split else None,
        }


@dataclass
class Review:
    language: str
    country: str
    currency: str
    vendor: bool
    name: str | None  # None means presentation mode. No source identifiers are fetched for the detail pages.
    current: Month
    previous: Month
    campaigns: list = field(default_factory=list)
    targets: list = field(default_factory=list)
    products: list = field(default_factory=list)


def _ads_columns(model):
    return (
        complete_sum(model.cost).label("spend"),
        complete_sum(model.clicks).label("clicks"),
        complete_sum(console_orders(model)).label("orders"),
        complete_sum(console_sales(model)).label("sales"),
    )


def _ads_query(model, account_id, first, last, *dimensions):
    return (
        select(*dimensions, *_ads_columns(model))
        .select_from(model).join(Campaign, Campaign.id == model.campaign_id)
        .where(Campaign.account_id == account_id, model.date.between(first, last))
    )


async def _month(db, account_id, currency, first, last, coverage):
    # One unique account total per date. Never add product rows to those totals.
    revenue = display_revenue_expr()
    retail = (await db.execute(select(
        func.count().label("days"), func.sum(revenue).label("revenue"),
        complete_sum(display_units_expr()).label("units"),
    ).where(
        SalesData.account_id == account_id, SalesData.date.between(first, last),
        SalesData.asin == DAILY_TOTAL_ASIN, SalesData.currency == currency, revenue.is_not(None),
    ))).one()
    ads = (await db.execute(_ads_query(AdvertisingMetrics, account_id, first, last))).one()
    return Month(first, retail.days, coverage, retail.revenue, retail.units, ads.spend,
                 ads.clicks, ads.orders, ads.sales)


async def _ranked_ads(db, model, account_id, first, last):
    if model is AdvertisingMetrics:
        dimensions = (Campaign.campaign_name.label("name"), Campaign.campaign_type.label("kind"), Campaign.id)
    else:
        dimensions = (model.keyword.label("name"), model.match_type.label("kind"))
    # Targeting reports measure bid targets, not customer search queries.
    rows = _ads_query(model, account_id, first, last, *dimensions).group_by(*dimensions).subquery()
    query = select(rows).where(
        (rows.c.spend > 0) | (rows.c.clicks > 0) | (rows.c.sales > 0)
    ).order_by(rows.c.sales.desc().nulls_last(), rows.c.spend.desc().nulls_last(),
               rows.c.name, rows.c.kind, *([rows.c.id] if model is AdvertisingMetrics else [])).limit(TOP)
    return (await db.execute(query)).all()


async def _products(db, account_id, currency, first, last):
    # The same revision-aware daily/period precedence as the workbook export.
    source = await export_product_source(db, [account_id], first, last)
    p = source.c
    revenue = complete_sum(p.revenue)
    query = select(
        p.asin, func.max(Product.title).label("title"), revenue.label("revenue"),
        complete_sum(p.units).label("units"),
    ).select_from(source).outerjoin(
        Product, and_(Product.account_id == p.account_id, Product.asin == p.asin)
    ).where(
        p.account_id == account_id, p.data_source != "seller_provisional",
        p.currency == currency, p.asin != DAILY_TOTAL_ASIN,
    ).group_by(p.asin).having(revenue > 0).order_by(revenue.desc(), p.asin).limit(TOP)
    return (await db.execute(query)).all()


async def collect_monthly_data(db, scope: QuarterScope) -> Review:
    first, last = scope.start_date, scope.end_date
    if (not first or not last or first.day != 1 or first != last.replace(day=1)
            or last.day != calendar.monthrange(last.year, last.month)[1]
            or last >= datetime.now(timezone.utc).date()):
        raise ValueError("Select one completed calendar month")
    if len(scope.account_ids) != 1 or scope.filtered or scope.competitor_asins:
        raise ValueError("Select exactly one account without product filters")
    accounts = await fetch_accounts(db, scope.organization_id, scope.account_ids)
    if len(accounts) != 1:
        raise ValueError("Account not found")
    account = accounts[0]
    aid, country = account["id"], account["country"]
    currency = "EUR" if country in EURO_MARKETPLACES else _CURRENCY_BY_MARKETPLACE.get(country)
    if not currency:
        raise ValueError("Unsupported marketplace currency")

    previous_end = first - timedelta(days=1)
    previous_start = previous_end.replace(day=1)
    # This checks completed SP, SB and SD reports for each day on the current profile.
    current, previous = await AnalyticsService(db)._ads_period_coverage(
        [aid], first, last, previous_start, by_asin=False,
    )
    data = Review(
        scope.language, country, currency, account["type"] == "vendor",
        None if scope.presentation_mode else account["name"],
        await _month(db, aid, currency, first, last, current),
        await _month(db, aid, currency, previous_start, previous_end, previous),
    )
    if not scope.presentation_mode:
        data.campaigns = await _ranked_ads(db, AdvertisingMetrics, aid, first, last)
        data.targets = await _ranked_ads(db, AdvertisingKeywordMetrics, aid, first, last)
        data.products = await _products(db, aid, currency, first, last)
    return data


async def generate_monthly_deck(db, scope: QuarterScope) -> bytes:
    from app.services.quarterly_report.monthly_deck import render

    data = await collect_monthly_data(db, scope)
    return await asyncio.to_thread(render, data)
