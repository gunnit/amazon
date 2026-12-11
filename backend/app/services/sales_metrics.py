"""Display-metric expressions for sales data.

Vendor sell-through is Amazon's SOURCING shipped revenue and shipped units.
The MANUFACTURING customer-order amounts remain separately available in raw
reports. A missing shipped observation and an explicit shipped zero are distinct.
"""
from sqlalchemy import case, func, or_, select

from app.models.sales_data import SalesData
from app.models.amazon_account import AccountType, AmazonAccount


def _vendor_row():
    vendors = select(AmazonAccount.id).where(AmazonAccount.account_type == AccountType.VENDOR)
    return SalesData.account_id.in_(vendors.correlate(None))


def has_display_sale():
    """Keep actual Vendor shipment observations and all original Seller rows."""
    return or_(~_vendor_row(), SalesData.shipped_revenue.is_not(None), SalesData.shipped_units.is_not(None))


def display_revenue_expr():
    return func.coalesce(SalesData.shipped_revenue, case((~_vendor_row(), SalesData.ordered_product_sales)))


def display_units_expr():
    return func.coalesce(SalesData.shipped_units, case((~_vendor_row(), SalesData.units_ordered)))


def total_order_items_expr():
    """Only seller sales reports expose order items. Older Vendor rows copied units."""
    seller_ids = select(AmazonAccount.id).where(AmazonAccount.account_type == AccountType.SELLER)
    reported_orders = case((SalesData.account_id.in_(seller_ids.correlate(None)), SalesData.total_order_items))
    return case((func.count(reported_orders) == func.count(), func.sum(SalesData.total_order_items)))
