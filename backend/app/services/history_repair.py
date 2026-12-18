"""Recheck one bounded set of missing windows using current account grants only."""
import asyncio

from app.models.amazon_account import AccountType
from app.services.ads_history_plan import MAX_WINDOW_DAYS
from app.services.data_extraction import DataExtractionService
from app.services.history_coverage import AD_REPORTS, SELLER_REPORTS, has_ads_grant, runs, span


def manual_window_days(source):
    """Keep the more detailed product and keyword files small enough for the API worker."""
    return MAX_WINDOW_DAYS if source in AD_REPORTS and source.endswith("_campaigns") else 31


def plan(report, source, limit):
    section = next((row for row in report["sections"] if row["source"] == source), None)
    if not section:
        raise ValueError("Source unavailable for this account")
    if source in AD_REPORTS:
        size = manual_window_days(source)
    elif source == "orders":
        size = 1
    elif report["kind"] == "vendor":
        size = 15
    else:
        size = 1 if source == "asin" else 30
    gaps = {day for start, end in section["recoverable"] for day in span(start, end)}
    # Oldest recoverable days expire first. Never span a completed or pending day.
    return runs(gaps, size)[:limit]


async def recover(db, account, source, windows):
    result = []
    from app.config import settings
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise ValueError("External reports disabled in fixture environment")
    ads = source in AD_REPORTS
    vendor = account.account_type == AccountType.VENDOR
    if ads and not has_ads_grant(account):
        raise ValueError("Connect this account's Ads profile before recovery")
    if not ads and not account.sp_api_refresh_token_encrypted:
        raise ValueError("Connect this account before recovery")
    if vendor and source in SELLER_REPORTS:
        raise ValueError("Seller source unavailable for Vendor")
    if not ads and vendor:
        from app.core.amazon.sp_api_client import resolve_marketplace
        if resolve_marketplace(account.marketplace_country).marketplace_id != account.marketplace_id:
            raise ValueError("Vendor grant does not match the marketplace")
    service = DataExtractionService(db)
    org = await service._load_organization(account)
    if ads:
        client, profile = service._create_advertising_api_client(account, org)
    try:
        if ads and profile != account.advertising_profile_id:
            raise ValueError("The Ads profile changed. Check the account before recovery.")
        for start, end in windows:
            if ads:
                campaigns = await service._campaign_ids_by_external_id(account)
                count, failed = await service._run_advertising_reports(
                    client, profile, account, campaigns, start, end, [source])
                if failed:
                    # Report rows are protected by a savepoint. Keep terminal
                    # receipt errors so the separate request journal can retry.
                    await db.commit()
                    raise ValueError("Report could not be completed. Inspect request status before retrying.")
            elif source == "orders":
                from datetime import datetime, time, timezone
                from zoneinfo import ZoneInfo
                from app.services.order_hours import _ZONES
                zone = ZoneInfo(_ZONES.get(account.marketplace_country.upper(), "UTC"))
                # The existing idempotent backfill consumes UTC calendar days.
                # Include both boundaries of the selected marketplace day.
                first = datetime.combine(start, time.min, zone).astimezone(timezone.utc).date()
                last = datetime.combine(end, time.max, zone).astimezone(timezone.utc).date()
                count = await service.backfill_orders_history(account, org, start_date=first, end_date=last)
            elif source == "returns":
                count = await service.backfill_returns_history(account, org, start_date=start, end_date=end)
            elif vendor:
                count = await service.sync_vendor_sales_data(account, org, start_date=start, end_date=end,
                                                             wait_for_reports=False)
            else:
                count = await service.sync_sales_data(account, org, start, end)
            await db.commit()
            result.append({"start": start, "end": end, "processed": count})
            if len(windows) > 1:
                await asyncio.sleep(2)
    finally:
        if ads:
            client.close()
    return result


def repair_in_worker(organization_id, account_id, source, start, end):
    from app.models.amazon_account import AmazonAccount
    from app.services.extraction_runner import _make_local_session_factory
    from app.services.history_coverage import audit
    from sqlalchemy import select, text

    async def run():
        engine, factory = _make_local_session_factory()
        try:
            async with factory() as guard, factory() as db:
                locked = await guard.scalar(text(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"
                ), {"key": f"manual-history:{account_id}"})
                if not locked:
                    raise ValueError("È già in corso un recupero per questo account")
                account = await db.scalar(select(AmazonAccount).where(
                    AmazonAccount.id == account_id, AmazonAccount.organization_id == organization_id,
                    AmazonAccount.is_active.is_(True)))
                if not account or plan(await audit(db, account, start, end), source, 1) != [[start, end]]:
                    raise ValueError("La copertura è cambiata. Verifica lo storico.")
                return await recover(db, account, source, [[start, end]])
        finally:
            await engine.dispose()
    return asyncio.run(run())
