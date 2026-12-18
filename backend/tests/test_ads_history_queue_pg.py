"""The real queue, daily metrics and report receipts with a simulated remote endpoint."""
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import AmazonAPIError
from app.models.advertising import AdvertisingMetrics, AdvertisingCampaign
from app.models.amazon_account import AccountType
from app.services import ads_history as history
from app.services.ads_history import Account, Batch, Organization, Receipt, enqueue_accounts, tick

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="PostgreSQL")]
NOW = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)
TODAY = NOW.date()
FIRST = history.earliest(TODAY)


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    # Stop tests from touching any external provider, even on credential errors.
    monkeypatch.setattr(history, "_resolve", lambda service, accounts, *a: [a.id for a in accounts])
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with factory() as db, db.begin():
        org = Organization(name="Example", slug=uuid4().hex)
        db.add(org)
        await db.flush()
        accounts = [Account(organization_id=org.id, account_name="Synthetic", account_type=AccountType.SELLER,
                            marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT",
                            advertising_profile_id=str(i), advertising_refresh_token_encrypted="opaque")
                    for i in range(101, 108)]
        db.add_all(accounts)
        await db.flush()
    try:
        yield factory, accounts
    finally:
        async with factory() as db, db.begin():
            await db.execute(delete(Organization).where(Organization.id == org.id))
        await engine.dispose()


async def test_window_groups_seven_profiles_reuses_ids_and_replans_no_duplicates(sessions):
    factory, accounts = sessions
    accepted = {(FIRST, FIRST + timedelta(days=119), 0): "accepted-1"}
    async with factory() as db, db.begin():
        assert await enqueue_accounts(db, accounts, today=TODAY, accepted=accepted) == 70
        assert await enqueue_accounts(db, accounts[::-1], today=TODAY) == 0
        assert await enqueue_accounts(db, [accounts[1]], today=TODAY) == 0
    async with factory() as db:
        batches = (await db.scalars(select(Batch).where(Batch.organization_id == accounts[0].organization_id))).all()
        assert sorted(len(b.members) for b in batches) == [2] * 35 + [5] * 35
        assert min(b.start_date for b in batches) == FIRST
        assert max(b.end_date for b in batches) == TODAY - timedelta(days=1)
        assert all(0 <= (b.end_date - b.start_date).days < 120 for b in batches)
        assert [b.report_id for b in batches if b.status == "waiting"] == ["accepted-1"]


def provider(monkeypatch, *, error=None, invalid=False):
    class FakeReport:
        creates = 0
        binding = "hash"

        def __init__(self, batch, accounts):
            self.batch, self.accounts = batch, accounts

        def submit(self):
            FakeReport.creates += 1
            if error:
                raise AmazonAPIError("test", error_code=error)
            return "remote-" + str(self.batch.id)

        def retrieve(self):
            data = {}
            for i, account in enumerate(self.accounts):
                data[account, "sp_campaigns"] = [dict(
                    date=str(FIRST), campaignId="123", campaignName="Test", impressions=10,
                    clicks=1, cost="invalid" if i and invalid else str(i + 1),
                    sales7d=10, unitsSoldClicks7d=1, purchases7d=1, _reporting_v1=True,
                )]
            return NOW, data
    monkeypatch.setattr(history, "HistoryReport", FakeReport)
    return FakeReport


async def _first(factory, accounts):
    async with factory() as db, db.begin():
        await history._add(db, accounts[0].organization_id, sorted(Batch.member(a) for a in accounts),
                           "campaigns", FIRST, FIRST + timedelta(days=119))
        # PostgreSQL defaults to its wall clock. Drive the entire worker, including
        # due dates, with the test clock regardless of suite duration.
        await db.execute(update(Batch).where(
            Batch.organization_id == accounts[0].organization_id, Batch.status == "queued",
        ).values(next_check_at=NOW))


async def test_restart_keeps_campaign_rows_isolated_and_empty_formats_observed(sessions, monkeypatch):
    factory, accounts = sessions
    remote = provider(monkeypatch)
    await _first(factory, accounts[:2])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
        async with factory() as other, other.begin():
            assert await tick(other, NOW) == "busy"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=3)) == "completed"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=6)) == "idle"
        assert remote.creates == 1
        counts = await db.scalar(select(func.count()).select_from(Receipt).where(
            Receipt.account_id.in_([a.id for a in accounts]), Receipt.status == "completed"))
        assert counts == 6
        rows = (await db.execute(select(AdvertisingCampaign.account_id, AdvertisingMetrics.cost)
                .join(AdvertisingMetrics, AdvertisingMetrics.campaign_id == AdvertisingCampaign.id)
                .where(AdvertisingCampaign.account_id.in_([a.id for a in accounts]))
                .order_by(AdvertisingCampaign.account_id))).all()
        assert [r.cost for r in rows] == [1, 2]


async def test_invalid_last_profile_rolls_back_all_profiles_and_keeps_receipt_for_retry(sessions, monkeypatch):
    factory, accounts = sessions
    provider(monkeypatch, invalid=True)
    await _first(factory, accounts[:2])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=4)) == "waiting"
    async with factory() as db:
        batch = await db.scalar(select(Batch))
        assert batch.report_id and batch.attempts == 1 and batch.last_error == "INCOMPLETE_ADS_REPORT"
        assert await db.scalar(select(Receipt.id).where(Receipt.account_id.in_([a.id for a in accounts]))) is None
        assert await db.scalar(select(AdvertisingCampaign.id).where(
            AdvertisingCampaign.account_id.in_([a.id for a in accounts]))) is None


async def test_throttle_journal_does_not_create_fake_coverage(sessions, monkeypatch):
    factory, accounts = sessions
    remote = provider(monkeypatch, error="THROTTLED")
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "queued"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(seconds=30)) == "backoff"
        assert remote.creates == 1
        batch = await db.scalar(select(Batch))
        assert not batch.report_id and batch.last_error == "THROTTLED"


async def test_disconnected_account_cannot_receive_waiting_data(sessions, monkeypatch):
    factory, accounts = sessions
    provider(monkeypatch)
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
        account = await db.get(Account, accounts[0].id)
        account.advertising_profile_id = "new"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=3)) == "failed"
        assert await db.scalar(select(Receipt.id).where(Receipt.account_id == accounts[0].id)) is None


async def test_large_download_splits_into_exact_nonoverlapping_children(sessions, monkeypatch):
    factory, accounts = sessions
    provider(monkeypatch, error="ADS_HISTORY_TOO_LARGE")
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "split"
    async with factory() as db:
        pending = list((await db.scalars(select(Batch).where(Batch.status == "queued")
                                         .order_by(Batch.start_date))).all())
        assert len(pending) == 2
        assert pending[0].start_date == FIRST and pending[1].end_date == FIRST + timedelta(days=119)
        assert pending[0].end_date + history.ONE == pending[1].start_date


async def test_previous_daily_receipt_wins_while_older_batch_finishes(sessions, monkeypatch):
    factory, accounts = sessions
    provider(monkeypatch)
    a = accounts[0]
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
        db.add(Receipt(account_id=a.id, profile_id=a.advertising_profile_id, report_type="sp_campaigns",
                       report_id="later-source", requested_at=NOW + timedelta(seconds=20),
                       start_date=FIRST, end_date=FIRST, status="completed"))
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=2)) == "completed"
        assert await db.scalar(select(AdvertisingCampaign.id).where(AdvertisingCampaign.account_id == a.id)) is None


async def test_preserve_reconciled_and_reserve_unfinished_daily_reports(sessions, monkeypatch):
    factory, accounts = sessions
    remote = provider(monkeypatch)
    a = accounts[0]
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        db.add(Receipt(account_id=a.id, profile_id=a.advertising_profile_id, report_type="sp_campaigns",
                       report_id="v1:abc", requested_at=NOW, start_date=TODAY, end_date=TODAY,
                       status="pending"))
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "daily"
        assert remote.creates == 0
        r = await db.scalar(select(Receipt).where(Receipt.account_id == a.id))
        r.status = "completed"
        db.add(Receipt(account_id=a.id, profile_id=a.advertising_profile_id, report_type="sp_campaigns",
                       report_id="unified:verified", requested_at=NOW - timedelta(days=1),
                       start_date=FIRST, end_date=FIRST, status="completed"))
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=2)) == "completed"
        assert await db.scalar(select(AdvertisingCampaign.id).where(AdvertisingCampaign.account_id == a.id)) is None


@pytest.mark.parametrize("token,delay,expected", [
    ("valid", 0, "daily"), ("valid", 20, "waiting"), ("", 0, "waiting"), (None, 0, "waiting"),
])
async def test_only_actionable_recent_daily_retries_take_priority(sessions, monkeypatch, token, delay, expected):
    factory, accounts = sessions
    provider(monkeypatch)
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        daily = await db.get(Account, accounts[1].id)
        daily.advertising_refresh_token_encrypted = token
        db.add(history.Retry(account_id=daily.id, profile_id=daily.advertising_profile_id,
                             report_type="sp_campaigns", start_date=TODAY, end_date=TODAY,
                             retry_at=NOW - timedelta(minutes=delay), attempts=1))
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == expected


async def test_expired_date_trims_before_grant_resolution(sessions, monkeypatch):
    factory, accounts = sessions
    await _first(factory, accounts[:1])
    monkeypatch.setattr(history, "_resolve", lambda *a: pytest.fail("should not contact Amazon"))
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(days=1)) == "expired"
        new = await db.scalar(select(Batch).where(Batch.status == "queued"))
        assert new.start_date == history.earliest(TODAY + timedelta(days=1))
        assert new.end_date == FIRST + timedelta(days=119)


async def test_old_throttled_download_keeps_its_id_without_blocking_new_work(sessions, monkeypatch):
    factory, accounts = sessions
    provider(monkeypatch)
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        assert await tick(db, NOW) == "waiting"
        old = await db.scalar(select(Batch).where(Batch.status == "waiting"))
        old.requested_at = NOW - timedelta(days=2)
        old.last_error = "THROTTLED"
    await _first(factory, accounts[1:2])
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(seconds=20)) == "waiting"
        jobs = list(await db.scalars(select(Batch).where(Batch.status == "waiting")))
        assert len(jobs) == 2 and old.report_id in {job.report_id for job in jobs}


async def test_failed_batch_can_be_requeued_explicitly(sessions):
    factory, accounts = sessions
    a = accounts[0]
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        b = await db.scalar(select(Batch).where(Batch.organization_id == a.organization_id))
        b.status = "failed"
        b.last_error = "REPORT_FAILED"
        b.attempts = 5
    async with factory() as db, db.begin():
        assert await enqueue_accounts(db, [a], sources=["campaigns"], today=TODAY) == 7
        assert await enqueue_accounts(db, [a], sources=["campaigns"], today=TODAY) == 0
        b = await db.scalar(select(Batch).where(Batch.start_date == FIRST, Batch.organization_id == a.organization_id))
        assert b.status == "queued" and not b.attempts and not b.last_error


@pytest.mark.parametrize("mismatch", ["advertiser", "market", "profile", "status", "test", None])
async def test_lead_must_see_each_profile_and_approved_advertiser(mismatch):
    from types import SimpleNamespace
    first = SimpleNamespace(profile="101", advertiser="first", country="IT")
    second = SimpleNamespace(profile="102", advertiser="second", country="DE")
    pages = [
        {"advertiserAccounts": [{"advertiserAccountId": "first", "status": {"statusCode": "APPROVED"},
                                 "alternateIds": [{"profileId": 101, "countryCode": "IT"}]}],
         "nextToken": "second-page"},
        {"advertiserAccounts": [{
            "advertiserAccountId": "other" if mismatch == "advertiser" else "second",
            "status": {"statusCode": "DENIED" if mismatch == "status" else "APPROVED"},
            "isTestAccount": mismatch == "test",
            "alternateIds": [{"profileId": 103 if mismatch == "profile" else 102,
                              "countryCode": "ES" if mismatch == "market" else "DE"}],
        }]},
    ]
    first._post = lambda *args: pages.pop(0)
    if mismatch:
        with pytest.raises(AmazonAPIError) as err:
            history._verify_lead({"A": first, "B": second})
        assert err.value.error_code == "ADS_HISTORY_SCOPE"
    else:
        history._verify_lead({"A": first, "B": second})
    assert not pages


async def test_requeue_after_all_members_of_split_failed(sessions):
    factory, accounts = sessions
    await _first(factory, accounts[:2])
    async with factory() as db, db.begin():
        parent = await db.scalar(select(Batch).where(Batch.organization_id == accounts[0].organization_id))
        await history._split(db, parent, "ADS_PROFILE_CHANGED", NOW)
        await db.flush()
        children = list(await db.scalars(select(Batch).where(Batch.status == "queued")))
        assert len(children) == 2
        for child in children:
            child.status = "failed"
    async with factory() as db, db.begin():
        assert await enqueue_accounts(db, accounts[:2], today=TODAY, sources=["campaigns"]) == 7
        assert (await db.get(Batch, parent.id)).status == "queued"


async def test_throttles_do_not_exhaust_failure_budget(sessions):
    factory, accounts = sessions
    await _first(factory, accounts[:1])
    async with factory() as db, db.begin():
        batch = await db.scalar(select(Batch).where(Batch.organization_id == accounts[0].organization_id))
        for i in range(5):
            await history._retry(db, batch, NOW, AmazonAPIError("test", error_code="THROTTLED"))
        await history._retry(db, batch, NOW, AmazonAPIError("test", error_code="REPORT_DOWNLOAD_FAILED"))
        assert batch.status == "queued" and batch.attempts == 1
        for i in range(2):
            await history._retry(db, batch, NOW, AmazonAPIError("test", error_code="REPORT_EXPIRED"))
        assert batch.status == "failed"


async def test_same_campaign_cannot_change_format(sessions, monkeypatch):
    factory, accounts = sessions
    a = accounts[0]
    provider(monkeypatch)
    await _first(factory, [a])
    async with factory() as db, db.begin():
        db.add(AdvertisingCampaign(account_id=a.id, campaign_id="123", campaign_name="Example",
                                   campaign_type="sponsoredBrands", state="paused"))
        assert await tick(db, NOW) == "waiting"
    async with factory() as db, db.begin():
        assert await tick(db, NOW + timedelta(minutes=2)) == "failed"
        assert await db.scalar(select(Batch.last_error).where(
            Batch.organization_id == a.organization_id)) == "ADS_HISTORY_FORMAT_CONFLICT"
        assert await db.scalar(select(Receipt.id).where(Receipt.account_id == a.id)) is None
