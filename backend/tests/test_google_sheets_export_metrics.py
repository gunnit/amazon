from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select


@pytest.fixture
def currency_scope():
    from app.models.amazon_account import AmazonAccount
    from app.services.data_extraction import DAILY_TOTAL_ASIN
    from app.services.google_sheets_service import GoogleSheetsService

    day = date(2026, 8, 1)
    with create_engine("sqlite://").begin() as connection:
        connection.exec_driver_sql("CREATE TABLE amazon_accounts (id TEXT, account_name TEXT, marketplace_country TEXT, account_type TEXT, advertising_profile_id TEXT)")
        connection.exec_driver_sql("CREATE TABLE seller_asin_periods (account_id TEXT, start_date DATE, end_date DATE, captured_at TEXT, metrics TEXT)")
        connection.exec_driver_sql("CREATE TABLE products (account_id TEXT, asin TEXT, sku TEXT, title TEXT)")
        connection.exec_driver_sql("CREATE TABLE sales_data (account_id TEXT, date DATE, asin TEXT, sku TEXT, currency TEXT, "
                                   "ordered_product_sales REAL, shipped_revenue REAL, units_ordered INT, shipped_units INT, total_order_items INT, asin_report_at TEXT, asin_revision_at TEXT)")
        connection.exec_driver_sql("CREATE TABLE advertising_campaigns (id TEXT, account_id TEXT, campaign_type TEXT, state TEXT)")
        connection.exec_driver_sql("CREATE TABLE advertising_metrics (campaign_id TEXT, date DATE, clicks INT, impressions INT, cost REAL, "
                                   "attributed_sales_7d REAL, attributed_sales_14d REAL, attributed_units_ordered_7d INT, attributed_units_ordered_14d INT, "
                                   "attributed_orders INT, attributed_orders_14d INT)")
        connection.exec_driver_sql("CREATE TABLE advertising_report_requests (id TEXT,account_id TEXT,profile_id TEXT,report_type TEXT,start_date DATE,end_date DATE,status TEXT,requested_at TEXT)")
        for country, currency, revenue, spend in [("GB", "GBP", 29, 0.4), ("DE", "EUR", 17, 1.2)]:
            account = uuid4().hex
            connection.exec_driver_sql("INSERT INTO amazon_accounts VALUES (?, ?, ?, 'SELLER', ?)", (account, country, country, account))
            connection.exec_driver_sql("INSERT INTO advertising_campaigns VALUES (?, ?, 'SP', 'enabled')", (account, account))
            connection.exec_driver_sql("INSERT INTO advertising_metrics VALUES (?, ?, 4, 1000, ?, 100, 100, 1, 1, 1, NULL)", (account, day, spend))
            for asin in [DAILY_TOTAL_ASIN, "TESTASIN"]:
                connection.exec_driver_sql("INSERT INTO sales_data VALUES (?, ?, ?, 'ABC', ?, ?, NULL, 2, NULL, 1, ?, NULL)", (account, day, asin, currency, revenue, "2026-08-03" if country == "DE" and asin == DAILY_TOTAL_ASIN else None))
        yield GoogleSheetsService(SimpleNamespace(execute=AsyncMock(side_effect=connection.execute))), select(AmazonAccount.id), day, connection


@pytest.mark.asyncio
async def test_sales_rows_and_number_formats_preserve_the_currency(currency_scope):
    service, scope, day, _ = currency_scope
    sheet = await service._collect_sales_sheet(scope, day, day)
    assert {(r["Currency"], r["Revenue"]) for r in sheet["rows"]} == {("GBP", 29), ("EUR", 17)}
    formats = service._sheet_number_formats("sales", sheet["headers"])
    assert formats[sheet["headers"].index("Revenue")]["type"] == "NUMBER"
    assert all(r["Order lines"] == 1 and r["Average value per order line"] == r["Revenue"] for r in sheet["rows"])
    assert "Orders" not in sheet["headers"] and "AOV" not in sheet["headers"]


@pytest.mark.asyncio
async def test_analytics_summary_labels_amounts_and_percentage_points(currency_scope):
    service, scope, day, _ = currency_scope
    sheet = await service._collect_analytics_sheet(scope, day, day)
    rows = {(r["Metric"], r["Currency"]): r for r in sheet["rows"]}
    assert rows[("Revenue", "GBP")]["Current Value"] == 29
    assert rows[("Average value per order line", "GBP")]["Current Value"] == 29
    assert rows[("Order lines", "")]["Current Value"] == 2
    assert rows[("Revenue", "EUR")]["Current Value"] == 17
    for currency, spend in [("GBP", 0.4), ("EUR", 1.2)]:
        assert rows[("Ad Spend", currency)]["Current Value"] == spend
        assert rows[("CTR", currency)]["Current Value"] == 0.4
        acos = rows[("ACoS", currency)]
        assert acos["Current Value"] == spend and acos["Unit"] == "%"
        assert acos["Change %"] == ""  # the previous period has no report


@pytest.mark.asyncio
async def test_sales_sheet_identifies_provisional_days_and_omits_unsupported_vendor_orders(currency_scope):
    service, scope, day, connection = currency_scope
    account = uuid4().hex
    connection.exec_driver_sql("INSERT INTO amazon_accounts VALUES (?, 'Example vendor', 'DE', 'VENDOR', NULL)", (account,))
    # Older Vendor rows can contain units copied into the order count.
    for asin, shipped in [("TESTASIN", 0), ("ORDEREDONLY", None)]:
        connection.exec_driver_sql("INSERT INTO sales_data VALUES (?, ?, ?, 'ABC', 'EUR', 20, ?, 5, ?, 5, NULL, NULL)",
                                   (account, day, asin, shipped, shipped))
    sheet = await service._collect_sales_sheet(scope, day, day)
    rows = {r["Source"]: r for r in sheet["rows"]}
    assert rows["Seller orders (provisional)"]["Revenue"] == 29
    assert rows["Seller daily ASIN report"]["Revenue"] == 17
    assert rows["Vendor shipped"]["Revenue"] == 0
    assert rows["Vendor customer orders"]["Revenue"] == 20
    for source in ["Vendor shipped", "Vendor customer orders"]:
        assert rows[source]["Order lines"] is None and rows[source]["Average value per order line"] is None


@pytest.mark.asyncio
async def test_analytics_sheet_labels_partial_retail_account_days(currency_scope):
    service, scope, day, _ = currency_scope
    result = await service._collect_analytics_sheet(scope, day, day + timedelta(days=1))
    for row in result["rows"]:
        if row["Metric"] in {"Units", "Order lines", "Revenue", "Average value per order line"}:
            assert row["Coverage"] == "2/4 account-days"
            assert row["Change %"] == ""
