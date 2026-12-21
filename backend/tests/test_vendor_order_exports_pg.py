"""Sales exports preserve the difference between a reported zero and an unavailable order count."""
import csv
from datetime import date, datetime, timedelta, timezone
import io
import os
from types import SimpleNamespace
from uuid import uuid4
import zipfile

from openpyxl import load_workbook
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AmazonAccount, AccountType
from app.models.sales_data import SalesData
from app.models.user import Organization
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.export_service import ExportService
from app.services.scheduled_report_service import ScheduledReportArtifactService


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_vendor_order_fields_and_real_export_formats():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            seller, vendor = [AmazonAccount(organization_id=org.id, account_type=kind, account_name=kind.value,
                      marketplace_id="synthetic", marketplace_country="GB") for kind in (AccountType.SELLER, AccountType.VENDOR)]
            db.add_all([seller, vendor])
            await db.flush()
            day = date(2026, 8, 1)
            for account, units, amount, order_items in [(seller, 0, 0, 0), (vendor, 4, 76, 19)]:
                for asin in [DAILY_TOTAL_ASIN, "B0EXAMPLE1"]:
                    db.add(SalesData(account_id=account.id, date=day, asin=asin, units_ordered=units,
                                     ordered_product_sales=amount, total_order_items=order_items, currency="GBP",
                                     shipped_units=units if account is vendor else None,
                                     shipped_revenue=amount if account is vendor else None,
                                     asin_report_at=datetime.now(timezone.utc) if account is seller and asin == DAILY_TOTAL_ASIN else None))
            db.add(SalesData(account_id=vendor.id, date=day, asin="B0ORDONLY1", units_ordered=1,
                             ordered_product_sales=99, currency="GBP"))
            await db.flush()
            service = ExportService(db)
            ids = [seller.id, vendor.id]
            for scope in (ids, [vendor.id]):
                summary = await service._sales_summary(scope, day, day)
                assert (summary["units"], summary["revenue"]) == (4, 76)
                assert (summary["orders"], summary["average_order_value"], summary["units_per_order"]) == (None, None, None)
                trend, = await service._sales_trend_rows(scope, day, day, "day")
                category, = await service._sales_category_rows(scope, day, day)
                for row in (trend, category):
                    assert row["orders"] is None and row["average_order_value"] is None
            products = await service._sales_product_rows(ids, day, day)
            assert {row["account_name"]: row["orders"] for row in products} == {"seller": 0, "vendor": None}
            assert (await service._sales_summary([seller.id], day, day))["orders"] == 0

            tomorrow = day + timedelta(days=1)
            late = await service._sales_summary(ids, tomorrow, tomorrow)
            assert late["units"] is None and late["orders"] is None and late["revenue"] is None
            assert late["reported_account_days"] == 0 and late["expected_account_days"] == 2
            partial = await service._sales_summary(ids, day, tomorrow)
            assert (partial["reported_account_days"], partial["expected_account_days"]) == (2, 4)
            blank_day = (await service._sales_trend_rows(ids, day, tomorrow, "day"))[-1]
            assert blank_day["units"] is None and blank_day["revenue"] is None
            db.add(SalesData(account_id=seller.id, date=tomorrow, asin="B0EXAMPLE1",
                             units_ordered=2, ordered_product_sales=24, total_order_items=1, currency="GBP"))
            await db.flush()
            late_product, = await service._sales_product_rows([seller.id], tomorrow, tomorrow)
            assert late_product["data_source"] == "seller_provisional"
            assert (late_product["units"], late_product["revenue"]) == (2, 24)
            blank_trend, provisional = await service._sales_trend_rows([seller.id], day, tomorrow, "day")
            assert (blank_trend["units"], blank_trend["revenue"]) == (0, 0)
            assert provisional["data_source"] == "product_estimate" and provisional["units"] == 2

            from app.api.v1.exports import export_to_excel
            response = await export_to_excel(None, org, db, day, tomorrow, ids, True, False)
            legacy = load_workbook(io.BytesIO(b"".join([part async for part in response.body_iterator])), read_only=True)
            assert legacy.sheetnames == ["Summary", "Sales Data"]
            legacy_summary = list(legacy["Summary"].values)
            assert next(row[1] for row in legacy_summary if row[0] == "Order lines") is None
            assert next(row[1] for row in legacy_summary if row[0] == "Report coverage (account-days)") == "2/4"
            detail = list(legacy["Sales Data"].values)
            assert list(detail[0]) == ["Date", "ASIN", "SKU", "Units Ordered", "Revenue", "Order lines", "Currency", "Source"]
            assert any(row[1] == "B0ORDONLY1" and row[3:6] == (1, 99, None)
                       and row[-1] == "Vendor customer orders" for row in detail[1:])
            assert any(row[5] == 1 and row[-1] == "Seller orders (provisional)" for row in detail[1:])

            zipped, _ = await service.generate_csv_package(org.id, "sales", day, day, ids)
            with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
                trend_row, = csv.DictReader(archive.read("01_daily_trend.csv").decode("utf-8-sig").splitlines())
                assert trend_row["Order lines"] == trend_row["Average value per order line"] == trend_row["Units per order line"] == ""
                assert trend_row["Currency"] == "GBP"
            artifacts = ScheduledReportArtifactService(db)
            schedule = SimpleNamespace(organization_id=org.id, name="Synthetic report", report_types=["sales"],
                                       account_ids=[str(i) for i in ids], parameters={}, format="excel")
            run = SimpleNamespace(period_start=day, period_end=day)
            workbook, _, _ = await artifacts.build_artifact(schedule, run)
            wb = load_workbook(io.BytesIO(workbook), read_only=True)
            data = [row for ws in wb.worksheets for row in ws.values]
            order_row = next(row for row in data if "Order lines" in row and "Confirmed account totals" in row)
            assert order_row[order_row.index("Order lines") + 1] is None
            schedule.format = "pdf"
            pdf, _, mime = await artifacts.build_artifact(schedule, run)
            assert mime == "application/pdf" and pdf.startswith(b"%PDF-") and b"%%EOF" in pdf
    finally:
        await engine.dispose()

def test_pdf_source_and_amount_columns_fit_the_printable_area():
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import cm
    from app.services.scheduled_report_pdf_service import ScheduledOperationalPdfBuilder

    columns = ["account_name", "asin", "skus", "title", "brand", "category", "units", "revenue", "orders",
               "average_selling_price", "revenue_share", "currency", "data_source"]
    values = ["Example account", "B0EXAMPLE01", "TEST-SKU", "Example long product name and size " * 3,
              "Example brand", "Retail category", 4, 99.99, 2, 24.99, 100, "GBP", "Amazon ASIN period report"]
    builder = ScheduledOperationalPdfBuilder(title="Example", subtitle="", generated_at=datetime.now(), sections=[])
    table = builder._sheet_table({"columns": columns, "headers": [col.replace("_", " ") for col in columns],
                                  "rows": [dict(zip(columns, values))]})
    width = landscape(A4)[0] - 3 * cm - 12
    assert table.wrap(width, 500)[0] <= width + 0.001
