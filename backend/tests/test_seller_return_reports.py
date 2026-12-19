"""Replay the cancellation + long-running MFN incident without network access."""
import gzip
import os
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.amazon.sp_api_client import SPAPIClient
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType
from app.services import return_history, seller_return_reports
from app.services.data_extraction import DataExtractionService
from app.services.seller_return_reports import REPORTS, SellerReturnReports

START = date(2026, 1, 1)
END = date(2026, 1, 30)
MARKET = "APJ6JRA9NG5V4"
MFN = "order-id\treturn-request-date\tasin\tmerchant-sku\treturn-quantity\treturn-reason\tresolution\n"
ROW = "A2\t2026-01-02\tB123456789\tSKU2\t1\tDAMAGED\tRefund\n"
FBA = "return-date\torder-id\tasin\tsku\tquantity\treason\tstatus\n"


def report(source, status, first=START, last=END, **overrides):
    return {
        "reportId": "id-" + source, "reportType": REPORTS[source],
        "marketplaceIds": [MARKET], "createdTime": "2026-01-31T02:05:42Z",
        "dataStartTime": f"{first}T00:00:00Z", "dataEndTime": f"{last}T23:59:59Z",
        "processingStatus": status,
        **({"reportDocumentId": source} if status == "DONE" else {}), **overrides,
    }


@pytest.fixture
def context(monkeypatch):
    client = object.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id=MARKET)
    client.account_type = "seller"
    account = SimpleNamespace(account_type=AccountType.SELLER, id=uuid4(), account_name="Seller",
                              marketplace_id=MARKET, organization_id=uuid4(), sp_api_refresh_token_encrypted="fixture")
    reports = [report("fba", "CANCELLED")]
    api = Mock()
    api.get_reports.return_value = SimpleNamespace(payload={"reports": reports})
    client._reports_api = lambda: api
    client._get_report_status = Mock(return_value=report("mfn", "IN_PROGRESS"))
    client._create_report_request = Mock(return_value={"reportId": "id-mfn"})
    download = Mock(side_effect=lambda _, doc: {"mfn": MFN + ROW, "fba": FBA}[doc])
    monkeypatch.setattr(seller_return_reports, "_download", download)
    db = AsyncMock()
    db.scalars.return_value = []
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: client
    service._upsert_return_record = AsyncMock()
    evidence = AsyncMock()
    monkeypatch.setattr(return_history, "record_interval", evidence)
    monkeypatch.setattr(seller_return_reports, "sleep", Mock())
    return SimpleNamespace(service=service, client=client, account=account, api=api,
                           reports=reports, evidence=evidence, download=download)


async def sync(ctx, daily=False):
    return await return_history.sync_window(ctx.service, ctx.account, ctx.client, START, END, daily=daily)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["CANCELLED", "FATAL"])
async def test_failed_duplicate_does_not_hide_completed_channel_report(context, status):
    context.reports[:] = [
        report("fba", status, reportId="duplicate", createdTime="2026-01-31T04:00:00Z"),
        report("fba", "DONE", marketplaceIds=["other"], reportDocumentId="wrong",
               createdTime="2026-01-31T03:00:00Z"),
        report("fba", "DONE"),
        report("mfn", "DONE"),
    ]
    assert await sync(context) == (1, True)
    context.client._create_report_request.assert_not_called()
    assert [call.args[1] for call in context.download.call_args_list] == ["fba", "mfn"]
    assert context.evidence.await_count == 2


@pytest.mark.asyncio
async def test_timed_out_mfn_resumes_on_next_run_without_resubmitting(context):
    with pytest.raises(AmazonAPIError, match="pending"):
        await sync(context)
    assert context.client._get_report_status.call_count == 2
    context.evidence.assert_not_awaited()
    context.reports.append(report("mfn", "IN_PROGRESS"))
    context.client._get_report_status.return_value = report("mfn", "DONE")
    assert await sync(context) == (1, False)
    context.client._create_report_request.assert_called_once()
    assert context.client._create_report_request.call_args.kwargs["reportType"] == REPORTS["mfn"]
    context.evidence.assert_awaited_once_with(context.service.db, context.account.id, "mfn",
                                              START, END + timedelta(days=1))
    context.service._upsert_return_record.assert_awaited_once()


@pytest.mark.asyncio
async def test_completed_legacy_sixty_day_document_is_filtered_to_requested_window(context):
    context.reports.append(report("mfn", "DONE", first=START - timedelta(days=30),
                                  dataEndTime="2026-01-31T00:00:00+00:00"))
    context.download.side_effect = None
    context.download.return_value = MFN + ROW + ROW.replace("2026-01-02", "2025-12-25")
    assert await sync(context) == (1, False)
    context.client._create_report_request.assert_not_called()
    context.client._get_report_status.assert_not_called()
    assert context.service._upsert_return_record.await_args.args[0]["return_date"] == date(2026, 1, 2)


@pytest.mark.asyncio
async def test_pending_legacy_report_is_reused_and_stays_with_its_account(context):
    earlier = START - timedelta(days=30)
    context.reports.append(report("mfn", "IN_PROGRESS", first=earlier))
    context.client._get_report_status.return_value = report("mfn", "DONE", first=earlier)
    assert await sync(context) == (1, False)
    context.client._create_report_request.assert_not_called()
    queue = SellerReturnReports(context.client, context.account)
    context.account.id = uuid4()
    with pytest.raises(AmazonAPIError, match="queue mismatch"):
        await return_history.sync_window(context.service, context.account, context.client, START, END, queue=queue)


@pytest.mark.asyncio
async def test_rollover_records_only_prior_verified_days(context):
    yesterday = timedelta(days=1)
    context.reports.append(report("mfn", "DONE", START - yesterday, END - yesterday))
    assert await sync(context, daily=True) == (1, False)
    context.evidence.assert_awaited_once_with(context.service.db, context.account.id, "mfn", START - yesterday, END)
    context.client._create_report_request.assert_called_once()


@pytest.mark.parametrize("bad", [
    {"reportId": "other-id"}, {"marketplaceIds": ["other"]}, {"reportType": REPORTS["fba"]},
    {"dataStartTime": "2026-01-01T04:00:00Z"}, {"dataEndTime": "2026-01-30T12:00:00Z"},
    {"dataEndTime": "2026-01-31T23:59:59Z"}, {"dataStartTime": None},
])
@pytest.mark.asyncio
async def test_wrong_report_cannot_prove_coverage(context, bad):
    context.client._get_report_status.return_value = report("mfn", "DONE", **bad)
    with pytest.raises(AmazonAPIError, match="No verifiable"):
        await sync(context)
    context.download.assert_not_called()
    context.evidence.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_listing_does_not_duplicate_requests(context):
    context.api.get_reports.return_value.next_token = "more"
    with pytest.raises(AmazonAPIError, match="queue unavailable"):
        await sync(context)
    context.client._create_report_request.assert_not_called()


@pytest.mark.asyncio
async def test_prior_event_with_changed_disposition_is_not_duplicated(context):
    context.reports.append(report("mfn", "DONE"))
    context.service.db.scalars.return_value = [SimpleNamespace(
        return_date=date(2026, 1, 2), amazon_order_id="A2", asin="B123456789", sku="SKU2",
        reason="Damaged", disposition="Pending", detailed_disposition=None,
    )]
    with pytest.raises(AmazonAPIError, match="Conflicting"):
        await sync(context)
    context.evidence.assert_not_awaited()
    context.service._upsert_return_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_empty_requires_both_reports(context):
    today = datetime.now(timezone.utc).date()
    first, last = today - timedelta(days=30), today - timedelta(days=1)
    context.reports[:] = [report("fba", "CANCELLED", first, last), report("mfn", "DONE", first, last)]
    context.download.side_effect = lambda _, source: MFN if source == "mfn" else FBA
    assert await context.service.sync_returns(context.account) == 0
    assert context.service.seller_returns_partial
    context.reports[0] = report("fba", "DONE", first, last)
    assert await context.service.sync_returns(context.account) == 0
    assert not context.service.seller_returns_partial


def test_seller_must_match_marketplace(context):
    context.account.marketplace_id = "other"
    with pytest.raises(AmazonAPIError, match="marketplace mismatch"):
        SellerReturnReports(context.client, context.account)
    context.api.get_reports.assert_not_called()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
@pytest.mark.asyncio
async def test_cli_scoped_rerun_dedupes_and_never_certifies_cancelled_fba(context, monkeypatch):
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AmazonAccount
    from app.models.returns_data import ReturnData
    from app.models.user import Organization
    from app.services.history_evidence import HistoryEvidence, record_interval, seller_return_days
    from scripts import repair_seller_returns as cli

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with engine.connect() as conn:
            await conn.begin()
            sessions = async_sessionmaker(conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(cli, "AsyncSessionLocal", sessions)
            monkeypatch.setattr(DataExtractionService, "_create_sp_api_client", lambda *_: context.client)
            monkeypatch.setattr(return_history, "record_interval", record_interval)
            context.reports.append(report("mfn", "DONE"))
            org = Organization(name="Test", slug=uuid4().hex)
            async with sessions() as db:
                db.add(org)
                await db.flush()
                seller = AmazonAccount(
                    account_name="Seller", account_type=AccountType.SELLER, organization_id=org.id,
                    marketplace_id=MARKET, marketplace_country="IT", sp_api_refresh_token_encrypted="fixture",
                )
                db.add(seller)
                await db.commit()
            args = SimpleNamespace(organization=uuid4(), account=[seller.id], end=END, days=30,
                                   apply=False, retries=0)
            with pytest.raises(ValueError, match="No matching"):
                await cli.run(args)
            context.api.get_reports.assert_not_called()
            args.organization = org.id
            assert await cli.run(args) == 0
            context.download.assert_not_called()
            args.apply = True
            assert await cli.run(args) == 2
            assert await cli.run(args) == 2
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(ReturnData).where(
                    ReturnData.account_id == seller.id)) == 1
                assert list(await db.scalars(select(HistoryEvidence.source).where(
                    HistoryEvidence.account_id == seller.id))) == ["mfn"]
                assert not await seller_return_days(db, [seller.id], START, END)
            context.reports[0] = report("fba", "DONE")
            assert await cli.run(args) == 0
            async with sessions() as db:
                assert len(await seller_return_days(db, [seller.id], START, END)) == 30
            await conn.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_offset_at_utc_report_boundary_is_attached_to_the_correct_day(context):
    context.reports.append(report("mfn", "DONE"))
    context.download.side_effect = None
    context.download.return_value = MFN + ROW.replace("2026-01-02", "2026-01-31T00:15:00+01:00")
    assert await sync(context) == (1, False)
    assert context.service._upsert_return_record.await_args.args[0]["return_date"] == END


def test_document_get_has_deadline_and_checks_decompressed_length(monkeypatch):
    api = Mock()
    url = "https://example.invalid/signed"
    api.get_report_document.return_value.payload = {"url": url, "compressionAlgorithm": "GZIP"}
    response = Mock(status_code=200, headers={})
    response.raw.stream.return_value = [gzip.compress((MFN + ROW).encode())]
    request = Mock(return_value=nullcontext(response))
    monkeypatch.setattr("requests.get", request)
    assert seller_return_reports._download(api, "doc") == (MFN + ROW).encode()
    api.get_report_document.assert_called_once_with("doc")
    assert request.call_args.kwargs["timeout"] == (5, 20)
    assert request.call_args.kwargs["stream"]
    assert not request.call_args.kwargs["allow_redirects"]
    monkeypatch.setattr(seller_return_reports, "MAX_DOCUMENT", 256)
    response.raw.stream.return_value = [gzip.compress(b"a" * 257)]
    with pytest.raises(AmazonAPIError, match="unavailable"):
        seller_return_reports._download(api, "doc")
    response.raw.stream.return_value = [gzip.compress(MFN.encode())]
    response.headers = {"content-length": 200}
    with pytest.raises(AmazonAPIError, match="unavailable"):
        seller_return_reports._download(api, "doc")
    request.side_effect = TimeoutError(url)
    with pytest.raises(AmazonAPIError) as err:
        seller_return_reports._download(api, "doc")
    assert url not in str(err.value)
