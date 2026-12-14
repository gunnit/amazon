"""Brand Pulse endpoint — a rolling brand-intelligence snapshot."""
from datetime import date, timedelta
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from app.api.deps import CurrentOrganization, CurrentUser, DbSession
from app.models.amazon_account import AccountType, AmazonAccount
from app.schemas.brand_pulse import PulseResponse
from app.services.brand_pulse_service import BrandPulseService
from app.services.catalog_service import _marketplace_currency
from app.services.data_extraction import VENDOR_REPORT_LAG_DAYS

router = APIRouter()


@router.get("", response_model=PulseResponse)
async def get_brand_pulse(
    current_user: CurrentUser,
    organization: CurrentOrganization,
    db: DbSession,
    account_ids: Optional[List[UUID]] = Query(default=None),
    window_days: int = Query(default=30, ge=7, le=90),
    end_date: Optional[date] = Query(default=None),
    language: str = Query(default="it"),
):
    """Rolling brand-intelligence snapshot: sales overview, top/declining ASINs
    and advertising (ACOS/TACOS) for the last ``window_days`` vs the preceding
    period. Advertising degrades gracefully when no ad data covers the window."""
    stmt = select(AmazonAccount.id, AmazonAccount.marketplace_country, AmazonAccount.account_type).where(
        AmazonAccount.organization_id == organization.id
    )
    if account_ids:
        stmt = stmt.where(AmazonAccount.id.in_(account_ids))
    accounts = (await db.execute(stmt)).all()
    resolved = [a.id for a in accounts]
    if account_ids and set(account_ids) - set(resolved):
        raise HTTPException(status_code=404, detail="Account not found")
    currencies = {_marketplace_currency(a.marketplace_country) for a in accounts}
    if len(currencies) > 1:
        raise HTTPException(status_code=422, detail="Select accounts using the same currency for Brand Pulse.")
    lag = VENDOR_REPORT_LAG_DAYS if any(a.account_type == AccountType.VENDOR for a in accounts) else 1

    service = BrandPulseService(db)
    return await service.build_pulse(
        resolved,
        end_date=end_date or date.today() - timedelta(days=lag),
        currency=next(iter(currencies), None),
        window_days=window_days,
        language=language,
    )
