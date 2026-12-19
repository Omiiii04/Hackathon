"""Celery entry point for the shared verification pipeline.

Use --pool=solo on Windows. Each worker process owns its async event loop.
"""
import asyncio
import platform
from celery.signals import worker_process_shutdown, worker_shutdown

from celery import Celery
from celery.utils.log import get_task_logger

from config import settings
from pipeline.verification import verify as _run_full_pipeline

logger = get_task_logger(__name__)

# ── Celery app ────────────────────────────────────────────────────────────────
celery_app = Celery(
    "osint_verify",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=120,   # 2-min soft kill
    task_time_limit=180,        # 3-min hard kill
    result_expires=3600,        # 1h retention
    # Windows compatibility
    worker_pool="solo" if platform.system() == "Windows" else "prefork",
)


# ── Async helper ──────────────────────────────────────────────────────────────

_worker_loop = None


def _run_async(coro):
    """Redis and asyncpg pools must stay on the same loop across worker jobs."""
    global _worker_loop
    if _worker_loop is None or _worker_loop.is_closed():
        _worker_loop = asyncio.new_event_loop()
    return _worker_loop.run_until_complete(coro)


@worker_shutdown.connect
@worker_process_shutdown.connect
def _close_worker_loop(**kwargs):
    from cache.redis_client import close_redis
    from db.database import close_pool

    if _worker_loop and not _worker_loop.is_closed():
        try:
            _run_async(close_redis())
            _run_async(close_pool())
        finally:
            _worker_loop.close()


# ── Main task ─────────────────────────────────────────────────────────────────

@celery_app.task(
    bind=True,
    name="tasks.verify_claim_task",
    max_retries=2,
    default_retry_delay=5,
)
def verify_claim_task(self, job_id: str, claim: str, claim_type: str = "general"):
    """
    Full async verification pipeline wrapped as a Celery task.
    Publishes WebSocket events at each stage.
    """
    logger.info(f"[Task] Starting job {job_id} for claim: '{claim[:60]}'")

    try:
        result = _run_async(_run_full_pipeline(job_id, claim, claim_type))
        return result
    except Exception as exc:
        logger.error(f"[Task] FAILED job {job_id}: {exc}", exc_info=True)
        if self.request.retries >= self.max_retries:
            _run_async(_set_failed(job_id, str(exc)))
        raise self.retry(exc=exc, countdown=5)


async def _set_failed(job_id: str, error: str):
    from cache.redis_client import set_job_status, publish_stage
    await set_job_status(job_id, "failed", data={"error": error})
    await publish_stage(job_id, {"type": "error", "error": error})
