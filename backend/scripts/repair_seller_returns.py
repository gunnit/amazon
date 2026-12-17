"""Reconcile up to 60 closed days for one or two active Sellers. Read only unless --apply."""
import argparse
import asyncio
from datetime import date, datetime, timedelta, timezone
import json
from uuid import UUID

from sqlalchemy import select, text

from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.db.session import AsyncSessionLocal
from app.models.amazon_account import AmazonAccount, AccountType, SyncStatus
from app.services.data_extraction import DataExtractionService, _day_windows
from app.services.return_history import sync_window
from app.services.seller_return_reports import REPORTS, SellerReturnReports


async def repair(args, account_id, windows):
    pending = []
    complete = True
    async with AsyncSessionLocal() as db:
        service = DataExtractionService(db)
        queue = None
        for start, end in windows:
            query = select(AmazonAccount).where(
                AmazonAccount.id == account_id, AmazonAccount.organization_id == args.organization,
                AmazonAccount.is_active.is_(True), AmazonAccount.account_type == AccountType.SELLER,
            ).execution_options(populate_existing=True)
            if args.apply and not await db.scalar(text(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"
            ), {"key": f"manual-history:{account_id}"}):
                raise ValueError("Seller history recovery in progress")
            account = await db.scalar(query)
            if not account or not account.sp_api_refresh_token_encrypted:
                raise ValueError("No matching connected Seller")
            if args.apply and account.sync_status == SyncStatus.SYNCING:
                raise ValueError("Seller sync in progress")
            scope = (account.marketplace_id, account.marketplace_country, account.sp_api_refresh_token_encrypted)
            if queue is None:
                original_scope = scope
                client = service._create_sp_api_client(account, await service._load_organization(account))
                queue = await asyncio.to_thread(SellerReturnReports, client, account)
            if scope != original_scope:
                raise ValueError("Seller scope changed")
            outcomes = {}
            result = dict(account=str(account_id), start=str(start), end=str(end), channels=outcomes)
            if not args.apply:
                for source in REPORTS:
                    report, _ = queue.find(source, start, end)
                    outcomes[source] = report.get("processingStatus") if report else "would_request"
                result["dry_run"] = True
            else:
                try:
                    count, verified = await sync_window(service, account, client, start, end,
                                                        queue=queue, outcomes=outcomes)
                except AmazonAPIError as exc:
                    await db.rollback()
                    result.update(error=exc.error_code, coverage="unverified")
                    verified = False
                else:
                    await db.commit()
                    result.update(rows=count, coverage="verified" if verified else "partial")
                if "REPORT_PENDING" in outcomes.values():
                    pending.append((start, end))
                elif not verified:
                    complete = False
            print(json.dumps(result), flush=True)
    return complete, pending


async def run(args):
    if settings.DEV_FIXTURE_AMAZON_DIR:
        raise ValueError("External reports disabled in fixture environment")
    windows = list(_day_windows(args.end - timedelta(days=args.days - 1), args.end, max_days=30))
    remaining = dict.fromkeys(args.account, windows)
    complete = True
    for attempt in range(args.retries + 1):
        if attempt:
            await asyncio.sleep(180)
        for aid, todo in list(remaining.items()):
            done, pending = await repair(args, aid, todo)
            complete &= done
            if pending:
                remaining[aid] = pending
            else:
                del remaining[aid]
        if not remaining:
            break
    # Partial reports are persisted, but never signal full recovery to automation.
    return 0 if complete and not remaining else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    parser.add_argument("--account", type=UUID, required=True, action="append")
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--retries", type=int, default=0, choices=range(4))
    args = parser.parse_args()
    if len(args.account) > 2 or not 1 <= args.days <= 60 or args.end >= datetime.now(timezone.utc).date():
        parser.error("Choose at most two Sellers and between 1 and 60 closed UTC days")
    raise SystemExit(asyncio.run(run(args)))
