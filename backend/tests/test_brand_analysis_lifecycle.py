"""Unit tests for brand analysis job lifecycle (cancel + delete hardening).

These exercise the state-machine logic in ``BrandAnalysisService`` without a
live database by stubbing ``get_job`` and using a no-op fake session, so the
status transitions and guard rails are covered in CI without Postgres.
"""
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.services.brand_analysis_service as svc  # noqa: E402
from app.services.brand_analysis_service import (  # noqa: E402
    RUNNING_STATUSES,
    TERMINAL_STATUSES,
    STATUS_PROGRESS,
    BrandAnalysisJobRunningError,
    BrandAnalysisService,
)
from workers.tasks.brand_analysis import _is_stuck_brand_analysis_job  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


class _FakeDB:
    def __init__(self):
        self.deleted = []

    async def flush(self):
        return None

    async def delete(self, obj):
        self.deleted.append(obj)


class _StubService(BrandAnalysisService):
    def __init__(self, job):
        super().__init__(_FakeDB())
        self._job = job

    async def get_job(self, job_id, org_id):
        return self._job


def _job(**overrides):
    base = dict(
        id=uuid4(),
        organization_id=uuid4(),
        account_id=None,
        brand_name="Acme",
        status="pending",
        progress_step="Queued",
        progress_pct=0,
        error_message=None,
        completed_at=None,
        cancel_requested=False,
        celery_task_id=None,
        updated_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_status_sets_are_consistent():
    assert "cancelling" in RUNNING_STATUSES
    assert "cancelled" in TERMINAL_STATUSES
    assert "cancelled" not in RUNNING_STATUSES
    assert STATUS_PROGRESS["cancelled"] == 100
    assert STATUS_PROGRESS["cancelling"] == 95
    # Terminal and running sets must not overlap.
    assert RUNNING_STATUSES.isdisjoint(TERMINAL_STATUSES)


def test_cancel_pending_job_goes_straight_to_cancelled():
    job = _job(status="pending")
    service = _StubService(job)
    result = _run(service.request_cancel(job.id, job.organization_id))
    assert result.status == "cancelled"
    assert result.cancel_requested is True
    assert result.progress_pct == 100
    assert result.completed_at is not None


def test_cancel_running_job_enters_cancelling_and_revokes(monkeypatch):
    revoked = {}
    monkeypatch.setattr(svc, "_revoke_celery_task", lambda tid: revoked.setdefault("id", tid))
    job = _job(status="generating_metrics", celery_task_id="task-123")
    service = _StubService(job)
    result = _run(service.request_cancel(job.id, job.organization_id))
    assert result.status == "cancelling"
    assert result.cancel_requested is True
    assert revoked["id"] == "task-123"
    # Still non-terminal: the worker finalizes to cancelled cooperatively.
    assert result.status not in TERMINAL_STATUSES


def test_cancel_terminal_job_is_left_untouched():
    job = _job(status="completed")
    service = _StubService(job)
    result = _run(service.request_cancel(job.id, job.organization_id))
    assert result.status == "completed"
    assert result.cancel_requested is False


def test_delete_running_job_is_rejected():
    job = _job(status="generating_pptx")
    service = _StubService(job)
    with pytest.raises(BrandAnalysisJobRunningError):
        _run(service.delete_job(job.id, job.organization_id))


def test_delete_terminal_job_is_allowed():
    job = _job(status="completed")
    service = _StubService(job)
    deleted = _run(service.delete_job(job.id, job.organization_id))
    assert deleted is True
    assert job in service.db.deleted


def test_notification_alert_types_map_to_contract():
    assert svc.BRAND_ANALYSIS_READY_ALERT_TYPE == "brand_analysis_ready"
    assert svc.BRAND_ANALYSIS_FAILED_ALERT_TYPE == "brand_analysis_failed"


def test_terminal_alerts_distinguish_attempts_for_the_same_brand(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    rule = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(svc, "_ensure_brand_analysis_alert_rule", AsyncMock(return_value=rule))
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock())
    session.execute.return_value.scalars.return_value.first.return_value = None
    session.commit = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    emit = svc._emit_terminal_notification_factory(factory)
    organization_id = uuid4()
    jobs = [uuid4(), uuid4(), uuid4()]
    for job_id, status in zip(jobs, ["failed", "failed", "completed"]):
        _run(emit(organization_id=organization_id, job_id=job_id, account_id=None,
                  brand_name="Acme", status=status, language="it"))
    saved = [call.args[0] for call in session.add.call_args_list]
    assert len({row.dedup_key for row in saved}) == len(jobs)
    assert [row.details["brand_analysis_job_id"] for row in saved] == [str(job) for job in jobs]
    assert all(str(job)[:8] in row.message for job, row in zip(jobs, saved))


def test_recovery_marks_old_pending_job_without_heartbeat_as_stuck():
    cutoff = datetime(2026, 6, 21, 10, 0, 0)
    job = _job(
        status="pending",
        heartbeat_at=None,
        started_at=None,
        updated_at=cutoff - timedelta(minutes=1),
        created_at=cutoff - timedelta(hours=1),
    )
    assert _is_stuck_brand_analysis_job(job, cutoff) is True


def test_recovery_keeps_recent_pending_job_without_heartbeat_running():
    cutoff = datetime(2026, 6, 21, 10, 0, 0)
    job = _job(
        status="pending",
        heartbeat_at=None,
        started_at=None,
        updated_at=cutoff + timedelta(minutes=1),
        created_at=cutoff - timedelta(hours=1),
    )
    assert _is_stuck_brand_analysis_job(job, cutoff) is False


def test_recovery_uses_fresh_heartbeat_over_old_timestamps():
    cutoff = datetime(2026, 6, 21, 10, 0, 0)
    job = _job(
        status="generating_pptx",
        heartbeat_at=cutoff + timedelta(minutes=1),
        started_at=cutoff - timedelta(hours=1),
        updated_at=cutoff - timedelta(hours=1),
        created_at=cutoff - timedelta(hours=2),
    )
    assert _is_stuck_brand_analysis_job(job, cutoff) is False


@pytest.mark.parametrize("step", ["Waiting for source data", "Waiting for processing"])
def test_unsubmitted_uploads_are_never_stalled(step):
    now = datetime.utcnow()
    draft = _job(progress_step=step, created_at=now - timedelta(days=1))
    assert not _is_stuck_brand_analysis_job(draft, now)


def test_a_retry_with_an_old_heartbeat_keeps_its_full_processing_window():
    cutoff = datetime.utcnow() - timedelta(minutes=20)
    job = _job(heartbeat_at=cutoff - timedelta(hours=2), started_at=datetime.utcnow())
    assert not _is_stuck_brand_analysis_job(job, cutoff)


def test_inline_jobs_cannot_render_in_parallel_and_release_lock_after_error(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    entered, attempted, second, release = (Event() for _ in range(4))

    def render(job_id):
        if job_id == "first":
            entered.set()
            assert release.wait(5)
            raise RuntimeError("export failed")
        second.set()

    def next_job():
        attempted.set()
        svc.process_brand_analysis_job("second")

    monkeypatch.setattr(svc, "_process_brand_analysis_job", render)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(svc.process_brand_analysis_job, "first")
        assert entered.wait(5)
        other = pool.submit(next_job)
        try:
            assert attempted.wait(5)
            assert not second.wait(0.1)
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="export failed"):
            first.result(timeout=5)
        other.result(timeout=5)
    assert second.is_set()
