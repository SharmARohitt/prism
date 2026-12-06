"""Auto-sync scheduler for keeping repository mirrors up to date.

Problem: PRISM is event-driven. Without a GitHub webhook, new commits are
never discovered. This module adds a lightweight background polling loop
that periodically checks every connected repository for new commits and
automatically triggers incremental indexing when changes are found.

Design:
- Pure asyncio — no external scheduler (APScheduler, Celery, etc.).
- Single asyncio.Task started in the app lifespan.
- One git fetch per repository per interval — minimal network usage.
- Detects new commits by comparing stored head_commit_sha vs. remote head.
- Only enqueues a new job if the SHA actually changed (idempotent).
- Respects existing QUEUED/RUNNING jobs — never double-enqueues.
- Honours SYNC_INTERVAL_SECONDS=0 to disable entirely.
- Staggered per-repo checks to avoid thundering-herd on startup.
- Updates Branch.last_synced_at and Repository.updated_at on each check.
- Emits structured log events for every sync action (new commit or up-to-date).
"""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from prism.config import get_settings
from prism.core.git_mirror import GitMirror
from prism.database import get_session
from prism.logging_config import get_logger
from prism.models import AnalysisJob, Branch, JobStatus, JobType, Repository

logger = get_logger("prism.sync")


class AutoSyncScheduler:
    """Background service that polls repositories for new commits.

    Usage:
        scheduler = AutoSyncScheduler()
        await scheduler.start()     # begin polling loop
        ...
        await scheduler.stop()      # graceful shutdown
    """

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    async def start(self) -> None:
        settings = get_settings()
        if settings.sync_interval_seconds <= 0:
            logger.info("auto_sync_disabled", reason="SYNC_INTERVAL_SECONDS=0")
            return

        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "auto_sync_started",
            interval_seconds=settings.sync_interval_seconds,
            batch_size=settings.sync_batch_size,
        )

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("auto_sync_stopped")

    async def _loop(self) -> None:
        """Main polling loop.

        On first startup, waits 30 seconds before the first check so the
        server can finish initialising. After that, runs every sync_interval
        seconds regardless of how long the check took.
        """
        settings = get_settings()
        interval = settings.sync_interval_seconds

        # Grace period on startup — let the app finish initialising
        await asyncio.sleep(30)

        while self._running:
            next_run_at = asyncio.get_event_loop().time() + interval
            try:
                await self._check_all_repositories()
            except Exception as exc:
                logger.error("auto_sync_loop_error", error=str(exc))

            # Sleep until the next scheduled run (accounting for check duration)
            now = asyncio.get_event_loop().time()
            sleep_for = max(0.0, next_run_at - now)
            try:
                await asyncio.sleep(sleep_for)
            except asyncio.CancelledError:
                break

    async def _check_all_repositories(self) -> None:
        """Fetch and check every active repository for new commits."""
        settings = get_settings()
        batch_size = settings.sync_batch_size

        async with get_session() as session:
            result = await session.execute(
                select(Repository)
                .where(Repository.is_active == True)
                .order_by(Repository.updated_at.asc())  # oldest-synced first
                .limit(batch_size)
            )
            repos = result.scalars().all()
            repo_data = [
                {
                    "id": r.id,
                    "url": r.url,
                    "full_name": r.full_name,
                    "mirror_path": r.mirror_path,
                    "default_branch": r.default_branch,
                    "selected_branch": r.selected_branch,
                    "production_branch": r.production_branch,
                    "security_review_branch": r.security_review_branch,
                }
                for r in repos
            ]

        if not repo_data:
            return

        logger.info("auto_sync_pass", repo_count=len(repo_data))

        # Check repos with a small stagger to spread network load
        for i, repo_info in enumerate(repo_data):
            if not self._running:
                break
            try:
                await self._check_repository(repo_info)
            except Exception as e:
                logger.warning(
                    "auto_sync_repo_error",
                    repo=repo_info["full_name"],
                    error=str(e),
                )
            # 2-second stagger between repos to avoid hitting rate limits
            if i < len(repo_data) - 1:
                await asyncio.sleep(2)

    async def _check_repository(self, repo_info: dict) -> dict:
        """Discover every remote ref and schedule only changed branch snapshots."""
        from prism.worker.branches import ANALYZER_VERSION, persist_branch_discovery
        from prism.worker.tasks import create_and_enqueue_job

        repo_id = repo_info["id"]
        full_name = repo_info["full_name"]
        mirror = GitMirror(repo_id, repo_info["url"], repo_info.get("mirror_path"))

        async with get_session() as session:
            active_initial = (
                await session.execute(
                    select(AnalysisJob.id).where(
                        AnalysisJob.repository_id == repo_id,
                        AnalysisJob.job_type == JobType.INITIAL_INGESTION,
                        AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                    )
                )
            ).scalar_one_or_none()
        if active_initial:
            logger.info(
                "auto_sync_waiting_for_initial_ingestion",
                repo=full_name,
                job_id=active_initial,
            )
            return {"initial_ingestion_active": True, "job_id": active_initial}

        if not mirror.exists:
            async with get_session() as session:
                active = (
                    await session.execute(
                        select(AnalysisJob.id).where(
                            AnalysisJob.repository_id == repo_id,
                            AnalysisJob.job_type == JobType.INITIAL_INGESTION,
                            AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                        )
                    )
                ).scalar_one_or_none()
            if not active:
                active = await create_and_enqueue_job(repo_id, JobType.INITIAL_INGESTION)
            logger.info("auto_sync_mirror_missing", repo=full_name, job_id=active)
            return {"mirror_missing": True, "job_id": active}

        await mirror.fetch()
        async with get_session() as session:
            previous_heads = dict((
                await session.execute(
                    select(Branch.name, Branch.analyzed_commit_sha).where(
                        Branch.repository_id == repo_id
                    )
                )
            ).all())
            job_rows = (
                await session.execute(
                    select(
                        AnalysisJob.payload["branch_name"].as_string(),
                        AnalysisJob.status,
                        AnalysisJob.created_at,
                    ).where(
                        AnalysisJob.repository_id == repo_id,
                        AnalysisJob.job_type == JobType.INCREMENTAL_INDEX,
                    )
                )
            ).all()
        active_branches = {
            name
            for name, status, _created_at in job_rows
            if name and status in (JobStatus.QUEUED, JobStatus.RUNNING)
        }
        latest_job_at: dict[str, str] = {}
        for name, _status, created_at in job_rows:
            if name:
                latest_job_at[name] = max(
                    latest_job_at.get(name, ""),
                    created_at.isoformat(),
                )

        discovery, changed = await persist_branch_discovery(mirror, repo_id)
        remote_by_name = {branch.name: branch for branch in discovery.branches}
        scheduled: list[dict] = []

        def role_rank(branch_name: str) -> int:
            if branch_name == repo_info.get("selected_branch"):
                return 0
            if branch_name == repo_info.get("default_branch"):
                return 1
            if branch_name == repo_info.get("production_branch"):
                return 2
            if branch_name == repo_info.get("security_review_branch"):
                return 3
            return 4

        candidates = sorted(
            (name for name in changed if name not in active_branches),
            key=lambda name: (
                role_rank(name),
                latest_job_at.get(name, ""),
                name,
            ),
        )
        batch_size = max(1, get_settings().sync_branch_batch_size)
        remaining_capacity = max(0, batch_size - len(active_branches))
        selected_branches = candidates[:remaining_capacity]
        for branch_name in selected_branches:
            remote = remote_by_name.get(branch_name)
            if not remote:
                continue
            job_id = await create_and_enqueue_job(
                repo_id,
                JobType.INCREMENTAL_INDEX,
                commit_sha=remote.head_sha,
                branch_name=branch_name,
                previous_head_sha=previous_heads.get(branch_name),
                idempotency_key=(
                    f"incremental:{repo_id}:{branch_name}:{remote.head_sha}:{ANALYZER_VERSION}"
                ),
                retry_terminal=True,
            )
            scheduled.append({
                "branch": branch_name,
                "commit_sha": remote.head_sha,
                "job_id": job_id,
            })

        logger.info(
            "auto_sync_branches_checked",
            repo=full_name,
            branches=len(discovery.branches),
            changed=len(changed),
            scheduled=len(scheduled),
            deferred=max(0, len(candidates) - len(scheduled)),
            discovery_errors=len(discovery.errors),
        )
        return {
            "branches_discovered": len(discovery.branches),
            "branches_changed": len(changed),
            "scheduled": scheduled,
            "deferred": max(0, len(candidates) - len(scheduled)),
            "discovery_errors": discovery.errors,
        }


# ── Singleton ───────────────────────────────────────────────

_scheduler: AutoSyncScheduler | None = None


def get_sync_scheduler() -> AutoSyncScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AutoSyncScheduler()
    return _scheduler
