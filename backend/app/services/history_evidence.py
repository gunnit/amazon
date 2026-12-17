"""Closed-open intervals from successful reports. Absence of rows alone is never proof."""
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class HistoryEvidence(Base):
    __tablename__ = "history_evidence"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("amazon_accounts.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(48), primary_key=True)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    digest: Mapped[str | None] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def utc(value: date | datetime) -> datetime:
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min, timezone.utc)
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def record_interval(db, aid, source, start, end, digest=None):
    stmt = insert(HistoryEvidence).values(account_id=aid, source=source, start_at=utc(start),
                                          end_at=utc(end), digest=digest)
    await db.execute(stmt.on_conflict_do_update(
        index_elements=["account_id", "source", "start_at", "end_at"],
        set_={"received_at": func.now(), "digest": digest},
    ))


def covers(intervals, start, end):
    cursor = start
    for lower, upper in sorted(intervals):
        if lower > cursor:
            return False
        cursor = max(cursor, upper)
        if cursor >= end:
            return True
    return False


async def seller_return_days(db, accounts, start, end):
    if not accounts or not start or not end:
        return set()
    rows = (await db.execute(select(HistoryEvidence).where(
        HistoryEvidence.account_id.in_(accounts), HistoryEvidence.source.in_(["fba", "mfn"]),
        HistoryEvidence.start_at < utc(end + timedelta(days=1)), HistoryEvidence.end_at > utc(start)
    ))).scalars()
    days = {"fba": set(), "mfn": set()}
    for row in rows:
        day = max(start, row.start_at.date())
        while day <= end and utc(day + timedelta(days=1)) <= row.end_at:
            if row.start_at <= utc(day):
                days[row.source].add((row.account_id, day))
            day += timedelta(days=1)
    return days["fba"] & days["mfn"]
