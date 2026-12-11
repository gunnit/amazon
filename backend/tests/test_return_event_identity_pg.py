import os
from datetime import date
from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AccountType, AmazonAccount
from app.models.returns_data import ReturnData
from app.models.user import Organization
from app.services.data_extraction import DataExtractionService


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL"),
]


async def test_vendor_view_event_survives_other_view_positive_and_zero_while_seller_replays():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as db:
            org = Organization(name="Test", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            vendor, seller = [
                AmazonAccount(
                    organization_id=org.id,
                    account_name=kind.value,
                    account_type=kind,
                    marketplace_country="IT",
                    marketplace_id="market",
                )
                for kind in (AccountType.VENDOR, AccountType.SELLER)
            ]
            db.add_all([vendor, seller])
            await db.flush()
            svc = DataExtractionService(db)
            day = date(2026, 8, 24)
            event = dict(asin="A", return_date=day, quantity=3)
            for count in (3, 5, 5):
                await svc._upsert_return_record(dict(event, account_id=seller.id, quantity=count))
            query = select(ReturnData.distributor_view, ReturnData.quantity)
            assert (await db.execute(query.where(ReturnData.account_id == seller.id))).all() == [(None, 5)]

            await svc._upsert_return_record(
                dict(event, account_id=vendor.id, distributor_view="MANUFACTURING")
            )
            await svc._upsert_return_record(
                dict(event, account_id=vendor.id, distributor_view="SOURCING", quantity=2)
            )
            vendor_events = query.where(ReturnData.account_id == vendor.id).order_by(
                ReturnData.distributor_view
            )
            assert (await db.execute(vendor_events)).all() == [("MANUFACTURING", 3), ("SOURCING", 2)]

            money = {"amount": 10, "currencyCode": "EUR"}
            for count in (7, 0, 0):
                row = dict(
                    startDate=str(day),
                    endDate=str(day),
                    shippedUnits=1,
                    shippedRevenue=money,
                    shippedCogs=money,
                    customerReturns=count,
                )
                doc = {"salesAggregate": [row], "salesByAsin": [dict(row, asin="A")]}
                await svc._store_vendor_sales_documents(
                    vendor, day, day, {"SOURCING": (None, doc, None)}, True
                )
                expected = [("MANUFACTURING", 3)] + ([("SOURCING", count)] if count else [])
                assert (await db.execute(vendor_events)).all() == expected
    finally:
        await engine.dispose()


async def test_migration_preserves_rows_and_refuses_colliding_downgrade():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    revision = import_module("app.db.migrations.versions.046_vendor_return_evidence")
    original = import_module("app.db.migrations.versions.010_add_returns_data")
    try:
        async with engine.connect() as conn:
            # A transactional schema isolates the migration from application tables.
            schema = "return_event_" + uuid4().hex
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.execute(text("CREATE TABLE amazon_accounts (id uuid PRIMARY KEY)"))
            await conn.execute(text("CREATE TABLE vendor_sales_report_requests (id integer PRIMARY KEY)"))

            def migrate(connection, operation):
                with Operations.context(MigrationContext.configure(connection)):
                    operation()

            await conn.run_sync(migrate, original.upgrade)
            account_id = uuid4()
            await conn.execute(text("INSERT INTO amazon_accounts VALUES (:id)"), {"id": account_id})
            values = {"id": account_id}
            await conn.execute(
                text(
                    "INSERT INTO returns_data (account_id, return_date, quantity) "
                    "VALUES (:id, '2026-08-01', 2)"
                ),
                values,
            )
            await conn.run_sync(migrate, revision.upgrade)
            assert (
                await conn.scalar(text("SELECT quantity FROM returns_data WHERE distributor_view IS NULL"))
                == 2
            )
            await conn.execute(
                text(
                    "INSERT INTO returns_data (account_id, return_date, quantity, distributor_view) "
                    "VALUES (:id, '2026-08-01', 3, 'SOURCING')"
                ),
                values,
            )
            with pytest.raises(DBAPIError, match="different distributor views"):
                async with conn.begin_nested():
                    await conn.run_sync(migrate, revision.downgrade)
            assert (
                await conn.execute(text("SELECT quantity FROM returns_data ORDER BY quantity"))
            ).scalars().all() == [2, 3]
            await conn.execute(text("DELETE FROM returns_data WHERE distributor_view = 'SOURCING'"))
            await conn.run_sync(migrate, revision.downgrade)
            assert await conn.scalar(text("SELECT quantity FROM returns_data")) == 2
    finally:
        await engine.dispose()
