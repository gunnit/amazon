"""Production regressions for native returned units, unavailable markets and mixed bases."""
from datetime import date, datetime, timezone
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.analytics import get_comparison, get_returns_analysis
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.order import Order, OrderItem
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData
from app.models.user import Organization

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")]
DAY = date(2026, 8, 1)


@pytest_asyncio.fixture
async def scope():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tag = uuid4().hex
            org = Organization(name=tag, slug=tag)
            db.add(org)
            await db.flush()
            accounts = [AmazonAccount(organization_id=org.id, account_type=kind, account_name=country,
                         marketplace_id=country, marketplace_country=country)
                        for kind, country in [(AccountType.VENDOR, "IT"), (AccountType.SELLER, "ES"), (AccountType.VENDOR, "FR")]]
            db.add_all(accounts)
            await db.flush()
            vendor, seller, empty = accounts
            db.add_all([ReturnData(account_id=vendor.id, return_date=DAY, asin="ITEM", quantity=4),
                        ReturnData(account_id=seller.id, return_date=DAY, asin="ITEM", quantity=1),
                        SalesData(account_id=vendor.id, date=DAY, asin="ITEM", shipped_units=35),
                        SalesData(account_id=vendor.id, date=DAY, asin="__DAILY_TOTAL__", shipped_units=35)])
            order = Order(account_id=seller.id, amazon_order_id=tag, order_status="Shipped",
                          purchase_date=datetime(2026, 8, 1, tzinfo=timezone.utc))
            db.add(order)
            await db.flush()
            db.add(OrderItem(order_id=order.id, asin="ITEM", quantity=15))
            await db.flush()
            yield db, org, accounts
    finally:
        await engine.dispose()


async def analyze(scope, accounts, asin=None):
    db, org, _ = scope
    return await get_returns_analysis(None, org, db, None, [a.id for a in accounts], DAY, DAY, asin, 10, "en")


async def tag_verified_fixture(db, vendor, view):
    await db.execute(update(ReturnData).where(ReturnData.account_id == vendor.id, ReturnData.return_date == DAY)
                     .values(distributor_view=view))


async def test_mixed_return_units_with_legacy_source_and_missing_country(scope):
    db, org, accounts = scope
    response = await analyze(scope, accounts)
    assert response.summary.total_ordered_units == 50
    assert response.summary.total_returns == 5
    assert response.summary.coverage == "partial"
    assert response.summary.missing_marketplaces == ["FR"]
    assert "unknown" in response.summary.sources
    assert "seller_returns" in response.summary.sources
    assert set(response.summary.denominator_sources) == {"seller_order_items", "vendor_shipped"}
    assert response.summary.return_rate is None
    assert response.top_asins_by_returns[0].ordered_units == response.return_rate_over_time[0].ordered_units == 50
    assert response.top_asins_by_returns[0].return_rate is None
    assert response.return_rate_over_time[0].return_rate is None
    comp = await get_comparison(None, org, db, DAY, DAY, DAY, DAY, [a.id for a in accounts], None, None, None)
    metric = next(m for m in comp.metrics if m.metric_name == "returns")
    assert metric.current_value == 5 and metric.current_coverage == "partial"
    assert metric.current_missing_marketplaces == ["FR"] and metric.change_percent is None


async def test_no_return_source_is_not_a_confirmed_zero(scope):
    db, org, accounts = scope
    result = await analyze(scope, accounts[2:])
    assert result.summary.total_returns is None and result.summary.coverage == "none"
    assert result.summary.missing_marketplaces == ["FR"] and result.summary.sources == []
    comp = await get_comparison(None, org, db, DAY, DAY, DAY, DAY, [accounts[2].id], None, None, None)
    metric = next(m for m in comp.metrics if m.metric_name == "returns")
    assert metric.current_value is None and not metric.is_available


async def test_seller_channels_count_distinct_days_and_do_not_certify_missing_fba(scope):
    from datetime import timedelta
    from app.services.history_evidence import record_interval

    db, org, (_, seller, _) = scope
    tomorrow, after = DAY + timedelta(days=1), DAY + timedelta(days=2)
    await record_interval(db, seller.id, "mfn", DAY, after)
    await record_interval(db, seller.id, "mfn", tomorrow, after)
    report = await get_returns_analysis(None, org, db, seller.id, None, DAY, tomorrow, None, 10, "en")
    counts = report.summary.seller_report_days
    assert (counts.expected, counts.fba, counts.mfn, counts.both) == (2, 0, 2, 0)
    assert report.summary.coverage == "partial" and report.summary.total_returns == 1
    assert report.summary.return_rate is None
    # An empty merchant report alone cannot prove an empty day.
    blank = await get_returns_analysis(None, org, db, seller.id, None, tomorrow, tomorrow, None, 10, "en")
    assert blank.summary.total_returns is None and blank.summary.seller_report_days.mfn == 1
    await record_interval(db, seller.id, "fba", tomorrow, after)
    verified = await get_returns_analysis(None, org, db, seller.id, None, tomorrow, tomorrow, None, 10, "en")
    assert verified.summary.total_returns == 0 and verified.summary.seller_report_days.both == 1
    assert verified.summary.coverage == "full"


async def test_seller_return_rates_ignore_cancelled_order_lines(scope):
    from datetime import timedelta
    from app.services.history_evidence import record_interval

    db, _, (_, seller, _) = scope
    for channel in ("fba", "mfn"):
        await record_interval(db, seller.id, channel, DAY, DAY + timedelta(days=1))
    for status in ("Canceled", "CANCELLED"):
        order = Order(account_id=seller.id, amazon_order_id=uuid4().hex, order_status=status,
                      purchase_date=datetime(2026, 8, 1, tzinfo=timezone.utc))
        db.add(order)
        await db.flush()
        db.add(OrderItem(order_id=order.id, asin="ITEM", quantity=8))
    await db.flush()
    for asin in (None, "ITEM"):
        report = await analyze(scope, [seller], asin)
        assert report.summary.total_ordered_units == 15
        assert report.summary.return_rate == pytest.approx(100 / 15, abs=0.0001)
        assert report.top_asins_by_returns[0].ordered_units == 15


async def test_seller_counts_require_matching_days_for_all_selected_accounts(scope):
    from datetime import timedelta
    from app.services.history_evidence import record_interval

    db, org, (_, seller, _) = scope
    other = AmazonAccount(organization_id=org.id, account_type=AccountType.SELLER,
                          account_name="Other", marketplace_id="DE", marketplace_country="DE")
    db.add(other)
    await db.flush()
    tomorrow, after = DAY + timedelta(days=1), DAY + timedelta(days=2)
    await record_interval(db, seller.id, "mfn", DAY, after)
    await record_interval(db, other.id, "mfn", DAY, tomorrow)
    await record_interval(db, seller.id, "fba", tomorrow, after)
    await record_interval(db, other.id, "fba", DAY, after)
    result = await get_returns_analysis(None, org, db, None, [seller.id, other.id],
                                        DAY, tomorrow, None, 10, "en")
    counts = result.summary.seller_report_days
    assert (counts.expected, counts.fba, counts.mfn, counts.both) == (2, 1, 1, 0)
    assert result.summary.coverage == "partial" and result.summary.return_rate is None


async def test_valid_return_zero_stays_separate_from_unreported_asin_and_stale_aggregate(scope):
    from datetime import timedelta
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, org, accounts = scope
    vendor = accounts[0]
    stamp = datetime(2026, 8, 3, tzinfo=timezone.utc)
    def receipt(rid, when, totals, applied):
        return Receipt(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id=rid,
                       report_period="DAY", distributor_view="MANUFACTURING", start_date=DAY, end_date=DAY,
                       requested_at=when, status="completed", applied_dates=[str(DAY)],
                       applied_return_totals=totals, applied_returns=applied)
    db.add(receipt("old", stamp, {str(DAY): 4}, {str(DAY): ["ITEM"]}))
    db.add(receipt("restated", stamp + timedelta(hours=1), {str(DAY): 0}, {}))
    await db.flush()
    report = await analyze(scope, [vendor])
    assert report.summary.total_returns == 0 and report.summary.coverage == "full"
    assert report.summary.return_rate is None and report.summary.sources == ["vendor_manufacturing"]
    assert report.top_asins_by_returns == [] and report.reason_breakdown == []
    by_asin = await analyze(scope, [vendor], "ITEM")
    assert by_asin.summary.total_returns == 0 and by_asin.summary.coverage == "full"
    assert by_asin.summary.sources == ["vendor_manufacturing"] and by_asin.summary.return_rate is None
    no_units = await analyze(scope, [vendor], "UNLISTED")
    assert no_units.summary.total_returns == 0 and no_units.summary.return_rate is None
    db.add(receipt("newdetail", stamp + timedelta(hours=2), {}, {str(DAY): ["ITEM"]}))
    await tag_verified_fixture(db, vendor, "MANUFACTURING")
    await db.flush()
    new_report = await analyze(scope, [vendor])
    assert new_report.summary.total_returns == 4 and new_report.summary.coverage == "partial"
    single = await analyze(scope, [vendor], "ITEM")
    assert single.summary.total_returns == 4 and single.summary.coverage == "full"
    assert single.summary.sources == ["vendor_manufacturing"]
    db.add(receipt("positive-undivided", stamp + timedelta(hours=3), {str(DAY): 3}, {}))
    await db.flush()
    unallocated = await analyze(scope, [vendor], "ITEM")
    assert unallocated.summary.total_returns is None and unallocated.summary.coverage == "none"


async def test_partial_product_sales_do_not_establish_a_whole_account_return_rate(scope):
    from sqlalchemy import delete
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, _, accounts = scope
    vendor = accounts[0]
    await db.execute(delete(SalesData).where(SalesData.account_id == vendor.id, SalesData.asin == "__DAILY_TOTAL__"))
    await tag_verified_fixture(db, vendor, "SOURCING")
    db.add(Receipt(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id="totals",
                   report_period="DAY", distributor_view="SOURCING", sourcing_only=True, start_date=DAY, end_date=DAY,
                   status="completed", applied_dates=[str(DAY)], applied_return_totals={str(DAY): 4},
                   applied_returns={str(DAY): ["ITEM"]}))
    await db.flush()
    report = await analyze(scope, [vendor])
    assert report.summary.total_returns == 4 and report.summary.coverage == "full"
    assert report.summary.return_rate is None
    product = await analyze(scope, [vendor], "ITEM")
    assert product.summary.return_rate == pytest.approx(100 * 4 / 35, abs=0.0001)

async def test_asin_rate_includes_a_second_day_with_confirmed_account_zero(scope):
    from datetime import timedelta
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, org, accounts = scope
    vendor = accounts[0]
    day2 = DAY + timedelta(days=1)
    await tag_verified_fixture(db, vendor, "SOURCING")
    db.add_all([SalesData(account_id=vendor.id, date=day2, asin="ITEM", shipped_units=5),
                SalesData(account_id=vendor.id, date=day2, asin="__DAILY_TOTAL__", shipped_units=5)])
    db.add(Receipt(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id="two-days",
                   report_period="DAY", distributor_view="SOURCING", sourcing_only=True,
                   start_date=DAY, end_date=day2, status="completed", applied_dates=[str(DAY), str(day2)],
                   applied_return_totals={str(DAY): 4, str(day2): 0}, applied_returns={str(DAY): ["ITEM"]}))
    await db.flush()
    response = await get_returns_analysis(None, org, db, vendor.id, None, DAY, day2, None, 10, "en")
    assert response.summary.return_rate == 10.0
    assert response.top_asins_by_returns[0].return_rate == 10.0

async def test_manufacturing_returns_never_use_a_sourcing_shipped_denominator(scope):
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, _, accounts = scope
    vendor, _, other_vendor = accounts
    await tag_verified_fixture(db, vendor, "MANUFACTURING")
    for account, view, quantity in [(vendor, "MANUFACTURING", 4), (other_vendor, "SOURCING", 0)]:
        db.add(Receipt(account_id=account.id, marketplace_id=account.marketplace_id, report_id=view,
                       report_period="DAY", distributor_view=view, sourcing_only=view == "SOURCING",
                       start_date=DAY, end_date=DAY, status="completed", applied_dates=[str(DAY)],
                       applied_return_totals={str(DAY): quantity}, applied_returns={str(DAY): ["ITEM"]}))
    db.add_all([SalesData(account_id=other_vendor.id, date=DAY, asin="ITEM", shipped_units=15),
                SalesData(account_id=other_vendor.id, date=DAY, asin="__DAILY_TOTAL__", shipped_units=15)])
    await db.flush()
    mixed = await analyze(scope, [vendor, other_vendor])
    assert mixed.summary.coverage == "full" and mixed.summary.total_returns == 4
    assert mixed.summary.total_ordered_units == 50 and mixed.summary.return_rate is None
    assert set(mixed.summary.sources) == {"vendor_manufacturing", "vendor_sourcing"}
    assert mixed.return_rate_over_time[0].return_rate is None and mixed.top_asins_by_returns[0].return_rate is None
    sourcing = await analyze(scope, [other_vendor], "ITEM")
    assert sourcing.summary.return_rate == 0.0 and sourcing.summary.return_rate_available

async def test_returns_only_evidence_does_not_establish_sales_or_change_return_authority(scope):
    from app.api.v1.analytics import get_dashboard_kpis
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, org, accounts = scope
    vendor = accounts[2]
    base = dict(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_period="DAY",
                start_date=DAY, end_date=DAY, status="returns_only", applied_dates=[])
    db.add(Receipt(**base, report_id="authenticated-unit-total", distributor_view="MANUFACTURING",
                   applied_return_totals={str(DAY): 0}))
    db.add(Receipt(**base, report_id="non-native-sourcing", distributor_view="SOURCING", sourcing_only=False,
                   applied_return_totals={str(DAY): 11}))
    await db.flush()
    result = await analyze(scope, [vendor])
    assert result.summary.coverage == "full" and result.summary.total_returns == 0
    assert result.summary.sources == ["vendor_manufacturing"] and result.summary.return_rate is None
    sales = await get_dashboard_kpis(None, org, db, DAY, DAY, [vendor.id], None, None)
    assert not sales.total_revenue.is_available and not sales.total_units.is_available

async def test_tagged_alternate_event_cannot_be_relabelled_by_native_evidence(scope):
    from datetime import timedelta
    from sqlalchemy import func, select
    from app.models.vendor_sales_report import VendorSalesReportRequest as Receipt

    db, org, accounts = scope
    vendor = accounts[2]
    day2 = DAY + timedelta(days=1)
    db.add_all([
        ReturnData(account_id=vendor.id, return_date=DAY, asin="ITEM", quantity=1, reason="unverified"),
        ReturnData(account_id=vendor.id, return_date=DAY, asin="ITEM", quantity=1, distributor_view="SOURCING",
                   reason="alternate"),
        ReturnData(account_id=vendor.id, return_date=day2, asin="ITEM", quantity=1, distributor_view="MANUFACTURING",
                   reason="native"),
        ReturnData(account_id=vendor.id, return_date=day2, asin="ITEM", quantity=2, distributor_view="SOURCING",
                   reason="alternate"),
        ReturnData(account_id=vendor.id, return_date=day2, asin="ITEM", quantity=1, reason="unverified"),
        Receipt(account_id=vendor.id, marketplace_id=vendor.marketplace_id, report_id="native-evidence",
                distributor_view="MANUFACTURING", report_period="DAY", start_date=DAY, end_date=day2,
                status="returns_only", applied_dates=[], applied_return_totals={str(DAY): 0, str(day2): 1},
                applied_returns={str(DAY): ["ITEM"], str(day2): ["ITEM"]}),
    ])
    await db.flush()
    for product in (None, "ITEM"):
        report = await get_returns_analysis(None, org, db, vendor.id, None, DAY, day2, product, 10, "en")
        assert report.summary.total_returns == 1 and report.summary.sources == ["vendor_manufacturing"]
        assert [(point.date, point.returned_units) for point in report.return_rate_over_time] == [(DAY, 0), (day2, 1)]
        assert [(row.asin, row.quantity_returned) for row in report.top_asins_by_returns] == [("ITEM", 1)]
        assert [(row.reason, row.quantity) for row in report.reason_breakdown] == [("native", 1)]
    assert await db.scalar(select(func.sum(ReturnData.quantity)).where(ReturnData.account_id == vendor.id)) == 6

async def test_return_title_uses_the_returning_account_without_dropping_unlisted_asins(scope):
    from app.models.product import Product

    db, org, (vendor, seller, empty) = scope
    db.add_all([
        Product(account_id=vendor.id, asin="ITEM", title="  Biscotti al cacao  "),
        Product(account_id=seller.id, asin="ITEM", title="Galletas de cacao"),
        Product(account_id=empty.id, asin="ITEM", title="Zzz unrelated"),
        ReturnData(account_id=vendor.id, return_date=DAY, asin="UNLISTED", quantity=2),
    ])
    await db.flush()
    vendor_rows = (await analyze(scope, [vendor, empty])).top_asins_by_returns
    assert [(r.asin, r.title, r.quantity_returned) for r in vendor_rows] == [
        ("ITEM", "Biscotti al cacao", 4), ("UNLISTED", None, 2),
    ]
    assert (await analyze(scope, [seller])).top_asins_by_returns[0].title == "Galletas de cacao"
    assert all(row.marketplace_countries == ["IT"] for row in vendor_rows)
    combined = (await analyze(scope, [vendor, seller, empty])).top_asins_by_returns[0]
    assert combined.quantity_returned == 5
    assert combined.marketplace_countries == ["ES", "IT"]
