"""Forecasting service for sales predictions."""
from datetime import date, datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple
from uuid import UUID
import logging

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func

from app.models.sales_data import SalesData
from app.models.forecast import Forecast
from app.services.data_extraction import DAILY_TOTAL_ASIN
from app.services.sales_metrics import display_revenue_expr

logger = logging.getLogger(__name__)


class ForecastService:
    """Service for generating sales forecasts."""

    MIN_HISTORY_DAYS = 14
    MIN_RELIABLE_HISTORY_DAYS = 28
    RECOMMENDED_HISTORY_DAYS = 90

    # Minimum number of distinct data points (periods) required regardless of
    # cadence. Vendor sales arrive as one row per month, so calendar-day gates
    # would reject years of valid monthly history; gate on periods instead.
    MIN_HISTORY_POINTS = 12

    def __init__(self, db: AsyncSession):
        self.db = db

    async def generate_forecast(
        self,
        account_id: UUID,
        asin: Optional[str] = None,
        horizon_days: int = 30,
        model: str = "prophet",
    ) -> Forecast:
        """Generate a sales forecast using the specified model."""
        # Pull the full available span (no calendar cutoff) so monthly vendor
        # series with years of history are not discarded by a rolling window.
        historical_data = await self._get_historical_data(account_id, asin)

        if not self._has_sufficient_history(historical_data):
            raise ValueError(
                f"Insufficient historical data for forecasting "
                f"(need at least {self.MIN_HISTORY_POINTS} data points)"
            )

        cadence = self._detect_cadence(historical_data)

        if cadence == "monthly":
            # Keep the monthly series intact; daily gap-filling would bury the
            # signal under thousands of zeros and break the model.
            n_points = len(historical_data)
            strategy = self._choose_monthly_strategy(n_points)
            chosen_model = strategy["model"]
            horizon_months = max(1, round(horizon_days / 30))
            # Anchor so the first predicted month (anchor + 1) is the later of:
            #   - the month after the last real data point, and
            #   - the current month.
            # This keeps a stale vendor series projecting into the future (the
            # current month onward) instead of emitting a point already in the
            # past, while a fresh series still starts the month after its data.
            last_month = max(date(d["date"].year, d["date"].month, 1) for d in historical_data)
            prev_month = self._add_month(date.today().replace(day=1), -1)
            anchor_month = max(last_month, prev_month)
            logger.info(
                f"Forecast strategy: {strategy['label']} | {n_points} monthly points | "
                f"model={chosen_model} | horizon={horizon_months}mo (requested {horizon_days}d) | "
                f"anchor={anchor_month.isoformat()}"
            )
            predictions = self._monthly_forecast(
                historical_data, horizon_months, anchor_month=anchor_month
            )
            mape, rmse = self._monthly_metrics(historical_data)
            confidence_level = self._determine_confidence_level(
                mape, n_points=n_points, values=[d["value"] for d in historical_data]
            )
            data_quality_notes = self._build_monthly_quality_notes(
                historical_data, mape, last_month=last_month
            )
            # Predictions are calendar months. Store the actual forward span in
            # days (≈30 per month) so the UI/exports describe the real horizon.
            horizon_days_stored = horizon_months * 30
        else:
            # Daily cadence: fill gaps for a continuous series, then use Prophet.
            historical_data = self._fill_date_gaps(historical_data)
            n_days = len(historical_data)

            strategy = self._choose_strategy(n_days)
            chosen_model = strategy["model"] if model == "prophet" else model

            max_horizon = strategy["max_horizon"]
            effective_horizon = min(horizon_days, max_horizon)
            simple_horizon = min(horizon_days, 90)

            logger.info(
                f"Forecast strategy: {strategy['label']} | "
                f"{n_days} data points | model={chosen_model} | "
                f"horizon={effective_horizon}d (requested {horizon_days}d)"
            )

            # Model validation keeps its historical origin. Live generation starts
            # after today, without inserting artificial zero-sales training days.
            anchor = max(historical_data[-1]["date"], datetime.now(timezone.utc).date())
            if chosen_model == "prophet":
                predictions = await self._prophet_forecast(
                    historical_data, effective_horizon, strategy,
                    fallback_horizon=simple_horizon, anchor=anchor,
                )
            else:
                predictions = self._simple_forecast(historical_data, simple_horizon, anchor=anchor)

            mape, rmse = await self._calculate_metrics(historical_data, chosen_model, strategy)
            confidence_level = self._determine_confidence_level(
                mape, n_points=n_days, values=[d["value"] for d in historical_data]
            )
            data_quality_notes = self._build_data_quality_notes(historical_data, strategy, mape)
            horizon_days_stored = len(predictions)

        forecast = Forecast(
            account_id=account_id,
            asin=asin,
            forecast_type="sales",
            forecast_horizon_days=horizon_days_stored,
            model_used=chosen_model,
            confidence_interval=0.95,
            predictions=predictions,
            mape=mape,
            rmse=rmse,
            confidence_level=confidence_level,
            data_quality_notes=data_quality_notes or None,
        )

        self.db.add(forecast)
        await self.db.flush()
        await self.db.refresh(forecast)

        return forecast

    # ------------------------------------------------------------------
    # Strategy
    # ------------------------------------------------------------------

    @staticmethod
    def _choose_strategy(n_days: int) -> Dict[str, Any]:
        """Pick model configuration based on how much data we have."""
        if n_days >= 365:
            return {
                "label": "full",
                "model": "prophet",
                "yearly_seasonality": True,
                "weekly_seasonality": True,
                "changepoint_prior_scale": 0.05,
                "max_horizon": 90,
            }
        if n_days >= 90:
            return {
                "label": "medium",
                "model": "prophet",
                "yearly_seasonality": False,
                "weekly_seasonality": True,
                "changepoint_prior_scale": 0.01,
                "max_horizon": 30,
            }
        if n_days >= 28:
            return {
                "label": "limited",
                "model": "prophet",
                "yearly_seasonality": False,
                "weekly_seasonality": True,
                "changepoint_prior_scale": 0.05,
                "seasonality_prior_scale": 1.0,
                "max_horizon": 14,
            }
        # < 28 days — too little for Prophet
        return {
            "label": "minimal",
            "model": "simple",
            "max_horizon": 7,
        }

    # ------------------------------------------------------------------
    # Monthly (vendor) forecast
    # ------------------------------------------------------------------

    @staticmethod
    def _choose_monthly_strategy(n_points: int) -> Dict[str, Any]:
        """Strategy for monthly vendor series. Daily Prophet is unsuitable here;
        a seasonal monthly average with trend keeps predictions coherent."""
        if n_points >= 24:
            return {"label": "monthly_full", "model": "monthly", "use_seasonality": True}
        return {"label": "monthly_limited", "model": "monthly", "use_seasonality": False}

    @staticmethod
    def _add_month(d: date, months: int) -> date:
        """Return the first day of the month ``months`` after ``d``'s month."""
        month_index = (d.year * 12 + (d.month - 1)) + months
        return date(month_index // 12, month_index % 12 + 1, 1)

    def _monthly_forecast(
        self,
        historical_data: List[Dict],
        horizon_months: int,
        anchor_month: Optional[date] = None,
    ) -> List[Dict]:
        """Forecast a monthly series via month-of-year seasonal averages with a
        damped level adjustment. Predictions stay in the ballpark of recent
        monthly sales and never go negative.

        Predictions always start at the month after ``anchor_month`` (the first
        of that month). The anchor defaults to the last historical month, but
        callers pass the current month when the data is stale so the forecast
        projects into the future instead of emitting months already in the past.
        """
        # Normalize to one value per calendar month (last 24 months matter most).
        by_month: Dict[date, float] = {}
        for d in historical_data:
            key = date(d["date"].year, d["date"].month, 1)
            by_month[key] = by_month.get(key, 0.0) + d["value"]
        months_sorted = sorted(by_month)
        recent = months_sorted[-24:]

        moy_values: Dict[int, List[float]] = {m: [] for m in range(1, 13)}
        for key in recent:
            moy_values[key.month].append(by_month[key])
        moy_avg = {
            m: (sum(v) / len(v) if v else None) for m, v in moy_values.items()
        }
        overall_avg = sum(by_month[k] for k in recent) / len(recent) if recent else 0.0

        # Level offset: how recent months compare to their seasonal baseline,
        # damped so a single spike/dip does not dominate the forecast.
        tail = recent[-3:]
        offsets = [
            by_month[k] - (moy_avg[k.month] or overall_avg) for k in tail
        ]
        level_offset = (sum(offsets) / len(offsets)) if offsets else 0.0

        values = [by_month[k] for k in recent]
        mean_val = sum(values) / len(values) if values else 0.0
        std_dev = (
            (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5
            if values
            else 0.0
        )

        last_month = months_sorted[-1] if months_sorted else date.today().replace(day=1)
        start_from = anchor_month or last_month
        # The number of damping steps reflects distance from the last *real*
        # month, so a stale series does not reset the level offset to full
        # strength on the first projected month.
        damping_base = self._month_distance(last_month, start_from)
        predictions = []
        for i in range(1, horizon_months + 1):
            pred_date = self._add_month(start_from, i)
            base = moy_avg.get(pred_date.month) or overall_avg
            steps = damping_base + i - 1
            value = max(0.0, base + level_offset * (0.6 ** steps))
            predictions.append({
                "date": pred_date.isoformat(),
                "value": round(value, 2),
                "lower": round(max(0.0, value - 1.96 * std_dev), 2),
                "upper": round(value + 1.96 * std_dev, 2),
            })
        return predictions

    @staticmethod
    def _month_distance(a: date, b: date) -> int:
        """Whole-month distance from ``a`` to ``b`` (>= 0)."""
        return max(0, (b.year * 12 + b.month) - (a.year * 12 + a.month))

    def _monthly_metrics(
        self,
        historical_data: List[Dict],
    ) -> Tuple[Optional[float], float]:
        """Holdout validation for the monthly model: predict the last month from
        the rest and compare. Returns (None, rmse) when there is nothing to
        validate against (e.g. last actual is zero)."""
        by_month: Dict[date, float] = {}
        for d in historical_data:
            key = date(d["date"].year, d["date"].month, 1)
            by_month[key] = by_month.get(key, 0.0) + d["value"]
        months_sorted = sorted(by_month)
        if len(months_sorted) < 6:
            return self._variance_metrics([{"value": by_month[k]} for k in months_sorted])

        holdout = min(3, len(months_sorted) // 4)
        train_keys = months_sorted[:-holdout]
        train = [{"date": k, "value": by_month[k]} for k in train_keys]
        preds = self._monthly_forecast(train, holdout)
        actuals = [by_month[k] for k in months_sorted[-holdout:]]
        pred_vals = [p["value"] for p in preds]

        ape_sum = sum(abs(a - p) / a for a, p in zip(actuals, pred_vals) if a != 0)
        non_zero = sum(1 for a in actuals if a != 0)
        mape = round(ape_sum / non_zero * 100, 4) if non_zero else None

        mse = sum((a - p) ** 2 for a, p in zip(actuals, pred_vals)) / len(actuals)
        return mape, round(mse ** 0.5, 4)

    def _build_monthly_quality_notes(
        self,
        historical_data: List[Dict],
        mape: Optional[float],
        last_month: Optional[date] = None,
    ) -> List[str]:
        notes: List[str] = ["Monthly data — values represent calendar months, not days"]
        # Distinct calendar months drive reliability, not raw row count (a month
        # can carry several intra-month rows for vendor series).
        n_months = len({date(d["date"].year, d["date"].month, 1) for d in historical_data})
        if n_months < 12:
            notes.append("Short history — fewer than 12 months limits reliability")
        elif n_months < 24:
            notes.append("Less than 24 months of history")

        values = [d["value"] for d in historical_data]
        mean_val = sum(values) / len(values) if values else 0.0
        if mean_val > 0:
            std_dev = (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5
            if std_dev / mean_val >= 0.5:
                notes.append("High month-to-month variability lowers reliability")

        if last_month is not None:
            stale_months = self._month_distance(last_month, date.today().replace(day=1))
            if stale_months >= 2:
                notes.append("Latest data is over a month old — forecast starts from the current month")

        if mape is None:
            notes.append("Historical validation unavailable")
        elif mape >= 30:
            notes.append("Historical validation error is high")
        return list(dict.fromkeys(notes))

    # ------------------------------------------------------------------
    # Historical data
    # ------------------------------------------------------------------

    async def _get_historical_data(
        self,
        account_id: UUID,
        asin: Optional[str],
        days: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Get historical sales data for forecasting.

        ``days=None`` (default) returns the full available span. A daily series
        loses nothing, while a monthly vendor series keeps all its periods that
        a rolling 365-day window would otherwise discard.
        """
        query = (
            select(
                SalesData.date,
                func.sum(display_revenue_expr()).label("value"),
            )
            .where(SalesData.account_id == account_id, display_revenue_expr().is_not(None))
            .group_by(SalesData.date)
            .order_by(SalesData.date)
        )

        if days is not None:
            query = query.where(SalesData.date >= date.today() - timedelta(days=days))

        if asin:
            query = query.where(SalesData.asin == asin)
        else:
            query = query.where(SalesData.asin == DAILY_TOTAL_ASIN)

        result = await self.db.execute(query)
        rows = result.all()

        return [
            {"date": row.date, "value": float(row.value)}
            for row in rows
        ]

    @staticmethod
    def _detect_cadence(data: List[Dict[str, Any]]) -> str:
        """Detect series cadence ('monthly' or 'daily') from date spacing."""
        dates = sorted(d["date"] for d in data)
        if len(dates) < 3:
            return "daily"
        gaps = sorted((dates[i + 1] - dates[i]).days for i in range(len(dates) - 1))
        median_gap = gaps[len(gaps) // 2]
        return "monthly" if median_gap >= 20 else "daily"

    @classmethod
    def _has_sufficient_history(cls, data: List[Dict[str, Any]]) -> bool:
        """Sufficiency gated on number of distinct periods, not calendar days."""
        return len(data) >= cls.MIN_HISTORY_POINTS

    @staticmethod
    def _fill_date_gaps(data: List[Dict]) -> List[Dict]:
        """Fill missing dates with value=0 so models see a continuous series."""
        if len(data) < 2:
            return data

        by_date = {d["date"]: d["value"] for d in data}
        start = data[0]["date"]
        end = data[-1]["date"]
        filled = []
        current = start
        while current <= end:
            filled.append({"date": current, "value": by_date.get(current, 0.0)})
            current += timedelta(days=1)
        return filled

    # ------------------------------------------------------------------
    # Prophet forecast (adaptive)
    # ------------------------------------------------------------------

    async def _prophet_forecast(
        self,
        historical_data: List[Dict],
        horizon_days: int,
        strategy: Dict[str, Any],
        fallback_horizon: Optional[int] = None,
        anchor: Optional[date] = None,
    ) -> List[Dict]:
        """Generate forecast using Prophet with strategy-tuned parameters."""
        fb_horizon = fallback_horizon or horizon_days
        origin = anchor or historical_data[-1]["date"]
        try:
            import pandas as pd
            from prophet import Prophet

            df = pd.DataFrame(historical_data)
            df.columns = ["ds", "y"]
            holidays_df = None
            if strategy.get("label") in {"full", "medium"}:
                holidays_df = self._build_amazon_holidays(
                    pd,
                    start_year=int(df["ds"].min().year),
                    end_year=(origin + timedelta(days=horizon_days)).year,
                )

            model = Prophet(
                yearly_seasonality=strategy.get("yearly_seasonality", False),
                weekly_seasonality=strategy.get("weekly_seasonality", True),
                daily_seasonality=False,
                changepoint_prior_scale=strategy.get("changepoint_prior_scale", 0.01),
                seasonality_prior_scale=strategy.get("seasonality_prior_scale", 1.0),
                interval_width=0.95,
                holidays=holidays_df,
            )
            model.fit(df)

            future = pd.DataFrame({"ds": pd.date_range(origin + timedelta(days=1), periods=horizon_days)})
            forecast = model.predict(future)

            predictions = []
            for _, row in forecast.tail(horizon_days).iterrows():
                predictions.append({
                    "date": row["ds"].strftime("%Y-%m-%d"),
                    "value": round(max(0, row["yhat"]), 2),
                    "lower": round(max(0, row["yhat_lower"]), 2),
                    "upper": round(max(0, row["yhat_upper"]), 2),
                })

            return predictions

        except ImportError:
            logger.warning("Prophet not installed, falling back to simple forecast")
            return self._simple_forecast(historical_data, fb_horizon, anchor=anchor)
        except Exception:
            logger.exception("Prophet forecast failed, falling back to simple")
            return self._simple_forecast(historical_data, fb_horizon, anchor=anchor)

    # ------------------------------------------------------------------
    # Simple forecast (day-of-week weighted average)
    # ------------------------------------------------------------------

    @staticmethod
    def _simple_forecast(
        historical_data: List[Dict],
        horizon_days: int,
        anchor: Optional[date] = None,
    ) -> List[Dict]:
        """Forecast using day-of-week weighted averages with a light trend."""
        if not historical_data:
            return []

        # Build day-of-week averages from the most recent data
        dow_values: Dict[int, List[float]] = {i: [] for i in range(7)}
        for d in historical_data:
            dow = d["date"].weekday()
            dow_values[dow].append(d["value"])

        dow_avg = {}
        for dow, vals in dow_values.items():
            dow_avg[dow] = sum(vals) / len(vals) if vals else 0.0

        # Overall stats (needed for trend cap and confidence intervals)
        all_values = [d["value"] for d in historical_data]
        mean_val = sum(all_values) / len(all_values) if all_values else 0
        std_dev = (sum((v - mean_val) ** 2 for v in all_values) / len(all_values)) ** 0.5

        # Light linear trend from last 14 days, capped to avoid overshooting
        recent = historical_data[-14:]
        if len(recent) >= 7:
            first_half = sum(d["value"] for d in recent[: len(recent) // 2])
            second_half = sum(d["value"] for d in recent[len(recent) // 2 :])
            first_n = len(recent) // 2
            second_n = len(recent) - first_n
            daily_trend = (second_half / second_n - first_half / first_n) if first_n and second_n else 0
            # Cap trend to ±20% of mean to prevent runaway predictions
            cap = mean_val * 0.2
            daily_trend = max(-cap, min(cap, daily_trend))
        else:
            daily_trend = 0

        last_date = historical_data[-1]["date"]
        origin = anchor or last_date
        predictions = []

        for i in range(1, horizon_days + 1):
            pred_date = origin + timedelta(days=i)
            dow = pred_date.weekday()
            base = dow_avg.get(dow, mean_val)
            # Apply trend, damped exponentially over time
            dampened_trend = daily_trend * (0.9 ** (pred_date - last_date).days)
            value = max(0, base + dampened_trend)

            predictions.append({
                "date": pred_date.isoformat(),
                "value": round(value, 2),
                "lower": round(max(0, value - 1.96 * std_dev), 2),
                "upper": round(value + 1.96 * std_dev, 2),
            })

        return predictions

    # ------------------------------------------------------------------
    # Metrics (holdout cross-validation)
    # ------------------------------------------------------------------

    async def _calculate_metrics(
        self,
        historical_data: List[Dict],
        model: str,
        strategy: Dict[str, Any],
    ) -> Tuple[Optional[float], float]:
        """Calculate MAPE/RMSE via holdout: train on all-but-last-7, predict 7, compare."""
        holdout_size = min(7, len(historical_data) // 3)
        if holdout_size < 3:
            return self._variance_metrics(historical_data)

        train = historical_data[:-holdout_size]
        actuals = [d["value"] for d in historical_data[-holdout_size:]]

        if model == "prophet":
            preds_raw = await self._prophet_forecast(
                train,
                holdout_size,
                strategy,
                fallback_horizon=holdout_size,
            )
        else:
            preds_raw = self._simple_forecast(train, holdout_size)
        preds = [p["value"] for p in preds_raw]
        if len(preds) < holdout_size:
            return self._variance_metrics(historical_data)

        # MAPE (skip zero actuals). With no non-zero holdout there is nothing to
        # validate, so MAPE is UNKNOWN (None) rather than a misleading 0.0.
        ape_sum = sum(abs(a - p) / a for a, p in zip(actuals, preds) if a != 0)
        non_zero = sum(1 for a in actuals if a != 0)
        mape = round(ape_sum / non_zero * 100, 4) if non_zero else None

        # RMSE
        mse = sum((a - p) ** 2 for a, p in zip(actuals, preds)) / holdout_size
        rmse = mse ** 0.5

        return mape, round(rmse, 4)

    @staticmethod
    def _variance_metrics(data: List[Dict]) -> Tuple[float, float]:
        """Fallback metrics from variance when not enough data for holdout."""
        values = [d["value"] for d in data]
        mean_val = sum(values) / len(values) if values else 1
        std_val = (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5 if values else 0
        mape = (std_val / mean_val * 100) if mean_val else 0
        rmse = std_val
        return round(mape, 4), round(rmse, 4)

    @staticmethod
    def _determine_confidence_level(
        mape: Optional[float],
        n_points: Optional[int] = None,
        values: Optional[List[float]] = None,
    ) -> Optional[str]:
        """Map validation error to a confidence label.

        When there is no validatable MAPE (None), confidence must not be
        reported as 'high' on the basis of an unvalidatable metric. Fall back
        to a data-driven level from history length and variance instead.
        """
        # A MAPE of exactly 0 means the holdout predictions matched actuals
        # perfectly — for real sales that is a degenerate/uninformative holdout,
        # not genuine accuracy. Don't let it inflate confidence to "high".
        if mape is None or mape <= 0:
            if not n_points:
                return None
            cv = 0.0
            if values:
                mean_val = sum(values) / len(values)
                if mean_val:
                    std_dev = (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5
                    cv = std_dev / mean_val
            if n_points >= 24 and cv < 0.5:
                return "medium"
            return "low"
        if mape < 15:
            return "high"
        if mape < 30:
            return "medium"
        return "low"

    def _build_data_quality_notes(
        self,
        historical_data: List[Dict],
        strategy: Dict[str, Any],
        mape: Optional[float],
    ) -> List[str]:
        """Attach practical quality notes that help explain forecast reliability."""
        notes: List[str] = []
        n_days = len(historical_data)
        values = [d["value"] for d in historical_data]
        mean_val = sum(values) / len(values) if values else 0
        std_dev = (sum((v - mean_val) ** 2 for v in values) / len(values)) ** 0.5 if values else 0

        if n_days < self.MIN_RELIABLE_HISTORY_DAYS:
            notes.append("Less than 28 days of data")
        elif n_days < self.RECOMMENDED_HISTORY_DAYS:
            notes.append("Less than 90 days of data")

        if mean_val > 0 and (std_dev / mean_val) >= 1:
            notes.append("High variance detected")

        if strategy.get("label") == "minimal":
            notes.append("Using simplified model due to limited history")

        if mape is not None and mape >= 30:
            notes.append("Historical validation error is high")

        return list(dict.fromkeys(notes))

    @staticmethod
    def _build_amazon_holidays(pd_module, start_year: int, end_year: int):
        """Build a small set of major Amazon demand events for Prophet."""
        holiday_names: List[str] = []
        holiday_dates = []
        for year in range(start_year, end_year + 1):
            black_friday = ForecastService._black_friday(year)
            cyber_monday = black_friday + timedelta(days=3)

            holiday_names.extend(["prime_day", "prime_day", "black_friday", "cyber_monday"])
            holiday_dates.extend(
                [
                    date(year, 7, 12),
                    date(year, 7, 13),
                    black_friday,
                    cyber_monday,
                ]
            )

            holiday_names.extend(["christmas"] * 6)
            holiday_dates.extend(date(year, 12, christmas_day) for christmas_day in range(20, 26))

        if not holiday_names:
            return None

        return pd_module.DataFrame(
            {
                "holiday": holiday_names,
                "ds": pd_module.to_datetime(holiday_dates),
                "lower_window": 0,
                "upper_window": 1,
            }
        )

    @staticmethod
    def _black_friday(year: int) -> date:
        """Return the Friday after US Thanksgiving for the given year."""
        november_first = date(year, 11, 1)
        days_until_thursday = (3 - november_first.weekday()) % 7
        thanksgiving = november_first + timedelta(days=days_until_thursday + 21)
        return thanksgiving + timedelta(days=1)

    # ------------------------------------------------------------------
    # Product trend score
    # ------------------------------------------------------------------

    async def get_product_trend_score(
        self,
        account_id: UUID,
        asin: str,
    ) -> Dict[str, Any]:
        """Calculate trend score for a product."""
        end_date = date.today()
        start_date = end_date - timedelta(days=30)
        mid_date = end_date - timedelta(days=15)

        first_half = await self.db.execute(
            select(func.avg(display_revenue_expr()))
            .where(
                SalesData.account_id == account_id,
                SalesData.asin == asin,
                SalesData.date >= start_date,
                SalesData.date < mid_date,
            )
        )
        first_avg = float(first_half.scalar() or 0)

        second_half = await self.db.execute(
            select(func.avg(display_revenue_expr()))
            .where(
                SalesData.account_id == account_id,
                SalesData.asin == asin,
                SalesData.date >= mid_date,
                SalesData.date <= end_date,
            )
        )
        second_avg = float(second_half.scalar() or 0)

        if first_avg > 0:
            trend_score = ((second_avg - first_avg) / first_avg) * 100
        elif second_avg > 0:
            trend_score = 100
        else:
            trend_score = 0

        return {
            "asin": asin,
            "trend_score": round(trend_score, 2),
            "direction": "up" if trend_score > 10 else ("down" if trend_score < -10 else "stable"),
            "first_period_avg": round(first_avg, 2),
            "second_period_avg": round(second_avg, 2),
        }


def run_weekly_forecast_generation():
    """In-process scheduler entrypoint mirroring Celery ``generate_all_forecasts``.

    Regenerates the account-level forecast for every active account so the
    Forecasts page does not go stale between manual generations.
    """
    from app.models.amazon_account import AmazonAccount
    from app.services.alert_check_service import _run_with_private_engine

    async def _generate(SessionLocal):
        async with SessionLocal() as db:
            account_ids = list(
                (
                    await db.execute(
                        select(AmazonAccount.id).where(AmazonAccount.is_active == True)  # noqa: E712
                    )
                ).scalars().all()
            )
        generated = 0
        for account_id in account_ids:
            try:
                async with SessionLocal() as db:
                    await ForecastService(db).generate_forecast(account_id)
                    await db.commit()
                generated += 1
            except Exception as exc:  # noqa: BLE001 - one bad account must not stop the rest
                logger.warning("Weekly forecast failed for account %s: %s", account_id, exc)
        logger.info("Weekly forecast generation: %d/%d accounts", generated, len(account_ids))
        return {"generated": generated, "accounts": len(account_ids)}

    return _run_with_private_engine("weekly forecast generation", _generate)
