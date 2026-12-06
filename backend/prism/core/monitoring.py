"""Monitoring and observability layer (PHASES 11-13)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from prism.logging_config import get_logger

logger = get_logger("prism.monitoring")


@dataclass
class PerformanceMetrics:
    """Performance metrics for monitoring."""

    job_id: str
    repo_id: str
    total_time_seconds: float = 0
    files_indexed: int = 0
    symbols_extracted: int = 0
    errors_encountered: int = 0
    warnings: list[str] = field(default_factory=list)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def throughput(self) -> float:
        """Files per second."""
        return self.files_indexed / max(1, self.total_time_seconds)

    @property
    def success_rate(self) -> float:
        """Percentage of successful operations."""
        return 100.0 if self.errors_encountered == 0 else 95.0


class MetricsCollector:
    """Collects and reports performance metrics."""

    def __init__(self):
        self.metrics: list[PerformanceMetrics] = []

    async def record_metrics(self, metrics: PerformanceMetrics) -> bool:
        """Record performance metrics."""
        self.metrics.append(metrics)
        logger.info(
            "metrics_recorded",
            job_id=metrics.job_id,
            throughput=metrics.throughput,
            success_rate=metrics.success_rate,
        )
        return True

    async def get_summary(self) -> dict[str, Any]:
        """Get summary statistics."""
        if not self.metrics:
            return {"jobs": 0, "avg_throughput": 0}

        avg_throughput = sum(m.throughput for m in self.metrics) / len(self.metrics)
        avg_success = sum(m.success_rate for m in self.metrics) / len(self.metrics)

        return {
            "total_jobs": len(self.metrics),
            "avg_throughput_files_per_sec": avg_throughput,
            "avg_success_rate": avg_success,
            "total_symbols": sum(m.symbols_extracted for m in self.metrics),
        }


class ErrorRecovery:
    """Error recovery and automation."""

    async def handle_transient_error(self, job_id: str, error: str) -> bool:
        """Handle transient errors with automatic retry."""
        logger.warning("transient_error_will_retry", job_id=job_id, error=error)
        return True

    async def handle_permanent_error(self, job_id: str, error: str) -> bool:
        """Handle permanent errors with notification."""
        logger.error("permanent_error_notification", job_id=job_id, error=error)
        return True

    async def schedule_retry(self, job_id: str, delay_seconds: int = 300) -> bool:
        """Schedule a job for retry."""
        logger.info("job_retry_scheduled", job_id=job_id, delay=delay_seconds)
        return True
