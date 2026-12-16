"""Plan, or explicitly run, one account's missing report windows. Default is read-only."""
import argparse
import asyncio
from datetime import date, timedelta
import json
from uuid import UUID

from sqlalchemy import select
from app.db.session import AsyncSessionLocal
from app.models.amazon_account import AmazonAccount
from app.services.history_repair import plan, recover
from app.services.history_coverage import AD_REPORTS, SELLER_REPORTS, audit


async def repair(args):
    async with AsyncSessionLocal() as db:
        account = await db.scalar(select(AmazonAccount).where(
            AmazonAccount.id == args.account, AmazonAccount.organization_id == args.organization,
            AmazonAccount.is_active.is_(True)))
        if not account:
            raise ValueError("No matching active account in this organization")
        report = await audit(db, account, args.start, args.end)
        windows = plan(report, args.source, args.limit)
        print(json.dumps({"audit": report, "planned": windows}, default=str, ensure_ascii=False))
        if not args.apply or not windows:
            return
        print(await recover(db, account, args.source, windows))
        print(json.dumps(await audit(db, account, args.start, args.end), default=str, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    parser.add_argument("--account", type=UUID, required=True)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--source", choices=["retail", "asin", *AD_REPORTS, *SELLER_REPORTS], required=True)
    parser.add_argument("--limit", type=int, default=3, choices=range(1, 21))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.start <= args.end <= date.today() or args.end - args.start > timedelta(days=1461):
        parser.error("Choose up to four historical years")
    asyncio.run(repair(args))
