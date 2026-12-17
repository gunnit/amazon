"""An approval can only change a bounded local projection. Never rewrite its source."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from . import daypart
from .intake import Evidence
from .optimizer import Identifier, MIN_CLICKS, MIN_SPEND, Policy, Snapshot, blocker, enough_volume, optimize

PREVIEW_TTL = timedelta(minutes=5)
RULE_LIFETIME = timedelta(days=7)
DAILY_LIMIT = 3
WEEKDAYS = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SettingsChange(Input):
    revision: int = Field(strict=True, ge=0)
    policy: Policy


class Window(daypart.Rule):
    keyword_id: Identifier | None = None


class RequestChange(SettingsChange):
    kind: Literal["bid", "rule", "disable"]
    keyword_id: Identifier | None = None
    rule: Window | None = None


class Bid(Input):
    event: UUID
    before: Decimal
    after: Decimal


class Schedule(Input):
    rule: Window
    event: UUID
    approver: UUID
    until: datetime
    baseline: str
    automatic: bool = False
    marker: daypart.Marker | None = None
    last_day: date | None = None
    warning: str | None = None


class State(Input):
    policy: Policy = Policy(metric="roas", goal=4, max_bid="1.50", max_daily_spend=50)
    bids: dict[str, Bid] = Field(default_factory=dict)
    schedule: Schedule | None = None
    recent: list[datetime] = Field(default_factory=list)

    def limit(self, now: datetime) -> bool:
        return sum(now - t < timedelta(days=1) for t in self.recent) >= DAILY_LIMIT

    def undoable(self) -> set[UUID]:
        if self.schedule:
            return {self.schedule.event}
        return {bid.event for bid in self.bids.values()}

    def discard(self, event: UUID) -> None:
        if event not in self.undoable():
            raise ValueError("Modifica già superata o non reversibile.")
        # Discard only the matching overlay. Never copy old values onto the Ads source.
        if self.schedule:
            self.schedule = None
        else:
            self.bids = {k: v for k, v in self.bids.items() if v.event != event}


def format_value(value: str) -> str:
    if value in ("ENABLED", "PAUSED"):
        return "attiva" if value == "ENABLED" else "in pausa"
    return f"{Decimal(value):.2f} €".replace(".", ",")


class Review:
    def __init__(self, state: State, evidence: Evidence | None, now: datetime, demo: bool):
        self.state, self.now = state, now
        self.targets: dict[str, Snapshot] = {}
        self.hours = []
        self.problems = []
        self.hour_error = None
        if not evidence:
            self.problems.append(
                "Importa i report Ads di targeting e prodotti con ID di gruppo e parola chiave, "
                "un solo ASIN per gruppo, offerte e spesa aggiornate. I totali giornalieri non bastano."
            )
            return
        schedule = state.schedule
        for item in evidence.targets:
            key = item.keyword_id
            changes = {}
            if key in state.bids:
                changes["bid"] = state.bids[key].after
            if schedule and schedule.marker:
                if schedule.rule.action != "bid":
                    changes["campaign_state"] = schedule.marker.after
                elif schedule.rule.keyword_id == key:
                    changes["bid"] = Decimal(schedule.marker.after)
            target = item.model_copy(update=changes)
            self.targets[key] = target
            error = blocker(target, state.policy, now, allow_paused=True)
            if error and error not in self.problems:
                self.problems.append(error)
        if schedule and schedule.warning:
            self.problems.append(schedule.warning)
        try:
            self.hours = daypart.hourly(evidence.hours, self.first.timezone, now, "fixture" if demo else "ads")
        except ValueError as exc:
            self.hour_error = str(exc)

    @property
    def first(self) -> Snapshot:
        return next(iter(self.targets.values()))

    def proposal(self, target: Snapshot) -> dict:
        decision = optimize(target, self.state.policy, self.now)
        reason = None
        if self.state.schedule:
            reason = "Disattiva prima la regola oraria."
        elif target.keyword_id in self.state.bids:
            reason = "Offerta già modificata nella prova. Annullala o aggiorna i dati."
        elif self.state.limit(self.now):
            reason = "Limite di tre offerte in 24 ore raggiunto."
        return dict(
            keyword_id=target.keyword_id, keyword=target.keyword, ad_group_id=target.ad_group_id,
            match_type=target.match_type, asin=target.asin, bid=target.bid,
            proposed_bid=None if reason or self.problems else decision.proposed_bid,
            reason=reason or decision.reason,
            # Only validated snapshots reach this view. A paused campaign can still
            # have attributed sales even though new bids are blocked.
            clicks=sum(d.clicks for d in target.history),
            spend=sum(d.spend for d in target.history), sales=sum(d.sales for d in target.history),
        )

    def plan(self, change: RequestChange, *, automatic: bool = False) -> dict:
        if change.policy != self.state.policy:
            raise ValueError("Salva prima obiettivo e limiti.")
        if (change.kind == "bid") != bool(change.keyword_id) or (change.kind == "rule") != bool(change.rule):
            raise ValueError("Azione o destinatario non valido.")
        if change.kind == "disable":
            if not self.state.schedule:
                raise ValueError("Nessuna regola da disattivare.")
            return dict(description="Disattiva la regola e rimuovi il suo effetto dalla prova.",
                        approval=str(self.state.schedule.event))
        if self.state.schedule:
            raise ValueError("Disattiva prima la regola esistente.")
        if self.problems:
            raise ValueError(self.problems[0])
        if change.kind == "bid":
            target = self.targets.get(change.keyword_id)
            if not target:
                raise ValueError("Parola chiave non presente in questa campagna.")
            proposal = self.proposal(target)
            bid = proposal["proposed_bid"]
            if bid is None:
                raise ValueError(proposal["reason"])
            return dict(
                before=str(target.bid), after=str(bid),
                description=f"{target.keyword} ({target.match_type}, {target.asin}, ID {target.keyword_id}) "
                            f"da {format_value(str(target.bid))} a {format_value(str(bid))}. {proposal['reason']}",
            )

        rule = change.rule
        if not self.hours:
            raise ValueError(self.hour_error)
        if (rule.action == "bid") != bool(rule.keyword_id):
            raise ValueError("Indica la parola chiave solo per le offerte.")
        target = self.targets.get(rule.keyword_id) if rule.keyword_id else self.first
        if not target or (rule.action == "bid" and target.campaign_state != "ENABLED"):
            raise ValueError("La parola chiave non è disponibile in una campagna attiva.")
        if rule.keyword_id in self.state.bids:
            raise ValueError("Annulla prima la modifica all’offerta per questa parola chiave.")
        if rule.keyword_id and not enough_volume(target):
            raise ValueError(f"Servono almeno {MIN_CLICKS} clic e {MIN_SPEND} € per variare questa offerta.")
        baseline = f"{target.bid:.2f}" if rule.keyword_id else target.campaign_state
        value = daypart.planned_value(rule, baseline, self.state.policy.max_bid)
        # Both endpoints must be affordable, including the later restore.
        reserve = max(target.bid, Decimal(value)) if rule.keyword_id else self.state.policy.max_bid
        if target.daily_spend + reserve > self.state.policy.max_daily_spend:
            raise ValueError("Spesa residua insufficiente per la regola e il ripristino.")
        subject = f"{target.keyword} ({target.asin}, ID {target.keyword_id})" if rule.keyword_id else "Campagna"
        days = ", ".join(WEEKDAYS[d] for d in sorted(rule.weekdays))
        timing = ("Per 7 giorni, con ripristino a fine fascia se i controlli lo consentono."
                  if automatic else "Verifica solo all’approvazione. Nessun ripristino automatico.")
        return dict(
            baseline=baseline, value=value, automatic=automatic,
            description=f"{subject} da {format_value(baseline)} a {format_value(value)}. "
                        f"{days}, {rule.start_hour:02}:00–{rule.end_hour:02}:00 ({target.timezone}). {timing}",
        )

    def apply(self, change: RequestChange, plan: dict, event: UUID, actor: UUID) -> None:
        if change.kind == "bid":
            self.state.bids[change.keyword_id] = Bid(event=event, before=plan["before"], after=plan["after"])
            self.state.recent = [*self.state.recent[-2:], self.now]
        elif change.kind == "rule":
            self.state.schedule = Schedule(
                rule=change.rule, baseline=plan["baseline"], approver=actor,
                until=self.now + RULE_LIFETIME, event=event, automatic=plan["automatic"],
            )
        else:
            self.state.schedule = None

    def tick(self) -> str | None:
        """Evaluate at approval and on each scheduled tick under the same row lock."""
        schedule = self.state.schedule
        if not schedule:
            return None
        if self.now >= schedule.until:
            self.state.schedule = None
            return "Regola scaduta. Effetti della fascia rimossi dalla prova."
        rule = schedule.rule
        if not self.targets or (rule.keyword_id and rule.keyword_id not in self.targets):
            return self._warn("Identità della campagna o della parola chiave non verificata.")
        target = self.targets[rule.keyword_id] if rule.keyword_id else self.first
        today = self.now.astimezone(ZoneInfo(target.timezone)).date()
        if not schedule.marker and schedule.last_day and schedule.last_day == daypart.occurrence_day(
            rule, target.timezone, self.now
        ):
            return None
        now_utc = self.now.astimezone(timezone.utc)
        fresh = (
            timedelta(0) <= now_utc - target.state_at.astimezone(timezone.utc) <= timedelta(minutes=15)
            and target.state_at.astimezone(ZoneInfo(target.timezone)).date() == today
        )
        result = daypart.transition(
            rule, target.timezone, self.now, marker=schedule.marker, baseline=schedule.baseline,
            current=f"{target.bid:.2f}" if rule.keyword_id else target.campaign_state,
            ready=bool(self.hours) and (not rule.keyword_id or enough_volume(target)) and not any(
                blocker(t, self.state.policy, self.now, allow_paused=rule.action == "resume")
                for t in self.targets.values()
            ), fresh=fresh, spent=target.daily_spend,
            max_bid=self.state.policy.max_bid, max_daily_spend=self.state.policy.max_daily_spend,
        )
        if result.kind in ("blocked", "conflict"):
            return self._warn(result.reason)
        if result.kind == "idle":
            if schedule.warning:
                schedule.warning = None
                return "Regola in attesa della prossima variazione."
            return None
        schedule.marker = result.marker
        if result.marker:
            schedule.last_day = result.marker.day
        schedule.warning = None
        return f"{result.reason} Valore nella prova {format_value(result.value)}."

    def _warn(self, problem: str) -> str | None:
        if self.state.schedule.warning == problem:
            return None
        self.state.schedule.warning = problem
        return problem
