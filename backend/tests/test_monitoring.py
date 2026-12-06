"""Tests for monitoring and observability (PHASES 11-13)."""

import pytest
from datetime import datetime, timezone

from prism.core.monitoring import MetricsCollector, ErrorRecovery, PerformanceMetrics


@pytest.fixture
def collector():
    """Create a metrics collector."""
    return MetricsCollector()


@pytest.fixture
def recovery():
    """Create an error recovery handler."""
    return ErrorRecovery()


@pytest.fixture
def metrics():
    """Create performance metrics."""
    return PerformanceMetrics(
        job_id="job1",
        repo_id="repo1",
        total_time_seconds=10.0,
        files_indexed=100,
        symbols_extracted=1000,
        errors_encountered=0,
    )


@pytest.mark.asyncio
async def test_record_metrics(collector, metrics):
    """Test recording metrics."""
    result = await collector.record_metrics(metrics)
    
    assert result is True
    assert len(collector.metrics) == 1
    assert collector.metrics[0].job_id == "job1"


@pytest.mark.asyncio
async def test_throughput_calculation(metrics):
    """Test throughput calculation."""
    metrics.files_indexed = 100
    metrics.total_time_seconds = 10.0
    
    throughput = metrics.throughput
    assert throughput == 10.0  # 100 files / 10 seconds


@pytest.mark.asyncio
async def test_success_rate_no_errors(metrics):
    """Test success rate with no errors."""
    metrics.errors_encountered = 0
    
    success_rate = metrics.success_rate
    assert success_rate == 100.0


@pytest.mark.asyncio
async def test_success_rate_with_errors(metrics):
    """Test success rate with errors."""
    metrics.errors_encountered = 5
    
    success_rate = metrics.success_rate
    assert success_rate == 95.0


@pytest.mark.asyncio
async def test_get_summary_empty(collector):
    """Test getting summary with no metrics."""
    summary = await collector.get_summary()
    
    assert summary["jobs"] == 0
    assert summary["avg_throughput"] == 0


@pytest.mark.asyncio
async def test_get_summary_single_job(collector, metrics):
    """Test getting summary with one job."""
    await collector.record_metrics(metrics)
    summary = await collector.get_summary()
    
    assert summary["total_jobs"] == 1
    assert summary["avg_throughput_files_per_sec"] == 10.0
    assert summary["avg_success_rate"] == 100.0
    assert summary["total_symbols"] == 1000


@pytest.mark.asyncio
async def test_get_summary_multiple_jobs(collector):
    """Test getting summary with multiple jobs."""
    for i in range(3):
        m = PerformanceMetrics(
            job_id=f"job{i}",
            repo_id=f"repo{i}",
            total_time_seconds=10.0,
            files_indexed=100,
            symbols_extracted=500,
            errors_encountered=0,
        )
        await collector.record_metrics(m)
    
    summary = await collector.get_summary()
    
    assert summary["total_jobs"] == 3
    assert summary["total_symbols"] == 1500


@pytest.mark.asyncio
async def test_handle_transient_error(recovery):
    """Test handling transient errors."""
    result = await recovery.handle_transient_error("job1", "timeout")
    
    assert result is True


@pytest.mark.asyncio
async def test_handle_permanent_error(recovery):
    """Test handling permanent errors."""
    result = await recovery.handle_permanent_error("job1", "disk full")
    
    assert result is True


@pytest.mark.asyncio
async def test_schedule_retry(recovery):
    """Test scheduling a retry."""
    result = await recovery.schedule_retry("job1", delay_seconds=600)
    
    assert result is True


@pytest.mark.asyncio
async def test_metrics_timestamp(metrics):
    """Test that metrics have a timestamp."""
    assert isinstance(metrics.timestamp, datetime)
    assert metrics.timestamp.tzinfo is not None


@pytest.mark.asyncio
async def test_metrics_warnings(metrics):
    """Test adding warnings to metrics."""
    metrics.warnings.append("Low memory")
    metrics.warnings.append("High CPU usage")
    
    assert len(metrics.warnings) == 2
    assert "Low memory" in metrics.warnings


@pytest.mark.asyncio
async def test_zero_time_throughput(metrics):
    """Test throughput with zero time (edge case)."""
    metrics.total_time_seconds = 0
    metrics.files_indexed = 100
    
    throughput = metrics.throughput
    assert throughput > 0  # Should not divide by zero


@pytest.mark.asyncio
async def test_collector_metrics_aggregation(collector):
    """Test aggregating metrics from multiple jobs."""
    for i in range(5):
        m = PerformanceMetrics(
            job_id=f"job{i}",
            repo_id="repo1",
            total_time_seconds=10.0,
            files_indexed=50,
            symbols_extracted=250,
            errors_encountered=0,
        )
        await collector.record_metrics(m)
    
    summary = await collector.get_summary()
    
    assert summary["total_jobs"] == 5
    assert summary["total_symbols"] == 1250
    assert summary["avg_throughput_files_per_sec"] == 5.0
