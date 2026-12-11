"""Use the same Amazon child-ASIN snapshot in Analytics and period exports."""
from sqlalchemy import Integer, Numeric, String, case, column, func, literal, select, true
from sqlalchemy.dialects.postgresql import JSONB

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData, SellerAsinPeriod
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.sales_metrics import display_revenue_expr, display_units_expr


def exact_seller_periods(seller_ids, start, end):
    """Prefer a period receipt unless *every* dated ASIN report is newer."""
    days = max(0, (end - start).days + 1)
    coverage = select(SalesData.account_id, func.count().label("days"),
                      func.min(SalesData.asin_report_at).label("oldest")).where(
        SalesData.account_id.in_(seller_ids), SalesData.date.between(start, end),
        SalesData.asin == DAILY_TOTAL_ASIN, SalesData.asin_report_at.is_not(None),
    ).group_by(SalesData.account_id).subquery()
    return select(SellerAsinPeriod).outerjoin(
        coverage, coverage.c.account_id == SellerAsinPeriod.account_id,
    ).where(
        SellerAsinPeriod.account_id.in_(seller_ids),
        SellerAsinPeriod.start_date == start, SellerAsinPeriod.end_date == end,
        (func.coalesce(coverage.c.days, 0) < days) | (coverage.c.oldest <= SellerAsinPeriod.captured_at),
    ).cte("exact_seller_periods")


def seller_period_products(periods):
    items = func.jsonb_each(periods.c.metrics).table_valued(
        column("key", String), column("value", JSONB)
    ).alias("report_products")
    return select(
        periods.c.account_id, items.c.key.label("asin"),
        items.c.value["units"].astext.cast(Integer).label("units"),
        items.c.value["revenue"].astext.cast(Numeric).label("revenue"),
        items.c.value["orders"].astext.cast(Integer).label("orders"),
        func.coalesce(items.c.value["currency"].astext,
                      case(_CURRENCY_BY_MARKETPLACE, value=AmazonAccount.marketplace_country)).label("currency"),
    ).select_from(periods.join(items, true()).join(AmazonAccount, AmazonAccount.id == periods.c.account_id)).subquery()


async def export_product_source(db, account_ids, start, end):
    seller_ids = select(AmazonAccount.id).where(AmazonAccount.id.in_(account_ids),
                                                AmazonAccount.account_type == AccountType.SELLER)
    periods = exact_seller_periods(seller_ids, start, end)
    marker = SalesData.__table__.alias("published_asin_day")
    reported = select(1).select_from(marker).where(
        marker.c.account_id == SalesData.account_id, marker.c.date == SalesData.date,
        marker.c.asin == DAILY_TOTAL_ASIN, marker.c.asin_report_at.is_not(None),
    ).exists()
    source = case(
        (AmazonAccount.account_type == AccountType.VENDOR,
         case((SalesData.shipped_revenue.is_not(None), "vendor_shipped"), else_="vendor_ordered")),
        (reported, "seller_daily"), else_="seller_provisional",
    )
    daily = select(
        SalesData.account_id, SalesData.asin, SalesData.sku,
        display_units_expr().label("units"), display_revenue_expr().label("revenue"),
        case((AmazonAccount.account_type == AccountType.SELLER, SalesData.total_order_items)).label("orders"),
        SalesData.currency, source.label("data_source"),
    ).join(AmazonAccount, AmazonAccount.id == SalesData.account_id).where(
        SalesData.account_id.in_(account_ids), SalesData.asin != DAILY_TOTAL_ASIN,
        SalesData.date.between(start, end),
    )
    # Most arbitrary date ranges have no period receipt. Avoid expanding JSON
    # for them. A valid *empty* receipt still supersedes estimates for its account.
    if (await db.execute(select(periods.c.account_id).limit(1))).first() is None:
        return daily.subquery()
    rows = seller_period_products(periods).c
    return daily.where(SalesData.account_id.not_in(select(periods.c.account_id))).union_all(
        select(rows.account_id, rows.asin, literal(None, String), rows.units, rows.revenue, rows.orders, rows.currency,
               literal("seller_period"))
    ).subquery()
