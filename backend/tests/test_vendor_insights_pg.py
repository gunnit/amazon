"""On-demand Vendor receipt recovery with real PostgreSQL locking and a fake provider."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import os
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, inspect, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.services
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.user import Organization
from app.models.vendor_insight import VendorInsight as Receipt
from app.services import vendor_insights as journal

START, END = date(2026, 12, 1), date(2026, 12, 15)
ROWS = [{"asin": "B000TEST01", "date": "2026-12-01", "value": 0.0}, {"asin": "B000TEST02", "value": None}]


@pytest_asyncio.fixture
async def scope(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.skip("requires a migrated PostgreSQL test database")
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    tag = uuid4().hex
    try:
        async with factory() as db:
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            account = AmazonAccount(
                organization_id=org.id, account_type=AccountType.VENDOR, account_name=tag,
                marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT", sp_api_refresh_token_encrypted="configured",
            )
            db.add(account)
            await db.commit()
            provider = Mock()
            provider.submit.side_effect = lambda *_: uuid4().hex
            provider.poll.return_value = None
            client = Mock()
            client.marketplace.marketplace_id = account.marketplace_id
            make = Mock(return_value=client)
            monkeypatch.setattr(app.services, "vendor_insight_documents", provider, raising=False)
            monkeypatch.setattr(journal.DataExtractionService, "_create_sp_api_client", make)
            clock = [datetime(2026, 12, 16, 5, tzinfo=timezone.utc)]
            monkeypatch.setattr(journal, "_now", lambda: clock[0])

            async def fetch(kind="traffic", start=START, end=END, *, request=True):
                return await journal.vendor_insights(db, account, org, kind, start, end, request=request)

            yield SimpleNamespace(db=db, org=org, account=account, factory=factory, provider=provider,
                                  client=client, make=make, clock=clock, fetch=fetch)
    finally:
        async with factory() as db:
            await db.execute(delete(Organization).where(Organization.slug == tag))
            await db.commit()
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_creates_receipt_table_and_indexes(scope):
    def verify(conn):
        metadata = inspect(conn)
        columns = metadata.get_columns("vendor_insights")
        assert {col["name"]: col["nullable"] for col in columns} == {
            column.name: column.nullable for column in Receipt.__table__.columns
        }
        assert str(next(c["type"] for c in columns if c["name"] == "rows")) == "JSONB"
        assert {idx.name for idx in Receipt.__table__.indexes} <= {
            idx["name"] for idx in metadata.get_indexes("vendor_insights")
        }
        assert metadata.get_foreign_keys("vendor_insights")[0]["options"]["ondelete"] == "CASCADE"
        assert {check["name"] for check in metadata.get_check_constraints("vendor_insights")} == {
            "ck_vendor_insights_valid_window", "ck_vendor_insights_valid_status",
        }

    await (await scope.db.connection()).run_sync(verify)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,start,end", [
    ("traffic", START, END), ("margin", START, START), ("forecast", None, None),
])
async def test_exact_scope_post_reuse_lease_and_cache_refresh(scope, kind, start, end):
    async def get(request=False):
        result = await scope.fetch(kind, start, end, request=request)
        assert set(result) == {"kind", "status", "updated_at", "rows", "error"}
        assert result["kind"] == kind
        return result

    assert (await get())["status"] == "none"
    scope.make.assert_not_called()
    first = await get(True)
    assert first["status"] == "pending" and first["rows"] == [] and first["error"] is None
    scope.provider.submit.assert_called_once_with(scope.client, kind, start, end)
    original = await scope.db.scalar(select(Receipt).where(Receipt.account_id == scope.account.id))
    assert original.report_id and original.report_id not in str(first)
    assert await get(True) == first
    scope.clock[0] += journal.FIRST_POLL
    assert await get() == first
    scope.provider.poll.assert_not_called()
    assert (await get(True))["status"] == "pending"
    scope.provider.poll.assert_called_once_with(scope.client, kind, start, end, original.report_id)
    scope.clock[0] += journal.POLL_INTERVAL
    scope.provider.poll.return_value = ROWS
    async with scope.factory() as worker:
        account = await worker.get(AmazonAccount, scope.account.id)
        assert await journal.resume_vendor_insights(worker, account, scope.org) == len(ROWS)
        assert await journal.resume_vendor_insights(worker, account, scope.org) == 0
    ready = await get()
    assert ready == dict(kind=kind, status="ready", updated_at=scope.clock[0], rows=ROWS, error=None)
    scope.clock[0] += journal.READY_TTL - timedelta(seconds=1)
    assert await get(True) == ready
    scope.clock[0] += timedelta(seconds=1)
    assert await get() == ready
    assert (await get(True))["status"] == "pending"
    assert scope.provider.submit.call_count == 2 and scope.provider.poll.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,start,end", [
    ("traffic", START, END + timedelta(days=1)), ("margin", END, START), ("forecast", START, END),
    ("forecast", START, None), ("margin", None, None), ("traffic", START, None), ("other", START, END),
])
async def test_rejects_bad_scope_before_contacting_provider(scope, kind, start, end):
    assert (await scope.fetch(kind, start, end))["error"] == "REPORT_SCOPE_MISMATCH"
    scope.make.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["changed_grant", "other_org", "disabled", "wrong_market", "seller", "rejected"])
async def test_old_grant_data_cannot_leak_or_trigger_new_requests(scope, case):
    await scope.fetch()
    scope.clock[0] += journal.FIRST_POLL
    scope.provider.poll.return_value = ROWS
    assert (await scope.fetch())["rows"] == ROWS
    if case == "other_org":
        result = await journal.vendor_insights(scope.db, scope.account, SimpleNamespace(id=uuid4()), "traffic", START, END)
        assert not result["rows"] and result["status"] == "error"
        return
    changes = {
        "changed_grant": dict(sp_api_refresh_token_encrypted="new"),
        "disabled": dict(is_active=False),
        "wrong_market": dict(marketplace_id="other"),
        "seller": dict(account_type=AccountType.SELLER),
        "rejected": dict(sync_error_code=journal.VENDOR_MARKETPLACE_MISMATCH),
    }
    async with scope.factory() as concurrent:
        await concurrent.execute(update(AmazonAccount).where(AmazonAccount.id == scope.account.id).values(**changes[case]))
        await concurrent.commit()
    assert (await scope.fetch(request=False))["rows"] == []
    assert (await scope.fetch())["status"] == "error"
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 0
    assert scope.provider.submit.call_count == 1 and scope.provider.poll.call_count == 1
    await scope.db.refresh(scope.account)
    if case == "changed_grant":
        assert (await scope.fetch(request=False))["status"] == "none"
        assert (await scope.fetch())["status"] == "pending"
        assert scope.provider.submit.call_count == 2


@pytest.mark.asyncio
async def test_terminal_failure_redaction_cooldown_and_scope_isolation(scope):
    await scope.fetch()
    scope.clock[0] += journal.FIRST_POLL
    scope.provider.poll.side_effect = AmazonAPIError("sensitive provider message", error_code="REPORT_SCOPE_MISMATCH")
    failed = await scope.fetch()
    assert failed["status"] == "error" and failed["error"] == "REPORT_SCOPE_MISMATCH"
    assert failed["rows"] == [] and "sensitive" not in str(failed)
    assert await scope.fetch() == failed
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 0
    assert (await scope.fetch("margin", request=False))["status"] == "none"
    assert (await scope.fetch("traffic", END, END, request=False))["status"] == "none"
    scope.clock[0] += journal.ERROR_COOLDOWN
    assert (await scope.fetch())["status"] == "pending"
    assert scope.provider.submit.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["timeout", "throttle", "bad_document", "metadata", "auth", "expired", "empty"])
async def test_poll_timeout_throttling_expiry_and_terminal_errors(scope, case):
    await scope.fetch()
    scope.clock[0] += journal.FIRST_POLL
    poll = scope.provider.poll
    if case == "timeout":
        poll.side_effect = TimeoutError()
    elif case == "throttle":
        poll.side_effect = AmazonAPIError("quota", error_code="THROTTLED")
    elif case == "bad_document":
        poll.return_value = [{"sales": float("inf")}]
    elif case == "metadata":
        poll.return_value = [{"reportId": "provider-id"}]
    elif case == "auth":
        poll.side_effect = AmazonAPIError("login failed", error_code="401")
    elif case == "expired":
        scope.clock[0] += journal.MAX_AGE
    else:
        poll.return_value = []
    result = await scope.fetch()
    assert not result["rows"]
    if case in {"timeout", "throttle"}:
        assert result["status"] == "pending" and result["error"] is None
        poll.side_effect = None
        poll.return_value = ROWS
        assert (await scope.fetch())["status"] == "pending"
        scope.clock[0] += journal.POLL_INTERVAL
        assert (await scope.fetch())["rows"] == ROWS
        assert poll.call_args_list[0] == poll.call_args_list[1]
    elif case == "empty":
        assert result["status"] == "ready" and result["error"] is None
    else:
        assert result["status"] == "error"
        assert result["error"] == {"expired": "REPORT_EXPIRED", "auth": "AUTH_FAILED",
                                    "metadata": "REPORT_DOCUMENT_INVALID",
                                    "bad_document": "REPORT_DOCUMENT_INVALID"}[case]
        if case == "expired":
            poll.assert_not_called()
    scope.provider.submit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["create", "poll"])
@pytest.mark.parametrize("race", ["concurrent", "reconnect", "replacement_lease"])
async def test_reservation_survives_workers_and_blocks_stale_publication(scope, monkeypatch, race, stage):
    if stage == "poll":
        await scope.fetch()
        scope.clock[0] += journal.FIRST_POLL
        scope.provider.poll.return_value = ROWS
    exchange = journal._exchange

    async def overlapping_request(*args):
        result = await exchange(*args)
        async with scope.factory() as worker:
            account = await worker.get(AmazonAccount, scope.account.id)
            if race == "concurrent":
                concurrent = await journal.vendor_insights(worker, account, scope.org, "traffic", START, END, request=True)
                assert concurrent["status"] == "pending" and concurrent["rows"] == []
                assert await journal.resume_vendor_insights(worker, account, scope.org) == 0
            elif race == "reconnect":
                account.sp_api_refresh_token_encrypted = "replacement"
                await worker.commit()
            else:
                await worker.execute(update(Receipt).where(Receipt.account_id == account.id)
                                     .values(poll_after=scope.clock[0] + 2 * journal.LEASE))
                await worker.commit()
        return result

    monkeypatch.setattr(journal, "_exchange", overlapping_request)
    response = await scope.fetch()
    scope.provider.submit.assert_called_once()
    assert scope.provider.poll.call_count == int(stage == "poll")
    if race == "concurrent":
        assert response["status"] == ("pending" if stage == "create" else "ready")
        return
    assert response["status"] == ("error" if race == "reconnect" else "pending")
    assert response["rows"] == []
    receipt = await scope.db.scalar(select(Receipt).where(Receipt.account_id == scope.account.id))
    assert receipt.status == "pending" and not receipt.rows
    if stage == "create":
        assert receipt.report_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing_id", "client_market", "private_error", "duplicate_id", "timeout"])
async def test_no_blind_submission_retries_and_no_provider_body_leak(scope, case, caplog):
    expected = "REPORT_CREATE_FAILED"
    if case == "missing_id":
        scope.provider.submit.side_effect = lambda *_: " "
    elif case == "client_market":
        scope.client.marketplace.marketplace_id = "other"
        expected = journal.VENDOR_MARKETPLACE_MISMATCH
    elif case == "private_error":
        scope.provider.submit.side_effect = AmazonAPIError("private-message", error_code="private-code")
    elif case == "duplicate_id":
        scope.provider.submit.side_effect = lambda *_: "duplicate"
        await scope.fetch("forecast", None, None)
        expected = "REPORT_SCOPE_MISMATCH"
    else:
        scope.provider.submit.side_effect = TimeoutError()
        expected = "REPORT_TIMEOUT"
    failure = await scope.fetch()
    assert failure["status"] == "error" and failure["error"] == expected
    assert "private" not in str(failure) and "private" not in caplog.text
    calls = scope.provider.submit.call_count
    assert await scope.fetch() == failure
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 0
    assert scope.provider.submit.call_count == calls
    scope.provider.poll.assert_not_called()


@pytest.mark.asyncio
async def test_unconfirmed_creation_is_never_reposted_by_worker(scope, monkeypatch):
    async def interrupted(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(journal, "_exchange", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await scope.fetch()
    scope.clock[0] += journal.LEASE
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 0
    error = await scope.fetch(request=False)
    assert error["status"] == "error" and error["error"] == "REPORT_CREATE_FAILED"
    assert await scope.fetch() == error
    scope.provider.submit.assert_not_called()


@pytest.mark.asyncio
async def test_bounded_recovery_preserves_oldest_first_order(scope):
    for days in range(5):
        day = START + timedelta(days=days)
        await scope.fetch("traffic", day, day)
        scope.clock[0] += timedelta(seconds=1)
    scope.clock[0] += journal.FIRST_POLL
    scope.provider.poll.return_value = ROWS
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 3 * len(ROWS)
    assert scope.provider.poll.call_count == 3
    assert [call.args[2] for call in scope.provider.poll.call_args_list] == [
        START + timedelta(days=i) for i in range(3)
    ]
    assert await journal.resume_vendor_insights(scope.db, scope.account, scope.org) == 2 * len(ROWS)
    assert scope.provider.submit.call_count == 5


@pytest.mark.asyncio
async def test_two_simultaneous_forecast_requests_submit_only_once(scope):
    async def fetch_forecast():
        async with scope.factory() as db:
            account = await db.get(AmazonAccount, scope.account.id)
            return await journal.vendor_insights(db, account, scope.org, "forecast", None, None, request=True)

    results = await asyncio.gather(fetch_forecast(), fetch_forecast())
    assert all(result["status"] == "pending" for result in results)
    scope.provider.submit.assert_called_once()
    scope.provider.poll.assert_not_called()


@pytest.mark.asyncio
async def test_late_poll_thread_cannot_publish_after_timeout(scope, monkeypatch):
    import time

    await scope.fetch()
    scope.clock[0] += journal.FIRST_POLL
    monkeypatch.setattr(journal, "POLL_TIMEOUT", 0.01)

    def delayed(*args):
        time.sleep(0.06)
        return ROWS

    scope.provider.poll.side_effect = delayed
    assert (await scope.fetch())["status"] == "pending"
    await asyncio.sleep(0.08)
    assert (await scope.fetch(request=False))["rows"] == []
    scope.provider.submit.assert_called_once()


@pytest.mark.asyncio
async def test_vendor_document_bridge_normalizes_before_caching(scope, monkeypatch):
    from importlib import import_module

    provider = import_module("app.services.vendor_insight_documents")
    monkeypatch.setattr(app.services, "vendor_insight_documents", provider)
    client = scope.client
    client._create_inventory_request.return_value = {"reportId": "provider-id"}
    client._parse_report_date.side_effect = date.fromisoformat
    report = {
        "reportType": "GET_VENDOR_TRAFFIC_REPORT", "marketplaceIds": [scope.account.marketplace_id],
        "dataStartTime": str(START), "dataEndTime": str(START), "reportOptions": {"reportPeriod": "DAY"},
    }
    client._get_report_status.return_value = {
        **report, "reportId": "provider-id", "processingStatus": "DONE", "reportDocumentId": "provider-doc",
    }
    row = {"startDate": str(START), "endDate": str(START), "glanceViews": 12}
    client._report_json_payload.return_value = {
        "reportSpecification": report, "trafficAggregate": [row],
        "trafficByAsin": [{**row, "asin": "B000TEST01", "reportId": "private-field"}],
    }
    assert (await scope.fetch("traffic", START, START))["status"] == "pending"
    scope.clock[0] += journal.FIRST_POLL
    result = await scope.fetch("traffic", START, START)
    assert result["status"] == "ready" and len(result["rows"]) == 2
    assert result["rows"][1]["glance_views"] == 12
    assert "private-field" not in str(result) and "provider-id" not in str(result)


@pytest.mark.asyncio
async def test_get_finds_recent_distinct_vendor_windows_even_without_an_exact_match(scope):
    from app.api.v1.vendor_insights import get_report

    today = datetime.now(timezone(timedelta(hours=-8))).date()
    day = today - timedelta(days=4)
    other = AmazonAccount(
        organization_id=scope.org.id, account_type=AccountType.VENDOR, account_name="other",
        marketplace_id=scope.account.marketplace_id, marketplace_country="IT",
        sp_api_refresh_token_encrypted="configured",
    )
    scope.db.add(other)
    await scope.db.flush()

    def add(kind, start, end, status="ready", **overrides):
        scope.clock[0] += timedelta(seconds=1)
        values = dict(
            account_id=scope.account.id, marketplace_id=scope.account.marketplace_id,
            grant_fingerprint=journal.token_fingerprint("configured"), kind=kind,
            start_date=start, end_date=end, status=status, requested_at=scope.clock[0],
            updated_at=scope.clock[0], report_id=str(uuid4()), rows=[{"hidden": True}],
        )
        scope.db.add(Receipt(**{**values, **overrides}))

    # Newer requests can be for older periods. A retry replaces its prior status.
    for ago in range(5, 16):
        d = today - timedelta(days=ago)
        add("traffic", d, d)
    add("margin", day, day)
    add("traffic", day, day, "pending")
    add("margin", day, day, "error")
    add("traffic", day, day + timedelta(days=1))
    add("forecast", None, None)
    add("margin", day, today)
    add("margin", today - timedelta(days=1461), today - timedelta(days=1460))
    add("traffic", day, day, account_id=other.id)
    add("traffic", day, day, marketplace_id="OTHER")
    add("traffic", day, day, grant_fingerprint="old")
    await scope.db.commit()

    report = await get_report(scope.account.id, "traffic", scope.org, None, scope.db, day, today - timedelta(days=1))
    assert report["status"] == "none" and report["rows"] == []
    assert report.get("recent") == [
        dict(kind="traffic", start_date=str(day), end_date=str(day + timedelta(days=1)), status="ready"),
        dict(kind="margin", start_date=str(day), end_date=str(day), status="error"),
        dict(kind="traffic", start_date=str(day), end_date=str(day), status="pending"),
        *[dict(kind="traffic", start_date=str(d), end_date=str(d), status="ready")
          for d in (today - timedelta(days=i) for i in range(15, 6, -1))],
    ]
    scope.make.assert_not_called()


@pytest.mark.asyncio
async def test_get_hides_recent_windows_if_vendor_reconnects_during_read(scope, monkeypatch):
    from app.api.v1.vendor_insights import get_report

    day = datetime.now(timezone.utc).date() - timedelta(days=10)
    await scope.fetch("margin", day, day)
    latest = journal._latest

    async def reconnect(*args):
        result = await latest(*args)
        async with scope.factory() as other:
            await other.execute(update(AmazonAccount).where(AmazonAccount.id == scope.account.id)
                                .values(sp_api_refresh_token_encrypted="new"))
            await other.commit()
        return result

    monkeypatch.setattr(journal, "_latest", reconnect)
    report = await get_report(scope.account.id, "traffic", scope.org, None, scope.db, day, day)
    assert report["status"] == "error" and report["rows"] == [] and report["recent"] == []


@pytest.mark.asyncio
async def test_scheduler_and_get_join_only_exact_ordered_units_without_modifying_receipt(scope):
    from app.api.v1.vendor_insights import get_report
    from app.models.sales_data import SalesData
    from app.services.vendor_insight_runner import due_accounts, _resume

    now = datetime.now(timezone.utc)
    scope.clock[0] = now - timedelta(minutes=1)
    day = now.date() - timedelta(days=10)
    await scope.fetch("traffic", day, day)
    scope.clock[0] = now
    assert scope.account.id in await due_accounts(scope.db)
    row = {"start_date": str(day), "end_date": str(day), "glance_views": 20}
    scope.provider.poll.return_value = [{**row, "asin": None}, {**row, "asin": "B000TEST01"}]
    assert await _resume(scope.db, scope.account) == 2
    assert scope.account.id not in await due_accounts(scope.db)
    scope.db.add(SalesData(account_id=scope.account.id, date=day, asin="B000TEST01", units_ordered=4,
                           ordered_product_sales=32, shipped_units=9))
    await scope.db.commit()
    report = await get_report(scope.account.id, "traffic", scope.org, None, scope.db, day, day)
    assert report["rows"][0]["conversion_pct"] is None
    assert report["rows"][1]["ordered_units"] == 4 and report["rows"][1]["conversion_pct"] == 20
    receipt = await scope.db.scalar(select(Receipt).where(Receipt.account_id == scope.account.id))
    assert "conversion_pct" not in receipt.rows[1]
    scope.provider.submit.assert_called_once()
    scope.provider.poll.assert_called_once()
