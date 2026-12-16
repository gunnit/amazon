"""Main API router."""
from fastapi import APIRouter

from app.api.v1 import (
    accounts,
    ads_automation,
    ads_execution,
    alerts,
    analytics,
    auth,
    brand_analysis,
    brand_intelligence,
    brand_pulse,
    catalog,
    catalog_monitor,
    competitors,
    exports,
    forecasts,
    google_sheets,
    helium_research,
    history,
    market_research,
    recommendations,
    reports,
    vendor_insights,
)

api_router = APIRouter()
api_router.include_router(history.router, prefix="/history", tags=["History"])

api_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_router.include_router(accounts.router, prefix="/accounts", tags=["Amazon Accounts"])
api_router.include_router(ads_automation.router, prefix="/ads-automation", tags=["Ads automation"])
api_router.include_router(ads_execution.router, prefix="/ads-execution", tags=["Ads execution"])
api_router.include_router(vendor_insights.router, prefix="/reports", tags=["Reports & Data"])
api_router.include_router(reports.router, prefix="/reports", tags=["Reports & Data"])
api_router.include_router(analytics.router, prefix="/analytics", tags=["Analytics"])
api_router.include_router(catalog.router, prefix="/catalog", tags=["Catalog Management"])
api_router.include_router(
    catalog_monitor.router, prefix="/catalog-monitor", tags=["Catalog Monitor"]
)
api_router.include_router(forecasts.router, prefix="/forecasts", tags=["Forecasting"])
api_router.include_router(exports.router, prefix="/exports", tags=["Exports"])
api_router.include_router(google_sheets.router, prefix="/google-sheets", tags=["Google Sheets"])
api_router.include_router(alerts.router, prefix="/alerts", tags=["Alerts"])
api_router.include_router(market_research.router, prefix="/market-research", tags=["Market Research"])
api_router.include_router(competitors.router, prefix="/competitors", tags=["Competitor Tracking"])
api_router.include_router(helium_research.router, prefix="/brand-analysis", tags=["Brand Analysis"])
api_router.include_router(brand_analysis.router, prefix="/brand-analysis", tags=["Brand Analysis"])
api_router.include_router(brand_pulse.router, prefix="/brand-pulse", tags=["Brand Pulse"])
api_router.include_router(
    brand_intelligence.router, prefix="/brand-intelligence", tags=["Brand Intelligence"]
)
api_router.include_router(recommendations.router, prefix="/recommendations", tags=["Strategic Recommendations"])
