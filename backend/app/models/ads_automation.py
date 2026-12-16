"""One campaign projection per Ads authorization and a separate action journal."""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AdsReview(Base):
    __tablename__ = "ads_reviews"
    __table_args__ = (
        UniqueConstraint("account_id", "scope", "campaign_id", name="uq_ads_review_scope"),
        Index("ix_ads_review_scheduled", "scheduled"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"))
    # Bind reviews to organization, profile, marketplace and authorization, even on reconnect.
    scope: Mapped[str] = mapped_column(String(64))
    campaign_id: Mapped[str] = mapped_column(String(50))
    demo: Mapped[bool]
    revision: Mapped[int]
    scheduled: Mapped[bool]
    evidence: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    projection: Mapped[dict] = mapped_column(JSONB)


class AdsEvent(Base):
    __tablename__ = "ads_review_events"
    __table_args__ = (
        UniqueConstraint("review_id", "kind", "reference", name="uq_ads_review_effect"),
        Index("ix_ads_review_history", "review_id", "at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    review_id: Mapped[UUID] = mapped_column(ForeignKey("ads_reviews.id", ondelete="CASCADE"))
    actor_id: Mapped[UUID | None]
    actor: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(20))
    reference: Mapped[UUID | None]
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str]
    data: Mapped[dict] = mapped_column(JSONB)
