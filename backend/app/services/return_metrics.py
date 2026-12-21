"""Native return quantities and their dated source coverage."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import Date, String, and_, any_, case, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.order import Order, OrderItem
from app.models.product import Product
from app.models.returns_data import ReturnData
from app.models.sales_data import SalesData
from app.models.vendor_sales_report import RETURN_EVIDENCE_STATUSES, VendorSalesReportRequest as Receipt
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.product_scope import has_product_scope, product_scope_conditions
from app.services.seller_product_reports import current_seller_day


@dataclass
class ReturnPeriodMetrics:
    total_returns: int | None = None
    coverage: str = "none"
    seller_report_days: dict[str, int | date | None] | None = None
    missing_marketplaces: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    total_units: int | None = None
    denominator_sources: list[str] = field(default_factory=list)
    return_rate: float | None = None
    daily_returns: dict = field(default_factory=dict)
    daily_units: dict = field(default_factory=dict)
    asin_units: dict = field(default_factory=dict)
    rate_days: set = field(default_factory=set)
    rate_asins: set = field(default_factory=set)
    superseded_events: set = field(default_factory=set)


def _between(column, start, end):
    return ([column >= start] if start else []) + ([column <= end] if end else [])


def _source(view):
    return {"SOURCING": "vendor_sourcing", "MANUFACTURING": "vendor_manufacturing"}.get(view, "unknown")


def _asin_selection(account_column, asin_column, asins, brand, category):
    conditions = []
    if asins is not None:
        conditions.append(asin_column == any_(literal(sorted(asins), type_=ARRAY(String))))
    if has_product_scope(brand, category):
        conditions.append(select(Product.asin).where(
            Product.account_id == account_column, Product.asin == asin_column,
            *product_scope_conditions(brand, category)).exists())
    return conditions


async def return_period_metrics(db, account_ids, start_date, end_date, *, asin=None, asins=None,
                                brand=None, category=None, include_denominator=True, rate_only=False):
    """Use one native account total per published day, or its observed ASIN subtotal."""
    accounts = {r.id: r for r in (await db.execute(select(
        AmazonAccount.id, AmazonAccount.marketplace_country, AmazonAccount.account_type
    ).where(AmazonAccount.id.in_(account_ids)))).all()}
    scope = None if asins is None and asin is None else set(asins if asins is not None else [asin])
    if asin is not None and scope is not None:
        scope.intersection_update([asin])
    selected = None if scope is None else {a: scope for a in accounts}
    if has_product_scope(brand, category):
        selected = {a: set() for a in accounts}
        catalogue = select(Product.account_id, Product.asin).where(
            Product.account_id.in_(accounts), *product_scope_conditions(brand, category))
        if scope is not None:
            catalogue = catalogue.where(Product.asin.in_(scope))
        for aid, product in (await db.execute(catalogue)).all():
            selected[aid].add(product)

    # A whole-account rate requires published daily totals. Per-ASIN events
    # cannot qualify a missing day and would duplicate the receipt totals.
    event_rows = []
    seller_ids = [a.id for a in accounts.values() if a.account_type == AccountType.SELLER]
    if not rate_only or selected is not None or seller_ids:
        filters = [ReturnData.account_id.in_(accounts), *_between(ReturnData.return_date, start_date, end_date)]
        filters.extend(_asin_selection(ReturnData.account_id, ReturnData.asin, scope, brand, category))
        event_rows = (await db.execute(select(
            ReturnData.account_id, ReturnData.return_date, ReturnData.asin, ReturnData.distributor_view,
            func.sum(ReturnData.quantity)
        ).where(*filters).group_by(ReturnData.account_id, ReturnData.return_date, ReturnData.asin,
                                   ReturnData.distributor_view))).all()
    values = defaultdict(int)
    source_sets = defaultdict(set)
    observed = set()
    vendor_ids = [aid for aid, a in accounts.items() if a.account_type == AccountType.VENDOR]
    # An applied ASIN list proves a measured value (including zero) only for the named ASINs.
    known_asins = defaultdict(dict)
    tagged_asins = defaultdict(set)
    account_totals = {}
    revised_days = set()
    native_sources = {}
    if vendor_ids:
        query = select(Receipt.applied_return_totals, Receipt.applied_returns, Receipt.distributor_view,
                       Receipt.account_id).join(AmazonAccount, AmazonAccount.id == Receipt.account_id).where(
            Receipt.account_id.in_(vendor_ids), Receipt.marketplace_id == AmazonAccount.marketplace_id,
            Receipt.status.in_(("completed", *RETURN_EVIDENCE_STATUSES)), Receipt.report_period == "DAY",
            Receipt.retired_by_candidate_id.is_(None),
            or_(Receipt.distributor_view == "MANUFACTURING",
                and_(Receipt.distributor_view == "SOURCING", Receipt.sourcing_only.is_(True))),
            *([Receipt.end_date >= start_date] if start_date else []),
            *([Receipt.start_date <= end_date] if end_date else []),
        ).order_by(Receipt.requested_at, Receipt.id)
        for totals, products, view, aid in (await db.execute(query)).all():
            for stamp in (totals or {}).keys() | (products or {}).keys():
                day = date.fromisoformat(stamp)
                if (start_date and day < start_date) or (end_date and day > end_date):
                    continue
                key = (aid, day)
                total = (totals or {}).get(stamp)
                applied = (products or {}).get(stamp, [])
                if (type(total) is int and total >= 0) or applied:
                    source = _source(view)
                    if key in native_sources and native_sources[key] != source:
                        known_asins[key].clear()
                        tagged_asins[key].clear()
                        account_totals.pop(key, None)
                    native_sources[key] = source
                if type(total) is int and total >= 0:
                    account_totals[key] = (total, _source(view))
                    revised_days.add(key)
                    known_asins[key].clear()
                    tagged_asins[key].clear()
                elif applied:
                    # A later ASIN revision no longer reconciles to the older total.
                    account_totals.pop(key, None)
                for product in applied:
                    known_asins[key][product] = _source(view)
                # The newer importer tags positive events and retains legacy
                # rows separately. Earlier receipts have a NULL evidence map.
                if totals is not None:
                    tagged_asins[key].update(applied)
                else:
                    tagged_asins[key].difference_update(applied)

    result = ReturnPeriodMetrics()
    for aid, day, product, view, quantity in event_rows:
        if quantity is None or quantity <= 0:
            continue
        key = (aid, day)
        alternate_view = view is not None and key in native_sources and _source(view) != native_sources[key]
        stale_legacy = view is None and product in tagged_asins.get(key, ())
        if alternate_view or stale_legacy or (key in revised_days and product not in known_asins[key]):
            result.superseded_events.add((aid, day, product or "", view or ""))
            continue
        observed.add(key)
        values[key] += quantity
        src = known_asins.get(key, {}).get(product, _source(view))
        source_sets[key].add("seller_returns" if accounts[aid].account_type == AccountType.SELLER else src)

    from app.services.history_evidence import seller_return_channels
    channels = await seller_return_channels(db, seller_ids, start_date, end_date)
    seller_days = channels["fba"] & channels["mfn"]
    if seller_ids and start_date and end_date:
        # Count a calendar day only once, and only when all selected Sellers have that report.
        def verified_days(pairs):
            counts = Counter(day for _, day in pairs)
            return [day for day, count in counts.items() if count == len(seller_ids)]

        fba, mfn = verified_days(channels["fba"]), verified_days(channels["mfn"])
        result.seller_report_days = {
            "expected": (end_date - start_date).days + 1,
            "fba": len(fba),
            "mfn": len(mfn),
            "both": len(verified_days(seller_days)),
            "last_fba": max(fba, default=None),
            "last_mfn": max(mfn, default=None),
        }
    for key in seller_days:
        source_sets[key].add("seller_returns")
        observed.add(key)
    verified = set(seller_days)
    for key in account_totals.keys() | known_asins.keys():
        aid, _ = key
        products = known_asins[key]
        # A published whole-day zero also bounds every subset of its nonnegative
        # customer returns. Positive totals cannot be allocated to unlisted ASINs.
        if key in account_totals and (selected is None or (selected[aid] and account_totals[key][0] == 0)):
            values[key], src = account_totals[key]
            source_sets[key] = {src}
            observed.add(key)
            verified.add(key)
            continue
        chosen = set(products) if selected is None else (selected[aid] & products.keys())
        if chosen:
            observed.add(key)
            source_sets[key].update(products[p] for p in chosen)
            if selected is not None and chosen == selected[aid]:
                verified.add(key)
    expected_days = (end_date - start_date).days + 1 if start_date and end_date else None
    observed_accounts = {aid for aid, day in observed}
    result.missing_marketplaces = sorted({a.marketplace_country for k, a in accounts.items() if k not in observed_accounts})
    result.sources = sorted({src for key in observed for src in source_sets[key]})
    complete = bool(accounts and expected_days and len(verified) == len(accounts) * expected_days)
    result.coverage = "full" if complete else ("partial" if observed else "none")
    result.total_returns = sum(values[k] for k in observed) if observed else None
    for key in observed:
        day = key[1]
        result.daily_returns[day] = result.daily_returns.get(day, 0) + values[key]
    if not include_denominator or not accounts:
        return result

    # Aggregate order lines and Retail observations at the same account/day grain.
    # This prevents a Seller with order items from displacing other accounts' units.
    # Vendor sell-through units are always SOURCING. MANUFACTURING returns
    # have a different distributor population, even when both counts are zero.
    comparable_days = {key for key in verified if source_sets[key] <= {"seller_returns", "vendor_sourcing"}}
    if rate_only and (not complete or len(comparable_days) != len(verified)):
        return result
    event_asins = set() if rate_only else {row[2] for row in event_rows if row[2]}
    return await _add_unit_denominators(db, result, accounts, selected, scope, brand, category,
                                        start_date, end_date, expected_days, comparable_days, known_asins,
                                        {key for key, pair in account_totals.items() if pair == (0, "vendor_sourcing")} | seller_days,
                                        event_asins)


async def _add_unit_denominators(db, result, accounts, selected, scope, brand, category,
                                 start_date, end_date, expected_days, comparable_days, known_asins, zero_days, event_asins):
    product_scope = scope if selected is not None else event_asins
    seller_ids = [aid for aid, a in accounts.items() if a.account_type == AccountType.SELLER]
    order_day = cast(func.timezone("UTC", Order.purchase_date), Date)
    order_parts = defaultdict(dict)
    if seller_ids:
        dates = []
        if start_date:
            dates.append(Order.purchase_date >= datetime.combine(start_date, datetime.min.time(), timezone.utc))
        if end_date:
            dates.append(Order.purchase_date < datetime.combine(end_date + timedelta(days=1), datetime.min.time(), timezone.utc))
        needed = _asin_selection(Order.account_id, OrderItem.asin, product_scope, brand, category)
        # Keep one group for all other Seller order items when the whole-account denominator is requested.
        product_column = OrderItem.asin if selected is not None else case((and_(*needed), OrderItem.asin))
        orders = select(Order.account_id, order_day, product_column, func.sum(OrderItem.quantity)).join(
            OrderItem, OrderItem.order_id == Order.id).where(
                Order.account_id.in_(seller_ids), *dates,
                func.lower(Order.order_status).notin_(["canceled", "cancelled"]),
            )
        if selected is not None:
            orders = orders.where(*needed)
        orders = orders.group_by(Order.account_id, order_day, product_column)
        for aid, day, product, units in (await db.execute(orders)).all():
            if units is not None:
                order_parts[aid, day][product] = units
    sales_parts = defaultdict(dict)
    markers = {}
    sales = select(SalesData.account_id, SalesData.date, SalesData.asin, SalesData.shipped_units,
                   SalesData.units_ordered, case((current_seller_day(SalesData), SalesData.asin_report_at))).where(
                       SalesData.account_id.in_(accounts), *_between(SalesData.date, start_date, end_date),
                       or_(SalesData.asin == DAILY_TOTAL_ASIN, and_(*_asin_selection(
                           SalesData.account_id, SalesData.asin, product_scope, brand, category))))
    for aid, day, product, shipped, ordered, captured in (await db.execute(sales)).all():
        vendor = accounts[aid].account_type == AccountType.VENDOR
        units = shipped if vendor else ordered
        if product == DAILY_TOTAL_ASIN:
            markers[aid, day] = (units, captured)
        elif units is not None:
            sales_parts[aid, day][product] = units

    bases = set()
    unit_keys = set()
    exact_asin_units = defaultdict(set)
    for key in order_parts.keys() | sales_parts.keys() | markers.keys():
        aid, day = key
        is_vendor = accounts[aid].account_type == AccountType.VENDOR
        marker, captured = markers.get(key, (None, None))
        if order_parts.get(key) and (marker is None or (selected is not None and captured is None)):
            parts = order_parts[key]
            basis = "seller_order_items"
            unfiltered = sum(parts.values())
        elif is_vendor or captured is not None or marker is not None:
            parts = sales_parts[key] if is_vendor or captured is not None else {}
            basis = "vendor_shipped" if is_vendor else "seller_sales"
            unfiltered = marker
        else:
            continue
        for product, count in parts.items():
            if product is not None and (selected is None or product in selected[aid]):
                result.asin_units[product] = result.asin_units.get(product, 0) + count
                exact_asin_units[key].add(product)
        if selected is None:
            count = unfiltered
        else:
            included = selected[aid] & parts.keys()
            count = sum(parts[p] for p in included) if included else None
        if count is not None:
            if selected is None or selected[aid].issubset(parts):
                unit_keys.add(key)
            bases.add(basis)
            result.daily_units[day] = result.daily_units.get(day, 0) + count
    result.total_units = sum(result.daily_units.values()) if result.daily_units else None
    result.denominator_sources = sorted(bases)
    if result.coverage == "full" and len(comparable_days & unit_keys) == len(accounts) * expected_days and result.total_units:
        result.return_rate = round(100 * result.total_returns / result.total_units, 4)
    for day in result.daily_returns:
        if all((aid, day) in comparable_days and (aid, day) in unit_keys for aid in accounts):
            result.rate_days.add(day)
    if expected_days:
        measured_days = Counter()
        for key, products in exact_asin_units.items():
            if key in zero_days:
                measured_days.update(products)
            else:
                measured_days.update(p for p in products if known_asins.get(key, {}).get(p) == "vendor_sourcing")
        result.rate_asins = {product for product, count in measured_days.items() if count == len(accounts) * expected_days}
    return result
