"""Daily catalogue scan (R1-R3) with an in-memory repository and a fake SP-API client.

No database, no network: the repository keeps rows in dicts, the client serves
the Task 3 fixtures, and image downloads come from an injected coroutine.
"""
import copy
import io
import json
import pathlib
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from app.config import settings
from app.core.exceptions import AmazonAPIError
from app.models.amazon_account import AccountType
from app.models.catalog_monitor import CatalogAnomaly, ImageCheck, ListingContentVersion
from app.services import extraction_runner
from app.services.catalog_monitor import scanner
from app.services.catalog_monitor.content import (
    content_from_catalog,
    content_hash,
    content_to_dict,
    with_aplus,
)
from app.services.catalog_monitor.keywords import resolve_main_keywords
from app.services.catalog_monitor.repository import CatalogMonitorRepository
from app.services.catalog_monitor.rules import RULE_KEYS, evaluation_to_dict
from app.services.catalog_monitor.scanner import CatalogScanService, ScanSummary

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "catalog_monitor"
MKT = "APJ6JRA9NG5V4"
DAY = date(2026, 11, 21)
PARENT = "B0TEST0100"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def _child(asin: str = "B0TEST0001", parents=(PARENT,)) -> dict:
    payload = _fixture("catalog_child")
    payload["asin"] = asin
    rels = payload["relationships"][0]["relationships"]
    if parents:
        rels[0]["parentAsins"] = list(parents)
    else:
        rels.clear()
    return payload


def _vendor_item(asin: str = "B0TEST0004") -> dict:
    payload = _fixture("catalog_vendor_minimal")
    payload["asin"] = asin
    return payload


def _png(fill: float = 0.9) -> bytes:
    img = Image.new("RGB", (100, 100), "white")
    side = int(100 * fill)
    offset = (100 - side) // 2
    img.paste((20, 20, 20), (offset, offset, offset + side, offset + side))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _fetcher(data: bytes | None = None, exc: Exception | None = None):
    calls: list[str] = []

    async def fetch(url: str) -> bytes:
        calls.append(url)
        if exc is not None:
            raise exc
        return data if data is not None else _png()

    fetch.calls = calls
    return fetch


class _Result:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalar_one_or_none(self):
        return None

    def scalar(self):
        return None

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


class _Savepoint:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeDb:
    """Every query finds nothing (or ``rows``); writes are recorded."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.added: list = []
        self.commits = 0

    async def execute(self, _stmt):
        return _Result(self.rows)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass

    def begin_nested(self):
        return _Savepoint()


class FakeRepo(CatalogMonitorRepository):
    """Dict-backed repository with the same contract as the Postgres one."""

    def __init__(self, products, capability=None, baselines=None, families=None):
        super().__init__(db=None)
        self.products = list(products)
        self.cap = capability
        self.baseline_rows = dict(baselines or {})
        self.families = list(families or [])
        self.versions_by_asin: dict[str, list[ListingContentVersion]] = {}
        self.anomalies: list[CatalogAnomaly] = []
        self.snapshots: dict[tuple[str, date], dict] = {}

    async def products_to_scan(self, account_id):
        return sorted(self.products, key=lambda p: p.asin)

    async def latest_versions(self, account_id, asins=None):
        latest = {asin: rows[-1] for asin, rows in self.versions_by_asin.items() if rows}
        if asins is not None:
            latest = {asin: row for asin, row in latest.items() if asin in asins}
        return latest

    async def save_version(self, account_id, asin, content, seen_at):
        digest = content_hash(content)
        rows = self.versions_by_asin.setdefault(asin, [])
        if rows and rows[-1].content_hash == digest:
            rows[-1].last_seen_at = seen_at
            return rows[-1], False
        row = ListingContentVersion(
            account_id=account_id,
            asin=asin,
            content_hash=digest,
            content=content_to_dict(content),
            first_seen_at=seen_at,
            last_seen_at=seen_at,
        )
        rows.append(row)
        return row, True

    async def baselines(self, account_id, asins=None):
        self.baseline_calls = getattr(self, "baseline_calls", []) + [asins]
        return {a: r for a, r in self.baseline_rows.items() if asins is None or a in asins}

    async def upsert_baseline(self, account_id, asin, content, source, user_id):
        self.baseline_rows[asin] = SimpleNamespace(content=content_to_dict(content), source=source)

    async def family_baselines(self, account_id):
        return list(self.families)

    async def approved_variation_parent_links(self, account_id, source):
        return {
            asin: (row.content["parent_asins"], row.content["variation_theme"])
            for asin, row in self.baseline_rows.items()
            if getattr(row, "source", None) == source and row.content.get("parent_asins")
        }

    async def create_family_baseline_if_absent(self, account_id, parent_asin, theme, children):
        if any(family.parent_asin == parent_asin for family in self.families):
            return False
        self.families.append(_family(children, parent_asin, theme, is_partial=True))
        return True

    async def open_anomalies(self, account_id):
        return {(a.asin, a.kind, a.field): a for a in self.anomalies if a.status != "resolved"}

    async def open_or_touch_anomaly(
        self, account_id, asin, kind, field, baseline_value, live_value, now
    ):
        existing = (await self.open_anomalies(account_id)).get((asin, kind, field))
        if existing is not None:
            existing.last_seen_at = now
            existing.live_value = live_value
            return existing, False
        anomaly = CatalogAnomaly(
            account_id=account_id,
            asin=asin,
            kind=kind,
            field=field,
            baseline_value=baseline_value,
            live_value=live_value,
            status="open",
            detected_at=now,
            last_seen_at=now,
        )
        self.anomalies.append(anomaly)
        return anomaly, True

    async def resolve_anomaly(self, anomaly, now):
        anomaly.status = "resolved"
        anomaly.resolved_at = now

    async def save_quality_snapshot(self, account_id, asin, evaluation, day, health, checked_at):
        from app.services.catalog_monitor.listing_health import listing_health_snapshot

        previous = self.snapshots.get((asin, day), {}).get("listing_health")
        self.snapshots[(asin, day)] = evaluation_to_dict(evaluation)
        self.snapshots[(asin, day)]["listing_health"] = listing_health_snapshot(health, checked_at, previous)

    async def rule_overrides(self, organization_id):
        return []

    async def capability(self, account_id):
        return self.cap

    # helpers for assertions
    def open_rows(self):
        return [a for a in self.anomalies if a.status != "resolved"]

    def rules(self, asin, day=DAY):
        return {r["key"]: r for r in self.snapshots[(asin, day)]["results"]}


class FakeClient:
    def __init__(self, catalog, listings=None, aplus=None, required=("item_name", "brand")):
        self.catalog = dict(catalog)
        self.listings = dict(listings or {})
        self.aplus = dict(aplus or {})
        self.required = list(required)
        self.fail: set[tuple[str, str]] = set()
        self.calls: list[tuple[str, str]] = []

    def _check(self, name, key):
        self.calls.append((name, key))
        if (name, key) in self.fail:
            raise AmazonAPIError(f"{name} failed for {key}", error_code="SERVER_ERROR")

    def get_catalog_item_full(self, asin):
        self._check("catalog", asin)
        if asin not in self.catalog:
            raise AmazonAPIError(f"{asin} not found", error_code="NOT_FOUND")
        return copy.deepcopy(self.catalog[asin])

    def get_listing(self, seller_id, sku, included_data=None):
        self._check("listing", sku)
        return copy.deepcopy(self.listings[sku])

    def get_aplus_publish_record_count(self, asin):
        self._check("aplus", asin)
        return self.aplus.get(asin, 0)

    def get_aplus_content_for_asin(self, asin):
        count = self.get_aplus_publish_record_count(asin)
        return {"aplus_module_count": count, "publish_record_count": count}

    def get_product_type_definition(self, product_type, seller_id=None, locale="it_IT"):
        self._check("ptd", product_type)
        return {"schema": {"link": {"resource": "https://example.test/schema.json"}}}

    def fetch_json_schema(self, url):
        return {"required": list(self.required), "properties": {n: {} for n in self.required}}

    def count(self, name):
        return sum(1 for call, _ in self.calls if call == name)


def _account(kind=AccountType.SELLER, seller_id="SELLER1"):
    return SimpleNamespace(
        id=uuid4(),
        organization_id=uuid4(),
        account_type=kind,
        seller_id=seller_id,
        marketplace_id=MKT,
        account_name="Test account",
    )


def _product(asin, sku=None, main_keyword=None, source=None):
    return SimpleNamespace(
        asin=asin, sku=sku, main_keyword=main_keyword, main_keyword_source=source, is_active=True
    )


def _capability(aplus_ok=True, vendor_code=None):
    results = {
        "catalog_items": {"ok": True, "error": None},
        "listings_read": {"ok": True, "error": None},
        "product_type_definitions": {"ok": True, "error": None},
        "aplus": {"ok": aplus_ok, "error": None if aplus_ok else "denied"},
        "feeds": {"ok": True, "error": None},
    }
    return SimpleNamespace(results=results, vendor_code=vendor_code)


def _baseline(payload):
    return SimpleNamespace(content=content_to_dict(content_from_catalog(payload, MKT)))


def _family(children, parent=PARENT, theme="COLOR", is_partial=False):
    return SimpleNamespace(
        parent_asin=parent, variation_theme=theme, child_asins=list(children), is_partial=is_partial
    )


def _service(repo, client, fetch=None, db=None, sleeps=None):
    return CatalogScanService(
        db if db is not None else FakeDb(),
        repo=repo,
        client_factory=lambda account, organization: client,
        image_fetch=fetch or _fetcher(),
        sleep=sleeps.append if sleeps is not None else (lambda _s: None),
        today=lambda: DAY,
    )


# ---- R1: content and traffic lights ----


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["unchecked", "transient", "expired"])
async def test_scan_checks_aplus_without_manual_preflight(access):
    asin = "B0TEST0001"
    cap = _capability(False) if access != "unchecked" else None
    if access == "transient":
        cap.results["aplus"]["error"] = "TimeoutError"
    if access == "expired":
        cap.checked_at = datetime.now(timezone.utc) - timedelta(days=2)
    repo = FakeRepo([_product(asin)], capability=cap)
    client = FakeClient({asin: _child()}, aplus={asin: 5})

    summary = await _service(repo, client).scan_account(_account())

    assert summary.aplus_read == 1 and client.count("aplus") == 1
    assert repo.rules(asin)["aplus"]["state"] == "green"
    assert summary.aplus_reasons == {}
    assert summary.listings_reasons == {"missing_sku": 1}
    assert repo.rules(asin)["backend_keywords"]["details"]["reason"] == "missing_sku"


@pytest.mark.asyncio
@pytest.mark.parametrize("code,reason", [("Forbidden", "access_denied"), ("THROTTLED", "rate_limited")])
async def test_account_aplus_failure_is_bounded_and_explained(code, reason):
    asins = ["B0TEST0001", "B0TEST0002"]
    repo = FakeRepo([_product(a) for a in asins])
    client = FakeClient({a: _child(a) for a in asins})

    def denied(asin):
        client._check("aplus", asin)
        raise AmazonAPIError("Private upstream error", error_code=code)
    client.get_aplus_content_for_asin = denied
    summary = await _service(repo, client).scan_account(_account())
    assert (summary.scanned, summary.failed, summary.aplus_read) == (2, 0, 0)
    assert client.count("aplus") == 1
    assert summary.to_dict()["aplus_reasons"] == {reason: 2}
    for asin in asins:
        result = repo.rules(asin)["aplus"]
        assert (result["state"], result["code"], result["details"]) == ("grey", "unavailable", {"reason": reason})


@pytest.mark.asyncio
async def test_partial_document_does_not_prevent_the_next_asin_or_count_as_missing():
    first, second = "B0TEST0001", "B0TEST0002"
    repo = FakeRepo([_product(first), _product(second)])
    client = FakeClient({a: _child(a) for a in (first, second)})
    client.get_aplus_content_for_asin = lambda a: (
        {"publish_record_count": 1} if a == first else {"publish_record_count": 0, "aplus_module_count": 0}
    )
    summary = await _service(repo, client).scan_account(_account())
    assert summary.aplus_read == 1 and summary.aplus_reasons == {"incomplete": 1}
    assert repo.rules(first)["aplus"]["state"] == "grey"
    assert repo.rules(second)["aplus"]["code"] == "missing"


@pytest.mark.asyncio
async def test_scan_scores_listing_text_only_in_quality_and_partial_keywords_stay_unknown():
    asin, sku = "B0TEST0004", "FIRST"
    repo = FakeRepo([_product(asin, sku)])
    listing = {"sku": sku, "summaries": [{"marketplaceId": MKT, "asin": asin}],
               "attributes": {"item_highlights": [{"value": "Fresh listing text", "marketplace_id": MKT}]}}
    client = FakeClient({asin: _vendor_item()}, listings={sku: listing})
    account = _account()
    await _service(repo, client).scan_account(account)
    assert repo.rules(asin)["item_highlights"]["state"] == "green"
    assert not repo.versions_by_asin[asin][-1].content.get("item_highlights")
    del listing["attributes"]
    await _service(repo, client).scan_account(account)
    assert repo.rules(asin)["backend_keywords"]["state"] == "grey"
    assert repo.rules(asin)["backend_keywords"]["details"]["reason"] == "incomplete"


@pytest.mark.asyncio
async def test_scan_resolves_only_current_unambiguous_listing_skus_for_scoring():
    ids = ["B0TEST0001", "B0TEST0002", "B0TEST0003", "B0TEST0004"]
    repo = FakeRepo([_product(a) for a in ids], capability=_capability(vendor_code="PARTY"))
    listing = _fixture("listing_seller")
    client = FakeClient({a: _child(a) for a in ids}, listings={listing["sku"]: listing})

    def found(asin, sku, market=MKT):
        return {"sku": sku, "summaries": [{"asin": asin, "marketplaceId": market}]}

    def search(party, asins):
        assert party == "PARTY" and asins == ids
        return [found(ids[0], listing["sku"]), found(ids[1], "OTHER", "FR"),
                found(ids[2], "ONE"), found(ids[2], "TWO"),
                found(ids[3], "SHARED"), found("B0TEST9999", "SHARED")]

    client.search_listings_by_asins = search
    summary = await _service(repo, client).scan_account(_account(AccountType.VENDOR, seller_id=None))
    assert summary.listings_read == client.count("listing") == 1
    assert repo.rules(ids[0])["backend_keywords"]["state"] != "grey"
    assert all(repo.rules(a)["backend_keywords"]["state"] == "grey" for a in ids[1:])
    assert all(not p.sku for p in repo.products)
    assert not repo.versions_by_asin[ids[0]][0].content.get("sku")


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_sku", [False, True])
async def test_unchecked_vendor_resolves_one_read_only_party_for_quality(monkeypatch, stored_sku):
    first, second = "B0TEST0001", "B0TEST0002"
    listing = _fixture("listing_seller")
    sku = listing["sku"]
    repo = FakeRepo([_product(first, sku if stored_sku else None), _product(second)])
    client = FakeClient({a: _child(a) for a in (first, second)}, listings={sku: listing})
    monkeypatch.setattr(scanner, "CATALOG_BATCH_SIZE", 1)

    def resolve():
        client._check("party", "")
        return "VENDOR"

    def search(party, asins):
        assert party == "VENDOR"
        # The second SKU does not match its claimed ASIN on the individual read.
        return [{"sku": sku, "summaries": [{"asin": asins[0], "marketplaceId": MKT}]}]

    client.resolve_vendor_code = resolve
    client.search_listings_by_asins = search
    result = await _service(repo, client).scan_account(_account(AccountType.VENDOR, seller_id=None))
    assert client.count("party") == 1 and result.listings_read == 1
    assert repo.rules(first)["backend_keywords"]["state"] != "grey"
    assert repo.rules(second)["backend_keywords"]["state"] == "grey"
    assert repo.cap is None and not repo.versions_by_asin[first][0].content.get("backend_keywords")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason", [(False, "missing_identity"), (True, "access_denied")])
async def test_unavailable_vendor_party_keeps_other_checks_running(failure, reason):
    ids = ["B0TEST0001", "B0TEST0002"]
    client = FakeClient({a: _child(a) for a in ids})

    def resolve():
        client._check("party", "")
        if failure:
            raise AmazonAPIError("private message", error_code="Forbidden")
        return None

    client.resolve_vendor_code = resolve
    repo = FakeRepo([_product(a) for a in ids])
    result = await _service(repo, client).scan_account(_account(AccountType.VENDOR, seller_id=None))
    assert client.count("party") == 1 and not client.count("listing")
    assert result.listings_reasons == {reason: 2}
    assert result.aplus_read == 2 and result.failed == 0


@pytest.mark.asyncio
async def test_scan_vendor_without_listing_access_uses_catalog_only():
    account = _account(AccountType.VENDOR, seller_id=None)
    repo = FakeRepo(
        [_product("B0TEST0004", sku="TEST-SKU-004")],
        capability=_capability(aplus_ok=False, vendor_code=None),
    )
    client = FakeClient({"B0TEST0004": _vendor_item()})

    summary = await _service(repo, client).scan_account(account)

    assert (summary.scanned, summary.failed, summary.errors) == (1, 0, [])
    assert client.count("listing") == 0
    assert client.count("aplus") == 0
    rules = repo.rules("B0TEST0004")
    assert rules["backend_keywords"]["state"] == "grey"
    assert rules["aplus"]["state"] == "grey"
    assert rules["title"]["state"] in ("green", "yellow")
    stored = repo.versions_by_asin["B0TEST0004"][0].content
    assert stored["title"] == "TESTBRAND Vendor di prova"


@pytest.mark.asyncio
async def test_quality_snapshot_saved_per_asin():
    account = _account()
    repo = FakeRepo(
        [
            _product("B0TEST0001", main_keyword="prodotto di prova", source="manual"),
            _product("B0TEST0004"),
        ]
    )
    client = FakeClient({"B0TEST0001": _child(), "B0TEST0004": _vendor_item()})

    summary = await _service(repo, client).scan_account(account)

    assert summary.scanned == 2 and summary.new_versions == 2
    assert set(repo.snapshots) == {("B0TEST0001", DAY), ("B0TEST0004", DAY)}
    snapshot = repo.snapshots[("B0TEST0001", DAY)]
    assert snapshot["asin"] == "B0TEST0001"
    assert isinstance(snapshot["score"], int)
    assert [r["key"] for r in snapshot["results"]] == list(RULE_KEYS)
    assert repo.rules("B0TEST0001")["title"]["details"]["keyword_checked"] is True
    assert repo.rules("B0TEST0004")["title"]["details"]["keyword_checked"] is False
    assert repo.rules("B0TEST0001")["main_image"]["state"] == "green"
    assert repo.rules("B0TEST0001")["attributes"]["state"] != "grey"


@pytest.mark.asyncio
async def test_image_download_failure_gives_grey_main_image():
    account = _account()
    repo = FakeRepo([_product("B0TEST0001")])
    client = FakeClient({"B0TEST0001": _child()})
    fetch = _fetcher(exc=httpx.ConnectError("unreachable"))

    summary = await _service(repo, client, fetch=fetch).scan_account(account)

    assert summary.scanned == 1 and summary.failed == 0
    main = repo.rules("B0TEST0001")["main_image"]
    assert main["state"] == "grey" and main["code"] == "analysis_failed"


@pytest.mark.asyncio
async def test_scan_continues_after_one_failed_asin():
    account = _account()
    repo = FakeRepo([_product("B0TEST0001"), _product("B0TEST0004")])
    client = FakeClient({"B0TEST0001": _child(), "B0TEST0004": _vendor_item()})
    client.fail.add(("catalog", "B0TEST0001"))

    summary = await _service(repo, client).scan_account(account)

    assert (summary.scanned, summary.failed) == (1, 1)
    assert len(summary.errors) == 1 and summary.errors[0].startswith("B0TEST0001")
    assert set(repo.snapshots) == {("B0TEST0004", DAY)}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [
    AmazonAPIError("NOT_FOUND", error_code="FORBIDDEN"),
    AmazonAPIError("NOT_FOUND", error_code=404),
    AmazonAPIError("NOT_FOUND", error_code="THROTTLED"),
    TimeoutError("NOT_FOUND"),
])
async def test_only_explicit_catalog_not_found_opens_or_refreshes_a_missing_item(failure):
    asin = "B0TEST0001"
    account = _account(AccountType.VENDOR, seller_id=None)
    repo = FakeRepo([_product(asin)])
    client = FakeClient({})
    service = _service(repo, client)
    missing = client.get_catalog_item_full

    def fail(_):
        raise failure

    client.get_catalog_item_full = fail
    assert (await service.scan_account(account)).failed == 1
    assert not repo.open_rows()
    client.get_catalog_item_full = missing
    assert (await service.scan_account(account)).anomalies_opened == 1
    [alert] = repo.open_rows()
    before = alert.last_seen_at
    client.get_catalog_item_full = fail
    assert (await service.scan_account(account)).failed == 1
    assert repo.open_rows() == [alert] and alert.last_seen_at == before
    assert repo.snapshots == {}



@pytest.mark.asyncio
async def test_catalog_calls_are_spaced_and_work_is_committed_per_product():
    account = _account()
    asins = [f"B0TEST{1000 + i}" for i in range(30)]
    repo = FakeRepo([_product(a) for a in asins])
    client = FakeClient({a: _vendor_item(a) for a in asins})
    db, sleeps, fetch = FakeDb(), [], _fetcher()

    summary = await _service(repo, client, fetch=fetch, db=db, sleeps=sleeps).scan_account(account)

    assert summary.scanned == 30
    assert sleeps == [settings.CATALOG_SCAN_REQUEST_INTERVAL_S] * 29
    assert db.commits >= 30  # every product is committed on its own
    # one image download and one image_checks row per URL per scan, one PTD lookup per type
    assert fetch.calls == ["https://example.test/img/MAIN-1000.jpg"]
    assert sum(isinstance(o, ImageCheck) for o in db.added) == 1
    assert client.count("ptd") == 1


# ---- R3: content changes against the baseline ----


def _changed_title(payload, title="TESTBRAND Titolo cambiato da terzi"):
    payload["attributes"]["item_name"][0]["value"] = title
    return payload


@pytest.mark.asyncio
async def test_scan_opens_anomaly_on_title_change_and_does_not_duplicate():
    account = _account()
    original = _child()
    repo = FakeRepo([_product("B0TEST0001")], baselines={"B0TEST0001": _baseline(original)})
    client = FakeClient({"B0TEST0001": _changed_title(_child())})
    service = _service(repo, client)

    first = await service.scan_account(account)
    second = await service.scan_account(account)

    assert first.anomalies_opened == 1 and second.anomalies_opened == 0
    [anomaly] = repo.open_rows()
    assert (anomaly.asin, anomaly.kind, anomaly.field) == ("B0TEST0001", "content_changed", "title")
    assert anomaly.baseline_value == "TESTBRAND Prodotto di prova 500 ml"
    assert anomaly.live_value == "TESTBRAND Titolo cambiato da terzi"
    assert len(repo.anomalies) == 1


@pytest.mark.asyncio
async def test_scan_resolves_anomaly_when_content_reverts():
    account = _account()
    original = _child()
    repo = FakeRepo([_product("B0TEST0001")], baselines={"B0TEST0001": _baseline(original)})
    client = FakeClient({"B0TEST0001": _changed_title(_child())})
    service = _service(repo, client)
    await service.scan_account(account)
    assert len(repo.open_rows()) == 1

    client.catalog["B0TEST0001"] = _child()
    summary = await service.scan_account(account)

    assert summary.anomalies_resolved == 1
    assert repo.open_rows() == []
    assert repo.anomalies[0].status == "resolved"


@pytest.mark.asyncio
async def test_failed_listing_or_aplus_call_creates_no_new_version():
    account = _account()
    repo = FakeRepo(
        [_product("B0TEST0001", sku="TEST-SKU-001")], capability=_capability(aplus_ok=True)
    )
    client = FakeClient(
        {"B0TEST0001": _child()},
        listings={"TEST-SKU-001": _fixture("listing_seller")},
        aplus={"B0TEST0001": 3},
    )
    service = _service(repo, client)
    first = await service.scan_account(account)
    assert first.new_versions == 1
    stored = repo.versions_by_asin["B0TEST0001"][0].content
    assert stored["backend_keywords"] == "parola uno parola due"
    assert stored["aplus_module_count"] == 3
    repo.baseline_rows["B0TEST0001"] = SimpleNamespace(content=copy.deepcopy(stored))

    client.fail |= {("listing", "TEST-SKU-001"), ("aplus", "B0TEST0001")}
    second = await service.scan_account(account)

    assert (second.scanned, second.failed) == (1, 0)
    assert second.new_versions == 0
    assert len(repo.versions_by_asin["B0TEST0001"]) == 1
    assert second.anomalies_opened == 0 and repo.open_rows() == []
    rules = repo.rules("B0TEST0001")
    # History retains the last observation, but today's score must reflect the failed read.
    assert rules["backend_keywords"]["state"] == "grey"
    assert second.listings_read == second.aplus_read == 0
    assert rules["aplus"]["state"] == "grey"


@pytest.mark.asyncio
async def test_approved_aplus_edit_with_unchanged_count_survives_failed_scan_then_accepts(monkeypatch):
    from app.services.catalog_monitor.baselines import accept_anomaly, approve_live_as_baseline

    asin = "B0TEST0001"
    account = _account()
    repo = FakeRepo([_product(asin)], capability=_capability())
    client = FakeClient({asin: _child()}, aplus={asin: 1})
    service = _service(repo, client)
    user = uuid4()
    await service.scan_account(account)
    await approve_live_as_baseline(repo, account.id, [asin], user)

    snapshot = {"fingerprint": "a" * 64, "document_count": 1, "module_count": 2, "publish_record_count": 1}
    def read(key):
        client._check("aplus", key)
        return {"aplus_module_count": 2, "publish_record_count": snapshot["publish_record_count"],
                "aplus_snapshot": snapshot.copy()}
    monkeypatch.setattr(client, "get_aplus_content_for_asin", read)
    # A complete read upgrades history but cannot invent details of an old, count-only approval.
    assert (await service.scan_account(account)).anomalies_opened == 0
    assert repo.baseline_rows[asin].content.get("aplus_snapshot") is None
    await approve_live_as_baseline(repo, account.id, [asin], user)
    snapshot["publish_record_count"] = 2  # Amazon paginated the same documents differently.
    assert (await service.scan_account(account)).new_versions == 0
    snapshot["fingerprint"] = "b" * 64
    changed = await service.scan_account(account)
    assert (changed.anomalies_opened, changed.new_versions) == (1, 1)
    anomaly, = repo.open_rows()
    assert anomaly.field == "aplus"
    assert anomaly.baseline_value["module_count"] == anomaly.live_value["module_count"] == 2
    assert anomaly.baseline_value["fingerprint"] != anomaly.live_value["fingerprint"]

    client.fail.add(("aplus", asin))
    old_seen = anomaly.last_seen_at
    failed_read = await service.scan_account(account)
    assert (failed_read.new_versions, failed_read.anomalies_resolved) == (0, 0)
    assert repo.open_rows() == [anomaly] and anomaly.last_seen_at == old_seen
    assert repo.rules(asin)["aplus"]["state"] == "grey"
    client.fail.clear()
    await accept_anomaly(repo, anomaly, user, datetime.now())
    assert repo.baseline_rows[asin].content["aplus_snapshot"] == snapshot
    assert (await service.scan_account(account)).anomalies_opened == 0


@pytest.mark.asyncio
async def test_empty_listing_payload_counts_as_not_fetched():
    account = _account()
    repo = FakeRepo([_product("B0TEST0001", sku="TEST-SKU-001")])
    client = FakeClient(
        {"B0TEST0001": _child()}, listings={"TEST-SKU-001": _fixture("listing_seller")}
    )
    service = _service(repo, client)
    await service.scan_account(account)

    client.listings["TEST-SKU-001"] = {}  # HTTP 200 without a body
    second = await service.scan_account(account)

    assert (second.scanned, second.new_versions) == (1, 0)
    [version] = repo.versions_by_asin["B0TEST0001"]
    assert version.content["backend_keywords"] == "parola uno parola due"
    assert repo.rules("B0TEST0001")["backend_keywords"]["state"] == "grey"
    health = repo.snapshots[("B0TEST0001", DAY)]["listing_health"]
    assert health["statuses"] == ["BUYABLE", "DISCOVERABLE"]
    assert health["statuses_observed_at"] and not health["statuses_read"] and not health["issues_read"]


# ---- R2: variation families ----


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_data", ["matching", "other_marketplace", "empty"])
async def test_scan_recovers_approved_family_without_parent_product(parent_data):
    account = _account(AccountType.VENDOR, seller_id=None)
    attached, detached, inactive, unrelated = "B0TEST0001", "B0TEST0002", "B0TEST0003", "B0TEST0004"
    parent = _fixture("catalog_parent")
    relationship_block = parent["relationships"][0]
    relationship_block["relationships"][0]["childAsins"] = [attached, inactive, unrelated]
    if parent_data == "other_marketplace":
        relationship_block["marketplaceId"] = "A1PA6795UKMFR9"
    elif parent_data == "empty":
        relationship_block["relationships"] = []
    repo = FakeRepo([_product(attached), _product(detached)])
    client = FakeClient({
        attached: _child(attached),
        detached: _child(detached, parents=()),
        inactive: _child(inactive),
        PARENT: parent,
    })
    service = _service(repo, client)

    await service.scan_account(account)
    assert repo.families == []
    for child in (attached, detached, inactive):
        row = _baseline(_child(child))
        row.source = "live_snapshot"
        repo.baseline_rows[child] = row
    approved = copy.deepcopy(repo.baseline_rows)

    summary = await service.scan_account(account)
    assert (summary.scanned, summary.failed) == (2, 0)
    [family] = repo.families
    assert family.parent_asin == PARENT and family.is_partial
    assert family.child_asins == [attached, detached, inactive]
    assert repo.baseline_rows == approved
    assert PARENT not in repo.versions_by_asin
    assert client.calls.count(("catalog", PARENT)) == 1
    assert [(a.asin, a.kind) for a in repo.open_rows()] == [(detached, "child_detached")]

    await service.scan_account(account)
    assert repo.families == [family]
    assert [(a.asin, a.kind) for a in repo.open_rows()] == [(detached, "child_detached")]


@pytest.mark.asyncio
async def test_detached_child_opens_variation_anomaly():
    account = _account()
    parent = _fixture("catalog_parent")
    parent["relationships"][0]["relationships"][0]["childAsins"] = ["B0TEST0001", "B0TEST0003"]
    repo = FakeRepo(
        [_product("B0TEST0001"), _product("B0TEST0002")],
        families=[_family(["B0TEST0001", "B0TEST0002", "B0TEST0003"])],
    )
    client = FakeClient(
        {
            "B0TEST0001": _child("B0TEST0001"),
            "B0TEST0002": _child("B0TEST0002", parents=()),
            "B0TEST0003": _child("B0TEST0003"),
            PARENT: parent,
        }
    )
    service = _service(repo, client)

    summary = await service.scan_account(account)

    assert summary.anomalies_opened == 1
    [anomaly] = repo.open_rows()
    assert (anomaly.asin, anomaly.kind, anomaly.field) == (
        "B0TEST0002",
        "child_detached",
        f"parent:{PARENT}",
    )
    # the parent and the unscanned child were read on demand, scanned ones were not re-read
    assert client.calls.count(("catalog", PARENT)) == 1
    assert client.calls.count(("catalog", "B0TEST0003")) == 1
    assert client.calls.count(("catalog", "B0TEST0001")) == 1

    client.catalog["B0TEST0002"] = _child("B0TEST0002")
    again = await service.scan_account(account)

    assert again.anomalies_resolved == 1 and again.anomalies_opened == 0
    assert repo.open_rows() == []


@pytest.mark.asyncio
async def test_partial_catalog_payload_neither_detaches_nor_resolves_child():
    """A payload without ``relationships`` is unknown for the family check.

    B0TEST0001 has an open detach anomaly and a stored version that still lists
    the parent: it must stay open (not resolved from stale data). B0TEST0002 has
    no anomaly: it must not get one (no false detach from the missing block).
    """
    account = _account()
    partial_1, partial_2 = _child("B0TEST0001"), _child("B0TEST0002")
    del partial_1["relationships"], partial_2["relationships"]
    repo = FakeRepo(
        [_product("B0TEST0001"), _product("B0TEST0002")],
        families=[_family(["B0TEST0001", "B0TEST0002"])],
    )
    # Match the current A+ observation so only family data can affect this version.
    stored = with_aplus(content_from_catalog(_child("B0TEST0001"), MKT), 0, True)
    await repo.save_version(account.id, "B0TEST0001", stored, datetime(2026, 11, 20))
    known = CatalogAnomaly(
        account_id=account.id,
        asin="B0TEST0001",
        kind="child_detached",
        field=f"parent:{PARENT}",
        baseline_value=PARENT,
        live_value=[],
        status="open",
    )
    repo.anomalies.append(known)
    parent = _fixture("catalog_parent")
    parent["relationships"][0]["relationships"][0]["childAsins"] = ["B0TEST0001", "B0TEST0002"]
    client = FakeClient({"B0TEST0001": partial_1, "B0TEST0002": partial_2, PARENT: parent})

    summary = await _service(repo, client).scan_account(account)

    assert (summary.scanned, summary.failed) == (2, 0)
    assert summary.anomalies_opened == 0 and summary.anomalies_resolved == 0
    assert repo.open_rows() == [known]
    # the stored family of B0TEST0001 is kept, so its version does not change
    assert len(repo.versions_by_asin["B0TEST0001"]) == 1


@pytest.mark.asyncio
async def test_broken_family_keeps_child_detached_open():
    account = _account()
    parent = _fixture("catalog_parent")
    parent["relationships"][0]["relationships"][0]["childAsins"] = []
    repo = FakeRepo(
        [_product("B0TEST0001"), _product("B0TEST0002")],
        families=[_family(["B0TEST0001", "B0TEST0002"])],
    )
    detached = CatalogAnomaly(
        account_id=account.id,
        asin="B0TEST0002",
        kind="child_detached",
        field=f"parent:{PARENT}",
        baseline_value=PARENT,
        live_value=[],
        status="open",
    )
    repo.anomalies.append(detached)
    client = FakeClient(
        {
            "B0TEST0001": _child("B0TEST0001", parents=()),
            "B0TEST0002": _child("B0TEST0002", parents=()),
            PARENT: parent,
        }
    )

    summary = await _service(repo, client).scan_account(account)

    assert summary.anomalies_resolved == 0
    open_keys = {(a.asin, a.kind) for a in repo.open_rows()}
    assert open_keys == {("B0TEST0002", "child_detached"), (PARENT, "family_broken")}


# ---- main keyword ----


@pytest.mark.asyncio
async def test_main_keyword_manual_beats_brand_analytics():
    terms = [
        SimpleNamespace(
            search_term="crema viso",
            search_frequency_rank=10,
            top_clicked=[
                {"rank": 1, "asin": "B0TEST0001", "click_share": 0.30},
                {"rank": 2, "asin": "B0TEST0002", "click_share": 0.10},
            ],
        ),
        SimpleNamespace(
            search_term="crema idratante",
            search_frequency_rank=50,
            top_clicked=[{"rank": 1, "asin": "B0TEST0002", "click_share": 0.40}],
        ),
    ]
    products = [
        _product("B0TEST0001", main_keyword="siero viso", source="manual"),
        _product("B0TEST0002"),
        _product("B0TEST0003"),
    ]

    keywords = await resolve_main_keywords(FakeDb(rows=terms), uuid4(), products)

    assert keywords == {"B0TEST0001": "siero viso", "B0TEST0002": "crema idratante"}


# ---- runners and scan state ----


class _FakeEngine:
    async def dispose(self):
        pass


def _wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_start_account_scan_refuses_a_second_run_and_records_the_summary(monkeypatch):
    account_id = uuid4()
    started, release = threading.Event(), threading.Event()

    async def fake_scan(aid, session_factory, asins=None, *, scheduled=False):
        started.set()
        release.wait(5)
        return ScanSummary(account_id=aid, scanned=3)

    monkeypatch.setattr(scanner, "_scan_account_by_id", fake_scan)
    monkeypatch.setattr(scanner, "_make_local_session_factory", lambda: (_FakeEngine(), None))

    assert scanner.scan_state(account_id) == {
        "running": False,
        "started_at": None,
        "finished_at": None,
        "summary": None,
    }
    assert scanner.start_account_scan(account_id) is True
    assert started.wait(5)
    running = scanner.scan_state(account_id)
    assert running["running"] is True and running["started_at"]
    assert scanner.start_account_scan(account_id) is False

    release.set()
    assert _wait_until(lambda: not scanner.scan_state(account_id)["running"])
    done = scanner.scan_state(account_id)
    assert done["finished_at"] and done["summary"]["scanned"] == 3
    assert done["summary"]["account_id"] == str(account_id)


def test_failed_background_scan_is_recorded_not_raised(monkeypatch):
    account_id = uuid4()

    async def broken_scan(aid, session_factory, asins=None, *, scheduled=False):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(scanner, "_scan_account_by_id", broken_scan)
    monkeypatch.setattr(scanner, "_make_local_session_factory", lambda: (_FakeEngine(), None))

    assert scanner.start_account_scan(account_id) is True
    assert _wait_until(lambda: scanner.scan_state(account_id)["finished_at"] is not None)
    state = scanner.scan_state(account_id)
    assert state["running"] is False
    assert state["summary"]["errors"] == ["scan failed: RuntimeError"]


def test_run_catalog_scan_all_never_raises(monkeypatch):
    def unavailable():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(extraction_runner, "_make_local_session_factory", unavailable)

    assert scanner.run_catalog_scan_all()["status"] == "error"


def test_scheduled_scan_skips_an_account_already_scanning(monkeypatch):
    import asyncio

    account_id = uuid4()
    calls = []

    async def fake_scan(aid, session_factory, asins=None, *, scheduled=False):
        calls.append(aid)
        return ScanSummary(account_id=aid, scanned=1)

    monkeypatch.setattr(scanner, "_scan_account_by_id", fake_scan)
    assert scanner._claim(account_id) is True
    try:
        assert asyncio.run(scanner._scheduled_scan_one(account_id, None)) == 0
        assert calls == []
    finally:
        scanner._release(account_id, None)
    assert asyncio.run(scanner._scheduled_scan_one(account_id, None)) == 1
    assert scanner.scan_state(account_id)["summary"]["scanned"] == 1


def test_scan_summary_dict_is_json_ready():
    summary = ScanSummary(account_id=uuid4(), scanned=2, errors=["x"])
    data = summary.to_dict()
    assert json.loads(json.dumps(data)) == data


def test_celery_beat_runs_the_catalog_scan_and_not_the_old_snapshot(monkeypatch):
    from workers.celery_app import celery_app
    from workers.tasks import extraction as extraction_tasks

    schedule = celery_app.conf.beat_schedule
    assert "listing-quality-snapshot" not in schedule
    assert not hasattr(extraction_tasks, "snapshot_listing_quality")
    entry = schedule["catalog-monitor-scan"]
    assert entry["task"] == "workers.tasks.extraction.scan_catalogs"
    assert entry["schedule"].hour == {settings.CATALOG_SCAN_HOUR_UTC}
    assert entry["schedule"].minute == {settings.CATALOG_SCAN_MINUTE_UTC}
    for item in schedule.values():
        module, _, name = item["task"].rpartition(".")
        if module == "workers.tasks.extraction":
            assert hasattr(extraction_tasks, name), item["task"]

    monkeypatch.setattr(scanner, "run_catalog_scan_all", lambda: {"status": "success"})
    assert extraction_tasks.scan_catalogs.run() == {"status": "success"}


# ---- the daily scan switch (final review ruling) ----


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _scheduled_run(monkeypatch, account_ids):
    """Run the scheduler entry with fake accounts; returns the ids it scanned."""
    scanned = []

    async def fake_scan_one(account_id, session_factory):
        scanned.append(account_id)
        return 1

    async def fake_ids(db):
        return list(account_ids)

    monkeypatch.setattr(
        extraction_runner, "_make_local_session_factory", lambda: (_FakeEngine(), _FakeSession)
    )
    monkeypatch.setattr(scanner, "list_active_account_ids", fake_ids)
    monkeypatch.setattr(scanner, "_scheduled_scan_one", fake_scan_one)
    return scanned


def test_the_daily_scan_is_off_unless_enabled(monkeypatch):
    def must_not_run():
        raise AssertionError("the scan must not touch the database while disabled")

    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", False)
    monkeypatch.setattr(extraction_runner, "_make_local_session_factory", must_not_run)
    assert scanner.run_catalog_scan_all() == {"status": "disabled", "accounts": 0, "records": 0}


def test_the_daily_scan_covers_every_active_account_without_a_list(monkeypatch):
    ids = [uuid4(), uuid4()]
    scanned = _scheduled_run(monkeypatch, ids)
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "CATALOG_SCAN_ACCOUNT_IDS", "")
    result = scanner.run_catalog_scan_all()
    assert (result["status"], result["accounts"], scanned) == ("success", 2, ids)


def test_the_daily_scan_covers_only_the_listed_accounts(monkeypatch):
    chosen, other, missing = uuid4(), uuid4(), uuid4()
    scanned = _scheduled_run(monkeypatch, [chosen, other])
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "CATALOG_SCAN_ACCOUNT_IDS", f" {chosen} , not-a-uuid,{missing}")
    assert scanner.run_catalog_scan_all()["accounts"] == 1
    assert scanned == [chosen]  # listed but inactive or unknown accounts are not scanned


def test_a_list_with_no_valid_id_scans_nothing(monkeypatch):
    scanned = _scheduled_run(monkeypatch, [uuid4()])
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "CATALOG_SCAN_ACCOUNT_IDS", "typo")
    assert scanner.run_catalog_scan_all()["accounts"] == 0 and scanned == []


def test_daily_scan_runs_while_report_api_is_busy(monkeypatch):
    scanned = _scheduled_run(monkeypatch, [uuid4()])
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    assert extraction_runner._SCHEDULED_SYNC_LOCK.acquire(blocking=False)
    try:
        assert scanner.run_catalog_scan_all()["status"] == "success"
    finally:
        extraction_runner._SCHEDULED_SYNC_LOCK.release()
    assert len(scanned) == 1


def test_duplicate_daily_scan_is_skipped(monkeypatch):
    scanned = _scheduled_run(monkeypatch, [uuid4()])
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    with scanner._CATALOG_SCAN_LOCK:
        assert scanner.run_catalog_scan_all()["status"] == "skipped"
    assert scanned == []


def test_partial_daily_scan_is_reported(monkeypatch):
    account_id = uuid4()
    _scheduled_run(monkeypatch, [account_id])
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(scanner, "scan_state", lambda _: {"running": False, "summary": {"failed": 1}})
    result = scanner.run_catalog_scan_all()
    assert result["status"] == "partial"
    assert result["incomplete_accounts"] == [str(account_id)]


@pytest.mark.asyncio
async def test_batch_scan_only_reuses_complete_expected_rows_and_reports_progress():
    ids = ["B0TEST0001", "B0TEST0002", "B0TEST0003"]
    repo = FakeRepo([_product(asin) for asin in ids])
    account = _account()
    client = FakeClient({ids[1]: _child(ids[1]), ids[2]: _child(ids[0])})
    seen = []

    def batch(asins, *, full):
        seen.append((asins, full))
        first = _child(ids[0])
        first["classifications"] = [{"marketplaceId": MKT, "classifications": []}]
        return {ids[0]: first, ids[1]: {"asin": ids[1]}, "unrelated": _child()}

    client.get_catalog_metrics_batch = batch
    assert scanner._claim(account.id)
    try:
        summary = await _service(repo, client).scan_account(account)
        assert seen == [(ids, True)]
        assert client.count("catalog") == 2  # one incomplete and one missing from batch
        assert (summary.total, summary.scanned, summary.failed) == (3, 2, 1)
        assert scanner.scan_state(account.id)["summary"]["scanned"] == 2
        assert ids[2] not in repo.versions_by_asin
    finally:
        scanner._release(account.id, None)


def test_scan_now_works_with_the_daily_scan_off(monkeypatch):
    account_id = uuid4()

    async def fake_scan(aid, session_factory, asins=None, *, scheduled=False):
        return ScanSummary(account_id=aid, scanned=2)

    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", False)
    monkeypatch.setattr(scanner, "_scan_account_by_id", fake_scan)
    monkeypatch.setattr(scanner, "_make_local_session_factory", lambda: (_FakeEngine(), None))
    assert scanner.start_account_scan(account_id) is True
    assert _wait_until(lambda: scanner.scan_state(account_id)["finished_at"] is not None)
    assert scanner.scan_state(account_id)["summary"]["scanned"] == 2


def test_an_empty_switch_from_the_environment_means_off(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("CATALOG_SCAN_ENABLED", "")
    assert Settings().CATALOG_SCAN_ENABLED is False
    monkeypatch.setenv("CATALOG_SCAN_ENABLED", "true")
    assert Settings().CATALOG_SCAN_ENABLED is True


# ---- memory and transactions at scale (final review) ----


class _TxDb(FakeDb):
    """Tracks whether a transaction is open: any statement opens one, commit closes it."""

    def __init__(self):
        super().__init__()
        self.open = False
        self.events: list = []

    async def execute(self, stmt):
        self.open = True
        return await super().execute(stmt)

    def add(self, obj):
        self.open = True
        super().add(obj)

    async def commit(self):
        self.open = False
        self.events.append("commit")
        await super().commit()

    def begin_nested(self):
        db = self

        class _Nested(_Savepoint):
            async def __aenter__(self):
                db.open = True
                return self

        return _Nested()


def _tracked_repo(repo, db):
    """Every repository call runs in the session: it opens a transaction."""
    for name in ("latest_versions", "save_version", "baselines", "family_baselines",
                 "open_or_touch_anomaly", "resolve_anomaly", "save_quality_snapshot"):
        method = getattr(repo, name)

        def wrap(method=method, name=name):
            async def call(*args, **kwargs):
                db.open = True
                if name == "save_version":
                    db.events.append(("save", args[1]))
                return await method(*args, **kwargs)
            return call

        setattr(repo, name, wrap())
    return repo


class _NoTxClient(FakeClient):
    """Fails the test when Amazon is called while the session holds a transaction."""

    def __init__(self, db, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.db = db
        self.called_in_tx: list = []

    def _check(self, name, key):
        if self.db.open:
            self.called_in_tx.append((name, key))
        self.db.events.append((name, key))
        super()._check(name, key)


@pytest.mark.asyncio
async def test_no_amazon_call_or_image_download_inside_a_transaction():
    account = _account()
    db = _TxDb()
    parent = _fixture("catalog_parent")
    parent["relationships"][0]["relationships"][0]["childAsins"] = ["B0TEST0001", "B0TEST0003"]
    repo = _tracked_repo(FakeRepo(
        [_product("B0TEST0001", sku="TEST-SKU-001"), _product("B0TEST0002"),
         _product("B0TEST0004")],
        capability=_capability(aplus_ok=True),
        baselines={"B0TEST0001": _baseline(_child())},
        families=[_family(["B0TEST0001", "B0TEST0002", "B0TEST0003"])],
    ), db)
    client = _NoTxClient(
        db,
        {"B0TEST0001": _child("B0TEST0001"), "B0TEST0002": _child("B0TEST0002", parents=()),
         "B0TEST0003": _child("B0TEST0003"), "B0TEST0004": _vendor_item(), PARENT: parent},
        listings={"TEST-SKU-001": _fixture("listing_seller")},
        aplus={"B0TEST0001": 2},
    )
    downloads_in_tx: list = []
    plain = _fetcher()

    async def fetch(url):
        if db.open:
            downloads_in_tx.append(url)
        return await plain(url)

    summary = await _service(repo, client, fetch=fetch, db=db).scan_account(account)

    assert (summary.scanned, summary.failed) == (3, 0) and summary.anomalies_opened == 1
    assert client.count("ptd") >= 1 and len(plain.calls) >= 1
    assert client.called_in_tx == [] and downloads_in_tx == []
    # each product's work is committed before the next product's first Amazon call
    for index, event in enumerate(db.events):
        if isinstance(event, tuple) and event[0] == "save":
            following = db.events[index + 1:]
            nxt = next((e for e in following if e == "commit" or e[0] == "catalog"), None)
            assert nxt == "commit", (event, nxt)


@pytest.mark.asyncio
async def test_baselines_are_loaded_one_product_at_a_time_and_families_keep_no_content():
    account = _account()
    repo = FakeRepo(
        [_product("B0TEST0001"), _product("B0TEST0002")],
        baselines={"B0TEST0001": _baseline(_child()), "B0TEST0002": _baseline(_child("B0TEST0002"))},
        families=[_family(["B0TEST0001", "B0TEST0002"])],
    )
    client = FakeClient({"B0TEST0001": _child(), "B0TEST0002": _child("B0TEST0002"),
                         PARENT: _fixture("catalog_parent")})
    seen = {}

    class _Spy(CatalogScanService):
        async def _check_families(self, run, scanned, subset):
            seen["live"] = dict(run.live)
            return await super()._check_families(run, scanned, subset)

    service = _Spy(FakeDb(), repo=repo, client_factory=lambda a, o: client,
                   image_fetch=_fetcher(), sleep=lambda _s: None, today=lambda: DAY)
    await service.scan_account(account)

    assert repo.baseline_calls and all(len(c) == 1 for c in repo.baseline_calls)
    assert sorted(c[0] for c in repo.baseline_calls) == ["B0TEST0001", "B0TEST0002"]
    for value in seen["live"].values():
        assert isinstance(value, scanner.FamilyView)
    assert seen["live"]["B0TEST0001"].parent_asins == (PARENT,)
