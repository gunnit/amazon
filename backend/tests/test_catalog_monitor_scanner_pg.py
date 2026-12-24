"""Daily catalogue scan against Postgres (skipped without TEST_DATABASE_URL).

Checks what the in-memory fakes cannot: per-product savepoints keep a database
error on one product from breaking the rest of the scan, and the real
repository neither duplicates anomalies nor versions across scans. The scan
commits, so the test deletes its organisation (cascading to everything it
created) and its image and product-type cache rows at the end.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import copy
import io
import json
import os
import pathlib
import uuid

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.catalog_monitor import _list_anomalies, anomaly_out
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType, AmazonAccount
from app.models.catalog_monitor import ImageCheck, ProductTypeDefinitionCache
from app.models.listing_quality import ListingQualitySnapshot
from app.models.product import Product
from app.models.user import Organization
from app.services.catalog_monitor.content import content_from_catalog
from app.services.catalog_monitor.repository import CatalogMonitorRepository
from app.services.catalog_monitor import scanner
from app.services.catalog_monitor.scanner import CatalogScanService

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)

MKT = "APJ6JRA9NG5V4"
FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "catalog_monitor" / "catalog_vendor_minimal.json"


@pytest_asyncio.fixture
async def session_factory():
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()


@pytest_asyncio.fixture
async def account(session_factory):
    tag = uuid.uuid4().hex[:12]
    async with session_factory() as db:
        org = Organization(name=f"Org {tag}", slug=f"org-{tag}")
        db.add(org)
        await db.flush()
        acc = AmazonAccount(
            organization_id=org.id,
            account_name=f"Acc {tag}",
            account_type=AccountType.SELLER,
            marketplace_id=MKT,
            marketplace_country="IT",
            seller_id="SELLER1",
        )
        db.add(acc)
        await db.flush()
        for asin in ("B0TEST0001", "B0TEST0002", "B0TEST0003"):
            db.add(Product(account_id=acc.id, asin=asin, is_active=True))
        await db.commit()
    yield acc, tag
    async with session_factory() as db:
        await db.execute(delete(Organization).where(Organization.id == acc.organization_id))
        await db.execute(delete(ImageCheck).where(ImageCheck.url.contains(tag)))
        await db.execute(
            delete(ProductTypeDefinitionCache).where(
                ProductTypeDefinitionCache.product_type == f"PT_{tag}"
            )
        )
        await db.commit()


def _item(asin: str, tag: str, title: str = "TESTBRAND Vendor di prova") -> dict:
    payload = json.loads(FIXTURE.read_text())
    payload["asin"] = asin
    payload["attributes"]["item_name"][0]["value"] = title
    payload["productTypes"][0]["productType"] = f"PT_{tag}"
    for image in payload["images"][0]["images"]:
        image["link"] = image["link"].replace("example.test", f"{tag}.example.test")
    return payload


class Client:
    def __init__(self, catalog):
        self.catalog = catalog

    def get_catalog_item_full(self, asin):
        return copy.deepcopy(self.catalog[asin])

    def get_product_type_definition(self, product_type, seller_id=None, locale="it_IT"):
        return {"schema": {"link": {"resource": "https://example.test/schema.json"}}}

    def fetch_json_schema(self, url):
        return {"required": ["item_name", "brand"], "properties": {}}


async def _png(url: str) -> bytes:
    img = Image.new("RGB", (100, 100), "white")
    img.paste((20, 20, 20), (5, 5, 95, 95))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _service(db, client):
    return CatalogScanService(
        db, client_factory=lambda account, org: client, image_fetch=_png, sleep=lambda _s: None
    )


@pytest.mark.asyncio
async def test_scan_on_postgres_isolates_a_failing_product_and_keeps_anomalies_unique(
    session_factory, account
):
    acc, tag = account
    broken = _item("B0TEST0002", tag)
    broken["attributes"]["color"] = [{"value": float("nan"), "marketplace_id": MKT}]  # not JSON
    client = Client(
        {
            "B0TEST0001": _item("B0TEST0001", tag, title="TESTBRAND Titolo cambiato"),
            "B0TEST0002": broken,
            "B0TEST0003": _item("B0TEST0003", tag),
        }
    )
    async with session_factory() as db:
        await CatalogMonitorRepository(db).upsert_baseline(
            acc.id, "B0TEST0001", content_from_catalog(_item("B0TEST0001", tag), MKT),
            "live_snapshot", None,
        )
        await db.commit()
        first = await _service(db, client).scan_account(acc)

    assert (first.scanned, first.failed, first.new_versions) == (2, 1, 2)
    assert first.errors[0].startswith("B0TEST0002")
    assert first.anomalies_opened == 1

    async with session_factory() as db:
        second = await _service(db, client).scan_account(acc)
        open_ = await CatalogMonitorRepository(db).open_anomalies(acc.id)
        snapshots = (
            await db.execute(
                select(ListingQualitySnapshot.asin).where(ListingQualitySnapshot.account_id == acc.id)
            )
        ).scalars().all()
        image_rows = (
            await db.execute(
                select(func.count()).select_from(ImageCheck).where(ImageCheck.url.contains(tag))
            )
        ).scalar()

    assert (second.scanned, second.failed, second.new_versions) == (2, 1, 0)
    assert second.anomalies_opened == 0
    assert list(open_) == [("B0TEST0001", "content_changed", "title")]
    assert sorted(snapshots) == ["B0TEST0001", "B0TEST0003"]
    assert image_rows == 1


@pytest.mark.asyncio
async def test_catalog_missing_without_baseline_is_persistent_and_only_resolves_on_verified_return(
    session_factory, account
):
    acc, tag = account
    asin = "B0TEST0001"
    original = _item(asin, tag)
    client = Client({asin: original})

    async def scan():
        async with session_factory() as db:
            return await _service(db, client).scan_account(acc, [asin])

    async def rows(kind, status="open", search=asin):
        async with session_factory() as db:
            return [anomaly_out(a, title) for a, title in await _list_anomalies(
                db, acc.id, kind, (status,), search,
            )]

    async def verified():
        async with session_factory() as db:
            versions = await CatalogMonitorRepository(db).versions(acc.id, asin)
            snapshot = await db.scalar(select(ListingQualitySnapshot).where(
                ListingQualitySnapshot.account_id == acc.id, ListingQualitySnapshot.asin == asin,
            ))
            return [v.id for v in versions], snapshot.created_at, snapshot.components

    assert (await scan()).scanned == 1
    prior = await verified()

    def missing(_asin):
        sdk_error = Exception()
        sdk_error.amzn_code = "NOT_FOUND"
        raise AmazonAPIError("not found", error_code=404) from sdk_error

    client.get_catalog_item_full = missing
    first = await scan()
    assert (first.failed, first.scanned, first.anomalies_opened) == (1, 0, 1)
    [alert] = await rows("content_changed")
    assert (alert.kind, alert.field, alert.change) == ("catalog_missing", "catalog_item", "missing")
    assert alert.live_value == {"code": "NOT_FOUND", "marketplace_id": MKT}
    assert (await scan()).anomalies_opened == 0
    [again] = await rows("catalog_missing")
    assert again.id == alert.id and again.last_seen_at >= alert.last_seen_at
    assert not await rows("catalog_missing", search="B0TEST0002")
    client.get_catalog_item_full = lambda _: {"asin": asin}
    assert (await scan()).failed == 1
    assert (await rows("catalog_missing"))[0].id == alert.id
    assert await verified() == prior

    client.get_catalog_item_full = lambda _: original
    successful = await scan()
    assert (successful.scanned, successful.new_versions, successful.anomalies_resolved) == (1, 0, 1)
    assert not await rows("content_changed")
    assert (await rows("catalog_missing", status="resolved"))[0].id == alert.id


@pytest.mark.asyncio
async def test_two_instances_only_read_each_product_once(account, session_factory, monkeypatch):
    acc, _ = account
    seen = []
    first_started, release = asyncio.Event(), asyncio.Event()

    async def record(self, account, asins):
        seen.append(asins)
        first_started.set()
        await release.wait()
        day = datetime.now(timezone.utc).date()
        for asin in ("B0TEST0001", "B0TEST0002", "B0TEST0003"):
            self.db.add(ListingQualitySnapshot(account_id=acc.id, asin=asin, snapshot_date=day, score=75))
            await self.db.commit()
        return scanner.ScanSummary(account_id=account.id, scanned=3)

    monkeypatch.setattr(scanner.CatalogScanService, "scan_account", record)
    one = asyncio.create_task(scanner._scan_account_by_id(acc.id, session_factory, scheduled=True))
    await asyncio.wait_for(first_started.wait(), timeout=5)
    two = asyncio.create_task(scanner._scan_account_by_id(acc.id, session_factory, scheduled=True))
    try:
        # A different account can still be scanned while this account is busy.
        async with scanner._account_scan_lock(uuid.uuid4(), session_factory):
            await asyncio.sleep(.1)
            assert seen == [None] and not two.done()
    finally:
        release.set()
    results = await asyncio.wait_for(asyncio.gather(one, two), timeout=5)
    assert [r.scanned for r in results] == [3, 0]
    assert seen == [None]


@pytest.mark.asyncio
async def test_partial_progress_and_manual_rescan(account, session_factory, monkeypatch):
    acc, _ = account
    today = datetime.now(timezone.utc).date()
    async with session_factory() as db:
        for i, day in [(1, today), (2, today - timedelta(days=1))]:
            db.add(ListingQualitySnapshot(account_id=acc.id, asin=f"B0TEST000{i}", snapshot_date=day, score=50))
        await db.commit()
    calls = []

    async def record(self, account, asins):
        calls.append((asins, self.recover_families))
        return scanner.ScanSummary(account_id=account.id)

    monkeypatch.setattr(scanner.CatalogScanService, "scan_account", record)
    await scanner._scan_account_by_id(acc.id, session_factory, scheduled=True)
    await scanner._scan_account_by_id(acc.id, session_factory)
    await scanner._scan_account_by_id(acc.id, session_factory, ["B0TEST0001"])
    assert calls == [(["B0TEST0002", "B0TEST0003"], True), (None, False), (["B0TEST0001"], False)]


@pytest.mark.asyncio
async def test_restart_recovery_uses_committed_observations_across_sessions(account, session_factory, monkeypatch):
    acc, _ = account
    now = datetime.now(timezone.utc)
    day = now.date()
    monkeypatch.setattr(scanner.settings, "CATALOG_SCAN_ACCOUNT_IDS", str(acc.id))
    async with session_factory() as db:
        assert await scanner._recovery_account_ids(db) == [acc.id]
        assert await scanner._daily_remaining(db, acc.id, day) is None
        db.add(ListingQualitySnapshot(account_id=acc.id, asin="B0TEST0001", snapshot_date=day, score=70))
        repo = CatalogMonitorRepository(db)
        for asin, stamp in [("B0TEST0002", now), ("B0TEST0003", now - timedelta(days=1))]:
            await repo.open_or_touch_anomaly(
                acc.id, asin, scanner.CATALOG_MISSING, scanner.CATALOG_ITEM_FIELD,
                None, {"code": "NOT_FOUND"}, stamp,
            )
        await db.commit()

    async with session_factory() as db:
        assert await scanner._daily_remaining(db, acc.id, day) == ["B0TEST0003"]
        assert await scanner._recovery_account_ids(db) == [acc.id]
        monkeypatch.setattr(scanner.settings, "CATALOG_SCAN_ACCOUNT_IDS", str(uuid.uuid4()))
        assert await scanner._recovery_account_ids(db) == []
        monkeypatch.setattr(scanner.settings, "CATALOG_SCAN_ACCOUNT_IDS", str(acc.id))
        db.add(ListingQualitySnapshot(account_id=acc.id, asin="B0TEST0003", snapshot_date=day, score=70))
        await db.commit()

    async with session_factory() as db:
        assert await scanner._recovery_account_ids(db) == []
        assert await scanner._daily_remaining(db, acc.id, day) == []
        assert await scanner._daily_remaining(db, acc.id, day + timedelta(days=1)) is None
        assert await db.scalar(select(func.count()).select_from(ListingQualitySnapshot).where(
            ListingQualitySnapshot.account_id == acc.id,
        )) == 2


@pytest.mark.asyncio
async def test_lock_released_after_exception(session_factory):
    aid = uuid.uuid4()
    with pytest.raises(RuntimeError):
        async with scanner._account_scan_lock(aid, session_factory):
            raise RuntimeError("interrupted worker")

    async def reacquire():
        async with scanner._account_scan_lock(aid, session_factory):
            pass

    await asyncio.wait_for(reacquire(), timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [1, 3])
async def test_restart_before_family_pass_finishes_remaining_products_and_all_families(
    account, session_factory, monkeypatch, committed
):
    acc, _ = account
    monkeypatch.setattr(scanner.settings, "CATALOG_SCAN_ACCOUNT_IDS", str(acc.id))
    asins = ["B0TEST0001", "B0TEST0002", "B0TEST0003"]
    today = datetime.now(timezone.utc).date()
    product_calls = []
    family_calls = []

    async def interrupt(self, account, selected):
        assert selected is None
        for asin in asins[:committed]:
            self.db.add(ListingQualitySnapshot(account_id=acc.id, asin=asin, snapshot_date=today, score=55))
        await self.db.commit()
        raise RuntimeError("worker stopped")

    async def product(self, run, row, prefetched=None):
        product_calls.append(row.asin)
        self.db.add(ListingQualitySnapshot(account_id=acc.id, asin=row.asin, snapshot_date=today, score=55))
        await self.db.commit()

    async def families(self, run, scanned, subset):
        family_calls.append((scanned, subset))

    with monkeypatch.context() as patch:
        patch.setattr(scanner.CatalogScanService, "scan_account", interrupt)
        with pytest.raises(RuntimeError, match="worker stopped"):
            await scanner._scan_account_by_id(acc.id, session_factory, scheduled=True)

    async with session_factory() as db:
        assert await scanner._recovery_account_ids(db) == [acc.id]

    original = scanner.CatalogScanService.__init__

    def offline(self, db, **kwargs):
        original(self, db, client_factory=lambda *args: Client({}), sleep=lambda _: None, **kwargs)

    monkeypatch.setattr(scanner.CatalogScanService, "__init__", offline)
    monkeypatch.setattr(scanner.CatalogScanService, "_scan_product", product)
    monkeypatch.setattr(scanner.CatalogScanService, "_check_families", families)
    await scanner._scan_account_by_id(acc.id, session_factory, scheduled=True)
    await scanner._scan_account_by_id(acc.id, session_factory, scheduled=True)
    assert product_calls == asins[committed:]
    assert family_calls == [(set(asins), False)]
    async with session_factory() as db:
        assert await scanner._recovery_account_ids(db) == []
        assert await db.get(scanner.CatalogScanCheckpoint, acc.id) is None


@pytest.mark.asyncio
async def test_failed_variation_keeps_checkpoint_until_the_family_check_succeeds(
    account, session_factory, monkeypatch
):
    acc, _ = account
    today = datetime.now(timezone.utc).date()
    asins = ["B0TEST0001", "B0TEST0002", "B0TEST0003"]
    async with session_factory() as db:
        for asin in asins:
            db.add(ListingQualitySnapshot(account_id=acc.id, asin=asin, snapshot_date=today, score=55))
        db.add(scanner.CatalogScanCheckpoint(account_id=acc.id, snapshot_date=today))
        await CatalogMonitorRepository(db).create_family_baseline_if_absent(acc.id, "PARENT", None, asins)
        await db.commit()

    calls = []

    async def check(self, run, parent, *args, **kwargs):
        calls.append(parent)
        if len(calls) == 1:
            raise RuntimeError("transient error")
        return 0, 0

    original = scanner.CatalogScanService.__init__

    def offline(self, db, **kwargs):
        original(self, db, client_factory=lambda *args: Client({}), **kwargs)

    monkeypatch.setattr(scanner.CatalogScanService, "__init__", offline)
    monkeypatch.setattr(scanner.CatalogScanService, "_check_family", check)
    monkeypatch.setattr(scanner.CatalogScanService, "_relationships_only", lambda *args: None)
    for expected in (1, 0, 0):
        summary = await scanner._scan_account_by_id(acc.id, session_factory, scheduled=True)
        assert summary.failed_families == expected
        assert summary.scanned == 0
    assert calls == ["PARENT", "PARENT"]
