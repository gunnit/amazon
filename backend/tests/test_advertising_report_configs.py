"""Guards for the Amazon Advertising Reporting v3 request configs.

These lock the report column/groupBy sets to the names the live Reporting v3 API
accepts, so a future edit cannot silently reintroduce invalid columns (which make
``POST /reporting/reports`` return HTTP 400 and the whole sync persist zeros).
"""
import gzip
import json
import re
from datetime import date, datetime, timezone

import httpx
import pytest

from app.core.amazon.advertising_client import (
    ADS_REGION_BY_COUNTRY,
    DEFAULT_REPORT_CONFIGS,
    AdvertisingAPIClient,
)
from app.core.exceptions import AmazonAPIError

# Known-valid Reporting v3 columns per reportTypeId (subset, from the official
# spec/Postman collection). Configs must request a subset of these.
VALID_COLUMNS = {
    "spCampaigns": {
        "date", "campaignName", "campaignId", "campaignStatus", "campaignBudgetAmount",
        "impressions", "clicks", "cost",
        "purchases1d", "purchases7d", "purchases14d", "purchases30d",
        "purchasesSameSku1d", "purchasesSameSku7d", "purchasesSameSku14d", "purchasesSameSku30d",
        "unitsSoldClicks1d", "unitsSoldClicks7d", "unitsSoldClicks14d", "unitsSoldClicks30d",
        "sales1d", "sales7d", "sales14d", "sales30d",
    },
    "spAdvertisedProduct": {
        "date", "campaignName", "campaignId", "adGroupName", "adGroupId", "adId",
        "impressions", "clicks", "cost", "campaignBudgetCurrencyCode", "advertisedAsin",
        "purchases1d", "purchases7d", "purchases14d", "purchases30d",
        "unitsSoldClicks1d", "unitsSoldClicks7d", "unitsSoldClicks14d", "unitsSoldClicks30d",
        "sales1d", "sales7d", "sales14d", "sales30d",
    },
    "sbCampaigns": {
        "date", "campaignBudgetCurrencyCode", "campaignId", "campaignName", "campaignStatus",
        "campaignBudgetAmount", "campaignBudgetType", "clicks", "cost", "impressions",
        "sales", "purchases", "unitsSold",
        "newToBrandPurchases", "newToBrandSales", "newToBrandUnitsSold",
    },
    "sbTargeting": {
        "date", "campaignId", "adGroupId", "keywordText", "matchType",
        "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
    },
    "sdAdvertisedProduct": {
        "date", "campaignId", "promotedAsin", "impressions", "clicks", "cost", "sales", "purchases", "unitsSold",
    },
    "sdCampaigns": {
        "date", "campaignId", "campaignName", "campaignStatus", "campaignBudgetCurrencyCode",
        "campaignBudgetAmount", "clicks", "cost", "impressions", "impressionsViews",
        "sales", "salesClicks", "purchases", "purchasesClicks", "unitsSold", "unitsSoldClicks",
        "newToBrandPurchases", "newToBrandSales", "newToBrandUnitsSold",
    },
    "spTargeting": {
        "date", "campaignId", "adGroupId", "keywordId", "keyword", "matchType",
        "impressions", "clicks", "cost", "sales7d", "purchases7d", "unitsSoldClicks7d",
        "sales14d", "purchases14d", "unitsSoldClicks14d",
    },
    "spSearchTerm": {
        "date", "campaignName", "campaignId", "adGroupName", "adGroupId",
        "keywordId", "keyword", "keywordType", "matchType", "searchTerm",
        "impressions", "clicks", "cost", "campaignBudgetCurrencyCode",
        "purchases1d", "purchases7d", "purchases14d", "purchases30d",
        "unitsSoldClicks1d", "unitsSoldClicks7d", "unitsSoldClicks14d", "unitsSoldClicks30d",
        "sales1d", "sales7d", "sales14d", "sales30d",
    },
    "spPurchasedProduct": {
        "date", "campaignName", "campaignId", "adGroupName", "adGroupId",
        "advertisedAsin", "advertisedSku", "purchasedAsin", "campaignBudgetCurrencyCode",
        "purchases1d", "purchases7d", "purchases14d", "purchases30d",
        "unitsSoldClicks1d", "unitsSoldClicks7d", "unitsSoldClicks14d", "unitsSoldClicks30d",
        "sales1d", "sales7d", "sales14d", "sales30d",
    },
}

VALID_GROUP_BY = {
    "spCampaigns": {"campaign", "adGroup"},
    "spAdvertisedProduct": {"advertiser"},
    "sbCampaigns": {"campaign"},
    "sbTargeting": {"targeting"},
    "sdAdvertisedProduct": {"advertiser"},
    "sdCampaigns": {"campaign"},
    "spSearchTerm": {"searchTerm"},
    "spTargeting": {"targeting"},
    "spPurchasedProduct": {"asin"},
}

VALID_AD_PRODUCTS = {"SPONSORED_PRODUCTS", "SPONSORED_BRANDS", "SPONSORED_DISPLAY"}


@pytest.mark.parametrize("key,config", sorted(DEFAULT_REPORT_CONFIGS.items()))
def test_report_configs_use_valid_v3_columns(key, config):
    assert config.ad_product in VALID_AD_PRODUCTS
    assert config.report_type_id in VALID_COLUMNS, f"{key}: unknown reportTypeId"

    valid = VALID_COLUMNS[config.report_type_id]
    unknown = [c for c in config.columns if c not in valid]
    assert not unknown, f"{key} requests non-v3 columns: {unknown}"

    assert set(config.group_by) <= VALID_GROUP_BY[config.report_type_id], (
        f"{key} groupBy {config.group_by} invalid for {config.report_type_id}"
    )

    # The historical defects: 'orders{N}d' / 'spend' / bare 'unitsSold7d'.
    for column in config.columns:
        assert not re.fullmatch(r"orders\d+d", column), f"{key}: '{column}' is not a v3 column"
        assert column != "spend", f"{key}: use 'cost', not 'spend'"
        assert column != "unitsSold7d", f"{key}: use 'unitsSoldClicks7d'"


def test_sp_campaign_configs_are_deduplicated():
    aliases = [DEFAULT_REPORT_CONFIGS[k] for k in ("sp_campaigns", "sponsored_products_campaigns", "spCampaigns")]
    assert all(a is aliases[0] for a in aliases), "SP campaign aliases must share one config"
    assert "unitsSoldClicks7d" in aliases[0].columns
    assert "sales7d" in aliases[0].columns


def test_sb_sd_campaign_metrics_are_unsuffixed():
    for key in ("sb_campaigns", "sd_campaigns"):
        cols = DEFAULT_REPORT_CONFIGS[key].columns
        assert "sales" in cols, f"{key} must request unsuffixed 'sales'"
        assert not any(re.search(r"\d+d$", c) for c in cols), f"{key} must not use day-window suffixes"


def test_advertised_product_uses_advertiser_grouping():
    config = DEFAULT_REPORT_CONFIGS["sp_advertised_product"]
    assert config.group_by == ["advertiser"]
    assert "advertisedAsin" in config.columns
    assert "unitsSoldClicks7d" in config.columns


def test_region_map_routes_india_and_uae_to_eu():
    assert ADS_REGION_BY_COUNTRY["IN"] == "EU"
    assert ADS_REGION_BY_COUNTRY["AE"] == "EU"
    assert ADS_REGION_BY_COUNTRY["JP"] == "FE"
    assert ADS_REGION_BY_COUNTRY["AU"] == "FE"
    assert ADS_REGION_BY_COUNTRY["SG"] == "FE"


def _mock_client(handler) -> AdvertisingAPIClient:
    # Pass an explicit base_url so the client never reads global settings (some
    # sibling test modules replace app.config.settings with a stub).
    client = AdvertisingAPIClient(
        client_id="amzn1.application-oa2-client.test",
        client_secret="secret",
        refresh_token="Atzr|test",
        marketplace_country="IT",
        base_url="https://advertising-api-eu.amazon.com",
    )
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


def test_list_campaigns_paginates_products_and_brands_by_token_and_display_by_offset():
    pages = {
        "/sp/campaigns/list": ("application/vnd.spCampaign.v3+json", "sp"),
        "/sb/v4/campaigns/list": ("application/vnd.sbcampaignresource.v4+json", "sb"),
    }
    offsets = []

    def handler(request):
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "test"})
        assert request.headers["Amazon-Advertising-API-Scope"] == "123"
        if request.url.path in pages:
            media, key = pages[request.url.path]
            assert request.method == "POST"
            assert request.headers["Content-Type"] == request.headers["Accept"] == media
            body = json.loads(request.content)
            assert body["maxResults"] == 100
            if "nextToken" not in body:
                return httpx.Response(200, json={"campaigns": [{"campaignId": key + "1"}], "nextToken": key})
            assert body["nextToken"] == key
            return httpx.Response(200, json={"campaigns": [{"campaignId": key + "2"}]})
        assert request.method == "GET" and request.url.path == "/sd/campaigns"
        assert request.url.params["count"] == "100"
        offset = int(request.url.params["startIndex"])
        offsets.append(offset)
        assert offset in (0, 100)
        return httpx.Response(200, json=[{"campaignId": n} for n in range(offset, min(offset + 100, 101))])

    client = _mock_client(handler)
    try:
        rows = client.list_campaigns("123")
    finally:
        client.close()
    assert offsets == [0, 100]
    assert [row["campaignId"] for row in rows] == ["sp1", "sp2", "sb1", "sb2", *range(101)]
    assert [row["campaignType"] for row in rows] == (
        ["sponsoredProducts"] * 2 + ["sponsoredBrands"] * 2 + ["sponsoredDisplay"] * 101
    )


@pytest.mark.parametrize("failed_path", ["/sp/campaigns/list", "/sb/v4/campaigns/list"])
def test_failed_campaign_request_preserves_original_error_without_a_legacy_retry(failed_path):
    def handler(request):
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "test"})
        assert request.method == "POST"
        if request.url.path == failed_path:
            return httpx.Response(400, json={"message": "invalid filter"})
        return httpx.Response(200, json={"campaigns": []})

    client = _mock_client(handler)
    try:
        with pytest.raises(AmazonAPIError, match="invalid filter"):
            client.list_campaigns("123")
    finally:
        client.close()


@pytest.mark.parametrize("stalled_path", ["/sp/campaigns/list", "/sd/campaigns"])
def test_campaign_pagination_stops_if_amazon_repeats_a_page(stalled_path):
    attempts = 0

    def handler(request):
        nonlocal attempts
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "test"})
        if request.url.path != stalled_path:
            return httpx.Response(200, json={"campaigns": []})
        attempts += 1
        assert attempts <= 2
        if request.method == "GET":
            return httpx.Response(200, json=[{"campaignId": n} for n in range(100)])
        return httpx.Response(200, json={"campaigns": [{"campaignId": "123"}], "nextToken": "same"})

    client = _mock_client(handler)
    try:
        with pytest.raises(AmazonAPIError) as error:
            client.list_campaigns("123")
        assert error.value.error_code == "ADS_PAGINATION"
    finally:
        client.close()


@pytest.mark.parametrize("report, report_id, group, product", [
    ("sp_campaigns", "spCampaigns", "campaign", "SPONSORED_PRODUCTS"),
    ("sp_keyword_targeting", "spTargeting", "targeting", "SPONSORED_PRODUCTS"),
    ("sb_keyword_targeting", "sbTargeting", "targeting", "SPONSORED_BRANDS"),
    ("sd_advertised_product", "sdAdvertisedProduct", "advertiser", "SPONSORED_DISPLAY"),
])
def test_request_report_sends_v3_media_type_and_valid_body(report, report_id, group, product):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "Atza|x", "expires_in": 3600})
        if request.url.path == "/reporting/reports":
            captured["content_type"] = request.headers.get("Content-Type")
            captured["client_id"] = request.headers.get("Amazon-Advertising-API-ClientId")
            captured["scope"] = request.headers.get("Amazon-Advertising-API-Scope")
            captured["body"] = json.loads(request.content)
            return httpx.Response(200, json={"reportId": "rep-1", "status": "PENDING"})
        return httpx.Response(404)

    client = _mock_client(handler)
    try:
        created_id = client.request_report(
            profile_id="123456",
            report_type=report,
            date_range=(date(2026, 5, 1), date(2026, 5, 7)),
        )
    finally:
        client.close()

    assert created_id == "rep-1"
    assert captured["content_type"] == "application/vnd.createasyncreportrequest.v3+json"
    assert captured["client_id"] == "amzn1.application-oa2-client.test"
    assert captured["scope"] == "123456"

    config = captured["body"]["configuration"]
    assert config["adProduct"] == product
    assert config["reportTypeId"] == report_id
    assert config["format"] == "GZIP_JSON"
    assert config["timeUnit"] == "DAILY"
    assert config["groupBy"] == [group]
    if report in {"sp_keyword_targeting", "sb_keyword_targeting"}:
        assert config["filters"] == [{"field": "keywordType", "values": ["BROAD", "PHRASE", "EXACT"]}]
    else:
        assert "filters" not in config
    assert captured["body"]["startDate"] == "2026-05-01"
    assert captured["body"]["endDate"] == "2026-05-07"
    # No invalid columns leak into the wire request.
    assert not any(re.fullmatch(r"orders\d+d", c) for c in config["columns"])


@pytest.mark.parametrize("detail,accepted", [
    ("The Request is a duplicate of : aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", True),
    ("Duplicate report, no recoverable report ID", False),
])
def test_duplicate_report_reuses_only_the_report_id_named_by_amazon(detail, accepted):
    def handler(request):
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "Atza|x", "expires_in": 3600})
        return httpx.Response(425, json={"code": "425", "detail": detail})
    client = _mock_client(handler)
    args = ("profile", "sb_keyword_targeting", (date(2026, 11, 9), date(2026, 11, 15)))
    try:
        if accepted:
            assert client.request_report(*args) == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        else:
            with pytest.raises(AmazonAPIError, match="without a report ID"):
                client.request_report(*args)
    finally:
        client.close()


@pytest.mark.parametrize("status", ["PENDING", "PROCESSING", "COMPLETED", "FAILED", "MISSING", "UNEXPECTED",
                                   "NULL_DOCUMENT", "BROKEN_GZIP"])
def test_recovery_probes_once_without_waiting(status, monkeypatch):
    probes = []

    def handler(request):
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "access", "expires_in": 3600})
        if request.url.host == "files.test":
            if status == "BROKEN_GZIP":
                return httpx.Response(200, content=gzip.compress(b"[]")[:-3])
            return httpx.Response(200, content=b"null" if status == "NULL_DOCUMENT" else b"[]")
        probes.append(request.url.path)
        if status == "MISSING":
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"status": "COMPLETED" if status in {"NULL_DOCUMENT", "BROKEN_GZIP"} else status,
                                         "url": "https://files.test/result"})

    monkeypatch.setattr("app.core.amazon.advertising_client.time.sleep",
                        lambda _seconds: pytest.fail("one recovery probe must not wait"))
    client = _mock_client(handler)
    try:
        errors = {"FAILED": "REPORT_FAILED", "MISSING": "REPORT_EXPIRED", "UNEXPECTED": "REPORT_UNKNOWN_STATUS",
                  "NULL_DOCUMENT": "REPORT_PARSE_FAILED", "BROKEN_GZIP": "REPORT_PARSE_FAILED"}
        if status in errors:
            with pytest.raises(AmazonAPIError) as error:
                client.download_report_if_ready("profile", "slow-report")
            assert error.value.error_code == errors[status]
        else:
            assert client.download_report_if_ready("profile", "slow-report") == ([] if status == "COMPLETED" else None)
    finally:
        client.close()
    assert probes == ["/reporting/reports/slow-report"]


def test_download_report_decodes_gzip_json_from_presigned_url(monkeypatch):
    import app.core.amazon.advertising_client as ac

    monkeypatch.setattr(ac.settings, "AMAZON_ADS_REPORT_POLL_INTERVAL_SECONDS", 0, raising=False)
    monkeypatch.setattr(ac.settings, "AMAZON_ADS_REPORT_POLL_MAX_ATTEMPTS", 3, raising=False)

    rows = [{"date": "2026-05-01", "campaignId": "c1", "impressions": 10}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "Atza|x", "expires_in": 3600})
        if request.url.path == "/reporting/reports/rep-1":
            return httpx.Response(200, json={"status": "COMPLETED", "url": "https://files.test/r.json.gz"})
        if request.url.host == "files.test":
            # The presigned S3 URL serves raw gzip bytes with no Content-Encoding
            # header (so httpx does not transparently inflate them).
            payload = gzip.compress(json.dumps(rows).encode("utf-8"))
            return httpx.Response(200, content=payload, headers={"Content-Type": "application/octet-stream"})
        return httpx.Response(404)

    client = _mock_client(handler)
    try:
        result = client.download_report(profile_id="123456", report_id="rep-1")
    finally:
        client.close()

    assert result == rows


def test_duplicate_before_rollout_preserves_amazons_original_request_order():
    report_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    def handler(request):
        if request.url.path.endswith("/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "access", "expires_in": 3600})
        if request.method == "POST":
            return httpx.Response(425, json={"detail": f"duplicate of {report_id}"})
        return httpx.Response(200, json={"status": "PROCESSING", "createdAt": "2026-10-10T12:15:00Z"})
    client = _mock_client(handler)
    try:
        assert client.request_report("profile", "sp_campaigns", (date(2026, 10, 4), date(2026, 10, 8))) == report_id
        # Until the provider supplies its original time, a rediscovered report
        # sorts below every locally tracked report.
        assert client.report_creation_times[report_id].year == 1970
        assert client.download_report_if_ready("profile", report_id) is None
        assert client.report_creation_times[report_id] == datetime(2026, 10, 10, 12, 15, tzinfo=timezone.utc)
    finally:
        client.close()
