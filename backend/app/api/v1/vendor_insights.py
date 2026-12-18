"""On-demand Vendor Retail Analytics reports. Reads never submit a new request."""
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.deps import CurrentOrganization, CurrentUser, DbSession
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import OrganizationMember, UserRole
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.vendor_insights import vendor_insights

router = APIRouter()
Kind = Literal["traffic", "margin", "forecast"]


def _check_window(kind, start, end):
    if kind == "forecast":
        if start is not None or end is not None:
            raise HTTPException(422, "Forecast only supports the latest publication")
        return
    today = datetime.now(timezone(timedelta(hours=-8))).date()
    if (not start or not end or not 0 <= (end - start).days < 15
            or end >= today or (today - start).days > 1460):
        raise HTTPException(422, "Choose 1 to 15 complete Pacific days within the last 1460 days")
    return today


def _attach_sales(rows, orders):
    # Ordered units per glance view are a ratio, not the share of unique buyers.
    # Do not substitute shipped units, Seller sessions, or an adjacent date.
    result = []
    for row in rows:
        key = (date.fromisoformat(row["start_date"]), row["asin"] or DAILY_TOTAL_ASIN)
        count = orders.get(key)
        views = row.get("glance_views")
        pct = round(count * 100 / views, 4) if views and count is not None else None
        result.append(dict(row, ordered_units=count, conversion_pct=pct))
    return result


async def _report(account_id, kind, start, end, organization, user, db, request):
    today = _check_window(kind, start, end)
    if request:
        role = await db.scalar(select(OrganizationMember.role).where(
            OrganizationMember.organization_id == organization.id,
            OrganizationMember.user_id == user.id,
        ))
        if role not in (UserRole.ADMIN, UserRole.MEMBER):
            raise HTTPException(403, "Editing access required")
    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.organization_id == organization.id,
        AmazonAccount.account_type == AccountType.VENDOR, AmazonAccount.is_active.is_(True),
    ))
    if account is None:
        raise HTTPException(404, "Active Vendor account not found")
    report = await vendor_insights(db, account, organization, kind, start, end, request=request,
                                   recent_as_of=None if request else today)
    if kind == "traffic" and report["status"] == "ready" and report["rows"]:
        sales = await db.execute(select(SalesData.date, SalesData.asin, SalesData.units_ordered).where(
            SalesData.account_id == account.id, SalesData.date.between(start, end),
            SalesData.units_ordered.is_not(None), SalesData.ordered_product_sales.is_not(None),
        ))
        orders = {(d, asin): n for d, asin, n in sales}
        report["rows"] = _attach_sales(report["rows"], orders)
    return report


@router.get("/vendor-insights/{account_id}")
async def get_report(account_id: UUID, kind: Kind, organization: CurrentOrganization,
                     current_user: CurrentUser, db: DbSession,
                     start_date: date | None = None, end_date: date | None = None):
    return await _report(account_id, kind, start_date, end_date, organization, current_user, db, False)


@router.post("/vendor-insights/{account_id}")
async def request_report(account_id: UUID, kind: Kind, organization: CurrentOrganization,
                         current_user: CurrentUser, db: DbSession,
                         start_date: date | None = None, end_date: date | None = None):
    return await _report(account_id, kind, start_date, end_date, organization, current_user, db, True)
