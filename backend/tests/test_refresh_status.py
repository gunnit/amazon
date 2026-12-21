"""Regression checks for recovered advertising imports and late Seller documents."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.models.amazon_account import AccountType, SyncStatus
from app.services.ads_freshness import FORMATS, WIDTH, reconcile, summarize


@pytest.fixture
def refresh():
    stamp = datetime(2026, 12, 21, 2, tzinfo=timezone.utc)
    end = stamp.date()
    warning = (f"Advertising sync warning for QA: All advertising reports failed "
               f"for QA ({end - WIDTH}..{end}): " + ", ".join(FORMATS))
    a = Obj(id=uuid4(), account_name="QA", advertising_profile_id="test", sync_status=SyncStatus.SUCCESS,
            sync_error_kind="warning", sync_error_code="ADS_ALL_REPORTS_FAILED", sync_error_message=warning,
            last_sync_started_at=stamp)
    rows = [Obj(id=uuid4(), account_id=a.id, profile_id="test", report_type=k, start_date=end-WIDTH,
                end_date=end, requested_at=stamp + timedelta(minutes=1), last_checked_at=stamp + timedelta(hours=2),
                status="completed") for k in FORMATS]
    return a, rows


@pytest.mark.parametrize("change", ["prior", "other_profile", "other_account", "pending", "failed", "backfill", "retry"])
def test_unverified_completion_preserves_warning(refresh, change):
    a, rows = refresh
    row = rows[0]
    if change == "prior":
        row.requested_at -= timedelta(hours=1)
    if change == "other_profile":
        row.profile_id = "different"
    if change == "other_account":
        row.account_id = uuid4()
    if change in ("pending", "failed"):
        row.status = change
    if change == "backfill":
        row.start_date += timedelta(days=1)
    state = summarize(a, rows, [row] if change == "retry" else [])
    assert state["completed"] == 6
    assert not reconcile(a, state)
    assert a.sync_error_kind == "warning"


@pytest.mark.parametrize("other", ["", "Seller returns incomplete."])
@pytest.mark.parametrize("phrase", ["All advertising reports failed", "Advertising reports deferred"])
def test_all_seven_reports_resolve_only_the_correct_warning(refresh, other, phrase):
    a, rows = refresh
    a.sync_error_message = a.sync_error_message.replace("All advertising reports failed", phrase)
    if other:
        a.sync_error_message = other + " | " + a.sync_error_message
        a.sync_error_code = "RETURNS_INCOMPLETE"
    state = summarize(a, rows, [])
    assert state["completed"] == 7 and not state["missing"]
    assert reconcile(a, state)
    assert a.sync_error_message == (other or None)
    assert a.sync_error_code == ("RETURNS_INCOMPLETE" if other else None)
    assert not reconcile(a, state)


@pytest.mark.asyncio
@pytest.mark.parametrize("fba,mfn,recover", [
    (None, "DONE", False), ("CANCELLED", "DONE", True), ("DONE", "DONE", True),
    ("IN_QUEUE", "DONE", False), ("CANCELLED", "FATAL", False),
])
async def test_returns_only_collect_existing_terminal_reports(monkeypatch, fba, mfn, recover):
    from app.services import extraction_runner, return_history, seller_return_reports

    a = Obj(is_active=True, sp_api_refresh_token_encrypted="dummy", account_type=AccountType.SELLER,
            sync_status=SyncStatus.SUCCESS)
    queue = Obj(find=lambda s, *args: ({"processingStatus": fba if s == "fba" else mfn}, None))
    monkeypatch.setattr(seller_return_reports, "SellerReturnReports", lambda *_: queue)
    mock = AsyncMock(return_value=(2, False))
    monkeypatch.setattr(return_history, "sync_window", mock)
    service = Obj(_create_sp_api_client=lambda *_: Obj(), _load_organization=AsyncMock())
    monkeypatch.setattr(extraction_runner, "DataExtractionService", lambda *_: service)
    assert await extraction_runner._resume_seller_returns(None, a) == (2 if recover else 0)
    assert mock.await_count == int(recover)


def test_recovered_returns_keep_separate_ad_warning(refresh):
    from app.services.extraction_runner import _clear_recovered_returns_warning

    a, _ = refresh
    original = a.sync_error_message
    a.sync_error_message = "Seller returns incomplete. Amazon has not verified both channels. | " + original
    a.sync_error_code = "RETURNS_INCOMPLETE"
    _clear_recovered_returns_warning(a)
    assert a.sync_error_message == original and a.sync_error_code == "ADS_ALL_REPORTS_FAILED"
    a.sync_error_message = "Returns sync warning for QA: Seller returns pending at Amazon"
    _clear_recovered_returns_warning(a)
    assert a.sync_error_message is a.sync_error_code is a.sync_error_kind is None


def test_legacy_ads_warning_without_code_promotes_remaining_catalog_warning(refresh):
    account, rows = refresh
    account.sync_error_code = None
    account.sync_error_message += " | Catalog details unavailable for 1 ASIN(s)."
    assert reconcile(account, summarize(account, rows, []))
    assert account.sync_error_code == "CATALOG_INCOMPLETE"


def test_only_legacy_warnings_get_a_warning_fallback():
    from app.api.v1.accounts import _sync_error_code

    account = Obj(sync_error_kind="warning", sync_error_code=None,
                  sync_error_message="Catalog details unavailable for 1 ASIN(s).")
    assert _sync_error_code(account) == "CATALOG_INCOMPLETE"
    account.sync_error_message = "Other warning"
    assert _sync_error_code(account) == "SYNC_WARNING"
    account.sync_error_kind = "error"
    assert _sync_error_code(account) is None
