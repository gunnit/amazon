"""Production ledger. No review input, rule, approval or event can be promoted."""
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.core.amazon.credentials import resolve_advertising_credentials
from app.models.ads_automation import AdsEvent, AdsReview
from app.models.advertising import AdvertisingCampaign
from app.models.user import Organization

from .live_authority import Stop, permission, require, verify
from .live_plan import Job
from .provider import Provider
from .store import authorize, campaigns

ENGINE = "sp_execution_v1"


def clock():
    return datetime.now(timezone.utc)


def ledger_scope(account_id: UUID):
    # Stable across credential rotation: never create a second writer while an
    # earlier command has an unknown outcome. Review hashes use another domain.
    return sha256(f"{ENGINE}:{account_id}".encode()).hexdigest()


class Ledger:
    def __init__(self, db, row, account, organization, grant):
        self.db = db
        self.row = row
        self.account = account
        self.organization = organization
        self.grant = grant
        job = row.projection.get("job")
        self.job = Job.model_validate(job) if job else None
        if self.job and self.job.intent.grant != grant.digest:
            # A renewed grant invalidates old previews. Never lose an in-flight
            # claim or commandeer an existing approval, including its rollback.
            require(self.job.replaceable(clock()), "Autorizzazione cambiata. Verifica manuale necessaria.")
            self.job = None

    @classmethod
    async def lock(cls, db: AsyncSession, account_id: UUID, campaign_id: str, user_id: UUID):
        account, admin = await authorize(db, account_id, user_id, lock=True)
        require(admin)
        grant = permission(account, campaign_id, user_id, clock())
        organization = await db.scalar(select(Organization).where(
            Organization.id == account.organization_id
        ).with_for_update())
        campaign = await db.scalar(campaigns(account.id).where(
            AdvertisingCampaign.campaign_id == campaign_id
        ).with_for_update())
        require(organization and campaign and (campaign.state or "").upper() != "ARCHIVED")
        scope = ledger_scope(account_id)
        row = await db.scalar(select(AdsReview).where(
            AdsReview.account_id == account_id, AdsReview.scope == scope,
            AdsReview.campaign_id == campaign_id,
        ).with_for_update())
        if row is None:
            row = AdsReview(id=uuid4(), account_id=account_id, scope=scope, campaign_id=campaign_id,
                            demo=False, revision=0, scheduled=False,
                            projection={"engine": ENGINE, "org": str(organization.id)})
            db.add(row)
            await db.flush()
        require(not row.demo and not row.scheduled and row.projection.get("engine") == ENGINE
                and row.projection.get("org") == str(organization.id))
        return cls(db, row, account, organization, grant)

    def bind(self, job_id: UUID, digest: str):
        require(self.job and self.job.intent.id == job_id and self.job.intent.digest == digest,
                "Conferma non corrispondente alla proposta.")
        return self.job

    def event(self, kind, message, *, data=None, reference=None, automatic=False):
        self.db.add(AdsEvent(
            id=uuid4(), review_id=self.row.id, actor_id=None if automatic else self.grant.user_id,
            actor="Pianificazione Ads" if automatic else str(self.grant.user_id),
            at=clock(), kind=kind, description=message, reference=reference,
            data=dict(operation=str(self.job.intent.id) if self.job else None, **(data or {})),
        ))
        self.row.revision += 1
        self.row.projection = dict(
            self.row.projection, job=self.job.model_dump(mode="json") if self.job else None,
        )

    def alert(self, message):
        if self.job and self.job.warning != message:
            self.job.warning = message
            self.event("hold", message, automatic=True)

    def receive(self, raw, signature):
        data, _ = verify(raw, signature, self.grant, self.account, clock())
        digest = sha256(raw).hexdigest()
        previous = self.row.evidence
        if previous:
            if previous["digest"] == digest:
                return
            require(data.export.bundle.state_at > datetime.fromisoformat(previous["at"]),
                    "Il rilevamento deve essere più recente.")
        self.row.evidence = dict(raw=raw.decode("utf-8"), signature=signature, digest=digest,
                                 at=data.export.bundle.state_at.isoformat())
        self.event("feed", "Rilevamento firmato acquisito.", data=dict(digest=digest))

    def evidence(self):
        require(self.row.evidence is not None, "Manca un rilevamento Ads firmato.")
        receipt = self.row.evidence
        raw = receipt["raw"].encode()
        require(sha256(raw).hexdigest() == receipt["digest"])
        return verify(raw, receipt["signature"], self.grant, self.account, clock())

    async def cooldown(self):
        recent = await self.db.scalar(select(AdsEvent.id).where(
            AdsEvent.review_id == self.row.id, AdsEvent.kind == "send",
            AdsEvent.at >= clock() - timedelta(days=1),
        ).limit(1))
        require(not recent, "Massimo un intervento per campagna in 24 ore.")

    @contextmanager
    def provider(self, data):
        grant = self.grant
        client = None
        try:
            auth = resolve_advertising_credentials(self.account, self.organization)
            require(auth["client_id"] == grant.client_id and auth["profile_id"] == grant.profile_id)
            country = self.account.marketplace_country
            client = AdvertisingAPIClient(
                auth["client_id"], auth["client_secret"], auth["refresh_token"], country,
                base_url=auth["base_url"], timeout=8,
            )
            yield Provider(client, grant.profile_id, grant.marketplace_id, country,
                           self.account.account_type.value, grant.timezone, sku_asins=data.sku_asins)
        except Stop:
            raise
        except Exception:
            # AmazonAPIError may contain the entire provider or OAuth response.
            raise Stop("Risposta Amazon Ads non verificabile.") from None
        finally:
            if client:
                client.close()

    async def detail(self):
        await self.db.flush()
        history = await self.db.scalars(select(AdsEvent).where(AdsEvent.review_id == self.row.id)
                                        .order_by(AdsEvent.at.desc()).limit(50))
        result = dict(
            revision=self.row.revision, account_id=self.account.id, campaign_id=self.row.campaign_id,
            profile_id=self.grant.profile_id, timezone=self.grant.timezone,
            evidence_at=self.row.evidence["at"] if self.row.evidence else None,
            history=[dict(kind=e.kind, actor=e.actor, at=e.at, description=e.description) for e in history],
            operation=None,
        )
        if self.job:
            intent = self.job.intent
            result["operation"] = dict(
                id=intent.id, digest=intent.digest, status=self.job.status, created=intent.created,
                confirm_before=intent.expires, actor_id=intent.actor, change=intent.change.model_dump(),
                slot=intent.slot.model_dump() if intent.slot else None,
                before=intent.before, after=intent.after, keyword_id=intent.keyword_id,
                reason=intent.reason, warning=self.job.warning, daily_budget=intent.budget,
                applied_at=self.job.applied_at,
            )
        return result
