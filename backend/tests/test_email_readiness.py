"""Read-only SendGrid readiness and error classification, with no external calls."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sendgrid
from fastapi import FastAPI, Request

from app.api.v1 import auth, reports
from app.config import settings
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
