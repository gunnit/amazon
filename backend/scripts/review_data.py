"""Synthetic Italy review, for the empty disposable cluster of review_demo.py only."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import random
import secrets
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select

from app.config import settings
from app.models.advertising import AdvertisingKeywordMetrics, AdvertisingReportRequest
from app.models.amazon_account import SyncStatus
from app.models.inventory import InventoryData
from app.models.order import Order, OrderItem
from app.models.product import BSRHistory
from app.models.vendor_sales_report import VendorSalesReportRequest
from app.services.data_extraction import ADS_REPORTS_BY_PRODUCT, _day_windows
from app.services.history_evidence import record_interval
from scripts import dev_seed_catalog_monitor as seed

FIRST = date(2024, 1, 1)
# Keep January Seller sales, but omit its SP source reports. The first
# quarter demonstrates why a missing report is not zero advertising.
SELLER_ADS_START = date(2024, 2, 1)
ROME = ZoneInfo("Europe/Rome")
PASTA = {
    "required": ["item_name", "brand", "item_weight"],
    "properties": {
        "item_name": {"items": {"properties": {"value": {"type": "string"}, "language_tag": {"type": "string"}}}},
        "brand": {"items": {"properties": {"value": {"type": "string"}}}},
        "item_weight": {"items": {"required": ["value", "unit"], "properties": {
            "value": {"type": "number"}, "unit": {"type": "string", "enum": ["grams", "kilograms"]},
        }}},
    },
}
TARGETS = (
    "mestolo in silicone", "spatola legno", "frusta in acciaio", "pinze da cucina",
    "grattugia formaggio", "tagliere bambù", "coltello da pane", "contenitori vetro",
    "barattoli per spezie", "lunch box acciaio", "porta pranzo ermetico",
)


async def write(db, model, rows):
    for i in range(0, len(rows), 1000):
        await db.execute(insert(model).execution_options(render_nulls=True), rows[i:i + 1000])


def product_ad(account_id, campaign_id, asin, day, units, vendor):
    rng = random.Random(f"ad:{vendor}:{asin}:{day}")
    price = Decimal(str(seed.PRODUCT_BY_ASIN[asin].price))
    short = max(0, round(units * rng.uniform(.14, .32)))
    long = min(units, short + rng.choice((0, 0, 1)))
    cost = Decimal(str(round(float(price) * max(short, 1) * rng.uniform(.17, .32), 2)))
    clicks = max(long, round(float(cost) / rng.uniform(.38, .62)))
    return dict(account_id=account_id, campaign_id=campaign_id, asin=asin, date=day,
                impressions=round(clicks / rng.uniform(.003, .008)), clicks=clicks, cost=cost,
                attributed_sales_7d=short * price, attributed_sales_14d=long * price,
                attributed_units_ordered_7d=short, attributed_units_ordered_14d=long,
                attributed_orders=short, attributed_orders_14d=long)


def ratios(row, vendor):
    sales = row["attributed_sales_14d" if vendor else "attributed_sales_7d"]
    cost = row["cost"]
    return dict(ctr=row["clicks"] / row["impressions"] * 100, cpc=cost / row["clicks"],
                acos=cost * 100 / sales if sales else None, roas=sales / cost)


async def advertising(db, account, quantities, days):
    vendor = account.account_type == seed.AccountType.VENDOR
    targets = dict(zip([p.asin for p in seed.PRODUCTS if p.units_per_day], TARGETS, strict=True))
    for code, label, products in seed.CAMPAIGNS[:1 if vendor else None]:
        campaign = seed.AdvertisingCampaign(
            account_id=account.id, campaign_id=("V" if vendor else "S") + code,
            campaign_name=("Demo Vendor · " if vendor else "Demo Seller · ") + label.replace("Automatica", "Manuale"),
            campaign_type="sponsoredProducts", state="enabled", daily_budget=90, targeting_type="MANUAL",
        )
        db.add(campaign)
        await db.flush()
        asins, keywords, totals = [], [], []
        for day in days:
            if not vendor and day < SELLER_ADS_START:
                continue
            total = Counter()
            for asin in products:
                ad = product_ad(account.id, campaign.id, asin, day, quantities[asin, day], vendor)
                metrics = {k: v for k, v in ad.items() if k not in ("account_id", "campaign_id", "asin", "date")}
                total.update(metrics)
                asins.append({**ad, **ratios(metrics, vendor)})
                keywords.append(dict(campaign_id=campaign.id, date=day, keyword=targets[asin], match_type="EXACT",
                                     **metrics))
            totals.append(dict(campaign_id=campaign.id, date=day, **total, **ratios(total, vendor),
                               attributed_sales_1d=total["attributed_sales_7d"] * Decimal(".75"),
                               attributed_units_ordered_1d=round(total["attributed_units_ordered_7d"] * .75),
                               attributed_sales_30d=total["attributed_sales_14d"],
                               attributed_units_ordered_30d=total["attributed_units_ordered_14d"]))
        await write(db, seed.AdvertisingMetrics, totals)
        await write(db, seed.AdvertisingMetricsByAsin, asins)
        await write(db, AdvertisingKeywordMetrics, keywords)

    # Brands and Display had zero activity. Their completed empty reports
    # distinguish a measured zero from an unreported window in the actual API.
    await write(db, AdvertisingReportRequest, [
        dict(account_id=account.id, profile_id=account.advertising_profile_id,
             report_type=kind, report_id=f"DEMO-{kind}-{start}", status="completed",
             start_date=start, end_date=end)
        for kinds in ADS_REPORTS_BY_PRODUCT.values() for kind in kinds
        for start, end in _day_windows(SELLER_ADS_START if not vendor and kind.startswith("sp_")
                                       else days[0], days[-1], 31)
    ])


async def seller_orders(db, rows, end):
    """Match actual sold quantities and amounts, accounting for multi-unit orders."""
    headers, items, returns = [], [], []
    rng = random.Random(104)
    reasons = ("DEFECTIVE", "NOT_AS_DESCRIBED", "UNWANTED_ITEM", "DAMAGED_BY_CARRIER")
    sequence = 0
    for row in rows:
        day, asin = row["date"], row["asin"]
        if asin == seed.DAILY_TOTAL_ASIN:
            continue
        spec = seed.PRODUCT_BY_ASIN[asin]
        for number in range(row["total_order_items"]):
            sequence += 1
            quantity = 1 if number else 1 + row["units_ordered"] - row["total_order_items"]
            price = Decimal(str(spec.price)) * quantity
            # Keep each order on the same UTC and Rome calendar day.
            hour = rng.choice((5, 7, 8, 9, 10, 11, 12, 12, 13, 14, 16, 17, 18, 19, 20, 20, 21, 21, 22, 23))
            stamp = datetime.combine(day, time(hour, rng.randrange(60)), tzinfo=ROME)
            reference = f"DEMO-{sequence:08d}"
            headers.append(dict(id=sequence, account_id=row["account_id"], amazon_order_id=reference,
                                purchase_date=stamp, order_status="Shipped", fulfillment_channel="AFN",
                                marketplace_id=seed.MP, order_total=price, currency="EUR", number_of_items=quantity))
            items.append(dict(order_id=sequence, asin=asin, sku=spec.sku, title=spec.title, quantity=quantity,
                              item_price=price, item_tax=round(price * Decimal("0.18"), 2)))
            if rng.random() < .027:
                returned = day + timedelta(days=rng.randint(3, 18))
                if returned <= end:
                    returns.append(dict(account_id=row["account_id"], amazon_order_id=reference, asin=asin,
                                        sku=spec.sku, return_date=returned, quantity=1, reason=rng.choice(reasons),
                                        disposition="SELLABLE"))
        if len(headers) > 4000:
            await write(db, Order, headers)
            await write(db, OrderItem, items)
            headers, items = [], []
    await write(db, Order, headers)
    await write(db, OrderItem, items)
    await write(db, seed.ReturnData, returns)


async def vendor_sales(db, vendor, days):
    sales, returns, totals, units = [], [], Counter(), {}
    for day in days:
        total_units, revenue = 0, Decimal(0)
        for asin, sku in seed.VENDOR_SKUS.items():
            rng = random.Random(f"vendor:{asin}:{day}")
            count = round(seed._weekday(day) * seed._season(day) * rng.uniform(5, 21))
            value = count * Decimal(str(seed.PRODUCT_BY_ASIN[asin].price))
            units[asin, day] = count
            total_units += count
            revenue += value
            sales.append(dict(account_id=vendor.id, date=day, asin=asin, sku=sku, shipped_units=count,
                              shipped_revenue=value, ordered_product_sales=None, units_ordered=None))
            if rng.random() < .24:
                totals[day] += 1
                returns.append(dict(account_id=vendor.id, asin=asin, return_date=day,
                                    quantity=1, distributor_view="SOURCING"))
        sales.append(dict(account_id=vendor.id, date=day, asin=seed.DAILY_TOTAL_ASIN,
                          shipped_units=total_units, shipped_revenue=revenue,
                          ordered_product_sales=None, units_ordered=None))
    await write(db, seed.SalesData, sales)
    await write(db, seed.ReturnData, returns)
    receipts = []
    for start, end in _day_windows(days[0], days[-1], 15):
        dates = [d for d in days if start <= d <= end]
        receipts.append(dict(account_id=vendor.id, marketplace_id=seed.MP, report_id=f"DEMO-SRC-{start}",
                             status="completed", start_date=start, end_date=end, distributor_view="SOURCING",
                             sourcing_only=True, applied_dates=[d.isoformat() for d in dates],
                             applied_returns={d.isoformat(): list(seed.VENDOR_SKUS) for d in dates},
                             applied_return_totals={d.isoformat(): totals[d] for d in dates}))
    await write(db, VendorSalesReportRequest, receipts)
    return units


async def stock(db, account, days):
    rows, ranks = [], []
    for p in (await db.scalars(select(seed.Product).where(seed.Product.account_id == account.id))).all():
        if not seed.PRODUCT_BY_ASIN[p.asin].units_per_day:
            continue
        rng = random.Random(f"stock:{p.asin}")
        base = rng.randint(400, 1800)
        for day in days[-120:]:
            available = rng.randint(14, 40) if p.asin.endswith("2") else rng.randint(150, 500)
            p.current_bsr = round(base * rng.uniform(.8, 1.15))
            p.rating, p.review_count = round(rng.uniform(3.9, 4.9), 1), rng.randint(140, 1800)
            rows.append(dict(account_id=account.id, snapshot_date=day, asin=p.asin, sku=p.sku,
                             afn_fulfillable_quantity=available, afn_total_quantity=available + 5,
                             afn_reserved_quantity=5, afn_inbound_working_quantity=0, afn_inbound_shipped_quantity=0))
            ranks.append(dict(product_id=p.id, date=day, category=p.category, bsr=p.current_bsr))
    await write(db, InventoryData, rows)
    await write(db, BSRHistory, ranks)


async def populate(db, origin):
    """Called after migration, before serving any requests."""
    url = db.get_bind().url
    if ((url.host, url.port, url.username, url.database) != ("127.0.0.1", 55418, "review", "postgres")
            or settings.APP_ENV != "development" or not settings.DEV_FIXTURE_AMAZON_DIR
            or settings.ENABLE_INPROCESS_SCHEDULER or await db.scalar(select(seed.Organization.id).limit(1))
            or await db.scalar(select(seed.User.id).limit(1))):
        raise RuntimeError("Demo requires a new, empty private database.")
    config = seed.SeedConfig(admin_email="demo@example.com", admin_password=secrets.token_urlsafe(),
                             org_name="DEMO · Dati simulati", org_slug="review-synthetic",
                             fixture_dir=Path(settings.DEV_FIXTURE_AMAZON_DIR),
                             image_base_url=origin + seed.IMAGES_ROUTE)
    if config.fixture_dir.exists():
        raise RuntimeError("Demo requires a new fixture directory.")
    seed.write_fixtures(config)
    seed._dump(config.fixture_dir / "product_types" / "PASTA.json", PASTA)
    org, user = await seed._organization_and_admin(db, config)
    seller = await seed._account(db, org, "DEMO Seller IT", seed.AccountType.SELLER, "TESTSELLER")
    vendor = await seed._account(db, org, "DEMO Vendor IT", seed.AccountType.VENDOR, None)
    await seed._products(db, seller, list(seed.PRODUCTS), {p.asin: p.sku for p in seed.PRODUCTS})
    await seed._products(db, vendor, [seed.PRODUCT_BY_ASIN[a] for a in seed.VENDOR_SKUS], seed.VENDOR_SKUS)
    now = datetime.now(timezone.utc)
    days = [FIRST + timedelta(days=i) for i in range((config.today - FIRST).days + 1)]
    for account in (seller, vendor):
        account.sync_status = SyncStatus.SUCCESS
        account.advertising_profile_id = "DEMO-" + account.account_type.value
        account.last_sync_at = account.last_sync_succeeded_at = now
        account.last_backfill_range_start, account.last_backfill_range_end = FIRST, config.today
        account.last_backfill_status = "success"
        account.last_backfill_completed_at = now
        await stock(db, account, days)
        terms = [row for i in range(0, len(days), seed.SEARCH_TERM_WEEKS * 7)
                 for row in seed._search_term_rows(account.id, config.today - timedelta(days=i))
                 if row["week_start"] >= FIRST and (account == seller or any(
                     p["asin"] in seed.VENDOR_SKUS for p in row["top_clicked"]))]
        await write(db, seed.BrandSearchTerm, terms)
    # The original seed computes growth from the number of requested days.
    # Freeze this denominator for the review so the checkpoint figures repeat.
    rows, units = seed._sales_rows(seller.id, FIRST, len(days), trend_days=(date(2026, 12, 16) - FIRST).days + 1)
    for row in rows:
        if row["asin"] == seed.DAILY_TOTAL_ASIN:
            row["asin_report_at"] = now
    await write(db, seed.SalesData, rows)
    await seller_orders(db, rows, config.today)
    for source in ("orders", "fba", "mfn"):
        await record_interval(db, seller.id, source, FIRST - timedelta(days=1), config.today + timedelta(days=2))
    await advertising(db, seller, units, days)
    await advertising(db, vendor, await vendor_sales(db, vendor, days), days)
    await seed._competitors(db, org, FIRST, len(days))
    await db.commit()
    scans = await seed.run_scans(db, seed.Seeded(org, user, seller, vendor), config)
    if any(scan["second_scan"]["failed"] for scan in scans.values()):
        raise RuntimeError("Demo catalog failed to scan.")
    return user.id, seller.id
