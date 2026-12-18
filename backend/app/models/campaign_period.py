"""Immutable, full-period snapshots. These are never daily report receipts."""
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CampaignPeriod(Base):
    __tablename__ = "campaign_period_archives"
    __table_args__ = (
        CheckConstraint("period_start <= period_end", name="ck_campaign_period_dates"),
        UniqueConstraint("account_id", "profile_id", "period_start", "period_end", name="uq_campaign_period"),
    )

    account_id: Mapped[UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True)
    source_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile_id: Mapped[str] = mapped_column(String(100))
    advertiser_hash: Mapped[str] = mapped_column(String(64))
    currency: Mapped[str] = mapped_column(String(3))
    period_start: Mapped[date]
    period_end: Mapped[date]
    campaigns: Mapped[list[dict]] = mapped_column(JSONB)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
