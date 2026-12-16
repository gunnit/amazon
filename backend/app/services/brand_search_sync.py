"""Resume the latest settled Brand Analytics week, including after a worker crash.

Run independently with python -m app.services.brand_search_sync. The scheduler
uses the same claims, so a one-off job and a scheduled run cannot double-import.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
from uuid import uuid5

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.session import db_url
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.sync_job import SyncJob
from app.models.user import Organization
from app.services.brand_analytics_ingest_service import (
    BrandAnalyticsIngestService, resolve_last_settled_ba_week,
)

logger = logging.getLogger(__name__)
REPORT_TYPE = "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT"
LEASE = timedelta(hours=2)


def _load_week(client, start, end, asins):
    """Reuse the completed document even if the previous process died mid-GET."""
    api = client._reports_api()
    marketplace = client.marketplace.marketplace_id
    reports = api.get_reports(
        reportTypes=[REPORT_TYPE], marketplaceIds=[marketplace],
        processingStatuses=["DONE"], pageSize=100,
    ).payload.get("reports") or []
    for report in reports:
        if (report.get("reportType") == REPORT_TYPE
                and report.get("marketplaceIds") == [marketplace]
                and report.get("processingStatus") == "DONE"
                and str(report.get("dataStartTime"))[:10] == start.isoformat()
                and str(report.get("dataEndTime"))[:10] == end.isoformat()
                and report.get("reportDocumentId")):
            logger.info("Reusing completed weekly search terms report for %s", start)
            doc_id = report["reportDocumentId"]
            meta = dict(api.get_report_document(doc_id).payload, reportDocumentId=doc_id)
            return client.read_brand_search_document(meta, start, end, "WEEK", asins, None)
    return client.get_brand_analytics_search_terms(start, end, keep_asins=asins, max_terms=None)


async def _claim(db, account_id, start, now):
    # A stable primary key makes even the very first claim atomic across replicas.
    kind = f"brand_search_terms:{start.isoformat()}"
    job_id = uuid5(account_id, kind)
    values = dict(last_run_at=now, last_run_status="running", last_run_error=None,
                  next_run_at=now + LEASE, last_run_records_processed=None)
    stmt = insert(SyncJob).values(id=job_id, account_id=account_id, job_type=kind, **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncJob.id], set_=values,
        where=(SyncJob.is_enabled.is_(True)
               & SyncJob.last_run_status.in_(("running", "error"))
               & (SyncJob.next_run_at <= now)),
    )
    return await db.scalar(stmt.returning(SyncJob.id))


async def _sync_account(db, account_id, start, end):
    now = datetime.now(timezone.utc)
    account = await db.get(AmazonAccount, account_id)
    if not account or not account.is_active or account.account_type != AccountType.SELLER:
        return None
    job_id = await _claim(db, account_id, start, now)
    if not job_id:
        return None
    # Make the attempt durable before the provider call. No transaction or
    # pooled connection stays open while a marketplace report is downloaded.
    await db.commit()
    owner = (SyncJob.id == job_id) & (SyncJob.last_run_at == now)
    try:
        service = BrandAnalyticsIngestService(db)
        asins = await service._own_asins(account)
        if not asins:
            await db.execute(update(SyncJob).where(owner).values(
                last_run_status="error", last_run_error="empty_catalog"))
            await db.commit()
            logger.info("Brand search terms deferred for seller %s: empty catalog", account_id)
            return None
        org = await db.get(Organization, account.organization_id)
        client = service._create_sp_api_client(account, org)
        if client.marketplace.marketplace_id != account.marketplace_id:
            raise ValueError("Brand search marketplace mismatch")
        await db.commit()
        signal = _load_week(client, start, end, asins)
        # Recheck the grant and fence off a late response from an expired claim.
        current = (await db.execute(select(
            AmazonAccount.marketplace_id, AmazonAccount.sp_api_refresh_token_encrypted,
        ).where(
            AmazonAccount.id == account_id, AmazonAccount.is_active.is_(True),
            AmazonAccount.account_type == AccountType.SELLER,
            AmazonAccount.organization_id == account.organization_id,
        ).with_for_update())).one_or_none()
        if current != (account.marketplace_id, account.sp_api_refresh_token_encrypted):
            raise ValueError("Seller authorization changed during import")
        if not await db.scalar(select(SyncJob.id).where(owner).with_for_update()):
            raise RuntimeError("Search terms import lease superseded")
        count = await service.store_search_terms(account, start, end, asins, signal)
        await db.execute(update(SyncJob).where(owner).values(
            last_run_status="success", last_run_records_processed=count, next_run_at=None))
        await db.commit()
        return count
    except Exception as exc:
        await db.rollback()
        # Never put signed URLs or provider response bodies in receipts or logs.
        await db.execute(update(SyncJob).where(owner).values(
            last_run_status="error", last_run_error=type(exc).__name__))
        await db.commit()
        raise


async def sync_week():
    start, end = resolve_last_settled_ba_week(datetime.now(timezone.utc).date())
    engine = create_async_engine(db_url, pool_size=1, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    processed = records = failures = 0
    try:
        async with sessions() as db:
            ids = (await db.scalars(select(AmazonAccount.id).where(
                AmazonAccount.is_active.is_(True), AmazonAccount.account_type == AccountType.SELLER,
            ))).all()
        for account_id in ids:
            try:
                async with sessions() as db:
                    count = await _sync_account(db, account_id, start, end)
                    if count is not None:
                        records += count
                        processed += 1
            except Exception as exc:
                logger.error("Brand search terms failed for %s week %s (%s)",
                             account_id, start, type(exc).__name__)
                failures += 1
    finally:
        await engine.dispose()
    logger.info("Brand search terms week %s: imported=%d records=%d failed=%d skipped=%d",
                start, processed, records, failures, len(ids) - processed - failures)
    if failures:
        raise RuntimeError(f"Brand search terms incomplete for {failures} seller(s) for {start}")
    return {"status": "success", "accounts": processed, "records": records}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(sync_week())
