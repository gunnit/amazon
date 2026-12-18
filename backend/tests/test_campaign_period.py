"""Original-format campaign batches never extend daily coverage."""
import csv
import io
import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.amazon_account import AmazonAccount, AccountType
from app.models.advertising import AdvertisingCampaign, AdvertisingMetrics, AdvertisingReportRequest
from app.models.campaign_period import CampaignPeriod
from app.models.user import Organization
from app.services.campaign_period import HEADERS, import_period, list_periods, parse_period

START = date(2024, 1, 1)
END = date(2024, 2, 29)


def campaign(cid="17", **changes):
    return {"Intervallo di date": "1 gen 2024 - 29 feb 2024", "ID account inserzionista": '="test.account"',
            "Prodotto pubblicitario": "Sponsored Products", "ID della campagna": f'="{cid}"',
            "Valuta budget": "EUR", "Impressioni": "100", "Clic": "3", "Costo totale": "2.90000",
            "Vendite": "15.11", "Acquisti": "1", **changes}


def export(*rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=HEADERS)
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


@pytest.mark.parametrize("changes", [
    {"Intervallo di date": "31 feb 2024 - 5 mar 2024"},
    {"Intervallo di date": "2 mar 2024 - 1 mar 2024"},
    {"Intervallo di date": "1 gen 2024 - 1 gen 2025"},
    {"ID della campagna": "=1+2"}, {"Prodotto pubblicitario": "unknown"},
    {"Costo totale": "NaN"}, {"Costo totale": "-1"}, {"Acquisti": "1.5"}, {"Clic": ""},
])
def test_reject_bad_period_rows(changes):
    with pytest.raises(ValueError):
        parse_period(export(campaign(**changes)), date(2025, 1, 1))


def test_no_empty_duplicate_or_mixed_advertisers():
    for raw in (b"wrong", export(), export(campaign(), campaign()),
                export(campaign(), campaign("18", **{"ID account inserzionista": "different"}))):
        with pytest.raises(ValueError):
            parse_period(raw, date(2025, 1, 1))


@pytest_asyncio.fixture
async def fixture():
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("PostgreSQL required")
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            org = Organization(name="Example", slug=uuid4().hex)
            db.add(org)
            await db.flush()
            account = AmazonAccount(organization_id=org.id, account_type=AccountType.VENDOR, account_name="Example",
                                    marketplace_id="APJ6JRA9NG5V4", marketplace_country="IT", advertising_profile_id="987")
            db.add(account)
            await db.flush()
            ads = [AdvertisingCampaign(account_id=account.id, campaign_id=cid, state="enabled", campaign_type="sponsoredProducts", campaign_name="Example")
                   for cid in ("17", "18")]
            db.add_all(ads)
            await db.flush()
            yield db, account, ads[0]
            await db.rollback()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_preview_replay_overlap_and_later_daily_evidence(fixture):
    db, account, ad = fixture
    async def count(model):
        return await db.scalar(select(func.count()).select_from(model).where(model.account_id == account.id))

    first, second = campaign(), campaign("18", **{"Intervallo di date": "3 gen 2024 - 1 feb 2024"})
    raw = export(first, second)
    check = await import_period(db, account, raw)
    assert check["spend"] == Decimal("5.80") and check["days"] == 0 and not check["applied"]
    assert await count(CampaignPeriod) == 0
    with pytest.raises(ValueError, match="changed"):
        await import_period(db, account, export(first), confirm=check["sha256"])
    assert (await import_period(db, account, raw, confirm=check["sha256"]))["applied"]
    for duplicate in (raw, export(second, first)):
        assert (await import_period(db, account, duplicate))["duplicate"]
    assert await count(CampaignPeriod) == 1
    assert await count(AdvertisingReportRequest) == 0
    assert await db.scalar(select(AdvertisingMetrics.date).where(AdvertisingMetrics.campaign_id == ad.id)) is None
    with pytest.raises(ValueError, match="overlap"):
        await import_period(db, account, export(second))
    with pytest.raises(ValueError, match="Advertiser"):
        await import_period(db, account, export(campaign(**{"ID account inserzionista": "changed"})))
    periods = await list_periods(db, account, START, END)
    assert periods[0]["in_range"] and not periods[0]["daily_overlap"]
    assert periods[0]["campaigns"][1]["start"] == "2024-01-03"
    assert not (await list_periods(db, account, START, START))[0]["in_range"]
    assert await list_periods(db, account, date(2024, 3, 1), date(2024, 4, 1)) == []
    db.add(AdvertisingMetrics(campaign_id=ad.id, date=END, cost=Decimal("1")))
    await db.flush()
    assert (await list_periods(db, account, START, END))[0]["daily_overlap"]


@pytest.mark.asyncio
async def test_protect_account_scope_and_daily_reports(fixture):
    db, account, ad = fixture
    for row in (campaign("88"), campaign(**{"Valuta budget": "USD"}),
                campaign(**{"Prodotto pubblicitario": "Sponsored Brands"})):
        with pytest.raises(ValueError):
            await import_period(db, account, export(row))
    db.add(AdvertisingMetrics(campaign_id=ad.id, date=START, cost=Decimal("1")))
    await db.flush()
    with pytest.raises(ValueError, match="Daily campaign"):
        await import_period(db, account, export(campaign()))
    account.advertising_profile_id = None
    with pytest.raises(ValueError, match="profile"):
        await import_period(db, account, export(campaign()))
