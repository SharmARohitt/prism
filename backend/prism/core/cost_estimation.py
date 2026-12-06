"""Cost estimation functions for LLM token usage and pricing.

Provides utilities to estimate tokens, calculate costs based on provider pricing,
and track monthly budgets for multi-provider LLM operations.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select

from prism.config import get_settings
from prism.database import get_session
from prism.models import ProviderMetrics

# Pricing models per provider (tokens per million USD)
# Format: (input_price_per_1m_tokens, output_price_per_1m_tokens)
PROVIDER_PRICING = {
    "gpt-4-turbo": (0.01, 0.03),  # $0.01/$0.03 per 1K tokens
    "gpt-4": (0.03, 0.06),
    "gpt-3.5-turbo": (0.0005, 0.0015),
    "ollama": (0.0, 0.0),  # Local, no cost
    "stub": (0.0, 0.0),  # Deterministic fallback, no cost
}


def estimate_tokens(
    text: str,
    provider: str = "gpt-4-turbo",
    is_input: bool = True,
) -> int:
    """Estimate token count for text without calling an external tokenizer.
    
    Uses a simple heuristic: approximately 1 token per 4 characters.
    For more accurate token counting, use the provider's official tokenizer.
    
    Args:
        text: The text to estimate tokens for
        provider: Provider name (for future provider-specific estimation)
        is_input: Whether this is input or output tokens (affects estimation)
    
    Returns:
        Estimated token count
    """
    if not text:
        return 0
    
    # Simple heuristic: 1 token ≈ 4 characters for English
    # This is conservative and tends to overestimate slightly
    estimated = len(text) // 4
    
    # Add some overhead for structure/formatting
    estimated = max(1, estimated + 2)
    
    return estimated


def estimate_cost(
    input_tokens: int,
    output_tokens: int,
    provider: str = "gpt-4-turbo",
) -> float:
    """Estimate USD cost for token usage by a specific provider.
    
    Args:
        input_tokens: Number of input tokens
        output_tokens: Number of output tokens
        provider: Provider name (e.g., "gpt-4-turbo", "ollama", "stub")
    
    Returns:
        Estimated cost in USD (rounded to 6 decimal places)
    """
    pricing = PROVIDER_PRICING.get(provider, (0.0, 0.0))
    if not pricing or pricing == (0.0, 0.0):
        return 0.0
    
    input_price, output_price = pricing
    
    # Convert from per-1M-tokens pricing to per-token
    input_cost = (input_tokens * input_price) / 1_000_000
    output_cost = (output_tokens * output_price) / 1_000_000
    
    total_cost = input_cost + output_cost
    
    # Round to 6 decimal places (cent-level precision)
    return round(total_cost, 6)


async def get_monthly_spending(provider: str | None = None) -> dict[str, float]:
    """Get total spending for current month by provider.
    
    Args:
        provider: Specific provider to query, or None for all providers
    
    Returns:
        Dictionary mapping provider names to USD spent this month
    """
    settings = get_settings()
    if not settings.llm_enabled or not settings.llm_explanation_budget_enabled:
        return {}
    
    today = datetime.now(timezone.utc).date()
    # First day of current month
    month_start = today.replace(day=1)
    
    async with get_session() as session:
        query = select(
            ProviderMetrics.provider_name,
            func.sum(ProviderMetrics.estimated_cost_usd).label("total_cost"),
        ).where(
            ProviderMetrics.metric_date >= month_start,
        )
        
        if provider:
            query = query.where(ProviderMetrics.provider_name == provider)
        
        query = query.group_by(ProviderMetrics.provider_name)
        
        result = await session.execute(query)
        spending = {}
        for row in result:
            spending[row.provider_name] = row.total_cost or 0.0
        
        return spending


async def check_budget_exceeded(provider: str | None = None) -> bool:
    """Check if the monthly budget has been exceeded.
    
    Args:
        provider: Specific provider to check, or None to check total budget
    
    Returns:
        True if budget exceeded, False otherwise
    """
    settings = get_settings()
    if not settings.llm_enabled or not settings.llm_explanation_budget_enabled:
        return False
    
    spending = await get_monthly_spending(provider)
    
    if provider:
        # Check specific provider budget (would need separate setting)
        return spending.get(provider, 0.0) > settings.llm_explanation_monthly_budget_usd
    else:
        # Check total budget across all providers
        total = sum(spending.values())
        return total > settings.llm_explanation_monthly_budget_usd


async def get_budget_status() -> dict[str, Any]:
    """Get detailed budget status for the current month.
    
    Returns:
        Dictionary with budget_enabled, monthly_limit, spent, remaining, and
        percentage_used for each provider.
    """
    settings = get_settings()
    
    if not settings.llm_enabled or not settings.llm_explanation_budget_enabled:
        return {
            "budget_enabled": False,
            "monthly_limit_usd": 0.0,
        }
    
    spending = await get_monthly_spending()
    total_spent = sum(spending.values())
    budget = settings.llm_explanation_monthly_budget_usd
    
    return {
        "budget_enabled": True,
        "monthly_limit_usd": budget,
        "spent_this_month_usd": round(total_spent, 6),
        "remaining_usd": round(max(0, budget - total_spent), 6),
        "percentage_used": round((total_spent / budget * 100) if budget > 0 else 0, 1),
        "by_provider": {
            provider: {
                "spent_usd": round(cost, 6),
                "percentage": round((cost / budget * 100) if budget > 0 else 0, 1),
            }
            for provider, cost in spending.items()
        },
    }


async def record_token_metrics(
    provider: str,
    input_tokens: int,
    output_tokens: int,
) -> None:
    """Record token usage metrics for a provider.
    
    Updates or creates ProviderMetrics entry for today with cumulative counts
    and estimated cost.
    
    Args:
        provider: Provider name
        input_tokens: Number of input tokens used
        output_tokens: Number of output tokens used
    """
    from prism.models import ProviderMetrics as PM
    
    cost = estimate_cost(input_tokens, output_tokens, provider)
    today = datetime.now(timezone.utc).date()
    
    async with get_session() as session:
        # Try to update existing metric for today
        result = await session.execute(
            select(PM).where(
                and_(
                    PM.provider_name == provider,
                    PM.metric_date == today,
                )
            )
        )
        metric = result.scalar_one_or_none()
        
        if metric:
            # Update existing metric
            metric.request_count += 1
            metric.token_count_input += input_tokens
            metric.token_count_output += output_tokens
            metric.estimated_cost_usd += cost
            metric.last_updated = datetime.now(timezone.utc)
        else:
            # Create new metric
            metric = PM(
                provider_name=provider,
                metric_date=today,
                request_count=1,
                token_count_input=input_tokens,
                token_count_output=output_tokens,
                estimated_cost_usd=cost,
            )
            session.add(metric)
        
        await session.commit()
