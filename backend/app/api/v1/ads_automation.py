"""Admin-reviewed, strictly local projections. No route accepts an execution mode."""
from datetime import datetime, timezone
from decimal import Decimal
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from app.api.deps import CurrentUser, DbSession
from app.config import settings
from app.models.advertising import AdvertisingCampaign
from app.services.ads_automation.intake import EXAMPLES, Export, validate_export
from app.services.ads_automation.review import Input, PREVIEW_TTL, RequestChange, SettingsChange
from app.services.ads_automation.store import Journal, authorize, campaigns, load


def enabled():
    if not settings.ADS_AUTOMATION_REVIEW:
        raise HTTPException(404, "Automazioni Ads non attive.")


router = APIRouter(dependencies=[Depends(enabled)])
MAX_BYTES = 5 * 1024 * 1024


class Approval(Input):
    token: UUID


class Undo(Input):
    id: UUID


def clock():
    return datetime.now(timezone.utc)


async def access(db, account_id, user, write):
    account, admin = await authorize(db, account_id, user.id, lock=write)
    if not account:
        raise HTTPException(404, "Account non disponibile.")
    if write and not admin:
        raise HTTPException(403, "Serve un amministratore dell’organizzazione.")
    return account, admin


@router.get("/{account_id}")
async def index(account_id: UUID, db: DbSession, user: CurrentUser, demo: bool = False):
    _, admin = await access(db, account_id, user, False)
    if demo:
        items = [dict(id=k, name=v) for k, v in EXAMPLES.items()]
    else:
        rows = await db.scalars(campaigns(account_id).order_by(
            AdvertisingCampaign.campaign_name, AdvertisingCampaign.campaign_id,
        ))
        items = [dict(id=c.campaign_id, name=c.campaign_name or c.campaign_id) for c in rows]
    return dict(can_approve=admin, demo=demo, campaigns=items)


class Context:
    def __init__(self, account, admin, name, journal, scheduler):
        self.account, self.admin, self.name, self.j = account, admin, name, journal
        self.scheduler = scheduler

    def check(self, revision):
        if self.j.row.revision != revision:
            raise HTTPException(409, "La campagna è cambiata. Aggiorna i dati e ripeti l’anteprima.")

    def plan(self, change):
        self.check(change.revision)
        try:
            return self.j.evaluate().plan(change, automatic=self.scheduler)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    async def detail(self):
        view = self.j.evaluate()
        first = view.first if view.targets else None
        schedule = self.j.state.schedule
        if not self.j.row.demo and not self.account.advertising_profile_id:
            view.problems.insert(0, "Collega il profilo Amazon Ads di questo account.")
        return dict(
            id=self.j.row.campaign_id, name=self.name, demo=self.j.row.demo, can_approve=self.admin,
            scheduler_enabled=self.scheduler and (schedule is None or schedule.automatic),
            revision=self.j.row.revision, policy=self.j.state.policy.model_dump(),
            blockers=view.problems, targets=[view.proposal(t) for t in view.targets.values()],
            timezone=first.timezone if first else "UTC", currency="EUR",
            campaign_state=first.campaign_state if first else None,
            daily_spend=first.daily_spend if first else None, as_of=first.state_at if first else None,
            period=dict(
                start=first.history[0].date, end=first.history[-1].date,
                attribution_days=first.history[0].attribution_days,
            ) if first else None,
            hours=[bucket.model_dump() for bucket in view.hours], hour_error=view.hour_error,
            rule=schedule.rule.model_dump() if schedule else None,
            history=await self.j.history(self.admin),
        )


async def context(
    request: Request, account_id: UUID, campaign_id: str,
    db: DbSession, user: CurrentUser, demo: bool = False,
):
    write = request.method == "POST"
    account, admin = await access(db, account_id, user, write)
    if demo:
        name = EXAMPLES.get(campaign_id)
    else:
        query = campaigns(account_id).where(AdvertisingCampaign.campaign_id == campaign_id)
        campaign = await db.scalar(query.with_for_update() if write else query)
        name = (campaign.campaign_name or campaign_id) if campaign else None
    if not name:
        raise HTTPException(404, "Campagna Sponsored Products non disponibile.")
    row = await load(db, account, campaign_id, demo, write=write)
    scheduler = getattr(request.app.state, "scheduler", None)
    return Context(account, admin, name, Journal(db, row, clock(), user),
                   bool(scheduler and scheduler.running and scheduler.get_job("ads-review")))


@router.get("/{account_id}/{campaign_id}")
async def detail(ctx: Context = Depends(context)):
    return await ctx.detail()


@router.get("/{account_id}/{campaign_id}/schema")
async def schema(ctx: Context = Depends(context)):
    if not ctx.admin or ctx.j.row.demo:
        raise HTTPException(403, "Importazione non disponibile.")
    return Export.model_json_schema()


@router.post("/{account_id}/{campaign_id}/evidence")
async def evidence(request: Request, revision: int, ctx: Context = Depends(context)):
    j, account = ctx.j, ctx.account
    if j.row.demo or not account.advertising_profile_id:
        raise HTTPException(409, "Seleziona una campagna con profilo Ads collegato.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Il file supera 5 MiB.")
        raw.extend(chunk)
    try:
        # Keep provider decimal amounts exact and never round large integer IDs.
        data = Export.model_validate(json.loads(raw, parse_float=Decimal))
        b = data.bundle
        if (b.account_id, b.profile_id, b.marketplace_id, b.account_type, b.campaign_id) != (
            str(account.id), account.advertising_profile_id, account.marketplace_id,
            account.account_type.value, j.row.campaign_id,
        ):
            raise HTTPException(409, "Account, profilo, mercato o campagna non corrispondenti.")
        j.now = clock()
        verified = validate_export(data, j.now)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors()[0]["loc"]))
        raise HTTPException(422, f"Verifica il campo dell’esportazione Ads «{field}».") from exc
    except (json.JSONDecodeError, UnicodeError, RecursionError, OverflowError) as exc:
        raise HTTPException(422, "File JSON non valido.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if j.evidence == verified:
        return await ctx.detail()
    ctx.check(revision)
    if j.evidence and verified.targets[0].state_at <= j.evidence.targets[0].state_at:
        raise HTTPException(409, "Importa un rilevamento più recente.")
    if j.state.schedule and (
        not verified.hours or not j.evidence or verified.inventory() != j.evidence.inventory()
    ):
        raise HTTPException(409, "Stato, offerte o inventario cambiati o dati orari assenti. "
                                "Disattiva la regola e verifica di nuovo la campagna.")
    j.evidence = verified
    j.row.evidence = verified.model_dump(mode="json")
    if not j.state.schedule:
        j.state.bids.clear()
    outcome = "Regola conservata." if j.state.schedule else "Offerte di prova azzerate."
    j.record("import", f"Dati Ads importati per {len(verified.targets)} parole chiave. "
             + outcome, dict(reports=verified.report_ids, at=b.state_at.isoformat()))
    j.save()
    return await ctx.detail()


@router.post("/{account_id}/{campaign_id}/policy")
async def policy(change: SettingsChange, ctx: Context = Depends(context)):
    j = ctx.j
    if j.state.policy == change.policy:
        return await ctx.detail()
    ctx.check(change.revision)
    if j.state.schedule:
        raise HTTPException(409, "Disattiva prima la regola oraria.")
    if any(v.after > change.policy.max_bid or v.before > change.policy.max_bid for v in j.state.bids.values()):
        raise HTTPException(409, "Annulla le offerte di prova che superano il nuovo limite.")
    j.record("policy", f"Obiettivo {change.policy.metric.upper()} {change.policy.goal} e limiti aggiornati.",
             dict(before=j.state.policy.model_dump(mode="json"), after=change.policy.model_dump(mode="json")))
    j.state.policy = change.policy
    j.save()
    return await ctx.detail()


@router.post("/{account_id}/{campaign_id}/preview")
async def preview(change: RequestChange, ctx: Context = Depends(context)):
    j = ctx.j
    plan = ctx.plan(change)
    description = plan["description"]
    data = dict(change=change.model_dump(mode="json"), plan=plan)
    if j.evidence:
        # Retain the decision basis even after a later export replaces the input.
        key = change.keyword_id or (change.rule and change.rule.keyword_id)
        snapshot = next((t for t in j.evidence.targets if t.keyword_id == key), j.evidence.targets[0])
        data["source"] = dict(
            reports=j.evidence.report_ids, at=snapshot.state_at.isoformat(),
            daily_spend=str(snapshot.daily_spend), campaign_state=snapshot.campaign_state,
            target=snapshot.model_dump(mode="json") if key else None,
        )
    event = j.record("preview", description, data)
    return dict(token=event.id, description=description, expires_at=j.now + PREVIEW_TTL)


@router.post("/{account_id}/{campaign_id}/approve")
async def approve(body: Approval, ctx: Context = Depends(context)):
    j = ctx.j
    preview = await j.find("preview", event_id=body.token)
    if not preview or preview.actor_id != j.user.id:
        raise HTTPException(404, "Anteprima non disponibile.")
    if await j.find("approve", reference=preview.id):
        return await ctx.detail()
    if not preview.at <= j.now < preview.at + PREVIEW_TTL:
        raise HTTPException(409, "Anteprima scaduta. Calcola una nuova proposta.")
    change = RequestChange.model_validate(preview.data["change"])
    plan = ctx.plan(change)
    if plan != preview.data["plan"]:
        raise HTTPException(409, "Dati cambiati. Ripeti l’anteprima.")
    event = j.record("approve", preview.description, preview.data, preview.id)
    j.evaluate().apply(change, plan, event.id, j.user.id)
    j.save()
    if change.kind == "rule":
        j.tick()
    return await ctx.detail()


@router.post("/{account_id}/{campaign_id}/undo")
async def undo(body: Undo, ctx: Context = Depends(context)):
    j = ctx.j
    event = await j.find("approve", event_id=body.id)
    if not event:
        raise HTTPException(404, "Azione non disponibile.")
    if await j.find("undo", reference=event.id):
        return await ctx.detail()
    try:
        j.state.discard(event.id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    j.record("undo", f"Annullamento nella prova · {event.description}", reference=event.id)
    j.save()
    return await ctx.detail()
