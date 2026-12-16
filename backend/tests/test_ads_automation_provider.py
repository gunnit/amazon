"""SP transport contract tests. All OAuth, profile, list and PUT traffic stays in memory."""
import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest

from app.core.amazon.advertising_client import AdvertisingAPIClient
from app.services.ads_automation.provider import Permit, Provider, ProviderError, Usage


HOST = "https://advertising-api-eu.amazon.com"
MARKET = "APJ6JRA9NG5V4"
PROFILE = "/v2/profiles/111"
CAMPAIGN = "/sp/campaigns/list"
GROUP = "/sp/adGroups/list"
KEYWORD = "/sp/keywords/list"
PRODUCT = "/sp/productAds/list"
TARGET = "/sp/targets/list"
RULES = "/sp/rules/optimization/search"
BUDGET_RULES = "/sp/campaigns/222/budgetRules"
USAGE = "/sp/campaigns/budget/usage"
UPDATED = "2026-12-16T10:42:00Z"


def responses():
    def page(name, **values):
        return {name: [dict(
            campaignId="222", state="ENABLED", extendedData={"lastUpdateDateTime": UPDATED}, **values
        )], "totalResults": 1}

    return {
        PROFILE: {"profileId": 111, "countryCode": "IT", "currencyCode": "EUR",
                  "timezone": "Europe/Paris", "accountInfo": {"marketplaceStringId": MARKET, "type": "vendor"}},
        CAMPAIGN: page("campaigns", targetingType="MANUAL", budget={"budgetType": "DAILY", "budget": 18},
                       dynamicBidding={"strategy": "MANUAL", "placementBidding": [{"percentage": 0}]}),
        GROUP: page("adGroups", adGroupId="333", defaultBid=0.25),
        PRODUCT: page("productAds", adGroupId="333", adId="444", asin="B00000TEST"),
        KEYWORD: page("keywords", adGroupId="333", keywordId="555", keywordText="zaino",
                      matchType="EXACT", bid=0.80),
        TARGET: {"targetingClauses": [], "totalResults": 0},
        RULES: {"optimizationRules": []},
        BUDGET_RULES: {"associatedRules": []},
        USAGE: {"success": [{"index": 0, "campaignId": "222", "budget": 18, "budgetUsagePercent": 33.25,
                             "usageUpdatedTimestamp": UPDATED}], "error": []},
        "/sp/keywords": {"keywords": {"success": [{"index": 0, "keywordId": "555"}], "error": []}},
        "/sp/campaigns": {"campaigns": {"success": [{"index": 0, "campaignId": "222"}]}},
    }


@pytest.fixture
def amazon():
    calls = []
    routes = responses()

    def handle(req):
        calls.append(req)
        path = req.url.path
        if path == "/auth/o2/token":
            assert str(req.url) == "https://api.amazon.com/auth/o2/token"
            assert b"grant_type=refresh_token" in req.content
            return httpx.Response(200, json={"access_token": "fixture-token", "expires_in": 3600})
        assert str(req.url) == HOST + path
        assert req.headers["authorization"] == "Bearer fixture-token"
        assert req.headers["amazon-advertising-api-clientid"] == "fixture-id"
        if path != PROFILE:
            assert req.headers["amazon-advertising-api-scope"] == "111"
        assert req.method == (
            "GET" if path in (PROFILE, BUDGET_RULES) else
            "PUT" if path in ("/sp/campaigns", "/sp/keywords") else "POST"
        )
        if req.method != "GET":
            assert req.headers["content-type"] == req.headers["accept"]
        if path.endswith("/list"):
            body = json.loads(req.content)
            assert body["campaignIdFilter"] == {"include": ["222"]}
            assert body["includeExtendedDataFields"] is True
            assert body["maxResults"] == 100
            assert body["stateFilter"]["include"] == (["ENABLED", "PAUSED"] if path == CAMPAIGN else ["ENABLED"])
            name = {CAMPAIGN: "Campaign", GROUP: "AdGroup", KEYWORD: "Keyword",
                    PRODUCT: "ProductAd", TARGET: "TargetingClause"}[path]
            assert req.headers["accept"] == f"application/vnd.sp{name}.v3+json"
        if path == RULES:
            assert req.headers["accept"] == "application/vnd.spoptimizationrules.v2+json"
            assert json.loads(req.content)["campaignFilter"] == {
                "campaignId": {"filterType": "EXACT_MATCH", "values": ["222"]},
            }
        response = routes[path]
        if callable(response):
            return response(req)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(207 if req.method == "PUT" or path == USAGE else 200, json=response)

    transport = httpx.Client(transport=httpx.MockTransport(handle))
    with patch("app.core.amazon.advertising_client.httpx.Client", return_value=transport):
        client = AdvertisingAPIClient("fixture-id", "fixture-secret", "fixture-refresh", "IT", base_url=HOST)
    try:
        yield client, routes, calls
    finally:
        client.close()


def adapter(amazon, **change):
    kwargs = dict(profile_id="111", marketplace_id=MARKET, country="IT", timezone="Europe/Paris",
                  account_type="vendor")
    return Provider(amazon[0], **{**kwargs, **change})


def permit(**change):
    return replace(Permit(uuid4(), "111", "222", "555", "0.80", "0.88"), **change)


def puts(amazon):
    return [req for req in amazon[2] if req.method == "PUT"]


def test_read_verified_inventory_dates_and_scoped_budget_usage(amazon):
    p = adapter(amazon)
    current = p.read("222")
    assert current.state == "ENABLED" and current.daily_budget == Decimal("18")
    group, = current.groups
    assert group.advertised_asins == ["B00000TEST"] and group.ad_group_id == "333"
    kw, = group.keywords
    assert (kw.keyword_id, kw.keyword, kw.bid, kw.match_type) == ("555", "zaino", Decimal("0.80"), "EXACT")
    assert current.updated == {k: datetime.fromisoformat(UPDATED) for k in (
        "campaign:222", "adGroup:333", "productAd:444", "keyword:555",
    )}
    assert p.usage("222") == Usage(Decimal(18), Decimal("33.25"), datetime(2026, 12, 16, 10, 42, tzinfo=UTC))
    req = amazon[2][-1]
    assert json.loads(req.content) == {"campaignIds": ["222"]}
    assert req.headers["content-type"] == "application/vnd.spcampaignbudgetusage.v1+json"
    assert p.read("222").version == current.version
    amazon[1][KEYWORD]["keywords"][0]["extendedData"]["lastUpdateDateTime"] = "2026-12-16T10:43:00Z"
    assert p.read("222").version != current.version
    assert not puts(amazon)


def test_keyword_write_is_minimal_and_cannot_replay(amazon):
    provider = adapter(amazon)
    approval = permit()
    provider.read("222")
    provider.write(approval)
    req, = puts(amazon)
    assert req.url.path == "/sp/keywords"
    assert req.headers["content-type"] == "application/vnd.spKeyword.v3+json"
    assert json.loads(req.content) == {"keywords": [{"keywordId": "555", "bid": 0.88}]}
    provider.read("222")
    with pytest.raises(ProviderError):
        provider.write(approval)
    assert len(puts(amazon)) == 1


@pytest.mark.parametrize("before,after", [("PAUSED", "ENABLED"), ("ENABLED", "PAUSED")])
def test_campaign_update_only_sends_approved_state(amazon, before, after):
    amazon[1][CAMPAIGN]["campaigns"][0]["state"] = before
    provider = adapter(amazon)
    provider.read("222")
    provider.write(permit(keyword_id=None, before=before, after=after))
    req, = puts(amazon)
    assert req.url.path == "/sp/campaigns"
    assert req.headers["content-type"] == "application/vnd.spCampaign.v3+json"
    assert json.loads(req.content) == {"campaigns": [{"campaignId": "222", "state": after}]}


@pytest.mark.parametrize("change", [
    {"profile_id": "112"}, {"campaign_id": "223"}, {"approval_id": UUID(int=0)},
    {"keyword_id": "556"}, {"before": "0.81"}, {"after": "0"}, {"after": "0.8"}, {"after": "0.777"},
    {"after": "NaN"}, {"after": "19"}, {"after": "1.20"}, {"after": "0.66"},
    {"keyword_id": None, "before": "ENABLED", "after": "ARCHIVED"},
])
def test_approval_scope_baseline_and_authorized_fields(amazon, change):
    p = adapter(amazon)
    p.read("222")
    with pytest.raises(ProviderError):
        p.write(permit(**change))
    assert not puts(amazon)


def test_read_required_before_even_a_valid_permit_and_expired_or_failed_reads_never_reused(amazon, monkeypatch):
    p = adapter(amazon)
    with pytest.raises(ProviderError):
        p.write(permit())
    p.read("222")
    amazon[1][PROFILE]["profileId"] = 112
    with pytest.raises(ProviderError):
        p.read("222")
    with pytest.raises(ProviderError):
        p.write(permit())
    amazon[1][PROFILE]["profileId"] = 111
    p.read("222")
    monkeypatch.setattr("app.services.ads_automation.provider.time.monotonic", lambda: 10**15)
    with pytest.raises(ProviderError):
        p.write(permit())
    assert not puts(amazon)


def test_reversal_of_fifteen_percent_reduction_with_fresh_read(amazon):
    p = adapter(amazon)
    p.read("222")
    p.write(permit(after="0.68"))
    amazon[1][KEYWORD]["keywords"][0]["bid"] = 0.68
    p.read("222")
    p.write(permit(before="0.68", after="0.80"))
    assert len(puts(amazon)) == 2


@pytest.mark.parametrize("endpoint", ["https://ads.invalid", HOST + "/fake", "https://advertising-api.amazon.com"])
def test_pinned_region_before_auth_and_at_write(amazon, endpoint):
    p = adapter(amazon)
    p.read("222")
    count = len(amazon[2])
    amazon[0].base_url = endpoint
    with pytest.raises(ProviderError):
        p.write(permit())
    with pytest.raises(ProviderError):
        adapter(amazon)
    assert len(amazon[2]) == count


def test_swapped_credentials_after_read_never_reach_write_transport(amazon):
    p = adapter(amazon)
    p.read("222")
    amazon[0].refresh_token = "different"
    with pytest.raises(ProviderError):
        p.write(permit())
    assert not puts(amazon)


@pytest.mark.parametrize("field,value", [
    ("profileId", 555), ("countryCode", "DE"), ("timezone", "UTC"), ("currencyCode", "USD"),
    ("accountInfo", {"marketplaceStringId": MARKET, "type": "seller"}),
    ("accountInfo", {"marketplaceStringId": "OTHER", "type": "vendor"}),
])
def test_profile_scope_checked_before_inventory(amazon, field, value):
    amazon[1][PROFILE][field] = value
    with pytest.raises(ProviderError):
        adapter(amazon).read("222")
    assert [r.url.path for r in amazon[2]] == ["/auth/o2/token", PROFILE]


@pytest.mark.parametrize("route,field,change", [
    (CAMPAIGN, "campaigns", {"budget": {"budget": 18, "effectiveBudget": 19, "budgetType": "DAILY"}}),
    (CAMPAIGN, "campaigns", {"budget": {"budget": 18, "budgetType": "OTHER"}}),
    (CAMPAIGN, "campaigns", {"globalCampaignId": "777"}),
    (CAMPAIGN, "campaigns", {"state": "ARCHIVED"}),
    (CAMPAIGN, "campaigns", {"targetingType": "AUTO"}),
    (CAMPAIGN, "campaigns", {"autoManageCampaign": True}),
    (CAMPAIGN, "campaigns", {"dynamicBidding": {"strategy": "AUTO_FOR_SALES"}}),
    (CAMPAIGN, "campaigns", {"dynamicBidding": {"strategy": "MANUAL", "placementBidding": [{"percentage": 5}]}}),
    (CAMPAIGN, "campaigns", {"dynamicBidding": {"strategy": "MANUAL", "newAdjustment": True}}),
    (CAMPAIGN, "campaigns", {"dynamicBidding": {"strategy": "MANUAL", "shopperCohortBidding": [{}]}}),
    (GROUP, "adGroups", {"state": "PAUSED"}),
    (GROUP, "adGroups", {"campaignId": "123"}),
    (PRODUCT, "productAds", {"asin": None}),
    (PRODUCT, "productAds", {"adGroupId": "999"}),
    (KEYWORD, "keywords", {"bid": None}),
    (KEYWORD, "keywords", {"bid": True}),
    (KEYWORD, "keywords", {"matchType": "OTHER"}),
    (KEYWORD, "keywords", {"extendedData": {}}),
    (KEYWORD, "keywords", {"extendedData": {"lastUpdateDateTime": "2026-12-16T11:00:00"}}),
    (KEYWORD, "keywords", {"campaignId": "221"}),
])
def test_no_unsupported_or_incomplete_inventory(amazon, route, field, change):
    amazon[1][route][field][0].update(change)
    with pytest.raises(ProviderError):
        adapter(amazon).read("222")
    assert not puts(amazon)


@pytest.mark.parametrize("route,response", [
    (RULES, {"optimizationRules": [{"id": "42"}]}), (RULES, {"optimizationRules": [], "nextToken": "more"}),
    (BUDGET_RULES, {"associatedRules": [{}]}),
    (TARGET, {"targetingClauses": [{"state": "ENABLED", "campaignId": "222"}], "totalResults": 1}),
    (PRODUCT, {"productAds": [], "totalResults": 0}), (PRODUCT, {"productAds": [], "totalResults": 1}),
    (KEYWORD, {"keywords": [], "totalResults": 0}),
    (TARGET, {"targetingClauses": [], "totalResults": 0, "error": ["partial"]}),
])
def test_block_conflicting_rules_target_types_and_incomplete_pages(amazon, route, response):
    amazon[1][route] = response
    with pytest.raises(ProviderError):
        adapter(amazon).read("222")


def test_seller_requires_signed_sku_mapping(amazon):
    amazon[1][PROFILE]["accountInfo"]["type"] = "seller"
    ad = amazon[1][PRODUCT]["productAds"][0]
    del ad["asin"]
    ad["sku"] = "sku-A"
    with pytest.raises(ProviderError):
        adapter(amazon, account_type="seller").read("222")
    p = adapter(amazon, account_type="seller", sku_asins={"sku-A": "B00000TEST"})
    assert p.read("222").groups[0].advertised_asins == ["B00000TEST"]
    ad["asin"] = "B00000DIFF"
    with pytest.raises(ProviderError):
        p.read("222")


def test_multiple_products_for_the_same_group_rejected(amazon):
    page = amazon[1][PRODUCT]
    page["totalResults"] = 2
    page["productAds"].append({**page["productAds"][0], "adId": "445", "asin": "B00000DIFF"})
    with pytest.raises(ProviderError):
        adapter(amazon).read("222")


@pytest.mark.parametrize("mode", ["valid", "duplicate", "repeat", "change", "unbounded"])
def test_pages_are_bounded_consistent_and_unique(amazon, mode):
    original = deepcopy(amazon[1][KEYWORD])

    def page(req):
        second = json.loads(req.content).get("nextToken")
        payload = deepcopy(original)
        payload["totalResults"] = 501 if mode == "unbounded" else 3 if mode == "repeat" else 2
        if not second or mode == "repeat":
            payload["nextToken"] = "more"
        if second:
            assert second == "more"
            payload["keywords"][0]["keywordId"] = "555" if mode == "duplicate" else "556"
            if mode == "change":
                payload["totalResults"] = 3
        return httpx.Response(200, json=payload)

    amazon[1][KEYWORD] = page
    p = adapter(amazon)
    if mode == "valid":
        assert [kw.keyword_id for kw in p.read("222").groups[0].keywords] == ["555", "556"]
    else:
        with pytest.raises(ProviderError):
            p.read("222")
    assert sum(req.url.path == KEYWORD for req in amazon[2]) <= 2


@pytest.mark.parametrize("status", [200, 307, 400, 401, 403, 429, 500, 503, "timeout"])
def test_no_replay_even_after_auth_failure_or_ambiguous_write(amazon, status):
    p = adapter(amazon)
    p.read("222")

    def ambiguous(req):
        if status == "timeout":
            raise httpx.ReadTimeout("unknown", request=req)
        return httpx.Response(status, json={"private": "do-not-echo"})

    amazon[1]["/sp/keywords"] = ambiguous
    approval = permit()
    with pytest.raises(ProviderError) as error:
        p.write(approval)
    assert "do-not-echo" not in str(error.value)
    p.read("222")
    with pytest.raises(ProviderError):
        p.write(approval)
    assert len(puts(amazon)) == 1


@pytest.mark.parametrize("response", [
    {}, {"success": []}, {"success": [{"index": 0}]}, {"success": [{"index": 1, "keywordId": "555"}]},
    {"success": [{"index": 0, "keywordId": "556"}]}, {"success": [{"index": False, "keywordId": "555"}]},
    {"success": [{"index": 0, "keywordId": "555"}], "error": [{"index": 0}]},
    {"success": [{"index": 0, "keywordId": "555"}] * 2},
])
def test_partial_or_mismatched_http_207_is_never_success(amazon, response):
    p = adapter(amazon)
    p.read("222")
    amazon[1]["/sp/keywords"] = {"keywords": response}
    with pytest.raises(ProviderError):
        p.write(permit())
    assert len(puts(amazon)) == 1


def test_malformed_duplicate_keys_on_wire_cannot_hide_a_second_write_result(amazon):
    p = adapter(amazon)
    p.read("222")
    amazon[1]["/sp/keywords"] = httpx.Response(
        207, content=b'{"keywords":{"error":[{"index":0}],"error":[],"success":[{"index":0,"keywordId":"555"}]}}'
    )
    with pytest.raises(ProviderError):
        p.write(permit())
    assert len(puts(amazon)) == 1


@pytest.mark.parametrize("change", [
    {"campaignId": "333"}, {"index": 1}, {"budget": 0}, {"budgetUsagePercent": None},
    {"budgetUsagePercent": -5}, {"usageUpdatedTimestamp": None}, {"usageUpdatedTimestamp": "2026-12-16"},
])
def test_budget_estimates_require_matching_campaign_and_real_timestamp(amazon, change):
    amazon[1][USAGE]["success"][0].update(change)
    with pytest.raises(ProviderError):
        adapter(amazon).usage("222")


def test_standalone_usage_requires_matching_profile_before_budget_read(amazon):
    amazon[1][PROFILE]["profileId"] = 112
    with pytest.raises(ProviderError):
        adapter(amazon).usage("222")
    assert USAGE not in [req.url.path for req in amazon[2]]
