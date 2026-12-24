"""Reporting v1 contract tests. Match the canonical keys returned on the EU endpoint."""
from __future__ import annotations

import gzip
import json
from datetime import date

import httpx
import pytest

from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.core.amazon.reporting_v1 import PRODUCTS, REPORTS
from app.core.exceptions import AmazonAPIError


PERIOD = (date(2026, 11, 1), date(2026, 11, 30))
ADVERTISER = "amzn1.ads-account.g.fake"
PROFILE = "111"
ACCOUNT = {
    "advertiserAccountId": ADVERTISER, "status": {"statusCode": "APPROVED"},
    "alternateIds": [{"profileId": PROFILE, "countryCode": "IT"}],
}
URL = "https://flexible-api-storage-eu-west-1-prod.s3.eu-west-1.amazonaws.com/parts/"


class Source:
    def __init__(self, account_type="seller"):
        self.kind = "sp_campaigns"
        self.account_type = account_type
        self.status = "COMPLETED"
        self.advertisers = [ACCOUNT]
        self.metadata = {}
        self.overrides = {}
        self.queries = []
        self.wire = []
        self.documents = []
        self.errors = []
        self.legacy_reads = 0

    def client(self):
        c = AdvertisingAPIClient("client", "secret", "refresh", "IT")
        c._client.close()
        c._client = httpx.Client(transport=httpx.MockTransport(self.call))
        c.configure_reporting(self.account_type)
        return c

    def row(self, day):
        product = self.kind[:2]
        return {
            "date.value": day, "campaign.country": "IT", "advertiserAccount.id": ADVERTISER,
            "campaign.id": "103", "adProduct.value": PRODUCTS[product].replace("_", " ").title(),
            "budgetCurrency.value": "EUR", "campaign.name": "Test", "campaign.deliveryStatus": "PAUSED",
            "adGroup.id": "101", "advertisedProduct.id": "B000000001", "advertisedProductMarketplace.value": "AMAZON_IT",
            "adGroupTarget.id": "102", "targeting.value": "ricambi", "targetingMatchType.value": "PHRASE",
            "metric.impressions": 105, "metric.clicks": 18, "metric.totalCost": 13.67, "metric.sales": 78.15,
            "metric.purchases": 5, "metric.unitsSoldFromClicks": 6, "metric.unitsSold": 7, **self.overrides,
        }

    def call(self, request):
        path = request.url.path
        if path == "/auth/o2/token":
            return httpx.Response(200, json={"access_token": "test-token"})
        if path.startswith("/parts/"):
            assert "authorization" not in request.headers
            assert not any(k.startswith("amazon-") for k in request.headers)
            self.documents.append(path)
            day = f"2026-11-0{path[-1]}"
            return httpx.Response(200, content=gzip.compress(json.dumps([self.row(day)]).encode()))
        assert request.headers["authorization"] == "Bearer test-token"
        if path == "/v2/profiles":
            return httpx.Response(200, json=[{
                "profileId": int(PROFILE), "countryCode": "IT", "currencyCode": "EUR",
                "accountInfo": {"type": self.account_type, "marketplaceStringId": "APJ6JRA9NG5V4"},
            }])
        if path == "/reporting/reports/legacy":
            self.legacy_reads += 1
            return httpx.Response(200, json={"status": "PROCESSING"})
        assert request.headers["amazon-ads-clientid"] == "client"
        assert "amazon-advertising-api-scope" not in request.headers
        assert request.method == "POST"
        body = json.loads(request.content)
        if path == "/adsApi/v1/query/advertiserAccounts":
            self.queries.append(body)
            if "nextToken" not in body:
                return httpx.Response(200, json={"advertiserAccounts": [], "nextToken": "p2"})
            return httpx.Response(200, json={"advertiserAccounts": self.advertisers})
        if path == "/adsApi/v1/create/reports":
            assert body["accessRequestedAccounts"] == [{"advertiserAccountId": ADVERTISER}]
            self.wire.append(body["reports"][0])
            assert self.wire[-1]["formatOptions"] == {
                "enumValueFormat": "CANONICAL_NAME", "fieldHeaderFormat": "CANONICAL_NAME",
            }
        else:
            assert path == "/adsApi/v1/retrieve/reports"
            assert body == {"reportIds": ["report-id"]}
        report = {
            **self.wire[-1], "reportId": "report-id", "status": self.status,
            "creationDateTime": "2026-12-18T10:00:00Z",
            "completedReportParts": [{"url": URL + "1"}, {"url": URL + "2"}],
            **self.metadata,
        }
        return httpx.Response(207, json={"success": [{"index": 0, "report": report}], "error": self.errors})


@pytest.mark.parametrize("kind", sorted(REPORTS))
@pytest.mark.parametrize("account_type", ["seller", "vendor"])
def test_submit_resume_seven_grains(kind, account_type):
    source = Source(account_type)
    source.kind = kind
    client = source.client()
    receipt = client.request_report_once(PROFILE, kind, PERIOD)
    assert receipt.startswith(f"v1:{kind}:") and len(receipt) <= 128
    assert source.queries == [{"maxResults": 100}, {"maxResults": 100, "nextToken": "p2"}]
    query = source.wire[0]["query"]
    assert query["filter"]["and"]["filters"][0]["on"]["values"] == [PRODUCTS[kind[:2]]]
    assert query["filter"]["and"]["filters"][1]["on"]["values"] == ["IT"]
    assert "budgetCurrency.value" in query["fields"]
    client.close()
    # A different process must be able to finish the journaled request.
    client = source.client()
    source.status = "PROCESSING"
    assert client.download_report_if_ready(PROFILE, receipt) is None
    assert not source.documents
    source.status = "COMPLETED"
    rows = client.download_report_if_ready(PROFILE, receipt)
    assert len(rows) == 2 and source.documents == ["/parts/1", "/parts/2"]
    assert client.report_creation_times[receipt].tzinfo is not None
    assert len(source.wire) == 1 and len(source.queries) == 4
    first = rows[0]
    assert first["cost"] == 13.67 and first["_reporting_v1"]
    if kind.startswith("sp_"):
        win, other = ("7d", "14d") if account_type == "seller" else ("14d", "7d")
        assert first["sales" + win] == 78.15 and first["unitsSoldClicks" + win] == 6
        assert first["purchases" + win] == 5 and "sales" + other not in first
    else:
        assert first["sales"] == 78.15 and first["unitsSold"] == 7 and first["purchases"] == 5
    if kind.endswith("product"):
        assert "advertisedProductMarketplace.value" in query["fields"]
        assert first["promotedAsin" if kind.startswith("sd") else "advertisedAsin"] == "B000000001"
    if kind.endswith("targeting"):
        assert first["keywordText" if kind.startswith("sb") else "keyword"] == "ricambi"
        assert first["keywordId"] == "102" and first["matchType"] == "PHRASE"
    client.close()


@pytest.mark.parametrize("bad", [
    {"campaign.country": "DE"}, {"advertiserAccount.id": "other"}, {"budgetCurrency.value": "USD"},
    {"adProduct.value": "Sponsored Brands"}, {"metric.purchases": None}, {"metric.sales": "NaN"},
    {"metric.impressions": 1.5}, {"date.value": "2026-12-01"}, {"date.value": "2026-11-05junk"},
])
def test_never_import_mis_scoped_or_incomplete_rows(bad):
    s = Source()
    c = s.client()
    rid = c.request_report_once(PROFILE, s.kind, PERIOD)
    s.overrides.update(bad)
    with pytest.raises(AmazonAPIError):
        c.download_report_if_ready(PROFILE, rid)
    c.close()


@pytest.mark.parametrize("metadata", [
    {"reportId": "different"}, {"query": {}}, {"periods": []}, {"format": "CSV"},
    {"warnings": [{"field": "metric.sales", "warningCodes": ["NO_PERMISSION"]}]},
    {"completedReportParts": []}, {"completedReportParts": [{"url": "https://external.example/"}]},
    {"completedReportParts": [{"url": URL + "1"}, {"url": URL + "1"}]},
    {"status": "FAILED"},
])
def test_verify_completed_metadata_before_return(metadata):
    s = Source()
    c = s.client()
    rid = c.request_report_once(PROFILE, s.kind, PERIOD)
    s.metadata.update(metadata)
    with pytest.raises(AmazonAPIError):
        c.download_report_if_ready(PROFILE, rid)
    c.close()


def test_legacy_pending_drain_and_ambiguous_or_reconnected_profile():
    s = Source()
    c = s.client()
    assert c.download_report_if_ready(PROFILE, "legacy") is None and s.legacy_reads == 1
    s.advertisers.append({**ACCOUNT, "advertiserAccountId": "second"})
    with pytest.raises(AmazonAPIError):
        c.request_report_once(PROFILE, s.kind, PERIOD)
    assert not s.wire
    s.advertisers = [ACCOUNT]
    rid = c.request_report_once(PROFILE, s.kind, PERIOD)
    with pytest.raises(AmazonAPIError):
        c.download_report_if_ready("222", rid)
    c.close()
    s.advertisers = [{**ACCOUNT, "advertiserAccountId": "different"}]
    c = s.client()
    with pytest.raises(AmazonAPIError):
        c.download_report_if_ready(PROFILE, rid)
    assert not s.documents
    c.close()


def test_provider_errors_are_not_empty_success(monkeypatch):
    from app.core.amazon import reporting_v1
    monkeypatch.setattr(reporting_v1, "_COOLDOWN", {})
    s = Source()
    c = s.client()
    s.errors = [{"index": 0, "errors": [{"code": "TOO_MANY_REQUESTS"}]}]
    with pytest.raises(AmazonAPIError) as exc:
        c.request_report_once(PROFILE, s.kind, PERIOD)
    assert exc.value.error_code == "THROTTLED"
    c.close()
    other = s.client()
    with pytest.raises(AmazonAPIError) as blocked:
        other.request_report_once(PROFILE, "sd_campaigns", PERIOD)
    assert blocked.value.error_code == "THROTTLED" and len(s.wire) == 1
    other.close()


@pytest.mark.parametrize("operation,status,temporary", [
    ("create", 500, True), ("create", 502, True), ("create", 503, True), ("create", 504, True),
    ("create", 400, False), ("create", 403, False), ("create", 501, False), ("retrieve", 502, False),
])
def test_only_transient_create_failures_can_defer_a_fresh_submission(monkeypatch, operation, status, temporary):
    client = Source().client()
    response = httpx.Response(status, text="private body", headers={"Retry-After": "1200"})
    monkeypatch.setattr(client._client, "request", lambda *args, **kwargs: response)
    monkeypatch.setattr(client, "_ensure_access_token", lambda: "test")
    try:
        with pytest.raises(AmazonAPIError) as exc:
            client._request("POST", f"/adsApi/v1/{operation}/reports", profile_id=PROFILE)
        assert (exc.value.error_code == "ADS_CREATE_TEMPORARY") is temporary
        assert "private body" not in str(exc.value)
        if temporary:
            assert exc.value.retry_after == 1200
    finally:
        client.close()


def test_french_marketplace_alias_is_country_bound():
    s = Source()
    s.kind = "sp_advertised_product"
    client = s.client()
    reporter = client.reporting_v1
    reporter.resolve(PROFILE)
    row = s.row("2026-11-16")
    row["advertisedProductMarketplace.value"] = "UAMAZON_FR"
    with pytest.raises(AmazonAPIError):
        reporter.normalize(PROFILE, s.kind, row)
    reporter.country = row["campaign.country"] = "FR"
    assert reporter.normalize(PROFILE, s.kind, row)["advertisedAsin"] == "B000000001"
    row["advertisedProductMarketplace.value"] = "AMAZON_DE"
    with pytest.raises(AmazonAPIError):
        reporter.normalize(PROFILE, s.kind, row)
    client.close()


@pytest.mark.parametrize("status", [403, 429, 503])
def test_download_error_does_not_leak_signed_url(status):
    client = Source().client()
    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(status, text=str(req.url))
    ))
    with pytest.raises(AmazonAPIError) as exc:
        client._download_report_location(URL + "1?X-Amz-Signature=private")
    assert "private" not in str(exc.value)
    client.close()


@pytest.mark.parametrize("kind", ["sp_search_terms", "sb_search_terms"])
def test_on_demand_terms_are_campaign_scoped_and_merge_daily_rows(kind, monkeypatch):
    from types import SimpleNamespace
    from app.services import campaign_search_terms as terms

    source = Source("vendor")
    source.kind = kind
    source.overrides = {"searchTerm.value": "pasta senza glutine"}
    monkeypatch.setattr(terms, "AdvertisingAPIClient", lambda **kw: source.client())
    monkeypatch.setattr(terms, "resolve_advertising_credentials", lambda *args: {"profile_id": PROFILE})
    monkeypatch.setattr(terms, "_pending", {})
    org = SimpleNamespace(id="org")
    account = SimpleNamespace(id="account", advertising_profile_id=PROFILE, marketplace_country="IT", account_type="vendor")
    args = (account, org, "103", kind, *PERIOD)
    assert terms._request(*args, False).status == "expired"
    assert not source.wire
    assert terms._request(*args, True).status == "pending"
    assert len(source.wire) == 1
    query = source.wire[0]["query"]
    assert "searchTerm.value" in query["fields"]
    assert query["filter"]["and"]["filters"][-1]["on"]["values"] == ["103"]
    source.status = "PROCESSING"
    assert terms._request(*args, False).status == "pending"
    assert terms._request(account, org, "999", kind, *PERIOD, False).status == "expired"
    assert terms._request(account, SimpleNamespace(id="other"), "103", kind, *PERIOD, False).status == "expired"
    assert terms._request(account, org, "103", kind, PERIOD[0], PERIOD[0], False).status == "expired"
    source.status = "COMPLETED"
    report = terms._request(*args, False)
    assert report.status == "ready" and report.currency == "EUR"
    assert report.total == len(report.items) == 1
    row = report.items[0]
    assert row.term == "pasta senza glutine" and row.clicks == 36 and row.orders == 10
    assert str(row.spend) == "27.34" and str(row.sales) == "156.30"
    assert len(source.wire) == 1
    assert terms._request(*args, False).status == "expired"
    assert kind not in REPORTS


@pytest.mark.parametrize("bad", [
    {"campaign.id": "another"}, {"campaign.country": "DE"}, {"advertiserAccount.id": "another"},
    {"metric.clicks": None}, {"metric.sales": "NaN"}, {"date.value": "2026-10-02"},
])
def test_campaign_search_term_report_rejects_mis_scoped_or_incomplete_results(bad):
    from app.services.campaign_search_terms import TermReport

    source = Source()
    source.kind = "sp_search_terms"
    client = source.client()
    report = TermReport(client, "seller", "103")
    identifier = report.submit(PROFILE, source.kind, *PERIOD)
    source.overrides = {"searchTerm.value": "term", **bad}
    with pytest.raises(AmazonAPIError):
        report.download_if_ready(PROFILE, identifier)
    client.close()
