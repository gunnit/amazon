from datetime import date
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
import sys
import types
from uuid import uuid4

import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "app" / "services" / "export_service.py"
services_pkg = types.ModuleType("app.services")
services_pkg.__path__ = [str(MODULE_PATH.parent)]
sys.modules.setdefault("app.services", services_pkg)

data_extraction_stub = types.ModuleType("app.services.data_extraction")
data_extraction_stub.DAILY_TOTAL_ASIN = "__DAILY_TOTAL__"
sys.modules["app.services.data_extraction"] = data_extraction_stub

SPEC = spec_from_file_location("export_service_under_test", MODULE_PATH)
MODULE = module_from_spec(SPEC)
assert SPEC is not None and SPEC.loader is not None
SPEC.loader.exec_module(MODULE)

ExportService = MODULE.ExportService
DAILY_TOTAL_ASIN = data_extraction_stub.DAILY_TOTAL_ASIN
_previous_period = MODULE._previous_period
_trend_period_buckets = MODULE._trend_period_buckets


def test_previous_period_uses_same_inclusive_length():
    prev_start, prev_end = _previous_period(date(2026, 3, 1), date(2026, 3, 31))

    assert prev_start == date(2026, 1, 29)
    assert prev_end == date(2026, 2, 28)


def test_csv_bytes_uses_bom_and_localized_headers():
    service = ExportService(None)  # type: ignore[arg-type]
    rows = [
        {
            "section": "Metadata",
            "metric": "Report Type",
            "current_value": "Sales Report",
            "previous_value": "",
            "change_percent": "",
            "unit": "",
            "notes": "",
        }
    ]

    payload = service._csv_bytes(
        rows,
        ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"],
        "it",
    )

    text = payload.decode("utf-8-sig")
    assert text.startswith("Sezione,Metrica,Valore Attuale")
    assert "Sales Report" in text


def test_inventory_metrics_respects_low_stock_filter():
    service = ExportService(None)  # type: ignore[arg-type]
    rows = [
        {"total_available": 0, "inbound_total": 5, "reserved_quantity": 1},
        {"total_available": 8, "inbound_total": 3, "reserved_quantity": 0},
        {"total_available": 40, "inbound_total": 2, "reserved_quantity": 4},
    ]

    metrics = service._inventory_metrics(rows, True)

    assert metrics["total_skus"] == 3
    assert metrics["exported_rows"] == 2
    assert metrics["low_stock_skus"] == 2
    assert metrics["total_available"] == 48


# --------------------------------------------------------------------------- #
# Revenue-trend zero-fill + sentinel fallback
# --------------------------------------------------------------------------- #
class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeAsyncSession:
    """Returns queued query results in order, like the analytics-service tests."""

    def __init__(self, responses):
        self._responses = list(responses)

    async def execute(self, query):
        return _FakeResult(self._responses.pop(0) if self._responses else [])


def _trend_row(report_date, revenue, units=0, orders=0, currency="EUR"):
    return SimpleNamespace(
        report_date=report_date,
        revenue=revenue,
        units=units,
        orders=orders,
        currency=currency,
    )


def test_trend_period_buckets_fills_every_month():
    buckets = _trend_period_buckets(date(2026, 1, 15), date(2026, 6, 10), "month")

    assert buckets == [
        date(2026, 1, 1),
        date(2026, 2, 1),
        date(2026, 3, 1),
        date(2026, 4, 1),
        date(2026, 5, 1),
        date(2026, 6, 1),
    ]


@pytest.mark.asyncio
async def test_sales_trend_rows_multi_month_returns_more_than_one_row():
    session = _FakeAsyncSession(
        [
            [
                _trend_row(date(2026, 1, 1), 1000.0, 10, 8),
                _trend_row(date(2026, 3, 1), 3000.0, 30, 24),
            ]
        ]
    )
    service = ExportService(session)  # type: ignore[arg-type]

    rows = await service._sales_trend_rows(
        [uuid4()], date(2026, 1, 1), date(2026, 3, 31), "month"
    )

    assert len(rows) == 3
    assert [r["report_date"] for r in rows] == [
        date(2026, 1, 1),
        date(2026, 2, 1),
        date(2026, 3, 1),
    ]


@pytest.mark.asyncio
async def test_sales_trend_rows_preserve_missing_periods():
    # Only February carries data; the chart must still show 6 categories.
    session = _FakeAsyncSession([[_trend_row(date(2026, 2, 1), 500.0, 5, 4)]])
    service = ExportService(session)  # type: ignore[arg-type]

    rows = await service._sales_trend_rows(
        [uuid4()], date(2026, 1, 1), date(2026, 6, 30), "month"
    )

    assert len(rows) == 6
    revenues = {r["report_date"]: r["revenue"] for r in rows}
    assert revenues[date(2026, 2, 1)] == 500.0
    assert revenues[date(2026, 1, 1)] is None
    assert revenues[date(2026, 6, 1)] is None


@pytest.mark.asyncio
async def test_sales_trend_rows_falls_back_to_per_asin_rows():
    # First query (sentinel rows) returns empty -> second query (per-ASIN) is used.
    session = _FakeAsyncSession(
        [
            [],
            [
                _trend_row(date(2026, 1, 1), 700.0, 7, 5),
                _trend_row(date(2026, 2, 1), 900.0, 9, 6),
            ],
        ]
    )
    service = ExportService(session)  # type: ignore[arg-type]

    rows = await service._sales_trend_rows(
        [uuid4()], date(2026, 1, 1), date(2026, 2, 28), "month"
    )

    assert len(rows) == 2
    assert rows[0]["revenue"] == 700.0
    assert rows[1]["revenue"] == 900.0


# --------------------------------------------------------------------------- #
# POST /exports/powerpoint — live deck assembly
# --------------------------------------------------------------------------- #
def _load_exports_module():
    """Load the live exports endpoint module against the real app package."""
    sys.modules.pop("app.services", None)
    sys.modules.pop("app.services.data_extraction", None)
    from app.api.v1 import exports  # noqa: WPS433

    return exports


class _FakeExportService:
    """Deterministic stand-in for ExportService used by the endpoint."""

    account_type = "seller"

    def __init__(self, db):
        self.db = db
        self.account = SimpleNamespace(
            id=uuid4(), account_name="Acme IT", account_type=self.account_type, marketplace_country="IT"
        )

    async def _get_accounts(self, org_id, account_ids):
        return [self.account]

    async def _sales_summary(self, account_ids, start_date, end_date):
        return {
            "by_currency": {"EUR": {"revenue": 12345.67, "average_order_value": 58.79, "average_selling_price": 38.46}},
            "revenue": 12345.67,
            "units": 321,
            "orders": 210,
            "average_order_value": 58.79,
            "average_selling_price": 38.46,
            "units_per_order": 1.5,
            "active_asins": 12,
            "reported_account_days": 9, "expected_account_days": 10,
        }

    async def _sales_trend_rows(self, account_ids, start_date, end_date, group_by):
        return [
            {"report_date": bucket, "revenue": float(i * 100), "currency": "EUR", "data_source": "daily_report"}
            for i, bucket in enumerate(_trend_period_buckets(start_date, end_date, group_by))
        ]

    async def _sales_product_rows(self, account_ids, start_date, end_date):
        return [
            {"asin": f"B0{i:08d}", "title": f"Product {i}", "units": i, "revenue": float(i * 10), "currency": "EUR", "data_source": "seller_provisional"}
            for i in range(1, 16)
        ]

    async def _latest_snapshot_date(self, account_ids):
        return None

    async def _inventory_snapshot_rows(self, account_ids, snapshot_date, lang, *, as_of):
        assert as_of == date(2026, 6, 30)
        return []

    async def _advertising_rollup_rows(self, account_ids, start_date, end_date):
        return []


def _run_powerpoint_endpoint(exports, rec_service_factory, export_service=None, report_types=None):
    import asyncio
    import io
    from pptx import Presentation

    org = SimpleNamespace(id=uuid4())
    user = SimpleNamespace(id=uuid4())
    start_date = date(2026, 1, 1)
    end_date = date(2026, 6, 30)

    orig_service = exports.ExportService
    orig_rec = exports.StrategicRecommendationsService
    orig_latest = exports._latest_forecasts
    exports.ExportService = export_service or _FakeExportService
    exports.StrategicRecommendationsService = rec_service_factory

    async def _no_forecasts(db, account_ids):
        return []

    exports._latest_forecasts = _no_forecasts
    try:
        response = asyncio.run(
            exports.export_to_powerpoint(
                current_user=user,
                organization=org,
                db=None,
                start_date=start_date,
                end_date=end_date,
                account_ids=None,
                group_by=None,
                template="default",
                report_types=report_types,
                language="it",
            )
        )
        body = b"".join(asyncio.run(_drain(response.body_iterator)))
        prs = Presentation(io.BytesIO(body))
        return prs, start_date, end_date
    finally:
        exports.ExportService = orig_service
        exports.StrategicRecommendationsService = orig_rec
        exports._latest_forecasts = orig_latest


async def _drain(iterator):
    chunks = []
    async for chunk in iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode())
    return chunks


class _OkRecService:
    def __init__(self, db):
        pass

    async def list_recommendations(self, org_id, *, limit=6):
        return [
            SimpleNamespace(
                category="pricing",
                title="Raise price on hero ASIN",
                expected_impact="+5% margin",
                account_id=None,
            ),
        ]


class _BrokenRecService:
    """Simulates the Anthropic-backed service failing (e.g. credit/500 error)."""

    def __init__(self, db):
        pass

    async def list_recommendations(self, org_id, *, limit=6):
        raise RuntimeError("anthropic: insufficient credits (500)")


def test_powerpoint_endpoint_builds_valid_deck():
    exports = _load_exports_module()
    prs, start_date, end_date = _run_powerpoint_endpoint(exports, _OkRecService)

    # cover, exec summary, kpi, trend, 2x products, inventory, ads, forecast,
    # recommendations, agency -> well above the old 6-slide deck.
    assert len(prs.slides._sldIdLst) >= 10

    expected_periods = len(_trend_period_buckets(start_date, end_date, "week"))
    chart_categories = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_chart:
                chart_categories = list(shape.chart.plots[0].categories)
    assert len(chart_categories) == expected_periods
    assert expected_periods > 1


def test_powerpoint_endpoint_degrades_when_recommendations_raise():
    exports = _load_exports_module()
    # Must not raise even though the recommendation service blows up.
    prs, _, _ = _run_powerpoint_endpoint(exports, _BrokenRecService)
    assert len(prs.slides._sldIdLst) >= 10


def test_powerpoint_ranks_only_reported_available_stock():
    class MixedInventory(_FakeExportService):
        async def _latest_snapshot_date(self, account_ids):
            return date(2026, 6, 30)

        async def _inventory_snapshot_rows(self, account_ids, snapshot_date, lang, *, as_of):
            assert as_of == date(2026, 6, 30)
            return [dict(asin=asin, account_name="Account", snapshot_date=date(2026, 6, 30), title=asin,
                         total_available=quantity, inbound_total=None, stock_status="Stock")
                    for asin, quantity in [("UNKNOWN", None), ("CONFIRMED", 0)]]

    prs, _, _ = _run_powerpoint_endpoint(_load_exports_module(), _OkRecService, MixedInventory)
    cells = [cell.text for slide in prs.slides for shape in slide.shapes if shape.has_table
             for row in shape.table.rows for cell in row.cells]
    assert "CONFIRMED" in cells and "UNKNOWN" not in cells


def test_powerpoint_keeps_all_fifteen_inventory_rows_within_slide_bounds():
    class FullInventory(_FakeExportService):
        async def _inventory_snapshot_rows(self, account_ids, snapshot_date, lang, *, as_of):
            return [
                dict(asin=f"ASIN-{i}", account_name="Account", snapshot_date=as_of, title="Stock",
                     total_available=i, inbound_total=0, stock_status="In stock")
                for i in range(20)
            ]

    prs, *_ = _run_powerpoint_endpoint(_load_exports_module(), _OkRecService, FullInventory, ["inventory"])
    tables = [shape for slide in prs.slides for shape in slide.shapes if shape.has_table]
    assert len(tables) == 2
    assert all(t.top + t.height <= prs.slide_height for t in tables)
    assert [row.cells[0].text for t in tables for row in list(t.table.rows)[1:]] == [
        f"ASIN-{i}" for i in range(15)
    ]


class _UnreconciledExportService(_FakeExportService):
    """Seller-style rows whose per-ASIN revenue dwarfs the account total."""

    async def _sales_summary(self, account_ids, start_date, end_date):
        summary = await super()._sales_summary(account_ids, start_date, end_date)
        summary["revenue"] = summary["by_currency"]["EUR"]["revenue"] = 1073.95
        return summary


def _slide_text(prs) -> str:
    parts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def test_powerpoint_withholds_products_when_they_exceed_the_account_total():
    exports = _load_exports_module()
    prs, _, _ = _run_powerpoint_endpoint(exports, _OkRecService, _UnreconciledExportService)
    text = _slide_text(prs)
    assert "non risultano riconciliati" in text
    assert "Product 15" not in text


def test_powerpoint_keeps_exact_period_products_when_daily_totals_are_partial():
    class ExactPeriod(_UnreconciledExportService):
        async def _sales_product_rows(self, *args):
            return [dict(row, data_source="seller_period") for row in await super()._sales_product_rows(*args)]
    prs, _, _ = _run_powerpoint_endpoint(_load_exports_module(), _OkRecService, ExactPeriod)
    assert "Product 15" in _slide_text(prs)
    assert "9/10" in _slide_text(prs)


def test_powerpoint_labels_seller_order_lines_and_line_average():
    prs, _, _ = _run_powerpoint_endpoint(_load_exports_module(), _OkRecService, _FakeExportService)
    text = _slide_text(prs)
    assert "Righe d’ordine" in text and "Valore medio per riga d’ordine" in text
    assert "210 righe d’ordine" in text
    assert "Ordini Totali" not in text and "Valore Medio Ordine" not in text


def test_powerpoint_uses_vendor_labels_for_vendor_accounts():
    exports = _load_exports_module()

    class _VendorExportService(_FakeExportService):
        account_type = "vendor"

        async def _sales_summary(self, *args):
            summary = await super()._sales_summary(*args)
            summary["orders"] = summary["units_per_order"] = summary["average_order_value"] = None
            summary["by_currency"]["EUR"]["average_order_value"] = None
            return summary

    prs, _, _ = _run_powerpoint_endpoint(exports, _OkRecService, _VendorExportService)
    text = _slide_text(prs)
    assert "Articoli Ordinati" not in text
    assert "Valore medio per riga d’ordine" not in text
    assert "Vendor Central" in text

@pytest.mark.asyncio
async def test_sales_exports_keep_currency_in_summary_trends_and_product_shares():
    from unittest.mock import AsyncMock
    from sqlalchemy import create_engine

    day = date(2026, 8, 1)
    scopes = [uuid4(), uuid4()]
    with create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql("CREATE TABLE amazon_accounts (id TEXT, account_name TEXT, account_type TEXT)")
        connection.exec_driver_sql("CREATE TABLE seller_asin_periods (account_id TEXT, start_date DATE, end_date DATE, captured_at TEXT, metrics TEXT)")
        connection.exec_driver_sql("CREATE TABLE products (account_id TEXT, asin TEXT, sku TEXT, title TEXT, brand TEXT, category TEXT)")
        connection.exec_driver_sql("CREATE TABLE sales_data (account_id TEXT, date DATE, asin TEXT, sku TEXT, currency TEXT, "
                                   "ordered_product_sales REAL, shipped_revenue REAL, units_ordered INT, shipped_units INT, total_order_items INT, asin_report_at TEXT, asin_revision_at TEXT)")
        for account, currency, amount in zip(scopes, ("EUR", "GBP"), (17, 29)):
            connection.exec_driver_sql("INSERT INTO amazon_accounts VALUES (?, 'Example', 'SELLER')", (account.hex,))
            for asin in [DAILY_TOTAL_ASIN, "A"]:
                connection.exec_driver_sql("INSERT INTO sales_data VALUES (?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                                           (account.hex, day, asin, "SKU", currency, amount, None, 2, None, 1))
        service = ExportService(SimpleNamespace(execute=AsyncMock(side_effect=connection.execute)))
        summary = await service._sales_summary(scopes, day, day)
        assert summary["revenue"] is None and summary["units"] == 4 and summary["orders"] == 2
        for rows in [
            await service._sales_trend_rows(scopes, day, day, "day"),
            await service._sales_product_rows(scopes, day, day),
            await service._sales_category_rows(scopes, day, day),
        ]:
            assert {(r["currency"], r["revenue"]) for r in rows} == {("EUR", 17), ("GBP", 29)}
            assert all(r.get("revenue_share", 100) == 100 for r in rows)
        accounts = [SimpleNamespace(id=account, account_name="Example") for account in scopes]
        collected = await service._collect_sales_data(accounts, day, day, "day", "en", False)
        revenue = [r for r in collected["summary_rows"] if r["metric"] == service._text("en", "revenue_confirmed")]
        assert {(r["unit"], r["current_value"]) for r in revenue} == {("EUR", 17), ("GBP", 29)}

        # One published day and one provisional day. A second currency must
        # not affect EUR shares.
        connection.exec_driver_sql(
            "UPDATE sales_data SET asin_report_at = '2026-08-02' WHERE account_id = ? AND asin = ?",
            (scopes[0].hex, DAILY_TOTAL_ASIN),
        )
        tomorrow = date(2026, 8, 2)
        connection.exec_driver_sql("INSERT INTO sales_data VALUES (?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                                   (scopes[0].hex, tomorrow, "A", "SKU", "EUR", 3, None, 1, None, 1))
        for read in (service._sales_product_rows, service._sales_category_rows):
            rows = await read(scopes, day, tomorrow)
            assert sorted(r["revenue_share"] for r in rows if r["currency"] == "EUR") == [15, 85]
            assert [r["revenue_share"] for r in rows if r["currency"] == "GBP"] == [100]
        accounts[0].account_type = "seller"
        service._get_accounts = AsyncMock(return_value=accounts[:1])
        import io
        import zipfile
        import csv
        from openpyxl import load_workbook
        workbook, _ = await service.generate_excel_bundle(uuid4(), ["sales"], day, tomorrow, include_comparison=False)
        wb = load_workbook(io.BytesIO(workbook))
        summary = wb["Sales Report"]
        assert summary["G" + str(summary.max_row)].alignment.wrap_text
        for name in ("Sales Trend", "Product Performance", "Category Breakdown"):
            assert "ASIN reports 1/2 days" in wb[name]["A2"].value
        zipped, _ = await service.generate_csv_package(uuid4(), "sales", day, tomorrow, include_comparison=False)
        with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
            def rows(name):
                return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"))))

            for name in ("02_product_performance.csv", "03_category_breakdown.csv"):
                assert sorted(float(r["Revenue Share %"]) for r in rows(name)) == [15, 85]
            metrics = {(r["Section"], r["Metric"]): r["Current Value"] for r in rows("00_summary.csv")}
            assert float(metrics["Confirmed account totals", "Revenue (confirmed sales)"]) == 17
            assert float(metrics["Additional daily estimate", "Revenue"]) == 3
            assert float(metrics["Reported ASINs", "Revenue"]) == 17
            assert float(metrics["Provisional ASINs", "Revenue"]) == 3


def test_powerpoint_keeps_native_kpis_and_trend_charts_per_currency():
    class MixedExport(_FakeExportService):
        async def _sales_summary(self, *args):
            summary = await super()._sales_summary(*args)
            summary["by_currency"]["GBP"] = {"revenue": 29, "average_order_value": 29, "average_selling_price": 29}
            summary.update(revenue=None, average_order_value=None, average_selling_price=None)
            return summary

        async def _sales_trend_rows(self, *args):
            rows = await super()._sales_trend_rows(*args)
            return rows + [dict(row, currency="GBP", revenue=29) for row in rows]

    prs, _, _ = _run_powerpoint_endpoint(_load_exports_module(), _OkRecService, MixedExport)
    content = _slide_text(prs)
    assert "GBP" in content and "EUR" in content
    charts = [shape.chart for slide in prs.slides for shape in slide.shapes if shape.has_chart]
    assert len(charts) == 2

@pytest.mark.parametrize("selection", [["advertising"], ["inventory"], ["sales"], ["sales", "inventory"]])
def test_powerpoint_respects_selected_sections(selection):
    exports = _load_exports_module()
    prs, *_ = _run_powerpoint_endpoint(exports, _OkRecService, report_types=selection)
    titles = {shape.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame}
    for section, title in [("sales", "Sintesi Esecutiva"), ("inventory", "Inventario"), ("advertising", "Advertising")]:
        assert (title in titles) == (section in selection)
    assert not titles.intersection({"Previsioni", "Raccomandazioni Strategiche"})


@pytest.mark.asyncio
async def test_csv_bundle_preserves_every_summary_once():
    import io
    import zipfile
    from unittest.mock import AsyncMock

    service = ExportService(None)
    service._get_accounts = AsyncMock(return_value=[])
    for section in ("sales", "inventory", "advertising"):
        setattr(service, f"_build_{section}_package", AsyncMock(return_value=[("00_summary.csv", section)]))
    for selection in (["sales"], ["sales", "inventory", "advertising", "sales"]):
        data, _ = await service.generate_bundle_package(uuid4(), selection, date(2026, 1, 1), date(2026, 1, 2))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            assert len(archive.namelist()) == len(set(selection))
            for section in set(selection):
                prefix = section + "/" if len(set(selection)) > 1 else ""
                assert archive.read(prefix + "00_summary.csv").decode() == section


def test_displayed_shares_reconcile_rounding_ties_and_credits():
    from app.services.export_service import _allocate_revenue_shares

    rows = [{"currency": currency, "revenue": value}
            for currency, amounts in [("EUR", [1, 1, 1]), ("GBP", [1, -1]), ("USD", [-1, 2, 2]),
                                      ("CAD", [-1, -1, -1]), ("JPY", [0, 6])]
            for value in amounts]
    _allocate_revenue_shares(rows)
    assert [row["revenue_share"] for row in rows] == [
        33.34, 33.33, 33.33, 0, 0, -33.33, 66.67, 66.66, 33.34, 33.33, 33.33, 0, 100,
    ]
    _allocate_revenue_shares([])
