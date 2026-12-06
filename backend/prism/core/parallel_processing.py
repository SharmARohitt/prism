"""Parallel workspace processing for concurrent indexing (PHASE 8)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from prism.logging_config import get_logger

logger = get_logger("prism.parallel")


@dataclass
class ParallelJob:
    """Represents a job that can be processed in parallel."""

    job_id: str
    repo_id: str
    priority: int = 0
    is_running: bool = False
    completed: bool = False


class ParallelProcessor:
    """Manages parallel workspace processing."""

    def __init__(self, max_workers: int = 4):
        self.max_workers = max_workers
        self.active_jobs: dict[str, ParallelJob] = {}
        self.job_queue: asyncio.Queue[ParallelJob] = asyncio.Queue()

    async def queue_job(self, job: ParallelJob) -> bool:
        """Queue a job for parallel processing."""
        await self.job_queue.put(job)
        logger.info("job_queued", job_id=job.job_id, priority=job.priority)
        return True

    async def process_all(self, process_fn) -> dict[str, Any]:
        """Process all queued jobs in parallel."""
        workers = [asyncio.create_task(self._worker(process_fn)) for _ in range(self.max_workers)]
        await self.job_queue.join()
        for w in workers:
            w.cancel()
        
        logger.info("parallel_processing_complete", jobs_processed=len(self.active_jobs))
        return {"total_jobs": len(self.active_jobs), "completed": True}

    async def _worker(self, process_fn):
        """Worker that processes jobs from queue."""
        while True:
            try:
                job = await asyncio.wait_for(self.job_queue.get(), timeout=0.1)
                self.active_jobs[job.job_id] = job
                job.is_running = True
                await process_fn(job)
                job.completed = True
                self.job_queue.task_done()
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
