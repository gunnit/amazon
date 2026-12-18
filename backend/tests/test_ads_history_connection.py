"""Ads history follows the saved profile, independently of the retail sync."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.api.v1 import accounts
from app.config import settings
from app.models.amazon_account import AccountType, AmazonAccount, SyncStatus
from app.schemas.account import AmazonAccountCreate, AmazonAccountUpdate
from app.services import ads_history, extraction_runner

pytestmark = pytest.mark.asyncio
MARKET = dict(account_name="Example", marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT")


@pytest.fixture
def connection(monkeypatch):
    org = SimpleNamespace(id=uuid4(), settings={})
    existing = AmazonAccount(**MARKET, organization_id=org.id, account_type=AccountType.SELLER,
                             is_active=True, last_backfill_status="success")
    events = []

    def refresh(account):
        if not account.id:
            account.id = uuid4()
            account.created_at = account.updated_at = datetime.utcnow()
            account.sync_status = SyncStatus.PENDING
            if account.is_active is None:
                account.is_active = True

    refresh(existing)
    db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: existing)),
        scalar=AsyncMock(return_value=False), add=Mock(), flush=AsyncMock(),
        refresh=AsyncMock(side_effect=refresh), commit=AsyncMock(side_effect=lambda: events.append("commit")),
    )
    enqueue = AsyncMock(side_effect=lambda *_: events.append("queue"))
    initial = Mock(side_effect=lambda *_: events.append("initial"))
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", None)
    monkeypatch.setattr(accounts, "encrypt_value", lambda value: f"sealed-{value}")
    monkeypatch.setattr(ads_history, "enqueue_accounts", enqueue)
    monkeypatch.setattr(extraction_runner, "initial_sync_in_thread", initial)

    async def update(**edits):
        return await accounts.update_account(existing.id, AmazonAccountUpdate(**edits), None, org, db)

    return SimpleNamespace(db=db, org=org, account=existing, enqueue=enqueue, initial=initial,
                           update=update, events=events)


async def test_new_ads_only_connection_queues_before_starting_initial_sync(connection):
    c = connection
    request = AmazonAccountCreate(**MARKET, account_type="vendor",
                                  advertising_refresh_token="test", advertising_profile_id="123")
    response = await accounts.create_account(request, None, c.org, c.db)
    created = c.db.add.call_args.args[0]
    assert created.id == response.id and created.organization_id == c.org.id
    assert response.has_advertising_refresh_token and not response.has_refresh_token
    c.enqueue.assert_awaited_once_with(c.db, [created])
    c.initial.assert_called_once_with(response.id)
    assert c.events == ["queue", "commit", "initial"]


@pytest.mark.parametrize(("profile", "token", "active", "edits"), [
    (None, None, True, dict(advertising_refresh_token="new", advertising_profile_id="123")),
    (None, "sealed-old", True, dict(advertising_profile_id="123")),
    ("123", None, True, dict(advertising_refresh_token="new")),
    ("123", "sealed-old", True, dict(advertising_refresh_token="new")),
    ("123", "sealed-old", False, dict(is_active=True)),
])
async def test_late_connection_or_reactivation_uses_existing_transaction(connection, profile, token, active, edits):
    c = connection
    c.account.advertising_profile_id = profile
    c.account.advertising_refresh_token_encrypted = token
    c.account.is_active = active
    response = await c.update(**edits)
    assert response.advertising_profile_id == "123" and response.has_advertising_refresh_token
    assert response.last_backfill_status == "success"
    c.enqueue.assert_awaited_once_with(c.db, [c.account])
    assert c.events == ["queue"]


@pytest.mark.parametrize(("profile", "token", "edits"), [
    ("123", "sealed", dict(account_name="Renamed", advertising_profile_id="123", is_active=True)),
    ("123", "sealed", dict(is_active=False)),
    (None, None, dict(advertising_profile_id="123")),
    (None, None, dict(advertising_refresh_token="new")),
    ("123", "sealed", dict(advertising_profile_id=" ")),
])
async def test_no_new_plan_for_unrelated_edits_or_incomplete_grants(connection, profile, token, edits):
    c = connection
    c.account.advertising_profile_id = profile
    c.account.advertising_refresh_token_encrypted = token
    await c.update(**edits)
    assert c.events == []


async def test_fixture_mode_allows_edits_without_queuing_real_reports(connection, monkeypatch):
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", "fixtures")
    response = await connection.update(advertising_profile_id="123", advertising_refresh_token="test")
    assert response.has_advertising_refresh_token
    assert connection.events == []
