"""Scheduled catalog sync should never treat quota failures as empty products."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from requests.structures import CaseInsensitiveDict

from app.core.amazon import sp_api_client as sp
from app.models.amazon_account import AccountType, SyncStatus
from app.services.data_extraction import (
    CATALOG_WARNING, VENDOR_INVENTORY_PENDING_MESSAGE, VENDOR_PENDING_MESSAGE,
    VENDOR_REPORT_LAG_DAYS, VENDOR_SYNC_DEFAULT_DAYS, DataExtractionService,
    _day_windows, catalog_warning_code,
)


MP = "APJ6JRA9NG5V4"
ASIN = "B000000001"


def item(asin=ASIN, marketplace=MP):
    return {"asin": asin, "summaries": [{"marketplaceId": marketplace, "itemName": "Lamp"}]}


def client_for(api, kind="vendor"):
    client = sp.SPAPIClient.__new__(sp.SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id=MP)
    client.account_type = kind
    client._catalog_api = lambda: api
    return client


def throttle():
    exc = sp.SellingApiRequestThrottledException([{"code": "QuotaExceeded", "message": "throttled"}])
    exc.headers = CaseInsensitiveDict({"retry-after": "3"})
    return exc


def test_fallback_retries_quota_in_same_marketplace_before_returning(monkeypatch):
    sleeps = Mock()
    monkeypatch.setattr(sp.time, "sleep", sleeps)
    api = Mock()
    api.get_catalog_item.side_effect = [throttle(), SimpleNamespace(payload=item())]
    client = client_for(api)
    assert client.get_catalog_item_details(ASIN) == item()
    sleeps.assert_called_once_with(3)
    assert [(call.kwargs["asin"], call.kwargs["marketplaceIds"])
            for call in api.get_catalog_item.call_args_list] == [(ASIN, MP)] * 2


@pytest.mark.parametrize("header, expected", [
    ("5000", 30), ("bad", 2), ("NaN", 2), ("inf", 2), ("-5", 2),
])
def test_retry_after_is_bounded_and_invalid_headers_are_ignored(monkeypatch, header, expected):
    waits = []
    monkeypatch.setattr(sp.time, "sleep", waits.append)
    exc = throttle()
    exc.headers["Retry-After"] = header
    api = Mock()
    api.search_catalog_items.side_effect = [exc, SimpleNamespace(payload={"items": [item()]})]
    assert client_for(api).get_catalog_metrics_batch([ASIN]) == {ASIN: item()}
    assert waits == [expected]


def test_fallback_stops_after_bounded_retries_and_rejects_another_asin(monkeypatch):
    waits = []
    monkeypatch.setattr(sp.time, "sleep", waits.append)
    api = Mock()
    api.get_catalog_item.side_effect = [throttle() for _ in range(4)] + [
        SimpleNamespace(payload=item("B000000002"))
    ]
    client = client_for(api)
    assert client.get_catalog_item_details(ASIN) is None
    assert waits == [3, 4, 8]
    assert client.get_catalog_item_details(ASIN) is None
    assert api.get_catalog_item.call_count == 5


@pytest.mark.asyncio
async def test_batch_uses_only_requested_asins_and_retries_only_missing_market(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", sleep)
    api = Mock()
    asins = [f"B{i:09}" for i in range(1, 22)]
    first = [item(ASIN, "OTHER"), *[item(asin) for asin in asins[1:20]], item("B999999999")]
    api.search_catalog_items.side_effect = [
        SimpleNamespace(payload={"items": first}),
        SimpleNamespace(payload={"items": [item(asins[-1])]}),
    ]
    api.get_catalog_item.return_value = SimpleNamespace(payload=item())
    service = DataExtractionService(None)
    account = SimpleNamespace(id=uuid4(), marketplace_id=MP)
    batches = [result async for _, result in service._catalog_batches(
        client_for(api), account, asins, set(asins),
    )]
    assert batches == [{asin: item(asin) for asin in asins[:20]}, {asins[-1]: item(asins[-1])}]
    assert [call.kwargs["identifiers"] for call in api.search_catalog_items.call_args_list] == [
        ",".join(asins[:20]), asins[-1],
    ]
    assert api.get_catalog_item.call_count == 1
    assert api.get_catalog_item.call_args.kwargs["asin"] == ASIN
    assert sleep.await_count == 2
    assert all(0 < call.args[0] <= 1 for call in sleep.await_args_list)


@pytest.mark.asyncio
async def test_batch_success_refreshes_vendor_ranks_without_overwriting_manual_prices():
    api = Mock()
    asins = [ASIN, "B000000002"]
    api.search_catalog_items.return_value = SimpleNamespace(payload={"items": [
        {
            **item(asin),
            "salesRanks": [{"marketplaceId": MP, "displayGroupRanks": [{"rank": 20, "title": "Home"}]}],
            "attributes": {"list_price": [{"marketplace_id": MP, "value": 21}]},
        } for asin in asins
    ]})
    products = [SimpleNamespace(
        asin=asin, id=uuid4(), current_price=10, sku=None, source=source,
        title=None, brand=None, category=None, current_bsr=123,
    ) for asin, source in zip(asins, ("amazon_sync", "manual_import"))]
    db = Mock(flush=AsyncMock(), execute=AsyncMock(side_effect=[
        [(ASIN,)], [(ASIN,), (asins[1],)],
        Mock(scalar_one_or_none=lambda: products[0]), Mock(scalar_one_or_none=lambda: products[1]),
    ]))
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: client_for(api)
    service._store_rank_history = AsyncMock()
    account = SimpleNamespace(id=uuid4(), account_name="Vendor IT", marketplace_id=MP)
    assert await service.sync_products(account) == 2
    assert service.catalog_details_missing == 0
    assert [(p.title, p.current_price, p.current_bsr) for p in products] == [
        ("Lamp", 21, 20), ("Lamp", 10, 20),
    ]
    assert [call.args for call in service._store_rank_history.await_args_list] == [
        (p.id, "Home", 20) for p in products
    ]
    api.get_catalog_item.assert_not_called()


@pytest.mark.asyncio
async def test_quota_exhausted_does_not_fan_out_or_replace_catalog_data(monkeypatch):
    waits = []
    monkeypatch.setattr(sp.time, "sleep", waits.append)
    api = Mock()
    api.search_catalog_items.side_effect = throttle()
    db = Mock(flush=AsyncMock(), execute=AsyncMock(return_value=[(ASIN,)]))
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: client_for(api)
    account = SimpleNamespace(id=uuid4(), account_name="Vendor IT", marketplace_id=MP)
    assert await service.sync_products(account) == 0
    assert service.catalog_details_missing == 1
    assert waits == [3, 4, 8]
    api.get_catalog_item.assert_not_called()
    assert db.execute.await_count == 2  # Sales and inventory reads only
    db.add.assert_not_called()


@pytest.mark.asyncio
async def test_incomplete_catalog_warns_account_and_retains_independent_merchant_price(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    api = Mock()
    api.search_catalog_items.return_value = SimpleNamespace(payload={"items": []})
    api.get_catalog_item.return_value = SimpleNamespace(payload=item(ASIN, "OTHER"))
    client = client_for(api, "seller")
    client.smoke_test = Mock()
    client.fetch_merchant_listings = lambda: [
        {"asin": ASIN, "sku": "LAMP", "status": "Active", "price": "12.99"},
    ]
    account = SimpleNamespace(
        id=uuid4(), account_name="Seller IT", marketplace_id=MP, account_type=AccountType.SELLER,
        seller_id="SELLER", last_sync_started_at=None, last_sync_succeeded_at=None, last_sync_at=None,
    )
    product = SimpleNamespace(asin=ASIN, title="Original", current_price=10, sku="LAMP",
                              current_bsr=123, brand="Acme", category="Home")
    db = Mock(flush=AsyncMock(), execute=AsyncMock(side_effect=[
        Mock(scalar_one_or_none=lambda: account), [(ASIN,)], [], Mock(scalar_one_or_none=lambda: product),
    ]))
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: client
    service._load_organization = AsyncMock(return_value=None)
    for step in ("sync_sales_data", "sync_inventory", "sync_orders", "sync_returns", "sync_advertising"):
        monkeypatch.setattr(service, step, AsyncMock(return_value=1))
    result = await service.sync_account(account.id)
    assert result["sales_records"] == 1
    assert result["products"] == 0
    assert account.sync_error_code == "CATALOG_INCOMPLETE"
    assert account.sync_error_kind == "warning"
    assert result["warnings"] == ["Catalog details unavailable for 1 ASIN(s)."]
    assert (product.title, product.current_bsr, product.brand) == ("Original", 123, "Acme")
    assert product.current_price == Decimal("12.99")
    db.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("inventory_first", [False, True])
async def test_catalog_warning_survives_both_orders_of_vendor_recovery(inventory_first):
    from app.services.vendor_inventory_receipts import reconcile_inventory_warning, token_fingerprint
    from app.services.vendor_sales_receipts import reconcile_pending_vendor_warning

    now = datetime.now(timezone.utc)
    warning = CATALOG_WARNING.format(12)
    inventory = f"Inventory sync warning for Vendor: {VENDOR_INVENTORY_PENDING_MESSAGE}"
    account = SimpleNamespace(
        id=uuid4(), account_name="Vendor", marketplace_country="IT",
        marketplace_id=sp.resolve_marketplace("IT").marketplace_id,
        sync_status=SyncStatus.SUCCESS, last_sync_started_at=now, last_sync_at=now, last_sync_succeeded_at=now,
        sync_error_message=" | ".join([VENDOR_PENDING_MESSAGE, inventory, warning]),
        sync_error_code="VENDOR_REPORT_PENDING", sync_error_kind="warning",
        sp_api_refresh_token_encrypted="synthetic",
    )
    latest = SimpleNamespace(
        status="completed", requested_at=now, grant_fingerprint=token_fingerprint(account.sp_api_refresh_token_encrypted),
    )
    first = now.date() - timedelta(days=VENDOR_SYNC_DEFAULT_DAYS)
    last = now.date() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    observed = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    receipts = [SimpleNamespace(
        start_date=a, end_date=b, distributor_view=view, sourcing_only=False,
        status="completed", last_error_code=None, applied_dates=[str(day) for day in observed if a <= day <= b],
    ) for a, b in _day_windows(first, last) for view in ("MANUFACTURING", "SOURCING")]
    sales_db = Mock(scalar=AsyncMock(return_value=account), scalars=AsyncMock(side_effect=[receipts, observed]),
                    flush=AsyncMock())
    inventory_db = Mock(scalar=AsyncMock(return_value=latest))
    if inventory_first:
        await reconcile_inventory_warning(inventory_db, account)
        assert account.sync_error_code == "VENDOR_REPORT_PENDING"
    assert await reconcile_pending_vendor_warning(sales_db, account.id)
    if not inventory_first:
        assert account.sync_error_code == "VENDOR_INVENTORY_PENDING"
        await reconcile_inventory_warning(inventory_db, account)
    assert account.sync_error_code == "CATALOG_INCOMPLETE"
    assert account.sync_error_kind == "warning"
    assert account.sync_error_message == warning
    assert catalog_warning_code(warning + " Extra error") is None
