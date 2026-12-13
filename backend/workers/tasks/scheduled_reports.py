"""Celery tasks for scheduled operational reports."""
import asyncio
import logging

from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def run_async(coro_factory):
    """Run async code inside sync Celery tasks.

    Installs a fresh engine/session factory so asyncpg futures created
    inside the coroutine are bound to this loop, then disposes the
    engine afterwards to prevent "Future attached to a different loop"
    errors on later invocations within the same worker process.
    """
    from app.db.session import reset_engine_for_worker

    reset_engine_for_worker()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro_factory())
    finally:
        try:
            from app.db.session import engine
            loop.run_until_complete(engine.dispose())
        except Exception:
            pass
        loop.close()


@celery_app.task
def scan_scheduled_reports_due():
    """Find due schedules and enqueue report generation."""
    from app.db import session
    from app.services.scheduled_report_service import scan_due_reports

    return {"queued": run_async(lambda: scan_due_reports(session.AsyncSessionLocal))}


@celery_app.task(bind=True, max_retries=2)
def process_scheduled_report_run_task(self, run_id: str):
    """Generate the scheduled report artifact."""
    from app.services.scheduled_report_service import process_scheduled_report_run_job

    try:
        process_scheduled_report_run_job(run_id)
    except Exception as exc:
        logger.exception("Scheduled report processing failed for %s", run_id)
        raise self.retry(exc=exc, countdown=60)


@celery_app.task(bind=True, max_retries=2)
def deliver_scheduled_report_run_task(self, run_id: str):
    """Deliver the generated scheduled report by email."""
    from app.services.scheduled_report_service import deliver_scheduled_report_run_job

    try:
        deliver_scheduled_report_run_job(run_id)
    except Exception as exc:
        logger.exception("Scheduled report delivery failed for %s", run_id)
        raise self.retry(exc=exc, countdown=120)


@celery_app.task
def recover_stuck_scheduled_report_runs():
    """Recover stalled runs using the same policy as the in-process scheduler."""
    from app.db import session
    from app.services.scheduled_report_service import recover_stalled_reports

    outcome = run_async(lambda: recover_stalled_reports(session.AsyncSessionLocal))
    for run_id in outcome["redeliver"]:
        deliver_scheduled_report_run_task.delay(run_id)
    return {"redelivered": len(outcome["redeliver"]), "failed": outcome["failed"]}
