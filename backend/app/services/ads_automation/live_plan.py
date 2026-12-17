"""Cross-check a signed collector export against the current Sponsored Products entities."""
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime

from . import daypart
from .intake import Evidence
from .live_authority import Attestation, Grant, Input, MAX_AGE, Stop, require
from .live_window import Slot, due, window
from .provider import Current, Usage
from .review import PREVIEW_TTL, RequestChange, Review, State, format_value

GRACE = timedelta(hours=1)


class Intent(Input):
    id: UUID
    actor: UUID
    grant: str
    receipt: str
    change: RequestChange
    created: AwareDatetime
    slot: Slot | None
    keyword_id: str | None
    before: str
    after: str
    version: str
    budget: Decimal
    reason: str

    @property
    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def expires(self):
        return self.created + PREVIEW_TTL


class Job(Input):
    intent: Intent
    status: Literal[
        "preview", "armed", "sending", "applied", "reverting", "restored",
        "expired", "cancelled", "uncertain", "rejected",
    ] = "preview"
    applied_at: AwareDatetime | None = None
    applied_version: str | None = None
    warning: str | None = None
    held_receipt: str | None = None

    def replaceable(self, now: datetime) -> bool:
        return self.status in {"preview", "expired", "rejected", "restored", "cancelled"} or (
            self.status == "applied" and not self.intent.slot and self.applied_at is not None
            and now - self.applied_at > timedelta(days=1)
        )


def inventory(groups):
    return {
        (g.ad_group_id, tuple(g.advertised_asins), k.keyword_id, k.keyword, k.match_type): k.bid
        for g in groups for k in g.keywords
    }


def matches(current: Current, state: str, bids: dict, key: str | None, value: str):
    if key:
        bids = {identity: Decimal(value) if identity[2] == key else price for identity, price in bids.items()}
        require(any(identity[2] == key for identity in bids))
    else:
        state = value
    require(current.state == state and inventory(current.groups) == bids,
            "Stato, offerte o inventario Amazon diversi da quelli autorizzati.")


def checked_spend(data: Attestation, budget: Decimal, usage: Usage, now: datetime) -> Decimal:
    b = data.export.bundle
    zone = ZoneInfo(b.timezone)
    for timestamp in (usage.at, b.state_at):
        require(timedelta(0) <= now - timestamp <= MAX_AGE and
                timestamp.astimezone(zone).date() == now.astimezone(zone).date(),
                "Spesa o stato non aggiornati.")
    require(budget > 0 and budget == usage.daily_budget
            and usage.percent.is_finite() and usage.percent >= 0, "Budget non verificabile.")
    # Usage is an estimate. Never replace a higher signed spend observation with it.
    return max(b.daily_spend, usage.daily_budget * usage.percent / 100)


def calculate(data: Attestation, evidence: Evidence, grant: Grant, change: RequestChange,
              now: datetime, current: Current, usage: Usage, receipt: str) -> Intent:
    grant.check(change, now)
    b = data.export.bundle
    spent = checked_spend(data, current.daily_budget, usage, now)
    require(current.state == b.campaign_state and inventory(current.groups) == inventory(b.groups),
            "Inventario, offerte o stato cambiati su Amazon.")
    require(bool(current.version), "Versione Amazon mancante.")
    try:
        # Never pass a bid overlay, uploaded review, simulation token or client-supplied price.
        view = Review(State(policy=change.policy), evidence, now, demo=False)
        plan = view.plan(change)
        slot = window(change.rule, b.timezone, now) if change.rule else None
    except ValueError as exc:
        raise Stop(str(exc)) from exc

    key = change.rule.keyword_id if slot else change.keyword_id
    before, after = (plan["baseline"], plan["value"]) if slot else (plan["before"], plan["after"])
    policy = change.policy
    # Amazon can spend up to twice an average daily budget. Reserve the full amount.
    require(current.daily_budget * 2 <= policy.max_daily_spend,
            "Il doppio del budget giornaliero supera il limite autorizzato.")
    require(spent + policy.max_bid <= min(current.daily_budget, policy.max_daily_spend),
            "Spesa residua insufficiente.")
    reason = plan["description"]
    if slot:
        require(grant.expires > slot.end + GRACE, "Autorizzazione troppo breve per il ripristino.")
        require(due(slot, now, applied=False, spent=spent, max_spend=current.daily_budget,
                    max_bid=policy.max_bid, before=before, after=after) in {"wait", "apply"},
                "Fascia non più disponibile.")
        target = view.targets.get(key)
        subject = f"{target.keyword} ({target.asin}, ID {key})" if target else f"Campagna {b.campaign_id}"
        zone = ZoneInfo(b.timezone)
        reason = (
            f"{subject} da {format_value(before)} a {format_value(after)}. "
            f"Una sola fascia dal {slot.start.astimezone(zone):%d/%m/%Y %H:%M} "
            f"al {slot.end.astimezone(zone):%d/%m/%Y %H:%M} ({b.timezone}). "
            "Ripristino condizionato allo stato Amazon e alla spesa."
        )
    else:
        require(grant.expires > now + timedelta(days=1), "Autorizzazione troppo breve per il ripristino.")
    return Intent(
        id=uuid4(), actor=grant.user_id, grant=grant.digest, receipt=receipt, change=change, created=now,
        slot=slot, keyword_id=key, before=before, after=after, version=current.version,
        budget=current.daily_budget, reason=reason,
    )


def preflight(intent: Intent, data: Attestation, evidence: Evidence, grant: Grant,
              now: datetime, current: Current, usage: Usage, *, restore: bool, job: Job,
              undo: bool) -> str:
    grant.check(intent.change, now)
    require(grant.digest == intent.grant and grant.user_id == intent.actor)
    require(current.version == (job.applied_version if restore else intent.version)
            and current.daily_budget == intent.budget, "Versione o budget Amazon cambiati.")
    b = data.export.bundle
    policy = intent.change.policy
    spent = checked_spend(data, current.daily_budget, usage, now)
    if intent.slot:
        if restore:
            require(now <= intent.slot.end + (timedelta(days=1) if undo else GRACE),
                    "Finestra di ripristino scaduta.")
        try:
            daypart.hourly(evidence.hours, b.timezone, now, "ads")
        except ValueError as exc:
            raise Stop(str(exc)) from exc
        action = due(intent.slot, now, applied=restore, spent=spent,
                     max_spend=intent.budget, max_bid=policy.max_bid,
                     before=intent.before, after=intent.after, undo=undo)
        require(action != "blocked", "Spesa o fascia non idonea.")
        if action in ("wait", "expired"):
            return action

    if restore:
        require(job.applied_at and job.applied_at <= now)
        matches(current, b.campaign_state, inventory(b.groups), intent.keyword_id, intent.after)
        if b.state_at >= job.applied_at:
            require(current.state == b.campaign_state and inventory(current.groups) == inventory(b.groups),
                    "Il nuovo rilevamento non corrisponde alla modifica registrata.")
        if not intent.slot:
            require(undo and now - job.applied_at <= timedelta(days=1), "Ripristino scaduto.")
            if Decimal(intent.before) > Decimal(intent.after):
                require(spent + Decimal(intent.before) <= intent.budget, "Spesa residua insufficiente.")
        return "restore"

    require(intent.slot or intent.created <= now < intent.expires, "Anteprima scaduta.")
    updated = calculate(data, evidence, grant, intent.change, now, current, usage, intent.receipt)
    require((updated.before, updated.after, updated.slot, updated.keyword_id) ==
            (intent.before, intent.after, intent.slot, intent.keyword_id), "Proposta non più valida.")
    return "apply"


def readback(previous: Current, observed: Current, intent: Intent, campaign_id: str, value: str):
    matches(observed, previous.state, inventory(previous.groups), intent.keyword_id, value)
    key = f"keyword:{intent.keyword_id}" if intent.keyword_id else f"campaign:{campaign_id}"
    require(observed.daily_budget == previous.daily_budget and observed.version
            and observed.version != previous.version and key in observed.updated and key in previous.updated
            and observed.updated.keys() == previous.updated.keys()
            and all(stamp == previous.updated[k] for k, stamp in observed.updated.items() if k != key)
            and observed.updated[key] > previous.updated[key], "Rilettura Amazon non confermata.")
