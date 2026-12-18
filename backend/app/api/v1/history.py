"""Account evidence and explicitly scoped administrator recovery."""
import csv
from datetime import date
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select

from app.api.deps import AdminOrganization, CurrentOrganization, DbSession
from app.models.amazon_account import AmazonAccount
from app.services.history_coverage import audit, AD_REPORTS, SELLER_REPORTS
from app.services.history_repair import plan
from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.services.history_import import import_archive, columns
from app.services.campaign_period import HEADERS, SOURCE, import_period, list_periods

router = APIRouter()


@router.get("/coverage")
async def coverage(organization: CurrentOrganization, db: DbSession, account_ids: list[UUID] | None = Query(None),
                   start: date = date(2024, 1, 1), end: date | None = None):
    end = end or date.today()
    if not start <= end <= date.today() or (end - start).days > 1461:
        raise HTTPException(422, "Select a historical interval of up to four years")
    query = select(AmazonAccount).where(AmazonAccount.organization_id == organization.id,
                                        AmazonAccount.is_active.is_(True)).order_by(AmazonAccount.account_name)
    if account_ids:
        query = query.where(AmazonAccount.id.in_(account_ids))
    accounts = (await db.scalars(query)).all()
    if account_ids and len(accounts) != len(set(account_ids)):
        raise HTTPException(404, "Account unavailable")
    result = []
    for account in accounts:
        report = await audit(db, account, start, end)
        for section in report["sections"]:
            src = section["source"]
            connected = (account.advertising_refresh_token_encrypted and account.advertising_profile_id
                         if src in AD_REPORTS else account.sp_api_refresh_token_encrypted)
            if connected and src not in SELLER_REPORTS and not settings.DEV_FIXTURE_AMAZON_DIR:
                section["next_window"] = next(iter(plan(report, src, 1)), None)
        report["can_import"] = not settings.DEV_FIXTURE_AMAZON_DIR
        report["campaign_periods"] = await list_periods(db, account, start, end)
        result.append(report)
    return result


@router.get("/{account_id}/archive")
async def archive_format(account_id: UUID, organization: AdminOrganization, db: DbSession):
    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.organization_id == organization.id,
        AmazonAccount.is_active.is_(True)))
    if not account:
        raise HTTPException(404, "Account unavailable")
    vendor = account.account_type.value == "vendor"
    kinds = ["vendor_sourcing", "vendor_sku"] if vendor else ["seller"]
    if account.advertising_profile_id:
        kinds += AD_REPORTS
    formats = {kind: columns(kind, vendor) for kind in kinds}
    if account.advertising_profile_id:
        formats[SOURCE] = HEADERS
    return formats


@router.post("/{account_id}/archive")
async def import_history(account_id: UUID, source: str, file: UploadFile,
                         organization: AdminOrganization, db: DbSession, confirm: str | None = None):
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise HTTPException(403, "Historical imports are disabled for simulated data")
    raw = await file.read(16000001)
    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.organization_id == organization.id,
        AmazonAccount.is_active.is_(True)).with_for_update(key_share=True))
    if not account:
        raise HTTPException(404, "Account unavailable")
    try:
        if source == SOURCE:
            return await import_period(db, account, raw, confirm=confirm)
        return await import_archive(db, account, source, raw, confirm=confirm)
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(409, "Existing data changed. Check the file and preview again.") from exc


@router.post("/{account_id}/recover")
async def recover_gap(account_id: UUID, source: str, start: date, end: date,
                      organization: AdminOrganization, db: DbSession):
    """The client must confirm an exact proposed window. Never silently switch to another one."""
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise HTTPException(403, "Recovery is disabled for simulated data")
    if source not in ("retail", "asin", *AD_REPORTS) or not start <= end < date.today() or (end - start).days > 30:
        raise HTTPException(422, "Invalid source or period")
    account = await db.scalar(select(AmazonAccount).where(
        AmazonAccount.id == account_id, AmazonAccount.organization_id == organization.id,
        AmazonAccount.is_active.is_(True)))
    if not account:
        raise HTTPException(404, "Account unavailable")
    report = await audit(db, account, start, end)
    if plan(report, source, 1) != [[start, end]]:
        raise HTTPException(409, "Finestra non più disponibile. Verifica di nuovo la copertura.")
    try:
        # The Seller SDK is synchronous and may poll for a long time. Use an
        # independent event loop and DB session, never the request's connection.
        import asyncio
        from app.services.history_repair import repair_in_worker
        return await asyncio.to_thread(repair_in_worker, organization.id, account.id, source, start, end)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except AmazonAPIError as exc:
        raise HTTPException(502, exc.error_code or "Report unavailable") from exc
