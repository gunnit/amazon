"""Resumable history batches. Never store tokens, signed URLs or raw report data."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AdsHistoryBatch(Base):
    __tablename__ = "ads_history_batches"
    __table_args__ = (Index("ix_ads_history_due", "status", "next_check_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    members: Mapped[list] = mapped_column(JSON)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(32))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    report_id: Mapped[str | None] = mapped_column(String(96), unique=True)
    scope_digest: Mapped[str | None] = mapped_column(String(64))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(64))
    imported: Mapped[int] = mapped_column(Integer, default=0)

    @staticmethod
    def member(account):
        return [str(account.id), account.advertising_profile_id, account.marketplace_country,
                account.account_type.value, account.marketplace_id]
