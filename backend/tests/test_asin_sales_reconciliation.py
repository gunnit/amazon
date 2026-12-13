"""Per-ASIN rows must reconcile with the __DAILY_TOTAL__ sentinel.

Two independent defects broke that invariant:
* seller — the Sales & Traffic ASIN section is a whole-window aggregate stored
  under a single date, so summing a period multiplied every sale;
* vendor — a legitimate shipped value of 0 was read as "missing" and displayed
  as that day's ordered revenue on top of the shipped total.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AmazonAPIError
from app.services.data_extraction import DAILY_TOTAL_ASIN, DataExtractionService, _vendor_day_rows
from app.services.sales_metrics import display_revenue_expr, display_units_expr


class FakeDb:
    def __init__(self):
        self.executed = []

    async def flush(self):
        pass

    async def execute(self, *args, **kwargs):
        self.executed.append(args[0] if args else None)
        return SimpleNamespace(rowcount=0)


@pytest.mark.asyncio
async def test_empty_child_period_requires_an_explicit_zero_summary_for_every_day():
    from datetime import datetime, timezone
    service = DataExtractionService(FakeDb())
    start = end = date(2026, 3, 1)
    args = (uuid4(), start, end, datetime.now(timezone.utc))
    summary = {"date": start.isoformat(), "salesByDate": {"unitsOrdered": 0, "totalOrderItems": 0,
               "orderedProductSales": {"amount": 0, "currencyCode": "EUR"}}}
    assert not await service.store_seller_asin_period(*args, {"by_asin": [], "by_date": []})
    assert await service.store_seller_asin_period(*args, {"by_asin": [], "by_date": [summary]})
    summary["salesByDate"]["unitsOrdered"] = 1
    assert not await service.store_seller_asin_period(*args, {"by_asin": [], "by_date": [summary]})


@pytest.mark.asyncio
@pytest.mark.usefixtures("immediate_vendor_documents")
async def test_partial_vendor_refresh_preserves_shipped_values_and_missing_dates(monkeypatch):
    service = DataExtractionService(FakeDb())
    day = {"startDate": "2026-03-01", "endDate": "2026-03-01", "orderedUnits": 3,
           "orderedRevenue": {"amount": 30, "currencyCode": "GBP"}}
    report = {"salesAggregate": [day], "salesByAsin": [dict(day, asin="B0EXAMPLE1")]}
    client = Mock()
    client.get_vendor_sales_report.side_effect = [report, AmazonAPIError("delayed")]
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    written = AsyncMock()
    monkeypatch.setattr(service, "_upsert_sales_record", written)
    await service.sync_vendor_sales_data(SimpleNamespace(id=uuid4(), account_name="Vendor", marketplace_country="GB"),
        start_date=date(2026, 3, 1), end_date=date(2026, 3, 3))
    assert {(c.args[0]["asin"], c.args[0]["date"]) for c in written.await_args_list} == {
        (key, date(2026, 3, 1)) for key in ["B0EXAMPLE1", DAILY_TOTAL_ASIN]}
    await DataExtractionService._upsert_sales_record(service, written.await_args.args[0])
    assignments = str(service.db.executed[-1]).partition("DO UPDATE SET ")[2]
    assert "shipped_revenue =" not in assignments
    assert not any(st.is_delete and st.table.name == "sales_data" for st in service.db.executed)


def test_raw_sales_report_exposes_vendor_shipments_when_order_metrics_are_unavailable():
    from app.schemas.report import SalesDataResponse
    row = SalesDataResponse(id=12, account_id=uuid4(), date=date(2026, 3, 1), asin="B0EXAMPLE1",
        sku=None, units_ordered=None, units_ordered_b2b=None, ordered_product_sales=None,
        ordered_product_sales_b2b=None, total_order_items=None, shipped_revenue=Decimal("42.11"),
        shipped_units=3, currency="GBP")
    assert row.shipped_units == 3 and row.shipped_revenue == Decimal("42.11")
    assert row.total_order_items is None


def _report():
    return {
        "by_date": [
            {
                "date": "2026-07-01",
                "salesByDate": {"unitsOrdered": 3, "totalOrderItems": 2,
                                "orderedProductSales": {"amount": "30.00", "currencyCode": "EUR"}},
                "trafficByDate": {},
            },
            {
                "date": "2026-07-02",
                "salesByDate": {"unitsOrdered": 5, "totalOrderItems": 3,
                                "orderedProductSales": {"amount": "50.00", "currencyCode": "EUR"}},
                "trafficByDate": {},
            },
        ],
        "by_asin": [
            {
                "childAsin": "B00WINDOW1",
                "salesByAsin": {"unitsOrdered": 8, "totalOrderItems": 5,
                                "orderedProductSales": {"amount": "80.00", "currencyCode": "EUR"}},
                "trafficByAsin": {},
            }
        ],
    }


async def _run_sales_sync(monkeypatch, start, end):
    service = DataExtractionService(FakeDb())
    written = []

    async def fake_upsert(values, **kwargs):
        written.append(values.copy())
        return True

    report = _report()
    if start == end:
        report["by_date"] = [dict(report["by_date"][-1], salesByDate=report["by_asin"][0]["salesByAsin"])]
        report["by_asin"][0]["salesByAsin"]["orderedProductSales"]["currencyCode"] = "EUR"
    monkeypatch.setattr(
        service, "_create_sp_api_client",
        lambda *_a, **_k: SimpleNamespace(get_sales_report=lambda _s, _e: report),
    )
    monkeypatch.setattr(service, "_upsert_sales_record", fake_upsert)
    await service.sync_sales_data(
        SimpleNamespace(id=uuid4(), account_name="Seller"), None, start, end
    )
    return written


@pytest.mark.asyncio
async def test_multi_day_window_writes_no_per_asin_rows(monkeypatch):
    written = await _run_sales_sync(monkeypatch, date(2026, 7, 1), date(2026, 7, 2))

    assert [row["asin"] for row in written] == [DAILY_TOTAL_ASIN, DAILY_TOTAL_ASIN]


@pytest.mark.asyncio
async def test_single_day_window_writes_per_asin_rows(monkeypatch):
    written = await _run_sales_sync(monkeypatch, date(2026, 7, 2), date(2026, 7, 2))

    asin_rows = [row for row in written if row["asin"] != DAILY_TOTAL_ASIN]
    assert len(asin_rows) == 1
    assert asin_rows[0]["asin"] == "B00WINDOW1"
    assert asin_rows[0]["date"] == date(2026, 7, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_asin", ["  ", " ABC", "A\x00B", "X" * 21, 42, DAILY_TOTAL_ASIN])
async def test_invalid_seller_child_does_not_replace_daily_or_period_evidence(bad_asin):
    from datetime import datetime, timezone

    report = _report()
    report["by_asin"][0]["childAsin"] = bad_asin
    service = DataExtractionService(FakeDb())
    first, last = date(2026, 7, 1), date(2026, 7, 2)
    assert not await service.store_seller_asin_period(uuid4(), first, last, datetime.now(timezone.utc), report)
    report["by_date"] = [dict(report["by_date"][-1], salesByDate=report["by_asin"][0]["salesByAsin"])]
    with pytest.raises(AmazonAPIError, match="Incomplete child-ASIN"):
        service._check_seller_day(report, last)
    assert not service.db.executed


@pytest.mark.asyncio
@pytest.mark.usefixtures("immediate_vendor_documents")
async def test_vendor_asin_day_missing_from_sourcing_is_shipped_zero(monkeypatch):
    """Per-ASIN shipped sums must equal the sentinel shipped total: an ASIN-day
    the SOURCING report omitted shipped nothing, it is not unknown."""
    service = DataExtractionService(FakeDb())
    written = []

    def fake_report(_start, _end, distributor_view="MANUFACTURING"):
        if distributor_view == "SOURCING":
            return {
                "salesByAsin": [
                    {
                        "asin": "B0SHIPPED",
                        "startDate": "2026-03-02", "endDate": "2026-03-02",
                        "shippedRevenue": {"amount": "92.00", "currencyCode": "EUR"},
                        "shippedUnits": 4,
                        "shippedCogs": {"amount": "60.00", "currencyCode": "EUR"},
                    }
                ],
                "salesAggregate": [
                    {
                        "startDate": "2026-03-02", "endDate": "2026-03-02",
                        "shippedRevenue": {"amount": "92.00", "currencyCode": "EUR"},
                        "shippedUnits": 4,
                        "shippedCogs": {"amount": "60.00", "currencyCode": "EUR"},
                    }
                ],
            }
        return {
            "salesByAsin": [
                {
                    "asin": "B0SHIPPED",
                    "startDate": "2026-03-02", "endDate": "2026-03-02",
                    "orderedRevenue": {"amount": "100.00", "currencyCode": "EUR"},
                    "orderedUnits": 5,
                },
                {
                    "asin": "B0ORDEREDONLY",
                    "startDate": "2026-03-02", "endDate": "2026-03-02",
                    "orderedRevenue": {"amount": "40.00", "currencyCode": "EUR"},
                    "orderedUnits": 2,
                },
            ],
            "salesAggregate": [
                {
                    "startDate": "2026-03-02", "endDate": "2026-03-02",
                    "orderedRevenue": {"amount": "140.00", "currencyCode": "EUR"},
                    "orderedUnits": 7,
                }
            ],
        }

    async def fake_upsert(values):
        written.append(values.copy())

    monkeypatch.setattr(
        service, "_create_sp_api_client",
        lambda *_a, **_k: SimpleNamespace(
            get_vendor_sales_report=fake_report, get_vendor_purchase_orders=lambda *_a: []
        ),
    )
    monkeypatch.setattr(service, "_upsert_sales_record", fake_upsert)

    await service.sync_vendor_sales_data(
        SimpleNamespace(id=uuid4(), account_name="Vendor", account_type="vendor", marketplace_country="IT"),
        organization=None,
        start_date=date(2026, 3, 1),
        end_date=date(2026, 3, 5),
    )

    ordered_only = next(r for r in written if r["asin"] == "B0ORDEREDONLY")
    assert ordered_only["shipped_revenue"] == 0
    assert ordered_only["shipped_units"] == 0

    def display(row):
        return (
            row["shipped_revenue"]
            if row["shipped_revenue"] is not None
            else row["ordered_product_sales"]
        )

    per_asin = sum(display(r) for r in written if r["asin"] != DAILY_TOTAL_ASIN)
    sentinel = sum(display(r) for r in written if r["asin"] == DAILY_TOTAL_ASIN)
    assert per_asin == sentinel == 92


def test_display_expressions_treat_zero_shipped_as_real():
    assert "nullif" not in str(display_revenue_expr()).lower()
    assert "nullif" not in str(display_units_expr()).lower()


@pytest.mark.asyncio
@pytest.mark.usefixtures("immediate_vendor_documents")
async def test_sourcing_only_vendor_uses_reported_shipped_days_and_keeps_orders_unknown(monkeypatch):
    service = DataExtractionService(FakeDb())
    account = SimpleNamespace(id=uuid4(), account_name="Vendor", marketplace_country="GB")
    unsupported = AmazonAPIError(
        "Report 42 ended with status FATAL. Reason: Error in report request: "
        "distributorView parameter contains an invalid value. Valid values are SOURCING",
        error_code="REPORT_FATAL",
    )
    day = {
        "startDate": "2026-03-02", "endDate": "2026-03-02",
        "shippedRevenue": {"amount": "51.42", "currencyCode": "GBP"},
        "shippedUnits": 4, "shippedCogs": {"amount": "28.40", "currencyCode": "GBP"},
    }
    report = {"salesAggregate": [day], "salesByAsin": [dict(day, asin="B0SOURCED", customerReturns=2)]}
    client = Mock()
    client.get_vendor_sales_report.side_effect = [unsupported, report, {}]
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    upsert = AsyncMock()
    returns = AsyncMock()
    monkeypatch.setattr(service, "_upsert_sales_record", upsert)
    monkeypatch.setattr(service, "_upsert_return_record", returns)

    count = await service.sync_vendor_sales_data(
        account, start_date=date(2026, 3, 1), end_date=date(2026, 3, 17),
    )

    assert count == 2
    assert upsert.await_count == 2
    rows = [call.args[0] for call in upsert.await_args_list]
    assert {r["asin"] for r in rows} == {DAILY_TOTAL_ASIN, "B0SOURCED"}
    for row in rows:
        assert row["date"] == date(2026, 3, 2)
        assert row["shipped_revenue"] == Decimal("51.42")
        assert row["shipped_units"] == 4
        assert row["currency"] == "GBP"
        assert row["ordered_product_sales"] is row["units_ordered"] is row["total_order_items"] is None
        assert row["units_ordered_b2b"] is row["ordered_product_sales_b2b"] is None
    assert returns.await_args.args[0]["quantity"] == 2
    assert service.vendor_sales_months_skipped == 2  # sparse first window and empty second window
    calls = client.get_vendor_sales_report.call_args_list
    assert [c.kwargs.get("distributor_view", "MANUFACTURING") for c in calls] == [
        "MANUFACTURING", "SOURCING", "SOURCING",
    ]
    # The second (empty) window leaves its previous rows untouched. The
    # first one replaces only March 2, the only day present in its aggregate.
    assert len(service.db.executed) == 2
    reset_shipped, clear_returns = service.db.executed
    assert reset_shipped.is_update
    assert date(2026, 3, 2) in reset_shipped.compile().params.values()
    assert ["B0SOURCED"] in clear_returns.compile().params.values()
    assert date(2026, 3, 2) in clear_returns.compile().params.values()
    await DataExtractionService._upsert_sales_record(service, rows[0])
    updates = str(service.db.executed[-1]).split("DO UPDATE SET ")[1]
    assert "shipped_revenue = excluded.shipped_revenue" in updates
    assert "units_ordered =" not in updates and "ordered_product_sales =" not in updates
    client.get_vendor_purchase_orders.assert_not_called()


    # Other accounts on the same extraction service still probe their own view.
    client.get_vendor_sales_report.side_effect = [AmazonAPIError("not ready", error_code="REPORT_FATAL")]
    other = SimpleNamespace(id=uuid4(), account_name="Other vendor")
    await service.sync_vendor_sales_data(
        other, start_date=date(2026, 3, 1), end_date=date(2026, 3, 1),
    )
    assert client.get_vendor_sales_report.call_count == 4
    assert client.get_vendor_sales_report.call_args.kwargs == {}

    # A temporary outage for a known sourcing-only account must not populate
    # Retail coverage with estimated purchase orders.
    client.get_vendor_sales_report.side_effect = [AmazonAPIError("report not ready")]
    assert await service.sync_vendor_sales_data(
        account, start_date=date(2026, 3, 1), end_date=date(2026, 3, 1),
    ) == 0
    client.get_vendor_purchase_orders.assert_not_called()


@pytest.mark.parametrize("case", ["missing_asins", "wrong_currency", "missing_metric", "duplicate_asin", "different_total", "week_grain"])
def test_incomplete_sourcing_day_cannot_reset_existing_shipments(case):
    aggregate = {
        "startDate": "2026-03-02", "endDate": "2026-03-02", "shippedUnits": 1,
        "shippedRevenue": {"amount": 5, "currencyCode": "GBP"},
        "shippedCogs": {"amount": 3, "currencyCode": "GBP"},
    }
    row = dict(aggregate, asin="ONE")
    detail = [row]
    if case == "missing_asins":
        detail = []
    elif case == "wrong_currency":
        row["shippedRevenue"] = {"amount": 5, "currencyCode": "EUR"}
    elif case == "missing_metric":
        del row["shippedCogs"]
    elif case == "duplicate_asin":
        detail = [row, row]
    elif case == "different_total":
        row["shippedUnits"] = 2
    elif case == "week_grain":
        aggregate["endDate"] = "2026-03-08"
    assert _vendor_day_rows([aggregate], detail, date(2026, 3, 1), date(2026, 3, 3), "GBP", shipped=True) == ([], [])

@pytest.mark.asyncio
@pytest.mark.usefixtures("immediate_vendor_documents")
async def test_successful_vendor_report_with_another_marketplace_never_updates_account(monkeypatch):
    service = DataExtractionService(FakeDb())
    account = SimpleNamespace(id=uuid4(), account_name="Vendor", marketplace_country="IT", marketplace_id="ONE")
    day = {"startDate": "2026-03-01", "endDate": "2026-03-01", "orderedUnits": 1, "shippedUnits": 1}
    for key in ["orderedRevenue", "shippedRevenue", "shippedCogs"]:
        day[key] = {"amount": 10, "currencyCode": "EUR"}
    report = {"reportSpecification": {"marketplaceIds": ["OTHER"]}, "salesAggregate": [day],
              "salesByAsin": [dict(day, asin="B0EXAMPLE1")]}
    client = Mock()
    client.get_vendor_sales_report.return_value = report
    monkeypatch.setattr(service, "_create_sp_api_client", lambda *_: client)
    assert await service.sync_vendor_sales_data(account, None, date(2026, 3, 1), date(2026, 3, 1)) == 0
    assert service.vendor_sales_marketplace_mismatch
    assert not service.db.executed
