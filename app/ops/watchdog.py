"""Deterministic stale-state inspection and conservative recovery."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.github.webhook import recover_stale_deliveries
from app.jobs.models import GlobalReviewSettings, JobStatus, ReviewJob, WebhookDelivery
from app.jobs.repository import JobRepository
from app.ops.alerts import record_incident


async def inspect_and_recover(
    session: AsyncSession, settings: Settings, *, apply: bool
) -> dict[str, int | bool]:
    now = datetime.now(UTC)
    global_settings = await session.get(GlobalReviewSettings, 1)
    paused = bool(global_settings and global_settings.processing_paused)
    webhook_cutoff = now - timedelta(seconds=settings.watchdog_webhook_seconds)
    pending_cutoff = now - timedelta(seconds=settings.watchdog_pending_seconds)
    stale_webhooks = int(
        await session.scalar(
            select(func.count(WebhookDelivery.id)).where(
                WebhookDelivery.status == "PROCESSING",
                WebhookDelivery.processing_started_at < webhook_cutoff,
            )
        )
        or 0
    )
    stale_pending = int(
        await session.scalar(
            select(func.count(ReviewJob.id)).where(
                ReviewJob.status == JobStatus.PENDING,
                ReviewJob.created_at < pending_cutoff,
            )
        )
        or 0
    )
    stale_running = int(
        await session.scalar(
            select(func.count(ReviewJob.id)).where(
                ReviewJob.status == JobStatus.RUNNING,
                ReviewJob.started_at < now - timedelta(seconds=settings.stale_running_seconds),
            )
        )
        or 0
    )
    recovered_deliveries = 0
    recovered_jobs = 0
    if apply and not paused:
        reports = await recover_stale_deliveries(
            session, threshold_seconds=settings.watchdog_webhook_seconds, apply=True
        )
        recovered_deliveries = len(reports)
        recovered_jobs = await JobRepository(session).recover_stale(
            settings.stale_running_seconds, settings.worker_max_attempts
        )
        # Old pending work needs policy and current-head review. Age alone
        # cannot authorize a terminal transition or a model execution.
    if stale_webhooks or stale_running or (stale_pending and not paused):
        await record_incident(
            session,
            settings,
            incident_key="watchdog:stale-queue",
            severity="HIGH",
            summary="stale webhook or review job detected",
            context={"error_code": "STALE_QUEUE"},
        )
    return {
        "apply": apply,
        "paused": paused,
        "stale_webhooks": stale_webhooks,
        "stale_pending": stale_pending,
        "stale_running": stale_running,
        "recovered_deliveries": recovered_deliveries,
        "recovered_jobs": recovered_jobs,
    }
