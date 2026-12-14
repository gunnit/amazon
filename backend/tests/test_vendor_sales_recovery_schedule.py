"""The deployed scheduler recovers Vendor requests independently of reporting windows."""
import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models.amazon_account import AccountType, AmazonAccount
from app.services import extraction_runner as runner


@pytest.mark.asyncio
async def test_production_scheduler_collects_late_vendor_reports(monkeypatch):
    from apscheduler.schedulers.background import BackgroundScheduler
    from app.main import app, lifespan, settings

    scheduled = {}
    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    monkeypatch.setattr(BackgroundScheduler, "start", lambda s: scheduled.update({j.id: j for j in s.get_jobs()}))
    monkeypatch.setattr(BackgroundScheduler, "shutdown", lambda *args, **kwargs: None)
    async with lifespan(app):
        job = scheduled["vendor-sales-report-recovery"]
        assert job.func is runner.run_pending_vendor_sales_reports
        assert job.trigger.interval.total_seconds() == 15 * 60
        assert job.max_instances == 1 and job.coalesce
        inventory = scheduled["vendor-inventory-report-recovery"]
        assert inventory.func is runner.run_pending_vendor_inventory_reports
        assert inventory.trigger.interval.total_seconds() == 5 * 60
        assert inventory.max_instances == 1 and inventory.coalesce


def test_recovery_rechecks_account_and_checks_only_bounded_receipts(monkeypatch):
    account = SimpleNamespace(id=uuid4(), is_active=True, account_type=AccountType.VENDOR,
                              sp_api_refresh_token_encrypted="configured", marketplace_id="market")
    seen = []
    organization = object()
    eligible = runner.list_pending_vendor_sales_account_ids

    class Service:
        def __init__(self, db):
            pass

        async def _load_organization(self, current):
            assert current is account
            return organization

        async def resume_vendor_sales_reports(self, current, org, *, limit):
            assert current is account and org is organization
            seen.append(limit)
            return 7

    async def with_account(account_id, factory, action):
        assert account_id == account.id
        return await action(None, account)

    def invoke(label, task, list_ids):
        # Recovery must still run while the daily report/backfill pass owns the
        # shared scheduler lock. Receipt claims serialize the actual imports.
        assert list_ids is eligible
        return asyncio.run(task(account.id, None))

    monkeypatch.setattr(runner, "DataExtractionService", Service)
    monkeypatch.setattr(runner, "_with_account", with_account)
    monkeypatch.setattr(runner, "_run_per_account_job", invoke)
    assert runner.run_pending_vendor_sales_reports() == 7
    assert seen == [4]
    account.sp_api_refresh_token_encrypted = ""
    assert runner.run_pending_vendor_sales_reports() == 0
    assert seen == [4]


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_discovery_recovers_old_windows_and_favors_least_recently_checked():
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.user import Organization
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Test shop", slug=f"vendor-recovery-{uuid4().hex}")
            db.add(org)
            await db.flush()
            accounts = []
            now = datetime.now(timezone.utc)
            window = date.today() - timedelta(days=80)
            for index in range(9):
                acc = AmazonAccount(organization_id=org.id, account_name=f"Test {index}",
                                    account_type=AccountType.SELLER if index == 2 else AccountType.VENDOR,
                                    marketplace_id="market", marketplace_country="IT", is_active=index != 3,
                                    sp_api_refresh_token_encrypted="" if index == 4 else "configured")
                db.add(acc)
                await db.flush()
                lease = {1: now - timedelta(minutes=2), 7: now + timedelta(minutes=2)}.get(index)
                db.add(Receipt(account_id=acc.id, marketplace_id="previous" if index == 5 else "market",
                               report_id=str(uuid4()), report_period="WEEK" if index == 8 else "DAY",
                               distributor_view="SOURCING",
                               start_date=window, end_date=window, status="completed" if index == 6 else "pending",
                               requested_at=now - timedelta(days=60),
                               poll_lease_until=lease,
                               last_checked_at=now if index == 0 else None))
                accounts.append(acc.id)
            await db.flush()
            pending = await runner.list_pending_vendor_sales_account_ids(db)
            assert [i for i in pending if i in accounts] == [accounts[1], accounts[0]]
            assert await runner.list_pending_vendor_sales_account_ids(db, limit=1) == [accounts[1]]
    finally:
        await engine.dispose()
