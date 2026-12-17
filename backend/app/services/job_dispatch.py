"""Publish committed jobs without a broker retry on workerless deployments."""
import logging
import threading
from typing import Callable

from app.config import settings

logger = logging.getLogger(__name__)


def dispatch_job(job_id: str, publish: Callable, worker: Callable) -> None:
    """Run from a worker thread. Publishing to Celery can block on network I/O."""
    if not settings.run_tasks_inline and settings.CELERY_BROKER_URL:
        try:
            publish(job_id)
            return
        except Exception as exc:
            logger.warning("Queue unavailable (%s), using a local worker for %s", type(exc).__name__, job_id)

    threading.Thread(target=worker, args=(job_id,), daemon=True).start()
