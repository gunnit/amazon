# Sponsored Products review data

The review uses a local projection. Approving or undoing a review proposal has no effect on Amazon. The review has no automatic ingestion, streaming subscription or campaign write path. The separate [execution API](ads-execution.md) cannot promote review imports, approvals or examples.

## Collecting evidence

Use an authorized backend collector with an account-specific `AdvertisingAPIClient` and a verified Ads profile, marketplace, currency and time zone. The collector must establish provenance. Matching JSON fields alone cannot prove ownership, completeness or freshness. Keep credentials and signed report URLs out of exports.

The optional helper below **requests real analytics reports** when invoked with a connected client. It makes no campaign changes. For an offline example see `backend/tests/test_ads_automation_reports.py`, which mocks the HTTP boundary.

```python
from datetime import datetime, timezone
from app.services.ads_automation.reports import request_reports

receipts = request_reports(
    client, profile_id=profile_id, account_type="seller",
    timezone="Europe/Rome", now=datetime.now(timezone.utc),
)
```

The helper uses [Amazon Ads Reporting v1](https://advertising.amazon.com/API/docs/en-us/guides/reporting/ads-v1/overview). It resolves one approved advertiser for the saved profile and country. The keys in `receipts` are also the `report_type` labels used in the export.

| Export label | Client query key | Daily evidence by ad group |
| --- | --- | --- |
| `spTargeting` | `sp_keyword_targeting` | Keyword ID, text and match type |
| `spAdvertisedProduct` | `sp_advertised_product` | Advertised ASIN and marketplace |

Keep each `v1:<kind>:<digest>:<reportId>` receipt private and scoped to this client and profile. If you reopen the client, call `client.configure_reporting(account_type)` with the original account type. Poll with `client.download_report_if_ready(profile_id, receipt)`. A result of `None` means the report is pending. Once the download succeeds, use `client.report_creation_times[receipt]` for `created_at` and Amazon’s original `reportId` for `report_id`. Omit the receipt prefix and the internal `_reporting_v1` field from the export. Reject missing timestamps, incomplete downloads and duplicate report IDs. Use the [standalone collector](ads-collector.md) for signed submissions.

Supply all 14 fully attributed local dates, including both endpoints. For local date D, use D−21 through D−8 for Sellers (T+7) and D−28 through D−15 for Vendors (T+14). The client maps `metric.sales` to `sales7d` for Sellers and `sales14d` for Vendors. Leave the other window absent. Both reports must have been created today within the past 24 hours.

Separately read the current campaign state, local day's cumulative campaign spend, group inventory, enabled keywords and actual bids from authoritative sources. Use the oldest observation time as `state_at`. It must follow or equal both report creation times, fall on today's local date and be at most 15 minutes old. Only EUR campaigns in `ENABLED` or `PAUSED` state qualify.

## Normalized JSON

This synthetic seller example is abbreviated to **one day**. Provide one product row per selected group and one targeting row per selected keyword for each of the 14 days. The example dates illustrate validation on 16 December 2026 at 11:00 UTC.

```json
{
  "bundle": {
    "account_id": "00000000-0000-4000-8000-000000000001",
    "profile_id": "111", "marketplace_id": "APJ6JRA9NG5V4",
    "campaign_id": "123", "account_type": "seller",
    "timezone": "Europe/Rome", "currency": "EUR",
    "campaign_state": "ENABLED", "daily_spend": "25.07",
    "state_at": "2026-12-16T10:58:00Z",
    "groups": [{
      "ad_group_id": "321", "state": "ENABLED",
      "advertised_asins": ["B00000TEST"],
      "keywords": [{
        "keyword_id": "777", "state": "ENABLED",
        "keyword": "zaino", "match_type": "EXACT", "bid": "0.80"
      }]
    }],
    "targeting": {
      "account_id": "00000000-0000-4000-8000-000000000001", "profile_id": "111",
      "report_id": "example-t", "report_type": "spTargeting",
      "created_at": "2026-12-16T10:24:00Z",
      "start_date": "2026-11-25", "end_date": "2026-12-08",
      "rows": [{
        "date": "2026-12-08", "campaignId": "123", "adGroupId": "321",
        "keywordId": "777", "keyword": "zaino", "matchType": "EXACT",
        "clicks": 5, "cost": "1.00", "sales7d": "6.00"
      }]
    },
    "products": {
      "account_id": "00000000-0000-4000-8000-000000000001", "profile_id": "111",
      "report_id": "example-p", "report_type": "spAdvertisedProduct",
      "created_at": "2026-12-16T10:25:00Z",
      "start_date": "2026-11-25", "end_date": "2026-12-08",
      "rows": [{
        "date": "2026-12-08", "campaignId": "123", "adGroupId": "321",
        "advertisedAsin": "B00000TEST", "clicks": 5, "cost": "1.00", "sales7d": "6.00"
      }]
    }
  }
}
```

Use positive decimal strings for Ads IDs to preserve precision. Each enabled group needs exactly one verified advertised ASIN across current inventory and the entire history. Use at most 500 distinct enabled keywords with `EXACT`, `PHRASE` or `BROAD` matching. The selected keywords' daily clicks, spend and attributed sales must each reconcile within the corresponding product total. Never fill gaps with zeros or derive targeting data from retail orders or campaign totals.

## Optional hourly data

Amazon Marketing Stream supplies hourly data independently of the daily reports. For dayparting, add a top-level `stream` object with `source` set to `amazon-marketing-stream` and the same `account_id`, `profile_id`, `marketplace_id`, `campaign_id`, `currency` and `timezone` as `bundle`. Deduplicate and aggregate Ads events upstream into `rows` of 168 consecutive closed UTC hours. The last hour must end no more than two hours before the current UTC hour. Mark completeness only after confirming coverage. A single normalized row looks like this.

```json
{"start":"2026-12-16T10:00:00Z","source":"ads","complete":true,"clicks":5,"spend":"1.00","sales":"6.00"}
```

Omit `stream` if reliable hourly data is unavailable. The daily bid review can still run.

## Offline validation

From `backend/`, run the following in the application environment. It checks structure, attribution, matching and freshness without network or database operations. Account authorization and source authentication are separate requirements.

```python
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from app.services.ads_automation.intake import Export, validate_export

data = Export.model_validate(json.loads(Path("export.json").read_bytes(), parse_float=Decimal))
evidence = validate_export(data, datetime.now(timezone.utc))
```

## Importing into a review

The backend flag `ADS_AUTOMATION_REVIEW` defaults to false. In an enabled review environment, an authenticated organization administrator can use the following paths under `/api/v1/ads-automation/{account_id}/{campaign_id}` for a connected, non-demo Sponsored Products campaign.

1. Use `GET` on the campaign path for the current `revision` and `GET /schema` for the precise JSON schema.
2. Verify the campaign, account UUID, marketplace, account type and linked Ads profile. While a rule is active, refresh only with unchanged inventory, bids, state and time zone in the same scope. Otherwise disable the rule and request approval again after importing.
3. Send the JSON object as the body of `POST /evidence?revision={revision}` with `Content-Type: application/json`. The limit is 5 MiB. A newer observation replaces the review evidence and records an import event. It clears prior trial bids unless a matching rule is still active.

Imported observations do not refresh themselves. Once stale, they cannot support new proposals or scheduled transitions. The isolated examples use rolling synthetic observations.
