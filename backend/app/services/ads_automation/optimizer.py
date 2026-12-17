"""Conservative Sponsored Products keyword proposals. No provider or database I/O.

The trusted report adapter scopes a snapshot to an account/profile, checks that
the keyword and group are enabled, and resolves a *single* advertised ASIN in
the group for the entire window. Never infer this join from a campaign total,
keyword text alone, a purchased ASIN or retail orders.
"""
from datetime import date as Date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

HISTORY_DAYS = 14
MIN_CLICKS = 30
MIN_SPEND = Decimal("5")
MIN_BID = Decimal("0.02")
CENT = Decimal("0.01")
MAX_STEP = Decimal("0.10")
DEADBAND = Decimal("0.10")

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_:.-]{1,100}$")]
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Policy(_Record):
    metric: Literal["roas", "acos"]
    goal: Decimal = Field(gt=0, le=1000, decimal_places=2)
    max_bid: Decimal = Field(ge=MIN_BID, le=100, decimal_places=2)
    max_daily_spend: Decimal = Field(ge=MIN_BID, le=100000, decimal_places=2)


class _Target(_Record):
    campaign_id: Identifier
    ad_group_id: Identifier
    keyword_id: Identifier
    keyword: str = Field(min_length=1, max_length=255, pattern=r"\S")
    match_type: Literal["BROAD", "PHRASE", "EXACT"]
    asin: str = Field(pattern=r"^[A-Z0-9]{10}$")


class Day(_Target):
    date: Date
    clicks: int = Field(strict=True, ge=0, le=10**9)
    spend: Amount
    sales: Amount
    attribution_days: Literal[7, 14]


class Snapshot(_Target):
    account_id: Identifier
    profile_id: Identifier
    account_type: Literal["seller", "vendor"]
    timezone: str
    currency: str
    bid: Money
    campaign_state: str
    daily_spend: Amount
    state_at: AwareDatetime
    report_at: AwareDatetime
    history: list[Day]


class Decision(_Record):
    proposed_bid: Decimal | None = None
    reason: str
    clicks: int = 0
    spend: Decimal = Decimal(0)
    sales: Decimal = Decimal(0)


def attribution_days(account_type: str) -> int:
    """Keep the same Sponsored Products windows as console_sales."""
    if account_type not in {"vendor", "seller"}:
        raise ValueError("Tipo di account non supportato.")
    return 14 if account_type == "vendor" else 7


def history_period(today: Date, account_type: str) -> tuple[Date, Date]:
    # The whole D+7 (or D+14) local day must have closed for a click on day D.
    end = today - timedelta(days=attribution_days(account_type) + 1)
    return end - timedelta(days=HISTORY_DAYS - 1), end


def blocker(
    snapshot: Snapshot, policy: Policy, now: datetime, *, allow_paused: bool = False
) -> str | None:
    """Recheck at preview and approval, including the local reporting boundary."""
    if now.utcoffset() is None:
        return "Orario di verifica senza fuso."
    try:
        zone = ZoneInfo(snapshot.timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return "Fuso orario della campagna non valido."
    if snapshot.currency != "EUR":
        return "Sono ammesse solo campagne in euro."
    if snapshot.campaign_state != "ENABLED" and not (
        allow_paused and snapshot.campaign_state == "PAUSED"
    ):
        return "Stato della campagna non idoneo."

    today = now.astimezone(zone).date()
    for timestamp, lifetime, message in (
        (snapshot.state_at, timedelta(minutes=15), "Offerta e spesa da aggiornare entro 15 minuti."),
        (snapshot.report_at, timedelta(hours=24), "Aggiorna il report Ads di oggi."),
    ):
        age = now.astimezone(timezone.utc) - timestamp.astimezone(timezone.utc)
        if not timedelta(0) <= age <= lifetime or timestamp.astimezone(zone).date() != today:
            return message

    if not MIN_BID <= snapshot.bid <= policy.max_bid:
        return "L’offerta attuale è fuori dai limiti."
    if snapshot.daily_spend >= policy.max_daily_spend:
        return "Limite di spesa giornaliera raggiunto."

    start, _ = history_period(today, snapshot.account_type)
    expected = {start + timedelta(days=n) for n in range(HISTORY_DAYS)}
    if len(snapshot.history) != HISTORY_DAYS or {d.date for d in snapshot.history} != expected:
        return "Servono 14 giorni consecutivi con attribuzione conclusa, senza duplicati."
    attribution = attribution_days(snapshot.account_type)
    for day in snapshot.history:
        if any(getattr(day, key) != getattr(snapshot, key) for key in _Target.model_fields):
            return "Campagna, gruppo, parola chiave o ASIN non coerenti con lo storico."
        if day.attribution_days != attribution:
            return f"Servono vendite Ads con attribuzione a {attribution} giorni."
        if not day.clicks and (day.spend or day.sales):
            return "Spesa o vendite attribuite senza clic per questa parola chiave."
    return None


def _number(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",")


def enough_volume(snapshot: Snapshot) -> bool:
    return (sum(d.clicks for d in snapshot.history) >= MIN_CLICKS
            and sum(d.spend for d in snapshot.history) >= MIN_SPEND)


def optimize(snapshot: Snapshot, policy: Policy, now: datetime) -> Decision:
    """Compare attributed totals with the objective, never average daily ratios."""
    problem = blocker(snapshot, policy, now)
    if problem:
        return Decision(reason=problem)

    clicks = sum(day.clicks for day in snapshot.history)
    spend = sum((day.spend for day in snapshot.history), Decimal(0))
    sales = sum((day.sales for day in snapshot.history), Decimal(0))

    def result(reason: str, bid: Decimal | None = None) -> Decision:
        return Decision(proposed_bid=bid, reason=reason, clicks=clicks, spend=spend, sales=sales)

    if not enough_volume(snapshot):
        return result(f"Servono almeno {MIN_CLICKS} clic e {MIN_SPEND} € di spesa in 14 giorni.")

    # Normalise both objectives to achieved/required ROAS. ACoS is in percent.
    if policy.metric == "roas":
        ratio = sales / (spend * policy.goal)
        comparison = f"ROAS {_number(sales / spend)} su obiettivo {_number(policy.goal)}"
    else:
        ratio = sales * policy.goal / (spend * 100)
        comparison = (
            f"ACoS {_number(100 * spend / sales)}% su obiettivo {_number(policy.goal)}%"
            if sales else "Nessuna vendita attribuita"
        )
    evidence = f"{comparison} con {clicks} clic."
    gap = ratio - 1
    if abs(gap) <= DEADBAND:
        return result(f"{evidence} Risultato vicino all’obiettivo.")

    # Half the relative gap at 100+ clicks, damped further for smaller samples.
    # Floor the absolute delta before adding/subtracting so rounding cannot
    # move a low bid more than 10% in either direction.
    fraction = min(MAX_STEP, abs(gap) * min(clicks, 100) / 200)
    delta = (snapshot.bid * fraction).quantize(CENT, rounding=ROUND_DOWN)
    if gap > 0:
        proposed = min(snapshot.bid + delta, policy.max_bid)
    else:
        proposed = max(snapshot.bid - delta, MIN_BID)
    if proposed == snapshot.bid:
        return result(f"{evidence} Nessuna variazione possibile entro i limiti.")
    if snapshot.daily_spend + proposed > policy.max_daily_spend:
        return result(f"{evidence} Spesa residua insufficiente per l’offerta.")
    action = "Aumento proposto" if gap > 0 else "Riduzione proposta"
    return result(f"{evidence} {action} di {_number(abs(proposed - snapshot.bid))} €.", proposed)
