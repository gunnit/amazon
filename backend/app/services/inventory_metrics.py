"""Use the inventory measures Amazon publishes for each account type."""
from sqlalchemy import case, func, select

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.inventory import InventoryData


def inventory_quantity(account_type, amazon_quantity, seller_quantity):
    """Vendor reports contain one quantity. Seller totals require both channels."""
    if account_type == AccountType.VENDOR:
        return amazon_quantity
    if amazon_quantity is None or seller_quantity is None:
        return None
    return amazon_quantity + seller_quantity


def available_inventory_expr():
    return case(
        (AmazonAccount.account_type == AccountType.VENDOR, InventoryData.afn_fulfillable_quantity),
        else_=InventoryData.afn_fulfillable_quantity + InventoryData.mfn_fulfillable_quantity,
    )


def latest_inventory_dates(account_ids, *, as_of=None, previous=False):
    query = select(InventoryData.account_id, func.max(InventoryData.snapshot_date).label("snapshot_date")).where(
        InventoryData.account_id.in_(account_ids))
    if as_of is not None:
        query = query.where(InventoryData.snapshot_date <= as_of)
    if previous:
        current = latest_inventory_dates(account_ids, as_of=as_of)
        query = query.join(current, current.c.account_id == InventoryData.account_id).where(
            InventoryData.snapshot_date < current.c.snapshot_date)
    return query.group_by(InventoryData.account_id).subquery()
