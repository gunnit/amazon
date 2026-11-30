"""Compare full calendar months to Vendor Central SOURCING, optionally repairing them.

From backend, run python -m scripts.reconcile_vendor_retail --help.
"""
import argparse
import asyncio
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select

from app.db.session import AsyncSessionLocal
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.sales_data import SalesData
from app.services.catalog_service import _marketplace_currency
from app.services.data_extraction import DAILY_TOTAL_ASIN, DataExtractionService


async def stored_totals(db, account, start, end, currency):
    row = (await db.execute(select(
        func.sum(SalesData.shipped_revenue), func.sum(SalesData.shipped_units),
        func.count(SalesData.shipped_revenue),
    ).where(
        SalesData.account_id == account.id, SalesData.asin == DAILY_TOTAL_ASIN,
        SalesData.date.between(start, end), SalesData.currency == currency,
    ))).one()
    return tuple(row)


async def reconcile(args):
    matched = True
    async with AsyncSessionLocal() as db:
        service = DataExtractionService(db)
        accounts = (await db.scalars(select(AmazonAccount).where(
            AmazonAccount.id.in_(args.accounts), AmazonAccount.organization_id == args.organization,
            AmazonAccount.account_type == AccountType.VENDOR,
        ))).all()
        if len(accounts) != len(set(args.accounts)):
            raise ValueError("Every account must be a vendor in the selected organization")
        for account in accounts:
            organization = await service._load_organization(account)
            client = service._create_sp_api_client(account, organization)
            currency = _marketplace_currency(account.marketplace_country)
            start = args.start
            while start <= args.end:
                end = start.replace(day=monthrange(start.year, start.month)[1])
                report = client.get_vendor_sales_report(start, end, distributor_view="SOURCING", report_period="MONTH")
                rows = report.get("salesAggregate") or []
                if len(rows) != 1:
                    raise ValueError(f"Missing monthly Amazon aggregate for {account.id} {start}")
                row = rows[0]
                money = row["shippedRevenue"]
                if (service._parse_report_date(row["startDate"]) != start
                        or service._parse_report_date(row["endDate"]) != end
                        or money["currencyCode"] != currency):
                    raise ValueError(f"Amazon returned a different reporting period or currency for {account.id} {start}")
                expected = Decimal(str(money["amount"])), row["shippedUnits"], end.day
                stored = await stored_totals(db, account, start, end, currency)
                if args.repair and stored != expected:
                    await service.backfill_vendor_sales_data(account, organization, start_date=start, end_date=end)
                    stored = await stored_totals(db, account, start, end, currency)
                print(f"{account.account_name} {account.marketplace_country} {start:%Y-%m} {currency} "
                      f"Amazon={expected[0]} stored={stored[0]} units={stored[1]}/{expected[1]} "
                      f"shipped_days={stored[2]}/{end.day}", flush=True)
                matched = matched and stored == expected
                start = end + timedelta(days=1)
    return matched


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    parser.add_argument("--accounts", type=UUID, nargs="+", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--repair", action="store_true", help="Reimport mismatched months and verify again")
    args = parser.parse_args()
    if (args.start.day != 1 or args.end.day != monthrange(args.end.year, args.end.month)[1]
            or args.end < args.start or args.end >= date.today()):
        parser.error("Choose complete past calendar months")
    raise SystemExit(0 if asyncio.run(reconcile(args)) else 1)
