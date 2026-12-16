"""One durable dispatch claim per direction. No automatic replay after a possible PUT."""
import asyncio
from datetime import timedelta
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.session import _build_engine
from app.models.ads_automation import AdsReview

from . import live_store as store
from .live_authority import Stop, enabled, require
from .live_plan import GRACE, Job, calculate, checked_spend, preflight, readback
from .live_window import MIN_REMAINING, due
from .provider import Permit
from .review import RequestChange


async def preview(ledger: store.Ledger, change: RequestChange, scheduler: bool):
    previous = ledger.job
    now = store.clock()
    require(change.revision == ledger.row.revision, "Revisione non aggiornata.")
    require(change.kind != "rule" or scheduler, "Pianificazione Ads non attiva.")
    if previous:
        require(previous.replaceable(now), "Un intervento è già in corso o da riconciliare.")
    await ledger.cooldown()
    ledger.grant.check(change, now)
    data, evidence = ledger.evidence()
    if change.rule:
        require(evidence.hours, "Dati orari Ads mancanti.")
    campaign = ledger.grant.campaign_id
    with ledger.provider(data) as provider:
        current = await asyncio.to_thread(provider.read, campaign)
        usage = await asyncio.to_thread(provider.usage, campaign)
    intent = calculate(data, evidence, ledger.grant, change, store.clock(), current, usage,
                       ledger.row.evidence["digest"])
    ledger.job = Job(intent=intent)
    ledger.event("proposal", intent.reason, reference=intent.id,
                 data=dict(intent=intent.model_dump(mode="json"), reports=evidence.report_ids,
                           spent=str(data.export.bundle.daily_spend), usage=str(usage.percent)))


async def confirm(ledger, operation, digest, scheduler):
    job = ledger.bind(operation, digest)
    if job.status != "preview":
        return ledger
    intent = job.intent
    now = store.clock()
    require(intent.created <= now < intent.expires, "Anteprima scaduta.")
    require(not intent.slot or scheduler, "Pianificazione Ads non attiva.")
    require(ledger.row.evidence["digest"] == intent.receipt, "Rilevamento cambiato. Ripeti l’anteprima.")
    ledger.grant.check(intent.change, now)
    ledger.evidence()
    await ledger.cooldown()
    job.status = "armed"
    ledger.event("confirm", "Intervento Amazon approvato.", reference=operation, data=dict(digest=digest))
    return await advance(ledger)


async def undo(ledger, operation, digest):
    job = ledger.bind(operation, digest)
    if job.status in {"cancelled", "restored"}:
        return ledger
    if job.status in {"preview", "armed"}:
        job.status = "cancelled"
        ledger.event("cancel", "Intervento annullato prima dell’invio.", reference=operation)
        return ledger
    require(job.status == "applied", "Stato non confermato. Nessun ripristino automatico.")
    return await advance(ledger, undo_requested=True)


async def advance(ledger, *, automatic=False, undo_requested=False):
    """Evaluate one occurrence. The scheduler cannot turn a preview into an approval."""
    job = ledger.job
    if not job or job.status not in {"armed", "applied"}:
        return ledger
    intent = job.intent
    slot = intent.slot
    now = store.clock()
    restore = job.status == "applied"
    if automatic and not slot:
        return ledger
    if restore and slot:
        require(now <= slot.end + (GRACE if automatic else timedelta(days=1)),
                "Finestra di ripristino scaduta. È richiesta una verifica manuale.")
        if automatic and job.held_receipt == ledger.row.evidence["digest"]:
            return ledger
    if not restore and slot:
        if now < slot.start:
            return ledger
        if slot.end - now < MIN_REMAINING:
            job.status = "expired"
            ledger.event("expire", "Fascia terminata o troppo breve.", automatic=automatic)
            return ledger
    if not restore:
        await ledger.cooldown()
    ledger.grant.check(intent.change, now)
    data, evidence = ledger.evidence()
    if slot and not evidence.hours:
        raise Stop("Dati orari Ads mancanti.")
    if restore and not undo_requested:
        # Watch for an early return to a lower exposure. No send intent is
        # recorded while just waiting, and no PUT is made in this branch.
        if not slot:
            return ledger
        if now < slot.end:
            with ledger.provider(data) as provider:
                usage = await asyncio.to_thread(provider.usage, ledger.grant.campaign_id)
            spent = checked_spend(data, intent.budget, usage, store.clock())
            action = due(slot, store.clock(), applied=True, spent=spent, max_spend=intent.budget,
                         max_bid=intent.change.policy.max_bid, before=intent.before, after=intent.after)
            if action != "restore":
                return ledger

    # Commit the claim *before* any possible provider side effect. A crash,
    # cancellation or failed DB commit after PUT leaves a non-retriable claim.
    db = ledger.db
    grant = ledger.grant
    expected = "reverting" if restore else "sending"
    job.status = expected
    job.warning = None
    job.held_receipt = None
    ledger.event("return" if restore else "send", "Invio prenotato. Esito da verificare.",
                 reference=None if restore else intent.id, automatic=automatic)
    await db.commit()
    db.expire_all()
    locked = await store.Ledger.lock(db, grant.account_id, grant.campaign_id, grant.user_id)
    active = locked.bind(intent.id, intent.digest)
    require(active.status == expected)
    await _dispatch(locked, restore, undo_requested, automatic)
    return locked


async def _dispatch(ledger, restore, undo_requested, automatic):
    job = ledger.job
    intent = job.intent
    grant = ledger.grant
    campaign = grant.campaign_id
    before, after = (intent.after, intent.before) if restore else (intent.before, intent.after)
    permit = Permit(intent.id, grant.profile_id, campaign, intent.keyword_id, before, after)
    dispatched = False
    try:
        data, evidence = ledger.evidence()
        if not restore and not intent.slot:
            require(ledger.row.evidence["digest"] == intent.receipt, "Rilevamento cambiato.")
        with ledger.provider(data) as provider:
            usage = await asyncio.to_thread(provider.usage, campaign)
            current = await asyncio.to_thread(provider.read, campaign)
            now = store.clock()
            require(all(t <= now for t in current.updated.values()), "Orario Amazon non valido.")
            action = preflight(intent, data, evidence, grant, now, current, usage, restore=restore,
                               job=job, undo=undo_requested)
            require(action == ("restore" if restore else "apply"), "Fascia non più disponibile.")
            dispatched = True
            await asyncio.to_thread(provider.write, permit)
            observed = await asyncio.to_thread(provider.read, campaign)
            require(all(t <= store.clock() for t in observed.updated.values()))
            readback(current, observed, intent, campaign, after)
    except Stop as exc:
        # If the write may have happened, preserve the claim indefinitely.
        # Only a pre-dispatch failure may return a restore to the waiting state.
        job.status = "uncertain" if dispatched else ("applied" if restore else "rejected")
        if restore and not dispatched:
            job.held_receipt = ledger.row.evidence["digest"]
        job.warning = ("Esito incerto. Riconciliare su Amazon prima di qualsiasi altra azione."
                       if dispatched else str(exc))
        ledger.event(job.status, job.warning, automatic=automatic, data=dict(direction="undo" if restore else "apply"))
        return
    if restore:
        job.status = "restored"
    else:
        job.status = "applied"
        job.applied_at = store.clock()
        job.applied_version = observed.version
    ledger.event(job.status, "Ripristino confermato da Amazon." if restore else "Modifica confermata da Amazon.",
                 reference=intent.id, automatic=automatic, data=dict(
                     before=before, after=after, from_version=current.version, to_version=observed.version,
                     receipt=ledger.row.evidence["digest"], usage=str(usage.percent), usage_at=usage.at.isoformat(),
                 ))


async def tick(db, account_id, campaign_id, actor):
    if not enabled():
        return
    ledger = await store.Ledger.lock(db, account_id, campaign_id, actor)
    try:
        await advance(ledger, automatic=True)
    except Stop as exc:
        # Only a waiting job may be updated. Never reset a durable in-flight claim.
        if ledger.job and ledger.job.status in {"armed", "applied"}:
            ledger.alert(str(exc))


async def scan():
    if not enabled():
        return
    engine = _build_engine(use_null_pool=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with sessions() as db:
            job = AdsReview.projection["job"]
            tasks = (await db.execute(select(
                AdsReview.account_id, AdsReview.campaign_id, job["intent"]["actor"].as_string(),
            ).where(
                AdsReview.demo.is_(False), AdsReview.scheduled.is_(False),
                AdsReview.projection["engine"].as_string() == store.ENGINE,
                job["status"].as_string().in_(("armed", "applied")),
                job["intent"]["slot"].as_string().is_not(None),
            ))).all()
        for account, campaign, actor in tasks:
            async with sessions() as db:
                try:
                    await tick(db, account, campaign, UUID(actor))
                    await db.commit()
                except Exception:
                    await db.rollback()
                    # Never serialize provider exceptions, grant material or signed documents.
                    logging.getLogger(__name__).error("Ads execution check blocked for account %s", account)
    finally:
        await engine.dispose()


def run_execution_schedule():
    if enabled():
        asyncio.run(scan())
