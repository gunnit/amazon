"""SendGrid readiness and daily digest failures with a fully mocked provider."""
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import sendgrid
from fastapi import FastAPI, Request

from app.api.v1 import auth, reports
from app.config import settings
from app.services import alert_check_service as digests
from app.services.analytics_service import AnalyticsService
from app.services.notification_service import EMAIL_CREDITS_EXHAUSTED, NotificationService


def provider(monkeypatch, senders, domains, credits):
    def endpoint(data):
        if isinstance(data, Exception):
            return SimpleNamespace(get=Mock(side_effect=data))
        return SimpleNamespace(get=Mock(return_value=SimpleNamespace(status_code=200, body=json.dumps(data).encode())))

    sg = SimpleNamespace(client=SimpleNamespace(
        verified_senders=endpoint(senders),
        whitelabel=SimpleNamespace(domains=endpoint(domains)),
        user=SimpleNamespace(credits=endpoint(credits)),
    ), send=Mock(side_effect=AssertionError("Must not send email")))
    monkeypatch.setattr(sendgrid, "SendGridAPIClient", lambda key: sg)
    return sg


@pytest.mark.asyncio
@pytest.mark.parametrize("senders,domains,credits,verified,issue", [
    ({"results": []}, [], {"remain": 0, "total": 0}, False, "credits_exhausted"),
    ({"results": []}, [], {"remain": 2}, False, "sender_unverified"),
    ({"results": []}, [{"domain": "example.test", "valid": True}], {"remain": 1}, True, None),
    ({"results": []}, [{"domain": "sub.example.test", "valid": True}], {}, False, "sender_unverified"),
    ({"results": []}, [{"domain": "example.test", "valid": False}], {}, False, "sender_unverified"),
    ({"results": [{"from_email": "TEST@example.test", "verified": True}]}, PermissionError(), {}, True, None),
    (PermissionError(), [{"domain": "example.test", "valid": True}], {"remain": 0, "total": 10}, True, None),
    (PermissionError(), [{"domain": "example.test", "valid": True}],
     {"remain": 0, "total": 100, "reset_frequency": "daily"}, True, "credits_exhausted"),
    ({"results": [], "_metadata": {"next": "page2"}}, [], {}, None, "check_unavailable"),
    ({"results": []}, TimeoutError(), {}, None, "check_unavailable"),
    (PermissionError(), [], {}, None, "check_unavailable"),
    ({"unexpected": []}, [], {}, None, "check_unavailable"),
])
async def test_sender_and_credits(monkeypatch, senders, domains, credits, verified, issue):
    mock = provider(monkeypatch, senders, domains, credits)
    response = await NotificationService("mock-key").delivery_readiness("Test@example.test")
    assert response.sender_verified is verified
    assert response.email_issue == issue
    assert (response.status == "configured") == (issue is None)
    mock.send.assert_not_called()


@pytest.mark.asyncio
async def test_report_and_settings_expose_both_blockers_without_sending(monkeypatch):
    client = provider(monkeypatch, {"results": []}, [], {"total": 0, "remain": 0, "reset_frequency": "daily"})
    monkeypatch.setattr(settings, "SENDGRID_API_KEY", "mock-key")
    monkeypatch.setattr(settings, "SENDGRID_FROM_EMAIL", "test@example.test")
    monkeypatch.setattr(reports, "_report_worker_available", lambda scheduler: True)
    user = await auth.get_email_delivery_status(None)
    report = await reports.get_reports_email_status(
        request=Request({"type": "http", "app": FastAPI()}), current_user=None, organization=None, db=None,
    )
    assert report["worker_available"] and report["email_configured"]
    assert report["sender_verified"] is user.sender_verified is False
    assert user.status == "error"
    assert report["email_issue"] == user.email_issue == "credits_exhausted"
    assert report["email_status_message"] == user.detail == EMAIL_CREDITS_EXHAUSTED
    client.send.assert_not_called()


@pytest.mark.asyncio
async def test_unauthorized_account_and_missing_key(monkeypatch):
    denied = PermissionError("Do not display this text")
    denied.status_code = 401
    mock = provider(monkeypatch, denied, denied, denied)
    unavailable = await NotificationService().delivery_readiness("test@example.test")
    assert unavailable.status == unavailable.email_issue == "missing_credentials"
    mock.client.verified_senders.get.assert_not_called()
    result = await NotificationService("mock-key").delivery_readiness("test@example.test")
    assert result.email_issue == "access_denied"
    assert result.sender_verified is None
    assert "Do not display" not in result.detail


def test_actual_mail_errors_use_provider_reason_before_generic_http_code():
    classify = NotificationService._classify_send_error
    error = SimpleNamespace(status_code=401, body=b'{"errors":[{"message":"Maximum credits exceeded"}]}')
    assert classify(error, "sender@example.test") == EMAIL_CREDITS_EXHAUSTED
    error.body = b"authorization grant invalid"
    assert "Chiave" in classify(error, "sender@example.test")
    error.status_code = 403
    error.body = b"insufficient permissions"
    assert "permessi" in classify(error, "sender@example.test")
    error.body = b"does not match a verified Sender Identity"
    assert "non verificato" in classify(error, "sender@example.test")


@pytest.fixture
def digest_batch(monkeypatch):
    """Three eligible recipients and one opt-out. Never contact SendGrid."""
    org = SimpleNamespace(id=1, timezone="UTC", settings={"notification_prefs_3": {"daily_digest": False}})
    users = [(SimpleNamespace(id=n, email=f"user{n}@example.invalid"), org) for n in range(4)]
    sessions = MagicMock()
    db = sessions.return_value.__aenter__.return_value
    result = MagicMock()
    result.all.return_value = users
    result.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=result)
    monkeypatch.setattr(AnalyticsService, "daily_digest_metrics", AsyncMock(return_value=[{
        "account_name": "Seller", "date": date(2026, 12, 15), "vendor": False,
        "revenue": 15, "currency": "EUR", "units": 1, "revenue_change": None, "units_change": None,
    }]))
    monkeypatch.setattr(settings, "SENDGRID_API_KEY", "mock-key")
    monkeypatch.setattr(settings, "SENDGRID_FROM_EMAIL", "sender@example.invalid")
    # Account inspection may fail even when the mail endpoint accepts a send-only key.
    denied = PermissionError()
    denied.status_code = 401
    client = provider(monkeypatch, denied, denied, denied)
    return sessions, client


@pytest.mark.asyncio
@pytest.mark.parametrize("code,body,issue", [
    (401, b"authorization grant invalid", "access_denied"),
    (403, b"insufficient permissions", "access_denied"),
    (403, b"does not match a verified Sender Identity", "sender_unverified"),
    (401, b"Maximum credits exceeded", "credits_exhausted"),
])
async def test_digest_stops_on_global_rejection_and_recovers_next_batch(digest_batch, caplog, code, body, issue):
    sessions, client = digest_batch
    error = PermissionError("private rejection")
    error.status_code = code
    error.body = body
    client.send.side_effect = [error] + [SimpleNamespace(status_code=202)] * 3
    result = await digests.send_daily_digests_once(sessions)
    assert result["sent"] == 0 and result["failed"] == 1 and result["blocked"] == 2
    assert result["status"] == "failed" and result["email_issue"] == issue
    assert result["credits_exhausted"] == (issue == "credits_exhausted")
    assert client.send.call_count == 1
    assert f"email_issue={issue}" in caplog.text
    assert "private rejection" not in caplog.text and "@example.invalid" not in caplog.text

    next_result = await digests.send_daily_digests_once(sessions)
    assert next_result["sent"] == 3 and next_result["status"] == "accepted"
    assert next_result["email_issue"] is None and client.send.call_count == 4


@pytest.mark.asyncio
async def test_recipient_error_is_local_and_non_raising_auth_failure_blocks_remaining(digest_batch):
    sessions, client = digest_batch
    client.send.side_effect = [SimpleNamespace(status_code=400), SimpleNamespace(status_code=202),
                               SimpleNamespace(status_code=202)]
    result = await digests.send_daily_digests_once(sessions)
    assert result["status"] == "partial" and result["email_issue"] is None
    assert result["sent"] == 2 and result["failed"] == 1 and not result["blocked"]

    client.send.side_effect = [SimpleNamespace(status_code=401)]
    result = await digests.send_daily_digests_once(sessions)
    assert result["email_issue"] == "access_denied"
    assert result["failed"] == 1 and result["blocked"] == 2 and client.send.call_count == 4


@pytest.mark.asyncio
async def test_digest_preflight_out_of_credits_records_blocked_without_send(digest_batch):
    sessions, client = digest_batch
    client.client.user.credits.get.side_effect = None
    client.client.user.credits.get.return_value = SimpleNamespace(status_code=200, body=b'{"remain":0,"total":0}')
    result = await digests.send_daily_digests_once(sessions)
    assert result["status"] == "blocked" and result["email_issue"] == "credits_exhausted"
    assert result["blocked"] == 3 and not result["failed"] and not result["sent"]
    client.send.assert_not_called()


@pytest.mark.asyncio
async def test_digest_without_metrics_skips_recipients(digest_batch, monkeypatch):
    sessions, client = digest_batch
    monkeypatch.setattr(AnalyticsService, "daily_digest_metrics", AsyncMock(return_value=[]))
    result = await digests.send_daily_digests_once(sessions)
    assert result["status"] == "skipped"
    assert result["sent"] == result["failed"] == result["blocked"] == 0
    client.send.assert_not_called()


@pytest.mark.parametrize("status,issue,failed", [
    ("failed", "access_denied", 1),
    ("blocked", "credits_exhausted", 0),
])
def test_daily_digest_scheduler_surfaces_failed_delivery(monkeypatch, status, issue, failed):
    monkeypatch.setattr(settings, "SENDGRID_API_KEY", "mock-key")
    monkeypatch.setattr(digests, "_run_with_private_engine", lambda *args: {
        "status": status, "sent": 0, "failed": failed, "blocked": 3 - failed, "email_issue": issue,
    })
    with pytest.raises(RuntimeError, match=issue):
        digests.run_daily_digest()


@pytest.mark.asyncio
@pytest.mark.parametrize("permissions,issue", [(["user.credits.read"], "access_denied"), (["mail.send"], None)])
async def test_mail_permission_even_when_sender_verified(monkeypatch, permissions, issue):
    mock = provider(monkeypatch, {"results": []}, [{"domain": "example.test", "valid": True}], {"remain": 1})
    mock.client.scopes = SimpleNamespace(get=Mock(return_value=SimpleNamespace(
        status_code=200, body=json.dumps({"scopes": permissions}).encode(),
    )))
    check = await NotificationService("dummy").delivery_readiness("sender@example.test")
    assert check.sender_verified and check.email_issue == issue
    mock.send.assert_not_called()
