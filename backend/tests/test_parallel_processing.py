"""Tests for parallel workspace processing (PHASE 8)."""

import asyncio
import pytest

from prism.core.parallel_processing import ParallelJob, ParallelProcessor


@pytest.fixture
async def processor():
    """Create a processor with 4 workers."""
    return ParallelProcessor(max_workers=4)


@pytest.mark.asyncio
async def test_queue_job(processor):
    """Test queuing a job."""
    job = ParallelJob(job_id="job1", repo_id="repo1", priority=1)
    result = await processor.queue_job(job)
    assert result is True
    assert processor.job_queue.qsize() == 1


@pytest.mark.asyncio
async def test_multiple_jobs(processor):
    """Test queuing multiple jobs."""
    for i in range(5):
        job = ParallelJob(job_id=f"job{i}", repo_id=f"repo{i}", priority=i)
        await processor.queue_job(job)
    
    assert processor.job_queue.qsize() == 5


@pytest.mark.asyncio
async def test_process_all(processor):
    """Test processing all queued jobs."""
    jobs_processed = []
    
    async def mock_process(job):
        jobs_processed.append(job.job_id)
        await asyncio.sleep(0.01)
    
    for i in range(3):
        job = ParallelJob(job_id=f"job{i}", repo_id="repo1")
        await processor.queue_job(job)
    
    result = await processor.process_all(mock_process)
    
    assert result["completed"] is True
    assert result["total_jobs"] == 3
    assert len(jobs_processed) == 3


@pytest.mark.asyncio
async def test_max_workers_limit(processor):
    """Test that max workers is respected."""
    assert processor.max_workers == 4


@pytest.mark.asyncio
async def test_job_priority(processor):
    """Test that jobs can have priorities."""
    high_priority = ParallelJob(job_id="high", repo_id="repo1", priority=10)
    low_priority = ParallelJob(job_id="low", repo_id="repo1", priority=1)
    
    await processor.queue_job(high_priority)
    await processor.queue_job(low_priority)
    
    assert processor.job_queue.qsize() == 2


@pytest.mark.asyncio
async def test_job_state_tracking(processor):
    """Test that job states are tracked."""
    job = ParallelJob(job_id="job1", repo_id="repo1")
    
    assert job.is_running is False
    assert job.completed is False
    
    async def process_fn(j):
        j.is_running = True
        await asyncio.sleep(0.01)
        j.completed = True
    
    await processor.queue_job(job)
    await processor.process_all(process_fn)
    
    assert job.completed is True


@pytest.mark.asyncio
async def test_empty_queue(processor):
    """Test processing empty queue."""
    async def mock_process(job):
        pass
    
    result = await processor.process_all(mock_process)
    assert result["total_jobs"] == 0


@pytest.mark.asyncio
async def test_concurrent_job_processing(processor):
    """Test that jobs are processed concurrently."""
    start_times = {}
    end_times = {}
    
    async def mock_process(job):
        start_times[job.job_id] = asyncio.get_event_loop().time()
        await asyncio.sleep(0.1)
        end_times[job.job_id] = asyncio.get_event_loop().time()
    
    for i in range(4):
        job = ParallelJob(job_id=f"job{i}", repo_id="repo1")
        await processor.queue_job(job)
    
    await processor.process_all(mock_process)
    
    # Should take ~0.1s with 4 workers, not 0.4s
    total_time = max(end_times.values()) - min(start_times.values())
    assert total_time < 0.25, f"Expected concurrent execution, took {total_time}s"
