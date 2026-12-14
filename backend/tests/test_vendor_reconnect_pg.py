import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import accounts
from app.config import settings
from app.core.security import decrypt_value, encrypt_value
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.models.user import Organization, OrganizationMember, User, UserRole
from app.schemas.account import AmazonOAuthStartRequest


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]


@pytest_asyncio.fixture
async def scope(monkeypatch):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    for name in ("AMAZON_SP_API_APP_ID", "AMAZON_SP_API_CLIENT_ID", "AMAZON_SP_API_CLIENT_SECRET"):
        monkeypatch.setattr(settings, name, "synthetic-client")
    async with factory() as db:
        tag = uuid4().hex
        admin = User(email=f"{tag}@example.test", full_name="Test Admin", hashed_password="synthetic")
        org = Organization(name="Test organization", slug=tag)
        db.add_all([org, admin])
        await db.flush()
        member = OrganizationMember(user_id=admin.id, organization_id=org.id, role=UserRole.ADMIN)
        account = AmazonAccount(
            account_name="Sample Vendor",
            account_type=AccountType.VENDOR,
            organization_id=org.id,
            marketplace_country="DE",
            marketplace_id="A1PA6795UKMFR9",
            seller_id="old-group",
            sp_api_refresh_token_encrypted=encrypt_value("incumbent"),
            advertising_refresh_token_encrypted=encrypt_value("ad-grant"),
            sync_error_code="VENDOR_MARKETPLACE_MISMATCH",
        )
        db.add_all([account, member])
        await db.commit()
        org_id, admin_id = org.id, admin.id
        calls = []

        class LWA:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, data):
                calls.append(data["code"])
                return SimpleNamespace(
                    status_code=200, json=lambda: {"refresh_token": "candidate-" + data["code"]}
                )

        import httpx

        monkeypatch.setattr(httpx, "AsyncClient", LWA)
        try:
            yield db, org, admin, member, account, calls
        finally:
            await db.rollback()
            async with factory() as clean:
                await clean.execute(delete(Organization).where(Organization.id == org_id))
                await clean.execute(delete(User).where(User.id == admin_id))
                await clean.commit()
    await engine.dispose()


async def begin(db, org, user, account, **kwargs):
    data = {
        "account_id": account.id,
        "account_type": "vendor",
        "marketplace_id": account.marketplace_id,
        "marketplace_country": account.marketplace_country,
    }
    url = (
        await accounts.start_amazon_oauth(AmazonOAuthStartRequest(**(data | kwargs)), user, org, db)
    ).consent_url
    return parse_qs(urlparse(url).query)["state"][0]


async def receive(db, state, code="one", identity="replacement-group"):
    return (await accounts.amazon_oauth_callback(db, state, code, identity, None)).headers["location"]


@pytest.mark.parametrize("outcome", ["valid", "inconsistent", "missing_detail", "scope", "old", "duplicate", "write_error"])
async def test_invalid_sales_day_gets_one_fresh_scoped_retry_without_losing_inventory(scope, monkeypatch, outcome):
    from app.core.exceptions import AmazonAPIError
    from app.services.data_extraction import DataExtractionService, vendor_inventory_week
    from app.services.vendor_reconnect import latest_candidate
    from app.services.vendor_reconnect_verification import verify_candidate

    db, org, admin, _, account, _ = scope
    assert "vendor_verification_pending" in await receive(db, await begin(db, org, admin, account))
    candidate = await latest_candidate(db, org.id, account.id)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    day, now = candidate.report_date, datetime.now(timezone.utc)
    start, end = day - timedelta(days=7), day - timedelta(days=1)
    ws, we = vendor_inventory_week(day)
    client = Mock()
    monkeypatch.setattr(DataExtractionService, "_create_sp_api_client", lambda *_: client)
    client.marketplace.marketplace_id = account.marketplace_id
    client.request_vendor_sales_report.side_effect = ["first", "retry" if outcome != "duplicate" else "first"]
    client.request_vendor_inventory_report.return_value = "stock"
    stock = {"startDate": str(ws), "endDate": str(we), "sellableOnHandInventoryUnits": 2}
    client.check_vendor_inventory_report.return_value = ({
        "inventoryAggregate": [stock], "inventoryByAsin": [dict(stock, asin="A")],
    }, now)
    money = {"currencyCode": "EUR", "amount": "5.00"}

    def row(d):
        return {"startDate": str(d), "endDate": str(d), "shippedRevenue": money, "shippedCogs": money, "shippedUnits": 1}

    bad_day = {"salesAggregate": [row(day)], "salesByAsin": [dict(row(day), asin="A", shippedUnits=2)]}
    # Only the first day in the retry reconciles. Never infer a zero for missing days.
    retry = {"salesAggregate": [row(start), row(end)], "salesByAsin": [dict(row(start), asin="A")]}
    if outcome == "inconsistent":
        retry["salesByAsin"][0]["shippedUnits"] = 2
    if outcome == "missing_detail":
        zero = dict(money, amount="0.00")
        retry = {"salesAggregate": [dict(row(start), shippedUnits=0, shippedRevenue=zero, shippedCogs=zero)]}
    last = (retry, now if outcome != "old" else now - timedelta(days=1))
    if outcome == "scope":
        last = AmazonAPIError("wrong market", error_code="REPORT_SCOPE_MISMATCH")
    client.check_vendor_sales_report.side_effect = [None, (bad_day, now), None, last, last]

    assert await verify_candidate(candidate.id, factory) == 0
    await db.refresh(candidate)
    stock_verified = candidate.inventory_verified_at
    assert stock_verified and not candidate.sales_verified_at
    assert await verify_candidate(candidate.id, factory) == 0
    await db.refresh(candidate)
    assert candidate.status == "pending" and candidate.candidate_token_encrypted
    assert candidate.rejected_sales_report_id == "first" and candidate.sales_report_id is None
    assert await verify_candidate(candidate.id, factory) == 0
    if outcome == "write_error":
        from sqlalchemy.ext.asyncio import AsyncSession

        execute = AsyncSession.execute

        async def fail_proof_write(session, stmt, *args, **kwargs):
            if getattr(stmt, "is_update", False) and "sales_verified_at" in stmt.compile().params:
                raise RuntimeError("interrupted proof write")
            return await execute(session, stmt, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "execute", fail_proof_write)
            assert await verify_candidate(candidate.id, factory) == 0
        await db.refresh(candidate)
        assert candidate.status == "pending" and not candidate.sales_verified_at
    valid = outcome in {"valid", "write_error"}
    assert await verify_candidate(candidate.id, factory) == int(valid)
    assert await verify_candidate(candidate.id, factory) == 0
    await db.refresh(candidate)
    assert candidate.inventory_verified_at == stock_verified and candidate.report_date == day
    client.request_vendor_inventory_report.assert_called_once_with(ws, we, "SOURCING")
    client.check_vendor_inventory_report.assert_called_once_with("stock", ws, we, "SOURCING")
    assert client.request_vendor_sales_report.call_args_list == [call(day, day, "SOURCING"), call(start, end, "SOURCING")]
    if valid:
        assert candidate.status == "verified" and candidate.sales_report_id == "retry"
        assert candidate.sales_verified_date == start and candidate.sales_verified_at
        assert client.check_vendor_sales_report.call_args_list[-2:] == [call("retry", start, end, "SOURCING")] * 2
    else:
        assert candidate.status == "failed" and candidate.candidate_token_encrypted is None
        assert not candidate.sales_verified_at and not candidate.verified_at
        assert candidate.failure_code == {
            "scope": "REPORT_SCOPE_MISMATCH", "old": "REPORT_PREDATES_CONSENT", "duplicate": "REPORT_SCOPE_MISMATCH",
        }.get(outcome, "REPORT_DOCUMENT_INVALID")
    await db.refresh(account)
    assert decrypt_value(account.sp_api_refresh_token_encrypted) == "incumbent"
    if valid:
        from app.services import extraction_runner

        jobs = []
        monkeypatch.setattr(extraction_runner, "initial_sync_in_thread", jobs.append)
        await accounts.activate_vendor_reconnect(account.id, candidate.id, admin, org, db)
        assert jobs == [account.id] and account.seller_id == "replacement-group"


async def test_verified_candidate_is_separate_idempotent_and_requires_admin_promotion(scope, monkeypatch):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    db, org, admin, member, account, calls = scope
    state = await begin(db, org, admin, account)
    assert "vendor_verification_pending" in await receive(db, state)
    assert "vendor_verification_pending" in await receive(db, state)
    assert calls == ["one"]
    c = (await db.scalars(select(Candidate).where(Candidate.account_id == account.id))).one()
    assert c.status == "pending" and c.requested_by == admin.id
    assert (c.prior_partner_id, c.returned_partner_id) == ("old-group", "replacement-group")
    assert decrypt_value(c.candidate_token_encrypted) == "candidate-one"
    assert decrypt_value(account.sp_api_refresh_token_encrypted) == "incumbent"
    assert c.report_date == datetime.now(timezone.utc).date() - timedelta(days=7)
    with pytest.raises(HTTPException, match="NOT_VERIFIED"):
        await accounts.activate_vendor_reconnect(account.id, c.id, admin, org, db)
    c.sales_report_id = "sale"
    c.inventory_report_id = "inventory"
    c.verified_at = c.sales_verified_at = c.inventory_verified_at = datetime.now(timezone.utc)
    c.status = "verified"
    await db.commit()
    assert "vendor_verification_pending" in await receive(db, await begin(db, org, admin, account), "two")
    assert decrypt_value(c.candidate_token_encrypted) == "candidate-one"
    member.role = UserRole.MEMBER
    await db.commit()
    with pytest.raises(HTTPException) as denied:
        await accounts.activate_vendor_reconnect(account.id, c.id, admin, org, db)
    assert denied.value.status_code == 403
    member.role = UserRole.ADMIN
    await db.commit()
    jobs = []
    import app.services.extraction_runner as runner

    monkeypatch.setattr(runner, "initial_sync_in_thread", lambda aid: jobs.append(aid))
    await accounts.activate_vendor_reconnect(account.id, c.id, admin, org, db)
    await accounts.activate_vendor_reconnect(account.id, c.id, admin, org, db)
    assert jobs == [account.id] and account.seller_id == "replacement-group"
    assert decrypt_value(account.sp_api_refresh_token_encrypted) == "candidate-one"
    assert decrypt_value(account.advertising_refresh_token_encrypted) == "ad-grant"
    assert (c.status, c.activated_by, c.candidate_token_encrypted, c.sales_report_id) == (
        "activated",
        admin.id,
        None,
        "sale",
    )


@pytest.mark.parametrize("receipt_status", ["returns_only", "return_retry"])
async def test_verified_return_zero_is_retail_history(scope, receipt_status):
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt
    from app.services.vendor_reconnect import has_retail_history

    db, _, _, _, account, _ = scope
    day = datetime.now(timezone.utc).date()
    db.add(Receipt(
        account_id=account.id, marketplace_id=account.marketplace_id, report_id="historical-zero",
        start_date=day, end_date=day, distributor_view="SOURCING", sourcing_only=True,
        status=receipt_status, applied_return_totals={day.isoformat(): 0},
    ))
    await db.flush()
    assert await has_retail_history(db, account.id)


@pytest.mark.parametrize(
    "reason", ["commercial_history", "changed_incumbent", "group_conflict", "missing_proof", "expired",
               "reused_rejection", "undated_retry", "outside_retry", "same_day_retry", "wrong_day"]
)
async def test_activation_rechecks_evidence_and_current_binding(scope, reason):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    db, org, admin, member, account, _ = scope
    await receive(db, await begin(db, org, admin, account))
    c = (await db.scalars(select(Candidate).where(Candidate.account_id == account.id))).one()
    now = datetime.now(timezone.utc)
    c.status = "verified"
    c.verified_at = c.sales_verified_at = c.inventory_verified_at = now
    c.sales_report_id = "sales"
    c.inventory_report_id = "stock"
    if reason == "commercial_history":
        db.add(
            SalesData(
                account_id=account.id,
                date=c.report_date,
                asin="__DAILY_TOTAL__",
                currency="EUR",
                shipped_revenue=0,
            )
        )
    elif reason == "changed_incumbent":
        account.sp_api_refresh_token_encrypted = encrypt_value("rotated")
    elif reason == "group_conflict":
        db.add(
            AmazonAccount(
                organization_id=org.id,
                account_type=AccountType.VENDOR,
                account_name="Different entity",
                marketplace_country=account.marketplace_country,
                marketplace_id=account.marketplace_id,
                seller_id=c.returned_partner_id,
            )
        )
    elif reason == "missing_proof":
        c.inventory_verified_at = None
    elif reason == "wrong_day":
        c.sales_verified_date = c.report_date - timedelta(days=1)
    elif reason in {"reused_rejection", "undated_retry", "outside_retry", "same_day_retry"}:
        c.rejected_sales_report_id = c.sales_report_id if reason == "reused_rejection" else "previous"
        if reason != "undated_retry":
            days = {"outside_retry": 8, "same_day_retry": 0}.get(reason, 1)
            c.sales_verified_date = c.report_date - timedelta(days=days)
    else:
        c.expires_at = now - timedelta(seconds=1)
    await db.commit()
    with pytest.raises(HTTPException) as denied:
        await accounts.activate_vendor_reconnect(account.id, c.id, admin, org, db)
    assert denied.value.status_code == 409 and account.seller_id == "old-group"
    assert decrypt_value(account.advertising_refresh_token_encrypted) == "ad-grant"
    if reason in ("changed_incumbent", "expired"):
        latest = await accounts.get_vendor_reconnect(account.id, admin, org, db)
        assert latest.status == "failed"
        assert latest.failure_code == denied.value.detail
        assert c.candidate_token_encrypted is None


async def test_binding_scope_admin_and_mismatch_are_required(scope):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    db, org, admin, member, account, _ = scope
    state = await begin(db, org, admin, account)
    member.role = UserRole.MEMBER
    await db.commit()
    assert "seller_mismatch" in await receive(db, state)
    assert "seller_mismatch" in await receive(db, await begin(db, org, admin, account))
    assert not list(await db.scalars(select(Candidate).where(Candidate.account_id == account.id)))
    with pytest.raises(HTTPException):
        await begin(db, org, admin, account, marketplace_country="FR", marketplace_id="A13V1IB3VIYZZH")


async def test_superseded_callback_never_replaces_newer_candidate(scope):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate
    from app.schemas.account import VendorReconnectResponse, AmazonAccountUpdate

    db, org, admin, member, account, calls = scope
    first = await begin(db, org, admin, account)
    assert "vendor_verification_pending" in await receive(db, first)
    second = await begin(db, org, admin, account)
    assert "vendor_verification_pending" in await receive(db, second, "two")
    assert "vendor_reconnect_inactive" in await receive(db, first)
    assert calls == ["one", "two"]
    history = list(
        await db.scalars(
            select(Candidate).where(Candidate.account_id == account.id).order_by(Candidate.created_at)
        )
    )
    assert [r.status for r in history] == ["superseded", "pending"]
    assert history[0].candidate_token_encrypted is None
    safe = VendorReconnectResponse.model_validate(
        await accounts.get_vendor_reconnect(account.id, admin, org, db)
    ).model_dump()
    assert safe["id"] == history[1].id
    assert not ({"consent_nonce", "candidate_token_encrypted", "incumbent_token_fingerprint"} & safe.keys())
    with pytest.raises(HTTPException) as blocked:
        await accounts.update_account(account.id, AmazonAccountUpdate(refresh_token="manual"), admin, org, db)
    assert blocked.value.status_code == 409
    assert decrypt_value(account.sp_api_refresh_token_encrypted) == "incumbent"


async def test_foreign_organization_cannot_read_or_promote_vendor_candidate(scope):
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate

    db, org, admin, member, account, calls = scope
    await receive(db, await begin(db, org, admin, account))
    c = await db.scalar(select(Candidate).where(Candidate.account_id == account.id))
    other_org = Organization(name="Another organization", slug=uuid4().hex)
    db.add(other_org)
    await db.flush()
    db.add(OrganizationMember(user_id=admin.id, organization_id=other_org.id, role=UserRole.ADMIN))
    await db.flush()
    with pytest.raises(HTTPException) as denied:
        await accounts.get_vendor_reconnect(account.id, admin, other_org, db)
    assert denied.value.status_code == 404
    with pytest.raises(HTTPException) as denied:
        await accounts.activate_vendor_reconnect(account.id, c.id, admin, other_org, db)
    assert denied.value.status_code == 404


async def test_replacement_grant_never_reuses_old_companion_or_terminal_authority(scope, monkeypatch):
    from unittest.mock import Mock
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt
    from app.services.data_extraction import DataExtractionService
    from app.services.vendor_sales_receipts import VendorSalesReceipts
    from app.services import extraction_runner

    db, org, admin, _, account, _ = scope
    await receive(db, await begin(db, org, admin, account))
    candidate = await db.scalar(select(Candidate).where(Candidate.account_id == account.id))
    now = datetime.now(timezone.utc)
    candidate.status = "verified"
    candidate.verified_at = candidate.sales_verified_at = candidate.inventory_verified_at = now
    candidate.sales_report_id = "verified-sales"
    candidate.inventory_report_id = "verified-inventory"
    scope_fields = dict(
        account_id=account.id,
        marketplace_id=account.marketplace_id,
        start_date=candidate.report_date,
        end_date=candidate.report_date,
        requested_at=now,
    )
    manufacturing = Receipt(
        **scope_fields,
        report_id="old-m",
        distributor_view="MANUFACTURING",
        status="failed",
        last_error_code="VENDOR_SOURCING_ONLY",
    )
    sourcing = Receipt(**scope_fields, report_id="old-s", distributor_view="SOURCING", status="pending")
    db.add_all([manufacturing, sourcing])
    await db.commit()
    monkeypatch.setattr(extraction_runner, "initial_sync_in_thread", lambda aid: None)
    await accounts.activate_vendor_reconnect(account.id, candidate.id, admin, org, db)
    client = Mock(marketplace=SimpleNamespace(marketplace_id=account.marketplace_id))
    client.request_vendor_sales_report.side_effect = lambda start, end, view: "new-" + view
    service = DataExtractionService(db)
    service._create_sp_api_client = Mock(return_value=client)
    queue = VendorSalesReceipts(service)
    assert await queue.resume(account, org, 5) == 0
    service._create_sp_api_client.assert_not_called()
    day = candidate.report_date
    new_s = await queue._register(client, account, day, day, "SOURCING", only_if_missing=True)
    assert new_s.report_id == "new-SOURCING" and not await queue._sourcing_policy(new_s)
    new_m = await queue._register(client, account, day, day, "MANUFACTURING")
    assert new_m.report_id == "new-MANUFACTURING"
    await db.refresh(manufacturing)
    await db.refresh(sourcing)
    assert manufacturing.retired_by_candidate_id == sourcing.retired_by_candidate_id == candidate.id
    assert (manufacturing.status, manufacturing.last_error_code, sourcing.status) == (
        "failed",
        "VENDOR_SOURCING_ONLY",
        "pending",
    )


async def test_full_sync_refreshes_a_preloaded_vendor_grant_before_client_creation(scope):
    from app.models.amazon_account import SyncStatus
    from app.services.data_extraction import DataExtractionService
    from sqlalchemy import update

    db, _, _, _, account, _ = scope
    original = account.sp_api_refresh_token_encrypted
    new_token = encrypt_value("actual-current-grant")
    async with async_sessionmaker(db.bind)() as separate:
        await separate.execute(
            update(AmazonAccount)
            .where(AmazonAccount.id == account.id)
            .values(sp_api_refresh_token_encrypted=new_token)
        )
        await separate.commit()
    assert account.sp_api_refresh_token_encrypted == original
    service = DataExtractionService(db)

    async def verify_committed_claim(current):
        assert current.sp_api_refresh_token_encrypted == new_token
        async with async_sessionmaker(db.bind)() as reader:
            status = await reader.scalar(
                select(AmazonAccount.sync_status).where(AmazonAccount.id == current.id)
            )
            assert status == SyncStatus.SYNCING
        raise RuntimeError("verified current grant and committed claim")

    service._load_organization = verify_committed_claim
    with pytest.raises(RuntimeError, match="verified current grant and committed claim"):
        await service.sync_account(account.id)


async def test_standalone_inventory_cannot_publish_an_old_vendor_grant(scope):
    from sqlalchemy import update
    from unittest.mock import AsyncMock, Mock

    from app.core.exceptions import AmazonAPIError
    from app.services.data_extraction import DataExtractionService

    db, _, _, _, account, _ = scope
    async with async_sessionmaker(db.bind)() as separate:
        await separate.execute(
            update(AmazonAccount)
            .where(AmazonAccount.id == account.id)
            .values(sp_api_refresh_token_encrypted=encrypt_value("replacement-grant"))
        )
        await separate.commit()
    service = DataExtractionService(db)
    client = Mock()
    client.marketplace.marketplace_id = account.marketplace_id
    service._create_sp_api_client = Mock(return_value=client)
    service._upsert_inventory_record = AsyncMock()
    with pytest.raises(AmazonAPIError):
        await service.sync_vendor_inventory(account)
    client.request_vendor_inventory_report.assert_not_called()
    service._upsert_inventory_record.assert_not_called()
