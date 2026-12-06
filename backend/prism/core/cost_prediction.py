"""Cost prediction for remaining work - forecast monthly costs.

Estimates:
- Cost to process all pending commits
- Completion date with current budget
- Recommended processing rate
- Month-end projection
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select

from prism.database import get_session
from prism.models import Commit, ProviderMetrics


async def get_cost_per_commit_average() -> float:
    """Get historical average cost per commit from metrics.
    
    Returns:
        Average cost per commit in USD
    """
    async with get_session() as session:
        result = await session.execute(
            select(
                func.sum(ProviderMetrics.estimated_cost_usd),
                func.sum(ProviderMetrics.request_count),
            ).where(
                ProviderMetrics.metric_date >= (
                    datetime.now(timezone.utc).date() - timedelta(days=30)
                )
            )
        )

        total_cost, total_requests = result.one()

        if total_requests and total_requests > 0:
            return float(total_cost or 0) / float(total_requests)

    # Default estimate if no history
    return 0.03


async def get_pending_commit_count(repo_id: str) -> int:
    """Get number of pending commits needing explanation.
    
    Args:
        repo_id: Repository ID
    
    Returns:
        Number of pending commits
    """
    from prism.worker.explain import explanation_counts

    counts = await explanation_counts(repo_id)
    return counts.get("pending", 0)


async def predict_costs(
    repo_id: str,
    budget_remaining_usd: float = 100.0,
) -> dict[str, Any]:
    """Predict costs and timeline for processing pending commits.
    
    Returns:
    {
        "pending_commits": 150,
        "avg_cost_per_commit": 0.03,
        "total_cost_to_process_all": 4.50,
        "can_process_all": true,
        "processing_rate_per_day": 50,
        "days_to_completion": 3,
        "completion_date": "2026-12-09",
        "budget_remaining": 95.50,
        "confidence": 0.85
    }
    
    Args:
        repo_id: Repository ID
        budget_remaining_usd: Monthly budget remaining
    
    Returns:
        Cost prediction dictionary
    """
    pending = await get_pending_commit_count(repo_id)
    avg_cost = await get_cost_per_commit_average()

    total_cost = pending * avg_cost
    can_process = total_cost <= budget_remaining_usd

    # Estimate processing rate (depends on batch size, provider)
    # Assume: 25 commits per batch, 2-3 batches per hour = ~50-75 commits/day
    processing_rate_per_day = 60

    if can_process:
        days_to_completion = max(1, pending / processing_rate_per_day)
    else:
        processable = int(budget_remaining_usd / avg_cost)
        days_to_completion = max(1, processable / processing_rate_per_day)

    completion_date = (
        datetime.now(timezone.utc) + timedelta(days=days_to_completion)
    ).date()

    return {
        "pending_commits": pending,
        "avg_cost_per_commit": round(avg_cost, 4),
        "total_cost_to_process_all": round(total_cost, 2),
        "can_process_all": can_process,
        "processable_with_budget": int(budget_remaining_usd / avg_cost) if avg_cost > 0 else pending,
        "processing_rate_per_day": processing_rate_per_day,
        "days_to_completion": round(days_to_completion, 1),
        "completion_date": str(completion_date),
        "budget_remaining": round(budget_remaining_usd - total_cost, 2),
        "confidence": 0.85,  # Based on historical variability
    }


async def predict_month_end(
    repo_id: str,
    budget_total_usd: float = 100.0,
) -> dict[str, Any]:
    """Predict month-end costs and processing completion.
    
    Returns:
    {
        "current_spend": 23.45,
        "projected_end_spend": 95.00,
        "commits_explained_this_month": 200,
        "commits_explained_so_far": 150,
        "completion_confidence": 0.90,
        "recommendation": "on_track"
    }
    
    Args:
        repo_id: Repository ID
        budget_total_usd: Total monthly budget
    
    Returns:
        Month-end projection
    """
    from prism.core.cost_estimation import get_monthly_spending

    # Get current spending
    spending = await get_monthly_spending()
    current_spend = sum(spending.values())

    # Get pending
    pending = await get_pending_commit_count(repo_id)
    avg_cost = await get_cost_per_commit_average()

    # Project to end of month (assume 25 days left out of 30)
    days_elapsed = datetime.now(timezone.utc).day
    days_remaining = 30 - days_elapsed
    days_elapsed = max(1, days_elapsed)

    # Daily burn rate
    daily_rate = current_spend / days_elapsed

    # Projected end spend
    projected_total = current_spend + (daily_rate * days_remaining)
    projected_total = min(projected_total, budget_total_usd)  # Cap at budget

    # Commits explained so far
    from prism.worker.explain import explanation_counts

    counts = await explanation_counts(repo_id)
    explained_so_far = counts.get("explained", 0)

    # Projected total (linear extrapolation)
    if daily_rate > 0:
        daily_commits = explained_so_far / days_elapsed
        projected_commits = int(explained_so_far + (daily_commits * days_remaining))
    else:
        projected_commits = explained_so_far

    # Recommendation
    if projected_total <= budget_total_usd * 0.8:
        recommendation = "on_track"
        confidence = 0.95
    elif projected_total <= budget_total_usd:
        recommendation = "at_limit"
        confidence = 0.85
    else:
        recommendation = "over_budget"
        confidence = 0.70

    return {
        "current_spend": round(current_spend, 2),
        "projected_end_spend": round(projected_total, 2),
        "budget_total": budget_total_usd,
        "daily_burn_rate": round(daily_rate, 2),
        "commits_explained_so_far": explained_so_far,
        "projected_month_total": projected_commits,
        "pending_commits": pending,
        "completion_confidence": confidence,
        "recommendation": recommendation,
        "days_remaining": days_remaining,
    }


async def get_cost_forecast_api(
    repo_id: str,
    budget_total_usd: float = 100.0,
    budget_remaining_usd: float | None = None,
) -> dict[str, Any]:
    """Complete cost forecast API endpoint.
    
    Combines predictions and month-end projections.
    
    Args:
        repo_id: Repository ID
        budget_total_usd: Total monthly budget
        budget_remaining_usd: Budget remaining (calculates if None)
    
    Returns:
        Complete forecast dictionary
    """
    from prism.core.cost_estimation import get_monthly_spending

    # Calculate remaining if not provided
    if budget_remaining_usd is None:
        spending = await get_monthly_spending()
        current_spend = sum(spending.values())
        budget_remaining_usd = max(0, budget_total_usd - current_spend)

    predictions = await predict_costs(repo_id, budget_remaining_usd)
    month_end = await predict_month_end(repo_id, budget_total_usd)

    return {
        "forecast_generated_at": datetime.now(timezone.utc).isoformat(),
        "near_term": predictions,  # What to expect this week
        "month_end": month_end,  # Month-end projection
        "alerts": _generate_alerts(predictions, month_end),
    }


def _generate_alerts(
    predictions: dict[str, Any],
    month_end: dict[str, Any],
) -> list[dict[str, str]]:
    """Generate alerts based on projections.
    
    Returns list of alert dictionaries with severity and message.
    """
    alerts = []

    # Over budget alert
    if month_end["projected_end_spend"] > month_end["budget_total"]:
        alerts.append({
            "severity": "warning",
            "message": f"Projected to exceed budget by ${month_end['projected_end_spend'] - month_end['budget_total']:.2f}",
        })

    # At limit alert
    if 0.8 <= (month_end["projected_end_spend"] / month_end["budget_total"]) < 1.0:
        alerts.append({
            "severity": "info",
            "message": f"Budget utilization at {month_end['projected_end_spend'] / month_end['budget_total'] * 100:.0f}% - approaching limit",
        })

    # Can't process all alert
    if not predictions["can_process_all"]:
        shortfall = predictions["total_cost_to_process_all"] - (predictions["budget_remaining"] + (predictions["total_cost_to_process_all"] - predictions["total_cost_to_process_all"]))
        alerts.append({
            "severity": "info",
            "message": f"Cannot process all pending commits ({predictions['pending_commits']}) with remaining budget. Consider deferring non-critical explanations.",
        })

    return alerts
