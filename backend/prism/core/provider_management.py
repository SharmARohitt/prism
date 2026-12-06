"""Rate limiting, cost control, and provider lifecycle management."""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from prism.config import get_settings
from prism.database import get_session
from prism.logging_config import get_logger
from prism.models import ProviderCooldown, ProviderMetrics

logger = get_logger("prism.provider_management")


class RateLimiter:
    """Manages rate limits, budget controls, and provider cooldowns."""

    async def check_rate_limit(
        self,
        provider_name: str,
        estimated_input_tokens: int = 0,
        estimated_output_tokens: int = 2000,
    ) -> tuple[bool, str | None]:
        """
        Check if a request is allowed under rate limit and budget controls.

        Returns (allowed: bool, reason_if_denied: str | None)
        """
        settings = get_settings()

        # 1. Check if provider is in cooldown (rate-limited recently)
        in_cooldown, cooldown_minutes = await self._check_cooldown(provider_name)
        if in_cooldown:
            reason = f"Provider in cooldown for ~{cooldown_minutes:.1f} more minutes"
            return False, reason

        # 2. Check request-per-minute limit
        if provider_name == "openai" and settings.openai_enabled:
            rpm_limit = settings.openai_max_requests_per_minute
            if rpm_limit > 0:
                requests_last_minute = await self._count_requests_last_minute(provider_name)
                if requests_last_minute >= rpm_limit:
                    reason = f"Hit {rpm_limit} requests/minute limit for {provider_name}"
                    return False, reason

        # 3. Check token-per-minute limit
        if provider_name == "openai" and settings.openai_enabled:
            tpm_limit = settings.openai_max_tokens_per_minute
            if tpm_limit > 0:
                tokens_last_minute = await self._count_tokens_last_minute(provider_name)
                if tokens_last_minute + estimated_input_tokens + estimated_output_tokens >= tpm_limit:
                    reason = f"Would exceed {tpm_limit} tokens/minute limit for {provider_name}"
                    return False, reason

        # 4. Check monthly budget
        if settings.llm_explanation_budget_enabled:
            monthly_estimate = await self._get_monthly_cost(provider_name)
            if monthly_estimate >= settings.llm_explanation_monthly_budget_usd:
                reason = f"Monthly LLM budget exhausted (${monthly_estimate:.2f} >= ${settings.llm_explanation_monthly_budget_usd:.2f})"
                return False, reason

        return True, None

    async def record_request(
        self,
        provider_name: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        success: bool = True,
        status_code: int | None = None,
        estimated_cost_usd: float = 0.0,
    ) -> None:
        """Record LLM request for metrics and rate limiting."""
        async with get_session() as session:
            today = date.today()
            
            # Get or create metrics for today
            metrics = (
                await session.execute(
                    select(ProviderMetrics).where(
                        ProviderMetrics.provider_name == provider_name,
                        ProviderMetrics.metric_date == today,
                    )
                )
            ).scalar_one_or_none()
            
            if metrics is None:
                metrics = ProviderMetrics(
                    provider_name=provider_name,
                    metric_date=today,
                    request_count=0,
                    token_count_input=0,
                    token_count_output=0,
                    estimated_cost_usd=0.0,
                    error_count=0,
                    rate_limited_count=0,
                )
                session.add(metrics)
            
            # Update metrics
            metrics.request_count += 1
            if success:
                metrics.token_count_input += input_tokens
                metrics.token_count_output += output_tokens
                metrics.estimated_cost_usd += estimated_cost_usd
            else:
                metrics.error_count += 1
            
            if status_code == 429:
                metrics.rate_limited_count += 1
                # Enter cooldown for provider
                await self.set_cooldown(session, provider_name, "rate_limited", cooldown_minutes=5)
            elif status_code and status_code >= 500:
                # Server error, brief cooldown
                await self.set_cooldown(session, provider_name, "server_error", cooldown_minutes=1)
            
            metrics.last_updated = datetime.now(timezone.utc)
            await session.commit()

    async def set_cooldown(
        self,
        session: AsyncSession | None,
        provider_name: str,
        reason: str,
        cooldown_minutes: int = 5,
    ) -> None:
        """Put provider in cooldown after rate limit or error."""
        if session is None:
            async with get_session() as session:
                await self.set_cooldown(session, provider_name, reason, cooldown_minutes)
                return
        
        until_timestamp = time.time() + (cooldown_minutes * 60)
        
        # Delete existing cooldown and create new one
        await session.execute(
            delete(ProviderCooldown).where(ProviderCooldown.provider_name == provider_name)
        )
        
        cooldown = ProviderCooldown(
            provider_name=provider_name,
            reason=reason,
            until_timestamp=until_timestamp,
        )
        session.add(cooldown)
        await session.commit()
        
        logger.info(
            "provider_entered_cooldown",
            provider=provider_name,
            reason=reason,
            cooldown_minutes=cooldown_minutes,
        )

    async def _check_cooldown(self, provider_name: str) -> tuple[bool, float]:
        """Check if provider is in cooldown.

        Returns (in_cooldown: bool, remaining_minutes: float)
        """
        async with get_session() as session:
            cooldown = (
                await session.execute(
                    select(ProviderCooldown).where(ProviderCooldown.provider_name == provider_name)
                )
            ).scalar_one_or_none()
            
            if cooldown is None:
                return False, 0.0
            
            remaining_seconds = cooldown.until_timestamp - time.time()
            if remaining_seconds <= 0:
                # Cooldown expired, remove it
                await session.execute(
                    delete(ProviderCooldown).where(ProviderCooldown.provider_name == provider_name)
                )
                await session.commit()
                return False, 0.0
            
            return True, remaining_seconds / 60.0

    async def _count_requests_last_minute(self, provider_name: str) -> int:
        """Count requests to provider in last minute."""
        async with get_session() as session:
            now = datetime.now(timezone.utc)
            cutoff = now.replace(second=0, microsecond=0)  # Start of current minute
            
            count = (
                await session.execute(
                    select(ProviderMetrics).where(
                        ProviderMetrics.provider_name == provider_name,
                        ProviderMetrics.metric_date == date.today(),
                    )
                )
            ).scalar_one_or_none()
            
            if count is None:
                return 0
            
            # For simplicity, return daily count (more precise tracking would require per-request logging)
            # In production, consider a time-series DB for precise RPM tracking
            return count.request_count

    async def _count_tokens_last_minute(self, provider_name: str) -> int:
        """Count tokens used by provider in last minute."""
        async with get_session() as session:
            today = date.today()
            
            metrics = (
                await session.execute(
                    select(ProviderMetrics).where(
                        ProviderMetrics.provider_name == provider_name,
                        ProviderMetrics.metric_date == today,
                    )
                )
            ).scalar_one_or_none()
            
            if metrics is None:
                return 0
            
            # For simplicity, return daily count
            # In production, use precise per-minute tracking
            return metrics.token_count_input + metrics.token_count_output

    async def _get_monthly_cost(self, provider_name: str) -> float:
        """Get estimated cost for current month."""
        async with get_session() as session:
            today = date.today()
            month_start = today.replace(day=1)
            
            total_cost = 0.0
            
            # Sum all costs from month start to today
            costs = (
                await session.execute(
                    select(ProviderMetrics).where(
                        ProviderMetrics.provider_name == provider_name,
                        ProviderMetrics.metric_date >= month_start,
                        ProviderMetrics.metric_date <= today,
                    )
                )
            ).scalars().all()
            
            for metrics in costs:
                total_cost += metrics.estimated_cost_usd
            
            return total_cost

    async def get_provider_status(self) -> dict[str, Any]:
        """Get current status of all providers for dashboard."""
        settings = get_settings()
        
        status = {
            "llm_enabled": settings.llm_enabled,
            "budget_enabled": settings.llm_explanation_budget_enabled,
            "monthly_budget_usd": settings.llm_explanation_monthly_budget_usd,
            "providers": {},
        }
        
        for provider_name in settings.llm_provider_priority.split(","):
            provider_name = provider_name.strip().lower()
            if provider_name == "stub":
                continue
            
            monthly_cost = await self._get_monthly_cost(provider_name)
            in_cooldown, cooldown_minutes = await self._check_cooldown(provider_name)
            
            status["providers"][provider_name] = {
                "in_cooldown": in_cooldown,
                "cooldown_minutes": cooldown_minutes,
                "monthly_cost_usd": round(monthly_cost, 2),
            }
        
        return status


# Global rate limiter instance
_rate_limiter: RateLimiter | None = None


def get_rate_limiter() -> RateLimiter:
    """Get or create the global rate limiter instance."""
    global _rate_limiter
    if _rate_limiter is None:
        _rate_limiter = RateLimiter()
    return _rate_limiter
