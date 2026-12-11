"""Verify that absent Amazon quantities remain distinct from a measured zero in the app."""
import os
from datetime import date, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.reports import get_inventory_data
from app.models.alert import Alert, AlertRule
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.inventory import InventoryData
from app.models.product import Product
from app.models.user import Organization
from app.schemas.report import InventoryDataResponse
from app.services.alert_check_service import _evaluate_low_stock
from app.services.data_extraction import DataExtractionService
from app.services.export_service import ExportService
from app.services.google_sheets_service import GoogleSheetsService
from app.services.product_trends_service import ProductTrendsService

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")]


@pytest_asyncio.fixture
async def inventory():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            acc = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR, account_name="Example",
                                marketplace_id="market", marketplace_country="IT")
            db.add(acc)
            await db.flush()
            day = date(2026, 8, 1)
            service = DataExtractionService(db)
            for asin, qty, ordered in [("UNKNOWN", None, 7), ("EMPTY", 0, None), ("AVAILABLE", 15, 0)]:
                await service._upsert_inventory_record({
                    "account_id": acc.id, "snapshot_date": day, "asin": asin, "afn_fulfillable_quantity": qty,
                    "afn_reserved_quantity": 0, "afn_total_quantity": qty, "afn_inbound_working_quantity": ordered,
                    "afn_inbound_shipped_quantity": None, "mfn_fulfillable_quantity": None,
                })
            yield db, org, acc, day
    finally:
        await engine.dispose()


async def test_reports_return_null_and_filter_only_known_low_stock(inventory):
    db, org, acc, day = inventory
    async def report(low):
        return await get_inventory_data(None, org, db, day, None, None, acc.id, None, None, None, low, 100)
    rows = {r.asin: InventoryDataResponse.model_validate(r) for r in await report(False)}
    assert rows["UNKNOWN"].afn_fulfillable_quantity is None
    assert rows["UNKNOWN"].afn_inbound_working_quantity == 7
    assert rows["EMPTY"].afn_fulfillable_quantity == 0
    assert [r.asin for r in await report(True)] == ["EMPTY"]


async def test_alert_only_for_confirmed_low_stock(inventory):
    db, org, acc, _ = inventory
    rule = AlertRule(organization_id=org.id, name="Stock", alert_type="low_stock", conditions={"threshold": 10},
                     applies_to_accounts=[acc.id])
    db.add(rule)
    await db.flush()
    await _evaluate_low_stock(db, rule)
    assert list(await db.scalars(select(Alert.asin).where(Alert.rule_id == rule.id))) == ["EMPTY"]


async def test_default_report_uses_each_account_date_title_and_on_hand(inventory):
    db, org, vendor, day = inventory
    seller = AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER, account_name="Seller",
                           marketplace_id="market", marketplace_country="IT")
    db.add(seller)
    await db.flush()
    for owner in [seller, vendor]:
        db.add(Product(account_id=owner.id, asin="EMPTY", title=owner.account_name))
    for when in [day, day + timedelta(days=1)]:
        await DataExtractionService(db)._upsert_inventory_record({
            "account_id": seller.id, "snapshot_date": when, "asin": "EMPTY", "afn_fulfillable_quantity": 0,
            "afn_reserved_quantity": 0, "afn_total_quantity": 0, "afn_inbound_working_quantity": 0,
            "afn_inbound_shipped_quantity": 0, "mfn_fulfillable_quantity": 20,
        })
    async def reports(low, start=None):
        return await get_inventory_data(None, org, db, None, start, day + timedelta(days=1) if start else None,
                                        None, [seller.id, vendor.id], "EMPTY", None, low, 100)
    by_account = {r.account_id: (r.title, r.snapshot_date) for r in await reports(False)}
    assert by_account == {vendor.id: (vendor.account_name, day),
                          seller.id: (seller.account_name, day + timedelta(days=1))}
    assert [r.account_id for r in await reports(True)] == [vendor.id]
    assert len(await reports(False, day)) == 3
    workbook = await ExportService(db)._collect_inventory_data([vendor, seller], False, "en", True)
    latest = workbook["sheets"][0]["rows"]
    assert {(r["account_name"], r["snapshot_date"]) for r in latest} == {
        (vendor.account_name, day), (seller.account_name, day + timedelta(days=1)),
    }
    sheet = await GoogleSheetsService(db)._collect_inventory_sheet([vendor.id, seller.id], day + timedelta(days=1))
    assert {(r["Title"], r["Snapshot Date"]) for r in sheet["rows"] if r["ASIN"] == "EMPTY"} == {
        (vendor.account_name, day), (seller.account_name, day + timedelta(days=1)),
    }


async def test_export_quantities_status_and_low_stock(inventory):
    db, _, acc, day = inventory
    export = ExportService(db)
    rows = await export._inventory_snapshot_rows([acc.id], day, "en")
    by_asin = {r["asin"]: r for r in rows}
    assert by_asin["UNKNOWN"]["total_available"] is None
    assert by_asin["UNKNOWN"]["inbound_total"] == 7
    assert by_asin["UNKNOWN"]["stock_status"] not in ("Low Stock", "Out of Stock", "Healthy")
    assert by_asin["EMPTY"]["total_available"] == 0
    assert by_asin["EMPTY"]["inbound_total"] is None
    metrics = export._inventory_metrics(rows, True)
    assert metrics["exported_rows"] == metrics["low_stock_skus"] == 1
    assert metrics["total_available"] is None


async def test_trend_uses_known_vendor_quantities_and_keeps_unknown_stock(inventory):
    db, _, acc, day = inventory
    result = await ProductTrendsService(db)._inventory_snapshots(
        account_ids=[acc.id], asins=["UNKNOWN", "EMPTY", "AVAILABLE"],
        current_start=day, current_end=day, previous_start=day - timedelta(days=7), previous_end=day - timedelta(days=1),
    )
    assert {k: v["current_inventory"] for k, v in result.items()} == {"UNKNOWN": None, "EMPTY": 0, "AVAILABLE": 15}


async def test_reverified_row_retains_original_legacy_observation(inventory):
    db, _, acc, day = inventory
    row = (await db.scalars(select(InventoryData).where(InventoryData.account_id == acc.id,
                                                        InventoryData.asin == "UNKNOWN"))).one()
    original = {"afn_fulfillable_quantity": 0, "afn_inbound_working_quantity": 7}
    row.vendor_quantity_provenance = {"legacy_quantities": original, "unverified_fields": ["afn_fulfillable_quantity"]}
    await db.flush()
    assert InventoryDataResponse.model_validate(row).unverified_fields == ["afn_fulfillable_quantity"]
    await DataExtractionService(db)._upsert_inventory_record({
        "account_id": acc.id, "snapshot_date": day, "asin": "UNKNOWN", "afn_fulfillable_quantity": 0,
        "afn_total_quantity": 0, "afn_reserved_quantity": 0, "afn_inbound_working_quantity": 7,
        "afn_inbound_shipped_quantity": None, "mfn_fulfillable_quantity": None,
    })
    await db.refresh(row)
    assert row.afn_fulfillable_quantity == 0 and row.unverified_fields == []
    assert row.vendor_quantity_provenance["legacy_quantities"] == original


async def test_google_sheet_reports_unknown_stock_as_blank(inventory):
    db, _, acc, day = inventory
    sheet = await GoogleSheetsService(db)._collect_inventory_sheet([acc.id], day)
    rows = {r["ASIN"]: r for r in sheet["rows"]}
    assert rows["UNKNOWN"]["FBA Qty"] is None and rows["UNKNOWN"]["Total"] is None
    assert rows["UNKNOWN"]["Inbound"] == 7
    assert rows["UNKNOWN"]["Status"] not in ("Low Stock", "Out of Stock", "Healthy")
    assert rows["EMPTY"]["FBA Qty"] == 0 and rows["EMPTY"]["Status"] == "Out of Stock"
