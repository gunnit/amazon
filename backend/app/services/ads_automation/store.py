"""PostgreSQL locking and journal shared by operator actions and the scheduler."""
from datetime import datetime
import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ads_automation import AdsEvent, AdsReview
from app.models.amazon_account import AmazonAccount
from app.models.advertising import AdvertisingCampaign
from app.models.user import User, UserRole, OrganizationMember

from .intake import Evidence, example
from .review import Review, State


def scope_for(account: AmazonAccount, demo: bool) -> str:
    fields = [str(account.organization_id), str(account.id), demo]
    if not demo:
        fields.extend([
            account.account_type.value, account.marketplace_id, account.advertising_profile_id,
            account.advertising_refresh_token_encrypted,
        ])
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def campaigns(account_id: UUID):
    return select(AdvertisingCampaign).where(
        AdvertisingCampaign.account_id == account_id,
        AdvertisingCampaign.campaign_type == "sponsoredProducts",
    )


async def authorize(db: AsyncSession, account_id: UUID, user_id: UUID, *, lock: bool):
    query = (
        select(AmazonAccount, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.organization_id == AmazonAccount.organization_id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(AmazonAccount.id == account_id, AmazonAccount.is_active.is_(True),
               User.id == user_id, User.is_active.is_(True))
    )
    # Serialize first creation, preview/approve/undo, permission changes and scheduled ticks.
    if lock:
        query = query.with_for_update()
    rows = (await db.execute(query)).all()
    if len(rows) != 1:
        return None, False
    account, role = rows[0]
    return account, role == UserRole.ADMIN


async def load(db, account, campaign_id, demo, *, write: bool) -> AdsReview:
    scope = scope_for(account, demo)
    query = select(AdsReview).where(
        AdsReview.account_id == account.id, AdsReview.scope == scope,
        AdsReview.campaign_id == campaign_id, AdsReview.demo == demo,
    )
    row = await db.scalar(query.with_for_update() if write else query)
    if row is None:
        row = AdsReview(
            id=uuid4(), account_id=account.id, scope=scope, campaign_id=campaign_id,
            demo=demo, revision=0, scheduled=False, projection=State().model_dump(mode="json"),
        )
        if write:
            db.add(row)
            await db.flush()
    return row


class Journal:
    def __init__(self, db: AsyncSession, row: AdsReview, now: datetime, user: User | None):
        self.db = db
        self.row = row
        self.user = user
        self.now = now
        self.state = State.model_validate(row.projection)
        self.evidence = (
            example(str(row.account_id), row.campaign_id, now) if row.demo
            else Evidence.model_validate(row.evidence) if row.evidence else None
        )

    def evaluate(self):
        return Review(self.state, self.evidence, self.now, self.row.demo)

    def record(self, kind, description, data=None, reference=None, *, system=False):
        user = self.user if not system else None
        event = AdsEvent(
            id=uuid4(), at=self.now, review_id=self.row.id, kind=kind, description=description,
            actor_id=user.id if user else None,
            actor=(user.full_name or user.email) if user else "Pianificazione",
            reference=reference, data=data or {},
        )
        self.db.add(event)
        return event

    def save(self):
        self.row.projection = self.state.model_dump(mode="json")
        # A one-time review must never become recurring when the scheduler starts later.
        self.row.scheduled = bool(self.state.schedule and self.state.schedule.automatic)
        self.row.revision += 1

    def tick(self):
        schedule = self.state.schedule
        message = self.evaluate().tick()
        if message:
            self.record("schedule", message, {
                "approval": str(schedule.event), "snapshot": schedule.model_dump(mode="json"),
            }, system=True)
            self.save()

    async def find(self, kind, *, event_id=None, reference=None):
        query = select(AdsEvent).where(AdsEvent.review_id == self.row.id, AdsEvent.kind == kind)
        if event_id:
            query = query.where(AdsEvent.id == event_id)
        if reference:
            query = query.where(AdsEvent.reference == reference)
        return await self.db.scalar(query)

    async def history(self, admin):
        await self.db.flush()
        undoable = self.state.undoable() if admin else set()
        history = select(AdsEvent).where(AdsEvent.review_id == self.row.id, AdsEvent.kind != "preview")
        # Never strand an undo button outside the first page of the journal.
        latest = history.with_only_columns(AdsEvent.id).order_by(
            AdsEvent.at.desc(), AdsEvent.id.desc()
        ).limit(50)
        events = await self.db.scalars(history.where(or_(
            AdsEvent.id.in_(latest), AdsEvent.id.in_(undoable),
        )).order_by(AdsEvent.at.desc(), AdsEvent.kind.desc(), AdsEvent.id.desc()))
        return [
            dict(id=e.id, at=e.at, actor=e.actor, description=e.description, can_undo=e.id in undoable)
            for e in events
        ]
