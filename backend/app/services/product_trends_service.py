"""Product trend scoring and insights service."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.alert import Alert, AlertRule
from app.models.advertising import AdvertisingMetricsByAsin
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.inventory import InventoryData
from app.models.product import BSRHistory, Product
from app.models.sales_data import SalesData
from app.services.ads_attribution import complete_sum, console_sales
from app.services.inventory_metrics import available_inventory_expr
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.product_scope import has_product_scope, product_scope_conditions
from app.services.sales_metrics import display_revenue_expr, display_units_expr, has_display_sale


MIN_COMBINED_UNITS = 5
TREND_WINDOW_DAYS = 7
ALERT_COOLDOWN_HOURS = 12
DEFAULT_RANKING_LIMIT = 25
TREND_ALERT_TYPE = "product_trend"
TREND_ALERT_RULE_NAME = "Avvisi automatici trend prodotto"
LEGACY_TREND_ALERT_RULE_NAMES = {"Automatic product trend alerts"}
TREND_ALERT_EVENT_KIND = "product_trend_declining_fast"
TREND_ALERT_CLASSES = {"declining_fast"}


def _clamp(value: float, *, minimum: float = -100.0, maximum: float = 100.0) -> float:
    return max(minimum, min(maximum, value))


def _percent_change(current: float, previous: float) -> float:
    # Net-of-returns revenue can go negative; a zero/negative baseline makes
    # the ratio meaningless (a "-1275%" drop reached the UI), so degrade to
    # direction-only there and floor real drops at -100%.
    if previous <= 0:
        if current > 0:
            return 100.0
        return -100.0 if current < previous else 0.0
    return max(((current - previous) / previous) * 100.0, -100.0)


def _bsr_change_percent(current_bsr: Optional[int], previous_bsr: Optional[int]) -> Optional[float]:
    if current_bsr is None or previous_bsr is None or previous_bsr <= 0:
        return None
    return ((previous_bsr - current_bsr) / previous_bsr) * 100.0


def _score_components(
    sales_change_percent: float,
    units_change_percent: float,
    bsr_change_percent: Optional[float],
    review_velocity_change_percent: Optional[float] = None,
) -> float:
    weighted_components = [
        (_clamp(sales_change_percent), 0.60),
        (_clamp(units_change_percent), 0.25),
    ]
    if bsr_change_percent is not None:
        weighted_components.append((_clamp(bsr_change_percent), 0.15))
    if review_velocity_change_percent is not None:
        weighted_components.append((_clamp(review_velocity_change_percent), 0.05))

    total_weight = sum(weight for _, weight in weighted_components)
    if total_weight <= 0:
        return 0.0

    return round(
        sum(component * weight for component, weight in weighted_components) / total_weight,
        2,
    )


def _trend_class_from_delta(sales_delta_percent: float) -> str:
    if sales_delta_percent > 20:
        return "rising_fast"
    if sales_delta_percent > 5:
        return "rising"
    if sales_delta_percent < -20:
        return "declining_fast"
    if sales_delta_percent < -5:
        return "declining"
    return "stable"


def _direction_from_trend_class(trend_class: str) -> str:
    if trend_class.startswith("rising"):
        return "up"
    if trend_class.startswith("declining"):
        return "down"
    return "stable"


def _direction_from_score(score: float) -> str:
    if score > 5:
        return "up"
    if score < -5:
        return "down"
    return "stable"


def _strength_from_score(score: float) -> str:
    magnitude = abs(score)
    if magnitude >= 40:
        return "strong"
    if magnitude >= 12:
        return "moderate"
    return "weak"


def _strength_from_trend_class(trend_class: str, score: float) -> str:
    if trend_class in {"rising_fast", "declining_fast"}:
        return "strong"
    if trend_class in {"rising", "declining"}:
        return "moderate" if abs(score) >= 12 else "weak"
    return "weak"


def _data_quality(
    *,
    current_units: int,
    previous_units: int,
    current_revenue: float,
    previous_revenue: float,
    current_bsr: Optional[int],
    previous_bsr: Optional[int],
) -> str:
    has_current = current_units > 0 or current_revenue > 0
    has_previous = previous_units > 0 or previous_revenue > 0
    has_bsr = current_bsr is not None and previous_bsr is not None

    if has_current and has_previous and has_bsr:
        return "high"
    if has_current and has_previous:
        return "medium"
    return "low"


def _reason_tags(
    *,
    sales_change_percent: float,
    units_change_percent: float,
    bsr_change_percent: Optional[float],
    quality: str,
) -> List[str]:
    tags: List[str] = []
    if sales_change_percent >= 10:
        tags.append("revenue_growth")
    elif sales_change_percent <= -10:
        tags.append("revenue_decline")

    if units_change_percent >= 10:
        tags.append("units_growth")
    elif units_change_percent <= -10:
        tags.append("units_decline")

    if bsr_change_percent is None:
        tags.append("bsr_missing")
    elif bsr_change_percent >= 8:
        tags.append("bsr_improved")
    elif bsr_change_percent <= -8:
        tags.append("bsr_declined")

    if quality == "low":
        tags.append("limited_history")

    return tags


def _empty_response(language: str, window_days: int = 0) -> Dict[str, Any]:
    if language == "it":
        summary = "Dati insufficienti per identificare trend affidabili nel periodo selezionato."
    else:
        summary = "There is not enough product history to identify reliable trends for the selected period."

    return {
        "comparison_window_days": window_days,
        "summary": {
            "eligible_products": 0,
            "incomplete_products": 0,
            "mixed_currency_products": 0,
            "rising_count": 0,
            "declining_count": 0,
            "stable_count": 0,
            "average_trend_score": 0.0,
            "trend_class_counts": {
                "rising_fast": 0,
                "rising": 0,
                "stable": 0,
                "declining": 0,
                "declining_fast": 0,
            },
            "strongest_riser": None,
            "strongest_decliner": None,
        },
        "rising_products": [],
        "declining_products": [],
        "products": [],
        "insights": {
            "summary": summary,
            "key_trends": [],
            "risks": [],
            "opportunities": [],
            "recommendations": [],
        },
        "generated_with_ai": False,
        "ai_available": False,
    }


def _display_name(product: Dict[str, Any]) -> str:
    return product.get("title") or product.get("asin") or "Unknown product"


def _build_recommendation(
    *,
    priority: str,
    action: str,
    rationale: str,
    expected_impact: str,
) -> Dict[str, str]:
    return {
        "priority": priority,
        "action": action,
        "rationale": rationale,
        "expected_impact": expected_impact,
    }


def build_rule_based_insights(
    summary: Dict[str, Any],
    rising_products: List[Dict[str, Any]],
    declining_products: List[Dict[str, Any]],
    *,
    language: str = "en",
) -> Dict[str, Any]:
    if summary.get("eligible_products", 0) == 0:
        if language == "it":
            return {
                "summary": "Dati insufficienti per generare insight affidabili sui trend prodotto nel periodo selezionato.",
                "key_trends": [],
                "risks": [],
                "opportunities": [],
                "recommendations": [],
            }
        return {
            "summary": "There is not enough product history to generate reliable product-trend insights for the selected period.",
            "key_trends": [],
            "risks": [],
            "opportunities": [],
            "recommendations": [],
        }

    strongest_riser = summary.get("strongest_riser")
    strongest_decliner = summary.get("strongest_decliner")
    trend_class_counts = summary.get("trend_class_counts") or {}
    declining_fast_count = int(trend_class_counts.get("declining_fast", 0))

    opportunities: List[str] = []
    risks: List[str] = []
    key_trends: List[str] = []
    recommendations: List[Dict[str, str]] = []

    if language == "it":
        rising_count = summary["rising_count"]
        declining_count = summary["declining_count"]
        summary_text = (
            f"{rising_count} {'prodotto è' if rising_count == 1 else 'prodotti sono'} in crescita e "
            f"{declining_count} {'mostra' if declining_count == 1 else 'mostrano'} "
            f"un trend in calo nel periodo selezionato."
        )
        if declining_fast_count:
            summary_text += f" {declining_fast_count} richiedono attenzione immediata."
        if strongest_riser:
            key_trends.append(
                f"{_display_name(strongest_riser)} è il prodotto con il momentum più forte "
                f"({strongest_riser['trend_score']:.1f})."
            )
            opportunities.append(
                f"Rafforzare la disponibilità e il supporto marketing di {_display_name(strongest_riser)}."
            )
            recommendations.append(
                _build_recommendation(
                    priority="high",
                    action=f"Proteggi stock e visibilità di {_display_name(strongest_riser)}.",
                    rationale="È il prodotto con il trend score più alto del portafoglio.",
                    expected_impact="Aiuta a convertire il momentum attuale in crescita sostenibile.",
                )
            )
        if strongest_decliner:
            key_trends.append(
                f"{_display_name(strongest_decliner)} è il prodotto più debole del periodo "
                f"({strongest_decliner['trend_score']:.1f})."
            )
            risks.append(
                f"Analizzare rapidamente {_display_name(strongest_decliner)} per evitare ulteriore erosione."
            )
            recommendations.append(
                _build_recommendation(
                    priority="high",
                    action=f"Rivedi prezzo, stock e supporto ads di {_display_name(strongest_decliner)}.",
                    rationale="Mostra il peggior trend score e richiede una diagnosi prioritaria.",
                    expected_impact="Riduce il rischio di perdita di vendite e ranking.",
                )
            )
        if declining_fast_count:
            risks.append(
                f"{declining_fast_count} prodotti sono in declino rapido e meritano un controllo immediato."
            )
        elif declining_products:
            risks.append(
                f"{len(declining_products)} prodotti stanno rallentando: serve una revisione focalizzata delle cause."
            )
        if rising_products:
            opportunities.append(
                f"{len(rising_products)} prodotti stanno guadagnando trazione e possono ricevere supporto selettivo."
            )
        recommendations.append(
            _build_recommendation(
                priority="medium",
                action="Confronta i segnali dei prodotti in crescita e in calo per individuare pattern ricorrenti.",
                rationale="Il ranking mostra se il segnale arriva da ricavi, unità, BSR o pressione di stock.",
                expected_impact="Permette decisioni più rapide su pricing, inventory e campagne.",
            )
        )
    else:
        summary_text = (
            f"{summary['rising_count']} products are trending up while "
            f"{summary['declining_count']} are losing momentum in the selected period."
        )
        if declining_fast_count:
            summary_text += f" {declining_fast_count} need immediate attention."
        if strongest_riser:
            key_trends.append(
                f"{_display_name(strongest_riser)} is the strongest momentum product "
                f"({strongest_riser['trend_score']:.1f})."
            )
            opportunities.append(
                f"Protect inventory and commercial support behind {_display_name(strongest_riser)}."
            )
            recommendations.append(
                _build_recommendation(
                    priority="high",
                    action=f"Protect stock coverage and visibility for {_display_name(strongest_riser)}.",
                    rationale="It has the highest trend score in the portfolio.",
                    expected_impact="Helps convert current momentum into sustained growth.",
                )
            )
        if strongest_decliner:
            key_trends.append(
                f"{_display_name(strongest_decliner)} is the weakest product this period "
                f"({strongest_decliner['trend_score']:.1f})."
            )
            risks.append(
                f"Review {_display_name(strongest_decliner)} quickly to prevent further erosion."
            )
            recommendations.append(
                _build_recommendation(
                    priority="high",
                    action=f"Review pricing, stock position, and ad support for {_display_name(strongest_decliner)}.",
                    rationale="It has the lowest trend score and needs immediate diagnosis.",
                    expected_impact="Reduces the risk of further sales and ranking deterioration.",
                )
            )
        if declining_fast_count:
            risks.append(
                f"{declining_fast_count} products are in rapid decline and should be triaged immediately."
            )
        elif declining_products:
            risks.append(
                f"{len(declining_products)} products are slowing down and need a focused root-cause review."
            )
        if rising_products:
            opportunities.append(
                f"{len(rising_products)} products are gaining traction and can support selective reinvestment."
            )
        recommendations.append(
            _build_recommendation(
                priority="medium",
                action="Compare supporting signals across rising and declining products to identify repeated patterns.",
                rationale="The ranking shows whether momentum is driven by revenue, units, BSR, or inventory pressure.",
                expected_impact="Supports faster decisions on pricing, inventory, and campaigns.",
            )
        )

    return {
        "summary": summary_text,
        "key_trends": key_trends[:3],
        "risks": risks[:3],
        "opportunities": opportunities[:3],
        "recommendations": recommendations[:4],
    }


def _category_breakdown(products: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    counter = Counter(product.get("category") or "Uncategorized" for product in products)
    return [
        {"category": category, "count": count}
        for category, count in counter.most_common(3)
    ]


def _inventory_days_of_cover(current_inventory: Optional[int], current_units: int, observed_days: int) -> Optional[float]:
    if current_inventory is None or current_units <= 0 or observed_days <= 0:
        return None
    daily_units = current_units / observed_days
    if daily_units <= 0:
        return None
    return round(current_inventory / daily_units, 1)


def _format_percent_signal(label: str, change_percent: float, days: int) -> str:
    sign = "+" if change_percent > 0 else ""
    return f"{label} {sign}{change_percent:.0f}% vs previous {days} days"


def _format_percent_signal_it(label: str, change_percent: float, days: int) -> str:
    sign = "+" if change_percent > 0 else ""
    return f"{label} {sign}{change_percent:.0f}% vs i {days} giorni precedenti"


def _declining_fast_message(product: Dict[str, Any], language: str, window_days: int) -> str:
    delta = product["sales_delta_percent"]
    if language == "it":
        return (
            f"{_display_name(product)} è in forte calo "
            f"({delta:+.0f}% vendite rispetto ai {window_days} giorni precedenti)"
        )
    return (
        f"{_display_name(product)} is declining fast "
        f"({delta:+.0f}% sales vs previous {window_days} days)"
    )


def _build_dedup_key(event_kind: str, account_id: Optional[UUID], asin: Optional[str]) -> str:
    return f"{event_kind}:{account_id or '-'}:{asin or '-'}"


def _split_period(start_date: date, end_date: date) -> tuple[date, date, date, date]:
    """Split the selected range into two contiguous halves for comparison.

    Keep the end date and omit the oldest unpaired day in an odd-length range.
    """
    total_days = (end_date - start_date).days + 1
    if total_days < 2:
        raise ValueError("A trend requires at least two days")
    half = total_days // 2
    previous_start = end_date - timedelta(days=2 * half - 1)
    previous_end = end_date - timedelta(days=half)
    current_start = previous_end + timedelta(days=1)
    current_end = end_date
    return previous_start, previous_end, current_start, current_end


@dataclass(slots=True)
class _MatchedSales:
    currency: str
    owners: set[UUID]
    # Bit i indicates that both day i of the first window and its counterpart
    # in the second window are confirmed. Keep one integer per ASIN, not two
    # sets of date objects for every product in a multi-year selection.
    days: int
    previous_revenue: float
    current_revenue: float
    previous_units: int
    current_units: int


class ProductTrendsService:
    """Compute product trends and deterministic insights."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_product_trends(
        self,
        *,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
        language: str = "en",
        organization_id: Optional[UUID] = None,
        asin: Optional[str] = None,
        trend_class: Optional[str] = None,
        limit: Optional[int] = DEFAULT_RANKING_LIMIT,
        brand: Optional[str] = None,
        category: Optional[str] = None,
        include_charts: bool = True,
    ) -> Dict[str, Any]:
        # The API and AI insight paths are strictly read-only. Only the scheduled
        # evaluator below can change alert state.
        if not account_ids or start_date >= end_date:
            return _empty_response(language)

        previous_start, previous_end, current_start, current_end = _split_period(
            start_date, end_date
        )
        comparison_window_days = (current_end - current_start).days + 1

        sales_scope = dict(
            account_ids=account_ids,
            start_date=previous_start,
            end_date=current_end,
            brand=brand,
            category=category,
        )
        reports = await self._confirmed_report_days(account_ids, previous_start, current_end)
        incomplete_products = mixed_currency_products = 0
        any_matched_days = False
        pairs: dict[str, _MatchedSales] = {}
        async for product_asin, series in self._sales_by_product(
            **sales_scope, asins=[asin.strip().upper()] if asin else None
        ):
            owners = {owner for row in series for owner in row.account_ids}
            currencies = {currency for row in series for currency in row.currencies}
            if len(currencies) != 1 or not all(currencies):
                mixed_currency_products += 1
                continue
            currency = next(iter(currencies))
            # An absent product is a zero only on a confirmed product-report day.
            # Unsupported dates are dropped on BOTH sides of the comparison.
            valid_days = (1 << (2 * comparison_window_days)) - 1
            for owner in owners:
                valid_days &= reports.get((owner, currency), 0)
            for row in series:
                if row.revenue is None or row.units is None:
                    valid_days &= ~(1 << (row.date - previous_start).days)
            days = valid_days & (valid_days >> comparison_window_days)
            if days.bit_count() < comparison_window_days:
                incomplete_products += 1
            if not days:
                continue
            any_matched_days = True
            previous_revenue = current_revenue = 0.0
            previous_units = current_units = 0
            for row in series:
                offset = (row.date - previous_start).days
                if not days & (1 << (offset % comparison_window_days)):
                    continue
                if row.date < current_start:
                    previous_revenue += float(row.revenue)
                    previous_units += row.units
                else:
                    current_revenue += float(row.revenue)
                    current_units += row.units
            if current_units + previous_units >= MIN_COMBINED_UNITS:
                pairs[product_asin] = _MatchedSales(
                    currency, owners, days, previous_revenue, current_revenue, previous_units, current_units
                )

        if not any_matched_days:
            result = _empty_response(language, comparison_window_days)
            result["summary"].update(incomplete_products=incomplete_products, mixed_currency_products=mixed_currency_products)
            return result

        asins = sorted(pairs)
        metadata = await self._product_metadata(account_ids, asins)
        bsr_snapshots = await self._bsr_snapshots(
            account_ids=account_ids,
            asins=asins,
            previous_start=previous_start,
            previous_end=previous_end,
            current_start=current_start,
            current_end=current_end,
        )
        all_products: List[Dict[str, Any]] = []
        for product_asin in asins:
            pair = pairs[product_asin]
            current_revenue, previous_revenue = pair.current_revenue, pair.previous_revenue
            current_units, previous_units = pair.current_units, pair.previous_units

            product_meta = metadata.get(product_asin, {})
            bsr_snapshot = bsr_snapshots.get(product_asin, {})
            current_bsr = bsr_snapshot.get("current_bsr") or product_meta.get("current_bsr")
            previous_bsr = bsr_snapshot.get("previous_bsr")
            bsr_change_percent = _bsr_change_percent(current_bsr, previous_bsr)
            if bsr_change_percent is not None:
                bsr_change_percent = round(bsr_change_percent, 2)

            bsr_position_change = None
            if current_bsr is not None and previous_bsr is not None:
                bsr_position_change = previous_bsr - current_bsr

            sales_delta_percent = round(_percent_change(current_revenue, previous_revenue), 2)
            units_change_percent = round(_percent_change(current_units, previous_units), 2)
            trend_score = _score_components(
                sales_change_percent=sales_delta_percent,
                units_change_percent=units_change_percent,
                bsr_change_percent=bsr_change_percent,
                review_velocity_change_percent=None,
            )
            product_trend_class = _trend_class_from_delta(sales_delta_percent)
            if trend_class and product_trend_class != trend_class:
                continue
            all_products.append({
                "asin": product_asin,
                "trend_class": product_trend_class,
                "trend_score": trend_score,
                "sales_delta_percent": sales_delta_percent,
                "units_change_percent": units_change_percent,
                "current_bsr": current_bsr,
                "previous_bsr": previous_bsr,
                "bsr_change_percent": bsr_change_percent,
                "bsr_position_change": bsr_position_change,
            })

        summary = self._build_summary(all_products)
        summary.update(incomplete_products=incomplete_products, mixed_currency_products=mixed_currency_products)

        def rank(item):
            return item["trend_score"], item["sales_delta_percent"]

        ranked = sorted(all_products, key=rank, reverse=True)
        products = ranked[:limit]
        rising_products = [item for item in ranked if item["trend_class"] in {"rising_fast", "rising"}][:limit]
        declining_products = [
            item for item in sorted(all_products, key=rank)
            if item["trend_class"] in {"declining", "declining_fast"}
        ][:limit]
        # Summary ties use score alone, so its winners may be outside every
        # page. Enrich each selected dictionary once, shared by all outputs.
        visible = {
            item["asin"]: item
            for item in (*products, *rising_products, *declining_products,
                         summary["strongest_riser"], summary["strongest_decliner"])
            if item is not None
        }
        inventory_snapshots = await self._inventory_snapshots(
            account_ids=account_ids, asins=list(visible), previous_start=previous_start,
            previous_end=previous_end, current_start=current_start, current_end=current_end,
        )
        ad_data = await self._ad_metrics_by_asin(
            account_ids=account_ids, asins=list(visible), start_date=current_start,
            end_date=current_end, pairs=pairs,
        )
        for product_asin, item in visible.items():
            pair = pairs[product_asin]
            current_revenue, previous_revenue = pair.current_revenue, pair.previous_revenue
            current_units, previous_units = pair.current_units, pair.previous_units
            observed_days = pair.days.bit_count()
            current_bsr, previous_bsr = item["current_bsr"], item["previous_bsr"]
            bsr_change_percent, bsr_position_change = item["bsr_change_percent"], item["bsr_position_change"]
            sales_delta_percent, units_change_percent = item["sales_delta_percent"], item["units_change_percent"]
            product_trend_class, trend_score = item["trend_class"], item["trend_score"]
            product_meta = metadata.get(product_asin, {})
            inventory_snapshot = inventory_snapshots.get(product_asin, {})
            direction = _direction_from_trend_class(product_trend_class)
            strength = _strength_from_trend_class(product_trend_class, trend_score)
            quality = _data_quality(
                current_units=current_units,
                previous_units=previous_units,
                current_revenue=current_revenue,
                previous_revenue=previous_revenue,
                current_bsr=current_bsr,
                previous_bsr=previous_bsr,
            )

            current_inventory = inventory_snapshot.get("current_inventory")
            previous_inventory = inventory_snapshot.get("previous_inventory")
            inventory_days_of_cover = _inventory_days_of_cover(current_inventory, current_units, observed_days)
            if observed_days < comparison_window_days:
                quality = "low"
            supporting_signals = self._supporting_signals(
                language=language,
                sales_delta_percent=sales_delta_percent,
                units_change_percent=units_change_percent,
                bsr_position_change=bsr_position_change,
                current_inventory=current_inventory,
                previous_inventory=previous_inventory,
                inventory_days_of_cover=inventory_days_of_cover,
                window_days=observed_days,
                partial=observed_days < comparison_window_days,
            )

            product_ad = ad_data.get(product_asin, {})
            ad_spend = product_ad.get("ad_spend", 0.0)
            ad_sales = product_ad.get("ad_sales", 0.0)
            ad_acos = round((ad_spend / ad_sales * 100), 1) if ad_sales and ad_sales > 0 else None
            ad_roas = round((ad_sales / ad_spend), 2) if ad_sales is not None and ad_spend > 0 else None

            item.update(
                {
                    "account_id": self._single_account_id(list(pair.owners)),
                    "currency": pair.currency,
                    "observed_window_days": observed_days,
                    "title": product_meta.get("title"),
                    "category": product_meta.get("category"),
                    "direction": direction,
                    "strength": strength,
                    "current_revenue": round(current_revenue, 2),
                    "previous_revenue": round(previous_revenue, 2),
                    "current_units": current_units,
                    "previous_units": previous_units,
                    "revenue_change_percent": sales_delta_percent,
                    "current_inventory": current_inventory,
                    "previous_inventory": previous_inventory,
                    "inventory_days_of_cover": inventory_days_of_cover,
                    "review_velocity_change_percent": None,
                    "ad_spend": round(ad_spend, 2),
                    "ad_sales": round(ad_sales, 2) if ad_sales is not None else None,
                    "acos": ad_acos,
                    "roas": ad_roas,
                    "supporting_signals": supporting_signals,
                    "data_quality": quality,
                    "reason_tags": _reason_tags(
                        sales_change_percent=sales_delta_percent,
                        units_change_percent=units_change_percent,
                        bsr_change_percent=bsr_change_percent,
                        quality=quality,
                    ),
                }
            )

        # The insights prompt uses scores, changes and category concentration.
        # Its input never needs the daily points rendered by the charts.
        if include_charts and visible:
            for item in visible.values():
                item["recent_sales"] = []
            calendar = [previous_start + timedelta(days=i) for i in range(2 * comparison_window_days)]
            async for product_asin, series in self._sales_by_product(
                **sales_scope, asins=list(visible), include_ownership=False
            ):
                days = pairs[product_asin].days
                points = {row.date: row for row in series}
                chart = visible[product_asin]["recent_sales"]
                for i, day in enumerate(calendar):
                    if not days & (1 << (i % comparison_window_days)):
                        continue
                    row = points.get(day)
                    if row is not None and (row.revenue is None or row.units is None):
                        # A concurrent import invalidated this match between
                        # reads. Do not turn an unknown value into a zero.
                        chart.clear()
                        break
                    chart.append({"date": day, "revenue": float(row.revenue) if row is not None else 0.0,
                                  "units": row.units if row is not None else 0})

        return {
            "summary": summary,
            "comparison_window_days": comparison_window_days,
            "rising_products": rising_products,
            "declining_products": declining_products,
            "products": products,
            "insights_context": {
                "summary": summary,
                "top_rising_products": rising_products[:5],
                "top_declining_products": declining_products[:5],
                "rising_categories": _category_breakdown(rising_products),
                "declining_categories": _category_breakdown(declining_products),
            },
        }

    async def _confirmed_report_days(self, account_ids, start_date, end_date):
        """Only published Seller child-ASIN reports or confirmed Vendor shipments prove a day."""
        from app.services.seller_product_reports import current_seller_day

        rows = await self.db.execute(
            select(SalesData.account_id, SalesData.date, SalesData.currency)
            .join(AmazonAccount, AmazonAccount.id == SalesData.account_id)
            .where(
                SalesData.account_id.in_(account_ids),
                SalesData.asin == DAILY_TOTAL_ASIN,
                SalesData.date.between(start_date, end_date),
                display_revenue_expr().is_not(None),
                display_units_expr().is_not(None),
                or_(AmazonAccount.account_type == AccountType.VENDOR, current_seller_day(SalesData)),
            )
        )
        reports = defaultdict(int)
        for row in rows.all():
            reports[row.account_id, row.currency] |= 1 << (row.date - start_date).days
        return reports

    def _sales_statement(
        self,
        *,
        account_ids: List[UUID],
        start_date: date,
        end_date: date,
        brand: Optional[str] = None,
        category: Optional[str] = None,
        asins: Optional[List[str]] = None,
        include_ownership: bool = True,
    ):
        statement = (
            select(
                SalesData.asin,
                SalesData.date,
                complete_sum(display_revenue_expr()).label("revenue"),
                complete_sum(display_units_expr()).label("units"),
            )
            .where(
                SalesData.account_id.in_(account_ids),
                SalesData.asin != DAILY_TOTAL_ASIN,
                has_display_sale(),
                SalesData.date >= start_date,
                SalesData.date <= end_date,
            )
            .group_by(SalesData.asin, SalesData.date)
            .order_by(SalesData.asin, SalesData.date.asc())
        )
        if include_ownership:
            statement = statement.add_columns(
                func.array_agg(SalesData.account_id).label("account_ids"),
                func.array_agg(SalesData.currency).label("currencies"),
            )
        if has_product_scope(brand, category):
            statement = statement.join(
                Product,
                and_(Product.account_id == SalesData.account_id, Product.asin == SalesData.asin),
            ).where(*product_scope_conditions(brand, category))
        if asins is not None:
            statement = statement.where(SalesData.asin.in_(asins))
        return statement

    async def _sales_by_product(self, **scope):
        """Consume the ordered query one ASIN at a time, even across cursor batches."""
        result = await self.db.stream(self._sales_statement(**scope).execution_options(yield_per=512))
        try:
            series = []
            async for row in result:
                if series and row.asin != series[0].asin:
                    yield series[0].asin, series
                    series = []
                series.append(row)
            if series:
                yield series[0].asin, series
        finally:
            await result.close()

    async def _sales_timeseries(self, **scope) -> Dict[str, Dict[date, Dict[str, Any]]]:
        result = await self.db.execute(self._sales_statement(**scope))

        series: Dict[str, Dict[date, Dict[str, Any]]] = defaultdict(dict)
        for row in result.all():
            series[row.asin][row.date] = {
                "revenue": float(row.revenue) if row.revenue is not None else None,
                "units": row.units,
                "account_ids": row.account_ids,
                "currencies": row.currencies,
            }
        return dict(series)

    async def _product_metadata(
        self,
        account_ids: List[UUID],
        asins: List[str],
    ) -> Dict[str, Dict[str, Any]]:
        if not asins:
            return {}

        result = await self.db.execute(
            select(
                Product.asin,
                Product.title,
                Product.category,
                Product.current_bsr,
            )
            .where(
                Product.account_id.in_(account_ids),
                Product.asin.in_(asins),
            )
            .order_by(Product.asin, Product.updated_at.desc())
        )

        metadata: Dict[str, Dict[str, Any]] = {}
        for row in result.all():
            current = metadata.setdefault(
                row.asin,
                {
                    "title": None,
                    "category": None,
                    "current_bsr": None,
                },
            )
            if current["title"] is None and row.title:
                current["title"] = row.title
            if current["category"] is None and row.category:
                current["category"] = row.category
            if current["current_bsr"] is None and row.current_bsr is not None:
                current["current_bsr"] = int(row.current_bsr)
        return metadata

    async def _bsr_snapshots(
        self,
        *,
        account_ids: List[UUID],
        asins: List[str],
        previous_start: date,
        previous_end: date,
        current_start: date,
        current_end: date,
    ) -> Dict[str, Dict[str, Optional[int]]]:
        if not asins:
            return {}

        current = BSRHistory.date >= current_start
        result = await self.db.execute(
            select(Product.asin, BSRHistory.date, BSRHistory.bsr)
            .select_from(BSRHistory)
            .join(Product, Product.id == BSRHistory.product_id)
            .where(
                Product.account_id.in_(account_ids),
                Product.asin.in_(asins),
                BSRHistory.bsr.is_not(None),
                BSRHistory.date >= previous_start,
                BSRHistory.date <= current_end,
            )
            .distinct(Product.asin, current)
            .order_by(Product.asin, current, BSRHistory.date.desc(), BSRHistory.bsr.asc())
        )

        snapshots: Dict[str, Dict[str, Optional[int]]] = {
            asin: {"current_bsr": None, "previous_bsr": None}
            for asin in asins
        }
        for row in result.all():
            asin_snapshots = snapshots.setdefault(row.asin, {"current_bsr": None, "previous_bsr": None})
            if current_start <= row.date <= current_end and asin_snapshots["current_bsr"] is None:
                asin_snapshots["current_bsr"] = int(row.bsr)
            elif previous_start <= row.date <= previous_end and asin_snapshots["previous_bsr"] is None:
                asin_snapshots["previous_bsr"] = int(row.bsr)
        return snapshots

    async def _inventory_snapshots(
        self,
        *,
        account_ids: List[UUID],
        asins: List[str],
        previous_start: date,
        previous_end: date,
        current_start: date,
        current_end: date,
    ) -> Dict[str, Dict[str, Optional[int]]]:
        if not asins:
            return {}

        current = InventoryData.snapshot_date >= current_start
        result = await self.db.execute(
            select(
                InventoryData.asin,
                InventoryData.snapshot_date,
                complete_sum(available_inventory_expr()).label("current_inventory"),
            )
            .join(AmazonAccount, AmazonAccount.id == InventoryData.account_id)
            .where(
                InventoryData.account_id.in_(account_ids),
                InventoryData.asin.in_(asins),
                InventoryData.snapshot_date >= previous_start,
                InventoryData.snapshot_date <= current_end,
            )
            .group_by(InventoryData.asin, InventoryData.snapshot_date)
            .distinct(InventoryData.asin, current)
            .order_by(InventoryData.asin, current, InventoryData.snapshot_date.desc())
        )

        snapshots: Dict[str, Dict[str, Optional[int]]] = {
            asin: {"current_inventory": None, "previous_inventory": None}
            for asin in asins
        }
        seen = set()
        for row in result.all():
            if current_start <= row.snapshot_date <= current_end:
                period = "current_inventory"
            elif previous_start <= row.snapshot_date <= previous_end:
                period = "previous_inventory"
            else:
                continue
            if (row.asin, period) not in seen:
                snapshots[row.asin][period] = row.current_inventory
                seen.add((row.asin, period))
        return snapshots

    async def _ad_metrics_by_asin(
        self,
        *,
        account_ids: List[UUID],
        asins: List[str],
        start_date: date,
        end_date: date,
        pairs: dict[str, _MatchedSales],
    ) -> Dict[str, Dict[str, float]]:
        if not asins:
            return {}

        result = await self.db.stream(
            select(
                AdvertisingMetricsByAsin.asin,
                AdvertisingMetricsByAsin.account_id,
                AdvertisingMetricsByAsin.date,
                func.sum(AdvertisingMetricsByAsin.cost).label("ad_spend"),
                complete_sum(console_sales(AdvertisingMetricsByAsin)).label("ad_sales"),
            )
            .where(
                AdvertisingMetricsByAsin.account_id.in_(account_ids),
                AdvertisingMetricsByAsin.asin.in_(asins),
                AdvertisingMetricsByAsin.date >= start_date,
                AdvertisingMetricsByAsin.date <= end_date,
            )
            .group_by(AdvertisingMetricsByAsin.asin, AdvertisingMetricsByAsin.account_id,
                      AdvertisingMetricsByAsin.date)
            .execution_options(yield_per=512)
        )

        totals = {}
        try:
            async for row in result:
                pair = pairs[row.asin]
                if row.account_id not in pair.owners or not pair.days & (1 << (row.date - start_date).days):
                    continue
                metrics = totals.setdefault(row.asin, {"ad_spend": 0.0, "ad_sales": 0.0})
                metrics["ad_spend"] += float(row.ad_spend or 0)
                if row.ad_sales is None:
                    metrics["ad_sales"] = None
                elif metrics["ad_sales"] is not None:
                    metrics["ad_sales"] += float(row.ad_sales)
        finally:
            await result.close()
        return totals

    def _build_summary(self, products: List[Dict[str, Any]]) -> Dict[str, Any]:
        class_counts = {
            "rising_fast": 0,
            "rising": 0,
            "stable": 0,
            "declining": 0,
            "declining_fast": 0,
        }
        for product in products:
            class_counts[product["trend_class"]] = class_counts.get(product["trend_class"], 0) + 1

        rising_products = [
            item for item in sorted(products, key=lambda item: item["trend_score"], reverse=True)
            if item["trend_class"] in {"rising_fast", "rising"}
        ]
        declining_products = [
            item for item in sorted(products, key=lambda item: item["trend_score"])
            if item["trend_class"] in {"declining", "declining_fast"}
        ]

        return {
            "eligible_products": len(products),
            "rising_count": class_counts["rising_fast"] + class_counts["rising"],
            "declining_count": class_counts["declining_fast"] + class_counts["declining"],
            "stable_count": class_counts["stable"],
            "average_trend_score": round(
                sum(item["trend_score"] for item in products) / len(products),
                2,
            ) if products else 0.0,
            "trend_class_counts": class_counts,
            "strongest_riser": rising_products[0] if rising_products else None,
            "strongest_decliner": declining_products[0] if declining_products else None,
        }

    def _supporting_signals(
        self,
        *,
        language: str,
        sales_delta_percent: float,
        units_change_percent: float,
        bsr_position_change: Optional[int],
        current_inventory: Optional[int],
        previous_inventory: Optional[int],
        inventory_days_of_cover: Optional[float],
        window_days: int = TREND_WINDOW_DAYS,
        partial: bool = False,
    ) -> List[str]:
        if partial:
            signals = [
                f"Vendite {sales_delta_percent:+.0f}% su {window_days} giorni confrontabili per periodo"
                if language == "it" else
                f"Sales {sales_delta_percent:+.0f}% across {window_days} matched days per period"
            ]
        elif language == "it":
            signals = [
                _format_percent_signal_it("Vendite", sales_delta_percent, window_days),
            ]
        else:
            signals = [
                _format_percent_signal("Sales", sales_delta_percent, window_days),
            ]
        if not partial and (abs(units_change_percent - sales_delta_percent) >= 3 or abs(units_change_percent) >= 5):
            signals.append(
                _format_percent_signal_it("Unità", units_change_percent, window_days)
                if language == "it"
                else _format_percent_signal("Units", units_change_percent, window_days)
            )
        if bsr_position_change:
            if bsr_position_change > 0:
                signals.append(
                    f"BSR migliorato di {bsr_position_change:,} posizioni"
                    if language == "it"
                    else f"BSR improved by {bsr_position_change:,} positions"
                )
            else:
                signals.append(
                    f"BSR peggiorato di {abs(bsr_position_change):,} posizioni"
                    if language == "it"
                    else f"BSR worsened by {abs(bsr_position_change):,} positions"
                )
        if current_inventory is not None:
            if current_inventory <= 0:
                signals.append("Attualmente esaurito" if language == "it" else "Currently out of stock")
            elif inventory_days_of_cover is not None and inventory_days_of_cover <= TREND_WINDOW_DAYS:
                signals.append(
                    (
                        f"Solo {current_inventory:,} unità disponibili, circa {inventory_days_of_cover:.1f} giorni di copertura"
                        if language == "it"
                        else f"Only {current_inventory:,} units on hand, about {inventory_days_of_cover:.1f} days of cover"
                    )
                )
            elif previous_inventory is not None and current_inventory < previous_inventory:
                signals.append(
                    (
                        f"Inventario sceso da {previous_inventory:,} a {current_inventory:,} unità"
                        if language == "it"
                        else f"Inventory fell from {previous_inventory:,} to {current_inventory:,} units"
                    )
                )
        return signals[:4]

    def _single_account_id(self, account_ids: List[UUID]) -> Optional[UUID]:
        unique_account_ids = list(dict.fromkeys(account_ids))
        if len(unique_account_ids) == 1:
            return unique_account_ids[0]
        return None

    async def _ensure_trend_alert_rule(self, organization_id: UUID) -> AlertRule:
        result = await self.db.execute(
            select(AlertRule).where(
                AlertRule.organization_id == organization_id,
                AlertRule.alert_type == TREND_ALERT_TYPE,
            )
        )
        existing_rule = result.scalars().first()
        if existing_rule:
            if existing_rule.name in LEGACY_TREND_ALERT_RULE_NAMES:
                existing_rule.name = TREND_ALERT_RULE_NAME
            return existing_rule

        rule = AlertRule(
            id=uuid4(),
            organization_id=organization_id,
            name=TREND_ALERT_RULE_NAME,
            alert_type=TREND_ALERT_TYPE,
            conditions={
                "trend_class": "declining_fast",
                "cooldown_hours": ALERT_COOLDOWN_HOURS,
                "auto_created": True,
            },
            applies_to_accounts=None,
            applies_to_asins=None,
            notification_channels=[],
            notification_emails=None,
            webhook_url=None,
            is_enabled=True,
        )
        self.db.add(rule)
        if hasattr(self.db, "flush"):
            await self.db.flush()
        return rule

    async def evaluate_account_alerts(self, rule: AlertRule, account_id: UUID, end_date: date) -> int:
        """Evaluate the full settled window; page filters and pagination never apply."""
        if not rule.is_enabled or (rule.applies_to_accounts and account_id not in rule.applies_to_accounts):
            return 0
        data = await self.get_product_trends(
            account_ids=[account_id],
            start_date=end_date - timedelta(days=2 * TREND_WINDOW_DAYS - 1),
            end_date=end_date,
            language="it",
            limit=None,
        )
        products = [
            item for item in data["products"]
            if item["observed_window_days"] == TREND_WINDOW_DAYS
            and (not rule.applies_to_asins or item["asin"] in rule.applies_to_asins)
        ]
        if not products:
            return 0
        return await self._sync_declining_fast_alerts(
            rule=rule, account_id=account_id, products=products, end_date=end_date,
        )

    async def _sync_declining_fast_alerts(
        self,
        *,
        rule: AlertRule,
        account_id: UUID,
        products: List[Dict[str, Any]],
        end_date: date,
    ) -> int:
        now = datetime.now(timezone.utc)
        cooldown_start = now - timedelta(hours=rule.conditions.get("cooldown_hours", ALERT_COOLDOWN_HOURS))
        active_alert_keys: set[str] = set()
        scope_asins = {product["asin"] for product in products}
        created = 0
        alert_candidates: List[tuple[Dict[str, Any], str]] = []

        for product in products:
            if product["trend_class"] not in TREND_ALERT_CLASSES:
                continue

            dedup_key = _build_dedup_key(
                TREND_ALERT_EVENT_KIND,
                account_id,
                product["asin"],
            )
            active_alert_keys.add(dedup_key)
            alert_candidates.append((product, dedup_key))

        existing_alerts_by_key: Dict[str, Alert] = {}
        if active_alert_keys:
            existing_result = await self.db.execute(
                select(Alert)
                .where(
                    Alert.rule_id == rule.id,
                    Alert.dedup_key.in_(list(active_alert_keys)),
                )
                .order_by(Alert.dedup_key, Alert.triggered_at.desc())
            )
            for existing_alert in existing_result.scalars().all():
                existing_alerts_by_key.setdefault(existing_alert.dedup_key, existing_alert)

        for product, dedup_key in alert_candidates:
            existing_alert = existing_alerts_by_key.get(dedup_key)
            message = _declining_fast_message(product, "it", TREND_WINDOW_DAYS)
            details = {
                "end_date": end_date.isoformat(),
                "currency": product["currency"],
                "trend_class": product["trend_class"],
                "trend_score": product["trend_score"],
                "sales_delta_percent": product["sales_delta_percent"],
                "current_revenue": product["current_revenue"],
                "previous_revenue": product["previous_revenue"],
                "current_units": product["current_units"],
                "previous_units": product["previous_units"],
                "supporting_signals": product["supporting_signals"],
            }

            if existing_alert:
                if existing_alert.resolved_at is None:
                    existing_alert.message = message
                    existing_alert.details = details
                    existing_alert.severity = "warning"
                    existing_alert.last_seen_at = now
                    continue
                if existing_alert.triggered_at >= cooldown_start:
                    continue

            alert = Alert(
                id=uuid4(),
                rule_id=rule.id,
                organization_id=rule.organization_id,
                account_id=account_id,
                asin=product["asin"],
                event_kind=TREND_ALERT_EVENT_KIND,
                dedup_key=dedup_key,
                message=message,
                details=details,
                severity="warning",
                is_read=False,
                triggered_at=now,
                last_seen_at=now,
                notification_status="pending",
            )
            self.db.add(alert)
            rule.last_triggered_at = now
            created += 1

        existing_scope_result = await self.db.execute(
            select(Alert).where(
                Alert.rule_id == rule.id,
                Alert.event_kind == TREND_ALERT_EVENT_KIND,
                Alert.account_id == account_id,
                Alert.asin.in_(scope_asins),
                Alert.resolved_at.is_(None),
            )
        )
        for alert in existing_scope_result.scalars().all():
            if alert.dedup_key in active_alert_keys:
                continue
            alert.resolved_at = now
            alert.last_seen_at = now
        return created
