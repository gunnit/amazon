import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.amazon.sp_api_client import SPAPIClient
from app.core.exceptions import AmazonAPIError


def test_vendor_report_checks_original_id_without_requesting_or_waiting():
    client = object.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="M")
    client._reports_api = Mock(return_value=Mock())
    client._get_report_status = Mock(return_value={"reportId": "7", "reportType": "GET_VENDOR_SALES_REPORT",
                                                    "marketplaceIds": ["M"], "processingStatus": "IN_QUEUE"})
    assert client.check_vendor_sales_report("7", date(2026, 8, 1), date(2026, 8, 1), "SOURCING") is None
    client._get_report_status.assert_called_once_with(client._reports_api.return_value, "7")


def test_vendor_document_with_wrong_distributor_view_is_rejected():
    client = object.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id="M")
    client._reports_api = Mock()
    day = date(2026, 8, 1)
    client._get_report_status = Mock(return_value={"reportId": "7", "reportType": "GET_VENDOR_SALES_REPORT",
        "marketplaceIds": ["M"], "processingStatus": "DONE", "createdTime": "2026-08-03T00:00:00Z",
        "reportDocumentId": "document"})
    client._download_report_document = Mock(return_value={"reportSpecification": {"marketplaceIds": ["M"],
        "reportType": "GET_VENDOR_SALES_REPORT", "dataStartTime": str(day), "dataEndTime": str(day),
        "reportOptions": {"distributorView": "MANUFACTURING", "sellingProgram": "RETAIL", "reportPeriod": "DAY"}},
        "salesAggregate": [], "salesByAsin": []})
    with pytest.raises(AmazonAPIError, match="scope"):
        client.check_vendor_sales_report("7", day, day, "SOURCING")


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_receipts_outlive_rolled_window_preserve_other_view_and_are_idempotent():
    from app.models.amazon_account import AccountType, AmazonAccount
    from app.models.sales_data import SalesData
    from app.models.returns_data import ReturnData
    from app.models.user import Organization
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt
    from app.services.data_extraction import DataExtractionService, DAILY_TOTAL_ASIN

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    org_id = uuid4()
    day = date(2026, 8, 1)
    stamp = datetime(2026, 8, 3, 10, tzinfo=timezone.utc)
    ready = {}
    provider = Mock()
    provider.marketplace = SimpleNamespace(marketplace_id="market")
    provider.request_vendor_sales_report.side_effect = lambda start, end, view: view + "-test"
    provider.check_vendor_sales_report.side_effect = lambda rid, *_: ready.get(rid)
    try:
        async with factory() as db:
            db.add(Organization(id=org_id, name="Synthetic", slug=str(org_id)))
            account = AmazonAccount(organization_id=org_id, account_name="Example", marketplace_id="market",
                                    marketplace_country="IT", account_type=AccountType.VENDOR,
                                    sp_api_refresh_token_encrypted="configured")
            db.add(account)
            await db.commit()
            aid = account.id
            svc = DataExtractionService(db)
            with pytest.raises(AmazonAPIError, match="queued"):
                await svc._load_vendor_sales_document(provider, account, day, day, "MANUFACTURING", wait=False)

        # A separate worker can discover both accepted IDs before a single row exists.
        async with factory() as db:
            receipts = list((await db.scalars(select(Receipt).where(Receipt.account_id == aid))).all())
            assert {(r.distributor_view, r.marketplace_id, r.start_date, r.end_date, r.status) for r in receipts} == {
                (v, "market", day, day, "pending") for v in ("MANUFACTURING", "SOURCING")}
            account = await db.get(AmazonAccount, aid)
            svc = DataExtractionService(db)
            svc._create_sp_api_client = lambda *_: provider
            order = {"startDate": str(day), "endDate": str(day), "orderedUnits": 3,
                     "orderedRevenue": {"amount": 30, "currencyCode": "EUR"}}
            ready["MANUFACTURING-test"] = ({"salesAggregate": [dict(order, customerReturns=5)], "salesByAsin": [dict(order, asin="A", customerReturns=5)]}, stamp)
            shipped = {"startDate": str(day), "endDate": str(day), "shippedUnits": 0,
                       "shippedRevenue": {"amount": 0, "currencyCode": "EUR"}, "shippedCogs": {"amount": 0, "currencyCode": "EUR"}}
            ready["SOURCING-test"] = ({"salesAggregate": [shipped], "salesByAsin": [dict(shipped, asin="A", customerReturns=1)]}, stamp)
            await svc.resume_vendor_sales_reports(account)
            await svc.resume_vendor_sales_reports(account)
            assert all(r.status == "completed" for r in (await db.scalars(select(Receipt).where(Receipt.account_id == aid))))
            total = (await db.scalars(select(SalesData).where(SalesData.account_id == aid, SalesData.asin == DAILY_TOTAL_ASIN))).one()
            assert (total.units_ordered, total.shipped_units) == (3, 0)
            assert await db.scalar(select(ReturnData.quantity).where(ReturnData.account_id == aid)) == 5
            event = (await db.scalars(select(ReturnData).where(ReturnData.account_id == aid))).one()
            assert event.distributor_view == "MANUFACTURING"
            for receipt in receipts:
                await db.refresh(receipt)
                expected_returns = {str(day): 5} if receipt.distributor_view == "MANUFACTURING" else None
                assert receipt.applied_return_totals == expected_returns

            # The next date has a newer ordered source but no confirmed shipment.
            next_day = day + timedelta(days=1)
            manufacturing = Receipt(account_id=aid, marketplace_id="market", report_id="earlier-order",
                                    distributor_view="MANUFACTURING", report_period="DAY", start_date=next_day,
                                    end_date=next_day, requested_at=stamp, status="pending")
            db.add(manufacturing)
            await db.commit()
            order2 = dict(order, startDate=str(next_day), endDate=str(next_day))
            await svc._store_vendor_sales_documents(account, next_day, next_day, {
                "MANUFACTURING": (manufacturing, {"salesAggregate": [order2], "salesByAsin": [dict(order2, asin="A", customerReturns=7)]}, stamp),
            }, False)
            # The older sourcing-only view must fill genuine shipped zeroes while retaining those newer returns.
            stale = Receipt(account_id=aid, marketplace_id="market", report_id="stale-source",
                            distributor_view="SOURCING", report_period="DAY", start_date=next_day, end_date=next_day,
                            requested_at=stamp - timedelta(days=1), sourcing_only=True)
            db.add(stale)
            await db.commit()
            shipped2 = dict(shipped, startDate=str(next_day), endDate=str(next_day))
            ready["stale-source"] = ({"salesAggregate": [shipped2], "salesByAsin": [dict(shipped2, asin="A", customerReturns=0)]},
                                     stamp - timedelta(days=1))
            await svc.resume_vendor_sales_reports(account)
            assert await db.scalar(select(ReturnData.quantity).where(ReturnData.account_id == aid, ReturnData.return_date == next_day)) == 7
            assert await db.scalar(select(SalesData.shipped_units).where(SalesData.account_id == aid, SalesData.date == next_day,
                                                                         SalesData.asin == DAILY_TOTAL_ASIN)) == 0
            assert await svc.resume_vendor_sales_reports(account) == 0
            # A recovered MANUFACTURING request already has a verified older-day companion for this range.
            delayed = Receipt(account_id=aid, marketplace_id="market", report_id="delayed-order",
                              distributor_view="MANUFACTURING", report_period="DAY", start_date=next_day,
                              end_date=next_day, requested_at=stamp, status="pending")
            db.add(delayed)
            await db.commit()
            await svc.resume_vendor_sales_reports(account)
            assert provider.request_vendor_sales_report.call_count == 2

            next_source_day = next_day + timedelta(days=1)
            zero_day = next_source_day + timedelta(days=1)
            source = Receipt(account_id=aid, marketplace_id="market", report_id="source-only",
                             distributor_view="SOURCING", report_period="DAY", start_date=next_source_day,
                             end_date=zero_day, requested_at=stamp, sourcing_only=True)
            db.add(source)
            await db.flush()
            one = dict(shipped, startDate=str(next_source_day), endDate=str(next_source_day))
            zero = dict(shipped, startDate=str(zero_day), endDate=str(zero_day))
            report = {"salesAggregate": [dict(one, customerReturns=7), dict(zero, customerReturns=0)],
                      "salesByAsin": [dict(one, asin="A", customerReturns=2), dict(one, asin="B")]}
            await svc._store_vendor_sales_documents(account, next_source_day, zero_day,
                                                     {"SOURCING": (source, report, stamp)}, True)
            assert source.applied_returns == {str(next_source_day): ["A"]}
            assert source.applied_return_totals == {str(next_source_day): 7, str(zero_day): 0}
            sourced = (await db.scalars(select(ReturnData).where(ReturnData.account_id == aid,
                                        ReturnData.return_date == next_source_day))).one()
            assert (sourced.distributor_view, sourced.quantity) == ("SOURCING", 2)

            # A delayed ordered report cannot restore positives after a newer account zero.
            previous = stamp - timedelta(hours=1)
            stale_order = Receipt(account_id=aid, marketplace_id="market", report_id="stale-order",
                                  distributor_view="MANUFACTURING", report_period="DAY", start_date=zero_day,
                                  end_date=zero_day, requested_at=previous)
            db.add(stale_order)
            await db.flush()
            order_zero_day = dict(order, startDate=str(zero_day), endDate=str(zero_day), customerReturns=5)
            await svc._store_vendor_sales_documents(account, zero_day, zero_day, {"MANUFACTURING": (
                stale_order, {"salesAggregate": [order_zero_day], "salesByAsin": [dict(order_zero_day, asin="A")]}, previous,
            )}, False)
            assert stale_order.applied_return_totals == {}
            assert stale_order.applied_returns == {}
            assert await db.scalar(select(ReturnData.id).where(ReturnData.account_id == aid, ReturnData.return_date == zero_day)) is None

            for offset, sequence in enumerate((("old", "new"), ("new", "old")), 1):
                overlap = zero_day + timedelta(days=offset)
                for version in sequence:
                    capture = stamp + timedelta(hours=version == "new")
                    rec = Receipt(account_id=aid, marketplace_id="market", report_id=f"order-{offset}-{version}",
                                  distributor_view="MANUFACTURING", report_period="DAY", start_date=overlap,
                                  end_date=overlap, requested_at=capture)
                    db.add(rec)
                    await db.flush()
                    observation = dict(order, startDate=str(overlap), endDate=str(overlap))
                    if version == "old":
                        observation["customerReturns"] = 2
                    else:
                        observation["orderedUnits"] = 17
                    document = {"salesAggregate": [observation], "salesByAsin": [dict(observation, asin="A")]}
                    await svc._store_vendor_sales_documents(account, overlap, overlap, {
                        "MANUFACTURING": (rec, document, capture)}, False)
                    if version == "old":
                        assert rec.applied_return_totals == {str(overlap): 2}
                        assert rec.applied_returns == {str(overlap): ["A"]}
                assert await db.scalar(select(ReturnData.quantity).where(
                    ReturnData.account_id == aid, ReturnData.return_date == overlap)) == 2
                assert await db.scalar(select(SalesData.units_ordered).where(
                    SalesData.account_id == aid, SalesData.date == overlap, SalesData.asin == DAILY_TOTAL_ASIN)) == 17

            # A reconstructed return-only report cannot satisfy a new sales request.
            from app.services.return_metrics import return_period_metrics
            from app.services.vendor_sales_receipts import VendorSalesReceipts

            history_day = zero_day + timedelta(days=7)
            journal = VendorSalesReceipts(svc)
            historical = Receipt(account_id=aid, marketplace_id="market", report_id="authenticated-returns",
                distributor_view="SOURCING", report_period="DAY", start_date=history_day, end_date=history_day,
                requested_at=stamp, status="returns_only", sourcing_only=True, applied_dates=[],
                applied_returns={}, applied_return_totals={str(history_day): 0})
            db.add(historical)
            await db.commit()
            provider.request_vendor_sales_report.side_effect = lambda *args: "normal-sales-request"
            sale_receipt = await journal._register(provider, account, history_day, history_day, "SOURCING",
                                                  only_if_missing=True)
            assert sale_receipt.report_id == "normal-sales-request"
            assert (await journal._register(provider, account, history_day, history_day, "SOURCING",
                                            only_if_missing=True)).id == sale_receipt.id
            assert await journal._sourcing_policy(sale_receipt) is False
            result = await return_period_metrics(db, [aid], history_day, history_day, include_denominator=False)
            assert (result.total_returns, result.coverage) == (0, "full")
            older = dict(shipped, startDate=str(history_day), endDate=str(history_day), customerReturns=3,
                         shippedUnits=5)
            await svc._store_vendor_sales_documents(account, history_day, history_day, {"SOURCING": (
                sale_receipt, {"salesAggregate": [older], "salesByAsin": [dict(older, asin="A")]},
                stamp - timedelta(hours=1))}, True)
            assert sale_receipt.applied_dates == [str(history_day)]
            assert sale_receipt.applied_return_totals == {}
            assert await db.scalar(select(SalesData.shipped_units).where(
                SalesData.account_id == aid, SalesData.date == history_day, SalesData.asin == DAILY_TOTAL_ASIN)) == 5
            assert await db.scalar(select(ReturnData.id).where(
                ReturnData.account_id == aid, ReturnData.return_date == history_day)) is None

            # Amazon can reissue an existing immutable provider ID. Reuse its
            # journal and preserve proven returns throughout polling and retries.
            retry_day = history_day + timedelta(days=1)
            retry = Receipt(account_id=aid, marketplace_id="market", report_id="same-amazon-id",
                distributor_view="SOURCING", report_period="DAY", start_date=retry_day, end_date=retry_day,
                requested_at=stamp, status="returns_only", sourcing_only=True, applied_dates=[],
                applied_returns={}, applied_return_totals={str(retry_day): 0})
            db.add(retry)
            await db.commit()
            provider.request_vendor_sales_report.side_effect = lambda *args: retry.report_id
            queued = await journal._register(provider, account, retry_day, retry_day, "SOURCING")
            assert (queued.id, queued.status, queued.requested_at) == (retry.id, "return_retry", stamp)
            from app.services.extraction_runner import list_pending_vendor_sales_account_ids
            assert aid in await list_pending_vendor_sales_account_ids(db)
            assert (await return_period_metrics(db, [aid], retry_day, retry_day,
                                                include_denominator=False)).total_returns == 0
            assert await svc.resume_vendor_sales_reports(account) == 0
            observation = dict(shipped, startDate=str(retry_day), endDate=str(retry_day), customerReturns=0)
            ready[retry.report_id] = ({"salesAggregate": [observation],
                                       "salesByAsin": [dict(observation, asin="A")]}, stamp)
            assert await svc.resume_vendor_sales_reports(account) >= 1
            await db.refresh(retry)
            assert (retry.status, retry.applied_dates, retry.applied_return_totals) == (
                "completed", [str(retry_day)], {str(retry_day): 0})
    finally:
        async with factory() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
        await engine.dispose()
