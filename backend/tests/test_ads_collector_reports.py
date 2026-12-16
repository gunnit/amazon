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


@pytest.fixture
def api(tmp_path, monkeypatch):
    a = SimpleNamespace(
        created=[], polls=[], fetched=[], documents={}, status={}, code=200, location=None, path=tmp_path,
    )

    def handle(req):
        if req.url.path == "/auth/o2/token":
            return httpx.Response(200, json={"access_token": "fixture-oauth", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer fixture-oauth"
        assert req.url.host == "advertising-api-eu.amazon.com"
        profile = req.headers["amazon-advertising-api-scope"]
        if req.method == "POST":
            assert req.url.path == "/reporting/reports"
            body = json.loads(req.content)
            kind = body["configuration"]["reportTypeId"]
            a.created.append((profile, body))
            receipt = f"receipt-{kind}"
            row = dict(campaignId=123, date=body["endDate"], cost=3.123456, clicks=3, sales7d=6, sales14d=8)
            if kind == "spTargeting":
                row.update(adGroupId="32", keywordId=9007199254740993, keyword="zaino", matchType="EXACT")
            elif kind == "spAdvertisedProduct":
                row.update(adGroupId="32", advertisedAsin="B00000TEST")
            a.documents[kind] = [row]
            a.status[kind] = dict(
                **body, reportId=receipt, status="COMPLETED", createdAt=CREATED.isoformat(),
                updatedAt=NOW.isoformat(), generatedAt=NOW.isoformat(),
                url=SIGNED.replace("synthetic", kind), urlExpiresAt=(NOW + timedelta(minutes=45)).isoformat(),
            )
            return httpx.Response(202, json={"reportId": receipt})
        assert req.method == "GET"
        assert req.headers["accept"] == "application/vnd.getasyncreportresponse.v3+json"
        a.polls.append((profile, req.url.path))
        payload = a.status[req.url.path.split("receipt-")[-1]]
        if isinstance(payload, httpx.Response):
            return payload
        return httpx.Response(200, json=payload)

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
            value = a.documents[self.name]
            data = value if isinstance(value, bytes) else gzip.compress(json.dumps(value).encode())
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
        client, "111", "acct", campaign, "Europe/Paris", now, tmp_path,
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
    assert targeted.created_at == products.created_at == CREATED
    assert targeted.end_date.isoformat() == "2026-12-09"
    assert targeted.start_date.isoformat() == "2026-11-26"
    assert targeted.rows[0].cost == Decimal("3.123456")
    assert targeted.rows[0].keywordId == "9007199254740993"
    assert products.rows[0].advertisedAsin == "B00000TEST"
    assert len(api.created) == 2
    assert all(profile == "111" for profile, _ in api.polls)
    file, = api.path.iterdir()
    assert set(json.loads(file.read_text()).values()) == {"receipt-spTargeting", "receipt-spAdvertisedProduct"}
    assert not any(token in file.read_text() for token in ("private-", "https://", "fixture-oauth"))


def test_cache_isolation_and_vendor_window(api):
    for options in ({}, {"account": "other"}, {"profile": "555"}, {"kind": "vendor"}):
        with pytest.raises(reports.Pending):
            api.history(**options)
    assert len(api.created) == 8
    assert api.created[-1][1]["endDate"] == "2026-12-02"
    api.client.refresh_token = "new-grant"
    with pytest.raises(reports.Pending):
        api.history()
    assert len(api.created) == 10


@pytest.mark.parametrize("change", [
    {"reportId": "wrong"}, {"status": "READY"}, {"startDate": "2026-11-01"},
    {"createdAt": "2026-12-16T22:59:00Z"}, {"createdAt": "2026-12-16T23:11:00Z"},
    {"createdAt": "2026-12-16T23:08:00"}, {"urlExpiresAt": NOW.isoformat()},
    {"failureReason": "private-marker"}, {"endDate": "2026-12-10"},
])
def test_wrong_or_stale_receipt_never_downloaded(api, change):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"].update(change)
    with pytest.raises(reports.ReportError):
        api.history()
    assert not api.fetched


@pytest.mark.parametrize("change", [
    {"columns": ["date", "campaignId"]}, {"groupBy": ["campaign"]}, {"filters": []},
    {"reportTypeId": "spSearchTerm"}, {"format": "JSON"}, {"timeUnit": "SUMMARY"},
    {"adProduct": "SPONSORED_BRANDS"},
])
def test_validate_provider_configuration_against_the_actual_request(api, change):
    with pytest.raises(reports.Pending):
        api.history()
    api.status["spTargeting"]["configuration"].update(change)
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
    api.status["spTargeting"]["url"] = url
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
    payload["url"] = payload["url"].replace("230900Z", "231001Z")
    monkeypatch.setattr(reports, "monotonic", lambda: 10)
    with pytest.raises(reports.ReportError):
        api.history()
    ticks = iter([10])
    monkeypatch.setattr(reports, "monotonic", lambda: next(ticks, 12))
    assert api.history()[0].created_at == CREATED
    payload["createdAt"] = (NOW + timedelta(seconds=1)).isoformat()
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
    assert body["startDate"] == body["endDate"] == "2026-12-17"
    assert body["configuration"]["groupBy"] == ["campaign"]
    assert api.spend() == (Decimal("3.123456"), CREATED)
    api.documents["spCampaigns"].append(dict(date="2026-12-17", campaignId="456", cost=0))
    assert api.spend("456") == (Decimal("0"), CREATED)
    assert len(api.created) == 1
    with pytest.raises(reports.Pending):
        api.spend(now=NOW + timedelta(hours=1))
    with pytest.raises(reports.ReportError):
        api.spend(now=NOW + timedelta(hours=1))


@pytest.mark.parametrize("change", [
    {"campaignId": 999}, {"date": "2026-12-16"}, {"cost": None}, {"cost": -1},
    {"cost": "NaN"}, {"cost": True},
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
