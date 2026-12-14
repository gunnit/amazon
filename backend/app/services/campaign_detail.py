"""Read daily campaign totals and advertising report breakdowns for a single marketplace."""
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.advertising import (
    AdvertisingCampaign, AdvertisingKeywordMetrics, AdvertisingMetrics, AdvertisingMetricsByAsin,
)
from app.models.amazon_account import AccountType, AmazonAccount
from app.schemas.analytics import (
    CampaignDay, CampaignDetail, CampaignKeyword, CampaignKeywordSelection,
    CampaignMetrics, CampaignProduct, CampaignProductSelection,
)
from app.services.ads_attribution import complete_sum
from app.services.catalog_service import _marketplace_currency


_BREAKDOWNS = {
    "sponsoredproducts": ("products", "keywords"), "sp": ("products", "keywords"),
    "sponsoredbrands": ("keywords",), "sb": ("keywords",),
    "sponsoreddisplay": ("products",), "sd": ("products",),
}


def _ratio(numerator, denominator, multiplier=1):
    if numerator is None or not denominator:
        return None
    return (Decimal(numerator) * multiplier / Decimal(denominator)).quantize(Decimal("0.0001"))


def _metrics(*, impressions: int, clicks: int, spend: Decimal, sales: Decimal | None, units: int | None,
             orders: int | None) -> CampaignMetrics:
    return CampaignMetrics(
        impressions=impressions, clicks=clicks, spend=spend, sales=sales, units=units, orders=orders,
        ctr=_ratio(clicks, impressions, 100), cpc=_ratio(spend, clicks),
        acos=_ratio(spend, sales, 100), roas=_ratio(sales, spend),
        conversion_rate=_ratio(orders, clicks, 100),
    )


def _aggregate_query(model, campaign_id: UUID, start_date: date, end_date: date, vendor_sp: bool, *dimensions):
    sales = model.attributed_sales_14d if vendor_sp else model.attributed_sales_7d
    units = model.attributed_units_ordered_14d if vendor_sp else model.attributed_units_ordered_7d
    orders = model.attributed_orders_14d if vendor_sp else model.attributed_orders
    return select(
        *dimensions,
        func.sum(model.impressions).label("impressions"),
        func.sum(model.clicks).label("clicks"),
        func.sum(model.cost).label("spend"),
        complete_sum(sales).label("sales"),
        complete_sum(units).label("units"),
        complete_sum(orders).label("orders"),
    ).where(
        model.campaign_id == campaign_id, model.date.between(start_date, end_date),
    ).group_by(*dimensions)


async def _campaign(db: AsyncSession, organization_id: UUID, account_id: UUID, campaign_id: str):
    return (await db.execute(
        select(AdvertisingCampaign, AmazonAccount.marketplace_country, AmazonAccount.account_type)
        .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
        .where(
            AmazonAccount.organization_id == organization_id,
            AmazonAccount.id == account_id,
            AdvertisingCampaign.campaign_id == campaign_id,
        )
    )).one_or_none()


async def _daily(db, model, scope, *filters) -> list[CampaignDay]:
    # Missing days are unobserved, never zero-filled.
    query = _aggregate_query(model, *scope, model.date).where(*filters).order_by(model.date)
    result = []
    for row in (await db.execute(query)).mappings():
        values = dict(row)
        day = values.pop("date")
        result.append(CampaignDay(date=day, **_metrics(**values).model_dump()))
    return result


async def load_campaign_history(
    db: AsyncSession, organization_id: UUID, account_id: UUID, campaign_id: str,
    start_date: date, end_date: date, selection: CampaignProductSelection | CampaignKeywordSelection,
) -> list[CampaignDay] | None:
    """Fetch one visible breakdown only. Each matching type is a separate keyword series."""
    row = await _campaign(db, organization_id, account_id, campaign_id)
    if row is None:
        return None
    campaign, _, account_type = row
    key = "".join(c for c in (campaign.campaign_type or "").lower() if c.isalnum())
    supported = _BREAKDOWNS.get(key, ())
    vendor_sp = key in ("sp", "sponsoredproducts") and account_type == AccountType.VENDOR
    scope = (campaign.id, start_date, end_date, vendor_sp)
    if isinstance(selection, CampaignProductSelection) and "products" in supported:
        product = AdvertisingMetricsByAsin
        return await _daily(db, product, scope, product.account_id == account_id, product.asin == selection.asin)
    if isinstance(selection, CampaignKeywordSelection) and "keywords" in supported:
        target = AdvertisingKeywordMetrics
        return await _daily(db, target, scope, target.keyword == selection.keyword, target.match_type == selection.match_type)
    return None


async def load_campaign_detail(
    db: AsyncSession, organization_id: UUID, account_id: UUID, campaign_id: str,
    start_date: date, end_date: date,
) -> CampaignDetail | None:
    campaign_row = await _campaign(db, organization_id, account_id, campaign_id)
    if campaign_row is None:
        return None
    campaign, country, account_type = campaign_row
    format_key = "".join(c for c in (campaign.campaign_type or "").lower() if c.isalnum())
    sp = format_key in ("sp", "sponsoredproducts")
    vendor_sp = sp and account_type == AccountType.VENDOR
    scope = (campaign.id, start_date, end_date, vendor_sp)
    daily = await _daily(db, AdvertisingMetrics, scope)

    totals = None
    if daily:
        totals = _metrics(
            impressions=sum(day.impressions for day in daily), clicks=sum(day.clicks for day in daily),
            spend=sum(day.spend for day in daily),
            sales=sum(day.sales for day in daily) if all(day.sales is not None for day in daily) else None,
            units=sum(day.units for day in daily) if all(day.units is not None for day in daily) else None,
            orders=sum(day.orders for day in daily) if all(day.orders is not None for day in daily) else None,
        )

    breakdowns = _BREAKDOWNS.get(format_key, ())
    products = []
    if "products" in breakdowns:
        product = AdvertisingMetricsByAsin
        query = _aggregate_query(product, *scope, product.asin).add_columns(
            func.count(func.distinct(product.date)).label("observed_days"),
        ).where(product.account_id == account_id).order_by(func.sum(product.cost).desc(), product.asin)
        for row in (await db.execute(query)).mappings():
            values = dict(row)
            asin, days = values.pop("asin"), values.pop("observed_days")
            products.append(CampaignProduct(asin=asin, observed_days=days, **_metrics(**values).model_dump()))

    keywords = []
    if "keywords" in breakdowns:
        target = AdvertisingKeywordMetrics
        query = _aggregate_query(target, *scope, target.keyword, target.match_type).add_columns(
            func.count(func.distinct(target.date)).label("observed_days"),
        ).order_by(func.sum(target.cost).desc(), target.keyword, target.match_type)
        for row in (await db.execute(query)).mappings():
            values = dict(row)
            keyword, match_type = values.pop("keyword"), values.pop("match_type")
            days = values.pop("observed_days")
            keywords.append(CampaignKeyword(keyword=keyword, match_type=match_type, observed_days=days,
                                            **_metrics(**values).model_dump()))

    return CampaignDetail(
        account_id=account_id, campaign_id=campaign_id, campaign_name=campaign.campaign_name,
        campaign_type=campaign.campaign_type, state=campaign.state, marketplace_country=country,
        currency=_marketplace_currency(country), start_date=start_date, end_date=end_date,
        attribution_window_days=(14 if vendor_sp else 7) if sp else None,
        supported_breakdowns=list(breakdowns), totals=totals, daily=daily, products=products, keywords=keywords,
    )
