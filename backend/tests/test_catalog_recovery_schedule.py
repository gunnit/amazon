from datetime import datetime, timezone

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.services.catalog_monitor import scanner
from app.services.catalog_monitor.schedule import recovery_slots


def test_slots_follow_the_configured_scan_and_never_wrap_into_a_new_day():
    assert recovery_slots(5, 0) == [(5, 50), (7, 40)]
    assert recovery_slots(12, 15) == [(13, 5), (14, 55)]
    assert recovery_slots(23, 0) == [(23, 50)]
    assert recovery_slots(23, 30) == []


@pytest.mark.asyncio
async def test_recovery_slots_survive_scheduler_restart(monkeypatch):
    from app.main import app, lifespan
    from workers.celery_app import celery_app

    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    schedulers = []
    monkeypatch.setattr(BackgroundScheduler, "start", lambda scheduler: schedulers.append(scheduler))
    monkeypatch.setattr(BackgroundScheduler, "shutdown", lambda *args, **kwargs: None)
    async with lifespan(app):
        jobs = {j.id: j for j in schedulers[0].get_jobs()}
        assert not jobs["catalog-monitor-scan"].kwargs
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for i, (hour, minute) in enumerate(recovery_slots(
            settings.CATALOG_SCAN_HOUR_UTC, settings.CATALOG_SCAN_MINUTE_UTC
        ), start=1):
            name = f"catalog-monitor-recovery-{i}"
            job = jobs[name]
            assert job.trigger.get_next_fire_time(None, start) == start.replace(hour=hour, minute=minute)
            assert job.func is scanner.run_catalog_scan_all and job.max_instances == 1
            beat = celery_app.conf.beat_schedule[name]
            assert beat["schedule"].hour == {hour} and beat["schedule"].minute == {minute}
            assert job.kwargs == beat["kwargs"] == {"recovery": True}


def test_recovery_honors_off_switch_and_delayed_job_before_primary(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("must not start a scan")

    class Midnight(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, tzinfo=tz)

    monkeypatch.setattr(scanner, "_run_per_account_job", unexpected)
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", False)
    assert scanner.run_catalog_scan_all(recovery=True)["status"] == "disabled"
    monkeypatch.setattr(settings, "CATALOG_SCAN_ENABLED", True)
    monkeypatch.setattr(settings, "CATALOG_SCAN_HOUR_UTC", 5)
    monkeypatch.setattr(scanner, "datetime", Midnight)
    assert scanner.run_catalog_scan_all(recovery=True)["status"] == "skipped"
