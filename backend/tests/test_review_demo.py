"""Safety and data contracts for scripts/review_demo.py. No external API or database."""
import asyncio
from collections import Counter
from datetime import date
from decimal import Decimal
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pptx import Presentation
from pptx.util import Inches

from scripts import review_data as data
from scripts import review_demo as demo


@pytest.mark.parametrize("path", [
    "accounts", "accounts/sync-all", "reports/schedules", "reports/schedules/foo/run-now",
    "google-sheets/export", "catalog-monitor/changes/approve", "catalog-monitor/changes/submit",
    "auth/forgot-password", "auth/organization/api-keys", "alerts", "catalog/import",
])
def test_local_demo_denies_actions(path):
    for method in ["POST", "PUT", "DELETE", "PATCH"]:
        assert not demo.allowed(method, "/api/v1/" + path)


def test_preview_only_allows_local_upload_and_report_actions():
    for path in ["catalog-monitor/new-items/upload", "reports/quarterly", "exports/excel",
                 "analytics/advertising/campaigns/DEMO-1/history"]:
        assert demo.allowed("POST", "/api/v1/" + path)
    demo.offline("socket.connect", (None, ("127.0.0.1", demo.PG_PORT)))
    for host in [("127.0.0.1", 5432), ("203.0.113.1", 443), ("::1", 443)]:
        with pytest.raises(PermissionError):
            demo.offline("socket.connect", (None, host))
    with pytest.raises(PermissionError):
        demo.offline("socket.getaddrinfo", ("example.com", 443))


@pytest.mark.parametrize("selection", [None, [], ["false"], ["true", "false"], ["true"]])
def test_ads_review_only_allows_simulated_local_actions(selection):
    account = "/api/v1/ads-automation/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    campaign = account + "/900001"
    simulated = selection == ["true"]
    for route in [account, campaign]:
        assert demo.allowed("GET", route, selection) == simulated
    for endpoint in ["policy", "preview", "approve", "undo"]:
        assert demo.allowed("POST", campaign + "/" + endpoint, selection) == simulated
    for endpoint in ["schema", "evidence", "sync", "submit", "schedule", "approve/extra"]:
        for method in ["GET", "POST", "PUT", "DELETE", "PATCH"]:
            assert not demo.allowed(method, campaign + "/" + endpoint, selection)


def test_demo_seed_refuses_other_databases_and_existing_users(monkeypatch, tmp_path):
    db = SimpleNamespace(scalar=AsyncMock(), get_bind=lambda: SimpleNamespace(url=url))
    url = SimpleNamespace(host="127.0.0.1", port=5432, username="review", database="postgres")
    monkeypatch.setattr(data.settings, "APP_ENV", "development")
    monkeypatch.setattr(data.settings, "ENABLE_INPROCESS_SCHEDULER", False)
    monkeypatch.setattr(data.settings, "DEV_FIXTURE_AMAZON_DIR", str(tmp_path / "fixtures"))
    with pytest.raises(RuntimeError, match="empty private database"):
        asyncio.run(data.populate(db, demo.ORIGIN))
    db.scalar.assert_not_called()
    url.port = demo.PG_PORT
    db.scalar.side_effect = [None, "existing user"]
    with pytest.raises(RuntimeError, match="empty private database"):
        asyncio.run(data.populate(db, demo.ORIGIN))
    assert not list(tmp_path.iterdir())


def test_demo_pptx_always_labeled():
    ppt = Presentation()
    for _ in range(2):
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        table = slide.shapes.add_table(1, 1, 0, 0, Inches(4), Inches(1)).table
        table.cell(0, 0).text = "Dato effettivo"
    out = io.BytesIO()
    ppt.save(out)
    marked = Presentation(io.BytesIO(demo.mark_slides(out.getvalue())))
    for slide in marked.slides:
        assert slide.shapes[0].table.cell(0, 0).text == "Dato simulato"
        assert "DEMO" in slide.shapes[-1].text


def test_vendor_uses_distinct_windows_and_recomputes_ratios():
    rows = [data.product_ad("V", "C", "B0TEST0001", date(2026, 12, day), 14, True)
            for day in range(1, 17)]
    assert sum(r["attributed_sales_14d"] for r in rows) > sum(r["attributed_sales_7d"] for r in rows)
    for row in rows:
        assert data.ratios(row, True)["roas"] * row["cost"] == pytest.approx(row["attributed_sales_14d"])
        assert data.ratios(row, False)["roas"] * row["cost"] == pytest.approx(row["attributed_sales_7d"])


def test_order_dates_quantities_and_returns_reconcile(monkeypatch):
    captured = {}
    async def collect(db, model, records):
        captured.setdefault(model, []).extend(records)
    monkeypatch.setattr(data, "write", collect)
    rows, _ = data.seed._sales_rows("S", date(2026, 10, 1), 31)
    asyncio.run(data.seller_orders(None, rows, date(2026, 10, 31)))
    counts, revenue = Counter(), Counter()
    for order in captured[data.Order]:
        day = order["purchase_date"].date()
        counts[day] += 1
        revenue[day] += order["order_total"]
    for row in rows:
        if row["asin"] == data.seed.DAILY_TOTAL_ASIN:
            assert counts[row["date"]] == row["total_order_items"]
            assert revenue[row["date"]] == Decimal(str(row["ordered_product_sales"]))
    references = {o["amazon_order_id"] for o in captured[data.Order]}
    assert captured[data.seed.ReturnData]
    assert all(r["amazon_order_id"] in references and r["return_date"].month == 10 for r in captured[data.seed.ReturnData])
