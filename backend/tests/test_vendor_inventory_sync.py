from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
DATA_EXTRACTION_PATH = ROOT / "app" / "services" / "data_extraction.py"


def _ensure_package(name: str, path: Path) -> None:
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules.setdefault(name, module)


_ensure_package("app", ROOT / "app")
_ensure_package("app.models", ROOT / "app" / "models")
_ensure_package("app.services", ROOT / "app" / "services")
_ensure_package("app.core", ROOT / "app" / "core")

amazon_account_module = types.ModuleType("app.models.amazon_account")


class AccountType:
    SELLER = "seller"
    VENDOR = "vendor"


class SyncStatus:
    PENDING = "pending"
    SYNCING = "syncing"
    SUCCESS = "success"
    ERROR = "error"


amazon_account_module.AccountType = AccountType
amazon_account_module.SyncStatus = SyncStatus
amazon_account_module.AmazonAccount = type("AmazonAccount", (), {})
sys.modules.setdefault("app.models.amazon_account", amazon_account_module)


def _stub_model_module(module_name: str, *class_names: str) -> None:
    module = types.ModuleType(module_name)
    for class_name in class_names:
        setattr(module, class_name, type(class_name, (), {}))
    sys.modules.setdefault(module_name, module)


_stub_model_module(
    "app.models.advertising",
    "AdvertisingCampaign",
    "AdvertisingMetrics",
    "AdvertisingMetricsByAsin",
)
_stub_model_module("app.models.order", "Order", "OrderItem")
_stub_model_module("app.models.returns_data", "ReturnData")
_stub_model_module("app.models.sales_data", "SalesData")
_stub_model_module("app.models.inventory", "InventoryData")
_stub_model_module("app.models.product", "BSRHistory", "Product")

exceptions_module = types.ModuleType("app.core.exceptions")
class StubAmazonAPIError(Exception):
    def __init__(self, message, error_code=None):
        super().__init__(message)
        self.error_code = error_code


exceptions_module.AmazonAPIError = StubAmazonAPIError
sys.modules.setdefault("app.core.exceptions", exceptions_module)

DATA_EXTRACTION_SPEC = spec_from_file_location("vendor_inventory_under_test", DATA_EXTRACTION_PATH)
DATA_EXTRACTION_MODULE = module_from_spec(DATA_EXTRACTION_SPEC)
assert DATA_EXTRACTION_SPEC is not None and DATA_EXTRACTION_SPEC.loader is not None
DATA_EXTRACTION_SPEC.loader.exec_module(DATA_EXTRACTION_MODULE)


class FakeDb:
    def __init__(self):
        self.flushes = 0

    async def flush(self):
        self.flushes += 1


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


@pytest.mark.asyncio
async def test_sync_vendor_inventory_maps_report_rows(monkeypatch):
    db = FakeDb()
    service = DATA_EXTRACTION_MODULE.DataExtractionService(db)
    upserted = []

    async def fake_upsert(values):
        upserted.append(values.copy())

    payload = {
        "reportSpecification": {"reportType": "GET_VENDOR_INVENTORY_REPORT"},
        "inventoryByAsin": [
            {
                "asin": "B001VEND",
                "sellableOnHandInventoryUnits": 120,
                "unsellableOnHandInventoryUnits": 5,
                "openPurchaseOrderUnits": 40,
            },
            {
                "asin": "B002VEND",
                "sellableOnHandInventoryUnits": None,
                "openPurchaseOrderUnits": 7,
            },
            {"asin": "B003VEND", "sellableOnHandInventoryUnits": 0, "unsellableOnHandInventoryUnits": 0,
             "openPurchaseOrderUnits": 0},
            {"asin": ""},
        ],
    }
    windows = []

    fake_client = SimpleNamespace(
        get_vendor_inventory_report=lambda start, end: (windows.append((start, end)), payload)[1],
    )
    monkeypatch.setattr(service, "_create_sp_api_client", lambda _acc, _org=None: fake_client)
    monkeypatch.setattr(service, "_upsert_inventory_record", fake_upsert)
    grant_check = AsyncMock()
    monkeypatch.setitem(sys.modules, "app.services.vendor_sales_receipts", SimpleNamespace(lock_current_vendor_grant=grant_check))

    account = SimpleNamespace(id=uuid4(), account_name="Example Vendor", marketplace_id="market")
    count = await service.sync_vendor_inventory(account, SimpleNamespace(id=uuid4()))

    grant_check.assert_awaited_once_with(db, account, account.marketplace_id)
    assert count == 3
    assert db.flushes == 1
    start, end = windows[0]
    assert start.weekday() == 6 and end.weekday() == 5

    first = upserted[0]
    assert first["asin"] == "B001VEND"
    assert first["snapshot_date"] == end
    assert first["afn_fulfillable_quantity"] == 120
    assert first["afn_reserved_quantity"] == 5
    assert first["afn_inbound_working_quantity"] == 40
    assert first["afn_total_quantity"] == 125
    assert first["mfn_fulfillable_quantity"] is None
    assert first["afn_inbound_shipped_quantity"] is None

    second = upserted[1]
    assert second["asin"] == "B002VEND"
    assert second["afn_fulfillable_quantity"] is None
    assert second["afn_reserved_quantity"] is None
    assert second["afn_total_quantity"] is None
    assert second["afn_inbound_working_quantity"] == 7
    assert upserted[2]["afn_fulfillable_quantity"] == upserted[2]["afn_total_quantity"] == 0


@pytest.mark.asyncio
async def test_unpublished_week_keeps_existing_stock_and_reports_the_delay(monkeypatch):
    module = DATA_EXTRACTION_MODULE
    service = module.DataExtractionService(FakeDb())
    client = Mock()
    client.get_vendor_inventory_report.side_effect = module.AmazonAPIError(
        "Report ended with status FATAL. The report data for the requested date range is not yet available.",
        error_code="REPORT_FATAL",
    )
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    service._upsert_inventory_record = AsyncMock()
    with pytest.raises(module.AmazonAPIError) as error:
        await service.sync_vendor_inventory(SimpleNamespace(id=uuid4(), account_name="Vendor IT"))
    assert error.value.error_code == "VENDOR_INVENTORY_PENDING"
    assert client.get_vendor_inventory_report.call_count == 1
    service._upsert_inventory_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_inventory_retries_the_view_allowed_by_vendor_central(monkeypatch):
    service = DATA_EXTRACTION_MODULE.DataExtractionService(FakeDb())
    views = []

    def report(start, end, distributor_view="MANUFACTURING"):
        views.append(distributor_view)
        if distributor_view == "MANUFACTURING":
            error = DATA_EXTRACTION_MODULE.AmazonAPIError(
                "Report ended with status FATAL. Reason: Error in report request: "
                "distributorView parameter contains an invalid value. Valid values are SOURCING"
            )
            error.error_code = "REPORT_FATAL"
            raise error
        return {"inventoryByAsin": []}

    client = SimpleNamespace(get_vendor_inventory_report=report)
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *args: client)
    await service.sync_vendor_inventory(SimpleNamespace(id=uuid4(), account_name="Vendor IT"))
    assert views == ["MANUFACTURING", "SOURCING"]


@pytest.mark.asyncio
@pytest.mark.parametrize("view", ["MANUFACTURING", "SOURCING"])
@pytest.mark.parametrize("outcome", [
    "success", "pending", "empty", "wrong_week", "bad_total", "unreported", "failed", "stale_grant",
])
async def test_inventory_timeout_retries_one_scoped_request_and_preserves_warning(monkeypatch, view, outcome):
    from app.services import vendor_sales_receipts

    module = DATA_EXTRACTION_MODULE
    service = module.DataExtractionService(FakeDb())
    account = SimpleNamespace(id=uuid4(), account_name="Vendor IT", marketplace_id="market")
    client = Mock()
    client.marketplace.marketplace_id = account.marketplace_id
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    service._upsert_inventory_record = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    grant = AsyncMock()
    monkeypatch.setattr(vendor_sales_receipts, "lock_current_vendor_grant", grant)
    original = module.AmazonAPIError("Initial inventory timeout", error_code="REPORT_TIMEOUT")
    unsupported = module.AmazonAPIError(
        "distributorView parameter contains an invalid value. Valid values are SOURCING", error_code="REPORT_FATAL",
    )
    client.get_vendor_inventory_report.side_effect = [unsupported, original] if view == "SOURCING" else [original]
    client.request_vendor_inventory_report.return_value = "fresh"
    first, last = module.vendor_inventory_week(date.today())
    total = {"startDate": str(first), "endDate": str(last), "sellableOnHandInventoryUnits": 0}
    row = dict(total, asin="B001VEND")
    if outcome == "wrong_week":
        row["startDate"] = "1900-01-01"
    elif outcome == "bad_total":
        row["sellableOnHandInventoryUnits"] = 4
    elif outcome == "unreported":
        row["sellableOnHandInventoryUnits"] = None
    elif outcome == "stale_grant":
        grant.side_effect = module.AmazonAPIError("Grant changed", error_code="VENDOR_MARKETPLACE_MISMATCH")
    document = {"inventoryAggregate": [total], "inventoryByAsin": [] if outcome == "empty" else [row]}
    if outcome == "failed":
        client.check_vendor_inventory_report.side_effect = module.AmazonAPIError("Rejected", error_code="REPORT_FATAL")
    elif outcome == "pending":
        client.check_vendor_inventory_report.return_value = None
    else:
        client.check_vendor_inventory_report.side_effect = [None, (document, object())]

    if outcome == "success":
        assert await service.sync_vendor_inventory(account) == 1
        values = service._upsert_inventory_record.await_args.args[0]
        assert values["snapshot_date"] == last
        assert values["afn_fulfillable_quantity"] == 0
    else:
        with pytest.raises(module.AmazonAPIError) as error:
            await service.sync_vendor_inventory(account)
        if outcome == "stale_grant":
            assert error.value.error_code == "VENDOR_MARKETPLACE_MISMATCH"
        else:
            assert error.value is original
        service._upsert_inventory_record.assert_not_awaited()
    assert grant.await_count == int(outcome in {"success", "stale_grant"})
    assert client.get_vendor_inventory_report.call_count == (2 if view == "SOURCING" else 1)
    client.request_vendor_inventory_report.assert_called_once_with(first, last, view)
    assert all(call.args == ("fresh", first, last, view) for call in client.check_vendor_inventory_report.call_args_list)
    assert client.check_vendor_inventory_report.call_count == sleep.await_count
    if outcome == "pending":
        assert sum(call.args[0] for call in sleep.await_args_list) == 75


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["REPORT_FATAL", "THROTTLED", "REPORT_TIMEOUT"])
async def test_no_inventory_retry_on_other_errors_or_mismatched_market(monkeypatch, code):
    module = DATA_EXTRACTION_MODULE
    service = module.DataExtractionService(FakeDb())
    account = SimpleNamespace(id=uuid4(), marketplace_id="market")
    client = Mock()
    client.marketplace.marketplace_id = "other" if code == "REPORT_TIMEOUT" else "market"
    original = module.AmazonAPIError("Inventory unavailable", error_code=code)
    client.get_vendor_inventory_report.side_effect = original
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    with pytest.raises(module.AmazonAPIError) as error:
        await service.sync_vendor_inventory(account)
    assert error.value is original
    client.request_vendor_inventory_report.assert_not_called()


@pytest.mark.asyncio
async def test_bad_vendor_quantity_cannot_store_a_partial_snapshot(monkeypatch):
    service = DATA_EXTRACTION_MODULE.DataExtractionService(FakeDb())
    written = []
    async def upsert(values):
        written.append(values)
    rows = [{"asin": "A", "sellableOnHandInventoryUnits": 0},
            {"asin": "B", "openPurchaseOrderUnits": "unavailable"}]
    client = SimpleNamespace(get_vendor_inventory_report=lambda *_: {"inventoryByAsin": rows})
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    monkeypatch.setattr(service, "_upsert_inventory_record", upsert)
    grant_check = AsyncMock()
    monkeypatch.setitem(sys.modules, "app.services.vendor_sales_receipts", SimpleNamespace(lock_current_vendor_grant=grant_check))
    account = SimpleNamespace(id=uuid4(), account_name="Example", marketplace_id="market")
    with pytest.raises(DATA_EXTRACTION_MODULE.AmazonAPIError):
        await service.sync_vendor_inventory(account)
    grant_check.assert_awaited_once_with(service.db, account, account.marketplace_id)
    assert written == []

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
