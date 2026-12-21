"""Exercise the campaign drill-down queries against isolated daily performance rows."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import Column, MetaData, Table, Uuid, create_engine
from sqlalchemy.orm import Session

from app.models.advertising import (
    AdvertisingCampaign, AdvertisingKeywordMetrics, AdvertisingMetrics, AdvertisingMetricsByAsin, AdvertisingReportRequest,
)
from app.models.amazon_account import AccountType, AmazonAccount
from app.schemas.analytics import CampaignKeywordSelection, CampaignProductSelection
from app.services.brand_pulse_service import BrandPulseService
from app.services.campaign_detail import load_campaign_detail, load_campaign_history
from app.services.data_extraction import DataExtractionService


def campaign_engine():
    engine = create_engine("sqlite://")
    metadata = MetaData()
    Table("organizations", metadata, Column("id", Uuid, primary_key=True))
    for model in (AmazonAccount, AdvertisingCampaign, AdvertisingMetrics,
                  AdvertisingMetricsByAsin, AdvertisingKeywordMetrics, AdvertisingReportRequest):
        table = model.__table__.to_metadata(metadata)
        for column in table.c:
            if isinstance(column.type, Uuid):
                column.type = Uuid(native_uuid=False)
        if model in (AdvertisingMetrics, AdvertisingMetricsByAsin):
            # SQLite does not implement sequence-backed composite primary keys.
            table.c.id.autoincrement = False
    metadata.create_all(engine)
    return engine


@pytest.mark.asyncio
@pytest.mark.parametrize(("campaign_type", "supported"), [
    ("sponsoredProducts", ["products", "keywords"]),
    ("SPONSORED_BRANDS", ["keywords"]),
    ("sponsoredDisplay", ["products"]),
    ("DSP", []),
])
async def test_drilldown_respects_account_format_period_and_missing_order_counts(campaign_type, supported):
    engine = campaign_engine()
    org, other_org = uuid4(), uuid4()
    day_one, day_two = date(2026, 11, 1), date(2026, 11, 2)
    with Session(engine) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        accounts = [
            AmazonAccount(organization_id=org_id, account_name="Demo", account_type=AccountType.SELLER,
                          marketplace_id=country, marketplace_country=country)
            for org_id, country in [(org, "IT"), (other_org, "DE")]
        ]
        session.add_all(accounts)
        session.flush()
        campaigns = [
            AdvertisingCampaign(account_id=account.id, campaign_id="123", campaign_type=campaign_type)
            for account in accounts
        ]
        session.add_all(campaigns)
        session.flush()
        campaign_id = campaigns[0].id
        session.add_all([
            AdvertisingMetrics(id=1, campaign_id=campaign_id, date=day_one, clicks=10,
                               impressions=100, cost=20, attributed_sales_7d=80, attributed_orders=2),
            AdvertisingMetrics(id=2, campaign_id=campaign_id, date=day_two, clicks=5, cost=5),
            AdvertisingMetrics(id=3, campaign_id=campaigns[1].id, date=day_one, cost=999),
            AdvertisingMetricsByAsin(id=1, campaign_id=campaign_id, account_id=accounts[0].id,
                                     date=day_one, asin="B0EXAMPLE01", clicks=2, cost=5,
                                     attributed_sales_7d=25, attributed_orders=1),
            AdvertisingKeywordMetrics(campaign_id=campaign_id, date=day_one, keyword="folding stroller",
                                      match_type="EXACT", clicks=1, impressions=10, cost=2,
                                      attributed_sales_7d=0, attributed_units_ordered_7d=0, attributed_orders=0),
            AdvertisingKeywordMetrics(campaign_id=campaign_id, date=day_two, keyword="folding stroller",
                                      match_type="EXACT", clicks=2, impressions=20, cost=3,
                                      attributed_sales_7d=50, attributed_units_ordered_7d=2, attributed_orders=1),
        ])
        session.flush()
        scope = (db, org, accounts[0].id, "123")
        detail = await load_campaign_detail(*scope, day_one, day_two)
        assert detail.totals.spend == 25
        assert detail.totals.orders is None and detail.totals.conversion_rate is None
        assert detail.currency == "EUR"
        assert [day.date for day in detail.daily] == [day_one, day_two]
        assert detail.supported_breakdowns == supported
        product = CampaignProductSelection(asin="B0EXAMPLE01")
        keyword = CampaignKeywordSelection(keyword="folding stroller", match_type="EXACT")
        product_days = await load_campaign_history(*scope, day_one, day_two, product)
        keyword_days = await load_campaign_history(*scope, day_one, day_two, keyword)
        assert await load_campaign_history(db, other_org, accounts[0].id, "123", day_one, day_two, keyword) is None
        if "products" in supported:
            assert [(r.date, r.spend, r.roas) for r in product_days] == [(day_one, 5, 5)]
            assert await load_campaign_history(*scope, day_two, day_two, product) == []
            item, = detail.products
            assert (item.asin, item.observed_days, item.roas, item.conversion_rate) == ("B0EXAMPLE01", 1, 5, 50)
        else:
            assert detail.products == []
            assert product_days is None
        if "keywords" in supported:
            assert [(r.date, r.orders, r.sales) for r in keyword_days] == [(day_one, 0, 0), (day_two, 1, 50)]
            other_match = CampaignKeywordSelection(keyword="folding stroller", match_type="PHRASE")
            assert await load_campaign_history(*scope, day_one, day_two, other_match) == []
            term, = detail.keywords
            assert (term.keyword, term.match_type, term.observed_days) == ("folding stroller", "EXACT", 2)
            assert (term.impressions, term.orders, term.units, term.roas) == (30, 1, 2, 10)
        else:
            assert detail.keywords == []
            assert keyword_days is None
        detail = await load_campaign_detail(*scope, day_one, day_one)
        assert detail.totals.orders == 2 and detail.totals.conversion_rate == 20
        empty = await load_campaign_detail(*scope, date(2026, 10, 1), date(2026, 10, 3))
        assert empty.totals is None and empty.daily == empty.products == empty.keywords == []
        assert await load_campaign_detail(db, other_org, accounts[0].id, "123", day_one, day_two) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("account_type", "format_name", "window", "sales"), [
    (AccountType.VENDOR, "SPONSORED_PRODUCTS", "14d", 80),
    (AccountType.SELLER, "SP", "7d", 20),
    (AccountType.VENDOR, "sponsoredDisplay", "native", 20),
    (AccountType.SELLER, "sponsoredBrands", "native", 20),
])
async def test_pulse_attribution_and_partial_report_gates(account_type, format_name, window, sales):
    day = date(2026, 11, 1)
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        account = AmazonAccount(organization_id=uuid4(), account_name="UK", account_type=account_type,
                                marketplace_id="UK", marketplace_country="UK")
        session.add(account)
        session.flush()
        campaign = AdvertisingCampaign(account_id=account.id, campaign_id="123", campaign_type=format_name)
        session.add(campaign)
        session.flush()
        service = BrandPulseService(db)
        scope = ([account.id], day, day)
        service.analytics._ads_period_coverage = AsyncMock(return_value=("full", "none"))
        empty = await service._ads_block(*scope, total_revenue=100, retail_complete=True)
        assert empty["spend"] == 0 and empty["roas"] is None and empty["tacos"] == 0
        metric = AdvertisingMetrics(id=1, campaign_id=campaign.id, date=day, cost=10,
                                    attributed_sales_7d=20, attributed_sales_14d=80)
        session.add(metric)
        session.flush()
        result = await service._ads_block(*scope, total_revenue=100, retail_complete=True)
        assert result["attribution_window"] == window and result["ad_sales"] == sales
        assert result["tacos"] == 10 and result["roas"] == sales / 10
        result = await service._ads_block(*scope, total_revenue=100, retail_complete=False)
        assert result["tacos"] is None and result["roas"] == sales / 10
        if window == "14d":
            other = AdvertisingCampaign(account_id=account.id, campaign_id="124", campaign_type="sponsoredBrands")
            session.add(other)
            session.flush()
            session.add(AdvertisingMetrics(id=2, campaign_id=other.id, date=day, cost=0, attributed_sales_7d=3))
            session.flush()
            result = await service._ads_block(*scope, total_revenue=100, retail_complete=True)
            assert result["attribution_window"] == "mixed" and result["ad_sales"] == 83
        service.analytics._ads_period_coverage = AsyncMock(return_value=("partial", "none"))
        result = await service._ads_block(*scope, total_revenue=100, retail_complete=True)
        assert result["spend"] == 10 and result["roas"] is result["tacos"] is result["acos"] is None


@pytest.mark.asyncio
async def test_brand_pulse_checks_retail_and_product_coverage_independently():
    from app.schemas.brand_pulse import PulseResponse

    service = BrandPulseService(SimpleNamespace())
    current = {"revenue": 10, "orders": 1, "units": 1, "average_order_value": 10, "active_asins": 1}
    previous = {**current, "revenue": 1000}
    service.analytics.compute_dashboard_kpis = AsyncMock(return_value={
        "current": current, "previous": previous, "changes": {"revenue": {"percent": -99}},
    })
    service.analytics.retail_period_day_counts = AsyncMock(side_effect=[(2, 7), (0, 7)])
    service.analytics.asin_sales_breakdown = AsyncMock(side_effect=[{}, {"B0STROLLER": 1000}])
    service.analytics._asin_titles = AsyncMock(return_value={})
    service._ads_block = AsyncMock(return_value={
        "coverage": "full", "is_available": True, "spend": 100, "ad_sales": 25, "acos": 400,
    })
    payload = await service.build_pulse([uuid4()], end_date=date(2026, 11, 1), window_days=7, currency="GBP")
    pulse = PulseResponse.model_validate(payload)
    assert pulse.period.retail_complete is False and pulse.period.previous_retail_complete is True
    assert pulse.period.products_comparable is False and pulse.period.awaiting_data is False
    assert pulse.overview.changes == {} and pulse.declining_asins == []
    assert len(pulse.recommendations) == 1 and "£100" in pulse.recommendations[0].evidence
    assert service._ads_block.await_args.kwargs["retail_complete"] is False
    assert service._top_asins({"NEW": 50}, {}, {}, 1)[0]["change_percent"] is None


@pytest.mark.asyncio
async def test_sp_breakdowns_combine_ad_groups_and_keep_orders_distinct_from_units():
    promotion = {"date": "2026-11-01", "campaignId": "123", "advertisedAsin": "A", "clicks": 3,
                 "sales7d": 24, "unitsSoldClicks7d": 4, "purchases7d": 2}
    rows = [dict(promotion, adGroupId="first"), dict(promotion, adGroupId="second")]
    service = DataExtractionService(SimpleNamespace(execute=AsyncMock()))
    service._upsert_advertising_asin_metrics = AsyncMock()
    scope = (SimpleNamespace(id=uuid4()), {"123": uuid4()}, date(2026, 11, 1), date(2026, 11, 1))
    assert await service._process_breakdown_report("sp_advertised_product", rows, *scope) == 1
    stored = service._upsert_advertising_asin_metrics.await_args.args[0]
    assert stored["attributed_units_ordered_7d"] == 8 and stored["attributed_orders"] == 4
    rows[:] = [
        dict(promotion, keyword="drill", matchType="EXACT", adGroupId="first"),
        dict(promotion, keyword="drill", matchType="EXACT", adGroupId="second"),
        dict(promotion, keyword="asin=A", matchType="TARGETING_EXPRESSION"),
    ]
    assert await service._process_breakdown_report("sp_keyword_targeting", rows, *scope) == 1
    params = service.db.execute.await_args.args[0].compile().params
    assert params["clicks_m0"] == 6 and params["attributed_orders_m0"] == 4


@pytest.mark.asyncio
async def test_vendor_sponsored_products_uses_14_day_conversions_without_substituting_legacy_7_day_values():
    engine = campaign_engine()
    day = date(2026, 11, 1)
    org = uuid4()
    with Session(engine) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        account = AmazonAccount(organization_id=org, account_name="Vendor IT", account_type=AccountType.VENDOR,
                                marketplace_id="IT", marketplace_country="IT")
        session.add(account)
        session.flush()
        campaign = AdvertisingCampaign(account_id=account.id, campaign_id="123", campaign_type="SPONSORED_PRODUCTS")
        session.add(campaign)
        session.flush()
        session.add(AdvertisingMetrics(id=1, campaign_id=campaign.id, date=day, clicks=41,
                                       cost="18.25", attributed_sales_7d="74.50", attributed_orders=3,
                                       attributed_sales_14d="91.25", attributed_units_ordered_14d=8))
        session.add(AdvertisingMetricsByAsin(id=1, account_id=account.id, campaign_id=campaign.id, date=day,
                                            asin="A", cost=20, attributed_sales_7d=90, attributed_orders=2))
        session.flush()
        detail = await load_campaign_detail(db, org, account.id, "123", day, day)
        assert str(detail.totals.sales) == "91.25"
        assert detail.attribution_window_days == 14
        assert detail.totals.units == 8 and detail.totals.orders is None
        assert detail.products[0].spend == 20
        assert detail.products[0].sales is None and detail.products[0].units is None
        assert detail.products[0].roas is None and detail.products[0].orders is None
        row, = await load_campaign_history(db, org, account.id, "123", day, day, CampaignProductSelection(asin="A"))
        assert row.sales is row.roas is row.orders is None
        session.get(AdvertisingMetrics, (1, day)).attributed_orders_14d = 6
        session.flush()
        detail = await load_campaign_detail(db, org, account.id, "123", day, day)
        assert detail.totals.orders == 6

@pytest.mark.asyncio
async def test_import_vendor_conversions_preserves_both_attribution_windows():
    day = date(2026, 11, 1)
    row = dict(date="2026-11-01", campaignId="123", advertisedAsin="A", keyword="drill", matchType="EXACT",
               sales7d="74.50", sales14d="91.25", unitsSoldClicks7d=4, unitsSoldClicks14d=8,
               purchases7d=3, purchases14d=6)
    service = DataExtractionService(SimpleNamespace(execute=AsyncMock()))
    service._upsert_advertising_metrics = AsyncMock()
    service._upsert_advertising_asin_metrics = AsyncMock()
    scope = (SimpleNamespace(id=uuid4(), account_type=AccountType.VENDOR), {"123": uuid4()})
    await service._process_campaign_report("sp_campaigns", [row], *scope)
    assert service._upsert_advertising_metrics.await_args.args[0]["attributed_orders_14d"] == 6
    await service._process_breakdown_report("sp_advertised_product", [row], *scope, day, day)
    stored = service._upsert_advertising_asin_metrics.await_args.args[0]
    assert (stored["attributed_orders"], stored["attributed_orders_14d"]) == (3, 6)
    assert stored["attributed_units_ordered_14d"] == 8
    assert str(stored["attributed_sales_14d"]) == "91.25"
    await service._process_breakdown_report("sp_keyword_targeting", [row], *scope, day, day)
    stored = service.db.execute.await_args.args[0].compile().params
    assert stored["attributed_orders_14d_m0"] == 6


@pytest.mark.asyncio
async def test_mixed_currency_insights_and_exports_keep_each_campaign_in_native_currency():
    from app.api.v1.analytics import get_advertising_insights
    from app.services.export_service import ExportService

    day, org = date(2026, 8, 1), uuid4()
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        accounts = []
        for i, country in enumerate(["GB", "DE"], 1):
            account = AmazonAccount(organization_id=org, account_name="Brand", account_type=AccountType.SELLER,
                                    marketplace_id=str(i), marketplace_country=country)
            session.add(account)
            session.flush()
            accounts.append(account.id)
            campaign = AdvertisingCampaign(account_id=account.id, campaign_id="7", campaign_type="SP",
                                           campaign_name="Same", state="enabled")
            session.add(campaign)
            session.flush()
            session.add(AdvertisingMetrics(id=i, campaign_id=campaign.id, date=day, clicks=1, cost=10,
                                           attributed_sales_7d=20))
            session.flush()
        read = await get_advertising_insights(None, SimpleNamespace(id=org), db, day, day, None)
        assert read.total_spend is None and read.total_sales is None and read.overall_acos is None
        from app.api.v1.brand_pulse import get_brand_pulse
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc:
            await get_brand_pulse(None, SimpleNamespace(id=org), db, accounts, 7, day, "it")
        assert exc.value.status_code == 422
        assert read.total_clicks == 2 and {row["currency"] for row in read.campaigns} == {"EUR", "GBP"}
        one = await get_advertising_insights(None, SimpleNamespace(id=org), db, day, day, [accounts[0]])
        assert one.total_spend == 10 and one.currency == "GBP"
        export = ExportService(db)
        assert (await export._advertising_summary(accounts, day, day))["spend"] is None
        for read in [export._advertising_daily_rows, export._advertising_rollup_rows]:
            rows = await read(accounts, day, day)
            assert {(row["currency"], row["spend"]) for row in rows} == {("GBP", 10), ("EUR", 10)}
        from sqlalchemy import select
        from app.services.google_sheets_service import GoogleSheetsService
        sheet = await GoogleSheetsService(db)._collect_advertising_sheet(select(AmazonAccount.id), day, day)
        assert len(sheet["rows"]) == 2
        assert {(r["Currency"], r["Spend"]) for r in sheet["rows"]} == {("GBP", 10), ("EUR", 10)}
        import csv
        import io
        from zipfile import ZipFile
        from openpyxl import load_workbook
        workbook, _ = await export.generate_excel_bundle(org, ["advertising"], day, day, account_ids=accounts)
        ws = load_workbook(io.BytesIO(workbook))["Campaign Rollup"]
        header = next(row for row in ws if any(cell.value == "Spend" for cell in row))
        columns = {cell.value: cell.column for cell in header}
        assert {ws.cell(r, columns["Currency"]).value for r in range(header[0].row + 1, ws.max_row + 1)} == {"GBP", "EUR"}
        assert all(ws.cell(r,columns["Spend"]).value == 10 and "€" not in ws.cell(r,columns["Spend"]).number_format
                   for r in range(header[0].row + 1, ws.max_row + 1))
        zipped, _ = await export.generate_csv_package(org, "advertising", day, day, account_ids=accounts)
        with ZipFile(io.BytesIO(zipped)) as archive:
            rows = list(csv.DictReader(io.StringIO(archive.read("02_campaign_rollup.csv").decode("utf-8-sig"))))
            assert {r["Currency"] for r in rows} == {"EUR", "GBP"}



@pytest.mark.asyncio
async def test_pending_report_cannot_certify_format_coverage_from_another_campaign():
    from app.services.analytics_service import AnalyticsService

    from datetime import datetime, timezone, timedelta
    day = date(2026, 8, 1)
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        a = AmazonAccount(organization_id=uuid4(),account_name="Example",account_type=AccountType.SELLER,
                          marketplace_id="X", marketplace_country="IT",advertising_profile_id="p")
        session.add(a)
        session.flush()
        c = AdvertisingCampaign(account_id=a.id,campaign_id="7",campaign_type="SP")
        session.add(c)
        session.flush()
        session.add(AdvertisingMetrics(id=1,campaign_id=c.id,date=day,cost=4))
        stamp = datetime(2026,8,2,tzinfo=timezone.utc)
        for kind,state in [("sp_campaigns","completed"),("sd_campaigns","pending")]:
            session.add(AdvertisingReportRequest(account_id=a.id,profile_id="p",report_id=kind,report_type=kind,
                                                 start_date=day,end_date=day,status=state,requested_at=stamp))
        session.flush()
        service = AnalyticsService(db)
        assert (await service._ads_period_coverage([a.id],day,day,day-timedelta(days=1), by_asin=False))[0] == "partial"
        session.delete(session.query(AdvertisingMetrics).one())
        session.flush()
        from app.api.v1.analytics import get_advertising_insights
        unconfirmed = await get_advertising_insights(None, SimpleNamespace(id=a.organization_id), db, day, day, None)
        assert unconfirmed.coverage == "partial" and unconfirmed.total_spend is unconfirmed.total_sales is None
        assert unconfirmed.total_orders is None
        # A newer completed revision and a real empty SB report prove this day.
        for kind in ["sd_campaigns", "sb_campaigns"]:
            session.add(AdvertisingReportRequest(account_id=a.id, profile_id="p", report_id=kind+"-next",
                                                 report_type=kind, start_date=day, end_date=day,
                                                 status="completed", requested_at=stamp+timedelta(days=1)))
        session.flush()
        assert (await service._ads_period_coverage([a.id], day, day, day-timedelta(days=1), by_asin=False))[0] == "full"
        empty = await get_advertising_insights(None, SimpleNamespace(id=a.organization_id), db, day, day, None)
        assert empty.coverage == "full" and empty.total_spend == 0 and empty.currency == "EUR"
        assert empty.total_orders == 0
        assert empty.overall_ctr is None and empty.overall_roas is None



@pytest.mark.asyncio
async def test_v1_campaign_reports_and_sheets_keep_native_windows_and_unavailable_values():
    from app.api.v1.reports import get_advertising_data
    from app.services.google_sheets_service import GoogleSheetsService
    from app.services.export_service import ExportService
    from app.services.analytics_service import AnalyticsService
    from sqlalchemy import select

    day, org = date(2026, 11, 1), uuid4()
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        accounts = []
        for index, (kind, label, stored_7d, stored_14d) in enumerate([
            (AccountType.SELLER, "Sponsored Products", 0, None),
            (AccountType.VENDOR, "SPONSORED_PRODUCTS", None, 18),
            (AccountType.VENDOR, "SB", 9, None),
            (AccountType.SELLER, "Sponsored Display", 8, None),
            (AccountType.VENDOR, "SP", None, None),
        ], 1):
            account = AmazonAccount(organization_id=org, account_name=f"Account {index}", account_type=kind,
                                    marketplace_id=str(index), marketplace_country="IT")
            session.add(account)
            session.flush()
            accounts.append(account.id)
            campaign = AdvertisingCampaign(account_id=account.id, campaign_id=str(index), campaign_type=label,
                                           campaign_name=f"Campaign {index}", state="enabled")
            session.add(campaign)
            session.flush()
            session.add(AdvertisingMetrics(id=index, campaign_id=campaign.id, date=day, clicks=1, cost=2,
                                           attributed_sales_7d=stored_7d, attributed_sales_14d=stored_14d,
                                           attributed_units_ordered_7d=stored_7d, attributed_units_ordered_14d=stored_14d,
                                           attributed_orders=stored_7d, attributed_orders_14d=stored_14d))
        session.flush()
        rows = await get_advertising_data(None, SimpleNamespace(id=org), db, day, day, None, None, 100, 0)
        native = {"1": 0, "2": 18, "3": 9, "4": 8, "5": None}
        assert {r.campaign_id: r.attributed_sales for r in rows} == native
        assert {r.campaign_id: r.attributed_orders for r in rows} == native
        assert {r.campaign_id: r.attributed_units for r in rows} == native
        seven_days = {"1": 0, "2": None, "3": None, "4": None, "5": None}
        assert {r.campaign_id: r.attributed_sales_7d for r in rows} == seven_days
        assert {r.campaign_id: r.attributed_units_ordered_7d for r in rows} == seven_days
        sheet = await GoogleSheetsService(db)._collect_advertising_sheet(select(AmazonAccount.id), day, day)
        assert {r["Campaign ID"]: r["Sales 7d"] for r in sheet["rows"]} == seven_days
        assert {r["Campaign ID"]: r["Attributed Sales"] for r in sheet["rows"]} == native
        assert {r["Campaign ID"]: r["ROAS"] for r in sheet["rows"]} == {
            "1": 0, "2": 9, "3": 4.5, "4": 4, "5": None,
        }
        export = ExportService(db)
        for read in (export._advertising_daily_rows, export._advertising_rollup_rows):
            output = await read(accounts, day, day)
            assert {r["campaign_id"]: r["attributed_sales"] for r in output} == native
            assert {r["campaign_id"]: r["attributed_units"] for r in output} == native
            assert {r["campaign_id"]: r["attributed_orders"] for r in output} == native
        summary = await export._advertising_summary(accounts, day, day)
        assert summary["attributed_sales"] is summary["attributed_units"] is summary["roas"] is None
        totals = await AnalyticsService(db).compute_advertising_metrics(accounts, day, day)
        assert totals["sales"] is totals["roas"] is totals["acos"] is None


@pytest.mark.asyncio
async def test_campaign_list_uses_each_advertisers_console_window_for_period_totals():
    from app.api.v1.analytics import get_advertising_insights

    from app.services.analytics_service import AnalyticsService
    from app.services.export_service import ExportService
    from app.services.quarterly_report.data import fetch_campaign_ads

    day, org = date(2026, 11, 1), uuid4()
    accounts = []
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        for index, (account_type, campaign_type, expected) in enumerate((
            (AccountType.VENDOR, "Sponsored Products", 14),
            (AccountType.SELLER, "SP", 7),
            (AccountType.VENDOR, "sponsoredBrands", 7),
        ), start=1):
            account = AmazonAccount(organization_id=org, account_name="Account", account_type=account_type,
                                    marketplace_id=str(index), marketplace_country="IT")
            session.add(account)
            session.flush()
            accounts.append(account.id)
            campaign = AdvertisingCampaign(account_id=account.id, campaign_id=str(index), campaign_type=campaign_type,
                                           campaign_name=f"Campaign {index}", state="enabled")
            session.add(campaign)
            session.flush()
            session.add(AdvertisingMetrics(id=index, campaign_id=campaign.id, date=day, clicks=1, cost=1,
                                           attributed_sales_7d=7, attributed_sales_14d=14,
                                           attributed_orders=1, attributed_orders_14d=2))
            session.flush()
            detail = await load_campaign_detail(db, org, account.id, str(index), day, day)
            assert detail.totals.sales == expected
        result = await get_advertising_insights(None, SimpleNamespace(id=org), db, day, day, None)
        from app.api.v1.reports import get_advertising_data
        daily_rows = await get_advertising_data(None, SimpleNamespace(id=org), db, day, day, None, None, 100, 0)
        vendor = next(r for r in daily_rows if r.campaign_id == "1")
        assert vendor.attributed_sales == 14 and vendor.attributed_sales_7d == 7
        assert vendor.roas == 14 and vendor.currency == "EUR"
        assert result.total_sales == 28
        assert result.total_orders == 4
        assert {c["campaign_id"]: c["orders"] for c in result.campaigns} == {"1": 2, "2": 1, "3": 1}
        assert {c["campaign_id"]: c["sales"] for c in result.campaigns} == {"1": 14, "2": 7, "3": 7}
        assert (await AnalyticsService(db).compute_advertising_metrics(accounts, day, day))["sales"] == 28
        assert (await fetch_campaign_ads(db, accounts, day, day)) == (3, 28)
        report = ExportService(db)
        assert (await report._advertising_summary(accounts, day, day))["attributed_sales"] == 28
        for read in (report._advertising_daily_rows, report._advertising_rollup_rows):
            rows = await read(accounts, day, day)
            assert {r["campaign_id"]: r["attributed_sales"] for r in rows} == {"1": 14, "2": 7, "3": 7}


@pytest.mark.asyncio
@pytest.mark.parametrize("report", ["sp_campaigns", "sp_advertised_product", "sp_keyword_targeting"])
@pytest.mark.parametrize("field,bad", [("sales14d", None), ("sales14d", "NaN"),
                                      ("unitsSoldClicks14d", ""), ("purchases14d", "invalid")])
async def test_incomplete_vendor_attribution_keeps_existing_report(report, field, bad):
    from app.core.exceptions import AmazonAPIError

    day = date(2026, 8, 3)
    sample = dict(date=day.isoformat(), campaignId="123", advertisedAsin="A", keyword="drill", matchType="EXACT",
                  sales14d="0.00", unitsSoldClicks14d=0, purchases14d=0)
    service = DataExtractionService(SimpleNamespace(execute=AsyncMock()))
    service._upsert_advertising_metrics = AsyncMock()
    service._upsert_advertising_asin_metrics = AsyncMock()
    rows = [sample, dict(sample, **{field: bad})]
    scope = (SimpleNamespace(id=uuid4(), account_type=AccountType.VENDOR), {"123": uuid4()})
    with pytest.raises(AmazonAPIError, match="14-day"):
        if report == "sp_campaigns":
            await service._process_campaign_report(report, rows, *scope)
        else:
            await service._process_breakdown_report(report, rows, *scope, day, day)
    service._upsert_advertising_metrics.assert_not_awaited()
    service._upsert_advertising_asin_metrics.assert_not_awaited()
    service.db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_campaign_search_terms_recheck_account_ownership_and_support_before_provider(monkeypatch):
    from app.services import campaign_search_terms as terms

    thread = AsyncMock(return_value=object())
    monkeypatch.setattr(terms, "run_in_threadpool", thread)
    org = SimpleNamespace(id=uuid4())
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        account = AmazonAccount(organization_id=org.id, account_name="Demo", account_type=AccountType.SELLER,
                                marketplace_id="IT", marketplace_country="IT", advertising_profile_id="1234",
                                advertising_refresh_token_encrypted="fixture")
        session.add(account)
        session.flush()
        session.add_all([AdvertisingCampaign(account_id=account.id, campaign_id=campaign, campaign_type=campaign)
                         for campaign in ("sp", "sd")])
        session.flush()
        day = date(2026, 11, 1)
        assert await terms.campaign_search_terms(db, SimpleNamespace(id=uuid4()), account.id, "sp", day, day, True) is None
        assert await terms.campaign_search_terms(db, org, uuid4(), "sp", day, day, False) is None
        assert (await terms.campaign_search_terms(db, org, account.id, "sd", day, day, True)).status == "unavailable"
        thread.assert_not_awaited()
        assert await terms.campaign_search_terms(db, org, account.id, "sp", day, day, True) is thread.return_value
        thread.assert_awaited_once_with(terms._request, account, org, "sp", "sp_search_terms", day, day, True)
        account.is_active = False
        session.flush()
        assert await terms.campaign_search_terms(db, org, account.id, "sp", day, day, False) is None


@pytest.mark.asyncio
async def test_ad_export_counts_and_orders_are_distinct_in_both_formats():
    import csv
    import io
    from zipfile import ZipFile
    from openpyxl import load_workbook
    from app.services.export_service import ExportService

    day, org = date(2026, 10, 1), uuid4()
    with Session(campaign_engine()) as session:
        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        account = AmazonAccount(organization_id=org, account_name="QA", account_type=AccountType.SELLER,
                                marketplace_id="IT", marketplace_country="IT")
        session.add(account)
        session.flush()
        for i, (state, cost) in enumerate([("ENABLED", 5), ("paused", 3), ("paused", 0)], 1):
            campaign = AdvertisingCampaign(account_id=account.id, campaign_id=str(i), campaign_type="SP",
                                           campaign_name=f"Campaign {i}", state=state)
            session.add(campaign)
            session.flush()
            session.add(AdvertisingMetrics(id=i, campaign_id=campaign.id, date=day, clicks=1, cost=cost,
                                           attributed_units_ordered_7d=3, attributed_orders=2))
        session.flush()
        service = ExportService(db)
        workbook, _ = await service.generate_excel_bundle(org, ["advertising"], day, day, include_comparison=False)
        book = load_workbook(io.BytesIO(workbook))
        summary = {r[1]: r[2] for r in book.worksheets[1].values}
        assert summary["Campaigns in report"] == 3
        assert summary["Currently enabled campaigns"] == 1
        assert summary["Campaigns with spend in period"] == 2
        assert summary["Attributed Orders"] == 6
        assert summary["Attributed Units"] == 9
        zipped, _ = await service.generate_csv_package(org, "advertising", day, day, include_comparison=False)
        with ZipFile(io.BytesIO(zipped)) as archive:
            for name in ("01_campaign_performance.csv", "02_campaign_rollup.csv"):
                rows = list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"))))
                assert {r["Attributed Orders"] for r in rows} == {"2"}
                assert {r["Attributed Units"] for r in rows} == {"3"}
