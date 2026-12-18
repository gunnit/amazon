"""A v1 history report can cover multiple authorized profiles of the same organization."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re

from app.core.amazon.ads_history_download import iter_rows
from app.core.amazon.reporting_v1 import FORMAT_OPTIONS, PRODUCTS, _check, _country, _period, _predicate


CAMPAIGNS = ("sp_campaigns", "sb_campaigns", "sd_campaigns")
SOURCES = {
    "campaigns": CAMPAIGNS,
    "sp_advertised_product": ("sp_advertised_product",),
    "sd_advertised_product": ("sd_advertised_product",),
    "sp_keyword_targeting": ("sp_keyword_targeting",),
    "sb_keyword_targeting": ("sb_keyword_targeting",),
}
CAMPAIGN_FIELDS = (
    "date.value", "advertiserAccount.id", "campaign.country", "adProduct.value",
    "campaign.id", "budgetCurrency.value", "metric.impressions", "metric.clicks",
    "metric.totalCost", "metric.sales", "metric.purchases", "metric.unitsSoldFromClicks",
    "metric.unitsSold", "campaign.name", "campaign.deliveryStatus",
)


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def query(adapter, source):
    if source == "campaigns":
        return {"fields": list(CAMPAIGN_FIELDS)}
    _check(source in SOURCES)
    product = source.split("_")[0]
    fields = adapter.query(source)["fields"]
    return {"fields": fields, "filter": _predicate("adProduct.value", PRODUCTS[product])}


def valid_id(value):
    _check(isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_.-]{1,85}", value))
    return value


class HistoryReport:
    def __init__(self, batch, bindings):
        _check(bool(bindings), "ADS_PROFILE_CHANGED")
        self.batch = batch
        self.scopes = {}
        self.lead = next(iter(bindings.values()))
        for account_id, adapter in bindings.items():
            pair = adapter.advertiser, adapter.country
            _check(adapter.profile and adapter.advertiser and adapter.currency and pair not in self.scopes,
                   "ADS_PROFILE_CHANGED")
            _check(adapter.client.client_id == self.lead.client.client_id
                   and adapter.client.base_url == self.lead.client.base_url, "ADS_PROFILE_CHANGED")
            self.scopes[pair] = (account_id, adapter)
        self.advertisers = sorted({adv for adv, _ in self.scopes})
        self.spec = {
            "format": "GZIP_JSON", "formatOptions": FORMAT_OPTIONS,
            "periods": _period(batch.start_date, batch.end_date),
            "query": query(self.lead, batch.source),
        }
        self.binding = digest([self.spec, self.lead.client.client_id, self.lead.client.base_url,
                               sorted((str(k), a.advertiser, a.profile, a.country, a.currency, a.account_type)
                                      for k, a in bindings.items())])
        _check(not batch.scope_digest or self.binding == batch.scope_digest, "ADS_PROFILE_CHANGED")

    def _call(self, operation, body):
        return self.lead._report(self.lead._post(self.lead.profile, operation, body))

    def submit(self):
        response = self._call("create/reports", {
            "accessRequestedAccounts": [{"advertiserAccountId": adv} for adv in self.advertisers],
            "reports": [self.spec],
        })
        return valid_id(response.get("reportId"))

    def retrieve(self):
        report_id = valid_id(self.batch.report_id)
        report = self._call("retrieve/reports", {"reportIds": [report_id]})
        _check(report.get("reportId") == report_id)
        if report.get("status") in {"PENDING", "PROCESSING", "RUNNING", "IN_PROGRESS"}:
            return None
        _check(report.get("status") == "COMPLETED" and not report.get("failureCode"), "REPORT_FAILED")
        _check(not report.get("warnings") and not report.get("currencyOfView"))
        _check(report.get("format") == self.spec["format"] and report.get("formatOptions") == FORMAT_OPTIONS)
        _check(report.get("periods") == self.spec["periods"])
        actual = report.get("query") or {}
        expected = self.spec["query"]
        _check(isinstance(actual.get("fields"), list) and sorted(actual["fields"]) == sorted(expected["fields"])
               and actual.get("filter") == expected.get("filter"))
        linked = report.get("linkedAccounts") or []
        _check(len(linked) == len(self.advertisers)
               and {item.get("advertiserAccountId") for item in linked} == set(self.advertisers),
               "ADS_HISTORY_SCOPE")
        created = datetime.fromisoformat(report["creationDateTime"].replace("Z", "+00:00"))
        _check(created.tzinfo and created.astimezone(timezone.utc).date() >=
               self.batch.end_date - timedelta(days=1))
        return created, self.parse(iter_rows(report.get("completedReportParts")))

    def parse(self, rows):
        output = defaultdict(list)
        unique = set()
        kinds = {PRODUCTS[kind[:2]]: kind for kind in SOURCES[self.batch.source]}
        for row in rows:
            _check(isinstance(row, dict))
            adv, country = row.get("advertiserAccount.id"), row.get("campaign.country")
            _check(adv in self.advertisers and isinstance(country, str) and re.fullmatch("[A-Z]{2}", country))
            if country == "UK":
                country = _country(country)
                row = {**row, "campaign.country": country}
            # Amazon can link several countries to one advertiser. Route only exact pairs.
            if (adv, country) not in self.scopes:
                continue
            account_id, adapter = self.scopes[adv, country]
            product = str(row.get("adProduct.value", "")).upper().replace(" ", "_")
            if product not in kinds:
                _check(self.batch.source == "campaigns" and product in {"AMAZON_DSP", "SPONSORED_TV", "DSP"})
                continue
            kind = kinds[product]
            day = date.fromisoformat(row["date.value"])
            _check(self.batch.start_date <= day <= self.batch.end_date)
            normalized = adapter.normalize(adapter.profile, kind, row)
            if normalized is None:
                # Only the three positive keyword match types are represented by this table.
                _check(kind.endswith("_keyword_targeting") and row.get("targetingMatchType.value"))
                continue
            grain = (account_id, kind, day, normalized["campaignId"], normalized.get("adGroupId"),
                     normalized.get("advertisedAsin") or normalized.get("promotedAsin"),
                     normalized.get("keywordId"), normalized.get("matchType"))
            _check(grain not in unique)
            unique.add(grain)
            output[account_id, kind].append(normalized)
        return output
