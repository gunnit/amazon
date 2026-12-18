import pytest


@pytest.mark.asyncio
async def test_production_scheduler_resumes_pending_advertising_reports(monkeypatch):
    from apscheduler.schedulers.background import BackgroundScheduler
    from app.main import app, lifespan, settings

    scheduled = {}

    def capture_jobs(scheduler):
        scheduled.update({job.id: job for job in scheduler.get_jobs()})
        scheduled["executor"] = scheduler._lookup_executor("report_recovery")

    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    monkeypatch.setattr(BackgroundScheduler, "start", capture_jobs)
    monkeypatch.setattr(BackgroundScheduler, "shutdown", lambda *args, **kwargs: None)
    async with lifespan(app):
        job = scheduled["advertising-report-recovery"]
        assert job.func.__name__ == "run_pending_advertising_reports"
        assert job.trigger.interval.total_seconds() == 5 * 60
        assert job.max_instances == 1
        recovery = [job, scheduled["vendor-sales-report-recovery"],
                    scheduled["vendor-inventory-report-recovery"]]
        assert all(j.executor == "report_recovery" for j in recovery)
        assert scheduled["executor"]._pool._max_workers == 1
        assert scheduled["daily-account-sync"].executor == "default"
        # Ads polls every five minutes and Vendor jobs every fifteen. Even if jobs run
        # quickly, their next scheduled collection times should not coincide.
        first = min(j.trigger.start_date for j in recovery)
        offsets = {(j.trigger.start_date - first).total_seconds() % 300 for j in recovery}
        assert len(offsets) == 3
