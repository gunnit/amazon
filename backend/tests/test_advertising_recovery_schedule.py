import pytest


@pytest.mark.asyncio
async def test_production_scheduler_resumes_pending_advertising_reports(monkeypatch):
    from apscheduler.schedulers.background import BackgroundScheduler
    from app.main import app, lifespan, settings

    scheduled = {}

    def capture_jobs(scheduler):
        scheduled.update({job.id: job for job in scheduler.get_jobs()})

    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    monkeypatch.setattr(BackgroundScheduler, "start", capture_jobs)
    monkeypatch.setattr(BackgroundScheduler, "shutdown", lambda *args, **kwargs: None)
    async with lifespan(app):
        job = scheduled["advertising-report-recovery"]
        assert job.func.__name__ == "run_pending_advertising_reports"
        assert job.trigger.interval.total_seconds() == 15 * 60
        assert job.max_instances == 1
