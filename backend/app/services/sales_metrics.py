"""Display-metric expressions for sales data.

Vendor accounts store customer-ordered revenue/units in
``ordered_product_sales`` / ``units_ordered`` and shipped (sell-through,
SOURCING view) in ``shipped_revenue`` / ``shipped_units``. User-facing figures
prefer shipped, falling back to ordered only when shipped is NULL — no SOURCING
data for that row (seller accounts, or a window whose SOURCING report failed).
A stored 0 is a real value: Amazon ordered but shipped nothing that day. Treating
it as missing made every per-ASIN sum add that day's ordered revenue on top of
the shipped total, so per-ASIN sums exceeded the __DAILY_TOTAL__ sentinel by
10-20%.
"""
from sqlalchemy import case, func, select

from app.models.sales_data import SalesData


def display_revenue_expr():
    return func.coalesce(SalesData.shipped_revenue, SalesData.ordered_product_sales)


def display_units_expr():
    return func.coalesce(SalesData.shipped_units, SalesData.units_ordered)


def total_order_items_expr():
    """Only seller sales reports expose order items. Older Vendor rows copied units."""
    from app.models.amazon_account import AccountType, AmazonAccount

    seller_ids = select(AmazonAccount.id).where(AmazonAccount.account_type == AccountType.SELLER)
    reported_orders = case((SalesData.account_id.in_(seller_ids.correlate(None)), SalesData.total_order_items))
    return case((func.count(reported_orders) == func.count(), func.sum(SalesData.total_order_items)))
