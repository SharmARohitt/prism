"""Background worker for async ingestion and analysis jobs.

Uses asyncio task queues for background processing of:
- Initial repository ingestion (clone, index, analyze)
- Incremental commit indexing
- PR review analysis

Jobs are tracked in the database with status, progress, and error info.
Webhook processing is idempotent: duplicate events don't create duplicate analyses.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from prism.config import get_settings
from prism.core.git_mirror import GitMirror, detect_language
from prism.core.indexer import CodeIndexer
from prism.core.review import ReviewEngine
from prism.core.workspaces import EphemeralWorkspaceManager
from prism.database import get_session
from prism.logging_config import get_logger
from prism.models import (
    AnalysisJob,
    Branch,
    BranchSyncStatus,
    Commit,
    CommitSecurityReview,
    EvidenceRef,
    Finding,
    FindingConfidence,
    FindingSeverity,
    IndexStatus,
    IndexVersion,
    JobStatus,
    JobType,
    Policy,
    PullRequest,
    ReviewReport,
    ReviewState,
    Repository,
    ScannerResult,
)
logger = get_logger("prism.worker")

REVIEW_ANALYZER_VERSION = "prism-review@2"
PENDING_DISPATCH_LIMIT = 20
# Jobs older than this are considered stale (the queue lost them across a
# crash) and are failed instead of being re-enqueued for ever.
STALE_JOB_SECONDS = 30 * 60
_incremental_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _dispatch_priority(job_data: dict[str, Any], repo: Repository | None = None) -> int:
    explicit = job_data.get("_dispatch_priority")
    if explicit is not None:
        return int(explicit)
    job_type = job_data.get("job_type")
    if job_type == JobType.INITIAL_INGESTION.value:
        return 0
    if job_type == JobType.PR_ANALYSIS.value:
        return 1
    if job_type == JobType.EXPLAIN_COMMITS.value:
        return 7
    branch_name = job_data.get("branch_name")
    if repo is not None and branch_name:
        if branch_name == repo.selected_branch:
            return 2
        if branch_name == repo.default_branch:
            return 3
        if branch_name == repo.production_branch:
            return 4
        if branch_name == repo.security_review_branch:
            return 5
    return 6


def _idempotency_digest(*parts: str) -> str:
    """Return an unambiguous, fixed-length key for a logical unit of work."""
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@asynccontextmanager
async def _serialize_incremental_branch(repo_id: str, branch_name: str):
    """Keep same-branch incremental handlers ordered within this worker process."""
    lock = _incremental_locks.setdefault((repo_id, branch_name), asyncio.Lock())
    async with lock:
        yield


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class JobExecutionError(RuntimeError):
    """A handler finished useful work but must not be reported as successful."""

    def __init__(self, message: str, result_data: dict[str, Any] | None = None):
        super().__init__(message)
        self.result_data = result_data or {}


def _validate_job_result(job_type: str, result: dict[str, Any] | None) -> None:
    """Reject no-progress background passes instead of completing them falsely."""
    if not result or job_type != JobType.EXPLAIN_COMMITS.value:
        return
    pending = int(result.get("pending") or 0)
    generated = int(result.get("generated") or 0)
    if pending > 0 and generated == 0:
        raise JobExecutionError(
            f"Explanation batch made no progress; {pending} commits remain pending",
            result,
        )


class JobQueue:
    """Simple async job queue with status tracking.

    For the initial single-user prototype, we use in-process asyncio queues.
    This can be replaced with a proper task broker (Celery, RQ, etc.) for
    multi-user deployments without changing the job interface.

    Work is split in three lanes. New repository onboarding and PR reviews have
    a reserved interactive lane, branch synchronization uses the normal pool,
    and plain-English backfills use their own low-impact lane. Old history can
    therefore never leave a newly connected repository stuck on "queued".
    """

    def __init__(
        self,
        concurrency: int = 4,
        explain_concurrency: int = 1,
        interactive_concurrency: int = 3,
    ):
        self._queue: asyncio.PriorityQueue[tuple[int, int, dict]] = asyncio.PriorityQueue()
        self._interactive_queue: asyncio.PriorityQueue[tuple[int, int, dict]] = asyncio.PriorityQueue()
        self._explain_queue: asyncio.PriorityQueue[tuple[int, int, dict]] = asyncio.PriorityQueue()
        self._tasks: list[asyncio.Task] = []
        self._concurrency = concurrency
        self._explain_concurrency = explain_concurrency
        self._interactive_concurrency = interactive_concurrency
        self._running = False
        self._handlers: dict[str, Callable] = {}
        self._enqueued_ids: set[str] = set()
        self._enqueued_priorities: dict[str, int] = {}
        self._sequence = 0
        self._recovery_task: asyncio.Task | None = None
        self._worker_instance_id = f"worker-{os.getpid()}-{uuid4().hex[:8]}"
        self._in_flight_jobs: dict[str, tuple[str, asyncio.Task]] = {}
        self._last_recovery_at: datetime | None = None

    def health_snapshot(self) -> dict[str, Any]:
        """Return live worker pool readiness and queue telemetry."""
        alive_workers = sum(1 for t in self._tasks if not t.done())
        return {
            "running": self._running and alive_workers > 0,
            "worker_status": "active" if (self._running and self._in_flight_jobs) else ("running" if self._running else "stopped"),
            "worker_instance_id": self._worker_instance_id,
            "alive_workers": alive_workers,
            "concurrency": self._concurrency,
            "interactive_concurrency": self._interactive_concurrency,
            "explain_concurrency": self._explain_concurrency,
            "active_jobs": len(self._in_flight_jobs),
            "active_repositories": sorted({repo_id for repo_id, _ in self._in_flight_jobs.values()}),
            "queued_in_memory": self._interactive_queue.qsize() + self._queue.qsize() + self._explain_queue.qsize(),
            "last_recovery_at": self._last_recovery_at.isoformat() if self._last_recovery_at else None,
        }

    async def cancel_active_for_repo(self, repository_id: str | None = None) -> int:
        """Cancel and await in-flight tasks for one repository or all repositories."""
        to_cancel: list[tuple[str, asyncio.Task]] = []
        for job_id, (repo_id, task) in list(self._in_flight_jobs.items()):
            if repository_id is None or repo_id == repository_id:
                if not task.done():
                    task.cancel()
                    to_cancel.append((job_id, task))
        if to_cancel:
            await asyncio.gather(*(task for _, task in to_cancel), return_exceptions=True)
        return len(to_cancel)

    def register_handler(self, job_type: str, handler: Callable) -> None:
        self._handlers[job_type] = handler

    @staticmethod
    def _is_background(job_type: str) -> bool:
        return job_type == JobType.EXPLAIN_COMMITS.value

    @staticmethod
    def _is_interactive(job_type: str) -> bool:
        return job_type in (
            JobType.INITIAL_INGESTION.value,
            JobType.PR_ANALYSIS.value,
        )

    async def enqueue(self, job_data: dict) -> str:
        """Enqueue by dispatch priority, promoting an already queued job if needed."""
        job_id = job_data.get("job_id", "")
        priority = _dispatch_priority(job_data)
        previous_priority = self._enqueued_priorities.get(job_id)
        if previous_priority is not None:
            if priority >= previous_priority:
                return job_id
            self._enqueued_priorities[job_id] = priority
        else:
            self._enqueued_ids.add(job_id)
            self._enqueued_priorities[job_id] = priority
        entry = (priority, self._sequence, job_data)
        self._sequence += 1
        job_type = job_data.get("job_type", "")
        if self._is_background(job_type):
            await self._explain_queue.put(entry)
        elif self._is_interactive(job_type):
            await self._interactive_queue.put(entry)
        else:
            await self._queue.put(entry)
        logger.info(
            "job_enqueued",
            job_type=job_data.get("job_type"),
            job_id=job_id,
            priority=priority,
        )
        return job_id

    async def start(self) -> None:
        """Start the worker pool and its durable lease-recovery loop."""
        if self._running:
            return
        self._running = True
        for i in range(self._interactive_concurrency):
            self._tasks.append(asyncio.create_task(
                self._worker_loop(i, self._interactive_queue)
            ))
        for i in range(self._concurrency):
            self._tasks.append(asyncio.create_task(self._worker_loop(10 + i, self._queue)))
        for i in range(self._explain_concurrency):
            self._tasks.append(asyncio.create_task(self._worker_loop(100 + i, self._explain_queue)))
        self._recovery_task = asyncio.create_task(self._recovery_loop())
        logger.info(
            "worker_pool_started",
            worker_instance_id=self._worker_instance_id,
            concurrency=self._concurrency,
            interactive_concurrency=self._interactive_concurrency,
            explain_concurrency=self._explain_concurrency,
        )

    async def stop(self) -> None:
        """Stop the worker pool; persisted queued work is recovered on the next start."""
        self._running = False
        tasks = [task for task in [*self._tasks, self._recovery_task] if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._recovery_task = None
        self._in_flight_jobs.clear()
        self._enqueued_ids.clear()
        self._enqueued_priorities.clear()
        logger.info("worker_pool_stopped")

    async def _recovery_loop(self) -> None:
        interval = max(1.0, min(15.0, get_settings().job_timeout_seconds / 3))
        while self._running:
            await asyncio.sleep(interval)
            try:
                await requeue_pending_jobs(self)
                self._last_recovery_at = datetime.now(timezone.utc)
            except Exception as exc:
                logger.error("job_recovery_failed", error=str(exc))

    async def _heartbeat_job(self, job_id: str, attempt: int) -> None:
        interval = max(1.0, get_settings().job_timeout_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                async with get_session() as session:
                    renewed = await session.execute(
                        update(AnalysisJob)
                        .where(
                            AnalysisJob.id == job_id,
                            AnalysisJob.status == JobStatus.RUNNING,
                            AnalysisJob.attempt == attempt,
                        )
                        .values(
                            lease_until=datetime.now(timezone.utc) + timedelta(
                                seconds=get_settings().job_timeout_seconds
                            ),
                            updated_at=datetime.now(timezone.utc),
                        )
                    )
                    await session.commit()
                    if renewed.rowcount != 1:
                        return
            except Exception as exc:
                # A transient database error must not kill the worker task. The
                # attempt fence still prevents a stale worker from finishing a
                # job after its lease has been recovered.
                logger.warning("job_heartbeat_failed", job_id=job_id, error=str(exc))

    async def _worker_loop(
        self,
        worker_id: int,
        queue: asyncio.PriorityQueue[tuple[int, int, dict]],
    ) -> None:
        worker_tag = f"{self._worker_instance_id}:{worker_id}"
        while self._running:
            try:
                priority, _, job_data = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue

            job_id = job_data.get("job_id", "")
            repo_id = job_data.get("repository_id", "")
            if self._enqueued_priorities.get(job_id) != priority:
                queue.task_done()
                continue
            self._enqueued_ids.discard(job_id)
            self._enqueued_priorities.pop(job_id, None)
            try:
                # Prevent multiple concurrent jobs on the same repo from saturating SQLite or mirror locks.
                max_per_repo = max(1, getattr(get_settings(), "max_concurrent_jobs_per_repo", 1))
                in_flight_for_repo = sum(
                    1 for _, (active_repo_id, t) in self._in_flight_jobs.items()
                    if active_repo_id == repo_id and not t.done()
                )
                if repo_id and in_flight_for_repo >= max_per_repo:
                    # Re-queue with slight penalty/yield so other repositories proceed without blocking.
                    await asyncio.sleep(0.05)
                    await self.enqueue(job_data)
                    continue

                try:
                    claimed = await self._claim_job(job_id)
                except Exception as exc:
                    logger.error("job_claim_failed", job_id=job_id, error=str(exc))
                    continue
                if not claimed:
                    continue
                job_type = claimed["job_type"]
                claimed["_worker_id"] = worker_tag
                current_task = asyncio.current_task()
                if current_task is not None:
                    self._in_flight_jobs[job_id] = (claimed.get("repository_id", repo_id), current_task)
                heartbeat = asyncio.create_task(
                    self._heartbeat_job(job_id, claimed["attempt"])
                )
                try:
                    try:
                        handler = self._handlers.get(job_type)
                        if not handler:
                            raise ValueError(f"No handler for job type: {job_type}")
                        result = await handler(claimed)
                        _validate_job_result(job_type, result)
                        await self._update_job_status(
                            job_id,
                            JobStatus.COMPLETED,
                            progress=100.0,
                            result_data=result or {},
                            expected_attempt=claimed["attempt"],
                        )
                    except asyncio.CancelledError:
                        await self._update_job_status(
                            job_id,
                            JobStatus.CANCELLED,
                            error="Job cancelled during shutdown or repository removal",
                            expected_attempt=claimed["attempt"],
                        )
                        raise
                    except JobExecutionError as exc:
                        logger.error("job_failed", job_id=job_id, job_type=job_type, worker_id=worker_tag, error=str(exc))
                        await self._retry_or_fail(
                            job_id,
                            claimed,
                            str(exc),
                            result_data=exc.result_data,
                            expected_attempt=claimed["attempt"],
                        )
                    except Exception as exc:
                        logger.error("job_failed", job_id=job_id, job_type=job_type, worker_id=worker_tag, error=str(exc))
                        await self._retry_or_fail(
                            job_id,
                            claimed,
                            str(exc),
                            expected_attempt=claimed["attempt"],
                        )
                finally:
                    self._in_flight_jobs.pop(job_id, None)
                    heartbeat.cancel()
                    try:
                        await heartbeat
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        logger.warning(
                            "job_heartbeat_stop_failed", job_id=job_id, error=str(exc)
                        )
            finally:
                queue.task_done()

    async def _claim_job(self, job_id: str) -> dict | None:
        """Atomically claim a persisted job so duplicate queue entries do no work."""
        from prism.config import get_settings

        now = datetime.now(timezone.utc)
        lease_until = now.timestamp() + get_settings().job_timeout_seconds
        async with get_session() as session:
            result = await session.execute(
                update(AnalysisJob)
                .where(
                    AnalysisJob.id == job_id,
                    AnalysisJob.status == JobStatus.QUEUED,
                    AnalysisJob.cancelled_at.is_(None),
                    (AnalysisJob.lease_until.is_(None)) | (AnalysisJob.lease_until <= now),
                    (AnalysisJob.next_retry_at.is_(None)) | (AnalysisJob.next_retry_at <= now),
                )
                .values(
                    status=JobStatus.RUNNING,
                    attempt=AnalysisJob.attempt + 1,
                    lease_until=datetime.fromtimestamp(lease_until, timezone.utc),
                    worker_id=self._worker_instance_id,
                    next_retry_at=None,
                    started_at=now,
                    updated_at=now,
                    error_message=None,
                    result_data={},
                    progress=0.0,
                )
            )
            if result.rowcount != 1:
                await session.rollback()
                return None
            row = (
                await session.execute(
                    select(AnalysisJob, Repository)
                    .join(Repository, Repository.id == AnalysisJob.repository_id)
                    .where(AnalysisJob.id == job_id)
                )
            ).one()
            job, repository = row
            queue_wait_ms = None
            if job.created_at is not None:
                queue_wait_ms = max(0, round((now - _as_utc(job.created_at)).total_seconds() * 1000))
            payload = dict(job.payload or {})
            payload.update({
                "job_id": job.id,
                "job_type": job.job_type.value,
                "repository_id": job.repository_id,
                "commit_sha": job.commit_sha,
                "pr_id": job.pr_id,
                "attempt": job.attempt,
                "max_attempts": job.max_attempts,
                "queue_wait_ms": queue_wait_ms,
                "_dispatch_priority": _dispatch_priority(payload, repository),
            })
            await session.commit()
            return payload

    async def _retry_or_fail(
        self,
        job_id: str,
        job_data: dict,
        error: str,
        *,
        result_data: dict | None = None,
        expected_attempt: int | None = None,
    ) -> None:
        """Finish only the attempt that still owns the job's lease."""
        now = datetime.now(timezone.utc)
        backoff_seconds = 0.0
        async with get_session() as session:
            query = select(AnalysisJob).where(AnalysisJob.id == job_id)
            if expected_attempt is not None:
                query = query.where(
                    AnalysisJob.status == JobStatus.RUNNING,
                    AnalysisJob.attempt == expected_attempt,
                )
            job = (await session.execute(query)).scalar_one_or_none()
            if not job:
                return
            retry = job.attempt < job.max_attempts and job.cancelled_at is None
            job.status = JobStatus.QUEUED if retry else JobStatus.FAILED
            job.error_message = error
            job.lease_until = None
            job.worker_id = None
            job.started_at = None
            job.updated_at = now
            if retry:
                backoff_seconds = min(60.0, (2.0 ** max(0, job.attempt - 1)) + random.uniform(0.1, 0.5))
                job.next_retry_at = now + timedelta(seconds=backoff_seconds)
            else:
                job.next_retry_at = None
                job.completed_at = now
            if result_data is not None:
                job.result_data = result_data
            payload = dict(job.payload or {})
            await session.commit()
        if retry:
            retry_payload = {
                "job_id": job_id,
                "job_type": job_data["job_type"],
                "_dispatch_priority": job_data.get("_dispatch_priority"),
                **payload,
            }

            async def _delayed_enqueue() -> None:
                await asyncio.sleep(backoff_seconds)
                if self._running:
                    try:
                        await self.enqueue(retry_payload)
                    except Exception as exc:
                        logger.error("job_retry_enqueue_failed", job_id=job_id, error=str(exc))

            if self._running:
                asyncio.create_task(_delayed_enqueue())

    async def _update_job_status(
        self,
        job_id: str,
        status: JobStatus,
        progress: float | None = None,
        error: str | None = None,
        result_data: dict | None = None,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        """Update a job only if this worker still owns the current attempt."""
        now = datetime.now(timezone.utc)
        async with get_session() as session:
            values: dict[str, Any] = {
                "status": status,
                "updated_at": now,
            }
            if progress is not None:
                values["progress"] = progress
            if error is not None:
                values["error_message"] = error
            if result_data is not None:
                values["result_data"] = result_data
            if status == JobStatus.RUNNING:
                values["started_at"] = now
            if status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
                values["completed_at"] = now
                values["lease_until"] = None
                if status == JobStatus.CANCELLED:
                    values["cancelled_at"] = now

            query = update(AnalysisJob).where(AnalysisJob.id == job_id)
            if expected_attempt is not None:
                query = query.where(
                    AnalysisJob.status == JobStatus.RUNNING,
                    AnalysisJob.attempt == expected_attempt,
                )
            result = await session.execute(query.values(**values))
            await session.commit()
            return result.rowcount == 1


# ── Singleton job queue ─────────────────────────────────────

_job_queue: JobQueue | None = None


def get_job_queue() -> JobQueue:
    global _job_queue
    if _job_queue is None:
        from prism.config import get_settings
        from prism.worker.explain import handle_explain_commits
        settings = get_settings()
        _job_queue = JobQueue(
            concurrency=settings.worker_concurrency,
            interactive_concurrency=settings.interactive_worker_concurrency,
        )
        _job_queue.register_handler(JobType.INITIAL_INGESTION.value, handle_initial_ingestion)
        _job_queue.register_handler(JobType.INCREMENTAL_INDEX.value, handle_incremental_index)
        _job_queue.register_handler(JobType.PR_ANALYSIS.value, handle_pr_analysis)
        _job_queue.register_handler(JobType.EXPLAIN_COMMITS.value, handle_explain_commits)
    return _job_queue


def _persisted_job_data(job: AnalysisJob) -> dict[str, Any]:
    payload = dict(job.payload or {})
    payload.update({
        "job_id": job.id,
        "job_type": job.job_type.value,
        "repository_id": job.repository_id,
        "commit_sha": job.commit_sha,
        "pr_id": job.pr_id,
    })
    return payload


async def requeue_pending_jobs(queue: JobQueue | None = None) -> int:
    """Dispatch queued work fairly across repositories and recover expired running leases."""
    now = datetime.now(timezone.utc)
    expired = or_(AnalysisJob.lease_until.is_(None), AnalysisJob.lease_until <= now)
    pending: list[dict] = []
    active_ids: set[str] = set()

    async with get_session() as session:
        stale_cutoff = now - timedelta(seconds=STALE_JOB_SECONDS)
        stale = await session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.status == JobStatus.QUEUED,
                AnalysisJob.created_at < stale_cutoff,
                AnalysisJob.attempt >= 1,
            )
            .values(
                status=JobStatus.FAILED,
                lease_until=None,
                error_message="Stale queued job expired (worker restart lost the queue)",
                completed_at=now,
                updated_at=now,
            )
        )

        retried = await session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.status == JobStatus.RUNNING,
                expired,
                AnalysisJob.attempt < AnalysisJob.max_attempts,
                AnalysisJob.cancelled_at.is_(None),
            )
            .values(
                status=JobStatus.QUEUED,
                started_at=None,
                lease_until=None,
                worker_id=None,
                next_retry_at=None,
                error_message="Worker lease expired; retrying",
                updated_at=now,
            )
        )
        exhausted = await session.execute(
            update(AnalysisJob)
            .where(
                AnalysisJob.status == JobStatus.RUNNING,
                expired,
                AnalysisJob.attempt >= AnalysisJob.max_attempts,
            )
            .values(
                status=JobStatus.FAILED,
                lease_until=None,
                worker_id=None,
                error_message="Worker lease expired after the final attempt",
                completed_at=now,
                updated_at=now,
            )
        )
        active_ids = set(
            (
                await session.execute(
                    select(AnalysisJob.id).where(AnalysisJob.status == JobStatus.RUNNING)
                )
            ).scalars()
        )
        branch_name = AnalysisJob.payload["branch_name"].as_string()
        dispatch_priority = case(
            (AnalysisJob.job_type == JobType.INITIAL_INGESTION, 0),
            (AnalysisJob.job_type == JobType.PR_ANALYSIS, 1),
            (branch_name == Repository.selected_branch, 2),
            (branch_name == Repository.default_branch, 3),
            (branch_name == Repository.production_branch, 4),
            (branch_name == Repository.security_review_branch, 5),
            (AnalysisJob.job_type == JobType.EXPLAIN_COMMITS, 7),
            else_=6,
        )
        rows = (
            await session.execute(
                select(AnalysisJob, dispatch_priority.label("dispatch_priority"))
                .join(Repository, Repository.id == AnalysisJob.repository_id)
                .where(
                    AnalysisJob.status == JobStatus.QUEUED,
                    AnalysisJob.cancelled_at.is_(None),
                    or_(AnalysisJob.next_retry_at.is_(None), AnalysisJob.next_retry_at <= now),
                )
                .order_by(dispatch_priority, AnalysisJob.created_at.asc())
                .limit(max(PENDING_DISPATCH_LIMIT * 4, 80))
            )
        ).all()

        # Fairly interleave non-interactive jobs across repositories while always keeping priority 0/1 first.
        high_prio: list[dict] = []
        by_repo: dict[str, list[dict]] = {}
        repo_order: list[str] = []
        for job, priority in rows:
            job_data = _persisted_job_data(job)
            job_data["_dispatch_priority"] = int(priority)
            if int(priority) <= 1:
                high_prio.append(job_data)
            else:
                bucket = by_repo.setdefault(job.repository_id, [])
                if not bucket:
                    repo_order.append(job.repository_id)
                bucket.append(job_data)

        interleaved: list[dict] = []
        while repo_order and len(high_prio) + len(interleaved) < max(PENDING_DISPATCH_LIMIT, len(high_prio) + PENDING_DISPATCH_LIMIT):
            next_round: list[str] = []
            for rid in repo_order:
                bucket = by_repo[rid]
                if bucket:
                    interleaved.append(bucket.pop(0))
                    if bucket:
                        next_round.append(rid)
            repo_order = next_round

        pending = high_prio + interleaved
        await session.commit()

    queue = queue or get_job_queue()
    for job_data in pending:
        await queue.enqueue(job_data)

    try:
        EphemeralWorkspaceManager().cleanup_stale(active_job_ids=active_ids)
    except Exception as exc:
        logger.debug("stale_workspace_cleanup_skipped", error=str(exc))

    if retried.rowcount or exhausted.rowcount or pending or stale.rowcount:
        logger.info(
            "pending_jobs_requeued",
            count=len(pending),
            leases_recovered=retried.rowcount,
            leases_exhausted=exhausted.rowcount,
            stale_expired=stale.rowcount,
        )
    return len(pending)


async def cancel_repository_jobs(
    repository_id: str | None = None,
    *,
    reason: str = "Cancelled because repository was removed",
) -> int:
    """Cancel active and queued jobs for one repository or all repositories."""
    queue = get_job_queue()
    await queue.cancel_active_for_repo(repository_id)
    now = datetime.now(timezone.utc)
    async with get_session() as session:
        query = update(AnalysisJob).where(
            AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
        )
        if repository_id is not None:
            query = query.where(AnalysisJob.repository_id == repository_id)
        res = await session.execute(
            query.values(
                status=JobStatus.CANCELLED,
                cancelled_at=now,
                completed_at=now,
                lease_until=None,
                error_message=reason,
                updated_at=now,
            )
        )
        await session.commit()
        return int(res.rowcount or 0)


async def recover_expired_jobs(queue: JobQueue | None = None) -> int:
    """Compatibility entry point for callers that only need lease recovery."""
    return await requeue_pending_jobs(queue)


async def _set_job_progress(
    job_id: str,
    progress: float,
    *,
    stage: str | None = None,
    stages: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Publish real persisted progress, stage details, and telemetry."""
    try:
        now = datetime.now(timezone.utc)
        async with get_session() as session:
            job = (
                await session.execute(select(AnalysisJob).where(AnalysisJob.id == job_id))
            ).scalar_one_or_none()
            if not job:
                return
            data = dict(job.result_data or {})
            if stage is not None:
                data["stage"] = stage
            if stages is not None:
                data["stages"] = stages
            if metrics is not None:
                merged = dict(data.get("metrics") or {})
                merged.update(metrics)
                data["metrics"] = merged
            if extra is not None:
                data.update(extra)
            await session.execute(
                update(AnalysisJob)
                .where(AnalysisJob.id == job_id)
                .values(progress=progress, result_data=data, updated_at=now)
            )
            await session.commit()
    except Exception as e:
        logger.debug("job_progress_write_failed", job_id=job_id, error=str(e))


# ── Job handlers ────────────────────────────────────────────


async def _record_commit_history(
    mirror: GitMirror,
    repo_id: str,
    branch_name: str | None = None,
    limit: int | None = None,
) -> int:
    """Compatibility wrapper around canonical, branch-linked history persistence."""
    from prism.worker.branches import record_branch_history

    selected = branch_name or await mirror.get_default_branch()
    if not selected:
        raise ValueError("No default branch was discovered")
    return await record_branch_history(
        mirror,
        repo_id,
        selected,
        limit=limit,
    )


async def _schedule_commit_explanations(repo_id: str) -> None:
    """Queue the plain-English pass, unless one is already queued or running."""
    try:
        async with get_session() as session:
            active = await session.execute(
                select(AnalysisJob).where(
                    AnalysisJob.repository_id == repo_id,
                    AnalysisJob.job_type == JobType.EXPLAIN_COMMITS,
                    AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
                )
            )
            if active.scalar_one_or_none():
                return
        await create_and_enqueue_job(repo_id, JobType.EXPLAIN_COMMITS)
    except Exception as e:
        logger.warning("explain_schedule_failed", repo_id=repo_id, error=str(e))


async def _record_mirror_storage(
    mirror: GitMirror,
    repo_id: str,
    *,
    force: bool = False,
) -> None:
    interval = max(0, getattr(get_settings(), "mirror_size_measurement_interval_seconds", 21600))
    if not force and interval:
        async with get_session() as session:
            measured_at = (
                await session.execute(
                    select(Repository.mirror_size_measured_at).where(Repository.id == repo_id)
                )
            ).scalar_one_or_none()
        if measured_at is not None and (
            datetime.now(timezone.utc) - _as_utc(measured_at)
        ).total_seconds() < interval:
            return
    try:
        measured = await mirror.measure_mirror_storage()
        async with get_session() as session:
            await session.execute(
                update(Repository)
                .where(Repository.id == repo_id)
                .values(
                    mirror_size_bytes=measured.byte_count,
                    mirror_size_measured_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()
    except Exception as exc:
        logger.warning("mirror_size_measurement_failed", repo_id=repo_id, error=str(exc))


async def _record_branch_failure(
    repo_id: str,
    branch_name: str,
    error: str,
    commit_sha: str | None = None,
) -> None:
    async with get_session() as session:
        query = update(Branch).where(
            Branch.repository_id == repo_id,
            Branch.name == branch_name,
        )
        if commit_sha:
            query = query.where(Branch.head_commit_sha == commit_sha)
        failed = await session.execute(query.values(
            sync_status=BranchSyncStatus.FAILED,
            analysis_error=error,
        ))
        await session.commit()
        if commit_sha and failed.rowcount != 1:
            logger.info(
                "branch_failure_not_current",
                repo_id=repo_id,
                branch=branch_name,
                commit=commit_sha[:12],
            )


def _partial_ingestion_error(result: dict[str, Any]) -> JobExecutionError:
    failures = result.get("failed_branches") or []
    names = sorted({name for failure in failures for name in failure.get("branches", [])})
    summary = ", ".join(names[:5]) or "unknown branches"
    if len(names) > 5:
        summary += f" and {len(names) - 5} more"
    return JobExecutionError(
        f"Ingestion completed with {len(failures)} branch failure(s): {summary}",
        result,
    )


def _build_initial_stages() -> list[dict[str, Any]]:
    """Build the initial stage template with all tracking fields."""
    return [
        {
            "key": "git_mirror",
            "name": "Creating persistent Git mirror",
            "status": "queued",
            "operation": "Waiting to clone or refresh repository mirror",
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "processed": None,
            "total": None,
            "throughput_per_sec": None,
            "error": None,
        },
        {
            "key": "structure_analysis",
            "name": "Analyzing repository structure",
            "status": "queued",
            "operation": "Waiting for branch discovery and repository layout scan",
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "processed": None,
            "total": None,
            "throughput_per_sec": None,
            "error": None,
        },
        {
            "key": "file_symbol_indexing",
            "name": "Indexing files and symbols",
            "status": "queued",
            "operation": "Waiting for Tree-sitter parsing and symbol extraction",
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "processed": None,
            "total": None,
            "throughput_per_sec": None,
            "error": None,
        },
        {
            "key": "relationship_extraction",
            "name": "Extracting call relationships",
            "status": "queued",
            "operation": "Waiting to resolve imports, calls, and inheritance",
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "processed": None,
            "total": None,
            "throughput_per_sec": None,
            "error": None,
        },
        {
            "key": "repository_overview",
            "name": "Building repository overview",
            "status": "queued",
            "operation": "Waiting for architectural summary synthesis",
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "processed": None,
            "total": None,
            "throughput_per_sec": None,
            "error": None,
        },
    ]


def _stage_update(
    stages: list[dict[str, Any]],
    key: str,
    *,
    status: str | None = None,
    operation: str | None = None,
    started_at: str | None = None,
    completed_at: str | None = None,
    duration_ms: int | None = None,
    processed: int | None = None,
    total: int | None = None,
    error: str | None = None,
) -> list[dict[str, Any]]:
    """Update a stage with metadata including status, timing, and progress."""
    for item in stages:
        if item["key"] != key:
            continue
        if status is not None:
            item["status"] = status
        if operation is not None:
            item["operation"] = operation
        if started_at is not None:
            item["started_at"] = started_at
        if completed_at is not None:
            item["completed_at"] = completed_at
        if duration_ms is not None:
            item["duration_ms"] = duration_ms
        if processed is not None:
            item["processed"] = processed
        if total is not None:
            item["total"] = total
        if error is not None:
            item["error"] = error
        # Calculate throughput if we have timing and progress
        if duration_ms is not None and processed is not None and processed > 0 and duration_ms > 0:
            item["throughput_per_sec"] = round((processed / (duration_ms / 1000.0)), 2)
        break
    return [dict(s) for s in stages]


async def _synthesize_repository_overview(
    session_repo: Repository,
    structure: Any,
    snapshots: list[dict],
    llm_status: dict[str, Any],
) -> dict[str, Any]:
    """Build a deterministic, verifiable overview from indexed repository data."""
    total_files = sum(s.get("files_indexed", 0) for s in snapshots[:1]) or len(getattr(structure, "file_paths", []))
    total_symbols = sum(s.get("symbols_indexed", 0) for s in snapshots[:1])
    total_rels = sum(s.get("relationships_indexed", 0) for s in snapshots[:1])
    langs = dict(getattr(structure, "languages", {}) or {})
    top_langs = sorted(langs.items(), key=lambda item: item[1], reverse=True)
    folders = list(getattr(structure, "folders", []) or [])
    top_modules = sorted({f.split("/", 1)[0] for f in folders if "/" not in f or f.split("/", 1)[0]})[:12]
    entry_points = list(getattr(structure, "entry_points", []) or [])[:12]
    manifests = list(getattr(structure, "manifest_files", []) or [])[:12]
    lang_desc = ", ".join(f"{lang} ({cnt})" for lang, cnt in top_langs[:5]) or "multiple file types"

    top_rel_flows: list[dict[str, Any]] = []
    module_counts: dict[str, int] = {}
    if snapshots:
        iv_id = snapshots[0]["index_version_id"]
        async with get_session() as session:
            from prism.models import FileEntry, Relationship

            for (path,) in (
                await session.execute(select(FileEntry.path).where(FileEntry.index_version_id == iv_id))
            ).all():
                mod = path.split("/", 1)[0] if "/" in path else "(root)"
                module_counts[mod] = module_counts.get(mod, 0) + 1
            rel_rows = (
                await session.execute(
                    select(
                        Relationship.source_file_path,
                        Relationship.target_file_path,
                        Relationship.target_symbol_name,
                        Relationship.relation_type,
                    )
                    .where(
                        Relationship.index_version_id == iv_id,
                        Relationship.target_file_path.is_not(None),
                    )
                    .limit(20)
                )
            ).all()
            for src_f, tgt_f, tgt_sym, rel_type in rel_rows:
                top_rel_flows.append({
                    "source": src_f,
                    "target": tgt_f or tgt_sym,
                    "type": rel_type.value if hasattr(rel_type, "value") else str(rel_type),
                })

    modules_summary = [
        {"name": name, "file_count": count}
        for name, count in sorted(module_counts.items(), key=lambda x: x[1], reverse=True)[:10]
    ] or [{"name": m, "file_count": 0} for m in top_modules[:10]]

    summary = (
        f"{session_repo.full_name} spans {total_files} indexed file(s) ({lang_desc}) "
        f"with {total_symbols} symbol(s) and {total_rels} extracted relationship(s)."
    )
    if not total_symbols and total_files:
        summary += " Structural inventory is available, though symbol coverage is incomplete."

    return {
        "summary": summary,
        "languages": dict(top_langs),
        "modules": modules_summary,
        "entry_points": entry_points,
        "manifests": manifests,
        "internal_dependencies": top_rel_flows[:12],
        "ai_enrichment_status": "queued" if llm_status.get("llm_available") else "deterministic_only",
        "llm_available": bool(llm_status.get("llm_available")),
    }


async def handle_initial_ingestion(job_data: dict) -> dict[str, Any]:
    """Run the 5-stage observable ingestion pipeline without blocking on AI or massive commit histories."""
    from prism.llm.provider import resolve_provider_selection
    from prism.worker.branches import (
        analyze_snapshot,
        persist_branch_discovery,
        persist_commit_changes,
        record_branch_history,
    )

    repo_id = job_data["repository_id"]
    job_id = job_data["job_id"]
    worker_id = job_data.get("_worker_id") or "worker"
    queue_wait_ms = job_data.get("queue_wait_ms")
    attempt = job_data.get("attempt", 1)
    settings = get_settings()
    overall_start = time.monotonic()
    stages = _build_initial_stages()
    metrics: dict[str, Any] = {
        "worker_id": worker_id,
        "queue_wait_ms": queue_wait_ms,
        "retry_count": max(0, int(attempt) - 1),
    }
    logger.info(
        "starting_initial_ingestion",
        repo_id=repo_id,
        job_id=job_id,
        worker_id=worker_id,
        attempt=attempt,
        queue_wait_ms=queue_wait_ms,
    )

    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        repo_full_name = repo.full_name
        url = repo.url
        mirror_path = repo.mirror_path
        repo.sync_state = "syncing"
        await session.commit()

    # ── Stage A: Persistent Git mirror ──
    stage_a_t0 = time.monotonic()
    stage_a_started = datetime.now(timezone.utc).isoformat()
    _stage_update(
        stages,
        "git_mirror",
        status="running",
        operation="Cloning or fetching persistent Git mirror",
        started_at=stage_a_started,
    )
    await _set_job_progress(job_id, 5.0, stage="cloning", stages=stages, metrics=metrics)

    mirror = GitMirror(repo_id, url, Path(mirror_path) if mirror_path else None)
    try:
        await mirror.fetch()
    except Exception as exc:
        _stage_update(
            stages,
            "git_mirror",
            status="failed",
            operation="Git mirror acquisition failed",
            completed_at=datetime.now(timezone.utc).isoformat(),
            duration_ms=round((time.monotonic() - stage_a_t0) * 1000),
            error=str(exc),
        )
        await _set_job_progress(job_id, 5.0, stage="cloning", stages=stages, metrics=metrics)
        raise

    discovery, _ = await persist_branch_discovery(mirror, repo_id)
    if not discovery.branches:
        _stage_update(
            stages,
            "git_mirror",
            status="failed",
            operation="No accessible branches found",
            completed_at=datetime.now(timezone.utc).isoformat(),
            duration_ms=round((time.monotonic() - stage_a_t0) * 1000),
            error="No accessible remote branches were discovered",
        )
        await _set_job_progress(job_id, 10.0, stage="discovering", stages=stages, metrics=metrics)
        raise ValueError("No accessible remote branches were discovered")

    git_acquire_ms = round((time.monotonic() - stage_a_t0) * 1000)
    metrics["git_acquire_ms"] = git_acquire_ms
    _stage_update(
        stages,
        "git_mirror",
        status="completed",
        operation=f"Discovered {len(discovery.branches)} branch(es)",
        completed_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=git_acquire_ms,
        processed=len(discovery.branches),
        total=len(discovery.branches),
    )

    async with get_session() as session:
        repo = (await session.execute(select(Repository).where(Repository.id == repo_id))).scalar_one()
        repo.mirror_path = str(mirror.mirror_path)
        discovered_names = {branch.name for branch in discovery.branches}
        if repo.selected_branch not in discovered_names:
            repo.selected_branch = discovery.default_branch or discovery.branches[0].name
        await session.commit()
    await _record_mirror_storage(mirror, repo_id, force=True)

    # ── Stage B: Repository structure & bounded branch history ──
    stage_b_t0 = time.monotonic()
    _stage_update(
        stages,
        "structure_analysis",
        status="running",
        operation="Scanning folders, languages, entry points, and branch history",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    await _set_job_progress(job_id, 15.0, stage="discovering", stages=stages, metrics=metrics)

    total_branches = len(discovery.branches)
    failures: list[dict] = [
        {
            "branches": [error.split(":", 1)[0]],
            "commit_sha": None,
            "stage": "discovery",
            "error": error,
        }
        for error in discovery.errors
        if ":" in error
    ]
    branch_names = [remote.name for remote in discovery.branches]
    process_all = settings.sync_interval_seconds <= 0
    if process_all:
        active_names = branch_names
    else:
        active_names = list(dict.fromkeys(
            name
            for name in (
                repo.selected_branch,
                repo.default_branch,
                repo.production_branch,
                repo.security_review_branch,
            )
            if name in discovered_names
        ))[:settings.initial_ingestion_branch_limit]
    active_name_set = set(active_names)
    deferred_names = [name for name in branch_names if name not in active_name_set]
    active_branches = [
        remote for remote in discovery.branches if remote.name in active_name_set
    ]

    selected_ref = next(
        (b for b in active_branches if b.name == repo.selected_branch),
        active_branches[0],
    )
    structure = await mirror.analyze_structure(selected_ref.head_sha)
    metrics["files_discovered"] = len(structure.file_paths)
    metrics["skipped_ignored_files"] = structure.skipped_ignored_files
    metrics["skipped_large_or_binary_files"] = structure.skipped_large_or_binary_files

    ready_by_head: dict[str, list[str]] = {}
    history_limit = 500
    for index, remote in enumerate(active_branches, start=1):
        _stage_update(
            stages,
            "structure_analysis",
            status="running",
            operation=f"Hydrating branch history ({remote.name})",
            processed=index - 1,
            total=len(active_branches),
        )
        await _set_job_progress(
            job_id,
            15 + round((index - 1) / max(1, len(active_branches)) * 25, 1),
            stage="history",
            stages=stages,
            metrics=metrics,
        )
        try:
            await record_branch_history(mirror, repo_id, remote.name, limit=history_limit)
            ready_by_head.setdefault(remote.head_sha, []).append(remote.name)
        except Exception as exc:
            logger.error("branch_history_failed", repo_id=repo_id, branch=remote.name, error=str(exc))
            failures.append({
                "branches": [remote.name],
                "commit_sha": remote.head_sha,
                "stage": "history",
                "error": str(exc),
            })
            await _record_branch_failure(repo_id, remote.name, str(exc), remote.head_sha)

    structure_ms = round((time.monotonic() - stage_b_t0) * 1000)
    metrics["structure_ms"] = structure_ms
    _stage_update(
        stages,
        "structure_analysis",
        status="completed" if not failures else "partially_completed",
        operation=f"Detected {len(structure.file_paths)} file(s) across {len(structure.folders)} folder(s)",
        completed_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=structure_ms,
        processed=len(active_branches),
        total=len(active_branches),
    )

    # ── Stage C & D: File/symbol indexing & relationship extraction ──
    stage_cd_t0 = time.monotonic()
    eligible_files = len([p for p in structure.file_paths if detect_language(p) is not None]) if "detect_language" in globals() else len(structure.file_paths)
    _stage_update(
        stages,
        "file_symbol_indexing",
        status="running",
        operation="Parsing files and extracting symbols with Tree-sitter",
        started_at=datetime.now(timezone.utc).isoformat(),
        processed=0,
        total=eligible_files,
    )
    _stage_update(
        stages,
        "relationship_extraction",
        status="running",
        operation="Resolving imports, function calls, and module dependencies",
        started_at=datetime.now(timezone.utc).isoformat(),
        processed=0,
        total=max(1, len(ready_by_head)),
    )
    await _set_job_progress(job_id, 45.0, stage="indexing", stages=stages, metrics=metrics)

    snapshots: list[dict] = []
    snapshot_ids: set[str] = set()
    total_heads = len(ready_by_head)
    for index, (sha, bnames) in enumerate(ready_by_head.items(), start=1):
        try:
            await persist_commit_changes(mirror, repo_id, sha)
        except Exception as exc:
            logger.error("commit_changes_failed", repo_id=repo_id, commit=sha, error=str(exc))
            for branch_name in bnames:
                failures.append({
                    "branches": [branch_name],
                    "commit_sha": sha,
                    "stage": "commit_changes",
                    "error": str(exc),
                })
                await _record_branch_failure(repo_id, branch_name, str(exc), sha)
        else:
            for branch_name in bnames:
                try:
                    snapshot = await analyze_snapshot(
                        mirror,
                        repo_id,
                        sha,
                        branch_name=branch_name,
                    )
                    if snapshot["index_version_id"] not in snapshot_ids:
                        snapshots.append(snapshot)
                        snapshot_ids.add(snapshot["index_version_id"])
                    if snapshot.get("status") == IndexStatus.PARTIAL.value:
                        failures.append({
                            "branches": [branch_name],
                            "commit_sha": sha,
                            "stage": "analysis",
                            "status": IndexStatus.PARTIAL.value,
                            "error": "; ".join(snapshot.get("errors") or []) or "Partial snapshot",
                        })
                except Exception as exc:
                    logger.error("branch_analysis_failed", repo_id=repo_id, branch=branch_name, error=str(exc))
                    failures.append({
                        "branches": [branch_name],
                        "commit_sha": sha,
                        "stage": "analysis",
                        "error": str(exc),
                    })
                    await _record_branch_failure(repo_id, branch_name, str(exc), sha)
        await _set_job_progress(
            job_id,
            45 + round(index / max(1, total_heads) * 40, 1),
            stage="indexing",
            stages=stages,
            metrics=metrics,
        )

    index_ms = round((time.monotonic() - stage_cd_t0) * 1000)
    files_parsed = sum(s.get("files_indexed", 0) for s in snapshots[:1])
    symbols_extracted = sum(s.get("symbols_indexed", 0) for s in snapshots[:1])
    relationships_extracted = sum(s.get("relationships_indexed", 0) for s in snapshots[:1])
    metrics["index_ms"] = index_ms
    metrics["files_parsed"] = files_parsed
    metrics["symbols_extracted"] = symbols_extracted
    metrics["relationships_extracted"] = relationships_extracted
    cd_done_at = datetime.now(timezone.utc).isoformat()
    _stage_update(
        stages,
        "file_symbol_indexing",
        status="partially_completed" if failures else "completed",
        operation=f"Indexed {files_parsed} file(s), extracted {symbols_extracted} symbol(s)",
        completed_at=cd_done_at,
        duration_ms=index_ms,
        processed=files_parsed,
        total=max(files_parsed, eligible_files),
    )
    _stage_update(
        stages,
        "relationship_extraction",
        status="partially_completed" if failures else "completed",
        operation=f"Extracted {relationships_extracted} relationship(s)",
        completed_at=cd_done_at,
        duration_ms=index_ms,
        processed=relationships_extracted,
        total=relationships_extracted,
    )

    # ── Stage E: Deterministic repository overview (non-blocking w.r.t. LLM) ──
    stage_e_t0 = time.monotonic()
    _stage_update(
        stages,
        "repository_overview",
        status="running",
        operation="Synthesizing architectural overview from indexed symbols and dependencies",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    await _set_job_progress(job_id, 90.0, stage="finishing", stages=stages, metrics=metrics)

    llm_selection = await resolve_provider_selection()
    llm_status = llm_selection.to_status_dict()
    repository_overview = await _synthesize_repository_overview(repo, structure, snapshots, llm_status)
    await _schedule_commit_explanations(repo_id)

    async with get_session() as session:
        canonical_commits = (
            await session.execute(
                select(func.count(Commit.id)).where(Commit.repository_id == repo_id)
            )
        ).scalar() or 0
        await session.execute(
            update(Repository)
            .where(Repository.id == repo_id)
            .values(
                sync_state="partially_available" if failures else "ready",
                sync_error="; ".join(f["error"] for f in failures[:3]) if failures else None,
            )
        )
        await session.commit()

    overview_ms = round((time.monotonic() - stage_e_t0) * 1000)
    total_duration_ms = round((time.monotonic() - overall_start) * 1000)
    metrics["overview_ms"] = overview_ms
    metrics["total_duration_ms"] = total_duration_ms
    _stage_update(
        stages,
        "repository_overview",
        status="completed",
        operation="Repository overview generated cleanly",
        completed_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=overview_ms,
        processed=1,
        total=1,
    )

    result = {
        "stage": "completed" if not failures else "partial",
        "stages": stages,
        "metrics": metrics,
        "llm_status": llm_status,
        "repository_overview": repository_overview,
        "branches_discovered": total_branches,
        "branches_processed": len(active_branches),
        "branches_deferred": len(deferred_names),
        "deferred_branch_names": deferred_names[:50],
        "deferred_branches_truncated": len(deferred_names) > 50,
        "commits_indexed": canonical_commits,
        "snapshots": snapshots,
        "failed_branches": failures,
        "default_branch": discovery.default_branch,
        "discovery_errors": discovery.errors,
    }
    if failures:
        logger.error(
            "initial_ingestion_partial",
            repo_id=repo_id,
            job_id=job_id,
            worker_id=worker_id,
            branches=total_branches,
            processed=len(active_branches),
            deferred=len(deferred_names),
            snapshots=len(snapshots),
            failures=len(failures),
            total_duration_ms=total_duration_ms,
        )
        raise _partial_ingestion_error(result)

    await _set_job_progress(job_id, 100.0, stage="completed", stages=stages, metrics=metrics, extra=result)
    logger.info(
        "initial_ingestion_complete",
        repo_id=repo_id,
        job_id=job_id,
        worker_id=worker_id,
        branches=total_branches,
        processed=len(active_branches),
        deferred=len(deferred_names),
        snapshots=len(snapshots),
        symbols=symbols_extracted,
        relationships=relationships_extracted,
        total_duration_ms=total_duration_ms,
    )
    return result


async def handle_incremental_index(job_data: dict) -> dict[str, Any]:
    """Refresh one branch and analyze its exact head without recloning the repository."""
    repo_id = job_data["repository_id"]
    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        url = repo.url
        mirror_path = repo.mirror_path
        default_branch = repo.default_branch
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
            "incremental_index_waiting_for_initial_ingestion",
            repo_id=repo_id,
            job_id=job_data["job_id"],
            initial_job_id=active_initial,
        )
        return {
            "skipped": True,
            "reason": "initial_ingestion_active",
            "initial_job_id": active_initial,
        }

    # Fetch and discovery must be inside the same-branch fence. Otherwise an
    # older job can persist an older ref after a newer job has already linked
    # and analyzed its head. Different branches retain normal worker parallelism.
    branch_hint = job_data.get("branch_name") or default_branch or "<default>"
    async with _serialize_incremental_branch(repo_id, branch_hint):
        return await _handle_incremental_index_locked(
            job_data,
            url=url,
            mirror_path=mirror_path,
            default_branch=default_branch,
        )


async def _handle_incremental_index_locked(
    job_data: dict[str, Any],
    *,
    url: str,
    mirror_path: str | None,
    default_branch: str | None,
) -> dict[str, Any]:
    from prism.worker.branches import (
        analyze_snapshot,
        persist_branch_discovery,
        persist_commit_changes,
        record_branch_history,
    )

    repo_id = job_data["repository_id"]
    job_id = job_data["job_id"]
    logger.info(
        "starting_incremental_index",
        repo_id=repo_id,
        branch=job_data.get("branch_name"),
        commit=job_data.get("commit_sha"),
    )

    mirror = GitMirror(repo_id, url, Path(mirror_path) if mirror_path else None)
    branch_name = job_data.get("branch_name") or default_branch
    await _set_job_progress(job_id, 10.0, stage="fetching")
    await mirror.fetch(branches=[branch_name] if branch_name else None)
    await _record_mirror_storage(mirror, repo_id)
    if branch_name:
        discovery, _ = await persist_branch_discovery(
            mirror,
            repo_id,
            only_branch=branch_name,
        )
    else:
        discovery, _ = await persist_branch_discovery(mirror, repo_id)
        branch_name = discovery.default_branch
    if not branch_name:
        raise ValueError("No branch was selected for incremental analysis")
    remote = next((branch for branch in discovery.branches if branch.name == branch_name), None)
    if not remote:
        raise ValueError(f"Branch {branch_name} is not accessible")
    requested_sha = job_data.get("commit_sha")
    stale_request = bool(requested_sha and requested_sha != remote.head_sha)
    if stale_request:
        logger.info(
            "incremental_head_changed",
            repo_id=repo_id,
            branch=branch_name,
            requested=requested_sha[:12],
            current=remote.head_sha[:12],
        )

    await _set_job_progress(job_id, 25.0, stage="history")
    await record_branch_history(
        mirror,
        repo_id,
        branch_name,
        incremental=True,
        previous_head_sha=job_data.get("previous_head_sha"),
    )
    await persist_commit_changes(mirror, repo_id, remote.head_sha)
    await _set_job_progress(job_id, 55.0, stage="indexing")
    snapshot = await analyze_snapshot(
        mirror,
        repo_id,
        remote.head_sha,
        branch_name=branch_name,
    )
    await _set_job_progress(job_id, 90.0, stage="finishing")
    await _schedule_commit_explanations(repo_id)
    result = {
        **snapshot,
        "branch_name": branch_name,
        "requested_commit_sha": requested_sha,
        "followed_force_push": stale_request,
        "discovery_errors": discovery.errors,
    }
    if snapshot.get("status") == IndexStatus.PARTIAL.value:
        logger.warning(
            "incremental_snapshot_partial",
            repo_id=repo_id,
            branch=branch_name,
            commit=remote.head_sha[:12],
            errors=len(snapshot.get("errors") or []),
        )
    return result


async def handle_pr_analysis(job_data: dict) -> dict[str, Any]:
    """Analyze and atomically persist a PR report, findings, and evidence."""
    repo_id = job_data["repository_id"]
    pr_id = job_data.get("pr_id")
    base_sha = job_data["base_sha"]
    head_sha = job_data["head_sha"]
    pr_info = job_data.get("pr_info") or {}
    if not pr_id:
        raise ValueError("PR analysis requires a persisted pull request")

    logger.info("starting_pr_analysis", repo_id=repo_id, base=base_sha[:12], head=head_sha[:12])

    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        url = repo.url
        mirror_path = repo.mirror_path
        scanner_rows = (
            await session.execute(
                select(ScannerResult).where(
                    ScannerResult.repository_id == repo_id,
                    ScannerResult.commit_sha == head_sha,
                )
            )
        ).scalars().all()
        repository_policy = (
            await session.execute(
                select(Policy)
                .where(Policy.repository_id == repo_id, Policy.is_default == True)
                .order_by(Policy.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if repository_policy is None:
            repository_policy = (
                await session.execute(
                    select(Policy)
                    .where(Policy.repository_id.is_(None), Policy.is_default == True)
                    .order_by(Policy.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        require_scanner_results = bool(
            repository_policy and repository_policy.require_scanner_results
        )

    mirror = GitMirror(repo_id, url, Path(mirror_path) if mirror_path else None)
    await mirror.fetch()

    review_engine = ReviewEngine(
        mirror,
        CodeIndexer(),
        require_scanner_results=require_scanner_results,
    )
    ctx = await review_engine.gather_context(base_sha, head_sha)
    ctx.scanner_results = [
        {
            "scanner_type": row.scanner_type.value,
            "status": row.status,
            "summary": row.summary or {},
        }
        for row in scanner_rows
    ]
    report = await review_engine.generate_report(ctx, pr_info)

    # One transaction is the durability boundary: a report can never become
    # visible without the findings and evidence used to justify its state.
    async with get_session() as session:
        pr = (
            await session.execute(
                select(PullRequest)
                .where(PullRequest.id == pr_id, PullRequest.repository_id == repo_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not pr:
            raise ValueError(f"Pull request {pr_id} not found in repository {repo_id}")

        branch_context = (
            job_data.get("branch_name")
            or pr_info.get("head_branch")
            or pr.head_branch
            or None
        )
        branch = None
        if branch_context:
            branch = (
                await session.execute(
                    select(Branch)
                    .where(
                        Branch.repository_id == repo_id,
                        Branch.name == branch_context,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
        is_stale = (
            pr.head_sha.lower() != head_sha.lower()
            or pr.base_sha.lower() != base_sha.lower()
            or bool(branch and branch.head_commit_sha and branch.head_commit_sha.lower() != head_sha.lower())
        )

        previous_reports = (
            await session.execute(
                select(ReviewReport).where(ReviewReport.pull_request_id == pr.id)
            )
        ).scalars().all()
        for previous in previous_reports:
            if (
                previous.commit_sha.lower() != pr.head_sha.lower()
                or previous.base_sha.lower() != pr.base_sha.lower()
            ):
                previous.is_stale = True

        index_version = (
            await session.execute(
                select(IndexVersion)
                .where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha == head_sha,
                    IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
                )
                .order_by(IndexVersion.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        technical_evidence = dict(report.get("technical_evidence") or {})
        technical_evidence["branch_context"] = {
            "name": branch_context,
            "head_commit_sha": pr.head_sha,
            "analyzed_commit_sha": head_sha,
            "is_current": not is_stale,
        }
        report["technical_evidence"] = technical_evidence
        report["is_stale"] = is_stale

        review_record = ReviewReport(
            pull_request_id=pr.id,
            repository_id=repo_id,
            commit_sha=head_sha,
            base_sha=base_sha,
            review_state=ReviewState(report["review_state"]),
            change_summary=report["change_summary"],
            functional_purpose=report.get("functional_purpose"),
            affected_components=report.get("affected_components", []),
            potential_security_impacts=report.get("potential_security_impacts", []),
            executive_summary=report.get("executive_summary", {}),
            technical_evidence=technical_evidence,
            uncertainty=report.get("uncertainty"),
            analysis_coverage=report.get("analysis_coverage", {}),
            recommended_action=report.get("recommended_action"),
            required_checks=report.get("required_checks", []),
            llm_model=report.get("llm_model"),
            index_version_id=index_version.id if index_version else None,
            is_stale=is_stale,
        )
        session.add(review_record)
        await session.flush()

        for item in report.get("findings") or []:
            line_range = list(item.get("line_range") or [])
            description = str(item.get("description") or "")
            if item.get("_note"):
                description += f"\n\n{item['_note']}"
            finding = Finding(
                review_report_id=review_record.id,
                title=item["title"],
                description=description,
                severity=FindingSeverity(item.get("severity", "info")),
                confidence=FindingConfidence(item.get("confidence", "hypothesis")),
                file_path=item.get("file_path"),
                line_range=line_range,
                category=item.get("category"),
                rule_id=item.get("rule_id"),
                scanner_source=item.get("scanner_source", "prism"),
                is_blocking=bool(item.get("is_blocking", False)),
            )
            session.add(finding)
            await session.flush()
            for evidence in item.get("evidence") or []:
                evidence_lines = list(evidence.get("line_range") or [])
                session.add(EvidenceRef(
                    finding_id=finding.id,
                    review_report_id=review_record.id,
                    file_path=evidence.get("file_path"),
                    line_start=evidence_lines[0] if evidence_lines else None,
                    line_end=evidence_lines[1] if len(evidence_lines) > 1 else None,
                    commit_sha=evidence.get("commit_sha"),
                    code_snippet=evidence.get("code_snippet"),
                    source_type=evidence.get("source") or evidence.get("source_type") or "source",
                    description=evidence.get("description"),
                ))

        # Preserve the complete gathered context as report-level evidence, even
        # when it was not attached to an individual finding.
        for evidence in ctx.evidence:
            session.add(EvidenceRef(
                review_report_id=review_record.id,
                file_path=evidence.file_path,
                line_start=evidence.line_start,
                line_end=evidence.line_end,
                commit_sha=evidence.commit_sha,
                code_snippet=evidence.code_snippet,
                source_type=evidence.source_type,
                description=evidence.description,
            ))

        context_query = select(CommitSecurityReview).where(
            CommitSecurityReview.repository_id == repo_id,
            CommitSecurityReview.commit_sha == head_sha,
            CommitSecurityReview.analyzer_version == REVIEW_ANALYZER_VERSION,
        )
        if branch_context:
            context_query = context_query.where(
                CommitSecurityReview.branch_context == branch_context
            )
        else:
            context_query = context_query.where(
                CommitSecurityReview.branch_context.is_(None)
            )
        commit_review = (
            await session.execute(context_query.order_by(CommitSecurityReview.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        limitations = list(technical_evidence.get("limitations") or [])
        if report.get("uncertainty"):
            limitations.append(report["uncertainty"])
        context_values = {
            "branch_context": branch_context,
            "status": report["review_state"],
            "summary": report["change_summary"],
            "changed_components": report.get("affected_components", []),
            "questions": [
                {"title": item.get("title"), "description": item.get("description")}
                for item in report.get("findings") or []
            ],
            "controls": [],
            "limitations": list(dict.fromkeys(limitations)),
        }
        if commit_review is None:
            session.add(CommitSecurityReview(
                repository_id=repo_id,
                commit_sha=head_sha,
                analyzer_version=REVIEW_ANALYZER_VERSION,
                **context_values,
            ))
        else:
            for key, value in context_values.items():
                setattr(commit_review, key, value)

        # Stale work remains auditable but cannot overwrite the PR's current
        # review state after a newer head has arrived.
        if not is_stale:
            pr.review_state = report["review_state"]
        await session.commit()
        await session.refresh(review_record)
        report["report_id"] = review_record.id
        report["is_stale"] = review_record.is_stale

    logger.info(
        "pr_analysis_complete",
        repo_id=repo_id,
        state=report["review_state"],
        stale=report["is_stale"],
    )
    return report


# ── Job creation helpers ────────────────────────────────────


async def create_and_enqueue_job(
    repository_id: str,
    job_type: JobType | str,
    commit_sha: str | None = None,
    pr_id: str | None = None,
    base_sha: str | None = None,
    head_sha: str | None = None,
    pr_info: dict | None = None,
    branch_name: str | None = None,
    previous_head_sha: str | None = None,
    idempotency_key: str | None = None,
    max_attempts: int = 3,
    retry_terminal: bool = False,
) -> str:
    """Persist a complete job payload and enqueue it idempotently.

    An existing non-terminal row is dispatched again instead of being returned
    only in the database. Terminal rows stay terminal unless a caller explicitly
    asks for a fresh retry cycle.
    """
    if isinstance(job_type, str):
        job_type = JobType(job_type)
    if job_type == JobType.INCREMENTAL_INDEX and commit_sha and branch_name:
        from prism.worker.branches import ANALYZER_VERSION

        # Webhook and polling callers use different prefixes; the actual work is
        # scoped by repository/branch/SHA/analyzer and must have one durable job.
        idempotency_key = _idempotency_digest(
            "incremental",
            repository_id,
            branch_name,
            commit_sha.lower(),
            ANALYZER_VERSION,
        )
    elif idempotency_key and len(idempotency_key) > 64:
        # Keep short legacy caller keys readable, but never persist unbounded
        # webhook tuples that can exceed the idempotency column.
        idempotency_key = _idempotency_digest("caller", idempotency_key)

    payload = {
        "repository_id": repository_id,
        "commit_sha": commit_sha,
        "pr_id": pr_id,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "pr_info": pr_info or {},
        "branch_name": branch_name,
        "previous_head_sha": previous_head_sha,
    }
    candidate_id = uuid4().hex
    should_enqueue = False
    job_data: dict[str, Any] = {}

    while True:
        async with get_session() as session:
            existing = None
            if idempotency_key:
                existing = (
                    await session.execute(
                        select(AnalysisJob).where(
                            AnalysisJob.idempotency_key == idempotency_key
                        )
                    )
                ).scalar_one_or_none()
            if existing is not None:
                job_data = _persisted_job_data(existing)
                job_id = existing.id
                now = datetime.now(timezone.utc)
                if existing.status == JobStatus.QUEUED:
                    should_enqueue = True
                    await session.commit()
                    break
                if existing.status == JobStatus.RUNNING and (
                    existing.lease_until is None or _as_utc(existing.lease_until) <= now
                ):
                    changed = await session.execute(
                        update(AnalysisJob)
                        .where(
                            AnalysisJob.id == existing.id,
                            AnalysisJob.status == JobStatus.RUNNING,
                            AnalysisJob.attempt == existing.attempt,
                            or_(
                                AnalysisJob.lease_until.is_(None),
                                AnalysisJob.lease_until <= now,
                            ),
                            AnalysisJob.attempt < AnalysisJob.max_attempts,
                        )
                        .values(
                            status=JobStatus.QUEUED,
                            started_at=None,
                            lease_until=None,
                            error_message="Worker lease expired; retrying",
                            updated_at=now,
                        )
                    )
                    await session.commit()
                    if changed.rowcount == 1:
                        should_enqueue = True
                        break
                    continue
                if (
                    retry_terminal
                    and existing.job_type == JobType.INCREMENTAL_INDEX
                    and existing.status in (JobStatus.FAILED, JobStatus.COMPLETED)
                ):
                    refreshed_payload = dict(existing.payload or {})
                    refreshed_payload.update({
                        "repository_id": repository_id,
                        "commit_sha": commit_sha,
                        "branch_name": branch_name,
                        "previous_head_sha": previous_head_sha,
                    })
                    changed = await session.execute(
                        update(AnalysisJob)
                        .where(
                            AnalysisJob.id == existing.id,
                            AnalysisJob.status.in_([JobStatus.FAILED, JobStatus.COMPLETED]),
                        )
                        .values(
                            status=JobStatus.QUEUED,
                            attempt=0,
                            progress=0.0,
                            started_at=None,
                            completed_at=None,
                            lease_until=None,
                            error_message=None,
                            result_data={},
                            payload=refreshed_payload,
                            updated_at=now,
                        )
                    )
                    await session.commit()
                    if changed.rowcount == 1:
                        await session.refresh(existing)
                        job_data = _persisted_job_data(existing)
                        should_enqueue = True
                        break
                    continue
                await session.rollback()
                break

            job = AnalysisJob(
                id=candidate_id,
                repository_id=repository_id,
                job_type=job_type,
                status=JobStatus.QUEUED,
                commit_sha=commit_sha or head_sha,
                pr_id=pr_id,
                payload=payload,
                idempotency_key=idempotency_key,
                max_attempts=max_attempts,
            )
            session.add(job)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if not idempotency_key:
                    raise
                continue
            job_id = job.id
            job_data = _persisted_job_data(job)
            should_enqueue = True
            break

    if should_enqueue:
        async with get_session() as session:
            repository = (
                await session.execute(
                    select(Repository).where(Repository.id == repository_id)
                )
            ).scalar_one_or_none()
        job_data["_dispatch_priority"] = _dispatch_priority(job_data, repository)
        await get_job_queue().enqueue(job_data)
    return job_id
