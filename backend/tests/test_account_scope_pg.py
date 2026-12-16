"""An account's stored history must stay attached to its original scope."""
import os
from datetime import date
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import accounts
from app.config import settings
from app.models.advertising import AdvertisingCampaign, AdvertisingReportRequest
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.schemas.account import AmazonAccountUpdate

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"
)]
DAY = date(2026, 11, 12)


def campaign(account):
    return AdvertisingCampaign(account_id=account.id, campaign_id="42", state="enabled")


@pytest_asyncio.fixture
async def scope():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org = Organization(name="Test", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            account = AmazonAccount(
                organization_id=org.id, account_type=AccountType.SELLER, account_name="Italy",
                marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT", advertising_profile_id="123",
            )
            db.add(account)
            await db.flush()

            async def update(**fields):
                return await accounts.update_account(account.id, AmazonAccountUpdate(**fields), None, org, db)

            yield db, account, update
            await db.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("changes", [
    {"advertising_profile_id": "456"}, {"advertising_profile_id": ""},
    {"marketplace_id": "A1PA6795UKMFR9"}, {"marketplace_country": "DE"}, {"account_type": "vendor"},
])
async def test_campaign_history_pins_scope_before_editing_any_fields(scope, changes):
    db, account, update = scope
    db.add(campaign(account))
    await db.flush()
    with pytest.raises(HTTPException) as error:
        await update(account_name="Changed", **changes)
    assert error.value.status_code == 409
    assert account.account_name == "Italy" and account.advertising_profile_id == "123"
    assert account.marketplace_country == "IT" and account.account_type == AccountType.SELLER


@pytest.mark.parametrize("status", ["pending", "completed"])
async def test_empty_or_pending_report_also_pins_profile(scope, status):
    db, account, update = scope
    db.add(AdvertisingReportRequest(account_id=account.id, profile_id="123", status=status,
                                    report_type="sp_campaigns", report_id="empty", start_date=DAY, end_date=DAY))
    await db.flush()
    with pytest.raises(HTTPException) as error:
        await update(advertising_profile_id="456")
    assert error.value.status_code == 409


async def test_failed_authorization_does_not_pin_profile(scope):
    db, account, update = scope
    db.add(AdvertisingReportRequest(account_id=account.id, profile_id="123", status="failed",
                                    report_type="sp_campaigns", report_id="denied", start_date=DAY, end_date=DAY))
    await db.flush()
    assert (await update(advertising_profile_id="456")).advertising_profile_id == "456"


async def test_first_ads_connection_is_independent_of_retail_history(scope):
    db, account, update = scope
    account.advertising_profile_id = None
    db.add(SalesData(account_id=account.id, date=DAY, asin="B0TEST0001", ordered_product_sales=50))
    await db.flush()
    assert (await update(advertising_profile_id="456")).advertising_profile_id == "456"
    with pytest.raises(HTTPException) as error:
        await update(marketplace_country="DE")
    assert error.value.status_code == 409


async def test_same_profile_reconnect_and_rename_preserve_history(scope, monkeypatch):
    db, account, update = scope
    db.add(campaign(account))
    await db.flush()
    monkeypatch.setattr(accounts, "encrypt_value", lambda value: f"encrypted-{value}")
    response = await update(account_name="Renamed", marketplace_country="IT", account_type="seller",
                            advertising_profile_id="123", advertising_refresh_token="new")
    assert response.account_name == "Renamed"
    assert account.advertising_refresh_token_encrypted == "encrypted-new"


async def test_existing_default_profile_can_be_made_explicit_only_for_same_profile(scope, monkeypatch):
    db, account, update = scope
    monkeypatch.setattr(settings, "AMAZON_ADS_PROFILE_ID", "123")
    account.advertising_profile_id = None
    db.add(campaign(account))
    await db.flush()
    with pytest.raises(HTTPException) as error:
        await update(advertising_profile_id="456")
    assert error.value.status_code == 409
    assert (await update(advertising_profile_id="123")).advertising_profile_id == "123"


async def test_default_profile_cannot_override_foreign_report_evidence(scope, monkeypatch):
    db, account, update = scope
    monkeypatch.setattr(settings, "AMAZON_ADS_PROFILE_ID", "456")
    account.advertising_profile_id = None
    db.add(AdvertisingReportRequest(account_id=account.id, profile_id="123", status="completed",
                                    report_type="sp_campaigns", report_id="old", start_date=DAY, end_date=DAY))
    await db.flush()
    with pytest.raises(HTTPException) as error:
        await update(advertising_profile_id="456")
    assert error.value.status_code == 409


async def test_empty_account_can_be_corrected_even_when_another_account_has_ads(scope):
    db, account, update = scope
    other = AmazonAccount(
        organization_id=account.organization_id, account_type=AccountType.SELLER, account_name="Other",
        marketplace_id=account.marketplace_id, marketplace_country="IT", advertising_profile_id="123",
    )
    db.add(other)
    await db.flush()
    db.add(campaign(other))
    await db.flush()
    response = await update(advertising_profile_id="456", account_type="vendor",
                            marketplace_country="DE", marketplace_id="A1PA6795UKMFR9")
    assert response.marketplace_country == "DE" and response.advertising_profile_id == "456"
