"""Brand Pulse — a rolling brand-intelligence snapshot.

Assembles existing analytics primitives into one payload: a sales overview
(current period vs the immediately preceding one), top ASINs, declining ASINs,
and an advertising block with ACOS/TACOS that degrades gracefully when no ad
data covers the window. Recommendations are attached by the recommendation
layer; this service leaves the list empty.

All numbers are computed deterministically from synced Amazon data — nothing
here is inferred or AI-generated.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics
from app.models.amazon_account import AccountType, AmazonAccount
from app.services.ads_attribution import complete_sum, console_sales
from app.services.analytics_service import AnalyticsService
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.strategic_recommendations_service import build_pulse_recommendations

# Mirror AnalyticsService's trend thresholds so Pulse and the dashboards agree.
DECLINE_THRESHOLD_PCT = -5.0
DECLINE_FAST_THRESHOLD_PCT = -20.0


class BrandPulseService:
    """Compose analytics primitives into a Brand Pulse payload."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.analytics = AnalyticsService(db)

    async def build_pulse(
        self,
        account_ids: List[UUID],
        *,
        end_date: date,
        window_days: int = 30,
        currency: str | None = None,
        top_limit: int = 10,
        language: str = "en",
    ) -> Dict[str, Any]:
        start_date = end_date - timedelta(days=window_days - 1)
        prev_end = start_date - timedelta(days=1)
        prev_start = prev_end - timedelta(days=window_days - 1)

        overview = await self.analytics.compute_dashboard_kpis(
            account_ids, start_date, end_date
        )

        retail_days, previous_days = await self.analytics.retail_period_day_counts(
            account_ids, start_date, end_date, prev_start, by_asin=False,
        )
        expected = len(set(account_ids)) * window_days
        retail_complete = retail_days == expected > 0
        previous_complete = previous_days == expected > 0
        comparable = retail_complete and previous_complete
        # A missing or zero denominator has no percent change.
        overview["changes"] = {
            key: change for key, change in overview["changes"].items()
            if comparable and (overview["previous"].get(key) or 0) > 0
        }
        product_days = await self.analytics.retail_period_day_counts(
            account_ids, start_date, end_date, prev_start, by_asin=True,
        )
        products_comparable = product_days == (expected, expected) and expected > 0

        current_map = await self.analytics.asin_sales_breakdown(
            account_ids, start_date, end_date
        )
        previous_map = await self.analytics.asin_sales_breakdown(
            account_ids, prev_start, prev_end
        )
        titles = await self._titles(account_ids, current_map, previous_map)

        ads = await self._ads_block(
            account_ids,
            start_date,
            end_date,
            total_revenue=float(overview["current"]["revenue"]),
            retail_complete=retail_complete,
        )
        payload = {
            "currency": currency,
            "period": {
                "start": start_date,
                "end": end_date,
                "previous_start": prev_start,
                "previous_end": prev_end,
                "window_days": window_days,
                "cadence": "daily" if retail_days else "unknown",
                "awaiting_data": not retail_days,
                "retail_complete": retail_complete,
                "previous_retail_complete": previous_complete,
                "products_comparable": products_comparable,
            },
            "overview": overview,
            "top_asins": self._top_asins(current_map, previous_map, titles, top_limit, comparable=products_comparable),
            "declining_asins": self._declining_asins(
                current_map, previous_map, titles, top_limit
            ) if products_comparable else [],
            "ads": ads,
            "recommendations": [],
        }
        payload["recommendations"] = build_pulse_recommendations(payload, language=language)
        return payload

    async def _titles(
        self, account_ids: List[UUID], current_map: Dict[str, float], previous_map: Dict[str, float]
    ) -> Dict[str, Optional[str]]:
        asins = sorted(set(current_map) | set(previous_map))
        if not asins:
            return {}
        return await self.analytics._asin_titles(account_ids, asins)

    def _top_asins(
        self,
        current_map: Dict[str, float],
        previous_map: Dict[str, float],
        titles: Dict[str, Optional[str]],
        limit: int,
        *,
        comparable: bool = True,
    ) -> List[Dict[str, Any]]:
        ranked = sorted(
            ((asin, sales) for asin, sales in current_map.items() if asin != DAILY_TOTAL_ASIN),
            key=lambda kv: (-kv[1], kv[0]),
        )[:limit]
        return [
            {
                "asin": asin,
                "title": titles.get(asin),
                "revenue": round(sales, 2),
                "previous_revenue": round(previous_map.get(asin, 0.0), 2),
                "change_percent": self._change_percent(sales, previous_map.get(asin, 0.0)) if comparable else None,
            }
            for asin, sales in ranked
        ]

    def _declining_asins(
        self,
        current_map: Dict[str, float],
        previous_map: Dict[str, float],
        titles: Dict[str, Optional[str]],
        limit: int,
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for asin, previous in previous_map.items():
            if asin == DAILY_TOTAL_ASIN:
                continue
            if previous <= 0:
                continue
            current = current_map.get(asin, 0.0)
            change = (current - previous) / previous * 100
            if change > DECLINE_THRESHOLD_PCT:
                continue
            rows.append(
                {
                    "asin": asin,
                    "title": titles.get(asin),
                    "revenue": round(current, 2),
                    "previous_revenue": round(previous, 2),
                    "change_percent": round(change, 1),
                    "trend_class": (
                        "declining_fast"
                        if change < DECLINE_FAST_THRESHOLD_PCT
                        else "declining"
                    ),
                }
            )
        rows.sort(key=lambda row: row["change_percent"])
        return rows[:limit]

    async def _ads_block(
        self,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
        *,
        total_revenue: float,
        retail_complete: bool,
    ) -> Dict[str, Any]:
        coverage, _ = await self.analytics._ads_period_coverage(
            account_ids, start_date, end_date, start_date, by_asin=False,
        )
        if coverage == "none":
            return {"is_available": False, "coverage": coverage, "unavailable_reason": "no_reports"}
        formats = (await self.db.execute(
            select(AmazonAccount.account_type, AdvertisingCampaign.campaign_type,
                   func.sum(AdvertisingMetrics.cost).label("spend"),
                   complete_sum(console_sales(AdvertisingMetrics)).label("sales"))
            .select_from(AdvertisingMetrics)
            .join(AdvertisingCampaign, AdvertisingMetrics.campaign_id == AdvertisingCampaign.id)
            .join(AmazonAccount, AdvertisingCampaign.account_id == AmazonAccount.id)
            .where(AmazonAccount.id.in_(account_ids), AdvertisingMetrics.date.between(start_date, end_date))
            .group_by(AmazonAccount.account_type, AdvertisingCampaign.campaign_type)
        )).all()
        windows = {
            ("14d" if row.account_type == AccountType.VENDOR else "7d")
            if (row.campaign_type or "").lower().replace("_", "") in {"sp", "sponsoredproducts"} else "native"
            for row in formats
        }
        # A partial receipt set without rows cannot establish zero spend.
        if not formats and coverage != "full":
            return {"is_available": False, "coverage": coverage, "unavailable_reason": "incomplete_reports"}
        spend = float(sum(row.spend for row in formats))
        sales = float(sum(row.sales for row in formats)) if all(row.sales is not None for row in formats) else None
        complete = coverage == "full"
        return {
            "is_available": True,
            "coverage": coverage,
            "spend": round(spend, 2),
            "ad_sales": round(sales, 2) if sales is not None else None,
            "acos": round(spend / sales * 100, 1) if complete and sales and sales > 0 else None,
            "tacos": round(spend / total_revenue * 100, 1)
            if complete and retail_complete and total_revenue > 0 else None,
            "roas": round(sales / spend, 2) if complete and spend > 0 and sales is not None else None,
            "attribution_window": "mixed" if len(windows) > 1 else next(iter(windows), None),
        }

    @staticmethod
    def _change_percent(current: float, previous: float) -> float | None:
        if previous > 0:
            return round((current - previous) / previous * 100, 1)
        return None
