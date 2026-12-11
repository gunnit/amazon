"""Compare saved catalogue metrics with Amazon for one organization's active accounts."""
import argparse
import asyncio
from collections import Counter
import json
import re
from uuid import UUID

from sqlalchemy import select

from app.core.amazon.catalog_metrics import catalog_fields, catalog_reference_price
from app.db.session import AsyncSessionLocal
from app.models.amazon_account import AmazonAccount, AccountType
from app.models.product import Product
from app.services.data_extraction import DataExtractionService


async def reconcile(account_id, organization_id, apply):
    async with AsyncSessionLocal() as db:
        account = (await db.scalars(select(AmazonAccount).where(
            AmazonAccount.id == account_id, AmazonAccount.organization_id == organization_id,
            AmazonAccount.is_active.is_(True),
        ))).one()
        service = DataExtractionService(db)
        client = service._create_sp_api_client(account, await service._load_organization(account))
        marketplace = account.marketplace_id
        is_vendor = account.account_type == AccountType.VENDOR
        products = (await db.execute(select(
            Product.id, Product.asin, Product.sku, Product.current_price, Product.current_bsr,
            Product.source, Product.updated_at,
        ).where(Product.account_id == account.id).order_by(Product.asin))).all()
        await db.commit()
        totals = Counter(products=len(products))
        listings = {}
        if not is_vendor:
            for listing in client.fetch_merchant_listings():
                listings.setdefault(listing.get("asin"), []).append(listing)
        for start in range(0, len(products), 20):
            batch = products[start:start + 20]
            try:
                catalogs = client.get_catalog_metrics_batch([p.asin for p in batch])
            except Exception as exc:
                totals[f"catalog_batch_error_{type(exc).__name__}"] += 1
                catalogs = {}
            for row in batch:
                catalog = catalogs.get(row.asin)
                if not catalog and re.fullmatch(r"[A-Z0-9]{10}", row.asin):
                    catalog = client.get_catalog_item_details(row.asin)
                if catalog and catalog.get("asin") != row.asin:
                    catalog = None
                totals["catalog_read" if catalog else "catalog_unavailable"] += 1
                fields = catalog_fields(catalog, marketplace) if catalog else {}
                if fields.get("bsr") is not None:
                    totals["source_ranks"] += 1
                check_price = False
                if is_vendor and catalog and row.source != "manual_import":
                    check_price = True
                    price = catalog_reference_price(catalog, marketplace)
                elif not is_vendor and row.asin in listings:
                    check_price = True
                    listing = service._catalog_listing(listings[row.asin], row.sku)
                    price = service._listing_price(listing)
                if check_price:
                    totals["price_checked"] += 1
                    if price is not None:
                        totals["source_prices"] += 1
                rank_changed = bool(catalog and row.current_bsr != fields["bsr"])
                price_changed = check_price and row.current_price != price
                totals["rank_differences"] += int(rank_changed)
                totals["price_differences"] += int(price_changed)
                if not apply or not (rank_changed or price_changed or fields.get("bsr") is not None):
                    continue
                product = await db.scalar(select(Product).where(
                    Product.id == row.id, Product.account_id == account_id,
                    Product.updated_at == row.updated_at,
                ).with_for_update())
                if product is None:
                    totals["concurrent_update_skipped"] += 1
                    continue
                if price_changed:
                    product.current_price = price
                if rank_changed:
                    product.current_bsr = fields["bsr"]
                if fields.get("bsr") is not None:
                    await service._store_rank_history(row.id, fields["bsr_category"], fields["bsr"])
                totals["updated"] += int(price_changed or rank_changed)
            await db.commit()
            if start + 20 < len(products):
                await asyncio.sleep(.65)
        print(json.dumps({"account": str(account_id), "mode": "apply" if apply else "compare", **totals}), flush=True)


async def main(args):
    async with AsyncSessionLocal() as db:
        query = select(AmazonAccount.id).where(
            AmazonAccount.organization_id == args.organization, AmazonAccount.is_active.is_(True),
        )
        if args.account is not None:
            query = query.where(AmazonAccount.id == args.account)
        ids = (await db.scalars(query.order_by(AmazonAccount.id))).all()
    if not ids:
        raise ValueError("No matching active accounts")
    for account_id in ids:
        await reconcile(account_id, args.organization, args.apply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--organization", type=UUID, required=True)
    parser.add_argument("--account", type=UUID)
    parser.add_argument("--apply", action="store_true")
    asyncio.run(main(parser.parse_args()))
