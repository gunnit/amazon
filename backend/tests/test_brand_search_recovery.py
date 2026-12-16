"""Exercise the actual weekly seller receipts and transaction boundaries."""
from datetime import date, datetime, timedelta, timezone
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AmazonAccount, AccountType
from app.models.brand_search_term import BrandSearchTerm
from app.models.product import Product
from app.models.sync_job import SyncJob
from app.models.user import Organization
from app.services import brand_search_sync as sync
from app.services.brand_analytics_ingest_service import BrandAnalyticsIngestService

START, END = date(2026, 12, 6), date(2026, 12, 12)
MARKET = "APJ6JRA9NG5V4"
REPORT = dict(reportType=sync.REPORT_TYPE, marketplaceIds=[MARKET], processingStatus="DONE",
              reportDocumentId="complete", dataStartTime="2026-12-06T00:00:00Z",
              dataEndTime="2026-12-12T23:59:59Z")


def provider(reports):
    client = Mock(marketplace=SimpleNamespace(marketplace_id=MARKET))
    api = client._reports_api.return_value
    api.get_reports.return_value.payload = {"reports": reports}
    api.get_report_document.return_value.payload = {"url": "fixture"}
    client.read_brand_search_document.return_value = {"terms": [
        {"search_term": "lamp", "department": "Kitchen", "top_clicked_asins": [{"asin": "OWN"}]},
        {"search_term": "other", "department": "Kitchen", "top_clicked_asins": [{"asin": "OTHER"}]},
    ]}
    return client


def test_reuses_only_exact_market_week_and_completed_document():
    wrong = [dict(REPORT, **bad) for bad in (
        {"marketplaceIds": ["DE"]}, {"marketplaceIds": [MARKET, "DE"]},
        {"processingStatus": "CANCELLED"}, {"reportType": "OTHER"},
        {"dataStartTime": "2026-11-29"}, {"dataEndTime": "2026-12-11"},
        {"reportDocumentId": None},
    )]
    client = provider(wrong)
    sync._load_week(client, START, END, {"OWN"})
    client._reports_api.return_value.get_report_document.assert_not_called()
    client.get_brand_analytics_search_terms.assert_called_once_with(
        START, END, keep_asins={"OWN"}, max_terms=None)
    client = provider(wrong + [REPORT])
    sync._load_week(client, START, END, {"OWN"})
    client.get_brand_analytics_search_terms.assert_not_called()
    client.read_brand_search_document.assert_called_once_with(
        {"url": "fixture", "reportDocumentId": "complete"}, START, END, "WEEK", {"OWN"}, None)


@pytest_asyncio.fixture
async def seller(monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires PostgreSQL")
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with engine.connect() as conn:
            tx = await conn.begin()
            sessions = async_sessionmaker(conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
            async with sessions() as db:
                org = Organization(name="Test", slug=uuid4().hex)
                db.add(org)
                await db.flush()
                account = AmazonAccount(account_name="Search", organization_id=org.id,
                                        marketplace_country="IT", marketplace_id=MARKET,
                                        account_type=AccountType.SELLER, sp_api_refresh_token_encrypted="fixture")
                db.add(account)
                await db.flush()
                db.add(Product(account_id=account.id, asin="OWN"))
                await db.commit()
                client = provider([REPORT])
                monkeypatch.setattr(BrandAnalyticsIngestService, "_create_sp_api_client", lambda *_: client)
                yield db, account.id, client
            await tx.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_abandoned_attempt_recovered_once_and_success_fenced(seller):
    db, account_id, client = seller
    old = datetime.now(timezone.utc) - sync.LEASE - timedelta(minutes=5)
    job = await sync._claim(db, account_id, START, old)
    await db.commit()
    assert await sync._claim(db, account_id, START, old + timedelta(minutes=1)) is None
    assert await sync._sync_account(db, account_id, START, END) == 1
    assert await sync._sync_account(db, account_id, START, END) is None
    assert await sync._claim(db, account_id, START, old + 4 * sync.LEASE) is None
    row = (await db.scalars(select(BrandSearchTerm).where(BrandSearchTerm.account_id == account_id))).one()
    assert (row.week_start, row.week_end, row.search_term) == (START, END, "lamp")
    receipt = await db.get(SyncJob, job)
    assert (receipt.last_run_status, receipt.last_run_records_processed, receipt.next_run_at) == ("success", 1, None)
    client.read_brand_search_document.assert_called_once()


@pytest.mark.asyncio
async def test_successful_empty_scope_does_not_repeat(seller):
    db, account_id, client = seller
    client.read_brand_search_document.return_value = {"terms": []}
    assert await sync._sync_account(db, account_id, START, END) == 0
    assert await sync._sync_account(db, account_id, START, END) is None
    client.read_brand_search_document.assert_called_once()


@pytest.mark.asyncio
async def test_store_failure_rolls_back_and_retries_only_after_cooldown(seller, monkeypatch):
    db, account_id, client = seller
    store = BrandAnalyticsIngestService.store_search_terms

    async def fail_after_insert(*args):
        await store(*args)
        raise ValueError("private Amazon response")

    with monkeypatch.context() as patch:
        patch.setattr(BrandAnalyticsIngestService, "store_search_terms", fail_after_insert)
        with pytest.raises(ValueError):
            await sync._sync_account(db, account_id, START, END)
    assert not await db.scalar(select(BrandSearchTerm.id).where(BrandSearchTerm.account_id == account_id))
    receipt = await db.scalar(select(SyncJob).where(SyncJob.account_id == account_id))
    assert (receipt.last_run_status, receipt.last_run_error) == ("error", "ValueError")
    assert await sync._sync_account(db, account_id, START, END) is None
    receipt.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    await db.commit()
    assert await sync._sync_account(db, account_id, START, END) == 1
    assert client.read_brand_search_document.call_count == 2


@pytest.mark.asyncio
async def test_marketplace_change_never_fetches(seller):
    db, account_id, client = seller
    client.marketplace.marketplace_id = "DE"
    with pytest.raises(ValueError, match="marketplace mismatch"):
        await sync._sync_account(db, account_id, START, END)
    client._reports_api.assert_not_called()
