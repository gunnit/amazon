"""Unit tests for the catalogue-monitor SP-API client calls (R1-R4).

SP-API is stubbed in sys.modules before the client is imported; each test
replaces the per-API factory (``_listings_api`` etc.) with a recording fake, so
no network is used.
"""
from __future__ import annotations

import importlib.metadata
import json
import sys
import types
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _ensure_package(name: str, path: Path) -> None:
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules.setdefault(name, module)


_ensure_package("app", ROOT / "app")
_ensure_package("app.core", ROOT / "app" / "core")
_ensure_package("app.models", ROOT / "app" / "models")
_ensure_package("app.services", ROOT / "app" / "services")


sp_api_base_stub = types.ModuleType("sp_api.base")


class _Marketplace:
    def __init__(self, marketplace_id: str):
        self.marketplace_id = marketplace_id


_MARKETPLACE_CODES = (
    "IT", "DE", "FR", "ES", "UK", "GB", "US", "CA", "MX", "BR",
    "JP", "AU", "IN", "AE", "SG", "NL", "SE", "PL", "TR", "BE",
)
sp_api_base_stub.Marketplaces = SimpleNamespace(
    **{code: _Marketplace(f"MP-{code}") for code in _MARKETPLACE_CODES}
)
sp_api_base_stub.SellingApiException = type("SellingApiException", (Exception,), {})
sp_api_base_stub.SellingApiRequestThrottledException = type(
    "SellingApiRequestThrottledException", (sp_api_base_stub.SellingApiException,), {}
)
sys.modules.setdefault("sp_api.base", sp_api_base_stub)


sp_api_api_stub = types.ModuleType("sp_api.api")


class _ApiStub:
    def __init__(self, **_kwargs):
        pass


for _name in (
    "Reports",
    "Inventories",
    "CatalogItems",
    "Products",
    "Orders",
    "VendorOrders",
    "ListingsItems",
    "Feeds",
    "ProductTypeDefinitions",
    "AplusContent",
):
    setattr(sp_api_api_stub, _name, _ApiStub)
sys.modules.setdefault("sp_api.api", sp_api_api_stub)


email_validator_stub = types.ModuleType("email_validator")


class _EmailNotValidError(ValueError):
    pass


def _validate_email(value, *args, **kwargs):
    return SimpleNamespace(normalized=value)


email_validator_stub.EmailNotValidError = _EmailNotValidError
email_validator_stub.validate_email = _validate_email
sys.modules.setdefault("email_validator", email_validator_stub)
_real_version = importlib.metadata.version


def _fake_version(name: str) -> str:
    if name == "email-validator":
        return "2.0.0"
    return _real_version(name)


importlib.metadata.version = _fake_version


sys.path.insert(0, str(ROOT))


from app.core.amazon import sp_api_client as sp_api_module  # noqa: E402
from app.core.amazon.aplus import summarize_aplus_documents  # noqa: E402
from app.core.amazon.sp_api_client import SPAPIClient  # noqa: E402
from app.core.exceptions import AmazonAPIError  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self.payload = payload


class _Recorder:
    """Fake API object: every call is recorded; responses are queued by method."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = responses or {}

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            value = self.responses.get(name, {})
            if callable(value):
                value = value(*args, **kwargs)
            return _Resp(value) if isinstance(value, dict) else value

        return call


def _make_client(account_type: str = "seller") -> SPAPIClient:
    return SPAPIClient(
        {"refresh_token": "rt", "lwa_app_id": "app", "lwa_client_secret": "secret"},
        sp_api_base_stub.Marketplaces.IT,
        account_type=account_type,
    )


def _install(client, attr, fake, monkeypatch):
    monkeypatch.setattr(client, attr, lambda *a, **k: fake)
    return fake


def test_patch_listing_passes_validation_preview_mode(monkeypatch):
    client = _make_client()
    fake = _install(client, "_listings_api", _Recorder({"patch_listings_item": {"status": "VALID", "issues": []}}), monkeypatch)
    patches = [{"op": "replace", "path": "/attributes/item_name", "value": [{"value": "T"}]}]

    result = client.patch_listing("SELLER1", "TEST-SKU-001", "LUGGAGE", patches, mode="VALIDATION_PREVIEW")

    (_, _, kwargs), = fake.calls
    assert kwargs["mode"] == "VALIDATION_PREVIEW"
    assert kwargs["body"] == {"productType": "LUGGAGE", "patches": patches}
    assert result["status"] == "VALID"


def test_patch_listing_without_mode_omits_it(monkeypatch):
    client = _make_client()
    fake = _install(client, "_listings_api", _Recorder(), monkeypatch)
    client.patch_listing("SELLER1", "TEST-SKU-001", "LUGGAGE", [{"op": "replace", "path": "/attributes/x", "value": []}])
    assert "mode" not in fake.calls[0][2]


def test_patch_listing_returns_invalid_payload(monkeypatch):
    client = _make_client()
    payload = {"status": "INVALID", "issues": [{"code": "90220"}]}
    _install(client, "_listings_api", _Recorder({"patch_listings_item": payload}), monkeypatch)

    result = client.patch_listing(
        "SELLER1", "TEST-SKU-001", "LUGGAGE",
        [{"op": "replace", "path": "/attributes/x", "value": []}], mode="VALIDATION_PREVIEW",
    )

    assert result == payload


def test_put_listing_sends_attributes_and_mode(monkeypatch):
    client = _make_client()
    fake = _install(client, "_listings_api", _Recorder({"put_listings_item": {"status": "VALID"}}), monkeypatch)
    attrs = {"item_name": [{"value": "T", "marketplace_id": "X"}]}

    result = client.put_listing("SELLER1", "TEST-SKU-001", "LUGGAGE", attrs, mode="VALIDATION_PREVIEW")

    name, _, kwargs = fake.calls[0]
    assert name == "put_listings_item"
    assert kwargs["sellerId"] == "SELLER1" and kwargs["sku"] == "TEST-SKU-001"
    assert kwargs["mode"] == "VALIDATION_PREVIEW"
    assert kwargs["body"] == {"productType": "LUGGAGE", "requirements": "LISTING", "attributes": attrs}
    assert result == {"status": "VALID"}


def test_get_listing_default_included_data(monkeypatch):
    client = _make_client()
    fake = _install(client, "_listings_api", _Recorder(), monkeypatch)
    client.get_listing("SELLER1", "TEST-SKU-001")
    assert fake.calls[0][2]["includedData"] == [
        "summaries", "attributes", "issues", "offers", "relationships", "productTypes",
    ]


def test_get_catalog_item_full_requests_relationships_and_images(monkeypatch):
    client = _make_client()
    fake = _install(client, "_catalog_api", _Recorder({"get_catalog_item": {"asin": "B0TEST0001"}}), monkeypatch)

    result = client.get_catalog_item_full("B0TEST0001")

    kwargs = fake.calls[0][2]
    assert kwargs["asin"] == "B0TEST0001"
    assert set(kwargs["includedData"]) == {
        "attributes", "images", "relationships", "summaries",
        "classifications", "productTypes", "salesRanks", "identifiers",
    }
    assert result == {"asin": "B0TEST0001"}


def test_get_catalog_item_full_raises_on_api_error(monkeypatch):
    client = _make_client()

    def boom(**_kw):
        # The real library exception needs headers; bypass __init__ so the test
        # works with either the real class or a stub.
        raise sp_api_module.SellingApiException.__new__(sp_api_module.SellingApiException)

    class _Api:
        get_catalog_item = staticmethod(boom)

    _install(client, "_catalog_api", _Api(), monkeypatch)
    with pytest.raises(AmazonAPIError):
        client.get_catalog_item_full("B0TEST0001")


def test_search_listings_by_asins_chunks_by_20(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_listings_api",
        _Recorder({"search_listings_items": {"items": [{"sku": "TEST-SKU-001"}]}}),
        monkeypatch,
    )
    asins = [f"B0TEST{i:04d}" for i in range(45)]

    items = client.search_listings_by_asins("SELLER1", asins)

    assert len(fake.calls) == 3
    assert [c[2]["identifiers"] for c in fake.calls] == [
        ",".join(asins[i:i+20]) for i in range(0, 45, 20)
    ]
    assert all(c[2]["pageSize"] == 20 for c in fake.calls)
    assert all(c[2]["identifiersType"] == "ASIN" for c in fake.calls)
    assert all(c[2]["includedData"] == ["summaries", "issues"] for c in fake.calls)
    assert len(items) == 3


def test_catalog_search_uses_sdk_pagination_and_comma_separated_brands(monkeypatch):
    client = _make_client()
    pages = iter([
        SimpleNamespace(payload={"items": [{"asin": "B0TEST0001"}]}, pagination={"nextToken": "p2"}),
        SimpleNamespace(payload={"items": [{"asin": "B0TEST0002"}]}, pagination=None),
    ])
    fake = _install(
        client, "_catalog_api", _Recorder({"search_catalog_items": lambda **kw: next(pages)}), monkeypatch,
    )
    rows = client.search_catalog_by_keyword("socks", max_results=40, brand_names=["Acme", "Example"])
    assert [item["asin"] for item in rows] == ["B0TEST0001", "B0TEST0002"]
    first, second = [call[2] for call in fake.calls]
    assert first["brandNames"] == "Acme,Example"
    assert second == {**first, "pageToken": "p2"}


def test_search_listings_follows_page_token_within_each_asin_chunk(monkeypatch):
    client = _make_client()
    pages = iter([
        SimpleNamespace(payload={"items": [{"sku": "FIRST"}]}, pagination={"nextToken": "p2"}),
        SimpleNamespace(payload={"items": [{"sku": "SECOND"}]}, pagination={"previousToken": "p1"}),
        SimpleNamespace(payload={"items": [{"sku": "THIRD"}]}, pagination=None),
    ])
    fake = _install(
        client, "_listings_api", _Recorder({"search_listings_items": lambda **kw: next(pages)}), monkeypatch,
    )
    asins = [f"B0TEST{i:04d}" for i in range(21)]
    items = client.search_listings_by_asins("SELLER1", asins)
    assert [item["sku"] for item in items] == ["FIRST", "SECOND", "THIRD"]
    first, second, third = [call[2] for call in fake.calls]
    assert "pageToken" not in first and "pageToken" not in third
    assert second == {**first, "pageToken": "p2"}
    assert third["identifiers"] == asins[-1]


def test_inventory_summaries_read_sibling_pagination_and_preserve_marketplace(monkeypatch):
    client = _make_client()
    pages = iter([
        SimpleNamespace(payload={"inventorySummaries": [{"asin": "B0TEST0001"}]}, pagination={"nextToken": "p2"}),
        SimpleNamespace(payload={"inventorySummaries": [{"asin": "B0TEST0002"}]}, pagination=None),
    ])
    fake = _install(
        client, "_inventories_api",
        _Recorder({"get_inventory_summary_marketplace": lambda **kw: next(pages)}), monkeypatch,
    )
    assert client.get_inventory_summaries() == [{"asin": "B0TEST0001"}, {"asin": "B0TEST0002"}]
    first, second = [call[2] for call in fake.calls]
    assert first == {
        "granularityType": "Marketplace", "granularityId": "MP-IT", "marketplaceIds": ["MP-IT"], "details": True,
    }
    assert second == {**first, "nextToken": "p2"}


@pytest.mark.parametrize("inventory", [True, False])
def test_repeated_token_does_not_return_partial_inventory_or_listings(monkeypatch, inventory):
    client = _make_client()
    page = SimpleNamespace(payload={"inventorySummaries": [], "items": []}, pagination={"nextToken": "again"})
    pages = iter([page, page])
    if inventory:
        _install(client, "_inventories_api", _Recorder({"get_inventory_summary_marketplace": lambda **kw: next(pages)}), monkeypatch)
        read = client.get_inventory_summaries
    else:
        _install(client, "_listings_api", _Recorder({"search_listings_items": lambda **kw: next(pages)}), monkeypatch)
        read = lambda: client.search_listings_by_asins("SELLER1", ["B0TEST0001"])
    with pytest.raises(AmazonAPIError, match="pagination"):
        read()


def test_resolve_vendor_code_reads_selling_party(monkeypatch):
    client = _make_client("vendor")
    orders = [{"orderDetails": {"sellingParty": {"partyId": "TESTV"}}}]
    monkeypatch.setattr(client, "get_vendor_purchase_orders", lambda start, end: orders)
    assert client.resolve_vendor_code() == "TESTV"


def test_resolve_vendor_code_returns_none_without_orders(monkeypatch):
    client = _make_client("vendor")
    monkeypatch.setattr(client, "get_vendor_purchase_orders", lambda start, end: [])
    assert client.resolve_vendor_code() is None


def test_resolve_vendor_code_returns_none_for_seller(monkeypatch):
    client = _make_client("seller")

    def fail(*_a, **_k):
        raise AssertionError("must not query purchase orders for a seller")

    monkeypatch.setattr(client, "get_vendor_purchase_orders", fail)
    assert client.resolve_vendor_code() is None


def test_get_product_type_definition_requests_enforced_listing(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_product_type_definitions_api",
        _Recorder({"get_definitions_product_type": {"productType": "LUGGAGE"}}), monkeypatch,
    )

    result = client.get_product_type_definition("LUGGAGE", seller_id="SELLER1")

    kwargs = fake.calls[0][2]
    assert kwargs["productType"] == "LUGGAGE"
    assert kwargs["requirements"] == "LISTING"
    assert kwargs["requirementsEnforced"] == "ENFORCED"
    assert kwargs["locale"] == "it_IT"
    assert kwargs["sellerId"] == "SELLER1"
    assert result == {"productType": "LUGGAGE"}


def test_fetch_json_schema_uses_httpx_get(monkeypatch):
    import httpx

    seen = {}

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"type": "object"}

    def fake_get(url, timeout):
        seen.update(url=url, timeout=timeout)
        return _R()

    monkeypatch.setattr(httpx, "get", fake_get)
    assert _make_client().fetch_json_schema("https://example.test/schema.json") == {"type": "object"}
    assert seen == {"url": "https://example.test/schema.json", "timeout": 30}


def test_scan_streams_only_top_level_schema_fields(monkeypatch):
    from contextlib import contextmanager

    import httpx

    from app.services.catalog_monitor.ptd import fetch_definition

    client = _make_client()
    url = "https://example.test/schema.json"
    monkeypatch.setattr(client, "get_product_type_definition", lambda *a, **kw: {
        "schema": {"link": {"resource": url}}
    })
    monkeypatch.setattr(client, "fetch_json_schema", lambda *a: pytest.fail("loaded entire schema"))
    schema = {
        "properties": {
            "title": {"properties": {"nested": {}}, "required": ["nested"]},
            "brand": {"enum": ["large payload"] * 20000},
        },
        "required": ["title", "purchasable_offer", "brand", "title"],
        "allOf": [{"required": ["conditional"]}],
    }
    raw = json.dumps(schema).encode()

    class Response:
        def raise_for_status(self):
            pass

        def iter_bytes(self, chunk_size):
            assert 0 < chunk_size <= 65536
            for i in range(0, len(raw), 317):
                yield raw[i:i + 317]

    @contextmanager
    def stream(method, link, **kwargs):
        assert (method, link) == ("GET", url)
        yield Response()

    monkeypatch.setattr(httpx, "stream", stream)
    assert fetch_definition(client, "TESTTYPE") == (["brand", "title"], ["brand", "title"])
    # Never save partial names if the connection dies after the required array.
    raw = raw[:-1]
    with pytest.raises(ValueError):
        fetch_definition(client, "TESTTYPE")


def test_get_aplus_publish_record_count(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_aplus_content_api",
        _Recorder({"search_content_publish_records": {"publishRecordList": [{}, {}]}}), monkeypatch,
    )
    assert client.get_aplus_publish_record_count("B0TEST0001") == 2
    assert fake.calls[0][2]["asin"] == "B0TEST0001"


def test_aplus_quality_reads_modules_from_the_asins_published_document(monkeypatch):
    client = _make_client()
    marketplace = client.marketplace.marketplace_id
    record = {"asin": "B0TEST0001", "marketplaceId": marketplace, "contentReferenceKey": "DOC1"}
    pages = iter([{"publishRecordList": [record], "nextPageToken": "PAGE2"}, {"publishRecordList": [record]}])
    modules = [
        {"contentModuleType": "STANDARD_TEXT", "standardText": {"headline": {"value": "Details"}}},
        {"contentModuleType": "STANDARD_COMPANY_LOGO", "standardCompanyLogo": {"companyLogo": {"uploadDestinationId": "IMG"}}},
        {"contentModuleType": "STANDARD_COMPARISON_TABLE", "standardComparisonTable": {"productColumns": [{"asin": "B0TEST0001"}]}},
    ]
    fake = _install(client, "_aplus_content_api", _Recorder({
        "search_content_publish_records": lambda **kwargs: next(pages),
        "get_content_document": {"contentRecord": {"contentReferenceKey": "DOC1",
            "contentMetadata": {"status": "APPROVED", "marketplaceId": marketplace}, "contentDocument": {
            "locale": "it-IT", "contentType": "EBC", "contentModuleList": modules}}},
    }), monkeypatch)
    result = client.get_aplus_content_for_asin("B0TEST0001")
    assert (result["publish_record_count"], result["aplus_module_count"]) == (1, 3)
    assert (result["text_module_count"], result["image_module_count"], result["comparison_module_count"]) == (1, 1, 1)
    assert fake.calls[1][2] == {"pageToken": "PAGE2"}
    assert fake.calls[2:] == [("get_content_document", ("DOC1",), {"marketplaceId": marketplace, "includedDataSet": "CONTENTS,METADATA"})]


def test_aplus_image_crop_dimensions_do_not_count_as_text():
    modules = [
        {"contentModuleType": "STANDARD_COMPANY_LOGO", "standardCompanyLogo": {"companyLogo": {
            "uploadDestinationId": f"IMG-{index}",
            "altText": "Logo",
            "imageCropSpecification": {"size": {
                "width": {"value": 300, "units": "pixels"}, "height": {"value": 100, "units": "pixels"},
            }},
        }}}
        for index in range(4)
    ]
    result = summarize_aplus_documents([{"locale": "it-IT", "contentType": "EBC", "contentModuleList": modules}], 1)
    assert result["aplus_module_count"] == result["image_module_count"] == 4
    assert result["text_module_count"] == 0


@pytest.mark.parametrize(("kind", "field", "body", "counts"), [
    ("STANDARD_TEXT", "standardText", {"body": {"textList": [{"value": "   "}, {}]}}, (0, 0)),
    ("STANDARD_PRODUCT_DESCRIPTION", "standardProductDescription",
     {"body": {"textList": [{"value": "Testo"}, {"value": "Seconda riga"}]}}, (1, 0)),
    ("STANDARD_SINGLE_IMAGE_HIGHLIGHTS", "standardSingleImageHighlights",
     {"bulletedListBlock": {"block": {"textList": [{"position": 1, "text": {"value": "Compatto"}}]}},
      "image": {"uploadDestinationId": "  "}}, (1, 0)),
    ("STANDARD_COMPARISON_TABLE", "standardComparisonTable",
     {"productColumns": [{"position": 1, "title": "Modello Pro", "asin": "B0TEST0001"}]}, (1, 0)),
    ("PREMIUM_HOTSPOT_IMAGE", "premiumHotspotImage",
     {"desktopImage": {"uploadDestinationId": "IMG"},
      "hotSpots": [{"imageHotSpot": {"xCoordinate": {"value": "50"}, "yCoordinate": {"value": "10"}}}]}, (0, 1)),
    ("BRAND_STORY_FOUR_ASIN", "brandStoryFourAsin",
     {"brandStoreId": {"value": "ID"}, "asinImages": [{"asinImage": {
         "productAsin": {"value": "B0TEST0001"}, "productImage": {"uploadDestinationId": "IMG"},
     }}]}, (0, 1)),
])
def test_aplus_counts_visible_copy_and_images_once_per_module(kind, field, body, counts):
    doc = {"locale": "it-IT", "contentType": "BrandStory" if kind.startswith("BRAND_STORY") else "EBC",
           "contentModuleList": [{"contentModuleType": kind, field: body}]}
    result = summarize_aplus_documents([doc], 1)
    assert (result["text_module_count"], result["image_module_count"]) == counts


def test_aplus_snapshot_tracks_every_document_and_ordered_module_without_editorial_metadata(monkeypatch):
    client = _make_client()
    asin = "B0TEST0001"
    marketplace = client.marketplace.marketplace_id
    keys = ["IT1", "DE1"]
    text = {"contentModuleType": "STANDARD_TEXT", "standardText": {
        "body": {"textList": [{"value": "Original text", "decoratorSet": [
            {"type": "BOLD", "offset": 0, "length": 3}, {"type": "ITALIC", "offset": 5, "length": 2}]}]}}}
    image = {"contentModuleType": "STANDARD_COMPANY_LOGO", "standardCompanyLogo": {
        "companyLogo": {"uploadDestinationId": "IMAGE-1", "altText": "Company logo", "imageCropSpecification": {
            "size": {"width": {"value": 600, "units": "pixels"}, "height": {"value": 180, "units": "pixels"}}}}}}
    documents = {
        "IT1": {"name": "Version 1", "locale": "it-IT", "contentType": "EBC", "contentModuleList": [image, text]},
        "DE1": {"locale": "de-DE", "contentType": "EBC", "contentModuleList": [json.loads(json.dumps(text))]},
    }
    def publish_records(**kwargs):
        return {"publishRecordList": [{"asin": asin, "marketplaceId": marketplace, "contentReferenceKey": k}
                                      for k in keys]}

    current_status = "APPROVED"
    def contents(key, **kwargs):
        return {"contentRecord": {"contentReferenceKey": key, "contentMetadata": {
            "marketplaceId": marketplace, "status": current_status}, "contentDocument": documents[key]}}

    _install(client, "_aplus_content_api", _Recorder({
        "search_content_publish_records": publish_records, "get_content_document": contents,
    }), monkeypatch)
    def read():
        return client.get_aplus_content_for_asin(asin)["aplus_snapshot"]

    original = read()
    assert (original["document_count"], original["module_count"]) == (2, 3)
    keys.reverse()
    documents["IT1"]["name"] = "Republished"
    text["standardText"]["body"]["textList"][0]["decoratorSet"].reverse()
    assert read() == original
    image["standardCompanyLogo"]["companyLogo"]["uploadDestinationId"] = "IMAGE-2"
    assert read()["fingerprint"] != original["fingerprint"]
    image["standardCompanyLogo"]["companyLogo"]["uploadDestinationId"] = "IMAGE-1"
    documents["IT1"]["contentModuleList"].reverse()
    assert read()["fingerprint"] != original["fingerprint"]
    documents["IT1"]["contentModuleList"].reverse()
    assert read() == original
    documents["DE1"]["contentModuleList"][0]["standardText"]["body"]["textList"][0]["value"] = "Updated"
    assert read()["fingerprint"] != original["fingerprint"]
    for current_status in ("DRAFT", "SUBMITTED", "REJECTED", None):
        with pytest.raises(ValueError, match="published A\\+ revision"):
            read()
    current_status = "APPROVED"
    documents["DE1"]["contentModuleList"] = []
    with pytest.raises(ValueError, match=r"A\+ modules"):
        read()
    for partial in ({"standardCompanyLogo": {}}, {"standardText": {"body": {"textList": []}}}):
        documents["DE1"]["contentModuleList"] = [{"contentModuleType": "STANDARD_COMPANY_LOGO", **partial}]
        with pytest.raises(ValueError, match="incomplete A\\+ module"):
            read()


def test_aplus_empty_asin_does_not_include_other_account_documents(monkeypatch):
    client = _make_client()
    fake = _install(client, "_aplus_content_api", _Recorder({
        "search_content_publish_records": {"publishRecordList": []},
    }), monkeypatch)
    result = client.get_aplus_content_for_asin("B0TEST0001")
    assert not result["has_aplus_content"]
    assert result["aplus_module_count"] == 0
    assert len(fake.calls) == 1


def test_submit_json_listings_feed_uploads_json_and_returns_feed_id(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_feeds_api",
        _Recorder({"submit_feed": [_Resp({"feedDocumentId": "D1"}), _Resp({"feedId": "F1"})]}),
        monkeypatch,
    )
    document = {"header": {"sellerId": "SELLER1"}, "messages": [{"sku": "TEST-SKU-001", "note": "caff\u00e8"}]}

    assert client.submit_json_listings_feed(document) == "F1"

    _, args, kwargs = fake.calls[0]
    feed_type, file = args[0], args[1]
    content_type = args[2] if len(args) > 2 else kwargs["content_type"]
    assert feed_type == "JSON_LISTINGS_FEED"
    assert content_type == "application/json; charset=UTF-8"
    assert json.loads(file.read().decode("utf-8")) == document
    assert kwargs["marketplaceIds"] == [client.marketplace.marketplace_id]


def test_get_feed_status_and_result(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_feeds_api",
        _Recorder({
            "get_feed": {"processingStatus": "DONE", "resultFeedDocumentId": "R1"},
            "get_feed_result_document": '{"summary": {"errors": 0}}',
        }),
        monkeypatch,
    )

    assert client.get_feed_status("F1") == {"processingStatus": "DONE", "resultFeedDocumentId": "R1"}
    assert client.get_feed_result("R1") == {"summary": {"errors": 0}}
    assert fake.calls[1][0] == "get_feed_result_document"


def test_get_feed_status_without_result_document(monkeypatch):
    client = _make_client()
    _install(client, "_feeds_api", _Recorder({"get_feed": {"processingStatus": "IN_PROGRESS"}}), monkeypatch)
    assert client.get_feed_status("F1") == {"processingStatus": "IN_PROGRESS", "resultFeedDocumentId": None}


def test_submit_json_listings_feed_does_not_retry_on_throttle(monkeypatch):
    client = _make_client()
    calls = []

    class _Api:
        def submit_feed(self, *args, **kwargs):
            calls.append(1)
            # Bypass __init__: the real exception needs headers.
            raise sp_api_module.SellingApiRequestThrottledException.__new__(
                sp_api_module.SellingApiRequestThrottledException
            )

    _install(client, "_feeds_api", _Api(), monkeypatch)
    with pytest.raises(AmazonAPIError) as exc:
        client.submit_json_listings_feed({"messages": []})
    assert exc.value.error_code == "THROTTLED"
    assert len(calls) == 1


def test_list_recent_feeds_requests_listings_feed_type(monkeypatch):
    client = _make_client()
    fake = _install(
        client, "_feeds_api",
        _Recorder({"get_feeds": {"feeds": [{"feedId": "1"}]}}), monkeypatch,
    )
    assert client.list_recent_feeds(page_size=1) == [{"feedId": "1"}]
    assert fake.calls[0][2] == {"feedTypes": ["JSON_LISTINGS_FEED"], "pageSize": 1}
