import os
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.core.amazon.sp_api_client import SPAPIClient
from app.core.exceptions import AmazonAPIError


def test_inventory_proof_is_bound_to_the_requested_report_week_and_marketplace():
    client = object.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="MARKET")
    client._reports_api = Mock()
    start, end = date(2026, 11, 22), date(2026, 11, 28)
    client._get_report_status = Mock(return_value={
        "reportId": "123", "reportType": "GET_VENDOR_INVENTORY_REPORT",
        "marketplaceIds": ["MARKET"], "processingStatus": "DONE", "reportDocumentId": "doc",
        "createdTime": "2026-12-01T10:00:00Z",
    })
    spec = {"marketplaceIds": ["MARKET"], "reportType": "GET_VENDOR_INVENTORY_REPORT",
            "dataStartTime": str(start), "dataEndTime": str(end),
            "reportOptions": {"distributorView": "SOURCING", "sellingProgram": "RETAIL", "reportPeriod": "WEEK"}}
    document = {"reportSpecification": spec, "inventoryByAsin": []}
    client._download_report_document = Mock(return_value=document)
    assert client.check_vendor_inventory_report("123", start, end, "SOURCING")[0] == document
    for key, wrong in [("marketplaceIds", ["OTHER"]), ("dataEndTime", "2026-11-27"),
                       ("reportType", "GET_VENDOR_SALES_REPORT")]:
        correct = spec[key]
        spec[key] = wrong
        with pytest.raises(AmazonAPIError, match="scope"):
            client.check_vendor_inventory_report("123", start, end, "SOURCING")
        spec[key] = correct
    spec["reportOptions"]["reportPeriod"] = "DAY"
    with pytest.raises(AmazonAPIError, match="scope"):
        client.check_vendor_inventory_report("123", start, end, "SOURCING")


@pytest.mark.parametrize("asin", ["A ", "__DAILY_TOTAL__", " ", None, "outside"])
def test_zero_total_cannot_validate_bad_asin_or_misdated_detail(asin):
    from app.services.vendor_reconnect_verification import _verified_sales_day

    day = date(2026, 12, 4)
    money = {"currencyCode": "EUR", "amount": "0.00"}
    row = {"startDate": str(day), "endDate": str(day), "shippedRevenue": money, "shippedCogs": money, "shippedUnits": 0}
    item = dict(row, asin=asin)
    if asin == "outside":
        item["startDate"] = item["endDate"] = str(day - timedelta(days=1))
    assert _verified_sales_day({"salesAggregate": [row], "salesByAsin": [item]}, day, day, "EUR") is None


def test_candidate_inventory_requires_a_readable_snapshot_for_the_exact_week():
    from app.services.vendor_reconnect_verification import inventory_document_matches

    start, end = date(2026, 11, 22), date(2026, 11, 28)
    window = {"startDate": str(start), "endDate": str(end)}
    row = {**window, "asin": "B000TEST01", "sellableOnHandInventoryUnits": 0}
    doc = {"inventoryAggregate": [{**window, "sellableOnHandInventoryUnits": 0}], "inventoryByAsin": [row]}
    assert inventory_document_matches(doc, start, end)
    assert inventory_document_matches({**doc, "inventoryByAsin": [
        {**row, "sellableOnHandInventoryUnits": None, "openPurchaseOrderUnits": 3},
    ]}, start, end)
    assert not inventory_document_matches({}, start, end)
    assert not inventory_document_matches({"inventoryAggregate": [], "inventoryByAsin": []}, start, end)
    assert not inventory_document_matches({**doc, "inventoryByAsin": [{**row, "endDate": "2026-11-27"}]}, start, end)
    assert not inventory_document_matches({"inventoryAggregate": [{**window, "sellableOnHandInventoryUnits": 0,
        "unsellableOnHandInventoryUnits": 8}], "inventoryByAsin": []}, start, end)
    assert not inventory_document_matches({"inventoryAggregate": [{**window, "sellableOnHandInventoryUnits": 25}],
        "inventoryByAsin": [{**row, "sellableOnHandInventoryUnits": None}]}, start, end)
    assert not inventory_document_matches({"inventoryAggregate": [{**window, "sellableOnHandInventoryUnits": 25}],
        "inventoryByAsin": [{**row, "sellableOnHandInventoryUnits": 1}]}, start, end)


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.parametrize("old_sales_receipt", [False, True])
async def test_worker_reuses_both_receipts_and_never_activates_or_imports_candidate(monkeypatch, old_sales_receipt):
    from sqlalchemy import delete, func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.sales_data import SalesData
    from app.models.user import Organization
    from app.models.vendor_reconnect import VendorReconnectCandidate as Candidate
    from app.services.data_extraction import DataExtractionService, vendor_inventory_week
    from app.services.vendor_reconnect_verification import verify_candidate

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid4()
    now = datetime.now(timezone.utc)
    day = date(2026, 12, 4)
    start, end = vendor_inventory_week(day)
    client = Mock()
    client.marketplace.marketplace_id = "MARKET"
    client.request_vendor_sales_report.return_value = "sales-receipt"
    client.request_vendor_inventory_report.return_value = "inventory-receipt"
    money = {"currencyCode": "EUR", "amount": "0.00"}
    sales = {"startDate": str(day), "endDate": str(day), "shippedUnits": 0, "shippedCogs": money, "shippedRevenue": money}
    inventory = {"startDate": str(start), "endDate": str(end), "sellableOnHandInventoryUnits": 0}
    source_time = now - timedelta(days=1) if old_sales_receipt else now
    client.check_vendor_sales_report.side_effect = [None, ({"salesAggregate": [sales], "salesByAsin": []}, source_time)]
    client.check_vendor_inventory_report.side_effect = [None, ({"inventoryAggregate": [inventory], "inventoryByAsin": []}, now)]

    def candidate_client(_service, source, org):
        assert org.id == org_id and source.sp_api_refresh_token_encrypted == "staged"
        return client
    monkeypatch.setattr(DataExtractionService, "_create_sp_api_client", candidate_client)
    try:
        async with factory() as db, db.begin():
            db.add(Organization(id=org_id, name="Test", slug=org_id.hex))
            await db.flush()
            account = AmazonAccount(organization_id=org_id, account_type=AccountType.VENDOR, account_name="Test FR",
                                    seller_id="original", marketplace_id="MARKET", marketplace_country="FR",
                                    sp_api_refresh_token_encrypted="incumbent")
            db.add(account)
            await db.flush()
            staged = Candidate(organization_id=org_id, account_id=account.id, marketplace_id="MARKET",
                               marketplace_country="FR", prior_partner_id="original", returned_partner_id="new",
                               incumbent_token_fingerprint=sha256(b"incumbent").hexdigest(), candidate_token_encrypted="staged",
                               consent_nonce=uuid4().hex, status="pending", created_at=now,
                               expires_at=now + timedelta(days=1), report_date=day)
            db.add(staged)
            await db.flush()
        assert await verify_candidate(staged.id, factory) == 0
        assert await verify_candidate(staged.id, factory) == int(not old_sales_receipt)
        assert await verify_candidate(staged.id, factory) == 0
        client.request_vendor_sales_report.assert_called_once_with(day, day, "SOURCING")
        client.request_vendor_inventory_report.assert_called_once_with(start, end, "SOURCING")
        async with factory() as db:
            proof = await db.get(Candidate, staged.id)
            assert (proof.sales_report_id, proof.inventory_report_id) == ("sales-receipt", "inventory-receipt")
            if old_sales_receipt:
                assert (proof.status, proof.failure_code, proof.candidate_token_encrypted) == ("failed", "REPORT_PREDATES_CONSENT", None)
            else:
                assert proof.status == "verified" and proof.sales_verified_at and proof.inventory_verified_at
            assert (await db.get(AmazonAccount, account.id)).sp_api_refresh_token_encrypted == "incumbent"
            assert await db.scalar(select(func.count()).select_from(SalesData).where(SalesData.account_id == account.id)) == 0
    finally:
        async with factory() as db, db.begin():
            await db.execute(delete(Organization).where(Organization.id == org_id))
        await engine.dispose()


@pytest.mark.parametrize(("code", "terminal"), [
    (401, "VENDOR_REPORT_ACCESS_DENIED"), ("Forbidden", "VENDOR_REPORT_ACCESS_DENIED"),
    ("ResourceNotFoundException", "REPORT_NOT_FOUND"), ("429", None), (503, None),
])
def test_provider_denials_and_transient_errors(code, terminal):
    from app.services.vendor_reconnect_verification import _terminal_error_code

    assert _terminal_error_code(AmazonAPIError("Provider error", error_code=code)) == terminal
