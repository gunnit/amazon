"""Synthetic, rolled-back Vendor Listings attribution and page-boundary checks."""
import os
from datetime import date, datetime, timezone
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import _product_performance_page, get_vendor_listing_identifiers, get_vendor_po_identifiers
from app.config import settings
from app.core.amazon import sp_api_client as sp
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.catalog_monitor import CatalogApiCapability
from app.models.product import Product
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.schemas.analytics import VendorListingSelection

DAY = date(2026, 11, 1)
MARKET = "APJ6JRA9NG5V4"


def asin(i):
    return f"B0TEST{i:04d}"


def listing(i, sku, market=MARKET):
    return {"sku": sku, "summaries": [{"marketplaceId": market, "asin": asin(i)}]}


def order(code="OWN", numbers=(1, 2)):
    return {"orderDetails": {"sellingParty": {"partyId": code}, "items": [
        {"amazonProductIdentifier": asin(i), "vendorProductIdentifier": f"PO-{i}"} for i in numbers
    ]}}


@pytest_asyncio.fixture
async def scope(monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("requires PostgreSQL")
    client = Mock()
    client.get_vendor_purchase_orders.return_value = [order()]
    client.search_listings_by_asins.return_value = [listing(1, "REAL1"), listing(3, "REAL3")]
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", None)
    monkeypatch.setattr("app.core.amazon.credentials.resolve_credentials", lambda *_: {})
    monkeypatch.setattr(sp, "SPAPIClient", lambda *args, **kwargs: client)
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org = Organization(name="Test", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            vendor, other = [
                AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR, account_name=name,
                              marketplace_id=MARKET, marketplace_country="IT", sp_api_refresh_token_encrypted="stub")
                for name in ("One", "Two")
            ]
            db.add_all([vendor, other])
            await db.flush()
            db.add_all(Product(account_id=vendor.id, asin=asin(i), sku="TAKEN" if i == 8 else None)
                       for i in range(1, 9))
            db.add(Product(account_id=other.id, asin=asin(9)))
            db.add_all(SalesData(account_id=vendor.id, asin=asin(i), date=DAY, sku=f"PO-{i}" if i < 3 else None,
                                 currency="EUR", shipped_revenue=100, shipped_units=5) for i in range(1, 9))
            await db.flush()
            yield db, org, vendor, other, client
            await db.rollback()
    finally:
        await engine.dispose()


async def read(scope, *numbers):
    db, org, vendor, _, _ = scope
    selection = VendorListingSelection(account_id=vendor.id, asins=[asin(i) for i in numbers])
    return await get_vendor_listing_identifiers(None, org, db, selection)


@pytest.mark.asyncio
async def test_single_party_proof_allows_listings_only_without_persisting_codes(scope):
    db, org, vendor, _, client = scope
    # Use the driver's UUID, as in an actual API request, instead of the
    # Python UUID assigned to a new account before the first database read.
    await db.refresh(vendor)
    page = await _product_performance_page(db, org.id, DAY, DAY, [vendor.id], 0, 10, "revenue", "desc", None, None)
    assert page.vendor_listings_available and not page.vendor_po_available and not client.mock_calls
    assert await read(scope, 1, 3, 9, 3) == {"identifiers": {asin(1): "REAL1", asin(3): "REAL3"}}
    start, end = client.get_vendor_purchase_orders.call_args.args
    assert (end - start).days == 59
    lookup = client.search_listings_by_asins.call_args
    assert lookup.args == ("OWN", [asin(1), asin(3)])
    assert 0 < lookup.kwargs["deadline"] - monotonic() <= 16
    assert lookup.kwargs["deadline"] == client.get_vendor_purchase_orders.call_args.kwargs["deadline"]
    assert not await db.scalar(select(CatalogApiCapability.id).where(CatalogApiCapability.account_id == vendor.id))
    assert not await db.scalar(select(Product.sku).where(Product.account_id == vendor.id, Product.asin == asin(1)))
    with pytest.raises(HTTPException) as exc:
        await get_vendor_po_identifiers(None, org, db, vendor.id)
    assert exc.value.status_code == 409
    client.get_vendor_purchase_orders.assert_called_once()


@pytest.mark.asyncio
async def test_stored_code_bypasses_orders_and_excludes_wrong_market_placeholders_and_conflicts(scope):
    db, _, vendor, _, client = scope
    db.add(CatalogApiCapability(account_id=vendor.id, vendor_code="OWN", results={}))
    await db.flush()
    client.search_listings_by_asins.return_value = [
        listing(1, "GOOD1"), listing(1, "GOOD1"), listing(1, "WRONG", "OTHER"),
        listing(2, asin(2)), listing(3, "SHARE"), listing(9, "share"), listing(4, "TAKEN"),
        listing(5, "ONE"), listing(5, "TWO"), listing(6, "N/A"), listing(7, "NO-ID", None),
        listing(8, "OTHER"), listing(10, "UNCALLED"),
    ]
    assert await read(scope, *range(1, 10)) == {"identifiers": {asin(1): "GOOD1"}}
    assert client.search_listings_by_asins.call_args.args == ("OWN", [asin(i) for i in range(1, 8)])
    client.get_vendor_purchase_orders.assert_not_called()


@pytest.mark.asyncio
async def test_block_unproven_ambiguous_or_already_assigned_code(scope):
    db, _, _, other, client = scope
    for orders in ([], [order(numbers=(1,))], [order(), order("OTHER")], [order(), order(None)]):
        client.get_vendor_purchase_orders.return_value = orders
        with pytest.raises(HTTPException) as exc:
            await read(scope, 1)
        assert exc.value.status_code == 409
    db.add(CatalogApiCapability(account_id=other.id, vendor_code="own", results={}))
    await db.flush()
    client.get_vendor_purchase_orders.return_value = [order()]
    with pytest.raises(HTTPException) as exc:
        await read(scope, 1)
    assert exc.value.status_code == 409
    client.search_listings_by_asins.assert_not_called()


@pytest.mark.asyncio
async def test_lookup_rejects_unowned_scope_and_propagates_no_amazon_payload(scope):
    db, org, vendor, _, client = scope
    assert await read(scope, 9, 10) == {"identifiers": {}}
    with pytest.raises(HTTPException) as exc:
        await get_vendor_listing_identifiers(None, org, db, VendorListingSelection(account_id=uuid4(), asins=[asin(1)]))
    assert exc.value.status_code == 404 and not client.mock_calls
    vendor.marketplace_country = "DE"
    await db.flush()
    with pytest.raises(HTTPException) as exc:
        await read(scope, 1)
    assert exc.value.status_code == 409 and not client.mock_calls
    vendor.marketplace_country = "IT"
    await db.flush()
    client.search_listings_by_asins.side_effect = TimeoutError("sensitive error")
    with pytest.raises(HTTPException) as exc:
        await read(scope, 1)
    assert exc.value.status_code == 503 and "sensitive" not in exc.value.detail


def test_limits_before_and_during_amazon_requests(monkeypatch):
    for asins in [[], ["not,valid"], [asin(1)] * 201]:
        with pytest.raises(ValidationError):
            VendorListingSelection(account_id=uuid4(), asins=asins)
    client = sp.SPAPIClient({"refresh_token": "fake"}, sp.resolve_marketplace("IT"), "vendor")
    api = SimpleNamespace(search_listings_items=Mock(), get_purchase_orders=Mock())
    monkeypatch.setattr(client, "_listings_api", lambda: api)
    monkeypatch.setattr(client, "_vendor_orders_api", lambda: api)
    api.search_listings_items.return_value = SimpleNamespace(payload={"items": [], "nextToken": "next"})
    api.get_purchase_orders.return_value = SimpleNamespace(payload={"orders": [], "nextToken": "next"})
    with pytest.raises(TimeoutError):
        client.search_listings_by_asins("OWN", [asin(1)], deadline=monotonic() - 1, max_pages=1)
    with pytest.raises(sp.AmazonAPIError, match="limit"):
        client.search_listings_by_asins("OWN", [asin(1)], deadline=monotonic() + 10, max_pages=1)
    today = datetime.now(timezone.utc).date()
    with pytest.raises(sp.AmazonAPIError, match="limit"):
        client.get_vendor_purchase_orders(today, today, deadline=monotonic() + 10, max_pages=1)
    api.search_listings_items.assert_called_once()
    api.get_purchase_orders.assert_called_once()


@pytest.mark.asyncio
async def test_vendor_catalogue_preflight_reads_the_selected_batch_and_leaves_requests_untouched(scope):
    from app.services.catalog_monitor.changes import variation_patches
    from app.services.catalog_monitor.file_preflight import vendor_file_preflight

    db, org, vendor, _, client = scope
    db.add(CatalogApiCapability(account_id=vendor.id, vendor_code="OWN", results={}))
    await db.flush()

    def change(i, kind, field, data, *, status="file_only"):
        return SimpleNamespace(
            id=uuid4(), account_id=vendor.id, asin=asin(i), sku=None, product_type=kind, operation="PATCH",
            kind="content_restore", status=status, summary={},
            payload={"file_only": True, "patches": [{"op": "replace", "path": "/attributes/" + field,
                                                     "value": [{**data, "marketplace_id": MARKET}]}]},
        )

    cuisine = change(1, "NOODLE", "cuisine", {"value": "Italian"})
    weight = change(2, "PACKAGED_SOUP_AND_STEW", "item_package_weight", {"unit": "grams", "value": 400},
                    status="approved")
    family = change(3, "NOODLE", "parentage_level", {"value": "child"})
    family.kind = "variation_restore"
    family.summary = {"parent_asin": asin(4), "parent_sku_missing": True, "variation_theme": "SIZE_NAME"}
    family.payload["patches"] = variation_patches(asin(4), "SIZE_NAME", MARKET)
    rows = [cuisine, weight, family]
    items = [listing(i, f"LIST-{i}") for i in (1, 2, 3)]
    for row, item in zip(rows, items):
        item["summaries"][0]["productType"] = row.product_type
    client.search_listings_by_asins.return_value = items
    result = await vendor_file_preflight(db, org, vendor, rows)
    assert client.search_listings_by_asins.call_args.args == ("OWN", [asin(i) for i in (1, 2, 3, 4)])
    assert len(client.mock_calls) == 1
    assert [check["reason"] for check in result["checks"]] == ["approval", None, "parent"]
    assert result["feed"]["messages"] == [{"messageId": 1, "sku": "LIST-2", "productType": weight.product_type,
                                          "operationType": "PATCH", "patches": weight.payload["patches"]}]
    assert [row.status for row in rows] == ["file_only", "approved", "file_only"]
    assert not any(row.sku for row in rows) and not db.new and not db.dirty
