"""Regression checks for Seller corrections and partial Vendor daily reports."""
import os
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData, SellerAsinPeriod
from app.models.user import Organization
from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt
from app.services.data_extraction import DAILY_TOTAL_ASIN, DataExtractionService, VENDOR_REPORT_LAG_DAYS
from app.services.extraction_runner import _refresh_recent_seller_sales, _repair_sales_gaps_one
from app.services.seller_product_reports import current_seller_day, exact_seller_periods, export_product_source


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]


@pytest_asyncio.fixture
async def scope():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid4().hex
    org = Organization(name=tag, slug=tag)
    try:
        async with factory() as db:
            db.add(org)
            await db.flush()
            account = AmazonAccount(
                organization_id=org.id, account_type=AccountType.SELLER, account_name=tag,
                marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT", sp_api_refresh_token_encrypted="synthetic",
            )
            db.add(account)
            await db.commit()
            yield db, account, factory
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(Organization).where(Organization.slug == tag))
            await cleanup.commit()
        await engine.dispose()


async def test_search_orders_replay_replaces_own_lines_and_never_moves_an_order(scope):
    from decimal import Decimal

    from app.core.amazon.seller_orders import normalize_order
    from app.models.order import Order, OrderItem

    db, account, _ = scope
    service = DataExtractionService(db)
    other = AmazonAccount(organization_id=account.organization_id, account_type=AccountType.SELLER,
                          account_name="other", marketplace_id=account.marketplace_id, marketplace_country="IT")
    db.add(other)
    await db.flush()
    raw = {
        "orderId": uuid4().hex, "createdTime": "2026-11-21T10:15:00Z",
        "salesChannel": {"marketplaceId": account.marketplace_id},
        "fulfillment": {"fulfillmentStatus": "SHIPPED", "fulfilledBy": "MERCHANT"},
        "proceeds": {"grandTotal": {"currencyCode": "EUR", "amount": "34.50"}},
        "orderItems": [{"quantityOrdered": 2, "product": {"asin": "B0TEST0001"}, "proceeds": {
            "breakdowns": [{"type": "ITEM", "subtotal": {"currencyCode": "EUR", "amount": "31.20"}}],
        }}],
    }
    order = normalize_order(raw, account.marketplace_id, status_only=False)
    assert await service._persist_orders(account, [order]) == (1, 1)
    assert await service._persist_orders(account, [order]) == (1, 1)
    with pytest.raises(AmazonAPIError, match="identity conflict"):
        await service._persist_orders(other, [order])
    raw["fulfillment"]["fulfillmentStatus"] = "CANCELLED"
    await service._refresh_order_statuses(account, [normalize_order(raw, account.marketplace_id, status_only=True)])
    header, item = (await db.execute(select(Order, OrderItem).join(OrderItem).where(
        Order.amazon_order_id == raw["orderId"]
    ))).one()
    assert header.account_id == account.id and header.order_status == "Canceled"
    assert header.number_of_items == item.quantity == 2
    assert header.fulfillment_channel == "MFN" and header.currency == "EUR"
    assert header.order_total == Decimal("34.50") and item.item_price == Decimal("31.20")


def _report(day, units, orders=1, child=True):
    values = {"unitsOrdered": units, "totalOrderItems": orders,
              "orderedProductSales": {"amount": 10 * units, "currencyCode": "EUR"}}
    return {
        "by_date": [{"date": day.isoformat(), "salesByDate": values}],
        "by_asin": [{"childAsin": "B0EXAMPLE1", "salesByAsin": values}] if child else [],
    }


@pytest.mark.parametrize("revised_units,revised_orders", [(5, 1), (3, 2)])
async def test_seller_revision_keeps_evidence_without_counting_stale_detail(scope, revised_units, revised_orders):
    db, account, _ = scope
    service = DataExtractionService(db)
    day = date.today() - timedelta(days=5)
    earlier = day - timedelta(days=1)
    report = _report(day, 3)
    service._create_sp_api_client = lambda *_: SimpleNamespace(get_sales_report=lambda *_: report)
    await service.sync_sales_data(account, None, day, day)
    await service.sync_sales_data(account, None, earlier, day)
    same = (SalesData.account_id == account.id, SalesData.date == day)
    marker = (*same, SalesData.asin == DAILY_TOTAL_ASIN)
    original = await db.scalar(select(SalesData.asin_report_at).where(*marker))
    assert original
    periods = exact_seller_periods([account.id], earlier, day)
    assert await db.scalar(select(periods.c.account_id)) == account.id

    malformed = _report(day, 7)
    del malformed["by_date"][0]["salesByDate"]["totalOrderItems"]
    report = malformed
    with pytest.raises(AmazonAPIError, match="Incomplete Seller"):
        await service.sync_sales_data(account, None, earlier, day)
    assert await db.scalar(select(SalesData.units_ordered).where(*marker)) == 3
    assert await db.scalar(select(current_seller_day(SalesData)).where(*marker))

    report = _report(day, revised_units, revised_orders, child=False)
    await service.sync_sales_data(account, None, earlier, day)
    with pytest.raises(AmazonAPIError, match="Incomplete child-ASIN"):
        await service.sync_sales_data(account, None, day, day)
    await service.rebuild_asin_sales_from_orders(account, earlier, day)
    assert await db.scalar(select(SalesData.asin_report_at).where(*marker)) == original
    assert not await db.scalar(select(current_seller_day(SalesData)).where(*marker))
    invalid = _report(day, revised_units, revised_orders)
    invalid["by_asin"][0]["salesByAsin"] = dict(invalid["by_asin"][0]["salesByAsin"], totalOrderItems=9)
    report = invalid
    with pytest.raises(AmazonAPIError, match="Incomplete child-ASIN"):
        await service.sync_sales_data(account, None, day, day)
    assert await db.scalar(select(SalesData.units_ordered).where(*same, SalesData.asin == "B0EXAMPLE1")) == 3
    assert await db.scalar(select(periods.c.account_id)) is None
    assert await db.scalar(select(SellerAsinPeriod.account_id).where(SellerAsinPeriod.account_id == account.id))
    export = await export_product_source(db, [account.id], earlier, day)
    assert await db.scalar(select(export.c.data_source)) == "seller_provisional"
    report = _report(day, revised_units, revised_orders)
    await service.sync_sales_data(account, None, day, day)
    assert await db.scalar(select(current_seller_day(SalesData)).where(*marker))
    assert await db.scalar(select(periods.c.account_id)) is None
    assert await db.scalar(select(SalesData.units_ordered).where(*same, SalesData.asin == "B0EXAMPLE1")) == revised_units
    await service.sync_sales_data(account, None, earlier, day)
    assert await db.scalar(select(periods.c.account_id)) == account.id


async def test_slower_seller_reply_does_not_replace_newer_correction(scope):
    db, account, _ = scope
    day = date.today() - timedelta(days=8)
    db.add_all([
        SalesData(account_id=account.id, date=day, asin=DAILY_TOTAL_ASIN, units_ordered=6,
                  asin_revision_at=datetime.now(timezone.utc) + timedelta(minutes=5)),
        SalesData(account_id=account.id, date=day, asin="B0PREVIOUS", units_ordered=4),
    ])
    await db.flush()
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: SimpleNamespace(get_sales_report=lambda *_: _report(day, 3))
    assert await service.sync_sales_data(account, None, day, day) == 0
    rows = (await db.execute(select(SalesData.asin, SalesData.units_ordered).where(
        SalesData.account_id == account.id, SalesData.date == day
    ))).all()
    assert dict(rows) == {DAILY_TOTAL_ASIN: 6, "B0PREVIOUS": 4}


async def test_legacy_backdated_marker_is_not_proof_and_is_retried_first(scope, monkeypatch):
    db, account, factory = scope
    day = date.today() - timedelta(days=5)
    db.add_all([
        SalesData(account_id=account.id, date=day, asin=DAILY_TOTAL_ASIN),
        SalesData(account_id=account.id, date=day + timedelta(days=1), asin=DAILY_TOTAL_ASIN),
    ])
    marker = (SalesData.account_id == account.id, SalesData.date == day)
    await db.execute(update(SalesData).where(*marker).values(asin_report_at=SalesData.date))
    await db.commit()
    assert not await db.scalar(select(current_seller_day(SalesData)).where(*marker))
    refresh = AsyncMock(return_value=1)
    monkeypatch.setattr(DataExtractionService, "sync_sales_data", refresh)
    assert await _refresh_recent_seller_sales(account.id, factory) == 2
    assert refresh.await_args.args[-2:] == (day, day)


async def test_failed_seller_correction_gives_next_refresh_to_another_day(scope, monkeypatch):
    db, account, factory = scope
    revised = date.today() - timedelta(days=7)
    newer = revised + timedelta(days=1)
    db.add_all([
        SalesData(account_id=account.id, date=revised, asin=DAILY_TOTAL_ASIN, units_ordered=5,
                  asin_report_at=datetime.now(timezone.utc) - timedelta(days=3),
                  asin_revision_at=datetime.now(timezone.utc) - timedelta(hours=2)),
        SalesData(account_id=account.id, date=revised, asin="B0PREVIOUS", units_ordered=3),
        SalesData(account_id=account.id, date=newer, asin=DAILY_TOTAL_ASIN, units_ordered=1),
    ])
    await db.commit()
    requests = []

    def report(start, end):
        requests.append((start, end))
        if start != end:
            return {"by_date": [], "by_asin": []}
        if start == revised:
            return _report(revised, 5, child=False)
        return _report(newer, 1)

    monkeypatch.setattr(DataExtractionService, "_create_sp_api_client",
                        lambda *_: SimpleNamespace(get_sales_report=report))
    for _ in range(3):
        await _refresh_recent_seller_sales(account.id, factory)
    assert len(requests) == 6  # one rolling request plus one daily request per pass
    assert [first for first, last in requests if first == last] == [revised, newer, revised]
    assert await db.scalar(select(SalesData.units_ordered).where(
        SalesData.account_id == account.id, SalesData.date == revised, SalesData.asin == "B0PREVIOUS",
    )) == 3
    assert list(await db.scalars(select(SalesData.date).where(
        SalesData.account_id == account.id, SalesData.asin == DAILY_TOTAL_ASIN, current_seller_day(SalesData),
    ))) == [newer]


@pytest.mark.parametrize("bad_asin", [DAILY_TOTAL_ASIN, " B0INVALID ", 123, "X" * 21])
async def test_invalid_vendor_child_cannot_replace_stored_daily_total(scope, bad_asin):
    db, account, _ = scope
    account.account_type = AccountType.VENDOR
    day = date.today() - timedelta(days=9)
    db.add_all([
        SalesData(account_id=account.id, date=day, asin=asin, shipped_units=7, shipped_revenue=70)
        for asin in [DAILY_TOTAL_ASIN, "B0PREVIOUS"]
    ])
    await db.commit()

    def row(units):
        return {"startDate": str(day), "endDate": str(day), "shippedUnits": units,
                "shippedRevenue": {"amount": 10 * units, "currencyCode": "EUR"},
                "shippedCogs": {"amount": 4 * units, "currencyCode": "EUR"}}

    document = {"salesAggregate": [row(3)],
                "salesByAsin": [dict(row(1), asin=bad_asin), dict(row(2), asin="B0OTHER")]}
    service = DataExtractionService(db)
    assert await service._store_vendor_sales_documents(
        account, day, day, {"SOURCING": (None, document, None)}, True,
    ) == (0, False)
    rows = (await db.execute(select(SalesData.asin, SalesData.shipped_units).where(
        SalesData.account_id == account.id, SalesData.date == day
    ))).all()
    assert dict(rows) == {DAILY_TOTAL_ASIN: 7, "B0PREVIOUS": 7}


async def test_vendor_backfill_stops_at_marketplace_rejection_and_flags_remaining_windows(scope, monkeypatch):
    from app.services import data_extraction

    db, account, _ = scope
    account.account_type = AccountType.VENDOR
    await db.commit()
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: object()
    service._load_vendor_sales_document = AsyncMock(side_effect=AmazonAPIError(
        "Wrong marketplace", error_code=data_extraction.VENDOR_MARKETPLACE_MISMATCH,
    ))
    sleep = AsyncMock()
    monkeypatch.setattr(data_extraction.asyncio, "sleep", sleep)
    start = date(2026, 1, 1)
    assert await service.backfill_vendor_sales_data(
        account, start_date=start, end_date=start + timedelta(days=45),
    ) == 0
    assert service.backfill_windows_skipped == 4
    assert service._load_vendor_sales_document.await_count == 1
    sleep.assert_not_awaited()


async def test_vendor_partial_backfill_counts_unique_written_rows_across_retries(scope, monkeypatch):
    from app.services import data_extraction

    db, account, _ = scope
    account.account_type = AccountType.VENDOR
    await db.commit()
    service = DataExtractionService(db)
    service._create_sp_api_client = lambda *_: object()
    monkeypatch.setattr(data_extraction.asyncio, "sleep", AsyncMock())
    start = date(2026, 1, 1)

    def report(day, asin, units):
        row = {"startDate": str(day), "endDate": str(day), "orderedUnits": units,
               "orderedRevenue": {"amount": 10 * units, "currencyCode": "EUR"}}
        return None, {"salesAggregate": [row], "salesByAsin": [dict(row, asin=asin)]}, None

    service._load_vendor_sales_document = AsyncMock(side_effect=[
        report(start, "A", 3), AmazonAPIError("Still processing", error_code="VENDOR_REPORT_PENDING"),
        report(start, "B", 2), AmazonAPIError("Still processing", error_code="VENDOR_REPORT_PENDING"),
    ])
    count = await service.backfill_vendor_sales_data(account, start_date=start, end_date=start)
    assert service.backfill_windows_skipped == 1
    assert count == 3  # sentinel was written twice
    rows = (await db.execute(select(SalesData.asin, SalesData.units_ordered).where(
        SalesData.account_id == account.id, SalesData.date == start,
    ))).all()
    assert dict(rows) == {DAILY_TOTAL_ASIN: 2, "A": 0, "B": 2}


async def test_vendor_repairs_missing_shipments_not_zero_or_pending_and_retries_after_cooldown(scope, monkeypatch):
    db, account, factory = scope
    account.account_type = AccountType.VENDOR
    end = date.today() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    dates = [end - timedelta(days=i) for i in range(13)]
    for i, day in enumerate(dates):
        if i == 6:
            continue
        db.add(SalesData(account_id=account.id, date=day, asin=DAILY_TOTAL_ASIN,
                         ordered_product_sales=50, units_ordered=5,
                         shipped_revenue=None if i in (0, 4, 8, 10) else 0,
                         shipped_units=None if i in (2, 4, 8, 10) else 0))
    for i, status, market, age in [(4, "pending", account.marketplace_id, 0), (8, "failed", account.marketplace_id, 1),
                                  (10, "failed", account.marketplace_id, 8), (2, "pending", "other", 0)]:
        db.add(Receipt(account_id=account.id, marketplace_id=market, distributor_view="SOURCING",
                       report_id=str(i), start_date=dates[i], end_date=dates[i], status=status,
                       requested_at=datetime.now(timezone.utc) - timedelta(days=age)))
    await db.commit()
    submit = AsyncMock(return_value=1)
    monkeypatch.setattr(DataExtractionService, "sync_vendor_sales_data", submit)
    assert await _repair_sales_gaps_one(account.id, factory) == 4
    assert [call.kwargs for call in submit.await_args_list] == [
        {"start_date": dates[i], "end_date": dates[i], "wait_for_reports": False} for i in (0, 2, 6, 10)
    ]


@pytest.mark.parametrize("sourcing_only", [False, True])
async def test_recovered_vendor_warning_requires_this_sync_and_all_shipments(scope, sourcing_only):
    from app.models.amazon_account import SyncStatus
    from app.services.data_extraction import VENDOR_PENDING_MESSAGE, VENDOR_SYNC_DEFAULT_DAYS, _day_windows
    from app.services.vendor_sales_receipts import reconcile_pending_vendor_warning

    db, account, _ = scope
    started = datetime.now(timezone.utc) - timedelta(days=2)
    finished = started + timedelta(minutes=3)
    account.account_type = AccountType.VENDOR
    account.sync_status = SyncStatus.SUCCESS
    account.last_sync_started_at = started
    account.last_sync_at = account.last_sync_succeeded_at = finished
    account.sync_error_kind = "warning"
    account.sync_error_message = VENDOR_PENDING_MESSAGE
    account.sync_error_code = "VENDOR_REPORT_PENDING"
    start = started.date() - timedelta(days=VENDOR_SYNC_DEFAULT_DAYS)
    end = started.date() - timedelta(days=VENDOR_REPORT_LAG_DAYS)
    for first, last in _day_windows(start, end):
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        for day in days:
            row = SalesData(account_id=account.id, date=day, asin=DAILY_TOTAL_ASIN, shipped_units=0, shipped_revenue=0)
            db.add(row)
        for view in ("MANUFACTURING", "SOURCING"):
            refused = sourcing_only and view == "MANUFACTURING"
            receipt = Receipt(account_id=account.id, marketplace_id=account.marketplace_id, distributor_view=view,
                              report_id=uuid4().hex, start_date=first, end_date=last,
                              status="failed" if refused else "completed", sourcing_only=sourcing_only and not refused,
                              requested_at=started + timedelta(seconds=5), applied_dates=[] if refused else list(map(str, days)),
                              last_error_code="VENDOR_SOURCING_ONLY" if refused else None)
            db.add(receipt)
    await db.commit()
    for target, key, wrong in (
        (account, "sync_error_message", VENDOR_PENDING_MESSAGE + " | Inventory warning"),
        (account, "sync_error_code", "VENDOR_MARKETPLACE_MISMATCH"),
        (account, "sync_status", SyncStatus.SYNCING),
        (account, "last_sync_failed_at", finished),
        (account, "marketplace_country", "DE"),
        (receipt, "marketplace_id", "other"),
        (receipt, "requested_at", started - timedelta(seconds=1)),
        (receipt, "requested_at", finished + timedelta(seconds=1)),
        (receipt, "status", "pending"),
        (receipt, "status", "failed"),
        (receipt, "applied_dates", receipt.applied_dates[:-1]),
        (receipt, "last_error_code", "VENDOR_SALES_INCOMPLETE"),
        (row, "shipped_units", None),
        (row, "shipped_revenue", None),
    ):
        original = getattr(target, key)
        setattr(target, key, wrong)
        await db.flush()
        assert not await reconcile_pending_vendor_warning(db, account.id), key
        assert account.sync_error_kind == "warning"
        setattr(target, key, original)
    await db.commit()
    assert await DataExtractionService(db).resume_vendor_sales_reports(account) == 0
    assert account.sync_error_message is account.sync_error_code is account.sync_error_kind is None
    assert account.last_sync_at == finished
    assert not await reconcile_pending_vendor_warning(db, account.id)

    # The weekly stock publication and our day-level sales receipts are independent.
    inventory_warning = (f"Inventory sync warning for {account.account_name}: Report 123 ended with status FATAL. "
                         "Reason: The report data for the requested date range is not yet available.")
    account.sync_error_kind = "warning"
    account.sync_error_code = "VENDOR_REPORT_PENDING"
    account.sync_error_message = VENDOR_PENDING_MESSAGE + " | " + inventory_warning
    await db.flush()
    assert await reconcile_pending_vendor_warning(db, account.id)
    assert account.sync_error_code == "VENDOR_INVENTORY_PENDING"
    assert account.sync_error_kind == "warning"
    assert "sales" not in account.sync_error_message.lower()
    assert "inventory" in account.sync_error_message.lower()

    # A final refusal cannot stay queued after all six IDs have failed.
    account.sync_error_message = VENDOR_PENDING_MESSAGE + " | Inventory sync warning for another reason"
    account.sync_error_code = "VENDOR_REPORT_PENDING"
    await db.execute(update(Receipt).where(Receipt.account_id == account.id).values(
        status="failed", last_error_code="VENDOR_MARKETPLACE_MISMATCH", applied_dates=[],
    ))
    await db.flush()
    assert await reconcile_pending_vendor_warning(db, account.id)
    assert account.sync_error_code == "VENDOR_MARKETPLACE_MISMATCH"
    assert "another reason" in account.sync_error_message
    assert VENDOR_PENDING_MESSAGE not in account.sync_error_message
    assert account.last_sync_at == finished
