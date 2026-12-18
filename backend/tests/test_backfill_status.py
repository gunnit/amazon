"""Backfill honesty: Ads queueing, reclaimable failures, PARTIAL status."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, BackfillStatus
from app.services import economics_service, extraction_runner
from app.services.extraction_runner import (
    _backfill_ads_history,
    _initial_sync_one,
    _persist_sync_failure_state,
    _run_sales_backfill,
)


class FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class FakeDb:
    def __init__(self, account):
        self.account = account
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, stmt):
        return FakeResult(self.account)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def _session_factory(db):
    class _Ctx:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_exc):
            return False

    return lambda: _Ctx()


def _account(**overrides):
    account = SimpleNamespace(
        id=uuid4(),
        account_name="Test",
        account_type=AccountType.SELLER,
        is_active=True,
        advertising_profile_id=None,
        advertising_refresh_token_encrypted=None,
        sync_status=None,
        sync_error_message=None,
        sync_error_code=None,
        sync_error_kind=None,
        last_sync_failed_at=None,
        last_sync_heartbeat_at=None,
        last_backfill_status=None,
        last_backfill_started_at=None,
        last_backfill_completed_at=None,
        last_backfill_records=None,
        last_backfill_windows_skipped=None,
        last_backfill_error=None,
        last_backfill_range_start=None,
        last_backfill_range_end=None,
    )
    for key, value in overrides.items():
        setattr(account, key, value)
    return account


# --- 1. the queue handles gaps on every eligible recovery sweep -------------


@pytest.mark.asyncio
@pytest.mark.parametrize("account_type", [AccountType.SELLER, AccountType.VENDOR])
async def test_ads_history_sweep_enqueues_without_requiring_sp_api(monkeypatch, account_type):
    account = _account(account_type=account_type, advertising_profile_id="123",
                       advertising_refresh_token_encrypted="test", sp_api_refresh_token_encrypted=None)
    db = FakeDb(account)
    organization = SimpleNamespace(id=uuid4())
    service = extraction_runner.DataExtractionService
    monkeypatch.setattr(service, "_load_organization", AsyncMock(return_value=organization))
    enqueue = AsyncMock(side_effect=[5, 0])
    monkeypatch.setattr(service, "backfill_advertising_history", enqueue)

    for _ in range(2):
        assert await _backfill_ads_history(account.id, _session_factory(db)) == []
    assert enqueue.await_count == 2
    enqueue.assert_awaited_with(account, organization)
    assert db.commits == 2
    assert db.rollbacks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("active", "profile", "token"), [
    (False, "123", "test"), (True, None, "test"), (True, "123", None),
    (True, "", "test"), (True, "123", ""),
])
async def test_ads_history_skips_inactive_and_disconnected_profiles(monkeypatch, active, profile, token):
    account = _account(is_active=active, advertising_profile_id=profile, advertising_refresh_token_encrypted=token)
    db = FakeDb(account)
    load = AsyncMock()
    monkeypatch.setattr(extraction_runner.DataExtractionService, "_load_organization", load)
    assert await _backfill_ads_history(account.id, _session_factory(db)) == []
    load.assert_not_awaited()
    assert db.commits == db.rollbacks == 0


@pytest.mark.asyncio
async def test_ads_queue_failure_rolls_back_and_marks_extra_failed(monkeypatch):
    account = _account(advertising_profile_id="123", advertising_refresh_token_encrypted="test")
    db = FakeDb(account)
    service = extraction_runner.DataExtractionService
    monkeypatch.setattr(service, "_load_organization", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "backfill_advertising_history", AsyncMock(side_effect=RuntimeError("queue failed")))

    assert await _backfill_ads_history(account.id, _session_factory(db)) == ["advertising"]
    assert db.commits == 0
    assert db.rollbacks == 1


# --- 2. a phase-1 failure must leave a state the sweep can claim -------------


@pytest.mark.asyncio
async def test_phase_one_failure_leaves_a_reclaimable_backfill(monkeypatch):
    class FailingService:
        def __init__(self, _db):
            pass

        async def sync_account(self, _account_id):
            raise AmazonAPIError("throttled", error_code="QuotaExceeded")

    monkeypatch.setattr(extraction_runner, "DataExtractionService", FailingService)
    account = _account()
    db = FakeDb(account)

    await _initial_sync_one(account.id, 24, _session_factory(db))

    # The hourly sweep claims error + a recorded range; NULL is claimed by nobody.
    assert account.last_backfill_status == BackfillStatus.ERROR.value
    assert account.last_backfill_range_start is not None
    assert account.last_backfill_range_end is not None
    assert account.last_backfill_started_at is not None


# --- 3. failing extras downgrade the status to PARTIAL -----------------------


@pytest.mark.asyncio
async def test_failing_history_extra_downgrades_backfill_to_partial(monkeypatch):
    class FakeService:
        backfill_windows_skipped = 0

        def __init__(self, _db):
            pass

        async def _load_organization(self, _account):
            return SimpleNamespace(id=uuid4())

        async def backfill_sales_data(self, _account, _organization, *, start_date, end_date):
            return 100

        async def backfill_orders_history(self, _account, _organization, *, start_date, end_date):
            raise AmazonAPIError("orders blew up")

        async def backfill_returns_history(self, _account, _organization, *, start_date, end_date):
            return 3

    class FakeEconomics:
        def __init__(self, _db):
            pass

        async def backfill_economics_history(self, _account, _organization, *, start_date, end_date):
            return 7

    monkeypatch.setattr(extraction_runner, "DataExtractionService", FakeService)
    monkeypatch.setattr(economics_service, "EconomicsService", FakeEconomics)
    account = _account()
    db = FakeDb(account)

    await _run_sales_backfill(
        account.id, _session_factory(db), date(2026, 6, 1), date(2026, 8, 1)
    )

    assert account.last_backfill_status == BackfillStatus.PARTIAL.value
    assert account.last_backfill_windows_skipped == 1
    assert "orders" in account.last_backfill_error
    assert account.last_backfill_records == 100


@pytest.mark.asyncio
async def test_all_extras_succeeding_still_reports_success(monkeypatch):
    class FakeService:
        backfill_windows_skipped = 0

        def __init__(self, _db):
            pass

        async def _load_organization(self, _account):
            return SimpleNamespace(id=uuid4())

        async def backfill_sales_data(self, _account, _organization, *, start_date, end_date):
            return 100

        async def backfill_orders_history(self, _account, _organization, *, start_date, end_date):
            return 5

        async def backfill_returns_history(self, _account, _organization, *, start_date, end_date):
            return 3

    class FakeEconomics:
        def __init__(self, _db):
            pass

        async def backfill_economics_history(self, _account, _organization, *, start_date, end_date):
            return 7

    monkeypatch.setattr(extraction_runner, "DataExtractionService", FakeService)
    monkeypatch.setattr(economics_service, "EconomicsService", FakeEconomics)
    account = _account()
    db = FakeDb(account)

    await _run_sales_backfill(
        account.id, _session_factory(db), date(2026, 6, 1), date(2026, 8, 1)
    )

    assert account.last_backfill_status == BackfillStatus.SUCCESS.value
    assert account.last_backfill_error is None


# --- 4. an expired LWA secret gets its own error code ------------------------


@pytest.mark.asyncio
async def test_expired_lwa_secret_gets_its_own_error_code():
    account = _account()
    db = FakeDb(account)
    exc = AmazonAPIError(
        "403 Forbidden: The LWA secret token you provided has expired.",
        error_code="AUTH_FAILED",
    )

    await _persist_sync_failure_state(account.id, _session_factory(db), exc)

    assert account.sync_error_code == "LWA_SECRET_EXPIRED"


@pytest.mark.asyncio
async def test_other_auth_failures_keep_the_generic_code():
    account = _account()
    db = FakeDb(account)
    exc = AmazonAPIError("403 Forbidden: Access to requested resource is denied.",
                         error_code="AUTH_FAILED")

    await _persist_sync_failure_state(account.id, _session_factory(db), exc)

    assert account.sync_error_code == "AUTH_FAILED"
