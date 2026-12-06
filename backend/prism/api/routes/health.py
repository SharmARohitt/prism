"""Health and readiness endpoints."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text, select, func
from datetime import datetime, timezone, timedelta

from prism import __version__
from prism.config import get_settings
from prism.database import get_session
from prism.llm.provider import resolve_provider_selection
from prism.schemas import HealthResponse
from prism.worker.tasks import get_job_queue
from prism.models import AnalysisJob, Repository, JobStatus

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check — reports service status, version, worker readiness, and LLM availability."""
    settings = get_settings()
    selection = await resolve_provider_selection()

    db_type = "postgresql" if "postgresql" in settings.database_url else "sqlite"
    queue_health = get_job_queue().health_snapshot()

    return HealthResponse(
        status="ok",
        version=__version__,
        database=db_type,
        llm_provider=selection.actual_provider if selection.llm_available else selection.requested_provider,
        llm_model=selection.actual_model if selection.llm_available else selection.requested_model,
        llm_available=selection.llm_available,
        worker_ready=bool(queue_health["running"]),
        worker_status=str(queue_health["worker_status"]),
        queue_depth=int(queue_health["queued_in_memory"]),
        active_jobs=int(queue_health["active_jobs"]),
    )


@router.get("/ready")
async def readiness_check():
    """Readiness check — verifies DB connectivity and reports worker pool readiness."""
    db_ok = True
    try:
        async with get_session() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    queue_health = get_job_queue().health_snapshot()
    return {
        "ready": db_ok,
        "database": "ok" if db_ok else "unavailable",
        "worker_running": bool(queue_health["running"]),
        "worker": queue_health,
    }


@router.get("/diagnostics")
async def diagnostics():
    """Comprehensive diagnostics — queue depth, stalled jobs, worker metrics, and system health."""
    settings = get_settings()
    queue_health = get_job_queue().health_snapshot()
    now = datetime.now(timezone.utc)
    
    async with get_session() as session:
        # Analyze job queue distribution
        queued_count = (await session.execute(
            select(func.count(AnalysisJob.id)).where(AnalysisJob.status == JobStatus.QUEUED)
        )).scalar() or 0
        
        running_count = (await session.execute(
            select(func.count(AnalysisJob.id)).where(AnalysisJob.status == JobStatus.RUNNING)
        )).scalar() or 0
        
        failed_count = (await session.execute(
            select(func.count(AnalysisJob.id)).where(AnalysisJob.status == JobStatus.FAILED)
        )).scalar() or 0
        
        # Find jobs stalled in QUEUED for >5 minutes
        stalled_cutoff = now - timedelta(minutes=5)
        stalled_jobs = (await session.execute(
            select(AnalysisJob.id, AnalysisJob.repository_id, AnalysisJob.created_at).where(
                AnalysisJob.status == JobStatus.QUEUED,
                AnalysisJob.created_at < stalled_cutoff,
            ).limit(10)
        )).fetchall()
        
        # Count by repository
        repo_counts = (await session.execute(
            select(
                AnalysisJob.repository_id,
                func.sum(1).label("job_count"),
                func.sum(func.cast(AnalysisJob.status == JobStatus.RUNNING, int)).label("running"),
            ).group_by(AnalysisJob.repository_id)
        )).fetchall()
        
        # Repo health
        repo_syncing = (await session.execute(
            select(func.count(Repository.id)).where(Repository.sync_state == "syncing")
        )).scalar() or 0
        
        repo_ready = (await session.execute(
            select(func.count(Repository.id)).where(Repository.sync_state == "ready")
        )).scalar() or 0
        
        repo_failed = (await session.execute(
            select(func.count(Repository.id)).where(Repository.sync_state == "failed")
        )).scalar() or 0
        
    return {
        "timestamp": now.isoformat(),
        "worker": queue_health,
        "queue": {
            "queued": queued_count,
            "running": running_count,
            "failed": failed_count,
            "stalled_queued_5min": len(stalled_jobs),
            "stalled_job_ids": [job[0] for job in stalled_jobs],
        },
        "repositories": {
            "by_status": {
                "syncing": repo_syncing,
                "ready": repo_ready,
                "failed": repo_failed,
            },
            "job_distribution": [
                {
                    "repository_id": repo_id[:8] if repo_id else "unknown",
                    "total_jobs": int(total),
                    "running_jobs": int(running) if running else 0,
                }
                for repo_id, total, running in repo_counts
            ],
        },
        "settings": {
            "job_timeout_seconds": settings.job_timeout_seconds,
            "max_concurrent_jobs_per_repo": settings.max_concurrent_jobs_per_repo,
            "git_clone_timeout_seconds": settings.git_clone_timeout_seconds,
            "git_fetch_timeout_seconds": settings.git_fetch_timeout_seconds,
        },
    }

