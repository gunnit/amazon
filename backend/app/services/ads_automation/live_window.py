"""Time and spend checks for one approved occurrence. No persistence or I/O.

Freeze the slot at preview. Re-evaluating the weekly rule after approval could
silently authorize another occurrence. The caller verifies permission, current
state, identity, freshness and the durable application/restore receipt.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator, model_validator

from .daypart import CENT, HOUR, MIN_BID, WEEK, occurrence_day
from .review import Window

MIN_REMAINING = timedelta(minutes=5)


def _utc(moment: datetime) -> datetime:
    if moment.utcoffset() is None:
        raise ValueError("Orario senza fuso.")
    return moment.astimezone(timezone.utc)


class Slot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    start: AwareDatetime
    end: AwareDatetime
    local_day: date

    @field_validator("start", "end")
    @classmethod
    def whole_utc_hour(cls, value: datetime) -> datetime:
        point = _utc(value)
        if point.minute or point.second or point.microsecond:
            raise ValueError("La fascia deve coincidere con ore Ads intere.")
        return point

    @model_validator(mode="after")
    def bounded(self) -> Slot:
        if not HOUR <= self.end - self.start <= 24 * HOUR:
            raise ValueError("Durata della fascia non valida.")
        if abs((self.local_day - self.start.date()).days) > 1:
            raise ValueError("Data locale della fascia non valida.")
        return self


def window(rule: Window, tz: str, now: datetime) -> Slot:
    """Return the active slot, or the next one finishing within seven days.

    Walk real UTC hours as in the Ads feed. A skipped local hour has no slot,
    and both folds of a repeated hour share the same local start date. Reject
    zones whose local hours do not align with the available UTC buckets.
    """
    now = _utc(now)
    try:
        zone = ZoneInfo(tz)
    except (ValueError, TypeError, ZoneInfoNotFoundError, OSError) as exc:
        raise ValueError("Fuso orario della campagna non valido.") from exc

    def day(point: datetime) -> date | None:
        local = point.astimezone(zone)
        if local.minute or local.second:
            raise ValueError("Le ore Ads non coincidono con le ore locali.")
        return occurrence_day(rule, tz, point)

    hour = now.replace(minute=0, second=0, microsecond=0)
    for offset in range(WEEK + 1):
        start = hour + offset * HOUR
        local_day = day(start)
        if local_day is None:
            continue
        # A late approval still refers to the same original start and end.
        end = start + HOUR
        while day(start - HOUR) == local_day:
            start -= HOUR
        while day(end) == local_day:
            end += HOUR
        if end <= now + WEEK * HOUR:
            return Slot(start=start, end=end, local_day=local_day)
        break
    raise ValueError("Nessuna fascia completa nei prossimi sette giorni.")


def _valid_cap(value: Decimal, upper: int | Decimal) -> bool:
    return (
        isinstance(value, Decimal) and value.is_finite()
        and MIN_BID <= value <= upper and value == value.quantize(CENT)
    )


def _exposure(before: str, after: str, max_bid: Decimal) -> tuple[Decimal, Decimal] | None:
    """One click of headroom at either endpoint, including a future resume."""
    if not isinstance(before, str) or not isinstance(after, str):
        return None
    if (before, after) == ("ENABLED", "PAUSED"):
        return max_bid, Decimal(0)
    if (before, after) == ("PAUSED", "ENABLED"):
        return Decimal(0), max_bid
    try:
        old, new = Decimal(before), Decimal(after)
    except (ArithmeticError, ValueError, TypeError):
        return None
    if not _valid_cap(old, max_bid) or not _valid_cap(new, max_bid):
        return None
    if old == new or abs(new - old) > old * Decimal("0.15"):
        return None
    return old, new


def due(
    slot: Slot,
    now: datetime,
    *,
    applied: bool,
    spent: Decimal,
    max_spend: Decimal,
    max_bid: Decimal,
    before: str,
    after: str,
    undo: bool = False,
) -> Literal["apply", "restore", "wait", "expired", "blocked"]:
    """Decide timing only. A terminal receipt must never be resubmitted here."""
    now = _utc(now)
    if type(applied) is not bool or type(undo) is not bool:
        return "blocked"
    if not applied and (undo or slot.end - now < MIN_REMAINING):
        return "expired"
    if now < slot.start:
        return "blocked" if applied else "wait"
    if (
        not _valid_cap(max_bid, 100) or not _valid_cap(max_spend, 100000)
        or not isinstance(spent, Decimal) or not spent.is_finite() or not 0 <= spent < 10**18
    ):
        return "blocked"
    values = _exposure(before, after, max_bid)
    if values is None:
        return "blocked"
    old, new = values
    remaining = max_spend - spent
    if not applied:
        return "apply" if remaining >= max(old, new) else "blocked"
    # Undo an increase early when room for even one more click is gone.
    # A decrease or pause may never automatically revert into excess spend.
    if new > old and remaining < new:
        return "restore"
    if not undo and now < slot.end:
        return "wait"
    return "restore" if remaining >= old else "blocked"
