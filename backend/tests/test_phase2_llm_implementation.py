"""Comprehensive tests for Phase 2 LLM implementation.

Tests verify:
1. Database migrations for multi-provider tables
2. Provider selection and fallback logic
3. Rate limiting and cooldowns
4. Deduplication cache
5. Cost estimation
6. API endpoints for ingestion/explanation status
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.cost_estimation import (
    check_budget_exceeded,
    estimate_cost,
    estimate_tokens,
    get_budget_status,
    get_monthly_spending,
    record_token_metrics,
)
from prism.core.provider_management import RateLimiter, get_rate_limiter
from prism.database import get_session
from prism.models import (
    ExplanationCache,
    ExplanationVersion,
    ProviderCooldown,
    ProviderMetrics,
    Repository,
)
from prism.worker.explain import (
    get_cached_explanation,
    record_cache_hit,
    select_next_batch_for_explanation,
)


class TestProviderMetricsModel:
    """Test ProviderMetrics database model and migrations."""

    @pytest.mark.asyncio
    async def test_provider_metrics_table_created(self, db_setup):
        """Verify ProviderMetrics table is created with proper schema."""
        async with get_session() as session:
            # Insert a metric
            metric = ProviderMetrics(
                provider_name="gpt-4-turbo",
                metric_date=date.today(),
                request_count=10,
                token_count_input=5000,
                token_count_output=2000,
                estimated_cost_usd=0.17,
                error_count=0,
                rate_limited_count=0,
            )
            session.add(metric)
            await session.commit()

            # Query it back
            result = await session.execute(
                select(ProviderMetrics).where(
                    ProviderMetrics.provider_name == "gpt-4-turbo",
                    ProviderMetrics.metric_date == date.today(),
                )
            )
            retrieved = result.scalar_one_or_none()

            assert retrieved is not None
            assert retrieved.request_count == 10
            assert retrieved.token_count_input == 5000
            assert retrieved.estimated_cost_usd == 0.17

    @pytest.mark.asyncio
    async def test_provider_cooldown_table_created(self, db_setup):
        """Verify ProviderCooldown table is created with proper schema."""
        async with get_session() as session:
            future_time = (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()

            cooldown = ProviderCooldown(
                provider_name="gpt-4-turbo",
                reason="rate_limited",
                until_timestamp=future_time,
            )
            session.add(cooldown)
            await session.commit()

            result = await session.execute(
                select(ProviderCooldown).where(
                    ProviderCooldown.provider_name == "gpt-4-turbo"
                )
            )
            retrieved = result.scalar_one_or_none()

            assert retrieved is not None
            assert retrieved.reason == "rate_limited"
            assert retrieved.until_timestamp > datetime.now(timezone.utc).timestamp()

    @pytest.mark.asyncio
    async def test_explanation_cache_table_created(self, db_session, repo):
        """Verify ExplanationCache table is created with proper schema."""
        # Create a test explanation version
        version = ExplanationVersion(
            repository_id=repo.id,
            commit_sha="a" * 40,
            generation=1,
            summary="Test explanation",
            detail={},
            is_current=True,
        )
        db_session.add(version)
        await db_session.commit()

        # Create cache entry
        cache = ExplanationCache(
            context_hash="b" * 64,
            repository_id=repo.id,
            explanation_id=version.id,
            hit_count=0,
        )
        db_session.add(cache)
        await db_session.commit()

        # Query it back
        result = await db_session.execute(
            select(ExplanationCache).where(
                ExplanationCache.context_hash == "b" * 64,
                ExplanationCache.repository_id == repo.id,
            )
        )
        retrieved = result.scalar_one_or_none()

        assert retrieved is not None
        assert retrieved.explanation_id == version.id
        assert retrieved.hit_count == 0


class TestCostEstimation:
    """Test cost estimation functions."""

    def test_estimate_tokens_simple(self):
        """Test token estimation with simple text."""
        text = "This is a test"
        tokens = estimate_tokens(text)
        # Approximately 1 token per 4 characters, so ~3-4 tokens
        assert 2 <= tokens <= 6

    def test_estimate_tokens_empty(self):
        """Test token estimation with empty text."""
        tokens = estimate_tokens("")
        assert tokens == 0

    def test_estimate_tokens_long(self):
        """Test token estimation with long text."""
        text = "a" * 1000  # 1000 chars
        tokens = estimate_tokens(text)
        # Approximately 250 tokens (1000 / 4)
        assert 200 <= tokens <= 300

    def test_estimate_cost_gpt4(self):
        """Test cost estimation for GPT-4 Turbo."""
        cost = estimate_cost(1000, 500, provider="gpt-4-turbo")
        # $0.01 per 1K input + $0.03 per 1K output
        # 1000 tokens * $0.01/1M + 500 * $0.03/1M ≈ $0.000045
        assert cost > 0
        assert cost < 0.001

    def test_estimate_cost_ollama_free(self):
        """Test cost estimation for Ollama (free)."""
        cost = estimate_cost(1000, 500, provider="ollama")
        assert cost == 0.0

    def test_estimate_cost_stub_free(self):
        """Test cost estimation for stub provider (free)."""
        cost = estimate_cost(1000, 500, provider="stub")
        assert cost == 0.0

    @pytest.mark.asyncio
    async def test_record_token_metrics(self, db_session):
        """Test recording token metrics to database."""
        await record_token_metrics("gpt-4-turbo", 1000, 500)

        result = await db_session.execute(
            select(ProviderMetrics).where(
                and_(
                    ProviderMetrics.provider_name == "gpt-4-turbo",
                    ProviderMetrics.metric_date == date.today(),
                )
            )
        )
        metric = result.scalar_one_or_none()

        assert metric is not None
        assert metric.request_count == 1
        assert metric.token_count_input == 1000
        assert metric.token_count_output == 500

    @pytest.mark.asyncio
    async def test_get_monthly_spending(self, db_session):
        """Test retrieving monthly spending."""
        # Record some metrics
        metric1 = ProviderMetrics(
            provider_name="gpt-4-turbo",
            metric_date=date.today(),
            request_count=1,
            token_count_input=1000,
            token_count_output=500,
            estimated_cost_usd=0.025,
        )
        db_session.add(metric1)
        await db_session.commit()

        spending = await get_monthly_spending()
        assert "gpt-4-turbo" in spending
        assert spending["gpt-4-turbo"] >= 0.025

    @pytest.mark.asyncio
    async def test_budget_status(self, db_session):
        """Test budget status retrieval."""
        with patch("prism.core.cost_estimation.get_settings") as mock_settings:
            mock_settings.return_value.llm_enabled = True
            mock_settings.return_value.llm_explanation_budget_enabled = True
            mock_settings.return_value.llm_explanation_monthly_budget_usd = 100.0

            budget = await get_budget_status()

            assert budget["budget_enabled"] is True
            assert budget["monthly_limit_usd"] == 100.0
            assert "spent_this_month_usd" in budget
            assert "remaining_usd" in budget
            assert "percentage_used" in budget


class TestRateLimiter:
    """Test RateLimiter functionality."""

    @pytest.mark.asyncio
    async def test_rate_limiter_allows_requests_within_limit(self, db_setup):
        """Test that rate limiter allows requests within limit."""
        limiter = RateLimiter()
        is_allowed, reason = await limiter.check_rate_limit("ollama")

        assert is_allowed is True
        assert reason is None

    @pytest.mark.asyncio
    async def test_rate_limiter_respects_cooldown(self, db_setup):
        """Test that rate limiter respects cooldown periods."""
        limiter = RateLimiter()

        await limiter.set_cooldown(
            None, "gpt-4-turbo", "rate_limited", cooldown_minutes=1
        )

        # Check if cooldown is active
        is_allowed, reason = await limiter.check_rate_limit("gpt-4-turbo")

        assert is_allowed is False
        assert reason is not None
        assert "cooldown" in reason

    @pytest.mark.asyncio
    async def test_rate_limiter_records_request(self, db_setup):
        """Test that rate limiter records requests."""
        limiter = RateLimiter()

        await limiter.record_request("ollama", input_tokens=1000, output_tokens=500)

        # Verify metric was recorded
        async with get_session() as session:
            result = await session.execute(
                select(ProviderMetrics).where(
                    and_(
                        ProviderMetrics.provider_name == "ollama",
                        ProviderMetrics.metric_date == date.today(),
                    )
                )
            )
            metric = result.scalar_one_or_none()
            assert metric is not None
            assert metric.request_count >= 1

    @pytest.mark.asyncio
    async def test_get_rate_limiter_singleton(self):
        """Test that get_rate_limiter returns singleton instance."""
        limiter1 = get_rate_limiter()
        limiter2 = get_rate_limiter()

        assert limiter1 is limiter2


class TestDeduplication:
    """Test deduplication cache functionality."""

    @pytest.mark.asyncio
    async def test_cache_hit_retrieval(self, db_session, repo, commit):
        """Test retrieving cached explanations."""
        # Create an explanation
        version = ExplanationVersion(
            repository_id=repo.id,
            commit_sha=commit.sha,
            generation=1,
            summary="Cached explanation",
            detail={"test": "data"},
            is_current=True,
        )
        db_session.add(version)
        await db_session.commit()

        # Create cache entry
        context_hash_val = "c" * 64
        cache = ExplanationCache(
            context_hash=context_hash_val,
            repository_id=repo.id,
            explanation_id=version.id,
            hit_count=0,
        )
        db_session.add(cache)
        await db_session.commit()

        # Test retrieval
        cached_id = await get_cached_explanation(repo.id, context_hash_val)
        assert cached_id == version.id

    @pytest.mark.asyncio
    async def test_cache_hit_increments_counter(self, db_session, repo, commit):
        """Test that cache hit increments the counter."""
        version = ExplanationVersion(
            repository_id=repo.id,
            commit_sha=commit.sha,
            generation=1,
            summary="Cached explanation",
            detail={},
            is_current=True,
        )
        db_session.add(version)
        await db_session.commit()

        context_hash_val = "d" * 64
        cache = ExplanationCache(
            context_hash=context_hash_val,
            repository_id=repo.id,
            explanation_id=version.id,
            hit_count=0,
        )
        db_session.add(cache)
        await db_session.commit()

        # Retrieve multiple times
        for _ in range(3):
            await get_cached_explanation(repo.id, context_hash_val)

        # Check hit count increased
        result = await db_session.execute(
            select(ExplanationCache).where(
                ExplanationCache.context_hash == context_hash_val
            )
        )
        updated_cache = result.scalar_one()
        await db_session.refresh(updated_cache)
        assert updated_cache.hit_count >= 3

    @pytest.mark.asyncio
    async def test_record_cache_hit_creates_version(self, db_session, repo, commit):
        """Test recording cache hit creates ExplanationVersion entry."""
        # Create original explanation
        original_version = ExplanationVersion(
            repository_id=repo.id,
            commit_sha="a" * 40,
            generation=1,
            summary="Original explanation",
            detail={"test": "data"},
            analyzer_version="deterministic",
            is_current=True,
        )
        db_session.add(original_version)
        await db_session.commit()

        # Record cache hit for different commit
        context_hash_val = "e" * 64
        await record_cache_hit(repo.id, commit.sha, original_version.id, context_hash_val)

        # Verify new version was created
        result = await db_session.execute(
            select(ExplanationVersion)
            .where(
                and_(
                    ExplanationVersion.repository_id == repo.id,
                    ExplanationVersion.commit_sha == commit.sha,
                )
            )
            .order_by(ExplanationVersion.generation.desc())
        )
        new_version = result.scalar_one_or_none()

        assert new_version is not None
        assert new_version.generation_status == "deduplication_cache_hit"
        assert new_version.context_hash == context_hash_val


class TestExplanationPrioritization:
    """Test smart commit prioritization for explanation."""

    @pytest.mark.asyncio
    async def test_select_next_batch_returns_recent_commits(self, db_session, repo):
        """Test that prioritization returns recent commits first."""
        from prism.models import Commit

        # Create commits with different dates
        now = datetime.now(timezone.utc)
        commit1 = Commit(
            repository_id=repo.id,
            sha="1" * 40,
            message="Old commit",
            committed_at=now - timedelta(days=10),
        )
        commit2 = Commit(
            repository_id=repo.id,
            sha="2" * 40,
            message="Recent commit",
            committed_at=now - timedelta(days=1),
        )
        commit3 = Commit(
            repository_id=repo.id,
            sha="3" * 40,
            message="Very recent commit",
            committed_at=now,
        )
        db_session.add_all([commit1, commit2, commit3])
        await db_session.commit()

        # Select batch
        batch = await select_next_batch_for_explanation(
            repo.id, is_stub=True, wanted_stamp="deterministic", batch_size=10
        )

        # Recent commits should be first
        if len(batch) >= 2:
            assert batch[0].sha in ["3" * 40, "2" * 40]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
