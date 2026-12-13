"""Export windows and files use exactly the requested period and account scope."""
import csv
import io
import os
import zipfile
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from pptx import Presentation
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import exports, reports
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.inventory import InventoryData
from app.models.user import Organization
from app.services.export_service import ExportService
from app.services.scheduled_report_service import ScheduledReportArtifactService

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("endpoint", [
    exports.export_to_csv_package, exports.export_bundle, exports.export_excel_bundle,
    exports.export_to_excel, exports.export_to_powerpoint, reports.get_sales_data, reports.get_sales_aggregated,
])
async def test_reversed_ranges_fail_before_querying(endpoint):
    with pytest.raises(HTTPException) as exc:
        await endpoint(current_user=None, organization=None, db=None,
                       start_date=date(2026, 12, 2), end_date=date(2026, 12, 1))
    assert exc.value.status_code == 422


async def test_non_latin_report_name_can_be_downloaded(monkeypatch):
    run = SimpleNamespace(artifact_data=b"pdf content", artifact_filename="東京.pdf",
                          artifact_content_type="application/pdf")
    monkeypatch.setattr(reports.ScheduledReportService, "get_run", AsyncMock(return_value=run))
    response = await reports.download_report_schedule_run(
        uuid4(), None, SimpleNamespace(id=uuid4()), None,
    )
    assert "%E6%9D%B1%E4%BA%AC.pdf" in response.headers["content-disposition"]
    assert b"".join([part async for part in response.body_iterator]) == run.artifact_data


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_stock_as_of_end_date_per_account_across_export_formats():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            accounts = [AmazonAccount(
                organization_id=org.id, account_type=AccountType.VENDOR, account_name=name,
                marketplace_id="market", marketplace_country="IT",
            ) for name in ("North", "South", "Unselected")]
            db.add_all(accounts)
            await db.flush()
            end = date(2026, 12, 5)
            ids = [row.id for row in accounts[:2]]
            for idx, delay, asin, qty in [
                (0, -3, "PREVIOUS", 15), (0, 0, "NORTH", 4), (0, 1, "FUTURE", 1),
                (1, -2, "SOUTH", 7), (2, 0, "EXCLUDED", 2),
            ]:
                db.add(InventoryData(
                    account_id=accounts[idx].id, snapshot_date=end + timedelta(days=delay),
                    asin=asin, afn_fulfillable_quantity=qty,
                ))
            await db.flush()
            service = ExportService(db)
            empty = await service.generate_excel_report(
                [], end, end, include_sales=False, include_advertising=False,
            )
            limited = load_workbook(io.BytesIO(empty), read_only=True)
            assert not any(
                row[2] in {"NORTH", "SOUTH", "EXCLUDED"} for row in limited["Inventory Snapshot"].values
            )
            limited.close()

            partial = await service._collect_inventory_data(
                accounts[:2], False, "en", True, as_of=end - timedelta(days=3),
            )
            metrics = {row["metric"]: row["current_value"] for row in partial["summary_rows"]}
            assert metrics["Report coverage"] == "1/2"
            assert metrics["Total Available Qty"] is None
            assert [row["asin"] for row in partial["sheets"][0]["rows"]] == ["PREVIOUS"]

            expected = {("North", "2026-12-05", "NORTH"), ("South", "2026-12-03", "SOUTH")}
            for package in [
                await service.generate_csv_package(org.id, "inventory", end, end, ids),
                await service.generate_bundle_package(org.id, ["inventory"], end, end, ids),
            ]:
                with zipfile.ZipFile(io.BytesIO(package[0])) as archive:
                    rows = list(csv.reader(archive.read("01_inventory_snapshot.csv").decode("utf-8-sig").splitlines()))
                    assert {(row[1], row[0], row[2]) for row in rows[1:]} == expected

            schedule = SimpleNamespace(
                organization_id=org.id, name="Stock <b>", report_types=["inventory"],
                account_ids=[str(i) for i in ids], parameters={}, format="excel",
            )
            run = SimpleNamespace(period_start=end, period_end=end)
            artifacts = ScheduledReportArtifactService(db)
            workbook, _, _ = await artifacts.build_artifact(schedule, run)
            wb = load_workbook(io.BytesIO(workbook), read_only=True)
            stock = list(wb["Inventory Snapshot"].values)[1:]
            assert {(row[1], str(row[0])[:10], row[2]) for row in stock} == expected
            wb.close()
            schedule.format = "pdf"
            section, = await artifacts._pdf_sections(schedule, run)
            assert {row["asin"] for row in section["sheets"][0]["rows"]} == {"NORTH", "SOUTH"}
            available = next(row for row in section["summary_rows"] if row["metric"] == "Total Available Qty")
            assert available["current_value"] == 11
            # Only North has a previous reading. It cannot represent both accounts.
            assert available["change_percent"] == ""
            pdf, _, _ = await artifacts.build_artifact(schedule, run)
            assert pdf.startswith(b"%PDF-")
            pptx = await exports.export_to_powerpoint(
                None, org, db, end, end, ids, group_by=None, language="en", report_types=["inventory"],
            )
            slides = Presentation(io.BytesIO(b"".join([part async for part in pptx.body_iterator])))
            table, = [s.table for slide in slides.slides for s in slide.shapes if s.has_table]
            assert {(row.cells[1].text, row.cells[2].text, row.cells[0].text) for row in list(table.rows)[1:]} == expected
    finally:
        await engine.dispose()
