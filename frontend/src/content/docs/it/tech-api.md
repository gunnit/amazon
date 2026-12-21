# Interfacce API
> Generated from the source by `backend/scripts/gen_tech_docs.py`. Re-run it after changing the code; do not edit this page by hand.

218 endpoints across 21 routers, all under `/api/v1`.

## accounts

Prefix `/accounts`.

| Method | Path |
| --- | --- |
| GET | `/accounts` |
| POST | `/accounts` |
| POST | `/accounts/oauth/start` |
| GET | `/accounts/oauth/callback` |
| GET | `/accounts/{account_id}/vendor-reconnect` |
| POST | `/accounts/{account_id}/vendor-reconnect/{candidate_id}/activate` |
| GET | `/accounts/summary` |
| POST | `/accounts/advertising/profiles` |
| GET | `/accounts/{account_id}` |
| PUT | `/accounts/{account_id}` |
| DELETE | `/accounts/{account_id}` |
| POST | `/accounts/{account_id}/test-connection` |
| POST | `/accounts/{account_id}/sync` |
| POST | `/accounts/sync-all` |
| POST | `/accounts/{account_id}/backfill` |
| POST | `/accounts/backfill-all` |
| GET | `/accounts/{account_id}/status` |

## ads_automation

Prefix `/ads-automation`.

| Method | Path |
| --- | --- |
| GET | `/ads-automation/{account_id}` |
| GET | `/ads-automation/{account_id}/{campaign_id}` |
| GET | `/ads-automation/{account_id}/{campaign_id}/schema` |
| POST | `/ads-automation/{account_id}/{campaign_id}/evidence` |
| POST | `/ads-automation/{account_id}/{campaign_id}/policy` |
| POST | `/ads-automation/{account_id}/{campaign_id}/preview` |
| POST | `/ads-automation/{account_id}/{campaign_id}/approve` |
| POST | `/ads-automation/{account_id}/{campaign_id}/undo` |

## ads_execution

Prefix `/ads-execution`.

| Method | Path |
| --- | --- |
| GET | `/ads-execution` |
| POST | `/ads-execution/evidence` |
| POST | `/ads-execution/preview` |
| POST | `/ads-execution/confirm` |
| POST | `/ads-execution/undo` |

## alerts

Prefix `/alerts`.

| Method | Path |
| --- | --- |
| GET | `/alerts/rules` |
| POST | `/alerts/rules` |
| GET | `/alerts/rules/{rule_id}` |
| PUT | `/alerts/rules/{rule_id}` |
| DELETE | `/alerts/rules/{rule_id}` |
| GET | `/alerts/summary` |
| GET | `/alerts` |
| GET | `/alerts/history` |
| GET | `/alerts/unread-count` |
| PATCH | `/alerts` |
| POST | `/alerts/mark-all-read` |
| PATCH | `/alerts/{alert_id}` |
| PATCH | `/alerts/{alert_id}/read` |

## analytics

Prefix `/analytics`.

| Method | Path |
| --- | --- |
| GET | `/analytics/dashboard` |
| GET | `/analytics/ads-vs-organic` |
| GET | `/analytics/trends` |
| GET | `/analytics/returns` |
| GET | `/analytics/comparison` |
| GET | `/analytics/search-terms` |
| GET | `/analytics/top-performers` |
| POST | `/analytics/vendor-listing-identifiers` |
| GET | `/analytics/vendor-po-identifiers` |
| GET | `/analytics/per-product-performance` |
| GET | `/analytics/product-trends` |
| GET | `/analytics/product-trends/insights` |
| GET | `/analytics/orders-by-hour` |
| GET | `/analytics/advertising` |
| GET | `/analytics/advertising/campaigns/{campaign_id}` |
| POST | `/analytics/advertising/campaigns/{campaign_id}/search-terms` |
| POST | `/analytics/advertising/campaigns/{campaign_id}/history` |
| GET | `/analytics/admin/data-health` |
| GET | `/analytics/today` |
| GET | `/analytics/profitability` |

## auth

Prefix `/auth`.

| Method | Path |
| --- | --- |
| POST | `/auth/login` |
| POST | `/auth/refresh` |
| POST | `/auth/logout` |
| POST | `/auth/forgot-password` |
| POST | `/auth/reset-password` |
| GET | `/auth/me` |
| PUT | `/auth/me` |
| PUT | `/auth/me/password` |
| GET | `/auth/me/notifications` |
| PUT | `/auth/me/notifications` |
| GET | `/auth/me/email-status` |
| DELETE | `/auth/me` |
| GET | `/auth/organization` |
| PUT | `/auth/organization` |
| GET | `/auth/organization/members` |
| POST | `/auth/organization/members` |
| POST | `/auth/organization/members/{user_id}/reset-link` |
| PATCH | `/auth/organization/members/{user_id}` |
| GET | `/auth/organization/api-keys` |
| PUT | `/auth/organization/api-keys` |
| DELETE | `/auth/organization/api-keys` |

## brand_analysis

Prefix `/brand-analysis`.

| Method | Path |
| --- | --- |
| POST | `/brand-analysis/helium10/connect` |
| POST | `/brand-analysis/helium10/connect/complete` |
| GET | `/brand-analysis/helium10/markets` |
| POST | `/brand-analysis/helium10/market-snapshot` |
| POST | `/brand-analysis` |
| GET | `/brand-analysis` |
| POST | `/brand-analysis/{job_id}/upload/{year}` |
| POST | `/brand-analysis/{job_id}/start` |
| POST | `/brand-analysis/{job_id}/cancel` |
| GET | `/brand-analysis/{job_id}/download` |
| GET | `/brand-analysis/{job_id}` |
| DELETE | `/brand-analysis/{job_id}` |

## brand_intelligence

Prefix `/brand-intelligence`.

| Method | Path |
| --- | --- |
| GET | `/brand-intelligence/reports` |
| GET | `/brand-intelligence/reports/latest` |
| GET | `/brand-intelligence/reports/{report_id}` |
| POST | `/brand-intelligence/generate` |
| GET | `/brand-intelligence/schedule` |
| PUT | `/brand-intelligence/schedule` |

## brand_pulse

Prefix `/brand-pulse`.

| Method | Path |
| --- | --- |
| GET | `/brand-pulse` |

## catalog

Prefix `/catalog`.

| Method | Path |
| --- | --- |
| GET | `/catalog/products` |
| GET | `/catalog/brands` |
| GET | `/catalog/products/{asin}` |
| PUT | `/catalog/products/{asin}` |
| POST | `/catalog/backfill-titles` |
| GET | `/catalog/bulk-update/template` |
| POST | `/catalog/bulk-update` |
| GET | `/catalog/import/template` |
| POST | `/catalog/import` |
| POST | `/catalog/prices` |
| PATCH | `/catalog/products/{asin}/availability` |
| GET | `/catalog/products/{asin}/history` |
| GET | `/catalog/listing-quality` |

## catalog_monitor

Prefix `/catalog-monitor`.

| Method | Path |
| --- | --- |
| GET | `/catalog-monitor/quality` |
| GET | `/catalog-monitor/quality/export` |
| GET | `/catalog-monitor/quality/{asin}` |
| GET | `/catalog-monitor/rules` |
| PUT | `/catalog-monitor/rules` |
| PUT | `/catalog-monitor/keywords` |
| POST | `/catalog-monitor/scan` |
| GET | `/catalog-monitor/scan` |
| GET | `/catalog-monitor/capabilities` |
| POST | `/catalog-monitor/capabilities/check` |
| GET | `/catalog-monitor/anomalies` |
| POST | `/catalog-monitor/anomalies/restore` |
| POST | `/catalog-monitor/anomalies/{anomaly_id}/accept` |
| GET | `/catalog-monitor/history/{asin}` |
| GET | `/catalog-monitor/baselines/status` |
| POST | `/catalog-monitor/baselines` |
| GET | `/catalog-monitor/variations` |
| POST | `/catalog-monitor/variations/restore` |
| GET | `/catalog-monitor/changes` |
| GET | `/catalog-monitor/changes/file-preflight` |
| GET | `/catalog-monitor/changes/feed-file` |
| POST | `/catalog-monitor/changes/approve` |
| POST | `/catalog-monitor/changes/reject` |
| POST | `/catalog-monitor/changes/submit` |
| POST | `/catalog-monitor/changes/mark-uploaded` |
| POST | `/catalog-monitor/changes/refresh-feed` |
| GET | `/catalog-monitor/export` |
| POST | `/catalog-monitor/bulk/upload` |
| GET | `/catalog-monitor/new-items/product-types` |
| GET | `/catalog-monitor/new-items/template` |
| POST | `/catalog-monitor/new-items/upload` |

## competitors

Prefix `/competitors`.

| Method | Path |
| --- | --- |
| GET | `/competitors` |
| POST | `/competitors` |
| POST | `/competitors/helium10/reviews` |
| DELETE | `/competitors/{competitor_id}` |
| GET | `/competitors/{competitor_id}/history` |

## exports

Prefix `/exports`.

| Method | Path |
| --- | --- |
| POST | `/exports/csv` |
| POST | `/exports/bundle` |
| POST | `/exports/excel-bundle` |
| POST | `/exports/excel` |
| POST | `/exports/powerpoint` |
| POST | `/exports/forecast-excel` |
| POST | `/exports/forecast-csv` |
| POST | `/exports/forecast-package` |
| GET | `/exports/forecast-package/{job_id}` |
| GET | `/exports/forecast-package/{job_id}/download` |
| POST | `/exports/market-research-pdf` |
| POST | `/exports/recommendations-xlsx` |
| GET | `/exports/{export_id}/download` |

## forecasts

Prefix `/forecasts`.

| Method | Path |
| --- | --- |
| GET | `/forecasts` |
| GET | `/forecasts/available-products` |
| POST | `/forecasts/generate` |
| GET | `/forecasts/{forecast_id}` |
| GET | `/forecasts/products/{asin}` |

## google_sheets

Prefix `/google-sheets`.

| Method | Path |
| --- | --- |
| GET | `/google-sheets/oauth/authorize` |
| GET | `/google-sheets/oauth/callback` |
| GET | `/google-sheets/connection` |
| DELETE | `/google-sheets/connection` |
| POST | `/google-sheets/export` |
| GET | `/google-sheets/syncs` |
| POST | `/google-sheets/syncs` |
| PUT | `/google-sheets/syncs/{sync_id}` |
| POST | `/google-sheets/syncs/{sync_id}/toggle` |
| DELETE | `/google-sheets/syncs/{sync_id}` |
| POST | `/google-sheets/syncs/{sync_id}/run-now` |
| GET | `/google-sheets/syncs/{sync_id}/runs` |

## helium_research

Prefix `/brand-analysis`.

| Method | Path |
| --- | --- |
| POST | `/brand-analysis/helium10/research` |

## history

Prefix `/history`.

| Method | Path |
| --- | --- |
| GET | `/history/coverage` |
| GET | `/history/{account_id}/archive` |
| POST | `/history/{account_id}/archive` |
| POST | `/history/{account_id}/recover` |

## market_research

Prefix `/market-research`.

| Method | Path |
| --- | --- |
| POST | `/market-research/generate` |
| GET | `/market-research` |
| GET | `/market-research/{report_id}` |
| POST | `/market-research/{report_id}/refresh` |
| GET | `/market-research/{report_id}/comparison-matrix` |
| DELETE | `/market-research/{report_id}` |
| POST | `/market-research/complete-metrics` |
| POST | `/market-research/market-search` |

## recommendations

Prefix `/recommendations`.

| Method | Path |
| --- | --- |
| GET | `/recommendations` |
| GET | `/recommendations/{rec_id}` |
| PATCH | `/recommendations/{rec_id}` |
| DELETE | `/recommendations/{rec_id}` |
| POST | `/recommendations/generate` |

## reports

Prefix `/reports`.

| Method | Path |
| --- | --- |
| GET | `/reports/email-status` |
| GET | `/reports/sales` |
| GET | `/reports/sales/aggregated` |
| GET | `/reports/orders` |
| GET | `/reports/inventory` |
| GET | `/reports/advertising` |
| POST | `/reports/quarterly` |
| GET | `/reports/schedules` |
| POST | `/reports/schedules` |
| GET | `/reports/schedules/{schedule_id}` |
| PUT | `/reports/schedules/{schedule_id}` |
| DELETE | `/reports/schedules/{schedule_id}` |
| POST | `/reports/schedules/{schedule_id}/toggle` |
| GET | `/reports/schedules/{schedule_id}/runs` |
| POST | `/reports/schedules/{schedule_id}/run-now` |
| GET | `/reports/schedules/runs/{run_id}/download` |

## vendor_insights

Prefix `/reports`.

| Method | Path |
| --- | --- |
| GET | `/reports/vendor-insights/{account_id}` |
| POST | `/reports/vendor-insights/{account_id}` |
