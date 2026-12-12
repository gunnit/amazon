"""Scheduled-report status follows the scheduler serving this request."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request

from app.api.v1 import reports
from app.main import lifespan, settings


async def worker_available(app):
    status = await reports.get_reports_email_status(
        request=Request({"type": "http", "app": app}),
        current_user=None,
        organization=SimpleNamespace(id=None),
        db=None,
    )
    return status["worker_available"]


@pytest.fixture
def broker(monkeypatch):
    monkeypatch.setattr(settings, "SENDGRID_API_KEY", None)
    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    probe = Mock(return_value=False)
    monkeypatch.setattr(reports, "_broker_reachable", probe)
    return probe


@pytest.mark.asyncio
async def test_live_scan_is_local_to_app_and_skips_celery(monkeypatch, broker):
    # Keep real APScheduler lifecycle and job state without executing any jobs.
    monkeypatch.setattr(BackgroundScheduler, "_process_jobs", lambda self: None)
    app = FastAPI()
    async with lifespan(app):
        assert await worker_available(app) is True
        broker.assert_not_called()
        assert await worker_available(FastAPI()) is False

        scheduler = app.state.scheduler
        scheduler.pause()
        assert await worker_available(app) is False
        scheduler.resume()
        scheduler.pause_job("scheduled-report-scan")
        assert await worker_available(app) is False
        scheduler.resume_job("scheduled-report-scan")
        assert await worker_available(app) is True
        scheduler.remove_job("scheduled-report-scan")
        assert await worker_available(app) is False

    assert app.state.scheduler is None
    assert await worker_available(app) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_disabled_or_failed_scheduler_uses_broker_off_event_loop(
    monkeypatch, broker, enabled
):
    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", enabled)
    start = Mock(side_effect=RuntimeError("scheduler startup failed"))
    monkeypatch.setattr(BackgroundScheduler, "start", start)
    loop_thread = threading.get_ident()
    broker.side_effect = lambda: threading.get_ident() != loop_thread
    app = FastAPI()
    async with lifespan(app):
        assert start.called is enabled
        assert app.state.scheduler is None
        assert await worker_available(app) is True
        broker.assert_called_once_with()
