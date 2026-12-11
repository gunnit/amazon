"""Export service for generating Excel, PowerPoint, and CSV packages."""
from __future__ import annotations

import csv
import io
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import UUID

from sqlalchemy import Date, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics
from app.models.amazon_account import AmazonAccount
from app.models.inventory import InventoryData
from app.models.product import Product
from app.models.sales_data import SalesData
from app.services.ads_attribution import complete_sum, console_sales, console_units
from app.services.catalog_service import _marketplace_currency
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale, total_order_items_expr
from app.services.seller_product_reports import export_product_source

Language = Literal["en", "it"]
ReportType = Literal["sales", "inventory", "advertising"]

LOW_STOCK_THRESHOLD = 10
AT_RISK_THRESHOLD = 25

TRANSLATIONS: dict[str, dict[str, str]] = {
    "en": {
        "section": "Section",
        "metric": "Metric",
        "current_value": "Current Value",
        "previous_value": "Previous Value",
        "change_percent": "Change %",
        "unit": "Unit",
        "notes": "Notes",
        "report_date": "Date",
        "snapshot_date": "Snapshot Date",
        "period_start": "Period Start",
        "period_end": "Period End",
        "generated_at": "Generated At",
        "account_name": "Account",
        "report_type": "Report Type",
        "report_scope": "Report Scope",
        "comparison_basis": "Comparison Basis",
        "group_by": "Group By",
        "asin": "ASIN",
        "sku": "SKU",
        "fnsku": "FNSKU",
        "title": "Title",
        "brand": "Brand",
        "category": "Category",
        "units": "Units",
        "revenue": "Revenue",
        "orders": "Orders",
        "currency": "Currency",
        "report_coverage": "Report coverage",
        "coverage_full": "Complete",
        "coverage_partial": "Partial",
        "coverage_none": "No reports",
        "average_order_value": "Average Order Value",
        "average_selling_price": "Average Selling Price",
        "units_per_order": "Units per Order",
        "revenue_share": "Revenue Share %",
        "total_skus": "Total SKUs",
        "exported_rows": "Exported Rows",
        "total_available": "Total Available Qty",
        "total_inbound": "Total Inbound Qty",
        "reserved_quantity": "Reserved Qty",
        "low_stock_skus": "Low Stock SKUs",
        "fba_fulfillable": "FBA Fulfillable",
        "mfn_fulfillable": "MFN Fulfillable",
        "inbound_working": "Inbound Working",
        "inbound_shipped": "Inbound Shipped",
        "inbound_total": "Inbound Total",
        "total_fba_quantity": "Total FBA Qty",
        "stock_status": "Stock Status",
        "stock_severity": "Severity",
        "campaign_id": "Campaign ID",
        "campaign_name": "Campaign",
        "campaign_type": "Campaign Type",
        "campaign_state": "State",
        "daily_budget": "Daily Budget",
        "impressions": "Impressions",
        "clicks": "Clicks",
        "spend": "Spend",
        "attributed_sales": "Attributed Sales",
        "attributed_units": "Attributed Units",
        "ctr": "CTR",
        "cpc": "CPC",
        "acos": "ACoS",
        "roas": "ROAS",
        "active_asins": "Active ASINs",
        "active_campaigns": "Active Campaigns",
        "metadata": "Metadata",
        "performance": "Performance",
        "catalog": "Catalog",
        "inventory": "Inventory",
        "advertising": "Advertising",
        "sales_report": "Sales Report",
        "inventory_report": "Inventory Report",
        "advertising_report": "Advertising Report",
        "all_accounts": "All selected accounts",
        "low_stock_only_on": "Low-stock filter enabled",
        "low_stock_only_off": "Full inventory snapshot",
        "day": "Day",
        "week": "Week",
        "month": "Month",
        "currency_unit": "currency",
        "units_unit": "units",
        "orders_unit": "orders",
        "percent_unit": "%",
        "count_unit": "count",
        "status_out_of_stock": "Out of Stock",
        "status_low_stock": "Low Stock",
        "status_at_risk": "At Risk",
        "status_healthy": "Healthy",
        "severity_critical": "Critical",
        "severity_high": "High",
        "severity_medium": "Medium",
        "severity_low": "Low",
        "summary_notes_sales": "Compared with the immediately preceding period.",
        "summary_notes_inventory": "Compared with the previous available inventory snapshot.",
        "summary_notes_advertising": "Compared with the immediately preceding period.",
        "low_stock_note": f"Threshold: available quantity below {LOW_STOCK_THRESHOLD}.",
        "cover_sheet": "Cover",
        "cover_title": "Inthezon — Report",
        "cover_period": "Period",
        "cover_report_types": "Report Types",
        "cover_data_source": "Data Source",
        "cover_data_source_value": "Source: Amazon SP-API",
        "sheet_sales_trend": "Sales Trend",
        "sheet_product_performance": "Product Performance",
        "sheet_category_breakdown": "Category Breakdown",
        "sheet_inventory_snapshot": "Inventory Snapshot",
        "sheet_low_stock": "Low Stock",
        "sheet_campaign_performance": "Campaign Performance",
        "sheet_campaign_rollup": "Campaign Rollup",
        "data_sources": "Data Sources",
        "note_per_asin_totals": "Account totals use the reported account-days. ASIN figures use the source indicated on each row and may cover a different period.",
        "no_data_available": "No data available for the selected period.",
        "revenue_confirmed": "Revenue (confirmed sales)",
        "revenue_by_asin": "Revenue by ASIN",
        "skus": "SKUs",
        "source_note_title": "Note on data source",
        "note_revenue_source": "The Source column identifies the Amazon report or provisional order data for each row.",
        "data_source": "Source",
        "account_days_unit": "reported / expected account-days",
        "daily_report": "Amazon daily account report",
        "product_estimate": "Product estimate (daily account report unavailable)",
        "unreported": "No daily report",
        "seller_period": "Amazon ASIN period report",
        "seller_daily": "Amazon daily ASIN report",
        "seller_provisional": "Seller orders (provisional)",
        "vendor_shipped": "Vendor shipped sales",
        "vendor_ordered": "Vendor ordered sales",
        "combined_reports": "Multiple Amazon reports",
    },
    "it": {
        "section": "Sezione",
        "metric": "Metrica",
        "current_value": "Valore Attuale",
        "previous_value": "Valore Precedente",
        "change_percent": "Variazione %",
        "unit": "Unità",
        "notes": "Note",
        "report_date": "Data",
        "snapshot_date": "Data Snapshot",
        "period_start": "Inizio Periodo",
        "period_end": "Fine Periodo",
        "generated_at": "Generato Il",
        "account_name": "Account",
        "report_type": "Tipo Report",
        "report_scope": "Ambito Report",
        "comparison_basis": "Base Confronto",
        "group_by": "Raggruppamento",
        "asin": "ASIN",
        "sku": "SKU",
        "fnsku": "FNSKU",
        "title": "Titolo",
        "brand": "Brand",
        "category": "Categoria",
        "units": "Unità",
        "revenue": "Fatturato",
        "orders": "Ordini",
        "currency": "Valuta",
        "report_coverage": "Copertura dei report",
        "coverage_full": "Completa",
        "coverage_partial": "Parziale",
        "coverage_none": "Nessun report",
        "average_order_value": "Valore Medio Ordine",
        "average_selling_price": "Prezzo Medio Vendita",
        "units_per_order": "Unità per Ordine",
        "revenue_share": "Quota Fatturato %",
        "total_skus": "SKU Totali",
        "exported_rows": "Righe Esportate",
        "total_available": "Quantità Disponibile Totale",
        "total_inbound": "Quantità In Arrivo Totale",
        "reserved_quantity": "Quantità Riservata",
        "low_stock_skus": "SKU a Bassa Scorta",
        "fba_fulfillable": "FBA Disponibile",
        "mfn_fulfillable": "MFN Disponibile",
        "inbound_working": "Inbound In Lavorazione",
        "inbound_shipped": "Inbound Spedito",
        "inbound_total": "Inbound Totale",
        "total_fba_quantity": "Quantità FBA Totale",
        "stock_status": "Stato Stock",
        "stock_severity": "Severità",
        "campaign_id": "ID Campagna",
        "campaign_name": "Campagna",
        "campaign_type": "Tipo Campagna",
        "campaign_state": "Stato",
        "daily_budget": "Budget Giornaliero",
        "impressions": "Impression",
        "clicks": "Clic",
        "spend": "Spesa",
        "attributed_sales": "Vendite Attribuite",
        "attributed_units": "Unità Attribuite",
        "ctr": "CTR",
        "cpc": "CPC",
        "acos": "ACoS",
        "roas": "ROAS",
        "active_asins": "ASIN Attivi",
        "active_campaigns": "Campagne Attive",
        "metadata": "Metadati",
        "performance": "Prestazioni",
        "catalog": "Catalogo",
        "inventory": "Inventario",
        "advertising": "Pubblicità",
        "sales_report": "Report Vendite",
        "inventory_report": "Report Inventario",
        "advertising_report": "Report Pubblicità",
        "all_accounts": "Tutti gli account selezionati",
        "low_stock_only_on": "Filtro bassa scorta attivo",
        "low_stock_only_off": "Snapshot inventario completo",
        "day": "Giorno",
        "week": "Settimana",
        "month": "Mese",
        "currency_unit": "valuta",
        "units_unit": "unità",
        "orders_unit": "ordini",
        "percent_unit": "%",
        "count_unit": "conteggio",
        "status_out_of_stock": "Esaurito",
        "status_low_stock": "Bassa Scorta",
        "status_at_risk": "A Rischio",
        "status_healthy": "Sano",
        "severity_critical": "Critica",
        "severity_high": "Alta",
        "severity_medium": "Media",
        "severity_low": "Bassa",
        "summary_notes_sales": "Confrontato con il periodo immediatamente precedente.",
        "summary_notes_inventory": "Confrontato con lo snapshot inventario precedente disponibile.",
        "summary_notes_advertising": "Confrontato con il periodo immediatamente precedente.",
        "low_stock_note": f"Soglia: quantità disponibile inferiore a {LOW_STOCK_THRESHOLD}.",
        "cover_sheet": "Copertina",
        "cover_title": "Inthezon — Report",
        "cover_period": "Periodo",
        "cover_report_types": "Tipi di Report",
        "cover_data_source": "Fonte Dati",
        "cover_data_source_value": "Fonte: Amazon SP-API",
        "sheet_sales_trend": "Andamento Vendite",
        "sheet_product_performance": "Performance Prodotti",
        "sheet_category_breakdown": "Ripartizione per Categoria",
        "sheet_inventory_snapshot": "Snapshot Inventario",
        "sheet_low_stock": "Scorte Basse",
        "sheet_campaign_performance": "Performance Campagne",
        "sheet_campaign_rollup": "Riepilogo Campagne",
        "data_sources": "Fonti Dati",
        "note_per_asin_totals": "I totali account includono i giorni-account pubblicati. I valori per ASIN usano la fonte indicata per riga e possono coprire un periodo diverso.",
        "no_data_available": "Nessun dato disponibile per il periodo selezionato.",
        "revenue_confirmed": "Fatturato (vendite confermate)",
        "revenue_by_asin": "Fatturato per ASIN",
        "skus": "SKU",
        "source_note_title": "Nota sulla fonte dei dati",
        "note_revenue_source": "La colonna Fonte indica il report Amazon o i dati provvisori degli ordini per ogni riga.",
        "data_source": "Fonte",
        "account_days_unit": "giorni-account pubblicati / previsti",
        "daily_report": "Report giornaliero account Amazon",
        "product_estimate": "Stima per prodotto (report giornaliero account assente)",
        "unreported": "Nessun report giornaliero",
        "seller_period": "Report Amazon per ASIN del periodo",
        "seller_daily": "Report giornaliero Amazon per ASIN",
        "seller_provisional": "Ordini Seller (provvisori)",
        "vendor_shipped": "Vendite spedite Vendor",
        "vendor_ordered": "Vendite ordinate Vendor",
        "combined_reports": "Più report Amazon",
    },
}


def _as_float(value: Any) -> float:
    """Normalize Decimal-like values to floats."""
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _as_int(value: Any) -> int:
    """Normalize nullable numeric values to ints."""
    if value is None:
        return 0
    return int(value)


def _round(value: float, digits: int = 2) -> float:
    """Round floats consistently for CSV output."""
    return round(value, digits)


def _percent_change(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    """Compute percentage change from previous to current."""
    if previous is None or current is None:
        return None
    if previous == 0:
        return 100.0 if current and current > 0 else 0.0
    return ((current or 0.0) - previous) / previous * 100


def _previous_period(start_date: date, end_date: date) -> tuple[date, date]:
    """Return the immediately preceding period with matching inclusive length."""
    period_days = (end_date - start_date).days + 1
    prev_end = start_date - timedelta(days=1)
    prev_start = prev_end - timedelta(days=period_days - 1)
    return prev_start, prev_end


def _safe_divide(numerator: float, denominator: float) -> float:
    """Divide safely, returning zero when the denominator is missing."""
    if denominator == 0:
        return 0.0
    return numerator / denominator


def _trend_period_start(value: date, group_by: str) -> date:
    """Normalize a date to the start of its trend bucket (matches date_trunc)."""
    if group_by == "month":
        return value.replace(day=1)
    if group_by == "week":
        # Postgres date_trunc('week', ...) anchors on Monday.
        return value - timedelta(days=value.weekday())
    return value


def _trend_period_buckets(start_date: date, end_date: date, group_by: str) -> list[date]:
    """Return every ordered bucket start between start/end for the chosen grain.

    Used to zero-fill the revenue trend so sparse data still renders one column
    per period instead of collapsing to a single bar.
    """
    if start_date > end_date:
        return []
    buckets: list[date] = []
    current = _trend_period_start(start_date, group_by)
    while current <= end_date:
        buckets.append(current)
        if group_by == "month":
            current = (current.replace(day=1) + timedelta(days=32)).replace(day=1)
        elif group_by == "week":
            current = current + timedelta(weeks=1)
        else:
            current = current + timedelta(days=1)
    return buckets


_CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}

# Excel number format for monetary cells. Cells stay numeric (so totals remain
# exact and computable); an Italian Excel renders this as 1.234.567,89 €.
EUR_MONEY_FORMAT = '#,##0.00\\ "€"'
# Data-sheet columns that always hold monetary amounts. The summary sheet's
# current/previous columns are intentionally excluded because they mix money,
# units and counts in a single column.
_MONEY_COLUMNS = {
    "revenue",
    "average_order_value",
    "average_selling_price",
    "spend",
    "attributed_sales",
    "daily_budget",
    "cpc",
}


def format_money_eu(value: float, currency: str = "EUR") -> str:
    """Format a monetary value in European/Italian style (1.234.567,89)."""
    formatted = f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    symbol = _CURRENCY_SYMBOLS.get(currency)
    if symbol:
        return f"{formatted} {symbol}"
    return f"{formatted} {currency}"


def format_int_eu(value: float) -> str:
    """Format an integer with European thousands separators (1.234.567)."""
    return f"{int(round(value)):,}".replace(",", ".")


def format_ratio_eu(value: float, digits: int = 2) -> str:
    """Format a ratio/percentage with the Italian decimal comma (3,56)."""
    formatted = f"{float(value or 0):,.{digits}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


class ExportService:
    """Service for exporting data to various formats."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def generate_excel_report(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
        include_sales: bool = True,
        include_inventory: bool = True,
        include_advertising: bool = True,
    ) -> bytes:
        """Generate comprehensive Excel report."""
        from openpyxl import Workbook

        from app.services.excel_templates import TEMPLATES, ExcelTemplateRenderer

        lang: Language = "en"
        renderer = ExcelTemplateRenderer(TEMPLATES["corporate"])

        query = select(AmazonAccount).order_by(AmazonAccount.account_name)
        if account_ids:
            query = query.where(AmazonAccount.id.in_(account_ids))
        result = await self.db.execute(query)
        accounts = result.scalars().all()

        report_types: list[ReportType] = []
        if include_sales:
            report_types.append("sales")
        if include_inventory:
            report_types.append("inventory")
        if include_advertising:
            report_types.append("advertising")

        wb = Workbook()
        wb.remove(wb.active)

        for report_type in report_types:
            if report_type == "sales":
                collected = await self._collect_sales_data(accounts, start_date, end_date, "day", lang, True)
            elif report_type == "inventory":
                collected = await self._collect_inventory_data(accounts, False, lang, True)
            else:
                collected = await self._collect_advertising_data(accounts, start_date, end_date, lang, True)

            summary_columns = collected["summary_columns"]
            summary_headers = [self._text(lang, c) for c in summary_columns]
            ws_summary = wb.create_sheet(title=self._text(lang, f"{report_type}_report")[:31])
            next_row = renderer.write_title_banner(
                ws_summary,
                title=self._text(lang, f"{report_type}_report"),
                subtitle=f"{start_date.isoformat()} — {end_date.isoformat()}",
                metadata_rows=[
                    (self._text(lang, "account_name"), self._accounts_label(accounts, lang)),
                    (self._text(lang, "generated_at"), datetime.utcnow().strftime("%Y-%m-%d %H:%M")),
                ],
            )
            renderer.write_summary_sheet(
                ws_summary, collected["summary_rows"], summary_columns, summary_headers, start_row=next_row
            )

            for sheet_info in collected["sheets"]:
                ws = wb.create_sheet(title=sheet_info["name"][:31])
                cols = sheet_info["columns"]
                hdrs = [self._text(lang, c) for c in cols]
                renderer.write_data_sheet(ws, sheet_info["rows"], cols, hdrs)
                if not sheet_info["rows"]:
                    ws.cell(row=3, column=1, value=self._text(lang, "no_data_available"))

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        return output.getvalue()

    async def generate_csv_package(
        self,
        organization_id: UUID,
        report_type: ReportType,
        start_date: date,
        end_date: date,
        account_ids: Optional[list[UUID]] = None,
        group_by: str = "day",
        low_stock_only: bool = False,
        language: Language = "en",
        include_comparison: bool = True,
    ) -> tuple[bytes, str]:
        """Generate a professional CSV package as a ZIP archive."""
        lang: Language = "it" if language == "it" else "en"
        accounts = await self._get_accounts(organization_id, account_ids)

        if report_type == "sales":
            files = await self._build_sales_package(accounts, start_date, end_date, group_by, lang, include_comparison)
        elif report_type == "inventory":
            files = await self._build_inventory_package(accounts, low_stock_only, lang, include_comparison)
        else:
            files = await self._build_advertising_package(accounts, start_date, end_date, lang, include_comparison)

        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
            for filename, data in files:
                zip_file.writestr(filename, data)

        archive.seek(0)
        filename = f"inthezon_{report_type}_report_{start_date}_{end_date}_professional_{lang}.zip"
        return archive.getvalue(), filename

    async def generate_bundle_package(
        self,
        organization_id: UUID,
        report_types: list[ReportType],
        start_date: date,
        end_date: date,
        account_ids: Optional[list[UUID]] = None,
        group_by: str = "day",
        low_stock_only: bool = False,
        language: Language = "en",
        include_comparison: bool = True,
    ) -> tuple[bytes, str]:
        """Generate a bundled ZIP containing CSVs for multiple report types."""
        lang: Language = "it" if language == "it" else "en"
        accounts = await self._get_accounts(organization_id, account_ids)

        all_files: list[tuple[str, str]] = []
        for report_type in report_types:
            if report_type == "sales":
                files = await self._build_sales_package(accounts, start_date, end_date, group_by, lang, include_comparison)
            elif report_type == "inventory":
                files = await self._build_inventory_package(accounts, low_stock_only, lang, include_comparison)
            else:
                files = await self._build_advertising_package(accounts, start_date, end_date, lang, include_comparison)
            all_files.extend(files)

        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
            for fname, data in all_files:
                zip_file.writestr(fname, data)

        archive.seek(0)
        filename = f"inthezon_export_{start_date}_{end_date}_{lang}.zip"
        return archive.getvalue(), filename

    async def generate_excel_bundle(
        self,
        organization_id: UUID,
        report_types: list[ReportType],
        start_date: date,
        end_date: date,
        template: str = "corporate",
        account_ids: Optional[list[UUID]] = None,
        group_by: str = "day",
        low_stock_only: bool = False,
        language: Language = "en",
        include_comparison: bool = True,
    ) -> tuple[bytes, str]:
        """Generate a styled Excel workbook with multiple report sheets."""
        from openpyxl import Workbook

        from app.services.excel_templates import TEMPLATES, ExcelTemplateRenderer

        lang: Language = "it" if language == "it" else "en"
        style = TEMPLATES.get(template, TEMPLATES["corporate"])
        renderer = ExcelTemplateRenderer(style)
        accounts = await self._get_accounts(organization_id, account_ids)

        wb = Workbook()
        # Remove default sheet — we'll create named ones
        wb.remove(wb.active)

        self._write_cover_sheet(wb, renderer, accounts, report_types, start_date, end_date, lang)

        for report_type in report_types:
            if report_type == "sales":
                collected = await self._collect_sales_data(accounts, start_date, end_date, group_by, lang, include_comparison)
            elif report_type == "inventory":
                collected = await self._collect_inventory_data(accounts, low_stock_only, lang, include_comparison)
            else:
                collected = await self._collect_advertising_data(accounts, start_date, end_date, lang, include_comparison)

            # Summary sheet
            summary_rows = collected["summary_rows"]
            summary_columns = collected["summary_columns"]
            summary_headers = [self._text(lang, c) for c in summary_columns]
            ws_summary = wb.create_sheet(title=self._text(lang, f"{report_type}_report")[:31])
            next_row = renderer.write_title_banner(
                ws_summary,
                title=self._text(lang, f"{report_type}_report"),
                subtitle=f"{start_date.isoformat()} — {end_date.isoformat()}",
                metadata_rows=[
                    (self._text(lang, "account_name"), self._accounts_label(accounts, lang)),
                    (self._text(lang, "generated_at"), datetime.utcnow().strftime("%Y-%m-%d %H:%M")),
                ],
            )
            renderer.write_summary_sheet(ws_summary, summary_rows, summary_columns, summary_headers, start_row=next_row)

            # Data sheets
            for sheet_info in collected["sheets"]:
                ws = wb.create_sheet(title=sheet_info["name"][:31])
                cols = sheet_info["columns"]
                overrides = sheet_info.get("header_overrides") or {}
                hdrs = [self._text(lang, overrides.get(c, c)) for c in cols]
                start_row = 1
                note_key = sheet_info.get("note")
                if note_key:
                    start_row = self._write_sheet_note(ws, renderer, len(cols), lang, note_key)
                money_formats = {c: EUR_MONEY_FORMAT for c in cols if c in _MONEY_COLUMNS}
                if "currency" in cols and {r.get("currency") for r in sheet_info["rows"]} != {"EUR"}:
                    # Each row carries its native ISO currency in the currency column.
                    money_formats = {key: "#,##0.00" for key in money_formats}
                renderer.write_data_sheet(
                    ws, sheet_info["rows"], cols, hdrs, start_row=start_row,
                    number_formats=money_formats,
                )
                if not sheet_info["rows"]:
                    ws.cell(row=start_row + 2, column=1, value=self._text(lang, "no_data_available"))

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        filename = f"inthezon_export_{start_date}_{end_date}_{lang}_{style.name}.xlsx"
        return output.getvalue(), filename

    def _write_cover_sheet(
        self,
        wb: Any,
        renderer: Any,
        accounts: list[AmazonAccount],
        report_types: list[ReportType],
        start_date: date,
        end_date: date,
        lang: Language,
    ) -> None:
        """Prepend a branded cover sheet using the template title banner."""
        ws = wb.create_sheet(title=self._text(lang, "cover_sheet")[:31], index=0)
        report_labels = ", ".join(self._text(lang, f"{rt}_report") for rt in report_types)
        renderer.write_title_banner(
            ws,
            title=self._text(lang, "cover_title"),
            subtitle=self._accounts_label(accounts, lang),
            metadata_rows=[
                (self._text(lang, "cover_period"), f"{start_date.isoformat()} — {end_date.isoformat()}"),
                (self._text(lang, "cover_report_types"), report_labels),
                (self._text(lang, "generated_at"), datetime.utcnow().strftime("%Y-%m-%d %H:%M")),
                (self._text(lang, "cover_data_source"), self._text(lang, "cover_data_source_value")),
            ],
        )
        ws.column_dimensions["A"].width = 22
        ws.column_dimensions["B"].width = 48
        ws.sheet_view.showGridLines = False

    def _write_sheet_note(
        self,
        ws: Any,
        renderer: Any,
        num_cols: int,
        lang: Language,
        note_key: str,
    ) -> int:
        """Write a visible coloured note banner at the top of a sheet.

        Returns the row where the data table should start.
        """
        from openpyxl.styles import Alignment, Font, PatternFill

        span = max(num_cols, 4)
        title = self._text(lang, "source_note_title")
        body = self._text(lang, note_key)

        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
        cell = ws.cell(row=1, column=1, value=f"⚠ {title}")
        cell.font = Font(name="Calibri", bold=True, size=11, color="7A4F01")
        cell.fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")
        cell.alignment = Alignment(horizontal="left", vertical="center", indent=1)

        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=span)
        cell = ws.cell(row=2, column=1, value=body)
        cell.font = Font(name="Calibri", size=10, color="7A4F01")
        cell.fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True, indent=1)
        ws.row_dimensions[2].height = 32
        return 4

    # ── Data collectors (shared by CSV and Excel) ─────────────────────

    async def _collect_sales_data(
        self,
        accounts: list[AmazonAccount],
        start_date: date,
        end_date: date,
        group_by: str,
        lang: Language,
        include_comparison: bool,
    ) -> dict[str, Any]:
        """Collect all sales data for export rendering."""
        account_ids = self._account_ids(accounts)
        prev_start, prev_end = _previous_period(start_date, end_date)
        current_summary = await self._sales_summary(account_ids, start_date, end_date)
        previous_summary = await self._sales_summary(account_ids, prev_start, prev_end) if include_comparison else None
        trend_rows = await self._sales_trend_rows(account_ids, start_date, end_date, group_by)
        product_rows = await self._sales_product_rows(account_ids, start_date, end_date)
        category_rows = await self._sales_category_rows(account_ids, start_date, end_date)

        summary_rows = [
            self._metric_row(lang, "metadata", "report_type", self._text(lang, "sales_report")),
            self._metric_row(lang, "metadata", "period_start", start_date),
            self._metric_row(lang, "metadata", "period_end", end_date),
            self._metric_row(lang, "metadata", "generated_at", datetime.utcnow()),
            self._metric_row(lang, "metadata", "account_name", self._accounts_label(accounts, lang)),
            self._metric_row(lang, "metadata", "group_by", self._text(lang, group_by)),
        ]

        if include_comparison:
            summary_rows.append(
                self._metric_row(
                    lang, "metadata", "comparison_basis",
                    f"{prev_start.isoformat()} -> {prev_end.isoformat()}",
                    notes_key="summary_notes_sales",
                )
            )

        def coverage(summary):
            return f"{summary['reported_account_days']}/{summary['expected_account_days']}"

        summary_rows.append(self._metric_row(
            lang, "metadata", "report_coverage", coverage(current_summary),
            coverage(previous_summary) if previous_summary else "", unit_key="account_days_unit",
        ))
        for rows in (trend_rows, product_rows, category_rows):
            for row in rows:
                row["data_source"] = self._text(lang, row["data_source"])

        current_money = current_summary["by_currency"]
        previous_money = previous_summary["by_currency"] if previous_summary else {}
        for currency in sorted(current_money.keys() | previous_money.keys()):
            for label, field in (("revenue_confirmed", "revenue"), ("average_order_value", "average_order_value"),
                                 ("average_selling_price", "average_selling_price")):
                current = current_money.get(currency, {}).get(field)
                previous = previous_money.get(currency, {}).get(field)
                summary_rows.append(self._metric_row(lang, "performance", label, current, previous,
                                                     _percent_change(current, previous), currency))
        summary_rows.extend([
            self._metric_row(lang, "performance", "units", current_summary["units"],
                             previous_summary["units"] if previous_summary else "",
                             _percent_change(current_summary["units"], previous_summary["units"]) if previous_summary else None, "units_unit"),
            self._metric_row(lang, "performance", "orders", current_summary["orders"],
                             previous_summary["orders"] if previous_summary else "",
                             _percent_change(current_summary["orders"], previous_summary["orders"]) if previous_summary else None, "orders_unit"),
            self._metric_row(lang, "performance", "units_per_order", current_summary["units_per_order"],
                             previous_summary["units_per_order"] if previous_summary else "",
                             _percent_change(current_summary["units_per_order"], previous_summary["units_per_order"]) if previous_summary else None, "units_unit"),
            self._metric_row(lang, "catalog", "active_asins", current_summary["active_asins"],
                             previous_summary["active_asins"] if previous_summary else "",
                             _percent_change(float(current_summary["active_asins"]), float(previous_summary["active_asins"])) if previous_summary else None, "count_unit"),
        ])

        summary_rows.append(
            self._metric_row(lang, "metadata", "data_sources", "", notes_key="note_per_asin_totals")
        )

        summary_columns = ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"]
        trend_columns = ["report_date", "revenue", "units", "orders", "average_order_value", "average_selling_price", "units_per_order", "currency", "data_source"]
        product_columns = ["account_name", "asin", "skus", "title", "brand", "category", "units", "revenue", "orders", "average_selling_price", "revenue_share", "currency", "data_source"]
        category_columns = ["category", "revenue", "units", "orders", "average_order_value", "average_selling_price", "revenue_share", "currency", "data_source"]

        return {
            "summary_rows": summary_rows,
            "summary_columns": summary_columns,
            "sheets": [
                {"name": self._text(lang, "sheet_sales_trend"), "rows": trend_rows, "columns": trend_columns},
                {
                    "name": self._text(lang, "sheet_product_performance"),
                    "rows": product_rows,
                    "columns": product_columns,
                    "note": "note_revenue_source",
                    "header_overrides": {"revenue": "revenue_by_asin"},
                },
                {
                    "name": self._text(lang, "sheet_category_breakdown"),
                    "rows": category_rows,
                    "columns": category_columns,
                    "note": "note_revenue_source",
                    "header_overrides": {"revenue": "revenue_by_asin"},
                },
            ],
        }

    async def _collect_inventory_data(
        self,
        accounts: list[AmazonAccount],
        low_stock_only: bool,
        lang: Language,
        include_comparison: bool,
    ) -> dict[str, Any]:
        """Collect all inventory data for export rendering."""
        account_ids = self._account_ids(accounts)
        current_snapshot = await self._latest_snapshot_date(account_ids)
        previous_snapshot = await self._latest_snapshot_date(account_ids, before_date=current_snapshot) if include_comparison and current_snapshot else None
        current_rows = await self._inventory_snapshot_rows(account_ids, current_snapshot, lang) if current_snapshot else []
        previous_rows = await self._inventory_snapshot_rows(account_ids, previous_snapshot, lang) if previous_snapshot else []

        current_metrics = self._inventory_metrics(current_rows, low_stock_only)
        previous_metrics = self._inventory_metrics(previous_rows, low_stock_only) if previous_rows else None
        low_stock_rows = [row for row in current_rows if row["total_available"] < LOW_STOCK_THRESHOLD]
        snapshot_rows = low_stock_rows if low_stock_only else current_rows

        summary_rows = [
            self._metric_row(lang, "metadata", "report_type", self._text(lang, "inventory_report")),
            self._metric_row(lang, "metadata", "generated_at", datetime.utcnow()),
            self._metric_row(lang, "metadata", "account_name", self._accounts_label(accounts, lang)),
            self._metric_row(lang, "metadata", "snapshot_date", current_snapshot or ""),
            self._metric_row(lang, "metadata", "report_scope", self._text(lang, "low_stock_only_on" if low_stock_only else "low_stock_only_off")),
        ]

        if include_comparison:
            summary_rows.append(
                self._metric_row(lang, "metadata", "comparison_basis", previous_snapshot or "", notes_key="summary_notes_inventory")
            )

        summary_rows.extend([
            self._metric_row(lang, "inventory", "total_skus", current_metrics["total_skus"],
                             previous_metrics["total_skus"] if previous_metrics else "",
                             _percent_change(float(current_metrics["total_skus"]), float(previous_metrics["total_skus"])) if previous_metrics else None, "count_unit"),
            self._metric_row(lang, "inventory", "exported_rows", current_metrics["exported_rows"],
                             previous_metrics["exported_rows"] if previous_metrics else "",
                             _percent_change(float(current_metrics["exported_rows"]), float(previous_metrics["exported_rows"])) if previous_metrics else None, "count_unit",
                             notes_key="low_stock_note" if low_stock_only else ""),
            self._metric_row(lang, "inventory", "total_available", current_metrics["total_available"],
                             previous_metrics["total_available"] if previous_metrics else "",
                             _percent_change(current_metrics["total_available"], previous_metrics["total_available"]) if previous_metrics else None, "units_unit"),
            self._metric_row(lang, "inventory", "total_inbound", current_metrics["total_inbound"],
                             previous_metrics["total_inbound"] if previous_metrics else "",
                             _percent_change(current_metrics["total_inbound"], previous_metrics["total_inbound"]) if previous_metrics else None, "units_unit"),
            self._metric_row(lang, "inventory", "reserved_quantity", current_metrics["reserved_quantity"],
                             previous_metrics["reserved_quantity"] if previous_metrics else "",
                             _percent_change(current_metrics["reserved_quantity"], previous_metrics["reserved_quantity"]) if previous_metrics else None, "units_unit"),
            self._metric_row(lang, "inventory", "low_stock_skus", current_metrics["low_stock_skus"],
                             previous_metrics["low_stock_skus"] if previous_metrics else "",
                             _percent_change(float(current_metrics["low_stock_skus"]), float(previous_metrics["low_stock_skus"])) if previous_metrics else None, "count_unit",
                             notes_key="low_stock_note"),
        ])

        summary_columns = ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"]
        inv_columns = [
            "snapshot_date", "account_name", "asin", "sku", "fnsku", "title", "brand", "category",
            "fba_fulfillable", "mfn_fulfillable", "total_available", "inbound_working", "inbound_shipped",
            "inbound_total", "reserved_quantity", "total_fba_quantity", "stock_status", "stock_severity",
        ]

        return {
            "summary_rows": summary_rows,
            "summary_columns": summary_columns,
            "sheets": [
                {"name": self._text(lang, "sheet_inventory_snapshot"), "rows": snapshot_rows, "columns": inv_columns},
                {"name": self._text(lang, "sheet_low_stock"), "rows": low_stock_rows, "columns": inv_columns},
            ],
        }

    async def _collect_advertising_data(
        self,
        accounts: list[AmazonAccount],
        start_date: date,
        end_date: date,
        lang: Language,
        include_comparison: bool,
    ) -> dict[str, Any]:
        """Collect all advertising data for export rendering."""
        account_ids = self._account_ids(accounts)
        prev_start, prev_end = _previous_period(start_date, end_date)
        current_summary = await self._advertising_summary(account_ids, start_date, end_date)
        previous_summary = await self._advertising_summary(account_ids, prev_start, prev_end) if include_comparison else None
        if previous_summary and (current_summary["coverage"] != "full" or previous_summary["coverage"] != "full"):
            previous_summary = None
        campaign_rows = await self._advertising_daily_rows(account_ids, start_date, end_date)
        rollup_rows = await self._advertising_rollup_rows(account_ids, start_date, end_date)

        summary_rows = [
            self._metric_row(lang, "metadata", "report_type", self._text(lang, "advertising_report")),
            self._metric_row(lang, "metadata", "report_coverage", self._text(lang, "coverage_" + current_summary["coverage"])),
            self._metric_row(lang, "metadata", "period_start", start_date),
            self._metric_row(lang, "metadata", "period_end", end_date),
            self._metric_row(lang, "metadata", "generated_at", datetime.utcnow()),
            self._metric_row(lang, "metadata", "account_name", self._accounts_label(accounts, lang)),
        ]

        if include_comparison:
            summary_rows.append(
                self._metric_row(lang, "metadata", "comparison_basis",
                                 f"{prev_start.isoformat()} -> {prev_end.isoformat()}",
                                 notes_key="summary_notes_advertising")
            )

        summary_rows.extend([
            self._metric_row(lang, "advertising", "spend", current_summary["spend"],
                             previous_summary["spend"] if previous_summary else "",
                             _percent_change(current_summary["spend"], previous_summary["spend"]) if previous_summary else None, current_summary["currency"] or ""),
            self._metric_row(lang, "advertising", "attributed_sales", current_summary["attributed_sales"],
                             previous_summary["attributed_sales"] if previous_summary else "",
                             _percent_change(current_summary["attributed_sales"], previous_summary["attributed_sales"]) if previous_summary else None, current_summary["currency"] or ""),
            self._metric_row(lang, "advertising", "attributed_units", current_summary["attributed_units"],
                             previous_summary["attributed_units"] if previous_summary else "",
                             _percent_change(float(current_summary["attributed_units"]), float(previous_summary["attributed_units"])) if previous_summary else None, "units_unit"),
            self._metric_row(lang, "advertising", "impressions", current_summary["impressions"],
                             previous_summary["impressions"] if previous_summary else "",
                             _percent_change(float(current_summary["impressions"]), float(previous_summary["impressions"])) if previous_summary else None, "count_unit"),
            self._metric_row(lang, "advertising", "clicks", current_summary["clicks"],
                             previous_summary["clicks"] if previous_summary else "",
                             _percent_change(float(current_summary["clicks"]), float(previous_summary["clicks"])) if previous_summary else None, "count_unit"),
            self._metric_row(lang, "advertising", "ctr", current_summary["ctr"],
                             previous_summary["ctr"] if previous_summary else "",
                             _percent_change(current_summary["ctr"], previous_summary["ctr"]) if previous_summary else None, "percent_unit"),
            self._metric_row(lang, "advertising", "cpc", current_summary["cpc"],
                             previous_summary["cpc"] if previous_summary else "",
                             _percent_change(current_summary["cpc"], previous_summary["cpc"]) if previous_summary else None, current_summary["currency"] or ""),
            self._metric_row(lang, "advertising", "acos", current_summary["acos"],
                             previous_summary["acos"] if previous_summary else "",
                             _percent_change(current_summary["acos"], previous_summary["acos"]) if previous_summary else None, "percent_unit"),
            self._metric_row(lang, "advertising", "roas", current_summary["roas"],
                             previous_summary["roas"] if previous_summary else "",
                             _percent_change(current_summary["roas"], previous_summary["roas"]) if previous_summary else None),
            self._metric_row(lang, "advertising", "active_campaigns", current_summary["active_campaigns"],
                             previous_summary["active_campaigns"] if previous_summary else "",
                             _percent_change(float(current_summary["active_campaigns"]), float(previous_summary["active_campaigns"])) if previous_summary else None, "count_unit"),
        ])

        summary_columns = ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"]
        daily_columns = ["currency",
            "report_date", "account_name", "campaign_id", "campaign_name", "campaign_type",
            "campaign_state", "daily_budget", "impressions", "clicks", "spend",
            "attributed_sales", "attributed_units", "ctr", "cpc", "acos", "roas",
        ]
        rollup_columns = [c for c in daily_columns if c != "report_date"]

        return {
            "summary_rows": summary_rows,
            "summary_columns": summary_columns,
            "sheets": [
                {"name": self._text(lang, "sheet_campaign_performance"), "rows": campaign_rows, "columns": daily_columns},
                {"name": self._text(lang, "sheet_campaign_rollup"), "rows": rollup_rows, "columns": rollup_columns},
            ],
        }

    async def _get_accounts(
        self,
        organization_id: UUID,
        account_ids: Optional[list[UUID]],
    ) -> list[AmazonAccount]:
        """Fetch organization accounts constrained by the selected filters."""
        query = select(AmazonAccount).where(AmazonAccount.organization_id == organization_id)
        if account_ids:
            query = query.where(AmazonAccount.id.in_(account_ids))
        query = query.order_by(AmazonAccount.account_name)
        result = await self.db.execute(query)
        return result.scalars().all()

    def _account_ids(self, accounts: list[AmazonAccount]) -> list[UUID]:
        """Extract account ids from model objects."""
        return [account.id for account in accounts]

    def _accounts_label(self, accounts: list[AmazonAccount], lang: Language) -> str:
        """Create a compact account label for metadata rows."""
        if not accounts:
            return self._text(lang, "all_accounts")
        return ", ".join(account.account_name for account in accounts)

    def _text(self, lang: Language, key: str) -> str:
        """Translate a stable export label."""
        return TRANSLATIONS.get(lang, TRANSLATIONS["en"]).get(key, TRANSLATIONS["en"].get(key, key))

    def _csv_bytes(self, rows: list[dict[str, Any]], columns: list[str], lang: Language) -> bytes:
        """Write CSV rows using localized headers and Excel-friendly BOM encoding."""
        output = io.StringIO(newline="")
        localized_headers = [self._text(lang, column) for column in columns]
        writer = csv.DictWriter(output, fieldnames=localized_headers, lineterminator="\n")
        writer.writeheader()

        for row in rows:
            serialized = {
                self._text(lang, column): self._serialize_value(row.get(column))
                for column in columns
            }
            writer.writerow(serialized)

        return output.getvalue().encode("utf-8-sig")

    def _serialize_value(self, value: Any) -> Any:
        """Normalize values for CSV output."""
        if isinstance(value, Decimal):
            return _round(float(value))
        if isinstance(value, float):
            return _round(value, 4 if abs(value) < 10 else 2)
        if isinstance(value, datetime):
            return value.isoformat(timespec="seconds")
        if isinstance(value, date):
            return value.isoformat()
        return value if value is not None else ""

    def _metric_row(
        self,
        lang: Language,
        section_key: str,
        metric_key: str,
        current_value: Any,
        previous_value: Any = "",
        change_percent: Optional[float] = None,
        unit_key: str = "",
        notes_key: str = "",
        notes_value: str = "",
    ) -> dict[str, Any]:
        """Create a summary row with consistent structure."""
        notes = notes_value or (self._text(lang, notes_key) if notes_key else "")
        return {
            "section": self._text(lang, section_key),
            "metric": self._text(lang, metric_key),
            "current_value": current_value,
            "previous_value": previous_value,
            "change_percent": "" if change_percent is None else _round(change_percent),
            "unit": self._text(lang, unit_key) if unit_key else "",
            "notes": notes,
        }

    async def _build_sales_package(
        self,
        accounts: list[AmazonAccount],
        start_date: date,
        end_date: date,
        group_by: str,
        lang: Language,
        include_comparison: bool,
    ) -> list[tuple[str, bytes]]:
        """Build the sales report ZIP contents."""
        data = await self._collect_sales_data(accounts, start_date, end_date, group_by, lang, include_comparison)
        files = [("00_summary.csv", self._csv_bytes(data["summary_rows"], data["summary_columns"], lang))]
        filenames = ("01_daily_trend.csv", "02_product_performance.csv", "03_category_breakdown.csv")
        for filename, sheet in zip(filenames, data["sheets"], strict=True):
            files.append((filename, self._csv_bytes(sheet["rows"], sheet["columns"], lang)))
        return files

    async def _build_inventory_package(
        self,
        accounts: list[AmazonAccount],
        low_stock_only: bool,
        lang: Language,
        include_comparison: bool,
    ) -> list[tuple[str, bytes]]:
        """Build the inventory report ZIP contents."""
        account_ids = self._account_ids(accounts)
        current_snapshot = await self._latest_snapshot_date(account_ids)
        previous_snapshot = await self._latest_snapshot_date(account_ids, before_date=current_snapshot) if include_comparison and current_snapshot else None
        current_rows = await self._inventory_snapshot_rows(account_ids, current_snapshot, lang) if current_snapshot else []
        previous_rows = await self._inventory_snapshot_rows(account_ids, previous_snapshot, lang) if previous_snapshot else []

        current_metrics = self._inventory_metrics(current_rows, low_stock_only)
        previous_metrics = self._inventory_metrics(previous_rows, low_stock_only) if previous_rows else None
        low_stock_rows = [row for row in current_rows if row["total_available"] < LOW_STOCK_THRESHOLD]
        snapshot_rows = low_stock_rows if low_stock_only else current_rows

        summary_rows = [
            self._metric_row(lang, "metadata", "report_type", self._text(lang, "inventory_report")),
            self._metric_row(lang, "metadata", "generated_at", datetime.utcnow()),
            self._metric_row(lang, "metadata", "account_name", self._accounts_label(accounts, lang)),
            self._metric_row(lang, "metadata", "snapshot_date", current_snapshot or ""),
            self._metric_row(lang, "metadata", "report_scope", self._text(lang, "low_stock_only_on" if low_stock_only else "low_stock_only_off")),
        ]

        if include_comparison:
            summary_rows.append(
                self._metric_row(
                    lang,
                    "metadata",
                    "comparison_basis",
                    previous_snapshot or "",
                    notes_key="summary_notes_inventory",
                )
            )

        summary_rows.extend(
            [
                self._metric_row(
                    lang,
                    "inventory",
                    "total_skus",
                    current_metrics["total_skus"],
                    previous_metrics["total_skus"] if previous_metrics else "",
                    _percent_change(float(current_metrics["total_skus"]), float(previous_metrics["total_skus"])) if previous_metrics else None,
                    "count_unit",
                ),
                self._metric_row(
                    lang,
                    "inventory",
                    "exported_rows",
                    current_metrics["exported_rows"],
                    previous_metrics["exported_rows"] if previous_metrics else "",
                    _percent_change(float(current_metrics["exported_rows"]), float(previous_metrics["exported_rows"])) if previous_metrics else None,
                    "count_unit",
                    notes_key="low_stock_note" if low_stock_only else "",
                ),
                self._metric_row(
                    lang,
                    "inventory",
                    "total_available",
                    current_metrics["total_available"],
                    previous_metrics["total_available"] if previous_metrics else "",
                    _percent_change(current_metrics["total_available"], previous_metrics["total_available"]) if previous_metrics else None,
                    "units_unit",
                ),
                self._metric_row(
                    lang,
                    "inventory",
                    "total_inbound",
                    current_metrics["total_inbound"],
                    previous_metrics["total_inbound"] if previous_metrics else "",
                    _percent_change(current_metrics["total_inbound"], previous_metrics["total_inbound"]) if previous_metrics else None,
                    "units_unit",
                ),
                self._metric_row(
                    lang,
                    "inventory",
                    "reserved_quantity",
                    current_metrics["reserved_quantity"],
                    previous_metrics["reserved_quantity"] if previous_metrics else "",
                    _percent_change(current_metrics["reserved_quantity"], previous_metrics["reserved_quantity"]) if previous_metrics else None,
                    "units_unit",
                ),
                self._metric_row(
                    lang,
                    "inventory",
                    "low_stock_skus",
                    current_metrics["low_stock_skus"],
                    previous_metrics["low_stock_skus"] if previous_metrics else "",
                    _percent_change(float(current_metrics["low_stock_skus"]), float(previous_metrics["low_stock_skus"])) if previous_metrics else None,
                    "count_unit",
                    notes_key="low_stock_note",
                ),
            ]
        )

        columns = [
            "snapshot_date",
            "account_name",
            "asin",
            "sku",
            "fnsku",
            "title",
            "brand",
            "category",
            "fba_fulfillable",
            "mfn_fulfillable",
            "total_available",
            "inbound_working",
            "inbound_shipped",
            "inbound_total",
            "reserved_quantity",
            "total_fba_quantity",
            "stock_status",
            "stock_severity",
        ]

        return [
            ("00_summary.csv", self._csv_bytes(summary_rows, ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"], lang)),
            ("01_inventory_snapshot.csv", self._csv_bytes(snapshot_rows, columns, lang)),
            ("02_low_stock.csv", self._csv_bytes(low_stock_rows, columns, lang)),
        ]

    async def _build_advertising_package(
        self,
        accounts: list[AmazonAccount],
        start_date: date,
        end_date: date,
        lang: Language,
        include_comparison: bool,
    ) -> list[tuple[str, bytes]]:
        """Build the advertising report ZIP contents."""
        account_ids = self._account_ids(accounts)
        prev_start, prev_end = _previous_period(start_date, end_date)
        current_summary = await self._advertising_summary(account_ids, start_date, end_date)
        previous_summary = await self._advertising_summary(account_ids, prev_start, prev_end) if include_comparison else None
        if previous_summary and (current_summary["coverage"] != "full" or previous_summary["coverage"] != "full"):
            previous_summary = None
        campaign_rows = await self._advertising_daily_rows(account_ids, start_date, end_date)
        rollup_rows = await self._advertising_rollup_rows(account_ids, start_date, end_date)

        summary_rows = [
            self._metric_row(lang, "metadata", "report_type", self._text(lang, "advertising_report")),
            self._metric_row(lang, "metadata", "report_coverage", self._text(lang, "coverage_" + current_summary["coverage"])),
            self._metric_row(lang, "metadata", "period_start", start_date),
            self._metric_row(lang, "metadata", "period_end", end_date),
            self._metric_row(lang, "metadata", "generated_at", datetime.utcnow()),
            self._metric_row(lang, "metadata", "account_name", self._accounts_label(accounts, lang)),
        ]

        if include_comparison:
            summary_rows.append(
                self._metric_row(
                    lang,
                    "metadata",
                    "comparison_basis",
                    f"{prev_start.isoformat()} -> {prev_end.isoformat()}",
                    notes_key="summary_notes_advertising",
                )
            )

        summary_rows.extend(
            [
                self._metric_row(
                    lang,
                    "advertising",
                    "spend",
                    current_summary["spend"],
                    previous_summary["spend"] if previous_summary else "",
                    _percent_change(current_summary["spend"], previous_summary["spend"]) if previous_summary else None,
                    current_summary["currency"] or "",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "attributed_sales",
                    current_summary["attributed_sales"],
                    previous_summary["attributed_sales"] if previous_summary else "",
                    _percent_change(current_summary["attributed_sales"], previous_summary["attributed_sales"]) if previous_summary else None,
                    current_summary["currency"] or "",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "attributed_units",
                    current_summary["attributed_units"],
                    previous_summary["attributed_units"] if previous_summary else "",
                    _percent_change(float(current_summary["attributed_units"]), float(previous_summary["attributed_units"])) if previous_summary else None,
                    "units_unit",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "impressions",
                    current_summary["impressions"],
                    previous_summary["impressions"] if previous_summary else "",
                    _percent_change(float(current_summary["impressions"]), float(previous_summary["impressions"])) if previous_summary else None,
                    "count_unit",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "clicks",
                    current_summary["clicks"],
                    previous_summary["clicks"] if previous_summary else "",
                    _percent_change(float(current_summary["clicks"]), float(previous_summary["clicks"])) if previous_summary else None,
                    "count_unit",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "ctr",
                    current_summary["ctr"],
                    previous_summary["ctr"] if previous_summary else "",
                    _percent_change(current_summary["ctr"], previous_summary["ctr"]) if previous_summary else None,
                    "percent_unit",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "cpc",
                    current_summary["cpc"],
                    previous_summary["cpc"] if previous_summary else "",
                    _percent_change(current_summary["cpc"], previous_summary["cpc"]) if previous_summary else None,
                    current_summary["currency"] or "",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "acos",
                    current_summary["acos"],
                    previous_summary["acos"] if previous_summary else "",
                    _percent_change(current_summary["acos"], previous_summary["acos"]) if previous_summary else None,
                    "percent_unit",
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "roas",
                    current_summary["roas"],
                    previous_summary["roas"] if previous_summary else "",
                    _percent_change(current_summary["roas"], previous_summary["roas"]) if previous_summary else None,
                ),
                self._metric_row(
                    lang,
                    "advertising",
                    "active_campaigns",
                    current_summary["active_campaigns"],
                    previous_summary["active_campaigns"] if previous_summary else "",
                    _percent_change(float(current_summary["active_campaigns"]), float(previous_summary["active_campaigns"])) if previous_summary else None,
                    "count_unit",
                ),
            ]
        )

        daily_columns = ["currency",
            "report_date",
            "account_name",
            "campaign_id",
            "campaign_name",
            "campaign_type",
            "campaign_state",
            "daily_budget",
            "impressions",
            "clicks",
            "spend",
            "attributed_sales",
            "attributed_units",
            "ctr",
            "cpc",
            "acos",
            "roas",
        ]
        rollup_columns = [column for column in daily_columns if column != "report_date"]

        return [
            ("00_summary.csv", self._csv_bytes(summary_rows, ["section", "metric", "current_value", "previous_value", "change_percent", "unit", "notes"], lang)),
            ("01_campaign_performance.csv", self._csv_bytes(campaign_rows, daily_columns, lang)),
            ("02_campaign_rollup.csv", self._csv_bytes(rollup_rows, rollup_columns, lang)),
        ]

    async def _sales_summary(self, account_ids: list[UUID], start_date: date, end_date: date) -> dict[str, Any]:
        """Aggregate summary sales metrics from daily total rows."""
        expected_days = len(set(account_ids)) * max(0, (end_date - start_date).days + 1)
        if not account_ids:
            return dict(by_currency={}, revenue=None, units=None, orders=None, average_order_value=None,
                        average_selling_price=None, units_per_order=None, active_asins=0,
                        reported_account_days=0, expected_account_days=expected_days)

        totals_query = (
            select(
                SalesData.currency, func.count(display_revenue_expr()).label("reported_days"),
                func.sum(display_revenue_expr()).label("revenue"),
                func.sum(display_units_expr()).label("units"),
                total_order_items_expr().label("orders"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                SalesData.asin == DAILY_TOTAL_ASIN,
                has_display_sale(),
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
        )
        totals = (await self.db.execute(totals_query.group_by(SalesData.currency))).all()

        # "Active" must mean sold, not merely present: a catalogued ASIN with zero
        # units all period is not an active ASIN.
        source = (await export_product_source(self.db, account_ids, start_date, end_date)).c
        sold_asins_subq = select(source.asin).group_by(source.asin).having(func.sum(source.units) > 0).subquery()
        active_asins = (
            await self.db.execute(select(func.count()).select_from(sold_asins_subq))
        ).scalar() or 0

        by_currency = {}
        for row in totals:
            if row.currency:
                revenue = _as_float(row.revenue)
                by_currency[row.currency] = {
                    "revenue": _round(revenue),
                    "average_order_value": _round(revenue / row.orders) if row.orders else None,
                    "average_selling_price": _round(_safe_divide(revenue, _as_int(row.units))),
                }
        native = next(iter(by_currency.values())) if len(totals) == len(by_currency) == 1 else {}
        units = sum(_as_int(row.units) for row in totals) if totals else None
        orders = sum(row.orders for row in totals) if totals and all(row.orders is not None for row in totals) else None
        return {
            "by_currency": by_currency,
            "revenue": native.get("revenue"),
            "units": units,
            "orders": orders,
            "average_order_value": native.get("average_order_value"),
            "average_selling_price": native.get("average_selling_price"),
            "units_per_order": _round(units / orders) if orders else None,
            "active_asins": int(active_asins),
            "reported_account_days": sum(row.reported_days for row in totals),
            "expected_account_days": expected_days,
        }

    async def _sales_trend_rows(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
        group_by: str,
    ) -> list[dict[str, Any]]:
        """Build the daily, weekly, or monthly sales trend table."""
        if not account_ids:
            return []

        if group_by == "week":
            period_expr = cast(func.date_trunc("week", SalesData.date), Date)
        elif group_by == "month":
            period_expr = cast(func.date_trunc("month", SalesData.date), Date)
        else:
            period_expr = SalesData.date

        def _build_query(use_sentinel: bool):
            asin_filter = (
                SalesData.asin == DAILY_TOTAL_ASIN
                if use_sentinel
                else SalesData.asin != DAILY_TOTAL_ASIN
            )
            if not use_sentinel:
                marker = SalesData.__table__.alias("account_day")
                present = select(1).select_from(marker).where(
                    marker.c.account_id == SalesData.account_id, marker.c.date == SalesData.date,
                    marker.c.asin == DAILY_TOTAL_ASIN,
                ).exists()
                asin_filter = and_(asin_filter, ~present)
            return (
                select(
                    period_expr.label("report_date"),
                    func.sum(display_revenue_expr()).label("revenue"),
                    func.sum(display_units_expr()).label("units"),
                    total_order_items_expr().label("orders"),
                    SalesData.currency,
                )
                .where(SalesData.account_id.in_(account_ids), asin_filter, has_display_sale(), SalesData.date.between(start_date, end_date))
                .group_by(period_expr, SalesData.currency)
            )

        by_period = defaultdict(list)
        currencies = set()
        for sentinel, source in ((True, "daily_report"), (False, "product_estimate")):
            for row in (await self.db.execute(_build_query(sentinel))).all():
                by_period[row.report_date, row.currency].append((source, row))
                currencies.add(row.currency)
        output = []
        for bucket in _trend_period_buckets(start_date, end_date, group_by):
            for currency in sorted(currencies or {None}, key=lambda value: value or ""):
                for source, row in by_period.get((bucket, currency), [("unreported", None)]):
                    revenue = _as_float(row.revenue) if row is not None else None
                    units = _as_int(row.units) if row is not None else None
                    orders = row.orders if row is not None else None
                    output.append({
                        "report_date": bucket, "data_source": source, "revenue": _round(revenue) if row else None,
                        "units": units, "orders": orders,
                        "average_order_value": _round(revenue / orders) if orders else None,
                        "average_selling_price": _round(revenue / units) if units else None,
                        "units_per_order": _round(units / orders) if orders else None,
                        "currency": currency,
                    })
        return output

    async def _sales_product_rows(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Build the product performance table for sales."""
        if not account_ids:
            return []

        source = await export_product_source(self.db, account_ids, start_date, end_date)
        sales = source.c
        sku_expr = func.coalesce(sales.sku, Product.sku)
        query = (
            select(
                sales.account_id,
                AmazonAccount.account_name.label("account_name"),
                sales.asin,
                sku_expr.label("sku"),
                Product.title.label("title"),
                Product.brand.label("brand"),
                func.coalesce(Product.category, "Uncategorized").label("category"),
                func.sum(sales.units).label("units"),
                func.sum(sales.revenue).label("revenue"),
                complete_sum(sales.orders).label("orders"),
                sales.currency,
                case((func.min(sales.data_source) == func.max(sales.data_source), func.min(sales.data_source)),
                     else_="combined_reports").label("data_source"),
            )
            .select_from(source)
            .join(AmazonAccount, AmazonAccount.id == sales.account_id)
            .outerjoin(
                Product,
                and_(Product.account_id == sales.account_id, Product.asin == sales.asin),
            )
            .group_by(
                sales.account_id, sales.currency, AmazonAccount.account_name, sales.asin,
                sales.data_source == "seller_provisional",
                sku_expr,
                Product.title,
                Product.brand,
                Product.category,
            )
            .order_by(func.sum(sales.revenue).desc(), sales.asin)
        )

        rows = (await self.db.execute(query)).all()

        # The same ASIN can surface on multiple rows (e.g. an empty SKU plus a
        # real SKU coming from the catalog join). Aggregate by account+ASIN so the
        # client never counts a product twice, and list its SKUs in one column.
        grouped = {}
        for row in rows:
            key = (row.account_id, row.asin, row.currency, row.data_source == "seller_provisional")
            entry = grouped.get(key)
            if entry is None:
                entry = {
                    "account_name": row.account_name,
                    "asin": row.asin,
                    "skus": set(),
                    "data_source": row.data_source,
                    "title": row.title or "",
                    "brand": row.brand or "",
                    "category": row.category or "Uncategorized",
                    "units": 0,
                    "revenue": 0.0,
                    "orders": 0,
                    "currency": row.currency,
                }
                grouped[key] = entry
            if entry["data_source"] != row.data_source:
                entry["data_source"] = "combined_reports"
            if row.sku:
                entry["skus"].add(row.sku)
            entry["units"] += _as_int(row.units)
            entry["revenue"] += _as_float(row.revenue)
            entry["orders"] = entry["orders"] + row.orders if entry["orders"] is not None and row.orders is not None else None
            if not entry["title"] and row.title:
                entry["title"] = row.title

        by_currency = defaultdict(float)
        for entry in grouped.values():
            by_currency[entry["currency"], entry["data_source"] == "seller_provisional"] += entry["revenue"]
        merged = sorted(
            grouped.values(),
            key=lambda e: (e["currency"] or "", -e["revenue"], e["asin"]),
        )
        output: list[dict[str, Any]] = []
        for entry in merged:
            revenue = entry["revenue"]
            units = entry["units"]
            output.append(
                {
                    "account_name": entry["account_name"],
                    "asin": entry["asin"],
                    "skus": ", ".join(sorted(entry["skus"])),
                    "data_source": entry["data_source"],
                    "title": entry["title"],
                    "brand": entry["brand"],
                    "category": entry["category"],
                    "units": units,
                    "revenue": _round(revenue),
                    "orders": entry["orders"],
                    "average_selling_price": _round(_safe_divide(revenue, units)),
                    "revenue_share": _round(_safe_divide(revenue * 100, by_currency[entry["currency"], entry["data_source"] == "seller_provisional"])),
                    "currency": entry["currency"],
                }
            )
        return output

    async def _sales_category_rows(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Build the category breakdown table for sales."""
        if not account_ids:
            return []

        source = await export_product_source(self.db, account_ids, start_date, end_date)
        sales = source.c
        category_expr = func.coalesce(Product.category, "Uncategorized")
        query = (
            select(
                category_expr.label("category"),
                func.sum(sales.units).label("units"),
                func.sum(sales.revenue).label("revenue"),
                complete_sum(sales.orders).label("orders"),
                sales.currency,
                case((func.min(sales.data_source) == func.max(sales.data_source), func.min(sales.data_source)),
                     else_="combined_reports").label("data_source"),
            )
            .select_from(source)
            .outerjoin(
                Product,
                and_(Product.account_id == sales.account_id, Product.asin == sales.asin),
            )
            .group_by(category_expr, sales.currency, sales.data_source == "seller_provisional")
            .order_by(sales.currency, func.sum(sales.revenue).desc())
        )

        rows = (await self.db.execute(query)).all()
        by_currency = defaultdict(float)
        for row in rows:
            by_currency[row.currency, row.data_source == "seller_provisional"] += _as_float(row.revenue)
        output: list[dict[str, Any]] = []
        for row in rows:
            revenue = _as_float(row.revenue)
            units = _as_int(row.units)
            orders = row.orders
            output.append(
                {
                    "category": row.category or "Uncategorized",
                    "revenue": _round(revenue),
                    "units": units,
                    "orders": orders,
                    "data_source": row.data_source,
                    "average_order_value": _round(revenue / orders) if orders else None,
                    "average_selling_price": _round(_safe_divide(revenue, units)),
                    "revenue_share": _round(_safe_divide(revenue * 100, by_currency[row.currency, row.data_source == "seller_provisional"])),
                    "currency": row.currency,
                }
            )
        return output

    async def _latest_snapshot_date(
        self,
        account_ids: list[UUID],
        before_date: Optional[date] = None,
    ) -> Optional[date]:
        """Fetch the latest inventory snapshot date for the selected accounts."""
        if not account_ids:
            return None

        query = select(func.max(InventoryData.snapshot_date)).where(InventoryData.account_id.in_(account_ids))
        if before_date:
            query = query.where(InventoryData.snapshot_date < before_date)
        return (await self.db.execute(query)).scalar()

    async def _inventory_snapshot_rows(
        self,
        account_ids: list[UUID],
        snapshot_date: Optional[date],
        lang: Language,
    ) -> list[dict[str, Any]]:
        """Build enriched inventory rows for a specific snapshot."""
        if not account_ids or snapshot_date is None:
            return []

        sku_expr = func.coalesce(InventoryData.sku, Product.sku)
        query = (
            select(
                InventoryData.snapshot_date.label("snapshot_date"),
                AmazonAccount.account_name.label("account_name"),
                InventoryData.asin.label("asin"),
                sku_expr.label("sku"),
                InventoryData.fnsku.label("fnsku"),
                Product.title.label("title"),
                Product.brand.label("brand"),
                func.coalesce(Product.category, "Uncategorized").label("category"),
                InventoryData.afn_fulfillable_quantity.label("fba_fulfillable"),
                InventoryData.mfn_fulfillable_quantity.label("mfn_fulfillable"),
                InventoryData.afn_inbound_working_quantity.label("inbound_working"),
                InventoryData.afn_inbound_shipped_quantity.label("inbound_shipped"),
                InventoryData.afn_reserved_quantity.label("reserved_quantity"),
                InventoryData.afn_total_quantity.label("total_fba_quantity"),
            )
            .select_from(InventoryData)
            .join(AmazonAccount, AmazonAccount.id == InventoryData.account_id)
            .outerjoin(
                Product,
                and_(
                    Product.account_id == InventoryData.account_id,
                    Product.asin == InventoryData.asin,
                ),
            )
            .where(
                InventoryData.account_id.in_(account_ids),
                InventoryData.snapshot_date == snapshot_date,
            )
            .order_by(AmazonAccount.account_name, InventoryData.asin)
        )

        rows = (await self.db.execute(query)).all()
        output: list[dict[str, Any]] = []
        for row in rows:
            total_available = _as_int(row.fba_fulfillable) + _as_int(row.mfn_fulfillable)
            inbound_total = _as_int(row.inbound_working) + _as_int(row.inbound_shipped)
            status_key, severity_key = self._inventory_status_keys(total_available)
            output.append(
                {
                    "snapshot_date": row.snapshot_date,
                    "account_name": row.account_name,
                    "asin": row.asin,
                    "sku": row.sku or "",
                    "fnsku": row.fnsku or "",
                    "title": row.title or "",
                    "brand": row.brand or "",
                    "category": row.category or "Uncategorized",
                    "fba_fulfillable": _as_int(row.fba_fulfillable),
                    "mfn_fulfillable": _as_int(row.mfn_fulfillable),
                    "total_available": total_available,
                    "inbound_working": _as_int(row.inbound_working),
                    "inbound_shipped": _as_int(row.inbound_shipped),
                    "inbound_total": inbound_total,
                    "reserved_quantity": _as_int(row.reserved_quantity),
                    "total_fba_quantity": _as_int(row.total_fba_quantity),
                    "stock_status": self._text(lang, status_key),
                    "stock_severity": self._text(lang, severity_key),
                }
            )
        return output

    def _inventory_status_keys(self, total_available: int) -> tuple[str, str]:
        """Classify stock health with simple severity bands."""
        if total_available <= 0:
            return "status_out_of_stock", "severity_critical"
        if total_available < LOW_STOCK_THRESHOLD:
            return "status_low_stock", "severity_high"
        if total_available < AT_RISK_THRESHOLD:
            return "status_at_risk", "severity_medium"
        return "status_healthy", "severity_low"

    def _inventory_metrics(self, rows: list[dict[str, Any]], low_stock_only: bool) -> dict[str, Any]:
        """Summarize inventory rows for the summary CSV."""
        low_stock_rows = [row for row in rows if int(row["total_available"]) < LOW_STOCK_THRESHOLD]
        exported_rows = len(low_stock_rows) if low_stock_only else len(rows)
        return {
            "total_skus": len(rows),
            "exported_rows": exported_rows,
            "total_available": _round(sum(_as_float(row["total_available"]) for row in rows)),
            "total_inbound": _round(sum(_as_float(row["inbound_total"]) for row in rows)),
            "reserved_quantity": _round(sum(_as_float(row["reserved_quantity"]) for row in rows)),
            "low_stock_skus": len(low_stock_rows),
        }

    async def _advertising_summary(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
    ) -> dict[str, Any]:
        """Aggregate advertising metrics over the selected period."""
        if not account_ids:
            return {
                "impressions": 0,
                "clicks": 0,
                "coverage": "none",
                "currency": None,
                "spend": None,
                "attributed_sales": None,
                "attributed_units": 0,
                "ctr": 0.0,
                "cpc": 0.0,
                "acos": 0.0,
                "roas": 0.0,
                "active_campaigns": 0,
            }

        from app.services.analytics_service import AnalyticsService
        coverage, _ = await AnalyticsService(self.db)._ads_period_coverage(
            account_ids, start_date, end_date, start_date, by_asin=False)

        campaign_ids_query = select(AdvertisingCampaign.id).where(AdvertisingCampaign.account_id.in_(account_ids))
        totals_query = (
            select(
                func.sum(AdvertisingMetrics.impressions).label("impressions"),
                func.sum(AdvertisingMetrics.clicks).label("clicks"),
                func.sum(AdvertisingMetrics.cost).label("spend"),
                func.sum(console_sales(AdvertisingMetrics)).label("sales"),
                func.sum(console_units(AdvertisingMetrics)).label("units"),
                func.count(func.distinct(AdvertisingMetrics.campaign_id)).label("campaigns"),
            )
            .where(
                AdvertisingMetrics.campaign_id.in_(campaign_ids_query),
                AdvertisingMetrics.date >= start_date,
                AdvertisingMetrics.date <= end_date,
            )
        )
        row = (await self.db.execute(totals_query)).one()
        countries = (await self.db.execute(select(AmazonAccount.marketplace_country).distinct()
                                            .where(AmazonAccount.id.in_(account_ids)))).scalars().all()
        currencies = {_marketplace_currency(country) for country in countries}
        currency = next(iter(currencies)) if len(currencies) == 1 else None

        impressions = _as_int(row.impressions)
        clicks = _as_int(row.clicks)
        spend = _round(_as_float(row.spend))
        sales = _round(_as_float(row.sales))

        return {
            "impressions": impressions,
            "clicks": clicks,
            "coverage": coverage,
            "currency": currency,
            "spend": spend if currency and coverage != "none" else None,
            "attributed_sales": sales if currency and coverage != "none" else None,
            "attributed_units": _as_int(row.units),
            "ctr": _round(clicks * 100 / impressions) if impressions else None,
            "cpc": _round(spend / clicks) if currency and clicks else None,
            "acos": _round(spend * 100 / sales) if currency and sales else None,
            "roas": _round(sales / spend) if currency and spend else None,
            "active_campaigns": _as_int(row.campaigns),
        }

    async def _advertising_daily_rows(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Build daily advertising performance rows per campaign."""
        if not account_ids:
            return []

        query = (
            select(
                AdvertisingMetrics.date.label("report_date"),
                AmazonAccount.marketplace_country,
                AmazonAccount.account_name.label("account_name"),
                AdvertisingCampaign.campaign_id.label("campaign_id"),
                AdvertisingCampaign.campaign_name.label("campaign_name"),
                AdvertisingCampaign.campaign_type.label("campaign_type"),
                AdvertisingCampaign.state.label("campaign_state"),
                AdvertisingCampaign.daily_budget.label("daily_budget"),
                AdvertisingMetrics.impressions.label("impressions"),
                AdvertisingMetrics.clicks.label("clicks"),
                AdvertisingMetrics.cost.label("spend"),
                console_sales(AdvertisingMetrics).label("attributed_sales"),
                console_units(AdvertisingMetrics).label("attributed_units"),
            )
            .select_from(AdvertisingMetrics)
            .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
            .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
            .where(
                AdvertisingCampaign.account_id.in_(account_ids),
                AdvertisingMetrics.date >= start_date,
                AdvertisingMetrics.date <= end_date,
            )
            .order_by(AdvertisingMetrics.date, AmazonAccount.account_name, AdvertisingCampaign.campaign_name)
        )

        rows = (await self.db.execute(query)).all()
        return [self._advertising_row_dict(row) for row in rows]

    async def _advertising_rollup_rows(
        self,
        account_ids: list[UUID],
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Build campaign rollup rows aggregated across the period."""
        if not account_ids:
            return []

        query = (
            select(
                AmazonAccount.marketplace_country,
                AmazonAccount.account_name.label("account_name"),
                AdvertisingCampaign.campaign_id.label("campaign_id"),
                AdvertisingCampaign.campaign_name.label("campaign_name"),
                AdvertisingCampaign.campaign_type.label("campaign_type"),
                AdvertisingCampaign.state.label("campaign_state"),
                AdvertisingCampaign.daily_budget.label("daily_budget"),
                func.sum(AdvertisingMetrics.impressions).label("impressions"),
                func.sum(AdvertisingMetrics.clicks).label("clicks"),
                func.sum(AdvertisingMetrics.cost).label("spend"),
                func.sum(console_sales(AdvertisingMetrics)).label("attributed_sales"),
                func.sum(console_units(AdvertisingMetrics)).label("attributed_units"),
            )
            .select_from(AdvertisingMetrics)
            .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
            .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
            .where(
                AdvertisingCampaign.account_id.in_(account_ids),
                AdvertisingMetrics.date >= start_date,
                AdvertisingMetrics.date <= end_date,
            )
            .group_by(
                AmazonAccount.id,
                AmazonAccount.marketplace_country,
                AmazonAccount.account_name,
                AdvertisingCampaign.campaign_id,
                AdvertisingCampaign.campaign_name,
                AdvertisingCampaign.campaign_type,
                AdvertisingCampaign.state,
                AdvertisingCampaign.daily_budget,
            )
            .order_by(func.sum(AdvertisingMetrics.cost).desc(), func.sum(console_sales(AdvertisingMetrics)).desc())
        )

        rows = (await self.db.execute(query)).all()
        return [self._advertising_row_dict(row, include_date=False) for row in rows]

    def _advertising_row_dict(self, row: Any, include_date: bool = True) -> dict[str, Any]:
        """Normalize advertising rows and compute ratio metrics from totals."""
        clicks = _as_int(row.clicks)
        impressions = _as_int(row.impressions)
        spend = _as_float(row.spend)
        sales = _as_float(row.attributed_sales)

        data = {
            "account_name": row.account_name,
            "currency": _marketplace_currency(row.marketplace_country),
            "campaign_id": row.campaign_id,
            "campaign_name": row.campaign_name or "",
            "campaign_type": row.campaign_type or "",
            "campaign_state": row.campaign_state or "",
            "daily_budget": _round(_as_float(row.daily_budget)) if row.daily_budget is not None else "",
            "impressions": impressions,
            "clicks": clicks,
            "spend": _round(spend),
            "attributed_sales": _round(sales),
            "attributed_units": _as_int(row.attributed_units),
            "ctr": _round(clicks * 100 / impressions) if impressions else None,
            "cpc": _round(spend / clicks) if clicks else None,
            "acos": _round(spend * 100 / sales) if sales else None,
            "roas": _round(sales / spend) if spend else None,
        }
        if include_date:
            data["report_date"] = row.report_date
        return data
