"""Analytics service for computing KPIs and trends."""
from datetime import date, datetime, timedelta
from typing import List, Dict, Any, Optional
from uuid import UUID
from decimal import Decimal
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, cast, Date

from app.models.amazon_account import AmazonAccount, AccountType
from app.models.sales_data import SalesData
from app.models.advertising import AdvertisingMetrics, AdvertisingCampaign, AdvertisingMetricsByAsin, AdvertisingReportRequest
from app.models.product import Product, BSRHistory
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.ads_attribution import complete_sum, console_sales
from app.services.granularity import Granularity, granularity_for_account_types
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale


class AnalyticsService:
    """Service for analytics computations."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def daily_digest_metrics(self, organization_id: UUID, today: date) -> list[dict]:
        """One comparison per active account, preserving nulls, currencies and actual report dates."""
        from app.models.amazon_account import AccountType
        from app.services.data_extraction import VENDOR_REPORT_LAG_DAYS

        seller_date = today - timedelta(days=1)
        vendor_date = today - timedelta(days=VENDOR_REPORT_LAG_DAYS)
        dates = {seller_date, vendor_date}
        dates.update({day - timedelta(days=1) for day in dates})
        rows = (await self.db.execute(
            select(
                AmazonAccount.id, AmazonAccount.account_name, AmazonAccount.account_type,
                SalesData.date, SalesData.currency,
                display_revenue_expr().label("revenue"), display_units_expr().label("units"),
            )
            .select_from(AmazonAccount)
            .outerjoin(SalesData, (
                (SalesData.account_id == AmazonAccount.id)
                & (SalesData.asin == DAILY_TOTAL_ASIN)
                & SalesData.date.in_(dates)
            ))
            .where(AmazonAccount.organization_id == organization_id, AmazonAccount.is_active.is_(True))
            .order_by(AmazonAccount.account_name, AmazonAccount.id)
        )).all()

        accounts = {row.id: row for row in rows}
        observations = {(row.id, row.date): row for row in rows if row.date is not None}
        metrics = []
        for account_id, account in accounts.items():
            vendor = account.account_type == AccountType.VENDOR
            day = vendor_date if vendor else seller_date
            current = observations.get((account_id, day))
            previous = observations.get((account_id, day - timedelta(days=1)))
            currency = current.currency if current else None
            item = {
                "account_name": account.account_name, "date": day, "currency": currency,
                "vendor": vendor,
            }
            for key in ("revenue", "units"):
                value = getattr(current, key, None)
                baseline = getattr(previous, key, None)
                if key == "revenue" and not currency:
                    value = None
                if key == "revenue" and previous and previous.currency != currency:
                    baseline = None
                item[key] = value
                item[f"{key}_change"] = (
                    float((value - baseline) * 100 / baseline)
                    if value is not None and baseline is not None and baseline > 0 else None
                )
            metrics.append(item)
        return metrics

    async def compute_dashboard_kpis(
        self,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
    ) -> Dict[str, Any]:
        """Compute dashboard KPIs for specified accounts and date range."""
        # Calculate previous period for comparison
        period_days = (end_date - start_date).days
        prev_start = start_date - timedelta(days=period_days + 1)
        prev_end = start_date - timedelta(days=1)

        # Current period metrics
        current = await self._get_period_metrics(account_ids, start_date, end_date)
        previous = await self._get_period_metrics(account_ids, prev_start, prev_end)

        return {
            "current": current,
            "previous": previous,
            "changes": self._calculate_changes(current, previous),
        }

    async def _get_period_metrics(
        self,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
    ) -> Dict[str, Any]:
        """Get metrics for a specific period.

        Totals (revenue/units/order lines) come from the DAILY_TOTAL_ASIN sentinel
        rows so they match what salesAndTrafficByDate reports. Active ASIN
        counts come from real per-ASIN rows, otherwise the sentinel itself
        would be counted as a product.
        """
        totals_query = (
            select(
                func.sum(display_revenue_expr()).label("revenue"),
                func.sum(display_units_expr()).label("units"),
                func.sum(SalesData.total_order_items).label("orders"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
        )

        totals_row = (await self.db.execute(totals_query)).one()

        active_asins_query = (
            select(func.count(func.distinct(SalesData.asin)))
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                SalesData.asin != DAILY_TOTAL_ASIN,
                display_units_expr() > 0,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
        )
        active_asins = int((await self.db.execute(active_asins_query)).scalar() or 0)

        revenue = float(totals_row.revenue or 0)
        units = int(totals_row.units or 0)
        orders = int(totals_row.orders or 0)

        return {
            "revenue": revenue,
            "units": units,
            "orders": orders,
            "average_order_value": revenue / orders if orders > 0 else 0,
            "active_asins": active_asins,
        }

    def _calculate_changes(
        self,
        current: Dict[str, Any],
        previous: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Calculate percentage changes between periods."""
        changes = {}
        for key in ["revenue", "units", "orders", "average_order_value"]:
            curr_val = current.get(key, 0)
            prev_val = previous.get(key, 0)

            if prev_val > 0:
                change = ((curr_val - prev_val) / prev_val) * 100
            elif curr_val > 0:
                change = 100
            else:
                change = 0

            changes[key] = {
                "absolute": curr_val - prev_val,
                "percent": round(change, 2),
                "trend": "up" if change > 5 else ("down" if change < -5 else "stable"),
            }

        return changes

    async def compute_trends(
        self,
        account_ids: List[UUID],
        metric: str,
        start_date: date,
        end_date: date,
        group_by: str = "day",
    ) -> List[Dict[str, Any]]:
        """Compute trend data for a metric."""
        if metric == "revenue":
            value_expr = func.sum(display_revenue_expr())
        elif metric == "units":
            value_expr = func.sum(display_units_expr())
        elif metric == "orders":
            value_expr = func.sum(SalesData.total_order_items)
        else:
            raise ValueError(f"Unknown metric: {metric}")

        query = (
            select(SalesData.date, value_expr.label("value"))
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
            .group_by(SalesData.date)
            .order_by(SalesData.date)
        )

        result = await self.db.execute(query)
        rows = result.all()

        return [
            {"date": row.date.isoformat(), "value": float(row.value or 0)}
            for row in rows
        ]

    async def get_top_products(
        self,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
        sort_by: str = "revenue",
        limit: int = 10,
    ) -> List[Dict[str, Any]]:
        """Get top performing products."""
        if sort_by == "revenue":
            order_expr = func.sum(display_revenue_expr()).desc()
        elif sort_by == "units":
            order_expr = func.sum(display_units_expr()).desc()
        else:
            order_expr = func.sum(display_revenue_expr()).desc()

        query = (
            select(
                SalesData.asin,
                func.sum(display_revenue_expr()).label("revenue"),
                func.sum(display_units_expr()).label("units"),
                func.sum(SalesData.total_order_items).label("orders"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                SalesData.asin != DAILY_TOTAL_ASIN,
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
            .group_by(SalesData.asin)
            .order_by(order_expr)
            .limit(limit)
        )

        result = await self.db.execute(query)
        rows = result.all()

        asins = [row.asin for row in rows]

        ad_query = (
            select(
                AdvertisingMetricsByAsin.asin,
                func.sum(AdvertisingMetricsByAsin.cost).label("ad_spend"),
                complete_sum(console_sales(AdvertisingMetricsByAsin)).label("ad_sales"),
            )
            .where(
                AdvertisingMetricsByAsin.account_id.in_(account_ids),
                AdvertisingMetricsByAsin.asin.in_(asins),
                AdvertisingMetricsByAsin.date >= start_date,
                AdvertisingMetricsByAsin.date <= end_date,
            )
            .group_by(AdvertisingMetricsByAsin.asin)
        )
        ad_result = await self.db.execute(ad_query)
        ad_by_asin = {r.asin: r for r in ad_result.all()}

        products = []
        for row in rows:
            product_result = await self.db.execute(
                select(Product)
                .where(
                    Product.asin == row.asin,
                    Product.account_id.in_(account_ids),
                )
                .limit(1)
            )
            product = product_result.scalar_one_or_none()

            ad = ad_by_asin.get(row.asin)
            ad_spend = float(ad.ad_spend) if ad and ad.ad_spend else 0.0
            ad_sales = None if ad and ad.ad_sales is None else float(ad.ad_sales if ad else 0)
            ad_acos = (ad_spend / ad_sales * 100) if ad_sales and ad_sales > 0 else None
            ad_roas = (ad_sales / ad_spend) if ad_spend > 0 and ad_sales is not None else None

            products.append({
                "asin": row.asin,
                "title": product.title if product else None,
                "revenue": float(row.revenue),
                "units": int(row.units),
                "orders": int(row.orders),
                "ad_spend": ad_spend,
                "ad_sales": ad_sales,
                "acos": round(ad_acos, 1) if ad_acos is not None else None,
                "roas": round(ad_roas, 2) if ad_roas is not None else None,
            })

        return products

    async def asin_sales_breakdown(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
    ) -> Dict[str, float]:
        """Per-ASIN sales for a period, as an ``{asin: sales}`` map.

        Per-ASIN rows are daily for both account types — vendor straight from the
        Vendor Sales report, seller rebuilt from Orders — so a period is a plain
        sum. Returns the full map (no top-N truncation) so callers can compute
        period-over-period deltas.
        """
        if not account_ids:
            return {}

        return {
            row.asin: self._as_float(row.total_sales)
            for row in await self._sum_asin_sales(account_ids, date_from, date_to)
        }

    async def compute_advertising_metrics(
        self,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
    ) -> Dict[str, Any]:
        """Compute advertising performance metrics."""
        campaigns_query = select(AdvertisingCampaign.id).where(
            AdvertisingCampaign.account_id.in_(account_ids)
        )

        query = (
            select(
                func.sum(AdvertisingMetrics.impressions).label("impressions"),
                func.sum(AdvertisingMetrics.clicks).label("clicks"),
                func.sum(AdvertisingMetrics.cost).label("cost"),
                complete_sum(console_sales(AdvertisingMetrics)).label("sales"),
            )
            .where(
                AdvertisingMetrics.campaign_id.in_(campaigns_query),
                AdvertisingMetrics.date >= start_date,
                AdvertisingMetrics.date <= end_date,
            )
        )

        result = await self.db.execute(query)
        row = result.one()

        impressions = int(row.impressions or 0)
        clicks = int(row.clicks or 0)
        cost = float(row.cost or 0)
        sales = float(row.sales) if row.sales is not None else None

        return {
            "impressions": impressions,
            "clicks": clicks,
            "cost": cost,
            "sales": sales,
            "ctr": (clicks / impressions * 100) if impressions > 0 else 0,
            "cpc": cost / clicks if clicks > 0 else 0,
            "acos": (cost / sales * 100) if sales else None,
            "roas": sales / cost if cost > 0 and sales is not None else None,
        }

    async def _ads_coverage(self, account_ids: List[UUID]) -> tuple[Optional[date], Optional[date]]:
        """Historical campaign metric bounds for the scoped accounts."""
        if not account_ids:
            return None, None
        campaigns_query = select(AdvertisingCampaign.id).where(
            AdvertisingCampaign.account_id.in_(account_ids)
        )
        row = (
            await self.db.execute(
                select(
                    func.min(AdvertisingMetrics.date).label("ads_from"),
                    func.max(AdvertisingMetrics.date).label("ads_until"),
                ).where(AdvertisingMetrics.campaign_id.in_(campaigns_query))
            )
        ).one()
        return row.ads_from, row.ads_until

    async def _ads_period_coverage(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        previous_start: date,
        *,
        by_asin: bool,
        covered_dates: set | None = None,
    ) -> tuple[str, str]:
        """Check source coverage per account, day, and expected report type."""
        if not account_ids:
            return "none", "none"

        if by_asin:
            # A report can have data while this particular ASIN has no ad activity.
            account = AdvertisingMetricsByAsin.account_id
            report_date = AdvertisingMetricsByAsin.date
            report_days = select(account, report_date.label("report_date"))
        else:
            account = AdvertisingCampaign.account_id
            report_date = AdvertisingMetrics.date
            report_days = (
                select(account, report_date.label("report_date"))
                .select_from(AdvertisingMetrics)
                .join(AdvertisingCampaign, AdvertisingCampaign.id == AdvertisingMetrics.campaign_id)
            )

        observed = report_days.where(
            account.in_(account_ids), report_date.between(previous_start, date_to)
        ).distinct().subquery()
        summary = select(
            func.count().filter(observed.c.report_date >= date_from).label("current_days"),
            func.count().filter(observed.c.report_date < date_from).label("previous_days"),
        )
        row = (await self.db.execute(summary)).one()

        # A row from one campaign cannot certify the other reports requested for
        # that day. Completed empty provider reports also count as observations.
        from app.config import settings
        Receipt = AdvertisingReportRequest

        required = ({"sp_advertised_product", "sd_advertised_product"} if by_asin
                    else {"sp_campaigns", "sb_campaigns", "sd_campaigns"})
        current_profile = func.coalesce(func.nullif(AmazonAccount.advertising_profile_id, ""),
                                        settings.AMAZON_ADS_PROFILE_ID)
        receipts = (await self.db.execute(select(
            Receipt.account_id, Receipt.report_type, Receipt.start_date, Receipt.end_date, Receipt.status,
        ).join(AmazonAccount, AmazonAccount.id == Receipt.account_id).where(
            Receipt.account_id.in_(account_ids), Receipt.profile_id == current_profile,
            Receipt.report_type.in_(required), Receipt.start_date <= date_to, Receipt.end_date >= previous_start,
        ).order_by(Receipt.requested_at, Receipt.id))).all()
        states = {}
        for receipt in receipts:
            day = max(receipt.start_date, previous_start)
            last = min(receipt.end_date, date_to)
            while day <= last:
                key = (receipt.account_id, day, receipt.report_type)
                # Retain previously completed evidence while a revision is pending or unavailable.
                if states.get(key) != "completed":
                    states[key] = receipt.status
                day += timedelta(days=1)

        if covered_dates is not None:
            for i in range((date_to - date_from).days + 1):
                day = date_from + timedelta(days=i)
                if all(states.get((a, day, kind)) == "completed" for a in account_ids for kind in required):
                    covered_dates.add(day)

        def period_status(start, end, observed_days):
            statuses = [state for (_, day, _), state in states.items() if start <= day <= end]
            required_count = len(set(account_ids)) * ((end - start).days + 1) * len(required)
            if required_count > 0 and sum(state == "completed" for state in statuses) == required_count:
                return "full"
            return "partial" if observed_days or "completed" in statuses else "none"

        return (period_status(date_from, date_to, row.current_days),
                period_status(previous_start, date_from - timedelta(days=1), row.previous_days))

    @staticmethod
    def _coverage_status(observed_days: int, expected_days: int) -> str:
        if not observed_days:
            return "none"
        return "full" if observed_days == expected_days else "partial"

    def _retail_proof(self, account_ids, start, end, by_asin, currency=None):
        source = SalesData.asin == DAILY_TOTAL_ASIN
        if by_asin:
            from app.services.seller_product_reports import current_seller_day
            from sqlalchemy import tuple_
            vendors = select(AmazonAccount.id).where(AmazonAccount.account_type == AccountType.VENDOR)
            # A total-only archive never proves which ASINs were shipped.
            scope = [SalesData.account_id.in_(account_ids), SalesData.date.between(start, end),
                     SalesData.asin != DAILY_TOTAL_ASIN]
            children = select(SalesData.account_id, SalesData.date, func.sum(SalesData.shipped_revenue),
                              func.sum(SalesData.shipped_units)).where(*scope).group_by(
                SalesData.account_id, SalesData.date
            ).having(func.count(SalesData.shipped_revenue) == func.count(),
                     func.count(SalesData.shipped_units) == func.count()).correlate(None)
            vendor_detail = (SalesData.account_id.in_(vendors) & tuple_(
                SalesData.account_id, SalesData.date, SalesData.shipped_revenue, SalesData.shipped_units
            ).in_(children))
            seller_detail = (~SalesData.account_id.in_(vendors)) & current_seller_day(SalesData)
            if currency:
                mismatch = select(SalesData.account_id, SalesData.date).where(
                    *scope, SalesData.currency.is_distinct_from(currency)
                ).correlate(None)
                source = source & ~tuple_(SalesData.account_id, SalesData.date).in_(mismatch)
            source = source & (vendor_detail | seller_detail)
        if currency:
            source = source & (SalesData.currency == currency)
        return source & display_revenue_expr().is_not(None)

    async def retail_period_day_counts(
        self, account_ids: List[UUID], date_from: date, date_to: date, previous_start: date, *, by_asin: bool, currency: str | None = None,
    ) -> tuple[int, int]:
        """Count distinct reported account-days at the same grain used for Retail revenue."""
        if not account_ids:
            return 0, 0
        # A target ASIN may have no activity in an otherwise observed product report.
        source = self._retail_proof(account_ids, previous_start, date_to, by_asin, currency)
        observed = select(SalesData.account_id, SalesData.date.label("report_date")).where(
            SalesData.account_id.in_(account_ids), SalesData.date.between(previous_start, date_to), source,
        ).distinct().subquery()
        row = (await self.db.execute(select(
            func.count().filter(observed.c.report_date >= date_from).label("current_days"),
            func.count().filter(observed.c.report_date < date_from).label("previous_days"),
        ))).one()
        return row.current_days, row.previous_days

    async def _resolve_granularity(self, account_ids: List[UUID]) -> Granularity:
        """Resolve granularity from the resolved in-scope account ids."""
        if not account_ids:
            return Granularity.UNKNOWN
        account_types = (
            await self.db.execute(
                select(AmazonAccount.account_type).where(AmazonAccount.id.in_(account_ids))
            )
        ).scalars().all()
        return granularity_for_account_types(account_types)

    async def get_ads_vs_organic(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        group_by: str = "day",
        asin: Optional[str] = None,
        language: str = "en",
    ) -> Dict[str, Any]:
        """Compare total sales with ad-attributed sales for the selected period."""
        from app.services.catalog_service import _marketplace_currency

        self._validate_group_by(group_by)
        asin = self._normalize_optional_asin(asin)

        types_rows = []
        if account_ids:
            types_rows = (
                await self.db.execute(
                    select(AmazonAccount.id, AmazonAccount.account_type, AmazonAccount.marketplace_country).where(
                        AmazonAccount.id.in_(account_ids)
                    )
                )
            ).all()
        currencies = sorted({_marketplace_currency(row.marketplace_country) for row in types_rows})
        mixed_currency = len(currencies) > 1
        granularity = granularity_for_account_types([r.account_type for r in types_rows])
        # Monthly (vendor-only) data cannot be split into coherent daily/weekly
        # buckets, so force a monthly cadence regardless of the requested group.
        if granularity == Granularity.MONTHLY and group_by != "month":
            group_by = "month"

        market_currency = currencies[0] if len(currencies) == 1 else None
        current_series = await self._fetch_ads_vs_organic_series(
            account_ids=account_ids,
            date_from=date_from,
            date_to=date_to,
            group_by=group_by,
            asin=asin,
            currency=market_currency,
        )

        prev_start, prev_end = self._previous_period(date_from, date_to)
        previous_series = await self._fetch_ads_vs_organic_series(
            account_ids=account_ids,
            date_from=prev_start,
            date_to=prev_end,
            group_by=group_by,
            asin=asin,
            currency=market_currency,
        )

        ads_data_from, ads_data_until = await self._ads_coverage(account_ids)
        covered_dates = set()
        ads_coverage, previous_ads_coverage = await self._ads_period_coverage(
            account_ids, date_from, date_to, prev_start, by_asin=asin is not None, covered_dates=covered_dates
        )
        expected_days = len(set(account_ids)) * ((date_to - date_from).days + 1)
        retail_days, previous_retail_days = await self.retail_period_day_counts(
            account_ids, date_from, date_to, prev_start, by_asin=asin is not None,
            currency=market_currency,
        )
        retail_coverage = self._coverage_status(retail_days, expected_days)
        previous_retail_coverage = self._coverage_status(previous_retail_days, expected_days)
        current_series, current_totals = self._covered_sales(current_series, retail_coverage, ads_coverage)
        _, previous_totals = self._covered_sales(previous_series, previous_retail_coverage, previous_ads_coverage)
        # Ordered Seller and shipped Vendor revenue measure different events.
        if granularity == Granularity.MIXED:
            for entry in [*current_series, current_totals, previous_totals]:
                entry.update(organic_sales=None, ad_share_pct=None, organic_share_pct=None, tacos=None)
        retail_comparable = retail_coverage == previous_retail_coverage == "full"
        ads_comparable = ads_coverage == previous_ads_coverage == "full"
        comparisons = {"total_sales": retail_comparable, "ad_sales": ads_comparable, "ad_spend": ads_comparable}

        if mixed_currency:
            # Retail, spend and attributed sales must share a unit before any
            # totals, sales shares or period comparisons can be interpreted.
            current_totals = dict.fromkeys(current_totals)
            current_series = []
        summary = {}
        for key, value in current_totals.items():
            comparable = comparisons.get(key, retail_comparable and ads_comparable)
            previous = previous_totals[key] if comparable else None
            if value is not None and previous is not None:
                summary[key] = self._build_metric_value(value, previous)
            else:
                summary[key] = {"value": value, "previous_value": None, "change_percent": None,
                                "trend": "stable", "is_available": value is not None}
        attribution_notes: list[str] = []
        if asin:
            attribution_notes.append(
                "Con il filtro ASIN le vendite pubblicitarie provengono dai report per prodotto di Sponsored Products e Sponsored Display disponibili nel periodo. Le campagne Sponsored Brands sono escluse."
                if language == "it"
                else "With an ASIN filter, ad sales come from the available Sponsored Products and Sponsored Display product reports for the period. Sponsored Brands campaigns are excluded."
            )
        attribution_notes.append(
            "Sponsored Products usa l’attribuzione a 7 giorni per i seller e a 14 giorni per i vendor. Sponsored Brands e Display usano la finestra del proprio report. Le vendite attribuite possono superare il fatturato retail di un singolo giorno."
            if language == "it"
            else "Sponsored Products uses 7-day attribution for sellers and 14-day attribution for vendors. Sponsored Brands and Display use their report’s attribution window. Attributed sales can exceed retail revenue for an individual day."
        )

        response: Dict[str, Any] = {
            "currency": currencies[0] if len(currencies) == 1 else None,
            "currencies": currencies,
            "summary": {
                **summary,
                "period_start": date_from,
                "period_end": date_to,
                "previous_period_start": prev_start,
                "previous_period_end": prev_end,
            },
            "time_series": current_series,
            "asin_breakdown": None,
            "breakdown_notes": [],
            "group_by": group_by,
            "granularity": granularity.value,
            "asin": asin,
            "attribution_notes": attribution_notes,
            "ads_data_from": ads_data_from,
            "ads_data_until": ads_data_until,
            "ads_coverage": ads_coverage,
            "previous_ads_coverage": previous_ads_coverage,
            "retail_coverage": retail_coverage,
            "previous_retail_coverage": previous_retail_coverage,
            "required_account_days": expected_days,
            "retail_account_days": retail_days,
            "previous_retail_account_days": previous_retail_days,
        }

        if asin is None and not mixed_currency:
            response["asin_breakdown"] = await self._fetch_asin_breakdown(
                account_ids=account_ids,
                date_from=date_from,
                date_to=date_to, currency=market_currency,
            )

        if not mixed_currency and granularity != Granularity.MIXED and covered_dates and retail_days:
            if ads_coverage == retail_coverage == "full" and current_totals["ad_sales"] is not None:
                response.update(comparable_summary=response["summary"], comparable_days=len(covered_dates),
                                comparable_from=date_from, comparable_to=date_to)
            else:
                from app.services.common_days import attach_comparable
                await attach_comparable(self, response, account_ids, date_from, date_to, asin, covered_dates)
        return response

    async def _fetch_ads_vs_organic_series(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        group_by: str,
        asin: Optional[str],
        currency: str | None = None,
    ) -> List[Dict[str, Any]]:
        """Fetch aligned sales and ad sales for each account/date bucket."""
        if date_from > date_to:
            raise ValueError("date_from must be on or before date_to")

        bucket_dates = list(self._iter_bucket_dates(date_from, date_to, group_by))
        if not account_ids:
            return [{"date": bucket_date} for bucket_date in bucket_dates]

        if asin:
            totals_by_bucket = await self._asin_series_totals(
                account_ids=account_ids,
                date_from=date_from,
                date_to=date_to,
                group_by=group_by, currency=currency,
                asin=asin,
            )
        else:
            totals_by_bucket = await self._account_series_totals(
                account_ids=account_ids,
                date_from=date_from,
                date_to=date_to,
                group_by=group_by, currency=currency,
            )

        return [{"date": bucket, **totals_by_bucket.get(bucket, {})} for bucket in bucket_dates]

    async def _account_series_totals(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        group_by: str,
        currency: str | None = None,
    ) -> Dict[date, Dict[str, float]]:
        """Per-bucket account-level sales (sentinel rows) and campaign ad sales."""
        sales_bucket = self._bucket_expression(SalesData.date, group_by).label("bucket_date")
        sales_query = (
            select(
                SalesData.account_id.label("account_id"),
                sales_bucket,
                func.sum(display_revenue_expr()).label("total_sales"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                *([SalesData.currency == currency] if currency else []),
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date >= date_from,
                SalesData.date <= date_to,
            )
            .group_by(SalesData.account_id, sales_bucket)
            .order_by(sales_bucket, SalesData.account_id)
        )

        campaign_accounts = (
            select(
                AdvertisingCampaign.id.label("campaign_id"),
                AdvertisingCampaign.account_id.label("account_id"),
            )
            .where(AdvertisingCampaign.account_id.in_(account_ids))
            .subquery()
        )
        ads_bucket = self._bucket_expression(AdvertisingMetrics.date, group_by).label("bucket_date")
        ads_query = (
            select(
                campaign_accounts.c.account_id.label("account_id"),
                ads_bucket,
                complete_sum(console_sales(AdvertisingMetrics)).label("ad_sales"),
                func.sum(AdvertisingMetrics.cost).label("ad_spend"),
            )
            .select_from(AdvertisingMetrics)
            .join(
                campaign_accounts,
                campaign_accounts.c.campaign_id == AdvertisingMetrics.campaign_id,
            )
            .where(
                AdvertisingMetrics.date >= date_from,
                AdvertisingMetrics.date <= date_to,
            )
            .group_by(campaign_accounts.c.account_id, ads_bucket)
            .order_by(ads_bucket, campaign_accounts.c.account_id)
        )

        sales_rows = (await self.db.execute(sales_query)).all()
        ads_rows = (await self.db.execute(ads_query)).all()

        totals_by_bucket: Dict[date, Dict[str, float]] = {}
        for row in sales_rows:
            slot = totals_by_bucket.setdefault(self._normalize_bucket_date(row.bucket_date), {})
            slot["total_sales"] = slot.get("total_sales", 0.0) + self._as_float(row.total_sales)

        for row in ads_rows:
            slot = totals_by_bucket.setdefault(self._normalize_bucket_date(row.bucket_date), {})
            slot["ad_sales"] = (None if row.ad_sales is None or slot.get("ad_sales", 0) is None
                                else slot.get("ad_sales", 0.0) + self._as_float(row.ad_sales))
            slot["ad_spend"] = slot.get("ad_spend", 0.0) + self._as_float(row.ad_spend)

        return totals_by_bucket

    async def _asin_series_totals(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        group_by: str,
        asin: str,
        currency: str | None = None,
    ) -> Dict[date, Dict[str, float]]:
        """Per-bucket sales and ad sales for a single ASIN.

        Per-ASIN rows are daily for both account types, so a bucket is a plain
        sum. Ad sales come from the imported SP and SD advertised-product reports."""
        totals: Dict[date, Dict[str, float]] = {}

        def _slot(bucket_date: date) -> Dict[str, float]:
            return totals.setdefault(bucket_date, {})

        sales_bucket = self._bucket_expression(SalesData.date, group_by).label("bucket_date")
        sales_rows = (
            await self.db.execute(
                select(
                    sales_bucket,
                    func.sum(display_revenue_expr()).label("total_sales"),
                )
                .where(
                    SalesData.account_id.in_(account_ids),
                    has_display_sale(),
                    *([SalesData.currency == currency] if currency else []),
                    SalesData.asin == asin,
                    SalesData.date >= date_from,
                    SalesData.date <= date_to,
                )
                .group_by(sales_bucket)
            )
        ).all()
        for row in sales_rows:
            bucket_date = self._normalize_bucket_date(row.bucket_date)
            slot = _slot(bucket_date)
            slot["total_sales"] = slot.get("total_sales", 0.0) + self._as_float(row.total_sales)

        ads_bucket = self._bucket_expression(AdvertisingMetricsByAsin.date, group_by).label(
            "bucket_date"
        )
        ads_rows = (
            await self.db.execute(
                select(
                    ads_bucket,
                    complete_sum(console_sales(AdvertisingMetricsByAsin)).label("ad_sales"),
                    func.sum(AdvertisingMetricsByAsin.cost).label("ad_spend"),
                )
                .where(
                    AdvertisingMetricsByAsin.account_id.in_(account_ids),
                    AdvertisingMetricsByAsin.asin == asin,
                    AdvertisingMetricsByAsin.date >= date_from,
                    AdvertisingMetricsByAsin.date <= date_to,
                )
                .group_by(ads_bucket)
            )
        ).all()
        for row in ads_rows:
            bucket_date = self._normalize_bucket_date(row.bucket_date)
            slot = _slot(bucket_date)
            slot["ad_sales"] = None if row.ad_sales is None else self._as_float(row.ad_sales)
            slot["ad_spend"] = slot.get("ad_spend", 0.0) + self._as_float(row.ad_spend)

        return totals

    async def _fetch_asin_breakdown(
        self,
        account_ids: List[UUID],
        date_from: date,
        date_to: date,
        currency: str | None = None,
    ) -> List[Dict[str, Any]]:
        """Return the top-25 sales breakdown by ASIN for the current period.

        Shares are computed against the breakdown's own total so they always stay
        coherent (no ASIN above 100%)."""
        if not account_ids:
            return []

        contributions = {
            row.asin: self._as_float(row.total_sales)
            for row in await self._sum_asin_sales(account_ids, date_from, date_to, currency)
        }
        if not contributions:
            return []

        titles = await self._asin_titles(account_ids, list(contributions.keys()))
        breakdown_total = sum(contributions.values())

        ranked = sorted(contributions.items(), key=lambda kv: (-kv[1], kv[0]))[:25]
        return [
            {
                "asin": asin,
                "title": titles.get(asin),
                "total_sales": self._round_money(value),
                "sales_share_pct": self._round_percent(self._share(value, breakdown_total)),
            }
            for asin, value in ranked
        ]

    async def _sum_asin_sales(self, account_ids, date_from: date, date_to: date, currency=None):
        """Sum per-ASIN sales for the given accounts and date range."""
        query = (
            select(
                SalesData.asin.label("asin"),
                func.sum(display_revenue_expr()).label("total_sales"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                has_display_sale(),
                *([SalesData.currency == currency] if currency else []),
                SalesData.asin != DAILY_TOTAL_ASIN,
                SalesData.date >= date_from,
                SalesData.date <= date_to,
            )
            .group_by(SalesData.asin)
        )
        return (await self.db.execute(query)).all()

    async def _asin_titles(self, account_ids, asins) -> Dict[str, Optional[str]]:
        """Resolve product titles for a set of ASINs in scope."""
        if not asins:
            return {}
        rows = (
            await self.db.execute(
                select(Product.asin, func.max(Product.title).label("title"))
                .where(
                    Product.account_id.in_(account_ids),
                    Product.asin.in_(asins),
                )
                .group_by(Product.asin)
            )
        ).all()
        return {row.asin: row.title for row in rows}

    def _bucket_expression(self, column, group_by: str):
        """Return a normalized SQL expression for the requested time bucket."""
        if group_by == "day":
            return column
        return cast(func.date_trunc(group_by, column), Date)

    def _iter_bucket_dates(self, date_from: date, date_to: date, group_by: str):
        """Yield bucket start dates for the selected period."""
        current = self._bucket_floor(date_from, group_by)
        end = self._bucket_floor(date_to, group_by)
        while current <= end:
            yield current
            current = self._next_bucket_date(current, group_by)

    def _bucket_floor(self, value: date, group_by: str) -> date:
        """Floor a date to the start of its bucket."""
        if group_by == "day":
            return value
        if group_by == "week":
            return value - timedelta(days=value.weekday())
        if group_by == "month":
            return value.replace(day=1)
        raise ValueError(f"Unsupported group_by: {group_by}")

    def _next_bucket_date(self, value: date, group_by: str) -> date:
        """Advance to the next bucket date."""
        if group_by == "day":
            return value + timedelta(days=1)
        if group_by == "week":
            return value + timedelta(days=7)
        if group_by == "month":
            return (value.replace(day=28) + timedelta(days=4)).replace(day=1)
        raise ValueError(f"Unsupported group_by: {group_by}")

    def _previous_period(self, date_from: date, date_to: date) -> tuple[date, date]:
        """Return the preceding inclusive period."""
        period_days = (date_to - date_from).days + 1
        previous_end = date_from - timedelta(days=1)
        previous_start = previous_end - timedelta(days=period_days - 1)
        return previous_start, previous_end

    def _covered_sales(self, rows: list[dict], retail: str, ads: str) -> tuple[list[dict], dict]:
        """Expose observed amounts; calculate the residual only for a fully covered period."""
        sources = {"total_sales": retail, "ad_sales": ads, "ad_spend": ads}
        can_split = retail == ads == "full"

        def with_split(amounts: dict) -> dict:
            sales, paid = amounts["total_sales"], amounts["ad_sales"]
            comparable = can_split and sales is not None and paid is not None and 0 <= paid <= sales
            organic = self._round_money(sales - paid) if comparable else None
            has_denominator = comparable and sales > 0
            spend = amounts["ad_spend"]
            return {
                "tacos": round(100 * spend / sales, 2) if can_split and sales and sales > 0 and spend is not None else None,
                "acos": round(100 * spend / paid, 2) if ads == "full" and paid and paid > 0 and spend is not None else None,
                "roas": round(paid / spend, 2) if ads == "full" and spend and spend > 0 and paid is not None else None,
                **amounts, "organic_sales": organic,
                "ad_share_pct": self._round_percent(self._share(paid, sales)) if has_denominator else None,
                "organic_share_pct": self._round_percent(self._share(organic, sales)) if has_denominator else None,
            }

        series = []
        totals = {key: None for key in sources}
        for row in rows:
            amounts = {}
            for key, source in sources.items():
                # An absent ASIN is a measured zero only in a complete source report.
                value = row.get(key, 0.0 if source == "full" else None)
                if source == "none":
                    value = None
                amounts[key] = None if value is None else self._round_money(value)
                if value is not None:
                    totals[key] = (totals[key] or 0.0) + value
            series.append({"date": row["date"], **with_split(amounts)})
        if any("ad_sales" in row and row["ad_sales"] is None for row in rows):
            totals["ad_sales"] = None
        return series, with_split({key: self._round_money(value) if value is not None else None
                                   for key, value in totals.items()})

    def _build_metric_value(self, current: float, previous: float) -> Dict[str, Any]:
        """Build a dashboard-style metric payload."""
        change_percent, trend = self._change_and_trend(current, previous)
        return {
            "value": current,
            "previous_value": previous,
            "change_percent": change_percent,
            "trend": trend,
        }

    def _change_and_trend(self, current: float, previous: float) -> tuple[float, str]:
        """Calculate percent change and trend direction."""
        if previous > 0:
            change = ((current - previous) / previous) * 100
        elif current > 0:
            change = 100.0
        else:
            change = 0.0

        change = round(change, 2)
        trend = "up" if change > 5 else ("down" if change < -5 else "stable")
        return change, trend

    def _share(self, numerator: float, denominator: float) -> float:
        """Return the share percentage for two values."""
        if denominator <= 0:
            return 0.0
        return (numerator / denominator) * 100

    def _normalize_bucket_date(self, value: Any) -> date:
        """Normalize SQL bucket results to date values."""
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            return date.fromisoformat(value[:10])
        raise TypeError(f"Unsupported bucket value: {value!r}")

    def _validate_group_by(self, group_by: str) -> None:
        """Validate time grouping values."""
        if group_by not in {"day", "week", "month"}:
            raise ValueError(f"Unsupported group_by: {group_by}")

    def _round_money(self, value: float) -> float:
        """Round a monetary value for API responses."""
        return round(value, 2)

    def _round_percent(self, value: float) -> float:
        """Round percentage values for API responses."""
        return round(value, 2)

    def _as_float(self, value: Any) -> float:
        """Convert query values to floats safely."""
        return float(value or 0)

    def _normalize_optional_asin(self, asin: Optional[str]) -> Optional[str]:
        """Normalize optional ASIN filters for consistent lookups."""
        if asin is None:
            return None
        normalized = asin.strip().upper()
        return normalized or None
