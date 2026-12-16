"""Pure dayparting decisions. Only the caller can persist an approved transition.

The caller supplies normalized, single-campaign EUR Ads data and keeps the
marker with its immutable approved rule, account, profile and target. Record the
marker only after applying a change and retain the occurrence date on restore.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

CENT = Decimal("0.01")
MIN_BID = Decimal("0.02")
HOUR = timedelta(hours=1)
WEEK = 7 * 24


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rule(_Record):
    weekdays: list[Annotated[int, Field(strict=True, ge=0, le=6)]] = Field(min_length=1, max_length=7)
    start_hour: int = Field(strict=True, ge=0, le=23)
    end_hour: int = Field(strict=True, ge=0, le=23)
    action: Literal["pause", "resume", "bid"]
    percent: int = Field(strict=True, ge=-15, le=15, default=0)

    @model_validator(mode="after")
    def check_rule(self) -> Rule:
        if len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("Giorni della settimana duplicati.")
        if self.start_hour == self.end_hour:
            raise ValueError("Scegli orari di inizio e fine diversi.")
        if (self.action == "bid") != (self.percent != 0):
            raise ValueError("Indica una percentuale diversa da zero solo per le offerte.")
        return self


class Hour(_Record):
    """Closed UTC hour after attribution, deduplication and campaign filtering."""

    start: AwareDatetime
    source: Literal["ads", "fixture"]
    complete: bool = Field(strict=True)
    clicks: int = Field(strict=True, ge=0, le=10**9)
    spend: Decimal = Field(ge=0, max_digits=18, decimal_places=6, allow_inf_nan=False)
    sales: Decimal = Field(ge=0, max_digits=18, decimal_places=6, allow_inf_nan=False)


class Bucket(_Record):
    hour: int
    samples: int
    clicks: int
    spend: Decimal
    sales: Decimal
    roas: Decimal | None


class Marker(_Record):
    day: date
    before: str
    after: str


class Transition(_Record):
    kind: Literal["apply", "restore", "idle", "blocked", "conflict"]
    value: str | None = None
    marker: Marker | None = None
    reason: str


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Fuso orario della campagna non valido.") from exc


def _utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ValueError("Data e ora senza fuso orario.")
    return moment.astimezone(timezone.utc)


def occurrence_day(rule: Rule, tz: str, now: datetime) -> date | None:
    """Local start date of [start, end), Monday=0. Both DST folds share one key.

    Convert actual instants to wall time to skip nonexistent hours. A window
    continuing past midnight belongs to the weekday on which it began.
    """
    local = _utc(now).astimezone(_zone(tz))
    day = local.date()
    if rule.start_hour < rule.end_hour:
        if not rule.start_hour <= local.hour < rule.end_hour:
            return None
    elif local.hour < rule.end_hour:
        day -= timedelta(days=1)
    elif local.hour < rule.start_hour:
        return None
    return day if day.weekday() in rule.weekdays else None


def hourly(rows: list[Hour], tz: str, now: datetime, source: Literal["ads", "fixture"]) -> list[Bucket]:
    """Aggregate a complete rolling week. Missing hours cannot stand in for zeros."""
    zone = _zone(tz)
    boundary = _utc(now).replace(minute=0, second=0, microsecond=0)
    if len(rows) != WEEK:
        raise ValueError("Servono 168 ore consecutive di dati Ads completi.")
    starts = set()
    groups: list[list[Hour]] = [[] for _ in range(24)]
    for row in rows:
        if source not in ("ads", "fixture") or row.source != source or not row.complete:
            raise ValueError("Fonte o completezza dei dati Ads orari non verificata.")
        start = _utc(row.start)
        local = start.astimezone(zone)
        if start.minute or start.second or start.microsecond or local.minute:
            raise ValueError("Gli intervalli Ads non coincidono con le ore locali.")
        starts.add(start)
        groups[local.hour].append(row)
    latest = max(starts)
    if len(starts) != WEEK or latest - min(starts) != (WEEK - 1) * HOUR:
        raise ValueError("Ore Ads mancanti o duplicate.")
    if not HOUR <= boundary - latest <= 3 * HOUR:
        raise ValueError("Dati Ads orari scaduti o riferiti a ore non concluse.")
    result = []
    for hour, samples in enumerate(groups):
        spend = sum((row.spend for row in samples), Decimal(0))
        sales = sum((row.sales for row in samples), Decimal(0))
        result.append(Bucket(
            hour=hour, samples=len(samples), clicks=sum(row.clicks for row in samples),
            spend=spend, sales=sales,
            roas=(sales / spend).quantize(CENT, rounding=ROUND_HALF_UP) if spend else None,
        ))
    return result


def _bid(value: str) -> Decimal:
    try:
        bid = Decimal(value)
    except (ArithmeticError, TypeError, ValueError) as exc:
        raise ValueError("Offerta non valida.") from exc
    if not bid.is_finite() or not MIN_BID <= bid <= 100 or bid != bid.quantize(CENT):
        raise ValueError("Offerta non valida.")
    return bid


def planned_value(rule: Rule, baseline: str, max_bid: Decimal) -> str:
    """Calculate once against the approved baseline, never a previous adjustment."""
    if not max_bid.is_finite() or not MIN_BID <= max_bid <= 100:
        raise ValueError("Limite dell’offerta non valido.")
    if rule.action != "bid":
        initial, target = ("ENABLED", "PAUSED") if rule.action == "pause" else ("PAUSED", "ENABLED")
        if baseline != initial:
            raise ValueError("Lo stato della campagna non consente questa azione.")
        return target

    bid = _bid(baseline)
    # Round the change toward zero so even a low bid respects the approved %.
    change = (bid * rule.percent / 100).quantize(CENT, rounding=ROUND_DOWN)
    if not change:
        raise ValueError("La variazione è inferiore a un centesimo.")
    target_bid = bid + change
    if min(bid, target_bid) < MIN_BID or max(bid, target_bid) > max_bid:
        raise ValueError("L’offerta o il suo ripristino supera i limiti impostati.")
    return f"{target_bid:.2f}"


def transition(
    rule: Rule,
    tz: str,
    now: datetime,
    *,
    current: str,
    baseline: str,
    marker: Marker | None,
    ready: bool,
    fresh: bool,
    max_bid: Decimal,
    max_daily_spend: Decimal,
    spent: Decimal,
    disabled: bool = False,
) -> Transition:
    """Decide a single change. Never resume or restore an unowned state.

    The caller checks permission, approval, target identity, and previous
    occurrences under lock. 'fresh' covers current state and local daily spend.
    'ready' also covers history and allows starting a new occurrence.
    """
    def hold(kind: Literal["idle", "blocked", "conflict"], reason: str) -> Transition:
        return Transition(kind=kind, marker=marker, reason=reason)

    day = None if disabled else occurrence_day(rule, tz, now)
    if day is None and marker is None:
        return hold("idle", "Nessuna variazione da ripristinare.")
    if not fresh:
        return hold("blocked", "Verifica lo stato e la spesa di oggi prima di procedere.")
    if (
        not spent.is_finite() or spent < 0 or not max_daily_spend.is_finite()
        or not MIN_BID <= max_daily_spend <= 100000
    ):
        return hold("blocked", "Spesa o limite giornaliero non valido.")
    try:
        target = planned_value(rule, baseline, max_bid)
        if rule.action == "bid":
            baseline = f"{_bid(baseline):.2f}"
            current = f"{_bid(current):.2f}"
    except ValueError as exc:
        return hold("blocked", str(exc))

    def affordable(value: str) -> bool:
        # Starting or restoring an increase needs headroom for at least one
        # click. Campaign-level enablement uses the full approved bid ceiling.
        if value == "PAUSED":
            return True
        click = max_bid if value == "ENABLED" else _bid(value)
        return spent + click <= max_daily_spend

    if marker is not None:
        local = _utc(now).astimezone(_zone(tz))
        if (
            marker.before != baseline or marker.after != target
            or marker.day.weekday() not in rule.weekdays or marker.day > local.date()
            or (marker.day == local.date() and local.hour < rule.start_hour)
        ):
            return hold("conflict", "La modifica registrata non corrisponde alla regola approvata.")
        if current != marker.after:
            return hold("conflict", "Valore modificato altrove. Ripristino automatico sospeso.")
        increases = rule.action == "resume" or rule.percent > 0
        exhausted = increases and not affordable(target)
        if day == marker.day and not exhausted:
            return hold("idle", "Regola già applicata in questa fascia.")
        if not increases and not affordable(marker.before):
            return hold("blocked", "Spesa residua insufficiente. Ripristino in attesa.")
        reason = "Ripristino del valore precedente."
        if exhausted and day == marker.day:
            reason = "Spesa residua insufficiente. Ripristino anticipato."
        return Transition(kind="restore", value=marker.before, reason=reason)

    if current != baseline:
        return hold("conflict", "Valore iniziale cambiato. Rivedi la regola.")
    if not ready:
        return hold("blocked", "Dati Ads insufficienti per avviare la regola.")
    if not affordable(target) or not affordable(baseline):
        return hold("blocked", "Spesa giornaliera residua insufficiente.")
    return Transition(
        kind="apply", value=target, marker=Marker(day=day, before=baseline, after=target),
        reason="Inizio della fascia approvata.",
    )
