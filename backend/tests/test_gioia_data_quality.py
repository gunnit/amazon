"""Period, freshness and coverage controls for Amazon data."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services.data_extraction import DataExtractionService


def metric(units, currency="EUR"):
    return {"unitsOrdered": units, "totalOrderItems": units,
            "orderedProductSales": {"currencyCode": currency, "amount": str(22 * units)}}


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["short", "over", "duplicate_date", "mixed_currency", "missing_currency",
                                    "bad_revenue", "bad_orders", "missing_days", "valid", "trailing_lag"])
async def test_exact_period_snapshot_is_not_overwritten_by_bad_totals(defect):
    first, last = date(2026, 11, 1), date(2026, 11, 2)
    days = [{"date": str(first), "salesByDate": metric(3)}, {"date": str(last), "salesByDate": metric(2)}]
    child = metric(5)
    if defect == "duplicate_date":
        days[1]["date"] = str(first)
    if defect == "missing_days":
        days = []
    if defect == "mixed_currency":
        days[1]["salesByDate"] = metric(2, "USD")
    if defect == "missing_currency":
        child["orderedProductSales"].pop("currencyCode")
    if defect == "short":
        child = metric(4)
    if defect == "over":
        child = metric(6)
    if defect == "bad_revenue":
        child["orderedProductSales"]["amount"] = "0.01"
    if defect == "bad_orders":
        child["totalOrderItems"] = 4
    if defect == "trailing_lag":
        days.pop()
    db = AsyncMock()
    ok = await DataExtractionService(db).store_seller_asin_period(
        uuid4(), first, last, datetime.now(timezone.utc),
        {"by_asin": [{"childAsin": "B07DYJJ3TK", "salesByAsin": child}], "by_date": days},
    )
    assert ok == (defect in {"valid", "trailing_lag"})
    assert db.execute.await_count == int(ok)


@pytest.mark.asyncio
async def test_vendor_backfill_uses_newest_windows_first_and_keeps_each_date_once(monkeypatch):
    service = DataExtractionService(AsyncMock())
    spans = []

    async def record(account, organization, first, last, **kwargs):
        spans.append((first, last))
        service.vendor_sales_marketplace_mismatch = False
        service.vendor_sales_months_skipped = 0
        return 1

    monkeypatch.setattr("app.services.data_extraction.asyncio.sleep", AsyncMock())
    service.sync_vendor_sales_data = record
    end = date.today() - timedelta(days=14)
    start = end - timedelta(days=45)
    assert await service.backfill_vendor_sales_data(
        SimpleNamespace(account_name="Vendor"), start_date=start, end_date=end,
    ) == 4
    assert spans[0][1] == end and spans[-1][0] == start
    assert all(0 <= (last - first).days < 15 for first, last in spans)
    assert all(previous[0] == following[1] + timedelta(days=1) for previous, following in zip(spans, spans[1:]))


@pytest.mark.asyncio
async def test_resume_retries_only_missing_vendor_shipments_newest_first(monkeypatch):
    from app.models.amazon_account import AccountType
    from app.services import extraction_runner as runner
    from unittest.mock import MagicMock

    first = date(2026, 1, 1)
    middle, last = first + timedelta(days=1), first + timedelta(days=2)
    account = SimpleNamespace(account_type=AccountType.VENDOR, account_name="IT",
                              last_backfill_range_start=first, last_backfill_range_end=last, id=uuid4())
    db = MagicMock()
    db.__aenter__.return_value = db
    rows = MagicMock()
    rows.scalar_one_or_none.return_value = account
    rows.all.return_value = [(middle,)]
    db.execute = AsyncMock(return_value=rows)
    run = AsyncMock()
    monkeypatch.setattr(runner, "_run_sales_backfill", run)
    await runner._resume_backfill_one(account.id, lambda: db)
    assert run.await_args.kwargs["vendor_gaps"] == [(last, last), (first, first)]
    sql = str(db.execute.await_args.args[0])
    assert "shipped_units IS NOT NULL" in sql and "shipped_revenue IS NOT NULL" in sql
