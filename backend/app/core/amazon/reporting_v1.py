"""Amazon unified Reporting API v1. Keep the scheduler's seven independent grains.

https://advertising.amazon.com/API/docs/en-us/guides/reporting/ads-v1/quickstart
"""
from __future__ import annotations

import hashlib
import re
import time
from threading import Lock
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from app.core.exceptions import AmazonAPIError


PRODUCTS = {"sp": "SPONSORED_PRODUCTS", "sd": "SPONSORED_DISPLAY", "sb": "SPONSORED_BRANDS"}
REPORTS = frozenset({
    "sp_campaigns", "sb_campaigns", "sd_campaigns", "sp_advertised_product",
    "sd_advertised_product", "sp_keyword_targeting", "sb_keyword_targeting",
})
FIELDS = {
    "campaigns": ["campaign.name", "campaign.deliveryStatus"],
    "advertised_product": ["adGroup.id", "advertisedProduct.id", "advertisedProductMarketplace.value"],
    "keyword_targeting": ["adGroup.id", "adGroupTarget.id", "targeting.value", "targetingMatchType.value"],
}
FORMAT_OPTIONS = {"enumValueFormat": "CANONICAL_NAME", "fieldHeaderFormat": "CANONICAL_NAME"}


# Amazon shares the create quota across profiles of an LWA application.
# A worker cools down after the first 429. The database journal owns the
# durable retry, so no worker or DB transaction sleeps on this quota.
_COOLDOWN = {}
_LOCK = Lock()


def _check(value, code="INCOMPLETE_ADS_REPORT"):
    if not value:
        raise AmazonAPIError("Invalid or incomplete Amazon Ads v1 report", error_code=code)


def _country(country):
    return "GB" if country == "UK" else country


def _period(start, end):
    return [{"datePeriod": {"startDate": start.isoformat(), "endDate": end.isoformat()}}]


def _predicate(field, value):
    return {"on": {"field": field, "comparisonOperator": "EQUALS", "not": False, "values": [value]}}


class ReportingV1:
    """Resolve a saved regional profile to exactly one authorized advertiser."""

    reports = REPORTS

    def __init__(self, client, account_type):
        self.client = client
        self.country = _country(client.marketplace_country)
        self.account_type = getattr(account_type, "value", account_type)
        _check(self.account_type in ("seller", "vendor"), "ADS_PROFILE_CHANGED")
        self.profile = self.advertiser = self.currency = None

    def _post(self, profile, operation, body):
        response = self.client._request(
            "POST", "/adsApi/v1/" + operation, json_body=body, profile_id=profile,
        )
        try:
            data = response.json()
        except ValueError as exc:
            raise AmazonAPIError("Unreadable Ads v1 response", error_code="REPORT_PARSE_FAILED") from exc
        _check(isinstance(data, dict))
        return data

    def resolve(self, profile):
        from app.core.amazon.advertising_client import ADS_MARKETPLACE_BY_COUNTRY

        _check(profile and str(profile).isdigit(), "ADS_PROFILE_CHANGED")
        if self.profile is not None:
            _check(self.profile == profile, "ADS_PROFILE_CHANGED")
            return self.advertiser

        profiles = [p for p in self.client.list_profiles() if str(p.get("profileId")) == str(profile)]
        _check(len(profiles) == 1, "ADS_PROFILE_CHANGED")
        current = profiles[0]
        info = current.get("accountInfo") or {}
        _check(_country(current.get("countryCode")) == self.country
               and str(info.get("type", "")).lower() == self.account_type
               and info.get("marketplaceStringId", ADS_MARKETPLACE_BY_COUNTRY.get(self.country))
               == ADS_MARKETPLACE_BY_COUNTRY.get(self.country)
               and current.get("currencyCode"), "ADS_PROFILE_CHANGED")
        matches, seen = set(), set()
        body = {"maxResults": 100}
        while True:
            data = self._post(profile, "query/advertiserAccounts", body)
            _check(isinstance(data.get("advertiserAccounts"), list), "ADS_PROFILE_CHANGED")
            for account in data["advertiserAccounts"]:
                for other in account.get("alternateIds") or []:
                    if str(other.get("profileId")) != str(profile):
                        continue
                    _check(_country(other.get("countryCode")) == self.country
                           and account.get("advertiserAccountId")
                           and not account.get("isTestAccount")
                           and (account.get("status") or {}).get("statusCode") == "APPROVED",
                           "ADS_PROFILE_CHANGED")
                    matches.add(account["advertiserAccountId"])
            token = data.get("nextToken")
            if not token:
                break
            _check(isinstance(token, str) and token not in seen, "ADS_PROFILE_CHANGED")
            seen.add(token)
            body = {"maxResults": 100, "nextToken": token}
        _check(len(matches) == 1, "ADS_PROFILE_CHANGED")
        self.profile, self.advertiser, self.currency = profile, matches.pop(), current["currencyCode"]
        return self.advertiser

    def query(self, kind):
        _check(kind in self.reports, "INVALID_REPORT_TYPE")
        product, grain = kind.split("_", 1)
        fields = [
            "date.value", "advertiserAccount.id", "campaign.country", "adProduct.value",
            "campaign.id", "budgetCurrency.value", "metric.impressions", "metric.clicks",
            "metric.totalCost", "metric.sales", "metric.purchases",
            "metric.unitsSoldFromClicks" if product == "sp" else "metric.unitsSold",
            *FIELDS[grain],
        ]
        return {"fields": fields, "filter": {"and": {"filters": [
            _predicate("adProduct.value", PRODUCTS[product]), _predicate("campaign.country", self.country),
        ]}}}

    def _receipt(self, kind, periods, report_id):
        _check(isinstance(report_id, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", report_id))
        dates = periods[0]["datePeriod"]
        scoped = "|".join((str(self.profile), self.advertiser, self.country, self.account_type,
                           kind, dates["startDate"], dates["endDate"], report_id))
        digest = hashlib.sha256(scoped.encode()).hexdigest()[:16]
        receipt = f"v1:{kind}:{digest}:{report_id}"
        _check(len(receipt) <= 128)
        return receipt

    def _report(self, data):
        if data.get("error"):
            errors = data["error"]
            codes = {e.get("code") for item in errors if isinstance(item, dict)
                     for e in (item.get("errors") or [item]) if isinstance(e, dict)}
            code = "REPORT_FAILED"
            if "TOO_MANY_REQUESTS" in codes:
                code = "THROTTLED"
            elif "NOT_FOUND" in codes:
                code = "REPORT_EXPIRED"
            raise AmazonAPIError("Amazon Ads v1 refused the report", error_code=code)
        success = data.get("success")
        _check(isinstance(success, list) and len(success) == 1 and isinstance(success[0], dict)
               and success[0].get("index") == 0 and isinstance(success[0].get("report"), dict))
        return success[0]["report"]

    def submit(self, profile, kind, start, end):
        _check(isinstance(kind, str) and kind in self.reports, "INVALID_REPORT_TYPE")
        _check(0 <= (end - start).days < 120, "INVALID_DATE_RANGE")
        with _LOCK:
            wait = _COOLDOWN.get(self.client.client_id, 0) - time.monotonic()
        if wait > 0:
            exc = AmazonAPIError("Amazon Ads report creation is cooling down", error_code="THROTTLED")
            exc.retry_after = wait
            raise exc
        advertiser = self.resolve(profile)
        periods = _period(start, end)
        try:
            result = self._post(profile, "create/reports", {
                "accessRequestedAccounts": [{"advertiserAccountId": advertiser}],
                "reports": [{"format": "GZIP_JSON", "formatOptions": FORMAT_OPTIONS,
                             "periods": periods, "query": self.query(kind)}],
            })
            report = self._report(result)
        except AmazonAPIError as exc:
            if exc.error_code == "THROTTLED":
                delay = max(120, getattr(exc, "retry_after", None) or 0)
                with _LOCK:
                    _COOLDOWN[self.client.client_id] = time.monotonic() + delay
            raise
        return self._receipt(kind, periods, report.get("reportId"))

    def retrieve(self, profile, receipt):
        items = receipt.split(":")
        _check(len(items) == 4 and items[0] == "v1" and items[1] in self.reports
               and re.fullmatch(r"[0-9a-f]{16}", items[2]) and re.fullmatch(r"[a-zA-Z0-9_.-]+", items[3]))
        _, kind, _, report_id = items
        self.resolve(profile)
        report = self._report(self._post(profile, "retrieve/reports", {"reportIds": [report_id]}))
        _check(report.get("reportId") == report_id and report.get("format") == "GZIP_JSON")
        periods = report.get("periods")
        try:
            start = date.fromisoformat(periods[0]["datePeriod"]["startDate"])
            end = date.fromisoformat(periods[0]["datePeriod"]["endDate"])
            created = datetime.fromisoformat(report["creationDateTime"].replace("Z", "+00:00"))
        except (IndexError, AttributeError, ValueError, TypeError, KeyError) as exc:
            raise AmazonAPIError("Invalid Advertising report metadata", error_code="INCOMPLETE_ADS_REPORT") from exc
        _check(created.tzinfo and periods == _period(start, end)
               and receipt == self._receipt(kind, periods, report_id))
        expected, actual = self.query(kind), report.get("query")
        _check(isinstance(actual, dict) and isinstance(actual.get("fields"), list)
               and all(isinstance(f, str) for f in actual["fields"])
               and sorted(actual["fields"]) == sorted(expected["fields"])
               and actual.get("filter") == expected["filter"])
        _check(not report.get("warnings") and not report.get("currencyOfView")
               and report.get("formatOptions") == FORMAT_OPTIONS)
        self.client.report_creation_times[receipt] = created
        return report

    def _validate_scope(self, profile, kind, row):
        advertiser = self.resolve(profile)
        product = kind.split("_", 1)[0]
        _check(isinstance(row, dict) and row.get("advertiserAccount.id") == advertiser
               and row.get("campaign.country") == self.country
               and str(row.get("adProduct.value")).upper().replace(" ", "_") == PRODUCTS[product]
               and row.get("budgetCurrency.value") == self.currency)
        _check(row.get("campaign.id") and isinstance(row.get("date.value"), str))
        try:
            _check(date.fromisoformat(row["date.value"]).isoformat() == row["date.value"])
        except ValueError as exc:
            raise AmazonAPIError("Invalid Ads report date", error_code="INCOMPLETE_ADS_REPORT") from exc

    def normalize(self, profile, kind, row):
        """Return one scheduler row. Only the one native SP window is populated."""
        self._validate_scope(profile, kind, row)
        product, grain = kind.split("_", 1)
        result = {"_reporting_v1": True, "date": row["date.value"], "campaignId": str(row["campaign.id"])}
        if grain == "campaigns":
            result.update(campaignName=row.get("campaign.name"), campaignStatus=row.get("campaign.deliveryStatus"))
        else:
            _check(row.get("adGroup.id"))
            result["adGroupId"] = str(row["adGroup.id"])
            if grain == "advertised_product":
                marketplace = row.get("advertisedProductMarketplace.value")
                markets = {self.country, "AMAZON_" + self.country}
                # Observed on Amazon's EU endpoint for French advertised ASINs.
                if self.country == "FR":
                    markets.add("UAMAZON_FR")
                _check(row.get("advertisedProduct.id") and marketplace in markets)
                result["promotedAsin" if product == "sd" else "advertisedAsin"] = row["advertisedProduct.id"]
            else:
                match = row.get("targetingMatchType.value")
                if match not in {"BROAD", "EXACT", "PHRASE"}:
                    return None
                _check(row.get("adGroupTarget.id") and row.get("targeting.value"))
                result.update(keywordId=str(row["adGroupTarget.id"]), matchType=match)
                result["keywordText" if product == "sb" else "keyword"] = row["targeting.value"]
        window = ("7d" if self.account_type == "seller" else "14d") if product == "sp" else ""
        units = "unitsSoldClicks" + window if window else "unitsSold"
        names = {
            "impressions": "impressions", "clicks": "clicks", "cost": "totalCost",
            "sales" + window: "sales", "purchases" + window: "purchases",
            units: "unitsSoldFromClicks" if window else "unitsSold",
        }
        for key, field in names.items():
            value = row.get("metric." + field)
            try:
                n = Decimal(str(value))
                _check(n.is_finite())
                if field not in {"totalCost", "sales"}:
                    _check(n == n.to_integral_value())
                    value = int(n)
            except (InvalidOperation, ValueError) as exc:
                raise AmazonAPIError("Missing v1 metric", error_code="INCOMPLETE_ADS_REPORT") from exc
            result[key] = value
        return result

    def download_if_ready(self, profile, receipt):
        report = self.retrieve(profile, receipt)
        if report.get("status") in {"PENDING", "PROCESSING"}:
            return None
        _check(report.get("status") == "COMPLETED" and not report.get("failureCode"), "REPORT_FAILED")
        parts = report.get("completedReportParts")
        _check(isinstance(parts, list) and parts)
        kind = receipt.split(":")[1]
        dates = report["periods"][0]["datePeriod"]
        rows, seen = [], set()
        for part in parts:
            _check(isinstance(part, dict) and isinstance(part.get("url"), str))
            location = part["url"]
            try:
                url = urlsplit(location)
                valid_host = (url.scheme == "https" and url.hostname and url.hostname.endswith(".amazonaws.com")
                              and not url.username and not url.password and url.port in (None, 443))
            except ValueError as exc:
                raise AmazonAPIError("Invalid report URL", error_code="INCOMPLETE_ADS_REPORT") from exc
            _check(valid_host
                   and (url.hostname, url.path) not in seen)
            seen.add((url.hostname, url.path))
            payload = self.client._download_report_location(location)
            _check(isinstance(payload, list))
            for row in payload:
                normalized = self.normalize(profile, kind, row)
                if normalized is not None:
                    _check(isinstance(normalized["date"], str)
                           and dates["startDate"] <= normalized["date"] <= dates["endDate"])
                    rows.append(normalized)
        return rows
