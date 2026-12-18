"""Check the visibility and manual request bounds for daily Amazon Ads reports."""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.v1.history import recover_gap
from app.config import settings
from app.models.amazon_account import AccountType
from app.services.history_coverage import AD_REPORTS, horizons, partition, span
from app.services.history_repair import plan, recover

DAY = timedelta(days=1)
TODAY = date(2028, 2, 29)
FIRST = date(2026, 2, 28)


@pytest.mark.parametrize("source", AD_REPORTS)
@pytest.mark.parametrize("kind", [AccountType.SELLER, AccountType.VENDOR])
def test_ads_history_uses_calendar_months_and_skips_observed_or_pending_days(kind, source):
    lo, hi = horizons(SimpleNamespace(account_type=kind), source, TODAY)
    assert (lo, hi) == (FIRST, TODAY - DAY)
    observed, pending = FIRST + 121 * DAY, FIRST + 124 * DAY
    section = partition(span(FIRST - DAY, TODAY), {observed}, {pending}, lo, hi)
    assert section["archive"] == [[FIRST - DAY, FIRST - DAY]]
    assert section["recent"] == 1
    report = {"kind": kind.value, "sections": [{"source": source, **section}]}
    windows = plan(report, source, 100)
    cap = 120 if source.endswith("_campaigns") else 31
    assert windows[0] == [FIRST, FIRST + (cap - 1) * DAY]
    assert plan(report, source, 1) == windows[:1]
    assert all(1 <= (end - start).days + 1 <= cap for start, end in windows)
    assert [d for start, end in windows for d in sorted(span(start, end))] == sorted(
        span(FIRST, TODAY - DAY) - {observed, pending}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source,cap", [("sb_campaigns", 120), ("sp_keyword_targeting", 31)])
async def test_manual_recovery_route_accepts_exact_window_and_rejects_one_day_more(monkeypatch, source, cap):
    monkeypatch.setattr(settings, "DEV_FIXTURE_AMAZON_DIR", None)
    org, account = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    db = SimpleNamespace(scalar=AsyncMock(return_value=account))
    end = date.today() - DAY
    start = end - (cap - 1) * DAY
    report = {"kind": "vendor", "sections": [{"source": source, "recoverable": [[start, end]]}]}
    monkeypatch.setattr("app.api.v1.history.audit", AsyncMock(return_value=report))
    worker = Mock(return_value=[])
    monkeypatch.setattr("app.services.history_repair.repair_in_worker", worker)
    await recover_gap(account.id, source, start, end, org, db)
    with pytest.raises(HTTPException) as exc:
        await recover_gap(account.id, source, start - DAY, end, org, db)
    assert exc.value.status_code == 422
    worker.assert_called_once_with(org.id, account.id, source, start, end)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,token", [(None, "token"), ("", "token"), ("1234", None), ("1234", " ")])
async def test_repair_rejects_incomplete_account_binding_before_contacting_amazon(monkeypatch, profile, token):
    monkeypatch.setattr(settings, "AMAZON_ADS_PROFILE_ID", "1234")
    account = SimpleNamespace(account_type=AccountType.SELLER, advertising_profile_id=profile,
                              advertising_refresh_token_encrypted=token)
    with pytest.raises(ValueError, match="Connect this account's Ads profile"):
        await recover(None, account, "sp_campaigns", [[FIRST, FIRST]])


@pytest.mark.asyncio
async def test_repair_rechecks_bound_profile_before_request(monkeypatch):
    from app.services.data_extraction import DataExtractionService

    client = Mock()
    account = SimpleNamespace(account_type=AccountType.SELLER, advertising_profile_id="1234",
                              advertising_refresh_token_encrypted="synthetic")
    monkeypatch.setattr(DataExtractionService, "_load_organization", AsyncMock())
    monkeypatch.setattr(DataExtractionService, "_create_advertising_api_client", Mock(return_value=(client, "5678")))
    with pytest.raises(ValueError, match="profile changed"):
        await recover(None, account, "sb_campaigns", [[FIRST, FIRST]])
    client.close.assert_called_once_with()
    client.request_report.assert_not_called()
