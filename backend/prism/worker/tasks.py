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
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from prism.config import get_settings
from prism.core.git_mirror import GitMirror
from prism.core.indexer import CodeIndexer
from prism.core.review import ReviewEngine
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
        concurrency: int = 2,
        explain_concurrency: int = 1,
        interactive_concurrency: int = 1,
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
        self._enqueued_ids.clear()
        self._enqueued_priorities.clear()
        logger.info("worker_pool_stopped")

    async def _recovery_loop(self) -> None:
        interval = max(1.0, min(30.0, get_settings().job_timeout_seconds / 3))
        while self._running:
            await asyncio.sleep(interval)
            try:
                await requeue_pending_jobs(self)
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
        while self._running:
            try:
                priority, _, job_data = await asyncio.wait_for(queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue

            job_id = job_data.get("job_id", "")
            if self._enqueued_priorities.get(job_id) != priority:
                queue.task_done()
                continue
            self._enqueued_ids.discard(job_id)
            self._enqueued_priorities.pop(job_id, None)
            try:
                try:
                    claimed = await self._claim_job(job_id)
                except Exception as exc:
                    logger.error("job_claim_failed", job_id=job_id, error=str(exc))
                    continue
                if not claimed:
                    continue
                job_type = claimed["job_type"]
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
                    except JobExecutionError as exc:
                        logger.error("job_failed", job_id=job_id, job_type=job_type, error=str(exc))
                        await self._retry_or_fail(
                            job_id,
                            claimed,
                            str(exc),
                            result_data=exc.result_data,
                            expected_attempt=claimed["attempt"],
                        )
                    except Exception as exc:
                        logger.error("job_failed", job_id=job_id, job_type=job_type, error=str(exc))
                        await self._retry_or_fail(
                            job_id,
                            claimed,
                            str(exc),
                            expected_attempt=claimed["attempt"],
                        )
                finally:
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
                    (AnalysisJob.lease_until.is_(None)) | (AnalysisJob.lease_until <= now),
                )
                .values(
                    status=JobStatus.RUNNING,
                    attempt=AnalysisJob.attempt + 1,
                    lease_until=datetime.fromtimestamp(lease_until, timezone.utc),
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
            payload = dict(job.payload or {})
            payload.update({
                "job_id": job.id,
                "job_type": job.job_type.value,
                "repository_id": job.repository_id,
                "commit_sha": job.commit_sha,
                "pr_id": job.pr_id,
                "attempt": job.attempt,
                "max_attempts": job.max_attempts,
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
            retry = job.attempt < job.max_attempts
            job.status = JobStatus.QUEUED if retry else JobStatus.FAILED
            job.error_message = error
            job.lease_until = None
            job.started_at = None
            job.updated_at = datetime.now(timezone.utc)
            if result_data is not None:
                job.result_data = result_data
            if not retry:
                job.completed_at = datetime.now(timezone.utc)
            payload = dict(job.payload or {})
            await session.commit()
        if retry:
            try:
                await self.enqueue({
                    "job_id": job_id,
                    "job_type": job_data["job_type"],
                    "_dispatch_priority": job_data.get("_dispatch_priority"),
                    **payload,
                })
            except Exception as exc:
                # The row is durable; the periodic dispatcher will enqueue it.
                logger.error("job_retry_enqueue_failed", job_id=job_id, error=str(exc))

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
        async with get_session() as session:
            values: dict[str, Any] = {
                "status": status,
                "updated_at": datetime.now(timezone.utc),
            }
            if progress is not None:
                values["progress"] = progress
            if error is not None:
                values["error_message"] = error
            if result_data is not None:
                values["result_data"] = result_data
            if status == JobStatus.RUNNING:
                values["started_at"] = datetime.now(timezone.utc)
            if status in (JobStatus.COMPLETED, JobStatus.FAILED):
                values["completed_at"] = datetime.now(timezone.utc)
                values["lease_until"] = None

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
    """Dispatch queued work and recover only expired running leases.

    This is safe to call while other worker processes are alive: a live lease is
    never reset, and duplicate dispatches are harmless because claiming a job is
    an atomic status/attempt transition.

    Stale queued jobs (older than STALE_JOB_SECONDS) are failed instead of
    being rediscovered forever — the queue lost them across a crash and their
    work is better requested fresh.
    """
    now = datetime.now(timezone.utc)
    expired = or_(AnalysisJob.lease_until.is_(None), AnalysisJob.lease_until <= now)
    pending: list[dict] = []

    async with get_session() as session:
        # ── Expire stale queued jobs first ──────────────────────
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
            )
            .values(
                status=JobStatus.QUEUED,
                started_at=None,
                lease_until=None,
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
                error_message="Worker lease expired after the final attempt",
                completed_at=now,
                updated_at=now,
            )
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
                .where(AnalysisJob.status == JobStatus.QUEUED)
                .order_by(dispatch_priority, AnalysisJob.created_at.asc())
                .limit(PENDING_DISPATCH_LIMIT)
            )
        ).all()
        pending = []
        for job, priority in rows:
            job_data = _persisted_job_data(job)
            job_data["_dispatch_priority"] = int(priority)
            pending.append(job_data)
        await session.commit()

    queue = queue or get_job_queue()
    for job_data in pending:
        await queue.enqueue(job_data)

    if retried.rowcount or exhausted.rowcount or pending or stale.rowcount:
        logger.info(
            "pending_jobs_requeued",
            count=len(pending),
            leases_recovered=retried.rowcount,
            leases_exhausted=exhausted.rowcount,
            stale_expired=stale.rowcount,
        )
    return len(pending)


async def recover_expired_jobs(queue: JobQueue | None = None) -> int:
    """Compatibility entry point for callers that only need lease recovery."""
    return await requeue_pending_jobs(queue)


async def _set_job_progress(job_id: str, progress: float, *, stage: str | None = None) -> None:
    """Publish coarse progress and the active onboarding stage."""
    try:
        values: dict[str, Any] = {
            "progress": progress,
            "updated_at": datetime.now(timezone.utc),
        }
        if stage is not None:
            values["result_data"] = {"stage": stage}
        async with get_session() as session:
            await session.execute(
                update(AnalysisJob).where(AnalysisJob.id == job_id).values(**values)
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


async def handle_initial_ingestion(job_data: dict) -> dict[str, Any]:
    """Make the selected branch ready quickly, then defer large branch backlogs."""
    from prism.worker.branches import (
        analyze_snapshot,
        persist_branch_discovery,
        persist_commit_changes,
        record_branch_history,
    )

    repo_id = job_data["repository_id"]
    job_id = job_data["job_id"]
    settings = get_settings()
    logger.info("starting_initial_ingestion", repo_id=repo_id, job_id=job_id)

    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        url = repo.url
        mirror_path = repo.mirror_path

    await _set_job_progress(job_id, 5.0, stage="cloning")
    mirror = GitMirror(repo_id, url, Path(mirror_path) if mirror_path else None)
    await mirror.fetch()
    await _set_job_progress(job_id, 10.0, stage="discovering")
    discovery, _ = await persist_branch_discovery(mirror, repo_id)
    if not discovery.branches:
        raise ValueError("No accessible remote branches were discovered")

    async with get_session() as session:
        repo = (await session.execute(select(Repository).where(Repository.id == repo_id))).scalar_one()
        repo.mirror_path = str(mirror.mirror_path)
        discovered_names = {branch.name for branch in discovery.branches}
        if repo.selected_branch not in discovered_names:
            repo.selected_branch = discovery.default_branch or discovery.branches[0].name
        await session.commit()
    await _record_mirror_storage(mirror, repo_id, force=True)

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
    process_all = (
        total_branches <= settings.initial_ingestion_branch_limit
        or settings.sync_interval_seconds <= 0
    )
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
        ))
    active_name_set = set(active_names)
    deferred_names = [name for name in branch_names if name not in active_name_set]
    active_branches = [
        remote for remote in discovery.branches if remote.name in active_name_set
    ]

    ready_by_head: dict[str, list[str]] = {}
    for index, remote in enumerate(active_branches, start=1):
        try:
            await record_branch_history(mirror, repo_id, remote.name)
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
        await _set_job_progress(
            job_id,
            15 + round(index / max(1, len(active_branches)) * 30, 1),
            stage="history",
        )

    snapshots: list[dict] = []
    snapshot_ids: set[str] = set()
    total_heads = len(ready_by_head)
    await _set_job_progress(job_id, 45.0, stage="indexing")
    for index, (sha, branch_names) in enumerate(ready_by_head.items(), start=1):
        try:
            await persist_commit_changes(mirror, repo_id, sha)
        except Exception as exc:
            logger.error("commit_changes_failed", repo_id=repo_id, commit=sha, error=str(exc))
            for branch_name in branch_names:
                failures.append({
                    "branches": [branch_name],
                    "commit_sha": sha,
                    "stage": "commit_changes",
                    "error": str(exc),
                })
                await _record_branch_failure(repo_id, branch_name, str(exc), sha)
        else:
            for branch_name in branch_names:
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
            45 + round(index / max(1, total_heads) * 45, 1),
            stage="indexing",
        )

    await _set_job_progress(job_id, 92.0, stage="finishing")
    await _schedule_commit_explanations(repo_id)
    async with get_session() as session:
        canonical_commits = (
            await session.execute(
                select(func.count(Commit.id)).where(Commit.repository_id == repo_id)
            )
        ).scalar() or 0
    result = {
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
            branches=total_branches,
            processed=len(active_branches),
            deferred=len(deferred_names),
            snapshots=len(snapshots),
            failures=len(failures),
        )
        raise _partial_ingestion_error(result)

    await _set_job_progress(job_id, 100.0, stage="completed")
    logger.info(
        "initial_ingestion_complete",
        repo_id=repo_id,
        branches=total_branches,
        processed=len(active_branches),
        deferred=len(deferred_names),
        snapshots=len(snapshots),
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
