"""Offline checks for cross-profile Ads v1 history reports."""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.amazon import ads_history_report as history
from app.core.amazon.reporting_v1 import ReportingV1
from app.core.exceptions import AmazonAPIError


EU = "https://advertising-api-eu.amazon.com"
NA = "https://advertising-api.amazon.com"
REPORT_ID = "synthetic-history.1"
PARTS = [{"url": "https://example.s3.amazonaws.com/history.gz"}]
START = date(2025, 3, 1)
END = date(2025, 3, 31)


def profile(profile_id, advertiser, country, role, currency="EUR", region=EU, client_id="example"):
    client = SimpleNamespace(marketplace_country=country, client_id=client_id, base_url=region)
    adapter = ReportingV1(client, role)
    # As in the worker, bindings are resolved separately before report I/O.
    adapter.advertiser, adapter.profile, adapter.currency = advertiser, profile_id, currency
    return adapter


def bindings():
    return {
        "a": profile("111", "adv-2", "IT", "seller"),
        "b": profile("222", "adv-1", "DE", "vendor"),
    }


def batch(source="campaigns", **changes):
    options = dict(source=source, start_date=START, end_date=END, scope_digest=None, report_id=REPORT_ID)
    return SimpleNamespace(**{**options, **changes})


def row(advertiser="adv-2", country="IT", product="SPONSORED_PRODUCTS", **changes):
    return {
        "date.value": START.isoformat(), "campaign.id": "51", "campaign.country": country,
        "advertiserAccount.id": advertiser, "adProduct.value": product, "budgetCurrency.value": "EUR",
        "metric.totalCost": Decimal("3.21"), "metric.sales": Decimal("24.81"), "metric.purchases": 2,
        "metric.impressions": 110, "metric.clicks": 6,
        "metric.unitsSoldFromClicks": 3, "metric.unitsSold": 4,
        "campaign.name": "Example", "campaign.deliveryStatus": "PAUSED", **changes,
    }


def test_country_alias_routes_to_authorized_uk_marketplace():
    report = history.HistoryReport(batch(), {"a": profile("123", "adv-2", "UK", "seller", "GBP")})
    result = report.parse([row(country="UK", **{"budgetCurrency.value": "GBP"})])
    assert len(result["a", "sp_campaigns"]) == 1


class Provider:
    """Use the real adapter's request envelope, response and row validation."""
    def __init__(self, monkeypatch, source="campaigns", profiles=None):
        self.report = history.HistoryReport(batch(source), profiles or bindings())
        self.calls = []
        self.downloads = []
        self.rows = []
        self.reply = {
            **deepcopy(self.report.spec),
            "status": "COMPLETED", "reportId": REPORT_ID,
            "linkedAccounts": [{"advertiserAccountId": a} for a in reversed(self.report.advertisers)],
            "completedReportParts": PARTS,
            "creationDateTime": "2025-04-04T06:00:00.100Z",
            "completedDateTime": "2025-04-04T06:15:00Z",
        }
        self.report.lead.client._request = self.request
        monkeypatch.setattr(history, "iter_rows", self.download)

    def request(self, method, path, *, json_body, profile_id):
        assert method == "POST" and profile_id == self.report.lead.profile
        self.calls.append((path, json_body))
        return SimpleNamespace(json=lambda: {"success": [{"index": 0, "report": self.reply}]})

    def download(self, parts):
        assert parts == PARTS
        self.downloads.append(parts)
        return iter(self.rows)


def test_one_request_and_exact_routing_to_seller_and_vendor(monkeypatch):
    provider = Provider(monkeypatch)
    assert provider.report.submit() == REPORT_ID
    path, payload = provider.calls[0]
    assert path == "/adsApi/v1/create/reports"
    assert payload["accessRequestedAccounts"] == [
        {"advertiserAccountId": "adv-1"}, {"advertiserAccountId": "adv-2"},
    ]
    spec, = payload["reports"]
    assert spec["format"] == "GZIP_JSON"
    assert spec["periods"] == [{"datePeriod": {"startDate": str(START), "endDate": str(END)}}]
    assert "filter" not in spec["query"]
    assert {"campaign.country", "advertiserAccount.id", "adProduct.value",
            "metric.unitsSoldFromClicks", "metric.unitsSold"} <= set(spec["query"]["fields"])
    # Field order is irrelevant. Identical campaign/day keys in two profiles are separate.
    provider.reply["query"]["fields"].reverse()
    provider.rows = [
        row(), row("adv-1", "DE"),
        row(product="Sponsored Brands", **{"campaign.id": "52"}),
        row("adv-1", "DE", "SPONSORED_DISPLAY", **{"campaign.id": "53", "date.value": str(END)}),
        row(product="SPONSORED_TV"), row(product="AMAZON_DSP"),
        row("adv-1", "IT"), row("adv-2", "DE"),
    ]
    created, rows = provider.report.retrieve()
    assert provider.calls[1] == ("/adsApi/v1/retrieve/reports", {"reportIds": [REPORT_ID]})
    assert provider.downloads == [PARTS]
    assert created == datetime(2025, 4, 4, 6, 0, 0, 100_000, tzinfo=timezone.utc)
    assert set(rows) == {("a", "sp_campaigns"), ("b", "sp_campaigns"),
                         ("a", "sb_campaigns"), ("b", "sd_campaigns")}
    seller, = rows["a", "sp_campaigns"]
    vendor, = rows["b", "sp_campaigns"]
    assert seller["sales7d"] == vendor["sales14d"] == Decimal("24.81")
    assert "sales14d" not in seller and "sales7d" not in vendor
    assert seller["unitsSoldClicks7d"] == vendor["unitsSoldClicks14d"] == 3
    assert rows["a", "sb_campaigns"][0]["unitsSold"] == 4
    assert rows["b", "sd_campaigns"][0]["date"] == str(END)


def test_one_advertiser_with_two_markets_requested_once(monkeypatch):
    profiles = bindings()
    profiles["b"].advertiser = profiles["a"].advertiser
    provider = Provider(monkeypatch, profiles=profiles)
    provider.report.submit()
    assert provider.calls[0][1]["accessRequestedAccounts"] == [{"advertiserAccountId": "adv-2"}]
    provider.rows = [row(), row(country="DE"), row(country="FR")]
    _, rows = provider.report.retrieve()
    assert set(rows) == {("a", "sp_campaigns"), ("b", "sp_campaigns")}


@pytest.mark.parametrize("scope", [
    {}, {"x": profile("222", "adv-1", "DE", "vendor", region=NA)},
    {"x": profile("333", "adv-2", "IT", "seller")},
    {"x": profile("444", "adv-4", "FR", "vendor", client_id="different")},
    {"x": profile("", "adv-4", "FR", "vendor")}, {"x": profile("444", None, "FR", "vendor")},
])
def test_reject_empty_duplicate_unresolved_and_mixed_grants(scope):
    original = {"a": bindings()["a"]} if scope else {}
    with pytest.raises(AmazonAPIError):
        history.HistoryReport(batch(), {**original, **scope})


@pytest.mark.parametrize("change", [
    "profile", "advertiser", "country", "currency", "account_type", "client_id", "base_url", "source", "dates",
])
def test_reconnect_or_changed_scope_invalidates_receipt(change):
    profiles = bindings()
    original = batch()
    original.scope_digest = history.HistoryReport(original, profiles).binding
    assert history.HistoryReport(original, dict(reversed(profiles.items()))).binding == original.scope_digest
    if change == "source":
        original.source = "sp_keyword_targeting"
    elif change == "dates":
        original.start_date = date(2025, 3, 2)
    elif change in ("base_url", "client_id"):
        for item in profiles.values():
            setattr(item.client, change, NA if change == "base_url" else "changed")
    else:
        setattr(profiles["a"], change, "vendor" if change == "account_type" else "changed")
    with pytest.raises(AmazonAPIError) as err:
        history.HistoryReport(original, profiles)
    assert err.value.error_code == "ADS_PROFILE_CHANGED"


@pytest.mark.parametrize("kind,product,key", [
    ("sp_advertised_product", "SPONSORED_PRODUCTS", "advertisedAsin"),
    ("sd_advertised_product", "SPONSORED_DISPLAY", "promotedAsin"),
    ("sp_keyword_targeting", "SPONSORED_PRODUCTS", "keyword"),
    ("sb_keyword_targeting", "SPONSORED_BRANDS", "keywordText"),
])
def test_breakdown_scopes_and_ad_group_uniqueness(monkeypatch, kind, product, key):
    provider = Provider(monkeypatch, source=kind)
    query = provider.report.spec["query"]
    assert query["filter"] == {"on": {"field": "adProduct.value", "comparisonOperator": "EQUALS",
                                      "values": [product], "not": False}}
    assert {"adGroup.id", "campaign.country", "advertiserAccount.id"} <= set(query["fields"])
    if kind.endswith("targeting"):
        dimensions = {"adGroupTarget.id": "125", "targeting.value": "sample term",
                      "targetingMatchType.value": "EXACT"}
        expected = "sample term"
    else:
        dimensions = {"advertisedProduct.id": "B000000001", "advertisedProductMarketplace.value": "AMAZON_IT"}
        expected = "B000000001"
    assert dimensions.keys() <= set(query["fields"])
    provider.rows = [row(product=product, **dimensions, **{"adGroup.id": g}) for g in ["11", "12"]]
    _, result = provider.report.retrieve()
    assert set(result) == {("a", kind)}
    assert [(r["adGroupId"], r[key]) for r in result["a", kind]] == [("11", expected), ("12", expected)]
    # Repetition, including on a later part, would double spend in a grouped breakdown.
    with pytest.raises(AmazonAPIError):
        provider.report.parse(provider.rows + [provider.rows[0]])
    with pytest.raises(AmazonAPIError):
        provider.report.parse([{**provider.rows[0], "adProduct.value": "SPONSORED_TV"}])
    if kind.endswith("targeting"):
        assert dict(provider.report.parse([{**provider.rows[0], "targetingMatchType.value": "AUTO"}])) == {}
        with pytest.raises(AmazonAPIError):
            provider.report.parse([{**provider.rows[0], "targetingMatchType.value": None}])
    else:
        with pytest.raises(AmazonAPIError):
            provider.report.parse([{**provider.rows[0], "advertisedProductMarketplace.value": "AMAZON_DE"}])


@pytest.mark.parametrize("state", ["PENDING", "PROCESSING", "IN_PROGRESS", "RUNNING"])
def test_pending_is_distinct_from_completed_empty_report(monkeypatch, state):
    provider = Provider(monkeypatch)
    provider.reply["status"] = state
    assert provider.report.retrieve() is None and not provider.downloads
    provider.reply["status"] = "COMPLETED"
    _, rows = provider.report.retrieve()
    assert rows == {} and provider.downloads == [PARTS]


@pytest.mark.parametrize("linked", [[], ["adv-1"], ["adv-1", "adv-1"], ["adv-2", "other"],
                                     ["adv-1", "adv-2", "other"]])
def test_even_an_empty_report_must_cover_the_exact_grants(monkeypatch, linked):
    provider = Provider(monkeypatch)
    provider.reply["linkedAccounts"] = [{"advertiserAccountId": item} for item in linked]
    with pytest.raises(AmazonAPIError) as err:
        provider.report.retrieve()
    assert err.value.error_code == "ADS_HISTORY_SCOPE"
    assert not provider.downloads


@pytest.mark.parametrize("change", [
    {"format": "CSV"}, {"formatOptions": {}}, {"reportId": "unexpected"}, {"periods": []},
    {"status": "FAILED"}, {"failureCode": "FAILED"}, {"warnings": [{"field": "metric.sales"}]},
    {"currencyOfView": "USD"}, {"query": {}}, {"query": {"fields": ["metric.totalCost"]}},
    {"creationDateTime": "2025-04-05T00:00:00"}, {"creationDateTime": "invalid"},
    {"creationDateTime": "2025-03-29T23:59:59Z"},
])
def test_invalid_or_premature_response_never_downloaded(monkeypatch, change):
    provider = Provider(monkeypatch)
    provider.reply.update(change)
    with pytest.raises((AmazonAPIError, ValueError)):
        provider.report.retrieve()
    assert not provider.downloads


def test_timezone_boundary_is_checked_in_utc(monkeypatch):
    provider = Provider(monkeypatch)
    provider.reply["creationDateTime"] = "2025-03-30T00:01:00+02:00"
    with pytest.raises(AmazonAPIError):
        provider.report.retrieve()
    provider.reply["creationDateTime"] = "2025-03-29T23:59:00-01:00"
    created, result = provider.report.retrieve()
    assert created == datetime(2025, 3, 30, 0, 59, tzinfo=timezone.utc)
    assert not result


@pytest.mark.parametrize("bad", [
    None, row(), row("other"), row(country=""), row(country=" "), row(country="ITA"), row(product="UNKNOWN"),
    row(**{"campaign.id": None}), row(**{"metric.sales": "NaN"}), row(**{"metric.totalCost": None}),
    row(**{"budgetCurrency.value": "USD"}), row(**{"date.value": "2025-03-32"}),
    row(**{"date.value": "2025-02-28"}), row(**{"date.value": "2025-04-01"}),
])
def test_duplicate_or_malformed_late_row_rejects_the_whole_report(bad):
    report = history.HistoryReport(batch(), bindings())
    with pytest.raises((AmazonAPIError, ValueError)):
        report.parse(iter([row(), bad]))


@pytest.mark.parametrize("invalid", [None, "", "not/a/report", "123\n", "x" * 150])
def test_opaque_report_id_is_bounded_and_checked_before_use(monkeypatch, invalid):
    provider = Provider(monkeypatch)
    provider.report.batch.report_id = invalid
    with pytest.raises(AmazonAPIError):
        provider.report.retrieve()
    assert not provider.calls
    provider.reply["reportId"] = invalid
    with pytest.raises(AmazonAPIError):
        provider.report.submit()
