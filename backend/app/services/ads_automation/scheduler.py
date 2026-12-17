"""Evaluate already-approved local rules. No provider traffic or credential decryption."""
import asyncio
from datetime import datetime, timezone
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.db.session import _build_engine
from app.models.ads_automation import AdsReview
from app.models.advertising import AdvertisingCampaign

from .store import Journal, authorize, campaigns, scope_for

logger = logging.getLogger(__name__)


async def tick_one(db, review_id, now=None):
    if not settings.ADS_AUTOMATION_REVIEW:
        return
    candidate = (await db.execute(select(
        AdsReview.account_id, AdsReview.projection,
    ).where(AdsReview.id == review_id, AdsReview.scheduled.is_(True)))).one_or_none()
    if not candidate:
        return
    approver = UUID(candidate.projection["schedule"]["approver"])
    account, admin = await authorize(db, candidate.account_id, approver, lock=True)
    row = await db.scalar(select(AdsReview).where(
        AdsReview.id == review_id, AdsReview.scheduled.is_(True)
    ).with_for_update())
    if not row or str(approver) != row.projection["schedule"]["approver"]:
        return
    journal = Journal(db, row, now or datetime.now(timezone.utc), None)
    if not admin or row.scope != scope_for(account, row.demo) or (
        not row.demo and not await db.scalar(campaigns(row.account_id).where(
            AdvertisingCampaign.campaign_id == row.campaign_id
        ))
    ):
        # Revoked scope or approval. Drop only the local overlay, never issue a restore request.
        journal.record("suspend", "Regola rimossa dalla prova. Autorizzazione o campagna cambiata.")
        journal.state.schedule = None
        journal.save()
        return
    journal.tick()


async def _scan():
    engine = _build_engine(use_null_pool=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with sessions() as db:
            ids = list(await db.scalars(select(AdsReview.id).where(AdsReview.scheduled.is_(True))))
        for item in ids:
            try:
                async with sessions.begin() as db:
                    await tick_one(db, item)
            except Exception:
                logger.exception("Failed to evaluate Ads review %s", item)
    finally:
        await engine.dispose()


def run_review_schedule():
    if settings.ADS_AUTOMATION_REVIEW:
        asyncio.run(_scan())
