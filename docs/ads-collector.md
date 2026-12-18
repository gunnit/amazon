# Standalone Sponsored Products evidence collector

`backend/ads_collector` is a separate, one-shot Python worker. It is off by default. The API, review UI, Friday demo and application scheduler do not import or launch it. No accounts, sessions, key material, subscriptions or access policies are installed.

The collector authenticates to Inthezon and verifies the connected scope before querying Amazon. It can submit analytics report requests, make scoped reads and submit a signed observation to `/evidence`. It has no command to sign supplied data, approve an operation or update a campaign. The execution API still requires the separate [operator approval procedure](ads-execution.md).

## Deployment inputs

Use a separate, hardened worker with Python 3.11 and the dependencies in `backend/requirements.txt`. Run from `backend` with no application `.env` file. Mount the worker configuration and **only on this worker** the collector Ed25519 private key as separate, private files. The key must be PEM PKCS#8, protected by the secret store and filesystem. Keep only the base64 raw public key in the application grant. Provisioning, credential authorization and deployment are separate administrative actions.

1. Provision the exact campaign grant described in [the execution guide](ads-execution.md). Use one worker and private state directory per grant. Keep the application database, encryption key and JWT signing secret off this worker.
2. Provide an independent, authorized Amazon Ads refresh token and corresponding client secret for the same client, Ads profile, advertiser and marketplace. The worker obtains and renews access through Login with Amazon. The [profile](https://d3a0d0y2hgofx6.cloudfront.net/openapi/en-us/profiles/3-0/openapi.yaml) must match `accountInfo.id`, type, marketplace, country, EUR and the exact time zone. Supported countries are IT, FR, DE, ES, NL and BE.
3. For sellers, provide a matching SP-API seller authorization with access to [Listings Items](https://developer-docs.amazon.com/sp-api/reference/searchlistingsitems). Each enabled SKU must resolve to one ASIN in that marketplace. Lookups are case-sensitive, in batches of 20, up to 500 distinct SKUs. Commas in SKUs are rejected. Vendors omit the `seller` block and use the ASIN on the product ad.
4. Initialize `state_dir/session.json` with a dedicated application session obtained through the existing authorized login for the granted administrator. Its JSON fields are `access_token`, `refresh_token` and `token_type` equal to `bearer`. This is a privileged session. Restrict its egress at the trusted API gateway to `GET /api/v1/auth/me`, `POST /api/v1/auth/refresh`, the exact campaign status GET and its `POST /evidence`. Do not grant the worker network access to preview, confirmation or undo paths. The worker renews an expired session on a rejected identity read and atomically replaces the session file. A lost refresh response, revocation or expired refresh token requires a fresh authorized session.
5. On Linux, use owner-only files and an owner-only writable state directory, such as modes 0400 and 0700 respectively, with `session.json` writable through directory replacement. The collector checks permissions, absolute paths and symlinks. Use equivalent private ACLs on Windows. Do not copy secrets into the source tree, service logs or command line.

The protected JSON configuration uses the following shape. Replace the empty grant with the exact single deployment grant object, and supply authorized values through the worker's secret store. Placeholders cannot run. With a bid-only grant omit `hourly`. Any daypart permission requires the hourly configuration below.

```json
{
  "grant": {},
  "api_origin": "https://api.example.invalid",
  "country": "IT",
  "account_type": "seller",
  "advertiser_id": "<accountInfo.id>",
  "ads_client_secret": "<Ads client secret>",
  "ads_refresh_token": "<Ads refresh token>",
  "seller": {
    "seller_id": "<same accountInfo.id>",
    "marketplace_id": "APJ6JRA9NG5V4",
    "lwa_app_id": "<SP-API LWA app id>",
    "lwa_client_secret": "<SP-API LWA secret>",
    "refresh_token": "<seller refresh token>"
  },
  "signing_key_file": "/run/secrets/collector.pem",
  "state_dir": "/var/lib/inthezon-collector/campaign"
}
```

For a future approved rollout, configure `APP_ENV` as `production` on this independent worker. Set `INTHEZON_ADS_COLLECTOR_CONFIG` to the absolute configuration path. Only the exact value `true` for `INTHEZON_ADS_COLLECTOR_ENABLED` opts in. Leave all execution, review, frontend review, debug, fixture and alternate Ads endpoint settings unset on this worker. The remote API must independently pass its execution gates. During the Friday review leave the collector disabled.

Use `python -m ads_collector` as a single scheduled command every minute. A file lock excludes overlapping runs. Exit code 0 indicates disabled or accepted as printed, 75 means the Ads reports are pending, and 1 means collection stopped. Monitor these outcomes, the campaign's `evidence_at` and any restore warnings. The worker never retries a submission after an ambiguous response. On the next run it first reads the accepted timestamp and signs only a newer observation. A new accepted receipt invalidates an unconfirmed preview. The operator should refresh the preview before confirming if the receipt changed.

## What qualifies for signing

The collector uses [Amazon Ads Reporting v1](https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/AmazonAdsAPIALLReportsContract_prod_3p.json) for three daily Sponsored Products queries.

1. It resolves the verified profile and country to exactly one approved, non-test advertiser through `POST /adsApi/v1/query/advertiserAccounts`. It passes that advertiser ID in `accessRequestedAccounts` to `POST /adsApi/v1/create/reports`.
2. It caches only scoped receipts of the form `v1:<kind>:<digest>:<reportId>`. On a later run it calls `POST /adsApi/v1/retrieve/reports` for current status and signed URLs. It checks the original report ID, scope, dates, fields, filters, format, timestamps and completion status. A permission or date restriction blocks signing.
3. The standalone collector requires **exactly one** `GZIP_JSON` part per report. It accepts only presigned HTTPS URLs on `flexible-api-storage-eu-west-1-prod.s3.eu-west-1.amazonaws.com`. It checks the AWS signing parameters, S3 expiry and Amazon’s `urlExpirationDateTime`. Downloads use a separate TLS connection without redirects, Ads headers or cookies. The compressed byte count must match `sizeInBytes`. Limits are 32 MiB compressed, 64 MiB decompressed and 5 MiB per signed submission.

### Historical evidence

The collector selects the granted campaign from the profile-wide targeting and advertised product reports. It reconciles the ad group, keyword, advertised ASIN, marketplace and EUR metrics for every date in the [14-day history](ads-automation-import.md#collecting-evidence). It uses the native sales window for the account, T+7 for Sellers and T+14 for Vendors. Both reports must have been created on the current local date within the last 24 hours.

Signed evidence keeps the labels `spTargeting` and `spAdvertisedProduct`, Amazon’s original `reportId` values and the provider creation times. The private receipt prefix, signed URLs and internal `_reporting_v1` field stay out of the submission.

### Current spend and campaign state

- The [Sponsored Products adapter](https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/SponsoredProducts_prod_3p.json) verifies the current fixed-bid campaign, enabled groups, ads, explicit keyword bids, rule exclusions and available budget. The worker requests the Reporting v1 campaign query (`sp_campaigns`) for the local day, created during the current hour, and requires one explicit cost row. It independently verifies [budget usage](https://advertising.amazon.com/API/docs/en-us/guides/budgets/usage/overview) at most five minutes old, with the same available budget. It uses the higher of the reported cost and budget times the usage percentage, rounded upward to six decimals. The observation time is the earlier of inventory acquisition start and Amazon's usage timestamp.
- `spend_complete` asserts coverage of both scoped observations. Amazon costs remain [provisional](https://advertising.amazon.com/help/GG44RFW942U9F6F5). A paused or quiet campaign with no report row, a stale duplicate receipt, a reporting boundary, missing spend or a delayed update can block an action or a restore, including around midnight. Never assume a missing row means zero spend. Arrange manual monitoring before approving timed changes.

## Optional hourly source

Hourly data comes from Amazon Marketing Stream independently of Reporting v1. The supported input is an existing pair of [EU Marketing Stream v1 subscriptions](https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/AmazonMarketingStream_prod_3p.json) for `sp-traffic` and `sp-conversion` delivered through [Amazon Data Firehose](https://advertising.amazon.com/API/docs/en-us/guides/amazon-marketing-stream/onboarding/firehose/manual-steps) to a dedicated S3 bucket. There is no subscription creation path. The collector verifies an active subscription on the authorized profile for each destination. It rejects ambiguous results and paginated subscription lists.

The `hourly` object requires `profile_id`, `advertiser_id`, `bucket`, AWS account `owner` as a 12-digit string, `traffic_stream` and `conversion_stream` names, plus separate S3 delivery roles `traffic_role_arn` and `conversion_role_arn`. Before using the source verify all of the following.

- Use eu-west-1, two isolated DirectPut streams and unchanged uncompressed Extended S3 destinations for at least 170 hours. Use UTC arrival prefixes `sp-traffic/YYYY/MM/DD/HH/` and `sp-conversion/YYYY/MM/DD/HH/`. Preserve [SNS notification metadata](https://docs.aws.amazon.com/sns/latest/dg/firehose-archived-message-format-S3.html) with raw delivery disabled. Only optional delimiter insertion is supported.
- Restrict each Firehose producer to its trusted Amazon SNS subscription role and each S3 writer role to the corresponding Firehose stream for the entire period. Enable S3 versioning and all four public access blocks. The collector checks for explicit bucket policy denials for principal `*` of delete, delete-version, replication and replicated deletes on all objects, plus a separate `s3:PutObject` denial per dataset prefix with `ArnNotEquals` on `aws:PrincipalArn` excepting its exact writer role. Preserve the observed data without lifecycle expiration. The checked policy structure is in `ads_collector/hourly.py` and exercised by `tests/test_ads_collector_hourly.py`.
- Use the worker's AWS workload identity for read-only stream description, bucket versioning, public access block and policy inspection, version listing and version-specific object reads. The worker reads up to ten UTC arrival dates with a combined limit of 4,096 objects, 16 MiB per object and 96 MiB overall. It verifies an unchanged version inventory before and after the read.
- Both publishers must provide explicit, post-close records for every campaign-hour in a consecutive 168-hour interval, ending no more than two hours behind the latest closed hour. Traffic and conversion deltas are deduplicated and aggregated, including corrections. Sparse conversions can make a campaign ineligible. S3 cannot independently prove historical IAM isolation, upstream delivery without losses, or final conversion attribution. Validate delivery monitoring separately and disable use when that trust no longer holds.

The hourly adapter stops at 00:00 UTC on 30 June 2027. Plan and validate the [Marketing Stream dataset migration](https://advertising.amazon.com/API/docs/en-us/guides/amazon-marketing-stream/v2/dataset-migration-guide) before that date. Stream v2 and other delivery formats are unsupported here. This cutoff applies only to hourly collection.

## Offline verification

From `backend`, point `ADS_AUTOMATION_TEST_DATABASE_URL` at a migrated, disposable PostgreSQL instance on localhost. Run `python -m pytest -q tests/test_ads_collector_worker.py tests/test_ads_collector_reports.py tests/test_ads_collector_mapping.py tests/test_ads_collector_hourly.py`. Tests use synthetic provider transports and ephemeral signing keys. The integration cases skip without the local database variable.
