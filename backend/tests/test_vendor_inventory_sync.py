from datetime import date, datetime, timedelta, timezone
import os
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount, SyncStatus
from app.models.inventory import InventoryData
from app.models.user import Organization
from app.models.vendor_inventory_report import VendorInventoryReportRequest as Receipt
from app.services import data_extraction as DATA_EXTRACTION_MODULE
from app.services import vendor_inventory_receipts as journal
from app.services.extraction_runner import list_pending_vendor_inventory_account_ids


class FakeDb:
    async def flush(self):
        pass


@pytest.mark.parametrize(
    "today, expected_start, expected_end",
    [
        # Saturday: last COMPLETE week ends the previous Saturday.
        (date(2026, 8, 1), date(2026, 7, 19), date(2026, 7, 25)),
        # Sunday through Friday: week ending the most recent Saturday.
        (date(2026, 8, 2), date(2026, 7, 26), date(2026, 8, 1)),
        (date(2026, 8, 3), date(2026, 7, 26), date(2026, 8, 1)),
        (date(2026, 8, 7), date(2026, 7, 26), date(2026, 8, 1)),
    ],
)
def test_vendor_inventory_week_is_sunday_to_saturday(today, expected_start, expected_end):
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(today)
    assert (start, end) == (expected_start, expected_end)
    assert start.weekday() == 6  # Sunday
    assert end.weekday() == 5  # Saturday
    assert (end - start).days == 6
    assert end < today


def test_inventory_create_applies_network_timeout_without_reposting_on_ambiguous_failure():
    from app.core.amazon.sp_api_client import SPAPIClient

    client = object.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="market")
    api = Mock()
    client._reports_api = lambda: api
    api.create_report.side_effect = TimeoutError()
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    with pytest.raises(TimeoutError):
        client.request_vendor_inventory_report(start, end, "SOURCING")
    assert api.timeout == (5, 10)
    api.create_report.assert_called_once_with(
        reportType="GET_VENDOR_INVENTORY_REPORT", marketplaceIds=["market"],
        dataStartTime=str(start), dataEndTime=str(end),
        reportOptions={"reportPeriod": "WEEK", "sellingProgram": "RETAIL", "distributorView": "SOURCING"},
    )


def _document(start, end):
    dates = {"startDate": str(start), "endDate": str(end)}
    return {
        "inventoryAggregate": [dict(dates, sellableOnHandInventoryUnits=120, unsellableOnHandInventoryUnits=5,
                                    openPurchaseOrderUnits=47)],
        "inventoryByAsin": [
            dict(dates, asin="B001VEND", sellableOnHandInventoryUnits=120, unsellableOnHandInventoryUnits=5,
                 openPurchaseOrderUnits=40),
            dict(dates, asin="B002VEND", sellableOnHandInventoryUnits=None, openPurchaseOrderUnits=7),
            dict(dates, asin="B003VEND", sellableOnHandInventoryUnits=0, unsellableOnHandInventoryUnits=0,
                 openPurchaseOrderUnits=0),
        ],
    }


def test_vendor_inventory_maps_observed_zeros_and_unreported_quantities():
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    first, second, third = journal.inventory_records(_document(start, end), uuid4(), end)
    assert first["asin"] == "B001VEND"
    assert first["snapshot_date"] == end
    assert first["afn_fulfillable_quantity"] == 120
    assert first["afn_reserved_quantity"] == 5
    assert first["afn_inbound_working_quantity"] == 40
    assert first["afn_total_quantity"] == 125
    assert first["mfn_fulfillable_quantity"] is first["afn_inbound_shipped_quantity"] is None
    assert second["afn_fulfillable_quantity"] is second["afn_reserved_quantity"] is second["afn_total_quantity"] is None
    assert second["afn_inbound_working_quantity"] == 7
    assert third["afn_fulfillable_quantity"] == third["afn_total_quantity"] == 0


@pytest.mark.parametrize("invalid", [
    "wrong_week", "bad_total", "empty", "unreported", "invalid_quantity", "duplicate", "blank", "whitespace",
])
def test_bad_vendor_document_cannot_store_a_partial_snapshot(invalid):
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    doc = _document(start, end)
    rows = doc["inventoryByAsin"]
    if invalid == "wrong_week":
        rows[0]["startDate"] = "1900-01-01"
    elif invalid == "bad_total":
        rows[0]["sellableOnHandInventoryUnits"] = 4
    elif invalid == "empty":
        rows.clear()
    elif invalid == "unreported":
        doc["inventoryAggregate"] = [dict(startDate=str(start), endDate=str(end), sellableOnHandInventoryUnits=0)]
        rows[:] = [dict(startDate=str(start), endDate=str(end), asin="B0NULL", sellableOnHandInventoryUnits=None)]
    elif invalid == "invalid_quantity":
        rows[1]["openPurchaseOrderUnits"] = "unavailable"
    else:
        rows[1]["asin"] = {"blank": "", "whitespace": "ASIN ", "duplicate": rows[0]["asin"]}[invalid]
    with pytest.raises(AmazonAPIError) as error:
        journal.inventory_records(doc, uuid4(), end)
    assert error.value.error_code == "REPORT_DOCUMENT_INVALID"


@pytest_asyncio.fixture
async def scope():
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires PostgreSQL")
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid4().hex
    try:
        async with factory() as db:
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR, account_name=tag,
                                    marketplace_id="market", marketplace_country="IT",
                                    sp_api_refresh_token_encrypted="configured")
            db.add(account)
            await db.commit()
            client = Mock()
            client.marketplace.marketplace_id = account.marketplace_id
            client.request_vendor_inventory_report.side_effect = lambda start, end, view: view + "-id"
            client.check_vendor_inventory_report.return_value = None
            service = DATA_EXTRACTION_MODULE.DataExtractionService(db)
            service._create_sp_api_client = lambda *_: client
            yield db, account, factory, client, service
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(Organization).where(Organization.slug == tag))
            await cleanup.commit()
        await engine.dispose()


async def _submit_pending(service, account):
    with pytest.raises(AmazonAPIError) as error:
        await service.sync_vendor_inventory(account)
    assert error.value.error_code == journal.PENDING


async def _due(db, account):
    await db.execute(update(Receipt).where(Receipt.account_id == account.id, Receipt.status == "pending")
                     .values(poll_after=datetime.now(timezone.utc) - timedelta(minutes=1)))
    await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["MANUFACTURING", "SOURCING"])
async def test_late_week_reuses_accepted_id_after_restart_and_keeps_other_warnings(scope, view):
    db, account, factory, client, service = scope
    account.sync_status = SyncStatus.SUCCESS
    account.last_sync_started_at = datetime.now(timezone.utc)
    if view == "SOURCING":
        client.check_vendor_inventory_report.side_effect = AmazonAPIError(
            "distributorView parameter contains an invalid value. Valid values are SOURCING", error_code="REPORT_FATAL")
    await _submit_pending(service, account)
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    client.check_vendor_inventory_report.side_effect = None
    if view == "MANUFACTURING":
        # Neither the scheduler nor another regular sync can poll the leased ID immediately.
        assert account.id not in await list_pending_vendor_inventory_account_ids(db)
        await _submit_pending(service, account)
        assert client.check_vendor_inventory_report.call_count == 1
    assert [call.args for call in client.request_vendor_inventory_report.call_args_list] == [
        (start, end, name) for name in (["MANUFACTURING", "SOURCING"] if view == "SOURCING" else ["MANUFACTURING"])
    ]
    account.last_sync_succeeded_at = account.last_sync_at = datetime.now(timezone.utc)
    account.sync_error_kind, account.sync_error_code = "warning", "VENDOR_REPORT_PENDING"
    account.sync_error_message = (
        f"Sales pending | Inventory sync warning for {account.account_name}: {journal.VENDOR_INVENTORY_PENDING_MESSAGE}"
        " | Independent warning"
    )
    await _due(db, account)
    async with factory() as worker:
        assert account.id in await list_pending_vendor_inventory_account_ids(worker)
        current = await worker.get(AmazonAccount, account.id)
        restarted = DATA_EXTRACTION_MODULE.DataExtractionService(worker)
        restarted._create_sp_api_client = lambda *_: client
        client.check_vendor_inventory_report.return_value = _document(start, end), datetime.now(timezone.utc)
        recovery = journal.VendorInventoryReceipts(restarted)
        assert await recovery.resume(current) == 3
        assert await recovery.resume(current) == 0
        client.check_vendor_inventory_report.assert_called_with(view + "-id", start, end, view)
        assert current.sync_error_message == "Sales pending | Independent warning"
        assert current.sync_error_code == "VENDOR_REPORT_PENDING"
        assert current.id not in await list_pending_vendor_inventory_account_ids(worker)
        values = (await worker.execute(select(InventoryData.asin, InventoryData.afn_fulfillable_quantity)
                  .where(InventoryData.account_id == current.id, InventoryData.snapshot_date == end))).all()
        assert dict(values) == {"B001VEND": 120, "B002VEND": None, "B003VEND": 0}
        assert await restarted.sync_vendor_inventory(current) == 0
        assert client.check_vendor_inventory_report.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "expired", "grant_changed", "newer_request", "stale_time", "mismatched_market", "wrong_week", "auth_failed",
    "throttled", "timeout", "wrong_total", "newer_snapshot",
])
async def test_late_inventory_cannot_overwrite_existing_stock(scope, case):
    db, account, factory, client, service = scope
    await _submit_pending(service, account)
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    receipt = await db.scalar(select(Receipt).where(Receipt.account_id == account.id))
    now = datetime.now(timezone.utc)
    document = _document(start, end)
    created = now
    db.add(InventoryData(account_id=account.id, snapshot_date=end, asin="B001VEND", afn_fulfillable_quantity=99,
                         created_at=now + timedelta(seconds=5) if case == "newer_snapshot" else now - timedelta(days=1)))
    if case == "expired":
        receipt.requested_at = now - timedelta(hours=25)
    elif case == "grant_changed":
        account.sp_api_refresh_token_encrypted = "replacement"
    elif case == "newer_request":
        db.add(Receipt(account_id=account.id, marketplace_id=account.marketplace_id, report_id="new",
                       distributor_view="SOURCING", week_end=end, requested_at=now, status="completed",
                       grant_fingerprint=receipt.grant_fingerprint, provider_created_at=now))
    elif case == "stale_time":
        created = now - timedelta(hours=2)
    elif case == "mismatched_market":
        client.marketplace.marketplace_id = "other"
    elif case == "wrong_week":
        document["inventoryByAsin"][1]["endDate"] = "1900-01-01"
    elif case == "wrong_total":
        document["inventoryAggregate"][0]["sellableOnHandInventoryUnits"] = 119
    elif case == "timeout":
        client.check_vendor_inventory_report.side_effect = TimeoutError()
    elif case in ("auth_failed", "throttled"):
        client.check_vendor_inventory_report.side_effect = AmazonAPIError("Failed", error_code=case.upper())
    await _due(db, account)
    client.check_vendor_inventory_report.return_value = document, created
    assert await journal.VendorInventoryReceipts(service).resume(account) == 0
    await db.refresh(receipt)
    assert receipt.status == ("pending" if case in {"throttled", "timeout"} else "failed")
    assert await db.scalar(select(InventoryData.afn_fulfillable_quantity).where(
        InventoryData.account_id == account.id, InventoryData.asin == "B001VEND")) == 99
    assert client.request_vendor_inventory_report.call_count == 1
    if case in {"grant_changed", "mismatched_market", "expired"}:
        assert client.check_vendor_inventory_report.call_count == 1


@pytest.mark.asyncio
async def test_failure_after_first_write_cannot_commit_a_partial_snapshot(scope, monkeypatch):
    db, account, _, client, service = scope
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    client.check_vendor_inventory_report.return_value = _document(start, end), datetime.now(timezone.utc)
    insert = service._upsert_inventory_record

    async def broken_insert(values):
        if values["asin"] == "B002VEND":
            raise RuntimeError("interrupted import")
        await insert(values)

    monkeypatch.setattr(service, "_upsert_inventory_record", broken_insert)
    with pytest.raises(RuntimeError, match="interrupted import"):
        await service.sync_vendor_inventory(account)
    await db.commit()  # The routine sync can still commit unrelated steps.
    assert not await db.scalar(select(InventoryData.id).where(InventoryData.account_id == account.id))
    assert await db.scalar(select(Receipt.status).where(Receipt.account_id == account.id)) == "pending"


@pytest.mark.asyncio
async def test_ready_week_imports_immediately_and_respects_the_current_grant(scope):
    db, account, _, client, service = scope
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    client.check_vendor_inventory_report.return_value = _document(start, end), datetime.now(timezone.utc)
    assert await service.sync_vendor_inventory(account) == 3
    receipt = await db.scalar(select(Receipt).where(Receipt.account_id == account.id))
    assert receipt.status == "completed" and receipt.poll_after is None
    client.request_vendor_inventory_report.assert_called_once_with(start, end, "MANUFACTURING")
    client.check_vendor_inventory_report.assert_called_once_with("MANUFACTURING-id", start, end, "MANUFACTURING")


@pytest.mark.asyncio
async def test_create_id_is_retained_even_when_submission_exceeds_the_poll_budget(scope, monkeypatch):
    import time

    db, account, _, client, service = scope
    monkeypatch.setattr(journal, "CALL_TIMEOUT", 0.01)

    def submit(*args):
        time.sleep(0.05)
        return "late-create"

    client.request_vendor_inventory_report.side_effect = submit
    await _submit_pending(service, account)
    receipt = await db.scalar(select(Receipt).where(Receipt.account_id == account.id))
    assert receipt.report_id == "late-create" and receipt.status == "pending"
    client.request_vendor_inventory_report.assert_called_once()


@pytest.mark.asyncio
async def test_grant_replaced_during_download_cannot_publish(scope, monkeypatch):
    db, account, factory, client, service = scope
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(date.today())
    client.check_vendor_inventory_report.return_value = _document(start, end), datetime.now(timezone.utc)
    publish = journal.VendorInventoryReceipts._publish

    async def replace_grant_before_import(self, *args):
        async with factory() as concurrent:
            await concurrent.execute(update(AmazonAccount).where(AmazonAccount.id == account.id)
                                     .values(sp_api_refresh_token_encrypted="changed"))
            await concurrent.commit()
        return await publish(self, *args)

    monkeypatch.setattr(journal.VendorInventoryReceipts, "_publish", replace_grant_before_import)
    with pytest.raises(AmazonAPIError) as rejected:
        await service.sync_vendor_inventory(account)
    assert rejected.value.error_code == "VENDOR_MARKETPLACE_MISMATCH"
    assert not await db.scalar(select(InventoryData.id).where(InventoryData.account_id == account.id))


@pytest.mark.asyncio
async def test_late_auth_failure_promotes_the_actual_error_instead_of_waiting(scope):
    db, account, _, client, service = scope
    account.last_sync_started_at = datetime.now(timezone.utc)
    await _submit_pending(service, account)
    account.sync_status = SyncStatus.SUCCESS
    account.last_sync_succeeded_at = account.last_sync_at = datetime.now(timezone.utc)
    account.sync_error_kind, account.sync_error_code = "warning", journal.PENDING
    account.sync_error_message = (
        f"Inventory sync warning for {account.account_name}: {journal.VENDOR_INVENTORY_PENDING_MESSAGE}"
        " | Independent warning"
    )
    await _due(db, account)
    client.check_vendor_inventory_report.side_effect = AmazonAPIError("Failed", error_code="AUTH_FAILED")
    assert not await journal.VendorInventoryReceipts(service).resume(account)
    assert account.sync_error_code == "AUTH_FAILED"
    assert account.sync_error_message.endswith(" | Independent warning")
    assert journal.VENDOR_INVENTORY_PENDING_MESSAGE not in account.sync_error_message


@pytest.mark.asyncio
async def test_unpublished_week_keeps_existing_stock_and_reports_the_delay(scope):
    db, account, _, client, service = scope
    client.check_vendor_inventory_report.side_effect = AmazonAPIError(
        "The report data for the requested date range is not yet available.", error_code="REPORT_FATAL")
    await _submit_pending(service, account)
    assert client.request_vendor_inventory_report.call_count == 1
    assert account.id not in await list_pending_vendor_inventory_account_ids(db)
    assert not await db.scalar(select(InventoryData.id).where(InventoryData.account_id == account.id))

@pytest.mark.asyncio
@pytest.mark.parametrize("summaries", ["unregistered", "empty"])
async def test_non_fba_seller_uses_verified_merchant_stock(monkeypatch, summaries):
    service = DATA_EXTRACTION_MODULE.DataExtractionService(FakeDb())
    account = SimpleNamespace(id=uuid4(), account_name="Seller IT", marketplace_country="IT", marketplace_id="IT-MP")
    rejected = DATA_EXTRACTION_MODULE.AmazonAPIError("Merchant: A123 is not registered in marketplace: IT-MP")
    rejected.error_code = "400"

    def unregistered():
        raise rejected

    client = SimpleNamespace(
        fetch_inventory_report=lambda: [],
        get_inventory_summaries=unregistered if summaries == "unregistered" else lambda: [],
        fetch_merchant_listings=lambda: [
            {"asin": "SELLER", "sku": "A", "quantity": "11", "fulfillment_channel": "DEFAULT"},
            {"asin": "SELLER", "sku": "B", "quantity": "3", "fulfillment_channel": "DEFAULT"},
            {"asin": "ZERO", "sku": "C", "quantity": "0", "fulfillment_channel": "DEFAULT"},
            {"asin": "UNKNOWN", "quantity": "", "fulfillment_channel": "DEFAULT"},
            {"asin": "AMAZON", "quantity": "30", "fulfillment_channel": "AMAZON_EU"},
        ],
    )
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *args: client)
    saved = {}

    async def upsert(values):
        saved[values["asin"]] = (values["mfn_fulfillable_quantity"], values["afn_fulfillable_quantity"])

    monkeypatch.setattr(service, "_upsert_inventory_record", upsert)
    assert await service.sync_inventory(account) == 2
    assert saved == {"SELLER": (14, 0), "ZERO": (0, 0)}


def test_unregistered_fba_warning_survives_without_explicit_merchant_quantities():
    service = DATA_EXTRACTION_MODULE.DataExtractionService(FakeDb())
    rejected = DATA_EXTRACTION_MODULE.AmazonAPIError("Merchant is not registered in marketplace: IT-MP")
    rejected.error_code = "400"

    def unregistered():
        raise rejected

    client = SimpleNamespace(
        get_inventory_summaries=unregistered,
        fetch_merchant_listings=lambda: [
            {"asin": "UNKNOWN", "quantity": "", "fulfillment_channel": "DEFAULT"},
            {"asin": "FBA", "quantity": "9", "fulfillment_channel": "AMAZON_EU"},
        ],
    )
    with pytest.raises(DATA_EXTRACTION_MODULE.AmazonAPIError) as failure:
        service._inventory_summary_fallback(client, SimpleNamespace(marketplace_id="IT-MP"))
    assert failure.value is rejected


async def _unpublished(scope, monkeypatch, *, view="SOURCING", legacy=False):
    db, account, _, client, service = scope
    now = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    clock = [now]
    monkeypatch.setattr(journal, "_now", lambda: clock[0])
    _, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(now.date())
    recovery = journal.VendorInventoryReceipts(service)
    account.last_sync_started_at = now - timedelta(minutes=1)
    original = await recovery.request(account, client, end, view)
    client.check_vendor_inventory_report.side_effect = AmazonAPIError(
        "Report data for the requested date range is not yet available", error_code="REPORT_FATAL",
    )
    assert await recovery.resume(account, receipt_id=original.id) == 0
    assert original.status == "failed" and original.last_error_code == journal.PENDING
    assert original.poll_after == now + journal.PUBLICATION_RETRY
    if legacy:
        original.poll_after = None
    account.sync_status = SyncStatus.SUCCESS
    account.last_sync_succeeded_at = account.last_sync_at = now + timedelta(minutes=1)
    account.sync_error_kind, account.sync_error_code = "warning", journal.PENDING
    account.sync_error_message = (
        f"Inventory sync warning for {account.account_name}: {journal.VENDOR_INVENTORY_PENDING_MESSAGE}"
    )
    await db.commit()
    client.check_vendor_inventory_report.side_effect = None
    client.request_vendor_inventory_report.side_effect = None
    client.request_vendor_inventory_report.return_value = "fresh-id"
    client.reset_mock()
    return recovery, original, clock


@pytest.mark.asyncio
@pytest.mark.parametrize("view,legacy", [("SOURCING", True), ("MANUFACTURING", False)])
async def test_unpublished_reissues_after_six_hours_then_verifies_new_id(scope, monkeypatch, view, legacy):
    db, account, _, client, _ = scope
    recovery, original, clock = await _unpublished(scope, monkeypatch, view=view, legacy=legacy)
    clock[0] += journal.PUBLICATION_RETRY - timedelta(seconds=1)
    assert account.id not in await list_pending_vendor_inventory_account_ids(db)
    assert await recovery.request(account, client, original.week_end) == original
    assert await recovery.resume(account) == 0
    client.request_vendor_inventory_report.assert_not_called()
    clock[0] += timedelta(seconds=1)
    assert account.id in await list_pending_vendor_inventory_account_ids(db)
    assert await recovery.resume(account) == 0
    start, end = DATA_EXTRACTION_MODULE.vendor_inventory_week(clock[0].date())
    client.request_vendor_inventory_report.assert_called_once_with(start, end, view)
    client.check_vendor_inventory_report.assert_not_called()
    assert account.id in await list_pending_vendor_inventory_account_ids(db)
    client.check_vendor_inventory_report.return_value = _document(start, end), clock[0]
    assert await recovery.resume(account) == 3
    client.check_vendor_inventory_report.assert_called_once_with("fresh-id", start, end, view)
    assert account.sync_error_code is None and account.sync_error_message is None
    clock[0] += journal.PUBLICATION_RETRY
    assert account.id not in await list_pending_vendor_inventory_account_ids(db)
    assert await recovery.resume(account) == 0
    client.request_vendor_inventory_report.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "replaced_grant", "sync_running", "newer_receipt", "other_market", "wrong_view", "older_week",
    "failed_sync", "auth_warning", "inactive", "cleared_warning", "old_sync", "terminal_error",
])
async def test_unpublished_retry_requires_latest_authorized_scope(scope, monkeypatch, case):
    db, account, _, client, _ = scope
    recovery, original, clock = await _unpublished(scope, monkeypatch)
    clock[0] += journal.PUBLICATION_RETRY
    if case == "replaced_grant":
        account.sp_api_refresh_token_encrypted = "different"
    elif case == "sync_running":
        account.sync_status = SyncStatus.SYNCING
    elif case == "newer_receipt":
        db.add(Receipt(account_id=account.id, marketplace_id=account.marketplace_id, report_id="newer-failure",
                       distributor_view="SOURCING", week_end=original.week_end, requested_at=clock[0],
                       status="failed", last_error_code="AUTH_FAILED", grant_fingerprint=original.grant_fingerprint))
    elif case == "other_market":
        original.marketplace_id = "other"
    elif case == "wrong_view":
        original.distributor_view = "UNEXPECTED"
    elif case == "older_week":
        original.week_end -= timedelta(days=7)
    elif case == "failed_sync":
        account.last_sync_failed_at = clock[0]
    elif case == "auth_warning":
        account.sync_error_code = "AUTH_FAILED"
    elif case == "inactive":
        account.is_active = False
    elif case == "cleared_warning":
        account.sync_error_message = "Independent warning"
    elif case == "old_sync":
        clock[0] += timedelta(days=1)
    elif case == "terminal_error":
        original.last_error_code = "REPORT_FATAL"
    await db.commit()
    assert account.id not in await list_pending_vendor_inventory_account_ids(db)
    assert await recovery.resume(account) == 0
    client.request_vendor_inventory_report.assert_not_called()
    client.check_vendor_inventory_report.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["timeout", "rejected", "same_id"])
async def test_unpublished_retry_does_not_loop_on_rejection_or_unknown_post_result(scope, monkeypatch, case):
    db, account, _, client, _ = scope
    recovery, original, clock = await _unpublished(scope, monkeypatch)
    clock[0] += journal.PUBLICATION_RETRY
    if case == "timeout":
        client.request_vendor_inventory_report.side_effect = TimeoutError()
    elif case == "rejected":
        client.request_vendor_inventory_report.side_effect = AmazonAPIError("Denied", error_code="403")
    else:
        client.request_vendor_inventory_report.return_value = original.report_id
    assert await recovery.resume(account) == 0
    clock[0] += timedelta(minutes=10)
    assert account.id not in await list_pending_vendor_inventory_account_ids(db)
    assert await recovery.resume(account) == 0
    client.request_vendor_inventory_report.assert_called_once()
    clock[0] += journal.PUBLICATION_RETRY
    assert (account.id in await list_pending_vendor_inventory_account_ids(db)) == (case == "timeout")
    if case != "timeout":
        assert account.sync_error_code == ("403" if case == "rejected" else "REPORT_SCOPE_MISMATCH")


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["concurrent_worker", "grant_changed", "newer_request", "warning_resolved"])
async def test_unpublished_reservation_is_durable_and_revalidated_before_post(scope, monkeypatch, race):
    db, account, factory, client, _ = scope
    recovery, original, clock = await _unpublished(scope, monkeypatch)
    clock[0] += journal.PUBLICATION_RETRY
    request = recovery.request

    async def after_reservation(*args, **kwargs):
        async with factory() as concurrent:
            assert account.id not in await list_pending_vendor_inventory_account_ids(concurrent)
            current = await concurrent.get(AmazonAccount, account.id)
            if race == "concurrent_worker":
                restarted = DATA_EXTRACTION_MODULE.DataExtractionService(concurrent)
                restarted._create_sp_api_client = lambda *_: client
                await journal.VendorInventoryReceipts(restarted).resume(current)
                client.request_vendor_inventory_report.assert_not_called()
            elif race == "grant_changed":
                current.sp_api_refresh_token_encrypted = "different"
            elif race == "warning_resolved":
                current.sync_error_kind = current.sync_error_message = current.sync_error_code = None
            else:
                concurrent.add(Receipt(
                    account_id=current.id, marketplace_id=current.marketplace_id, report_id="concurrent-id",
                    distributor_view="SOURCING", week_end=original.week_end, requested_at=clock[0],
                    status="pending", poll_after=clock[0], grant_fingerprint=original.grant_fingerprint,
                ))
            await concurrent.commit()
        return await request(*args, **kwargs)

    monkeypatch.setattr(recovery, "request", after_reservation)
    assert await recovery.resume(account) == 0
    assert client.request_vendor_inventory_report.call_count == int(race == "concurrent_worker")
    assert await db.scalar(select(Receipt.status).where(Receipt.id == original.id)) == "failed"
