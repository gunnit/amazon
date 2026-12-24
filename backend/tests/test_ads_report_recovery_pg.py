"""Verify durable Amazon Ads report recovery through the real PostgreSQL import path."""
import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, delete, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingMetricsByAsin, AdvertisingReportRequest
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.services.data_extraction import ADS_REPORTS_BY_PRODUCT, DataExtractionService

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"),
]


class AmazonReports:
    """Only the external report lifecycle is simulated. Each submission receives a fresh ID."""
    def __init__(self):
        self.requests = []
        self.profiles = {}
        self.payloads = {}
        self.polls = []

    def request_report(self, profile_id, report_type, date_range):
        report_id = str(uuid4())
        self.requests.append(report_id)
        self.profiles[report_id] = profile_id
        return report_id

    def download_report_if_ready(self, profile_id, report_id):
        assert self.profiles[report_id] == profile_id
        self.polls.append((profile_id, report_id))
        return self.payloads.get(report_id)

    def download_report(self, profile_id, report_id):
        payload = self.download_report_if_ready(profile_id, report_id)
        if payload is None:
            raise AmazonAPIError("Still processing", error_code="REPORT_TIMEOUT")
        return payload

    def close(self):
        pass


@pytest_asyncio.fixture
async def accounts():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    org_ids, account_ids = [], []
    try:
        async with sessions() as db:
            for _ in range(2):
                tag = uuid4().hex
                org = Organization(name=tag, slug=tag)
                db.add(org)
                await db.flush()
                account = AmazonAccount(
                    organization_id=org.id, account_type=AccountType.SELLER, account_name=tag,
                    marketplace_id="TEST", marketplace_country="IT", advertising_profile_id=tag,
                    advertising_refresh_token_encrypted="synthetic",
                )
                db.add(account)
                await db.flush()
                org_ids.append(org.id)
                account_ids.append(account.id)
            await db.commit()
        yield sessions, account_ids
    finally:
        async with sessions() as db:
            await db.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            await db.commit()
        await engine.dispose()


def campaign_row(day, cost):
    return {"campaignId": "123", "campaignName": "Test campaign", "campaignStatus": "ENABLED", "date": day.isoformat(),
            "impressions": 100, "clicks": 5, "cost": cost, "sales7d": 40, "purchases7d": 2}


async def submit(sessions, account_id, client, start, end, report_type="sp_campaigns", *, rollback=False):
    async with sessions() as db:
        account = await db.get(AmazonAccount, account_id)
        service = DataExtractionService(db)
        campaigns = await service._campaign_ids_by_external_id(account)
        await service._run_advertising_reports(client, account.advertising_profile_id, account,
                                               campaigns, start, end, [report_type])
        if rollback:
            await db.rollback()
        else:
            await db.commit()


async def resume(sessions, account_id, client):
    async with sessions() as db:
        account = await db.get(AmazonAccount, account_id)
        service = DataExtractionService(db)
        service._create_advertising_api_client = lambda *_: (client, account.advertising_profile_id)
        imported = await service.resume_advertising_reports(account)
        await db.commit()
        return imported


async def costs(sessions, account_id, model=AdvertisingMetrics):
    async with sessions() as db:
        return dict((await db.execute(
            select(model.date, model.cost)
            .join(AdvertisingCampaign, AdvertisingCampaign.id == model.campaign_id)
            .where(AdvertisingCampaign.account_id == account_id)
        )).all())


async def test_restart_reuses_provider_id_and_imports_only_the_owning_account(accounts):
    sessions, (first, second) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    # The outer account sync was interrupted after Amazon accepted this report.
    await submit(sessions, first, provider, day, day, rollback=True)
    first_report, = provider.requests
    await submit(sessions, first, provider, day, day)
    assert provider.requests == [first_report], "A second worker must reuse the pending provider ID"
    await submit(sessions, second, provider, day, day)
    _, second_report = provider.requests
    provider.payloads.update({first_report: [campaign_row(day, 7)], second_report: [campaign_row(day, 13)]})

    await resume(sessions, second, provider)
    assert await costs(sessions, second) == {day: Decimal("13")}
    assert await costs(sessions, first) == {}
    await resume(sessions, first, provider)
    assert await costs(sessions, first) == {day: Decimal("7")}
    polls = list(provider.polls)
    await resume(sessions, first, provider)
    assert provider.polls == polls


async def test_two_workers_submit_and_consume_a_report_once(accounts):
    sessions, (account, _) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    await asyncio.gather(
        submit(sessions, account, provider, day, day),
        submit(sessions, account, provider, day, day),
    )
    report_id, = provider.requests
    provider.payloads[report_id] = [campaign_row(day, 8)]
    imported = await asyncio.gather(
        resume(sessions, account, provider),
        resume(sessions, account, provider),
    )
    assert sorted(imported) == [0, 1]
    assert await costs(sessions, account) == {day: Decimal("8")}


@pytest.mark.parametrize("ads_only", [False, True])
async def test_seller_sync_keeps_independent_ads_receipts_without_blocking_itself(accounts, ads_only):
    """Run the actual sync, including the account claim, journal, FK and campaign lock."""
    sessions, (account_id, _) = accounts
    provider = AmazonReports()
    provider.list_campaigns = lambda _: [{"campaignId": "123", "name": "Test"}]

    def sp_client(*args):
        if ads_only:
            raise AmazonAPIError("Ads only", error_code="MISSING_CREDENTIALS")
        return SimpleNamespace(smoke_test=lambda: None, resolve_seller_id=lambda: "TEST")

    async with sessions() as db:
        # Warm the compiled cache with the stronger lock, as another operation can do.
        await db.execute(select(AmazonAccount).where(AmazonAccount.id == account_id).with_for_update())
        await db.rollback()
        service = DataExtractionService(db)
        service._create_sp_api_client = sp_client
        service._create_advertising_api_client = lambda a, _: (provider, a.advertising_profile_id)
        for operation in ("sync_sales_data", "sync_inventory", "sync_orders", "sync_returns", "sync_products"):
            setattr(service, operation, AsyncMock(return_value=0))
        result = await asyncio.wait_for(service.sync_account(account_id), timeout=8)
        assert not any("Advertising sync warning" in warning for warning in result["warnings"])
        await db.rollback()  # A subsequent failure must not discard the accepted provider IDs.

    async with sessions() as reader:
        receipts = (await reader.scalars(select(AdvertisingReportRequest).where(
            AdvertisingReportRequest.account_id == account_id
        ))).all()
    assert {row.report_type for row in receipts} == {
        kind for formats in ADS_REPORTS_BY_PRODUCT.values() for kind in formats
    }
    assert {row.report_id for row in receipts} == set(provider.requests)
    assert all(row.status == "pending" for row in receipts)


async def test_scheduler_discovers_pending_reports_for_current_and_fallback_profiles(accounts, monkeypatch):
    from app.services.extraction_runner import list_pending_advertising_account_ids

    sessions, (first, second) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    await submit(sessions, first, provider, day, day)
    await submit(sessions, second, provider, day, day)

    async with sessions() as db:
        discovered = set(await list_pending_advertising_account_ids(db))
        assert {first, second} <= discovered
        first_account = await db.get(AmazonAccount, first)
        second_account = await db.get(AmazonAccount, second)
        first_account.advertising_profile_id = uuid4().hex
        monkeypatch.setattr(settings, "AMAZON_ADS_PROFILE_ID", second_account.advertising_profile_id)
        second_account.advertising_profile_id = None
        await db.commit()
        discovered = set(await list_pending_advertising_account_ids(db))
        assert first not in discovered
        assert second in discovered
        second_account.advertising_refresh_token_encrypted = None
        await db.commit()
        assert second not in await list_pending_advertising_account_ids(db)


@pytest.mark.parametrize("account_change", [
    {"advertising_profile_id": "replacement-profile"},
    {"advertising_refresh_token_encrypted": None},
    {"advertising_refresh_token_encrypted": ""},
])
async def test_profile_changed_while_provider_check_was_in_flight(accounts, account_change, monkeypatch):
    sessions, (account, _) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    await submit(sessions, account, provider, day, day)
    report_id, = provider.requests
    provider.payloads[report_id] = [campaign_row(day, 7)]
    download = provider.download_report_if_ready
    # Amazon's status call is synchronous. Commit a concurrent settings edit
    # on an independent connection just before its response reaches the worker.
    engine = create_engine(make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg2"))

    def switch_before_response(profile_id, report_id):
        payload = download(profile_id, report_id)
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '2s'"))
            conn.execute(update(AmazonAccount).where(AmazonAccount.id == account).values(**account_change))
        return payload

    monkeypatch.setattr(provider, "download_report_if_ready", switch_before_response)
    polls = len(provider.polls)
    try:
        await resume(sessions, account, provider)
    finally:
        engine.dispose()
    assert len(provider.polls) == polls + 1
    async with sessions() as db:
        changed = await db.get(AmazonAccount, account)
        assert all(getattr(changed, name) == value for name, value in account_change.items())
    assert await costs(sessions, account) == {}


@pytest.mark.parametrize("missing", ["campaignId", "cost"])
async def test_malformed_newer_campaign_report_cannot_mask_valid_older_metrics(accounts, missing):
    sessions, (account, _) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    await submit(sessions, account, provider, day - timedelta(days=1), day)
    await submit(sessions, account, provider, day, day)
    older, newer = provider.requests
    incomplete = campaign_row(day, 11)
    del incomplete[missing]
    provider.payloads[newer] = [incomplete]
    await resume(sessions, account, provider)
    assert await costs(sessions, account) == {}
    provider.payloads[older] = [campaign_row(day, 5)]
    await resume(sessions, account, provider)
    assert await costs(sessions, account) == {day: Decimal("5")}


async def test_import_error_rolls_back_metrics_and_leaves_report_recoverable(accounts, monkeypatch):
    sessions, (account, _) = accounts
    provider = AmazonReports()
    day = date.today() - timedelta(days=3)
    await submit(sessions, account, provider, day, day)
    report_id, = provider.requests
    provider.payloads[report_id] = [campaign_row(day, 9)]
    import_campaigns = DataExtractionService._process_campaign_report
    written = []

    async def fail_after_writing(service, *args, **kwargs):
        stored = await import_campaigns(service, *args, **kwargs)
        written.append(stored)
        # A real database failure after inserting the metric exercises the
        # savepoint and the report receipt's consumption transaction.
        await service.db.execute(text("SELECT 1 / 0"))

    with monkeypatch.context() as patch:
        patch.setattr(DataExtractionService, "_process_campaign_report", fail_after_writing)
        try:
            await resume(sessions, account, provider)
        except DBAPIError:
            pass
    assert written == [1]
    assert await costs(sessions, account) == {}
    await resume(sessions, account, provider)
    assert await costs(sessions, account) == {day: Decimal("9")}
    assert provider.requests == [report_id]


@pytest.mark.parametrize("report_type, model, newer_empty", [
    ("sp_campaigns", AdvertisingMetrics, False),
    ("sd_advertised_product", AdvertisingMetricsByAsin, False),
    ("sd_advertised_product", AdvertisingMetricsByAsin, True),
])
async def test_late_overlapping_report_fills_only_days_not_already_replaced(accounts, report_type, model, newer_empty):
    sessions, (account, _) = accounts
    provider = AmazonReports()
    start = date.today() - timedelta(days=5)
    middle, end = start + timedelta(days=1), start + timedelta(days=2)
    await submit(sessions, account, provider, start, end, report_type)
    await submit(sessions, account, provider, middle, end, report_type)
    older, newer = provider.requests

    def row(day, cost):
        if report_type == "sp_campaigns":
            return campaign_row(day, cost)
        return {"campaignId": "123", "date": day.isoformat(), "promotedAsin": "B0TEST0001",
                "impressions": 100, "clicks": 5, "cost": cost, "sales": 40, "unitsSold": 2, "purchases": 2}

    # Amazon returned no metrics for the last day of the newer report.
    provider.payloads[newer] = [] if newer_empty else [row(middle, 18)]
    await resume(sessions, account, provider)
    expected = {} if newer_empty else {middle: Decimal("18")}
    assert await costs(sessions, account, model) == expected
    provider.payloads[older] = [row(start, 5), row(middle, 4), row(end, 3)]
    await resume(sessions, account, provider)
    assert await costs(sessions, account, model) == {**expected, start: Decimal("5")}


class ThrottledReports(AmazonReports):
    def __init__(self, failures, code="THROTTLED"):
        super().__init__()
        self.failures, self.code, self.calls = failures, code, []

    def request_report(self, profile_id, report_type, date_range):
        self.calls.append((profile_id, report_type, date_range))
        if len(self.calls) <= self.failures:
            exc = AmazonAPIError("No report ID", error_code=self.code)
            exc.retry_after = 2400
            raise exc
        return super().request_report(profile_id, report_type, date_range)


@pytest.mark.parametrize("code", ["THROTTLED", "ADS_CREATE_TEMPORARY"])
async def test_deferred_submission_survives_rollback_and_retries_only_the_missing_format(accounts, code):
    from app.services.extraction_runner import list_pending_advertising_account_ids
    sessions, (first, second) = accounts
    client = ThrottledReports(1, code)
    if code == "ADS_CREATE_TEMPORARY":
        client.reporting_v1 = object()
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=30)
    await submit(sessions, first, client, start, end, rollback=True)
    async with sessions() as db:
        assert not await db.scalar(select(AdvertisingReportRequest).where(AdvertisingReportRequest.account_id == first))
        assert first not in await list_pending_advertising_account_ids(db)
        from app.models.advertising import AdvertisingReportRetry as Retry
        row = await db.scalar(select(Retry).where(Retry.account_id == first))
        assert row.attempts == 1
        assert row.first_attempt_at is not None
        assert row.transient_failures == int(code == "ADS_CREATE_TEMPORARY")
        assert row.retry_at > datetime.now(timezone.utc) + timedelta(minutes=38)
        row.retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()
        due = await list_pending_advertising_account_ids(db)
        assert first in due and second not in due
    await asyncio.gather(resume(sessions, first, client), resume(sessions, first, client))
    assert len(client.calls) == 2 and client.calls[0] == client.calls[1]
    report_id, = client.requests
    client.payloads[report_id] = [campaign_row(end, 14)]
    assert await resume(sessions, first, client) == 1
    assert await costs(sessions, first) == {end: 14}
    async with sessions() as db:
        assert first not in await list_pending_advertising_account_ids(db)
        assert not await db.scalar(select(Retry).where(Retry.account_id == first))


async def test_unified_temporary_failure_budget_survives_throttles_and_keeps_original_timestamp(accounts):
    from app.models.advertising import AdvertisingReportRetry as Retry

    sessions, (first, _) = accounts
    end = datetime.now(timezone.utc).date()
    client = ThrottledReports(20)
    client.reporting_v1 = object()
    await submit(sessions, first, client, end - timedelta(days=30), end)
    original = None
    failures = 0
    for code in ["THROTTLED"] * 3 + ["ADS_CREATE_TEMPORARY"] * 3 + ["THROTTLED", "ADS_CREATE_TEMPORARY"]:
        async with sessions() as db:
            row = await db.scalar(select(Retry).where(Retry.account_id == first))
            original = original or row.first_attempt_at
            assert original is not None and original == row.first_attempt_at
            assert row.transient_failures == failures
            if failures == 3 and client.code == "ADS_CREATE_TEMPORARY":
                assert row.retry_at > datetime.now(timezone.utc) + timedelta(minutes=58)
            row.retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
        client.code = code
        failures += int(code == "ADS_CREATE_TEMPORARY")
        await resume(sessions, first, client)
    assert len(client.calls) == 9
    async with sessions() as db:
        assert not await db.scalar(select(Retry).where(Retry.account_id == first))


@pytest.mark.parametrize("newer", [True, False])
async def test_retry_only_skips_a_newer_completion_of_the_exact_window(accounts, newer):
    from app.models.advertising import AdvertisingReportRetry as Retry

    sessions, (first, _) = accounts
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=30)
    client = ThrottledReports(1, "ADS_CREATE_TEMPORARY")
    client.reporting_v1 = object()
    await submit(sessions, first, client, start, end)
    async with sessions() as db:
        row = await db.scalar(select(Retry).where(Retry.account_id == first))
        row.retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        for kind, lo, is_new in [("sp_campaigns", start, newer), ("sb_campaigns", start, True),
                                 ("sp_campaigns", start + timedelta(days=1), True)]:
            db.add(AdvertisingReportRequest(
                account_id=first, profile_id=row.profile_id, report_type=kind, report_id=uuid4().hex,
                start_date=lo, end_date=end, status="completed",
                requested_at=row.first_attempt_at + timedelta(seconds=1 if is_new else -1),
            ))
        await db.commit()
    await resume(sessions, first, client)
    assert len(client.requests) == (0 if newer else 1)
    async with sessions() as db:
        assert not await db.scalar(select(Retry).where(Retry.account_id == first))


async def test_deferred_report_rechecks_profile_and_limits_repeat_throttles(accounts):
    from app.models.advertising import AdvertisingReportRetry as Retry
    from app.services.extraction_runner import list_pending_advertising_account_ids
    sessions, (first, second) = accounts
    end = date.today()
    start = end - timedelta(days=30)
    client = ThrottledReports(10)
    await submit(sessions, first, client, start, end)
    await submit(sessions, second, ThrottledReports(1, "ADS_UNAUTHORIZED"), start, end)
    async with sessions() as db:
        assert not await db.scalar(select(Retry).where(Retry.account_id == second))
        a = await db.get(AmazonAccount, first)
        profile = a.advertising_profile_id
        a.advertising_profile_id = "changed"
        await db.execute(update(Retry).where(Retry.account_id == first).values(retry_at=datetime.now(timezone.utc)))
        await db.commit()
        assert first not in await list_pending_advertising_account_ids(db)
        await resume(sessions, first, client)
        assert len(client.calls) == 1
        a.advertising_profile_id = profile
        await db.commit()
        for _ in range(5):
            await db.execute(update(Retry).where(Retry.account_id == first).values(retry_at=datetime.now(timezone.utc)))
            await db.commit()
            await resume(sessions, first, client)
        assert len(client.calls) == 4  # original submission plus three delayed attempts
        assert first not in await list_pending_advertising_account_ids(db)


@pytest.mark.parametrize("status", [429, 502, 400])
async def test_daily_http_failure_does_not_sleep_in_the_transaction(accounts, monkeypatch, status):
    from unittest.mock import Mock
    import httpx
    from app.core.amazon import advertising_client
    from app.models.advertising import AdvertisingReportRetry as Retry

    sessions, (first, _) = accounts
    client = advertising_client.AdvertisingAPIClient("client", "secret", "refresh", "IT")
    monkeypatch.setattr(client, "_ensure_access_token", lambda: "test")
    if status != 429:
        client.configure_reporting("seller")
        monkeypatch.setattr(client.reporting_v1, "resolve", lambda profile: "test-advertiser")
    request = Mock(return_value=httpx.Response(status, headers={"Retry-After": "2400"}))
    monkeypatch.setattr(client._client, "request", request)
    sleep = Mock()
    monkeypatch.setattr(advertising_client.time, "sleep", sleep)
    try:
        end = datetime.now(timezone.utc).date()
        await submit(sessions, first, client, end - timedelta(days=30), end)
        sleep.assert_not_called()
        assert request.call_count == 1
        async with sessions() as db:
            retry = await db.scalar(select(Retry).where(Retry.account_id == first))
            if status == 400:
                assert retry is None
            else:
                assert retry.retry_at > datetime.now(timezone.utc) + timedelta(minutes=38)
                assert retry.transient_failures == int(status == 502)
    finally:
        client.close()


async def test_locked_deferred_format_does_not_block_completed_report_download(accounts, monkeypatch):
    from app.models.advertising import AdvertisingReportRetry as Retry

    sessions, (first, _) = accounts
    day = date.today()
    client = ThrottledReports(1)
    await submit(sessions, first, client, day - timedelta(days=30), day, report_type="sb_campaigns")
    await submit(sessions, first, client, day, day)
    client.payloads[client.requests[0]] = [campaign_row(day, 5)]
    async with sessions() as db:
        await db.execute(update(Retry).where(Retry.account_id == first).values(retry_at=datetime.now(timezone.utc)))
        await db.commit()
    error = Exception("locked")
    error.sqlstate = "55P03"
    locked = AsyncMock(side_effect=DBAPIError(None, None, error))
    monkeypatch.setattr(DataExtractionService, "_request_advertising_receipt", locked)
    assert await resume(sessions, first, client) == 1
    locked.assert_awaited_once()
    assert await costs(sessions, first) == {day: 5}


async def test_manual_single_report_failure_does_not_leave_phantom_pending_request(accounts, monkeypatch):
    from app.services.history_repair import recover
    sessions, ids = accounts
    client = AmazonReports()

    def cancel(**kwargs):
        raise AmazonAPIError("Cancelled", error_code="REPORT_CANCELLED")

    client.download_report_if_ready = cancel
    monkeypatch.setattr(DataExtractionService, "_create_advertising_api_client",
                        lambda _, account, organization: (client, account.advertising_profile_id))
    day = date.today() - timedelta(days=8)
    async with sessions() as db:
        account = await db.get(AmazonAccount, ids[0])
        with pytest.raises(ValueError, match="could not be completed"):
            await recover(db, account, "sp_campaigns", [[day, day]])
    async with sessions() as db:
        from app.models.advertising import AdvertisingReportRequest
        receipt = await db.scalar(select(AdvertisingReportRequest).where(AdvertisingReportRequest.account_id == ids[0]))
        assert receipt.status == "failed" and receipt.last_error_code == "REPORT_CANCELLED"


async def test_unified_quota_keeps_historical_submission_until_accepted(accounts):
    """A slow application-wide quota must not silently lose later profiles."""
    from app.models.advertising import AdvertisingReportRetry as Retry

    sessions, (first, _) = accounts
    client = ThrottledReports(5)
    client.reporting_v1 = object()
    end = date.today() - timedelta(days=15)
    start = end - timedelta(days=4)
    await submit(sessions, first, client, start, end)
    for attempt in range(1, 6):
        async with sessions() as db:
            retry = await db.scalar(select(Retry).where(Retry.account_id == first))
            assert retry.attempts == attempt
            assert retry.retry_at > datetime.now(timezone.utc) + timedelta(minutes=38)
            retry.retry_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
        await resume(sessions, first, client)
    assert len(client.requests) == 1
    async with sessions() as db:
        assert not await db.scalar(select(Retry).where(Retry.account_id == first))
        receipt = await db.scalar(select(AdvertisingReportRequest).where(AdvertisingReportRequest.account_id == first))
        assert receipt.start_date == start and receipt.end_date == end
