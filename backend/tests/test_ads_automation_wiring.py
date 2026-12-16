"""Exercise the actual application wiring without starting scheduled workers."""
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_only_opted_in_scheduler_runs_local_projections(monkeypatch, enabled):
    from apscheduler.schedulers.background import BackgroundScheduler
    from app.main import app, lifespan, settings

    monkeypatch.setattr(settings, "ADS_AUTOMATION_REVIEW", enabled)
    monkeypatch.setattr(settings, "ENABLE_INPROCESS_SCHEDULER", True)
    monkeypatch.setattr(BackgroundScheduler, "start", lambda self: None)
    monkeypatch.setattr(BackgroundScheduler, "shutdown", lambda *args, **kwargs: None)
    async with lifespan(app):
        job = app.state.scheduler.get_job("ads-review")
        if enabled:
            assert job.func.__name__ == "run_review_schedule"
            assert job.trigger.interval.total_seconds() == 60
            assert job.max_instances == 1 and job.coalesce
        else:
            assert job is None
        assert type(settings).model_fields["ADS_EXECUTION_ENABLED"].default is False
        assert app.state.scheduler.get_job("ads-execution") is None
        assert len([r for r in app.routes if r.path.startswith("/api/v1/ads-execution")]) == 5
        routes = [r.path for r in app.routes if r.path.startswith("/api/v1/ads-automation")]
        assert len(routes) == 8
        assert not any("/execute" in path or "/live" in path for path in routes)
