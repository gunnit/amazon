"""Completely offline Ads receipt and presigned document tests."""
import gzip
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from ads_collector import reports
from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.services.ads_automation.reports import Products, Targeting


NOW = datetime(2026, 12, 16, 23, 10, tzinfo=UTC)  # 00:10 in Italy
CREATED = NOW - timedelta(minutes=3)
SIGNED = (
    "https://" + reports.DOWNLOAD_HOST + "/synthetic.gz?"
    "X-Amz-Date=20261216T230900Z&X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires=3600"
    "&X-Amz-Credential=FAKEKEY%2F20261216%2Feu-west-1%2Fs3%2Faws4_request"
    "&X-Amz-SignedHeaders=host&X-Amz-Security-Token=private-marker&X-Amz-Signature=" + "a" * 64
)


def v1_row(row, profile="111"):
    """Synthetic Amazon Reporting v1 document, including provenance dimensions."""
    result = {
        "date.value": row["date"], "campaign.id": row["campaignId"], "campaign.country": "IT",
        "advertiserAccount.id": f"amzn1.ads-account.g.demo{profile}", "adProduct.value": "Sponsored Products",
        "budgetCurrency.value": "EUR", "metric.totalCost": float(row["cost"]),
        "metric.clicks": row.get("clicks", 3), "metric.impressions": 20,
        "metric.purchases": 1, "metric.unitsSoldFromClicks": 1, "metric.sales": float(row.get("sales7d", 6)),
    }
    if "adGroupId" in row:
        result["adGroup.id"] = row["adGroupId"]
    if "keywordId" in row:
        result.update({"adGroupTarget.id": row["keywordId"], "adGroupTarget.targetType": "KEYWORD",
                       "targeting.value": row["keyword"], "targetingMatchType.value": row["matchType"]})
    elif "advertisedAsin" in row:
        result.update({"advertisedProduct.id": row["advertisedAsin"], "advertisedProductMarketplace.value": "IT"})
    else:
        result.update({"campaign.name": "Synthetic", "campaign.deliveryStatus": "DELIVERING"})
    return result


@pytest.fixture
def api(tmp_path, monkeypatch):
    a = SimpleNamespace(
        created=[], polls=[], fetched=[], documents={}, status={}, code=200, location=None, path=tmp_path,
        account_type="seller",
    )

    def document(kind):
        value = a.documents[kind]
        return value if isinstance(value, bytes) else gzip.compress(json.dumps(value).encode(), mtime=0)

    def handle(req):
        if req.url.path == "/auth/o2/token":
            return httpx.Response(200, json={"access_token": "fixture-oauth", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer fixture-oauth"
        assert req.url.host == "advertising-api-eu.amazon.com"
        if req.url.path in {"/v2/profiles", "/v2/profiles/111"}:
            assert req.method == "GET" and req.headers["amazon-advertising-api-clientid"]
            profiles = [{"profileId": p, "countryCode": "IT", "currencyCode": "EUR",
                         "accountInfo": {"type": a.account_type, "marketplaceStringId": "APJ6JRA9NG5V4"}}
                        for p in ("111", "112", "555")]
            return httpx.Response(200, json=profiles if req.url.path == "/v2/profiles" else profiles[0])
        assert req.method == "POST" and req.headers["amazon-ads-clientid"]
        assert "amazon-advertising-api-scope" not in req.headers
        body = json.loads(req.content)
        if req.url.path == "/adsApi/v1/query/advertiserAccounts":
            return httpx.Response(200, json={"advertiserAccounts": [
                {"advertiserAccountId": f"amzn1.ads-account.g.demo{p}", "isGlobalAccount": True,
                 "status": {"statusCode": "APPROVED"},
                 "alternateIds": [{"profileId": p, "countryCode": "IT"}]}
                for p in ("111", "112", "555")
            ]})
        if req.url.path == "/adsApi/v1/create/reports":
            advertiser, = body["accessRequestedAccounts"]
            profile = advertiser["advertiserAccountId"].split("demo")[-1]
            report, = body["reports"]
            assert report["formatOptions"] == {"enumValueFormat": "CANONICAL_NAME", "fieldHeaderFormat": "CANONICAL_NAME"}
            fields = set(report["query"]["fields"])
            assert {"campaign.id", "date.value", "metric.clicks", "metric.totalCost", "metric.sales",
                    "adProduct.value", "budgetCurrency.value", "campaign.country", "advertiserAccount.id"} <= fields
            assert "SPONSORED_PRODUCTS" in json.dumps(report["query"]["filter"])
            kind = ("spTargeting" if "adGroupTarget.id" in fields else
                    "spAdvertisedProduct" if "advertisedProduct.id" in fields else "spCampaigns")
            a.created.append((profile, report))
            receipt = f"receipt-{kind}"
            row = dict(campaignId=123, date=report["periods"][0]["datePeriod"]["endDate"], cost=3.123456)
            if kind == "spTargeting":
                row.update(adGroupId="32", keywordId=9007199254740993, keyword="zaino", matchType="EXACT")
            elif kind == "spAdvertisedProduct":
                row.update(adGroupId="32", advertisedAsin="B00000TEST")
            a.documents[kind] = [v1_row(row, profile)]
            a.status[kind] = dict(
                **report, reportId=receipt, status="COMPLETED", creationDateTime=CREATED.isoformat(),
                lastUpdatedDateTime=NOW.isoformat(), completedDateTime=NOW.isoformat(),
                completedReportParts=[dict(url=SIGNED.replace("synthetic", kind),
                                           urlExpirationDateTime=(NOW + timedelta(minutes=45)).isoformat())],
            )
            created = {**a.status[kind], "status": "PENDING", "completedReportParts": []}
            return httpx.Response(207, json={"success": [{"index": 0, "report": created}], "error": []})
        assert req.url.path == "/adsApi/v1/retrieve/reports"
        receipt, = body["reportIds"]
        kind = receipt.removeprefix("receipt-")
        a.polls.append(receipt)
        payload = a.status[kind]
        if isinstance(payload, httpx.Response):
            return payload
        for part in payload.get("completedReportParts", []):
            part["sizeInBytes"] = len(document(kind))
        return httpx.Response(207, json={"success": [{"index": 0, "report": payload}], "error": None})

    class FakeConnection:
        def __init__(self, host, timeout):
            assert host == reports.DOWNLOAD_HOST and timeout <= 30

        def set_debuglevel(self, level):
            assert level == 0

        def request(self, method, path):
            # No additional Ads headers or cookies accepted by this fake.
            assert method == "GET" and path.startswith("/sp")
            self.name = path[1:].split(".")[0]
            a.fetched.append(self.name)

        def getresponse(self):
            data = document(self.name)
            return SimpleNamespace(status=a.code, getheader=lambda name: a.location,
                                   read=lambda limit: data[:limit])

        def close(self):
            pass

    monkeypatch.setattr(reports, "HTTPSConnection", FakeConnection)
    with patch("app.core.amazon.advertising_client.httpx.Client",
               return_value=httpx.Client(transport=httpx.MockTransport(handle))):
        client = AdvertisingAPIClient("fixture", "secret", "private-refresh", "IT",
                                      base_url="https://advertising-api-eu.amazon.com")
    a.client = client
    a.history = lambda profile="111", account="acct", kind="seller", now=NOW: reports.fetch_reports(
        client, profile, account, kind, "Europe/Paris", now, tmp_path,
    )
    a.spend = lambda campaign="123", now=NOW: reports.fetch_spend(
        client, "111", "acct", campaign, "Europe/Paris", now, tmp_path, account_type="seller",
    )
    try:
        yield a
    finally:
        client.close()


def test_scoped_submission_polling_and_receipts(api):
    with pytest.raises(reports.Pending):
        api.history()
    assert len(api.created) == 2 and not api.fetched
    receipt = api.status["spTargeting"]
    receipt["status"] = "PROCESSING"
    with pytest.raises(reports.Pending):
        api.history()
    assert len(api.polls) == 2 and not api.fetched
    receipt["status"] = "COMPLETED"
    targeted, products = api.history()
    assert isinstance(targeted, Targeting) and isinstance(products, Products)
    assert (targeted.report_id, products.report_id) == ("receipt-spTargeting", "receipt-spAdvertisedProduct")
    assert targeted.created_at == products.created_at == CREATED
    assert targeted.end_date.isoformat() == "2026-12-09"
    assert targeted.start_date.isoformat() == "2026-11-26"
    assert targeted.rows[0].cost == Decimal("3.123456")
    assert targeted.rows[0].keywordId == "9007199254740993"
    assert products.rows[0].advertisedAsin == "B00000TEST"
    assert len(api.created) == 2
    assert targeted.rows[0].sales7d == 6 and targeted.rows[0].sales14d is None
    assert set(api.polls) == {"receipt-spTargeting", "receipt-spAdvertisedProduct"}
    file, = api.path.iterdir()
    ids = json.loads(file.read_text())
    assert all(value.startswith(f"v1:{reports.REPORT_KEYS[kind]}:") and value.endswith(f":receipt-{kind}")
               for kind, value in ids.items())
    assert not any(token in file.read_text() for token in ("private-", "https://", "fixture-oauth"))


def test_cache_isolation_and_vendor_window(api):
    for options in ({}, {"account": "other"}, {"profile": "555"}, {"kind": "vendor"}):
        api.account_type = options.get("kind", "seller")
        with pytest.raises(reports.Pending):
            api.history(**options)
    assert len(api.created) == 8
    assert api.created[-1][1]["periods"][0]["datePeriod"]["endDate"] == "2026-12-02"
    targeted, products = api.history(kind="vendor")
    for row in (targeted.rows[0], products.rows[0]):
        assert row.sales14d == 6 and row.sales7d is None
    api.client.refresh_token = "new-grant"
    api.account_type = "seller"
    with pytest.raises(reports.Pending):
        api.history()
    assert len(api.created) == 10


@pytest.mark.parametrize("change", [
    {"reportId": "wrong"}, {"status": "READY"}, {"periods": []},
    {"creationDateTime": "2026-12-16T22:59:00Z"}, {"creationDateTime": "2026-12-16T23:11:00Z"},
    {"creationDateTime": "2026-12-16T23:08:00"}, {"completedReportParts": []},
    {"failureReason": "private-marker"}, {"completedReportParts": [{}, {}]},
    {"warnings": [{"field": "metric.sales", "warningCodes": ["NO_PERMISSION"]}]},
    {"warnings": [{"field": "metric.sales", "warningCodes": ["DATE_LIMITED"]}]},
    {"periods": [{"datePeriod": {"startDate": "2026-11-26", "endDate": "2026-12-10"}}]},
    {"format": "CSV"},
])
def test_wrong_or_stale_receipt_never_downloaded(api, change):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"].update(change)
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.fetched


@pytest.mark.parametrize("change", [
    {"fields": ["date.value", "campaign.id"]}, {"filter": {}},
    {"filter": {"on": {"field": "adProduct.value", "values": ["SPONSORED_BRANDS"]}}},
])
def test_validate_provider_configuration_against_the_actual_request(api, change):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"]["query"].update(change)
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.fetched


@pytest.mark.parametrize("url", [
    SIGNED.replace("https:", "http:"), SIGNED.replace(reports.DOWNLOAD_HOST, "foo.s3.eu-west-1.amazonaws.com"),
    SIGNED.replace(".com/", ".com.example/"), SIGNED.replace(".com/", ".com@localhost/"),
    SIGNED.replace(".com/", ".com:8080/"), SIGNED.replace(".com/", ".com\\@localhost/"),
    SIGNED.split("?")[0], SIGNED + "#fragment", SIGNED + "&X-Amz-Expires=180",
    SIGNED.replace("Expires=3600", "Expires=5"), SIGNED.replace("%2Feu-west-1", "%2Fus-east-1"),
    SIGNED.replace("host&", "authorization&"), SIGNED[:-5],
])
def test_untrusted_or_malformed_urls_blocked_without_leaks(api, url, caplog):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"]["completedReportParts"][0]["url"] = url
    with caplog.at_level("DEBUG"), pytest.raises(reports.ReportError) as error:
        api.history()
    assert not api.fetched
    assert "private-marker" not in str(error.value) + caplog.text


@pytest.mark.parametrize("code", [301, 302, 307, 403, 500])
def test_no_redirect_or_failed_file_accepted(api, code):
    with pytest.raises(reports.Pending):
        api.history()
    api.code = code
    api.location = "https://untrusted.invalid"
    with pytest.raises(reports.ReportError):
        api.history()
    assert len(api.fetched) == 1


def test_untrusted_endpoint_and_redirect_config_blocked_before_auth(api):
    api.client._client.follow_redirects = True
    with pytest.raises(reports.ReportError):
        api.history()
    api.client._client.follow_redirects = False
    api.client.base_url = "https://untrusted.invalid"
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.created


def test_invalid_cache_ids_never_reach_status_api(api):
    with pytest.raises(reports.Pending):
        api.history()
    file, = api.path.iterdir()
    file.write_text('{"spTargeting":"../other","spAdvertisedProduct":"ok"}')
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.polls


def test_v1_rejects_duplicate_raw_receipts_and_cross_kind_cache(api):
    with pytest.raises(reports.Pending):
        api.history()
    file, = api.path.iterdir()
    ids = json.loads(file.read_text())
    for value in (ids["spTargeting"], ids["spAdvertisedProduct"].replace("receipt-spAdvertisedProduct", "receipt-spTargeting")):
        file.write_text(json.dumps({**ids, "spAdvertisedProduct": value}))
        with pytest.raises(reports.ReportError):
            api.history()
    assert not api.polls


def test_v1_rejects_swapped_profile_receipts_before_document_access(api):
    with pytest.raises(reports.Pending):
        api.history(profile="111")
    original, = api.path.iterdir()
    with pytest.raises(reports.Pending):
        api.history(profile="555")
    other, = set(api.path.iterdir()) - {original}
    original.write_bytes(other.read_bytes())
    with pytest.raises(reports.ReportError):
        api.history(profile="111")
    assert not api.fetched


def test_v1_rejects_expired_part_before_download(api):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"]["completedReportParts"][0]["urlExpirationDateTime"] = NOW.isoformat()
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.fetched


def test_provider_failure_never_exposes_body_or_url(api):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"] = httpx.Response(500, text=SIGNED)
    with pytest.raises(reports.ReportError) as error:
        api.history()
    assert "private-marker" not in str(error.value)
    assert not api.fetched


def test_expired_receipts_can_be_resubmitted(api):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"] = httpx.Response(410, text=SIGNED)
    with pytest.raises(reports.ReportError):
        api.history()
    with pytest.raises(reports.Pending):
        api.history()
    assert len(api.created) == 4


@pytest.mark.parametrize("document", [b"not gzip", gzip.compress(b"not JSON"), [], [{"date": "unknown"}]])
def test_bad_files_cannot_form_valid_receipts(api, document):
    with pytest.raises(reports.Pending):
        api.history()
    api.documents["spTargeting"] = document
    with pytest.raises(reports.ReportError):
        api.history()


def test_bounded_decompression(api, monkeypatch):
    with pytest.raises(reports.Pending):
        api.history()
    monkeypatch.setattr(reports, "MAX_JSON", 80)
    with pytest.raises(reports.ReportError):
        api.history()


def test_freshly_issued_signed_urls_allow_only_actual_elapsed_time(api, monkeypatch):
    with pytest.raises(reports.Pending):
        api.history()
    payload = api.status["spTargeting"]
    part = payload["completedReportParts"][0]
    part["url"] = part["url"].replace("230900Z", "231001Z")
    monkeypatch.setattr(reports, "monotonic", lambda: 10)
    with pytest.raises(reports.ReportError):
        api.history()
    ticks = iter([10])
    monkeypatch.setattr(reports, "monotonic", lambda: next(ticks, 12))
    assert api.history()[0].created_at == CREATED
    payload["creationDateTime"] = (NOW + timedelta(seconds=1)).isoformat()
    ticks = iter([10])
    with pytest.raises(reports.ReportError):
        api.history()


def test_reject_spend_after_hour_rollover_during_poll(api, monkeypatch):
    with pytest.raises(reports.Pending):
        api.spend()
    ticks = iter([10])
    monkeypatch.setattr(reports, "monotonic", lambda: next(ticks, 3600))
    with pytest.raises(reports.ReportError):
        api.spend()
    assert not api.fetched


def test_explicit_campaign_spend_zero_and_new_hour(api):
    with pytest.raises(reports.Pending):
        api.spend()
    _, body = api.created[0]
    period = body["periods"][0]["datePeriod"]
    assert period["startDate"] == period["endDate"] == "2026-12-17"
    assert "campaign.id" in body["query"]["fields"] and "adGroup.id" not in body["query"]["fields"]
    assert api.spend() == (Decimal("3.123456"), CREATED)
    api.documents["spCampaigns"].append(v1_row(dict(date="2026-12-17", campaignId="456", cost=0)))
    assert api.spend("456") == (Decimal("0"), CREATED)
    assert len(api.created) == 1
    with pytest.raises(reports.Pending):
        api.spend(now=NOW + timedelta(hours=1))
    with pytest.raises(reports.ReportError):
        api.spend(now=NOW + timedelta(hours=1))


@pytest.mark.parametrize("change", [
    {"campaign.id": 999}, {"date.value": "2026-12-16"}, {"metric.totalCost": None}, {"metric.totalCost": -1},
    {"metric.totalCost": "NaN"}, {"metric.totalCost": True}, {"budgetCurrency.value": "USD"},
    {"advertiserAccount.id": "unrelated"}, {"campaign.country": "FR"}, {"adProduct.value": "SPONSORED_BRANDS"},
])
def test_never_infer_spend_from_another_campaign_day_or_missing_value(api, change):
    with pytest.raises(reports.Pending):
        api.spend()
    api.documents["spCampaigns"][0].update(change)
    with pytest.raises(reports.ReportError):
        api.spend()


def test_duplicate_campaign_totals_rejected(api):
    with pytest.raises(reports.Pending):
        api.spend()
    api.documents["spCampaigns"] *= 2
    with pytest.raises(reports.ReportError):
        api.spend()
