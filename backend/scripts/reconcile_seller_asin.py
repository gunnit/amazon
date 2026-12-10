"""Verify the displayed ASIN units against Amazon's Sales and Traffic report for the same range."""
import argparse
import asyncio
from datetime import date, datetime, timezone
from uuid import UUID

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.amazon_account import AccountType, AmazonAccount
from app.api.v1.analytics import get_per_product_performance
from app.services.data_extraction import DataExtractionService


async def reconcile(args):
    async with AsyncSessionLocal() as db:
        account = await db.scalar(select(AmazonAccount).where(
            AmazonAccount.id == args.account, AmazonAccount.organization_id == args.organization,
            AmazonAccount.account_type == AccountType.SELLER,
        ))
        if account is None:
            raise ValueError("No matching seller account in this organization")
        service = DataExtractionService(db)
        organization = await service._load_organization(account)
        if args.refresh_catalog:
            count = await service.sync_products(account, organization)
            await db.commit()
            print(f"Refreshed {count} catalogue products", flush=True)

        captured = datetime.now(timezone.utc)
        report = service._create_sp_api_client(account, organization).get_sales_report(args.start, args.end)
        if not report["by_asin"]:
            raise ValueError("Amazon returned no ASIN breakdown")
        if args.repair:
            if not await service.store_seller_asin_period(account.id, args.start, args.end, captured, report):
                raise ValueError("Incomplete child-ASIN metrics in Amazon report")
            await db.commit()
        reported_dates = [row["date"] for row in report["by_date"]]
        source = sum(row["salesByAsin"]["unitsOrdered"] for row in report["by_asin"]
                     if row.get("childAsin") == args.asin)
        page = await get_per_product_performance(None, organization, db, args.start, args.end,
                       [account.id], 0, 1, "revenue", "desc", None, args.asin)
        stored = page.items[0].total_units if page.items else 0
        print(f"{args.asin} {args.start}..{args.end}: Amazon={source}, displayed={stored}, "
              f"exact range reports={page.exact_seller_accounts}, "
              f"latest account-level date={max(reported_dates, default=None)}", flush=True)
        return page.exact_seller_accounts == 1 and stored == source


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    parser.add_argument("--account", type=UUID, required=True)
    parser.add_argument("--asin", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--repair", action="store_true", help="Refresh this seller's exact-range report")
    parser.add_argument("--refresh-catalog", action="store_true", help="Refresh this seller's catalogue")
    args = parser.parse_args()
    if not 0 <= (args.end - args.start).days <= 90 or args.end > date.today():
        parser.error("Choose up to 91 calendar days ending on or before today")
    raise SystemExit(0 if asyncio.run(reconcile(args)) else 1)
