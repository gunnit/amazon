"""Verify ranged Seller imports without contacting Amazon or touching a live DB."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.core.amazon.sp_api_client import SPAPIClient
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType
from app.services import return_history
from app.services.data_extraction import DataExtractionService

START = date(2026, 1, 1)
END = date(2026, 1, 30)
FBA = "return-date\torder-id\tasin\tsku\tquantity\treason\tstatus\n"
MFN = "order-id\treturn-request-date\tasin\tmerchant-sku\treturn-quantity\treturn-reason\tresolution\n"
FBA_ROW = "2026-01-30\tA1\tb000123456\tSKU1\t2\tDAMAGED\tRefund\n"
MFN_ROW = "A2\t2026-01-02\tB123456789\tSKU2\t1\tDAMAGED\tRefund\n"


def test_merchant_report_uses_named_english_months_and_checks_calendar_and_scope():
    client = object.__new__(SPAPIClient)
    header = "Order ID\tOrder date\tReturn request date\tASIN\tMerchant SKU\tReturn quantity\tReturn Reason\tResolution\n"
    def parse(stamp):
        body = header + f"A1\t28-Nov-2026\t{stamp}\tB000123456\tTEST-01\t1\tDAMAGED\tRefund\n"
        return return_history._parse(client, "mfn", date(2026, 12, 1), date(2026, 12, 16), body.encode())
    for stamp in ("02-Dec-2026", "2-DEC-2026"):
        row, = parse(stamp)
        assert row["return_date"] == date(2026, 12, 2)
        assert row["quantity"] == 1 and row["reason"]
    for stamp in ("30-Nov-2026", "00-Dec-2026", "31-Feb-2026", "01-xxx-2026", "02-Dec-2026extra"):
        with pytest.raises(ValueError):
            parse(stamp)


@pytest.fixture
def setup(monkeypatch):
    account = SimpleNamespace(account_type=AccountType.SELLER, account_name="Seller IT", id=uuid4())
    service = DataExtractionService(AsyncMock())
    service._touch_sync = AsyncMock()
    service._upsert_return_record = AsyncMock()
    client = object.__new__(SPAPIClient)
    documents = {"fba": FBA + FBA_ROW, "mfn": MFN + MFN_ROW}
    requests = []

    def request(**params):
        requests.append(params)
        data = documents["fba" if params["report_type"] == return_history.REPORTS["fba"] else "mfn"]
        if isinstance(data, Exception):
            raise data
        return {"document": data}

    client.request_and_download_report = request
    service._create_sp_api_client = lambda *_: client
    evidence = AsyncMock()
    monkeypatch.setattr(return_history, "record_interval", evidence)
    return SimpleNamespace(service=service, client=client, account=account, documents=documents,
                           requests=requests, evidence=evidence)


@pytest.mark.asyncio
async def test_history_requests_full_days_for_both_channels_and_dedupes(setup):
    setup.documents["fba"] += FBA_ROW
    setup.documents["mfn"] += "A1\t2026-01-30\tB000123456\tSKU1\t2\tDAMAGED\tRefund\n"
    count = await setup.service.backfill_returns_history(setup.account, start_date=START, end_date=END)
    assert count == 2
    assert {req["report_type"] for req in setup.requests} == set(return_history.REPORTS.values())
    for request in setup.requests:
        assert request["start_date"].isoformat() == "2026-01-01T00:00:00+00:00"
        assert request["end_date"].isoformat() == "2026-01-30T23:59:59.999999+00:00"
    rows = [call.args[0] for call in setup.service._upsert_return_record.await_args_list]
    assert [(r["asin"], r["quantity"], r["reason"]) for r in rows] == [
        ("B000123456", 2, "Damaged"), ("B123456789", 1, "Damaged"),
    ]
    for channel in ("fba", "mfn"):
        setup.evidence.assert_any_await(setup.service.db, setup.account.id, channel, START, END + timedelta(days=1))
    setup.service.db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_header_only_reports_verify_empty_days_but_never_today(setup):
    setup.documents.update(fba=FBA, mfn=MFN)
    assert await setup.service.sync_returns(setup.account) == 0
    assert setup.evidence.await_count == 2
    now = datetime.now(timezone.utc).date()
    for channel in ("fba", "mfn"):
        setup.evidence.assert_any_await(setup.service.db, setup.account.id, channel, now - timedelta(days=30), now)


@pytest.mark.parametrize("bad", [
    AmazonAPIError("cancelled", error_code="REPORT_CANCELLED"), "", "Access denied",
    "return-date\tquantity\n", FBA + "malformed\n", FBA + FBA_ROW.replace("2026-01-30", "2026-02-01"),
    FBA + FBA_ROW.replace("2026-01-30", "2026-01-30BAD"), FBA + FBA_ROW.replace("2026-01-30", "invalid"), FBA + FBA_ROW.replace("\t2\t", "\t0\t"),
    FBA + FBA_ROW.replace("\t2\t", "\t1.5\t"), FBA + FBA_ROW + "bad row",
])
@pytest.mark.asyncio
async def test_invalid_fba_leaves_mfn_visible_without_proving_full_coverage(setup, bad):
    setup.documents["fba"] = bad
    with pytest.raises(AmazonAPIError, match="coverage is incomplete"):
        await setup.service.backfill_returns_history(setup.account, start_date=START, end_date=END)
    setup.evidence.assert_awaited_once_with(setup.service.db, setup.account.id, "mfn", START, END + timedelta(days=1))
    setup.service._upsert_return_record.assert_awaited_once()
    setup.service.db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_or_unpersisted_import_never_records_evidence(setup):
    setup.service._persist_return_rows = AsyncMock(return_value=1)
    with pytest.raises(AmazonAPIError, match="Incomplete return persistence"):
        await return_history.sync_window(setup.service, setup.account, setup.client, START, END)
    setup.evidence.assert_not_awaited()
    setup.documents.update(fba="", mfn=MFN + MFN_ROW.replace("\t1\t", "\t\t"))
    with pytest.raises(AmazonAPIError, match="No verifiable"):
        await return_history.sync_window(setup.service, setup.account, setup.client, START, END)
    setup.evidence.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_fba_and_empty_mfn_remain_unverified(setup):
    """The 16 December sync found no MFN rows after Amazon cancelled FBA."""
    setup.account.account_name = "Seller IT test"
    setup.documents.update(
        fba=AmazonAPIError("cancelled", error_code="REPORT_CANCELLED"), mfn=MFN,
    )
    count, complete = await return_history.sync_window(setup.service, setup.account, setup.client, START, END)
    assert count == 0 and not complete
    setup.evidence.assert_awaited_once_with(setup.service.db, setup.account.id, "mfn", START, END + timedelta(days=1))
    setup.service._upsert_return_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_conflicting_cross_channel_event_is_not_double_counted(setup):
    setup.documents["mfn"] += "A1\t2026-01-30\tB000123456\tSKU1\t2\tDAMAGED\tReplacement\n"
    with pytest.raises(AmazonAPIError, match="Overlapping"):
        await return_history.sync_window(setup.service, setup.account, setup.client, START, END)
    setup.evidence.assert_not_awaited()
    setup.service._upsert_return_record.assert_not_awaited()
