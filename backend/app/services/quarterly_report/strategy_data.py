"""Account detail and separately attributed observations for a competitive review."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from dateutil.relativedelta import relativedelta
from sqlalchemy import Date, func, select

from app.models.competitor import Competitor, CompetitorHistory
from app.models.market_research import MarketResearchReport
from app.models.product import Product
from app.models.sales_data import SalesData, SellerAsinPeriod
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import _CURRENCY_BY_MARKETPLACE
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.product_scope import product_scope_conditions
from app.services.quarterly_report.data import QuarterScope, fetch_accounts, fetch_search_terms
from app.services.seller_product_reports import exact_seller_periods


@dataclass(frozen=True)
class Observation:
    day: date
    revenue: Decimal | None = None
    units: int | None = None


@dataclass(frozen=True)
class SearchComparison:
    term: str
    department: str
    start: date
    end: date
    own: str
    rival: str
    own_clicks: Decimal
    rival_clicks: Decimal
    own_conversions: Decimal | None
    rival_conversions: Decimal | None


@dataclass(frozen=True)
class MarketSnapshot:
    day: date
    reference: str
    price: Decimal | None
    bsr: int | None
    department: str
    rating: Decimal | None
    reviews: int | None
    modeled: frozenset[str]
    reference_price: Decimal | None = None


@dataclass
class Item:
    asin: str
    brand: str = ""
    category: str = ""
    title: str = ""
    sales: dict[date, Observation] = field(default_factory=dict)
    prices: list = field(default_factory=list)


@dataclass
class Review:
    months: list[date]
    currency: str
    country: str
    vendor: bool
    language: str
    anonymous: bool
    coverage: dict[date, int] = field(default_factory=dict)
    products: dict[str, Item] = field(default_factory=dict)
    rivals: dict[str, Item] = field(default_factory=dict)
    account: str = ""
    receipts: set[date] = field(default_factory=set)
    comparisons: list[SearchComparison] = field(default_factory=list)
    snapshots: dict[str, MarketSnapshot] = field(default_factory=dict)

    def full(self, month: date) -> bool:
        return month in self.receipts or self.coverage.get(month, 0) == calendar.monthrange(month.year, month.month)[1]


def _months(start, end):
    if not start or not end or start > end or start.day != 1 or (
        end.day != calendar.monthrange(end.year, end.month)[1] or end >= datetime.now(timezone.utc).date()
    ):
        raise ValueError("Select full, closed calendar months")
    count = (end.year - start.year) * 12 + end.month - start.month + 1
    if count > 20:
        raise ValueError("Select up to 20 months")
    return [start + relativedelta(months=i) for i in range(count)]


def _asins(values, limit):
    result = {str(value).strip().upper() for value in values or []}
    if len(result) > limit or any(not re.fullmatch("[A-Z0-9]{10}", a) for a in result):
        raise ValueError("Invalid ASIN selection")
    return result


def _label(value):
    return " ".join(value.split())[:255] if isinstance(value, str) else ""


def _number(snapshot, field):
    # Only the provider fields explicitly tagged at ingestion are estimates.
    provenance = snapshot.get("helium10_fields")
    if isinstance(provenance, list) and field in provenance:
        try:
            value = Decimal(str(snapshot.get(field)))
        except InvalidOperation:
            return None
        if value.is_finite() and 0 <= value < 10**15:
            if field == "estimated_monthly_sales":
                return int(value) if value == int(value) else None
            return value
    return None


async def _monthly_receipts(db, account, review, filtered):
    # Use a whole-month Seller child report once, without inferring daily sales.
    # Reuse the freshness checks that drive the account's product export.
    periods = select(SellerAsinPeriod.start_date, SellerAsinPeriod.end_date).where(
        SellerAsinPeriod.account_id == account, SellerAsinPeriod.start_date.in_(review.months),
    )
    for month, last in (await db.execute(periods)).all():
        if last != month.replace(day=calendar.monthrange(month.year, month.month)[1]):
            continue
        valid = exact_seller_periods([account], month, last)
        metrics = await db.scalar(select(valid.c.metrics))
        if not isinstance(metrics, dict) or any(
            not isinstance(m, dict) or m.get("currency") != review.currency for m in metrics.values()
        ):
            continue
        observations = {}
        for asin, m in metrics.items():
            if not re.fullmatch("[A-Z0-9]{10}", asin) or type(m.get("units")) is not int:
                break
            try:
                amount = Decimal(str(m.get("revenue")))
            except InvalidOperation:
                break
            if not amount.is_finite():
                break
            if not filtered or asin in review.products:
                observations[asin] = Observation(month, amount, m["units"])
        else:
            review.receipts.add(month)
            for asin, point in observations.items():
                review.products.setdefault(asin, Item(asin)).sales[month] = point


async def _portfolio(db, scope, review, wanted):
    account = scope.account_ids[0]
    start, end = scope.start_date, scope.end_date
    filters = product_scope_conditions(scope.brand, scope.category)
    if wanted:
        filters.append(Product.asin.in_(wanted))
    catalog = select(Product.asin, Product.brand, Product.category, Product.subcategory, Product.title).where(
        Product.account_id == account, *filters
    ).order_by(Product.asin).limit(501)
    for p in (await db.execute(catalog)).all():
        line = " / ".join(dict.fromkeys(_label(x) for x in (p.category, p.subcategory) if _label(x)))
        review.products[p.asin] = Item(p.asin, _label(p.brand), line, _label(p.title))

    if not review.vendor:
        await _monthly_receipts(db, account, review, bool(filters))
        if len(review.receipts) == len(review.months):
            return

    # Reuse Analytics' child-level reconciliation. A daily total or superseded
    # Seller snapshot alone cannot substantiate an ASIN amount.
    proof = AnalyticsService(db)._retail_proof([account], start, end, True, review.currency)
    verified = select(SalesData.date).where(
        SalesData.account_id == account, SalesData.date.between(start, end), proof
    )
    days = list((await db.execute(verified)).scalars())
    days = [day for day in days if day.replace(day=1) not in review.receipts]
    for day in days:
        month = day.replace(day=1)
        review.coverage[month] = review.coverage.get(month, 0) + 1
    if not days:
        return

    revenue = SalesData.shipped_revenue if review.vendor else SalesData.ordered_product_sales
    units = SalesData.shipped_units if review.vendor else SalesData.units_ordered
    month = func.date_trunc("month", SalesData.date).cast(Date)
    sales = select(
        SalesData.asin, month.label("period"), func.sum(revenue).label("revenue"), func.sum(units).label("units")
    ).where(
        SalesData.account_id == account, SalesData.date.in_(days), SalesData.currency == review.currency,
        SalesData.asin != DAILY_TOTAL_ASIN, revenue.is_not(None), units.is_not(None),
    ).group_by(SalesData.asin, month).order_by(SalesData.asin, month).limit(500 * len(review.months) + 1)
    if filters:
        sales = sales.where(SalesData.asin.in_(review.products))
    for row in (await db.execute(sales)).all():
        item = review.products.setdefault(row.asin, Item(row.asin))
        item.sales[row.period] = Observation(row.period, row.revenue, int(row.units))


def _bounded(value, minimum, maximum):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and minimum <= number <= maximum else None


def _share(value):
    return _bounded(value, 0, 1)


def _same_currency(hit, currency):
    return all(hit.get(k, currency) == currency for k in ("currency", "currency_code"))


def _price(hit, currency):
    if hit.get("price_unreliable") or not _same_currency(hit, currency):
        return None
    return _bounded(hit.get("price"), Decimal("0.01"), 10**9)


def _snapshot(hit, reference, day, currency, own=None):
    """A point-in-time listing from the saved research report, never a monthly average."""
    price = _price(hit, currency)
    rating = _bounded(hit.get("rating"), 1, 5)
    department = _label(hit.get("bsr_category"))
    rank = _bounded(hit.get("bsr"), 1, 10**10) if department else None
    reviews = _bounded(hit.get("review_count"), 0, 10**10)
    rank = int(rank) if rank is not None and int(rank) == rank else None
    reviews = int(reviews) if reviews is not None and int(reviews) == reviews else None
    if price is None and rating is None and rank is None and reviews is None:
        return None
    modeled = hit.get("helium10_fields")
    fields = frozenset(k for k in ("price", "rating", "review_count", "bsr")
                       if isinstance(modeled, list) and k in modeled)
    # Only use a reference price from the same report, tied to the selected
    # ASIN. A third-party estimate cannot stand in for our own listing price.
    reference_price = None
    if (price is not None and isinstance(own, dict) and own.get("asin") == reference
            and isinstance(own.get("helium10_fields", []), list)
            and "price" not in own.get("helium10_fields", [])):
        reference_price = _price(own, currency)
    return MarketSnapshot(day, reference, price, rank, department, rating, reviews, fields, reference_price)


def _compare_search(review, term, blocked, requested):
    """Compare listings on the same query and week. Never infer a market share."""
    if not isinstance(term.top_clicked, list):
        return
    selected, others = {}, {}
    for hit in term.top_clicked:
        if not isinstance(hit, dict):
            continue
        asin = _label(hit.get("asin")).upper()
        if not re.fullmatch("[A-Z0-9]{10}", asin):
            continue
        if asin in review.products:
            selected[asin] = hit
        elif asin not in blocked and (not requested or asin in requested):
            others[asin] = hit
    if not selected:
        return
    for rival, hit in others.items():
        review.rivals.setdefault(rival, Item(rival, title=_label(hit.get("product_title"))))
        their_clicks = _share(hit.get("click_share"))
        if their_clicks is None:
            continue
        for own, product in selected.items():
            our_clicks = _share(product.get("click_share"))
            if our_clicks is None:
                continue
            review.comparisons.append(SearchComparison(
                _label(term.search_term), _label(term.department), term.week_start, term.week_end,
                own, rival, our_clicks, their_clicks, _share(product.get("conversion_share")),
                _share(hit.get("conversion_share")),
            ))


async def _competition(db, scope, review, requested):
    account = scope.account_ids[0]
    start, end = scope.start_date, scope.end_date
    blocked = set(review.products)
    if scope.filtered:
        # Also exclude own ASINs outside a narrower product selection.
        blocked.update((await db.execute(select(Product.asin).where(Product.account_id == account))).scalars())
    if requested & blocked:
        raise ValueError("Competitor ASINs cannot include own products")
    for asin in sorted(requested):
        review.rivals[asin] = Item(asin)
    own = list(review.products)
    if own:
        for term in await fetch_search_terms(db, [account], own, 20, start, end, rivals=requested):
            _compare_search(review, term, blocked, requested)

    # Market research snapshots belong to one account and one reference ASIN.
    # Refreshes merge old and new fields with no individual timestamps. Neither
    # those nor annual MT360 estimates can be assigned to a calendar month.
    if own:
        model = MarketResearchReport
        research = select(model.completed_at, model.source_asin, model.product_snapshot, model.competitor_data).where(
            model.organization_id == scope.organization_id, model.account_id == account,
            model.marketplace == review.country, model.source_asin.in_(own),
            model.status == "completed", model.last_refreshed_at.is_(None),
            model.completed_at >= datetime.combine(start, datetime.min.time(), timezone.utc),
            model.completed_at < datetime.combine(end + timedelta(days=1), datetime.min.time(), timezone.utc),
        ).order_by(model.completed_at.desc(), model.id)
        results = await db.stream(research.execution_options(yield_per=10))
        try:
            async for row in results:
                day = row.completed_at.astimezone(timezone.utc).date()
                month = day.replace(day=1)
                for hit in row.competitor_data or []:
                    if not isinstance(hit, dict) or hit.get("marketplace", review.country) != review.country:
                        continue
                    asin = _label(hit.get("asin")).upper()
                    if (not re.fullmatch("[A-Z0-9]{10}", asin) or asin in blocked
                            or (requested and asin not in requested)):
                        continue
                    if asin not in review.rivals and len(review.rivals) >= 100:
                        raise ValueError("Select up to 100 competitor ASINs to narrow this report")
                    item = review.rivals.setdefault(asin, Item(asin))
                    item.brand = item.brand or _label(hit.get("brand"))
                    item.category = item.category or _label(hit.get("category"))
                    item.title = item.title or _label(hit.get("title"))
                    # Rows are newest first. Never combine fields from different
                    # dates into a single observation or use today's listing.
                    if asin not in review.snapshots:
                        point = _snapshot(hit, row.source_asin, day, review.currency, row.product_snapshot)
                        if point is not None:
                            review.snapshots[asin] = point
                    amount = _number(hit, "estimated_revenue") if _same_currency(hit, review.currency) else None
                    units = _number(hit, "estimated_monthly_sales")
                    if amount is not None or units is not None:
                        item.sales.setdefault(month, Observation(day, amount, units))
        finally:
            await results.close()

    if not review.rivals:
        return
    # The tracker itself is organization-wide. Only join competitors already
    # linked to this portfolio or explicitly chosen, never its current values.
    c, h = Competitor, CompetitorHistory
    history = select(c.asin, c.title, c.brand, h.date, h.price, h.bsr, h.rating).join(
        h, h.competitor_id == c.id
    ).where(
        c.organization_id == scope.organization_id, c.marketplace == review.country,
        c.is_tracking.is_(True), c.asin.in_(review.rivals), h.date.between(start, end)
    ).order_by(c.asin, h.date)
    # Only the edges of the window are needed, even with years of daily prices.
    history = history.where(h.price.is_not(None) | h.bsr.is_not(None) | h.rating.is_not(None))
    results = await db.stream(history.execution_options(yield_per=200))
    try:
        async for row in results:
            item = review.rivals[row.asin]
            item.brand = item.brand or _label(row.brand)
            item.title = item.title or _label(row.title)
            if len(item.prices) < 2:
                item.prices.append(row)
            else:
                item.prices[-1] = row
    finally:
        await results.close()


async def collect_strategy(db, scope: QuarterScope) -> Review:
    months = _months(scope.start_date, scope.end_date)
    if len(scope.account_ids) != 1:
        raise ValueError("Choose one Amazon account")
    accounts = await fetch_accounts(db, scope.organization_id, scope.account_ids)
    if len(accounts) != 1:
        raise ValueError("Amazon account not found")
    account = accounts[0]
    country = account["country"]
    currency = _CURRENCY_BY_MARKETPLACE.get(country) or ("EUR" if country in {"AT", "IE"} else None)
    if not currency:
        raise ValueError("Unsupported marketplace")
    review = Review(months, currency, country, account["type"] == "vendor", scope.language, scope.presentation_mode)
    if not scope.presentation_mode:
        review.account = _label(account["name"])
    await _portfolio(db, scope, review, _asins(scope.asins, 500))
    if len(review.products) > 500:
        raise ValueError("Select a brand, category or up to 500 ASINs to narrow this report")
    await _competition(db, scope, review, _asins(scope.competitor_asins, 100))
    return review
