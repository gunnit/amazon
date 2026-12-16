"""Narrow, synchronous SP v3 transport for the server-side approval executor.

Contract: https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/SponsoredProducts_prod_3p.json
Profiles: https://d3a0d0y2hgofx6.cloudfront.net/openapi/en-us/profiles/3-0/openapi.yaml

The executor owns authorization, spend policy, durable idempotency and readback.
There is no SP If-Match header. A version is an observation, not a write lock.
Use a dedicated client and Provider per execution. Never retry an uncertain PUT.
"""
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.core.amazon.advertising_client import (
    ADS_API_ENDPOINTS, ADS_MARKETPLACE_BY_COUNTRY, ADS_REGION_BY_COUNTRY, AdvertisingAPIClient,
)
from app.core.exceptions import AmazonAPIError

from .optimizer import MIN_BID
from .reports import Group, Keyword

PAGE_LIMIT = 5
PAGE_SIZE = 100
READ_TTL_SECONDS = 60
MEDIA = {
    "campaigns": "application/vnd.spCampaign.v3+json",
    "adGroups": "application/vnd.spAdGroup.v3+json",
    "productAds": "application/vnd.spProductAd.v3+json",
    "keywords": "application/vnd.spKeyword.v3+json",
    "targets": "application/vnd.spTargetingClause.v3+json",
}


@dataclass(frozen=True)
class Current:
    state: str
    daily_budget: Decimal
    groups: list[Group]
    version: str
    updated: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class Usage:
    daily_budget: Decimal
    percent: Decimal
    at: datetime


@dataclass(frozen=True)
class Permit:
    approval_id: UUID
    profile_id: str
    campaign_id: str
    keyword_id: str | None
    before: str
    after: str


class ProviderError(ValueError):
    """Deliberately omit credentials, raw provider responses and signed URLs."""


def _check(condition, detail="Risposta Amazon Ads incompleta o non verificabile."):
    if not condition:
        raise ProviderError(detail)


def _object(value) -> dict:
    _check(isinstance(value, dict))
    return value


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs))
    return result


def _id(value) -> str:
    _check(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) and int(value) < 2**63)
    return value


def _time(value) -> datetime:
    _check(isinstance(value, str))
    try:
        parsed = datetime.fromisoformat(value)
        _check(parsed.utcoffset() is not None)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        raise ProviderError("Orario Amazon Ads non verificabile.") from None


def _amount(value, *, bid=False) -> Decimal:
    _check(type(value) in (int, Decimal))
    number = Decimal(value)
    _check(number.is_finite() and 0 < number <= 100000 and number == number.quantize(Decimal("0.01")))
    if bid:
        _check(MIN_BID <= number <= 100)
    return number


def _one(payload: dict, key: str, expected: str) -> dict:
    success = payload.get("success")
    _check(set(payload) <= {"success", "error"} and payload.get("error", []) == [])
    _check(isinstance(success, list) and len(success) == 1)
    item = _object(success[0])
    _check(type(item.get("index")) is int and item["index"] == 0 and item.get(key) == expected)
    return item


class Provider:
    def __init__(
        self, client: AdvertisingAPIClient, profile_id: str, marketplace_id: str,
        country: str, account_type: str, timezone: str, sku_asins: dict[str, str] | None = None,
    ):
        _check(country in {"IT", "FR", "DE", "ES", "NL", "BE"} and ADS_REGION_BY_COUNTRY[country] == "EU")
        _check(marketplace_id == ADS_MARKETPLACE_BY_COUNTRY[country])
        _check(account_type in {"seller", "vendor"})
        try:
            ZoneInfo(timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError, OSError):
            raise ProviderError("Fuso Amazon Ads non valido.") from None
        self._profile = _id(profile_id)
        self._scope = (country, marketplace_id, account_type, timezone)
        self._client = client
        self._credentials = (client.client_id, client.client_secret, client.refresh_token)
        self._asins = dict(sku_asins or {})
        self._observation = None
        self._used = set()
        self._pin()

    def _pin(self):
        c = self._client
        _check(c.base_url == ADS_API_ENDPOINTS["EU"] and not c._client.follow_redirects,
               "Endpoint Amazon Ads non autorizzato.")
        _check(all(self._credentials) and (c.client_id, c.client_secret, c.refresh_token) == self._credentials)

    def _request(self, method, path, *, media="application/json", body=None, status=200, scoped=True):
        self._pin()
        headers = {"Accept": media}
        if body is not None:
            headers["Content-Type"] = media
        try:
            if method == "PUT":
                # The shared client's authenticated mode automatically replays
                # on 401. Supply the same scoped headers explicitly for one PUT.
                headers.update({
                    "Authorization": f"Bearer {self._client._ensure_access_token()}",
                    "Amazon-Advertising-API-ClientId": self._client.client_id,
                    "Amazon-Advertising-API-Scope": self._profile,
                })
            response = self._client._request(
                method, path, profile_id=self._profile if scoped else None,
                json_body=body, headers=headers, authenticated=method != "PUT",
            )
            _check(response.status_code == status)
            return _object(json.loads(response.content, parse_float=Decimal, object_pairs_hook=_unique))
        except (AmazonAPIError, httpx.HTTPError, ValueError, RecursionError, OverflowError):
            raise ProviderError("Esito Amazon Ads non verificato. Non ripetere l’operazione.") from None

    def _verify_profile(self):
        profile = self._request("GET", f"/v2/profiles/{self._profile}", scoped=False)
        info = _object(profile.get("accountInfo"))
        _check(str(profile.get("profileId")) == self._profile and profile.get("currencyCode") == "EUR")
        _check((profile.get("countryCode"), info.get("marketplaceStringId"), info.get("type"),
                profile.get("timezone")) == self._scope, "Il profilo Amazon Ads non corrisponde all’account.")
        _check(info.get("validPaymentMethod", True) is True and not info.get("subType"))

    def _list(self, entity: str, campaign: str) -> list[dict]:
        states = ["ENABLED", "PAUSED"] if entity == "campaigns" else ["ENABLED"]
        body = {"campaignIdFilter": {"include": [campaign]}, "stateFilter": {"include": states},
                "includeExtendedDataFields": True, "maxResults": PAGE_SIZE}
        rows, seen, total = [], set(), None
        collection = "targetingClauses" if entity == "targets" else entity
        for _ in range(PAGE_LIMIT):
            page = self._request("POST", f"/sp/{entity}/list", media=MEDIA[entity], body=body)
            _check(set(page) <= {collection, "totalResults", "nextToken"})
            values = page.get(collection)
            _check(isinstance(values, list) and len(values) <= PAGE_SIZE)
            count = page.get("totalResults")
            _check(type(count) is int and 0 <= count <= PAGE_LIMIT * PAGE_SIZE and total in (None, count))
            total = count
            for value in values:
                _check(_object(value).get("campaignId") == campaign and value.get("state") in states)
                rows.append(value)
            token = page.get("nextToken")
            if token is None:
                _check(len(rows) == total)
                return rows
            _check(values and len(rows) < total and isinstance(token, str) and token and token not in seen)
            seen.add(token)
            body["nextToken"] = token
        raise ProviderError("Inventario Amazon Ads oltre il limite di paginazione.")

    def _no_rules(self, campaign):
        budget = self._request("GET", f"/sp/campaigns/{campaign}/budgetRules")
        _check(budget == {"associatedRules": []})
        rules = self._request(
            "POST", "/sp/rules/optimization/search", media="application/vnd.spoptimizationrules.v2+json",
            body={"campaignFilter": {"campaignId": {"filterType": "EXACT_MATCH", "values": [campaign]}},
                  "maxResults": 1},
        )
        _check(set(rules) <= {"code", "optimizationRules", "nextToken"} and rules.get("optimizationRules") == []
               and rules.get("nextToken") is None and rules.get("code") in (None, "SUCCESS"))
        _check(not self._list("targets", campaign), "Target di prodotto non supportati.")

    def _product(self, ad: dict) -> str:
        if self._scope[2] == "vendor":
            asin = ad.get("asin")
        else:
            # SP product ads document SKU only for sellers. Require the exact
            # account/marketplace SKU mapping from the executor's signed feed.
            sku = ad.get("sku")
            _check(isinstance(sku, str) and sku)
            asin = self._asins.get(sku)
            _check(ad.get("asin", asin) == asin)
        _check(isinstance(asin, str) and re.fullmatch(r"[A-Z0-9]{10}", asin))
        return asin

    def read(self, campaign_id: str) -> Current:
        self._observation = None
        started = time.monotonic()
        campaign_id = _id(campaign_id)
        self._verify_profile()
        campaigns = self._list("campaigns", campaign_id)
        _check(len(campaigns) == 1)
        campaign = campaigns[0]
        _check(campaign.get("targetingType") == "MANUAL" and campaign.get("autoManageCampaign", False) is False)
        _check(not campaign.get("marketplaceBudgetAllocation") and not campaign.get("globalCampaignId"))
        bidding = _object(campaign.get("dynamicBidding"))
        _check(set(bidding) <= {"strategy", "placementBidding", "shopperCohortBidding"}
               and bidding.get("strategy") == "MANUAL" and bidding.get("shopperCohortBidding", []) == [])
        placements = bidding.get("placementBidding", [])
        _check(isinstance(placements, list) and all(
            type(_object(p).get("percentage")) is int and p["percentage"] == 0 for p in placements
        ))
        budget = _object(campaign.get("budget"))
        _check(budget.get("budgetType") == "DAILY")
        daily = _amount(budget.get("budget"))
        _check(_amount(budget.get("effectiveBudget", daily)) == daily)
        self._no_rules(campaign_id)
        updated = {}

        def remember(row, kind, key):
            value = _id(row.get(key))
            identity = f"{kind}:{value}"
            _check(identity not in updated)
            extra = _object(row.get("extendedData"))
            updated[identity] = _time(extra.get("lastUpdateDateTime"))
            return value

        remember(campaign, "campaign", "campaignId")
        inventory = {}
        for group in self._list("adGroups", campaign_id):
            _check(not group.get("globalAdGroupId"))
            inventory[remember(group, "adGroup", "adGroupId")] = []
        _check(inventory)
        products, ad_ids = {}, {}
        for ad in self._list("productAds", campaign_id):
            key = _id(ad.get("adGroupId"))
            _check(key in inventory and key not in products)
            _check(not ad.get("globalAdId") and not ad.get("globalStoreSetting"))
            ad_ids[key] = (remember(ad, "productAd", "adId"), ad.get("sku"))
            products[key] = self._product(ad)
        _check(products.keys() == inventory.keys())
        bids = {}
        for kw in self._list("keywords", campaign_id):
            key = _id(kw.get("adGroupId"))
            _check(key in inventory and not kw.get("globalKeywordId"))
            kid = remember(kw, "keyword", "keywordId")
            # Missing bid means inheritance. Writing an explicit bid would lose
            # that behavior, so neither substitutes nor default bids are allowed.
            bids[kid] = _amount(kw.get("bid"), bid=True)
            text = kw.get("keywordText")
            _check(isinstance(text, str) and text.strip() and kw.get("matchType") in ("EXACT", "BROAD", "PHRASE"))
            inventory[key].append(Keyword(keyword_id=kid, keyword=text, match_type=kw["matchType"],
                                          bid=bids[kid], state="ENABLED"))
        _check(all(inventory.values()))
        groups = [Group(ad_group_id=key, state="ENABLED", advertised_asins=[products[key]],
                        keywords=sorted(inventory[key], key=lambda k: k.keyword_id)) for key in sorted(inventory)]
        state = campaign["state"]
        fingerprint = [self._profile, state, daily, updated, ad_ids, [group.model_dump() for group in groups]]
        version = hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
        self._observation = (started, campaign_id, state, bids, daily)
        return Current(state, daily, groups, version, updated)

    def usage(self, campaign_id: str) -> Usage:
        campaign_id = _id(campaign_id)
        if self._observation is None:
            self._verify_profile()
        else:
            _check(campaign_id == self._observation[1])
        payload = self._request(
            "POST", "/sp/campaigns/budget/usage", media="application/vnd.spcampaignbudgetusage.v1+json",
            body={"campaignIds": [campaign_id]}, status=207,
        )
        row = _one(payload, "campaignId", campaign_id)
        percent = row.get("budgetUsagePercent")
        _check(set(row) == {"index", "campaignId", "budget", "budgetUsagePercent", "usageUpdatedTimestamp"})
        _check(type(percent) in (int, Decimal) and Decimal(percent).is_finite() and 0 <= percent <= 100000)
        return Usage(_amount(row.get("budget")), Decimal(percent), _time(row.get("usageUpdatedTimestamp")))

    def write(self, permit: Permit) -> None:
        observed, self._observation = self._observation, None
        _check(observed and type(permit) is Permit and isinstance(permit.approval_id, UUID))
        _check(permit.approval_id.int and permit.approval_id not in self._used)
        started, campaign_id, state, bids, daily = observed
        _check(time.monotonic() - started <= READ_TTL_SECONDS and permit.profile_id == self._profile
               and permit.campaign_id == campaign_id and permit.before != permit.after)
        if permit.keyword_id is None:
            _check(permit.before == state and permit.after in ("ENABLED", "PAUSED"))
            entity, key, value = "campaigns", "campaignId", campaign_id
            update = {key: value, "state": permit.after}
        else:
            entity, key, value = "keywords", "keywordId", _id(permit.keyword_id)
            _check(state == "ENABLED" and value in bids)
            for amount in (permit.before, permit.after):
                _check(isinstance(amount, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", amount))
            before, after = Decimal(permit.before), _amount(Decimal(permit.after), bid=True)
            # A reversal of a 15% reduction must fit the original 15% bound.
            _check(before == bids[value] and after <= daily
                   and 0 < abs(before - after) <= max(before, after) * Decimal("0.15"))
            # JSON requires a number. Bound to cents, then verify the serialized value.
            update = {key: value, "bid": float(after)}
            _check(Decimal(json.dumps(update["bid"])) == after)
        self._used.add(permit.approval_id)
        payload = self._request("PUT", f"/sp/{entity}", media=MEDIA[entity], body={entity: [update]}, status=207)
        _check(set(payload) == {entity})
        result = _one(_object(payload[entity]), key, value)
        _check(set(result) == {"index", key})
