# Sponsored Products execution API

**Disabled by default, including the Friday review.** The review UI calls only the local simulation API. It has no production approval control. The separate backend path returns 404 before processing requests whenever execution is disabled. Neither the review scheduler nor its approvals can select an execution record.

The execution ledger reuses the Ads review and event tables in its own account and campaign namespace. The existing Ads review migration suffices. No new migration, frontend change, Amazon connection, streaming subscription, grant or signing key is installed by this patch.

## Preconditions for a separate production rollout

- Leave `ADS_EXECUTION_ENABLED` false and `ADS_EXECUTION_GRANTS` at `[]` during review. A future rollout requires explicit enablement, production mode, debug off, review off, and no fixture directory or Ads endpoint override. The in-process scheduler must also be running for timed changes.
- Require an active organization administrator, active connected account, matching Sponsored Products campaign and explicit account profile. The existing Ads client uses the encrypted account refresh token and organization or application credentials. It renews read access through Login with Amazon. A write is never replayed on an authentication error.
- Independently verify the [Amazon authorization grant](https://advertising.amazon.com/API/docs/en-us/guides/get-started/create-authorization-grant) and campaign edit permission. The [profile lookup](https://d3a0d0y2hgofx6.cloudfront.net/openapi/en-us/profiles/3-0/openapi.yaml) verifies identity, marketplace, currency, account type and time zone. A profile response alone cannot establish edit permission. The deployment grant records the operator's separately verified authority. Revoke it immediately if access or provenance becomes uncertain.
- Deploy the [standalone evidence collector](ads-collector.md) outside the application to authenticate reports, verify inventory and product mapping, and reconcile spend. Keep its private signing key separate from the application and operators. The signature authenticates the collector. Amazon does not sign this custom document. The collector accepts no uploads, review exports or examples.
- Arrange ongoing monitoring and manual reconciliation before any live use. Feed expiry, role revocation, provider failure, manual edits, disabling execution or stopping the scheduler can prevent a scheduled restoration. A stopped service cannot restore a bid or pause a campaign.

### Deployment-managed grant

`ADS_EXECUTION_GRANTS` is a JSON array conforming to `Grant` in `backend/app/services/ads_automation/live_authority.py`. Allow exactly one current writer per remote profile and campaign. No application API grants this permission.

| Fields | Required value |
| --- | --- |
| `organization_id`, `account_id`, `user_id` | Internal UUIDs of the organization, connected account and authorized administrator |
| `campaign_id`, `profile_id`, `marketplace_id`, `timezone`, `client_id` | Exact campaign, profile, marketplace, IANA zone and Ads client identifiers |
| `authorization` | Fingerprint from backend `scope_for(account, False)` under controlled provisioning. This binds the encrypted credential and profile without disclosing the token |
| `oauth_scope`, `permission` | Verified `advertising::campaign_management` and `advertiser_campaign_edit` |
| `actions` | Allow only required actions among `bid`, `daypart_bid`, `pause`, `resume`. Timed state changes require both directions |
| `max_bid`, `max_daily_spend` | Per-campaign EUR ceilings with at most two decimals |
| `expires`, `collector_public_key` | Offset-aware expiration and base64 encoding of a raw 32-byte Ed25519 public key |

Changes to a grant invalidate its previews. Active approvals, reversible changes and uncertain outcomes stay bound to the original grant. Reconcile open jobs before rotation. Keep the same grant and credential valid through the full rollback period.

## Operator and collector protocol

All requests require the authorized administrator's application bearer token. Use the base path `/api/v1/ads-execution/{account_id}/{campaign_id}`. The [review data format](ads-automation-import.md) describes the nested report schema. The execution API requires additional evidence and does not read the review records.

1. **Collect** a fresh, complete snapshot. The application requires today's reconciled `spTargeting` and `spAdvertisedProduct` reports for 14 consecutive mature click days. Attribution is seven days for sellers and fourteen for vendors. Include explicit bids and an unambiguous product per group. Timed changes require 168 complete, consecutive, closed Ads hours from [Amazon Marketing Stream](https://advertising.amazon.com/library/guides/amazon-marketing-stream). Retail orders cannot substitute for hourly Ads data.
2. **Submit** `POST /evidence` with `Content-Type: application/json` and `X-Ads-Signature` containing a base64 Ed25519 signature over the exact UTF-8 body, up to 5 MiB. The signed envelope contains `source` equal to `amazon-ads-production-v1`, the grant's `organization_id`, `authorization`, `client_id`, two booleans `inventory_complete` and `spend_complete` set to true, a `sku_asins` object mapping each seller SKU to its verified ASIN, and `export` containing `bundle` and optional `stream`. For vendors supply an empty mapping and verify the ASIN on the product ad. Advance `bundle.state_at` on each new observation. Keep refreshing the feed through both dispatch and restoration.
3. **Preview** using `GET` on the base path for the current `revision`, then `POST /preview` with that revision, `policy`, and the request type. Policy fields are `metric` (`roas` as a ratio or `acos` as a percentage), `goal`, `max_bid`, and `max_daily_spend`. Use `kind=bid` with a stable `keyword_id`, or `kind=rule` with a `rule` object. Rules take `weekdays` (Monday 0), integer `start_hour` and `end_hour` (0–23), and `action` of `pause`, `resume` or `bid`. Only timed bids take a `keyword_id` and nonzero integer `percent` from −15 to 15. Preview reads Amazon, computes the proposal server-side and records its reason. It never sends a campaign change.
4. **Inspect** the returned account, campaign, target, time zone, exact slot, limits, rationale and before/after values. Only after explicit operator approval, `POST /confirm` takes the returned `operation.id` as `operation`, its `digest` and the literal `acknowledgement` of `APPLICA SU AMAZON`. The preview lasts five minutes at most. A newer feed before confirmation requires a fresh preview. Confirming a window approves just the displayed occurrence and its conditional restoration.
5. **Observe** the returned `operation.status`, `warning` and `history`, including on a successful HTTP response. Use `GET` to recheck status after any interruption. To cancel a pending operation or request a checked rollback, `POST /undo` takes the same operation and digest plus `acknowledgement` of `ANNULLA SU AMAZON`. A confirmed direct bid is reversible for 24 hours. An automatic restoration can run through one hour after the slot ends. An explicit rollback remains eligible for 24 hours after the slot ends, subject to all authorization and state checks.

## Scope, safety and failures

The [Sponsored Products contract](https://d1y2lf8k3vrkfu.cloudfront.net/openapi/en-us/dest/SponsoredProducts_prod_3p.json) is used for current campaign, group, ad, keyword, target, rule and budget reads. Only single-item keyword bid and campaign state updates are implemented. The supported subset is EUR in IT, FR, DE, ES, NL and BE with manual, fixed bids, one enabled product ad per enabled group, explicit keyword bids and no product targets, conflicting optimization or budget rules, or placement boosts. Unsupported, missing or ambiguous provider responses stop processing.

Bid decisions require at least 30 clicks and €5 spend. Ordinary bid moves are bounded at 10%, timed moves at 15%. One dispatch attempt per campaign per rolling 24 hours is allowed, plus checked reversal. A scheduled rule selects one local occurrence ending within seven days, with at least five minutes left to start. It never rolls into the next week. The minute scheduler rechecks the original administrator, grant, signed data, approved transition and remote version.

Both signed local-day spend and Amazon budget usage must be at most five minutes old. The larger of signed spend and estimated usage is checked against the daily budget with click headroom. The operator ceiling must cover twice the current average daily budget under [Amazon's daily budget policy](https://advertising.amazon.com/resources/whats-new/sponsored-ads-daily-budgeting-policy-and-options). The application never changes the budget. Delayed observations and concurrent clicks prevent a guaranteed spend cutoff.

The database commits a claim before each possible write. A matching single-item HTTP 207 result and a second read verifying the requested change and advanced entity timestamp are required for success. There is no documented atomic conditional update for these writes. A concurrent external edit between the read and PUT remains possible. Avoid other writers.

| Status | Operator response |
| --- | --- |
| `preview`, `armed` | Await explicit confirmation or the approved window. Cancel before dispatch if needed |
| `applied`, `restored` | Amazon readback verified. Monitor any pending restoration and its warning |
| `rejected`, `expired`, `cancelled` | No application write was sent. Resolve the cause and review a new proposal if appropriate |
| `sending`, `reverting`, `uncertain` | An outcome may be unknown. If unresolved, freeze further activity and reconcile the operator journal, entity history, bid, campaign state and budget directly with Amazon. Do not retry the PUT or clear the claim. There is no automatic replay or override endpoint |

## Offline verification

Run the following from `backend` with `ADS_AUTOMATION_TEST_DATABASE_URL` pointing to an isolated, migrated PostgreSQL instance on localhost. The HTTP transport is mocked. The tests use synthetic keys, accounts and reports. The database integration tests skip without that variable.

```sh
python -m pytest -q tests/test_ads_automation_authority.py tests/test_ads_automation_live_window.py tests/test_ads_automation_provider.py tests/test_ads_automation_execution.py tests/test_ads_automation_wiring.py
```
