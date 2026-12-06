"""Credit Optimizer: Orchestrates all Phase 2-3 optimizations intelligently.

Coordinates:
- Similarity hashing + deduplication
- Context optimization + model selection
- Batch processing + cost awareness
- Provider selection + fallback
- Trivial detection + filtering
- Cross-branch reuse
- Budget enforcement

Makes real-time decisions to minimize credits while preserving accuracy.
"""

from __future__ import annotations

from typing import Any

from prism.core.context_optimization import (
    estimate_context_tokens,
    estimate_cost_for_context,
    optimize_context,
    should_use_smaller_model,
)
from prism.core.cost_estimation import check_budget_exceeded
from prism.core.cross_branch_reuse import suggest_branch_reuse
from prism.core.similarity_hashing import find_similar_explanations
from prism.core.smart_batching import categorize_commits_by_cost
from prism.core.smart_provider_retry import suggest_cheaper_provider
from prism.core.trivial_change_detector import should_skip_commit


class ExplanationDecision:
    """Decision object returned by optimizer."""

    def __init__(
        self,
        commit_sha: str,
        action: str,  # "explain" | "skip" | "reuse" | "downgrade" | "defer"
        reason: str,
        estimated_cost: float = 0.0,
        recommended_model: str | None = None,
        optimization_applied: str | None = None,
    ):
        self.commit_sha = commit_sha
        self.action = action  # Main decision
        self.reason = reason  # Why this decision
        self.estimated_cost = estimated_cost
        self.recommended_model = recommended_model
        self.optimization_applied = optimization_applied
        self.savings_from_optimization = 0.0

    def __repr__(self) -> str:
        return f"ExplanationDecision({self.commit_sha[:8]}, {self.action}, {self.reason})"


async def make_explanation_decision(
    repo_id: str,
    commit: Any,
    context: Any,
    budget_remaining_usd: float = 10.0,
    allow_optimization: bool = True,
    allow_reuse: bool = True,
    allow_deferral: bool = True,
) -> ExplanationDecision:
    """Make intelligent decision about how to handle this commit's explanation.

    Decision hierarchy:
    1. Skip if trivial (formatting, comments, etc)
    2. Reuse if similar explanation exists
    3. Downgrade model if simple enough
    4. Optimize context if too large
    5. Defer if budget tight
    6. Explain normally (if budget allows)

    Args:
        repo_id: Repository ID
        commit: Commit object
        context: Change context
        budget_remaining_usd: Monthly budget remaining
        allow_optimization: Allow context optimization?
        allow_reuse: Allow reusing similar explanations?
        allow_deferral: Allow deferring to next month?

    Returns:
        ExplanationDecision with action and reasoning
    """
    commit_sha = commit.sha

    # Step 1: Check if trivial
    should_skip, skip_reason = should_skip_commit(context)
    if should_skip:
        return ExplanationDecision(
            commit_sha,
            action="skip",
            reason=f"Trivial change: {skip_reason}",
            estimated_cost=0.0,
        )

    # Step 2: Check for similar/reusable explanations
    if allow_reuse:
        # Try exact dedup cache first (from Phase 2)
        from prism.worker.explain import get_cached_explanation
        from prism.core.explanation_history import context_hash as exact_hash

        exact_ctx_hash = exact_hash(context)
        cached_id = await get_cached_explanation(repo_id, exact_ctx_hash)

        if cached_id:
            return ExplanationDecision(
                commit_sha,
                action="reuse",
                reason="Exact cache hit (identical diff)",
                estimated_cost=0.0,
                optimization_applied="exact_dedup",
            )

        # Try similar explanations (Phase 3)
        similar = await find_similar_explanations(repo_id, context, threshold=0.90)
        if similar:
            exp_id, score = similar[0]
            # Estimate savings from reusing
            full_cost = estimate_cost_for_context(context, "gpt-4-turbo")
            return ExplanationDecision(
                commit_sha,
                action="reuse",
                reason=f"Similar explanation found (score: {score:.2f})",
                estimated_cost=0.0,
                optimization_applied="similarity_match",
            )

    # Step 3: Try branch reuse (Phase 3)
    if allow_reuse:
        branch_suggestion = await suggest_branch_reuse(repo_id, commit_sha)
        if branch_suggestion:
            return ExplanationDecision(
                commit_sha,
                action="reuse",
                reason=f"Reuse from {branch_suggestion['source_branch']}",
                estimated_cost=0.0,
                optimization_applied="cross_branch_reuse",
            )

    # Step 4: Estimate cost and check if model downgrade possible
    full_cost = estimate_cost_for_context(context, "gpt-4-turbo")
    optimized_model = None

    if allow_optimization and should_use_smaller_model(context):
        # Try cheaper model
        optimized_model = "gpt-3.5-turbo"
        optimized_cost = estimate_cost_for_context(context, optimized_model)

        if optimized_cost < full_cost:
            savings = full_cost - optimized_cost

            # Check if still within budget
            if optimized_cost <= budget_remaining_usd:
                return ExplanationDecision(
                    commit_sha,
                    action="explain",
                    reason=f"Use {optimized_model} (saves ${savings:.4f})",
                    estimated_cost=optimized_cost,
                    recommended_model=optimized_model,
                    optimization_applied="model_downgrade",
                )

    # Step 5: Check if we can explain with optimization
    if allow_optimization:
        optimized_ctx = optimize_context(context, model_family="gpt-4-turbo")
        optimized_tokens = estimate_context_tokens(optimized_ctx)
        optimized_cost = estimate_cost_for_context(optimized_ctx, "gpt-4-turbo")

        if optimized_cost < full_cost:
            savings = full_cost - optimized_cost

            if optimized_cost <= budget_remaining_usd:
                return ExplanationDecision(
                    commit_sha,
                    action="explain",
                    reason=f"Optimize context (truncate patch, drop evidence) - saves ${savings:.4f}",
                    estimated_cost=optimized_cost,
                    recommended_model="gpt-4-turbo",
                    optimization_applied="context_optimization",
                )

    # Step 6: Check budget for normal explanation
    if full_cost <= budget_remaining_usd:
        return ExplanationDecision(
            commit_sha,
            action="explain",
            reason="Budget allows normal explanation",
            estimated_cost=full_cost,
            recommended_model="gpt-4-turbo",
        )

    # Step 7: Check if we can defer to next month
    if allow_deferral and budget_remaining_usd < 1.0:  # Very low budget
        return ExplanationDecision(
            commit_sha,
            action="defer",
            reason=f"Over budget (${full_cost:.4f} > ${budget_remaining_usd:.4f}). Defer to next month.",
            estimated_cost=full_cost,
        )

    # Step 8: Last resort - use deterministic fallback (always free)
    return ExplanationDecision(
        commit_sha,
        action="explain",
        reason="Use deterministic fallback (always available, free)",
        estimated_cost=0.0,
        recommended_model="stub",
    )


async def plan_batch_explanations(
    repo_id: str,
    pending_commits: list[tuple[Any, Any]],  # (commit, context) tuples
    budget_remaining_usd: float = 10.0,
) -> dict[str, Any]:
    """Plan entire batch of explanations with cost optimization.

    Returns breakdown of:
    - Skip (trivial): 0 cost
    - Reuse (cached/similar): 0 cost
    - Downgrade (smaller model): reduced cost
    - Optimize (truncate): reduced cost
    - Normal: full cost
    - Defer (over budget): 0 cost (deferred)
    - Fallback (deterministic): 0 cost

    Args:
        repo_id: Repository ID
        pending_commits: List of (commit, context) to process
        budget_remaining_usd: Monthly budget remaining

    Returns:
        Plan dictionary with breakdown and recommendations
    """
    plan = {
        "total_commits": len(pending_commits),
        "decisions": [],
        "cost_breakdown": {
            "skip": 0.0,
            "reuse": 0.0,
            "downgrade": 0.0,
            "optimize": 0.0,
            "normal": 0.0,
            "defer": 0.0,
            "fallback": 0.0,
        },
        "action_breakdown": {
            "skip": 0,
            "reuse": 0,
            "explain": 0,
            "defer": 0,
        },
        "total_estimated_cost": 0.0,
        "can_complete_all": False,
        "recommendations": [],
    }

    running_budget = budget_remaining_usd

    for commit, context in pending_commits:
        decision = await make_explanation_decision(
            repo_id,
            commit,
            context,
            budget_remaining_usd=running_budget,
        )

        plan["decisions"].append(
            {
                "sha": commit.sha[:8],
                "action": decision.action,
                "reason": decision.reason,
                "cost": decision.estimated_cost,
                "model": decision.recommended_model,
                "optimization": decision.optimization_applied,
            }
        )

        # Track breakdown
        if decision.action == "skip":
            plan["action_breakdown"]["skip"] += 1
        elif decision.action == "reuse":
            plan["action_breakdown"]["reuse"] += 1
            plan["cost_breakdown"]["reuse"] += 0.0
        elif decision.action == "defer":
            plan["action_breakdown"]["defer"] += 1
        elif decision.action == "explain":
            plan["action_breakdown"]["explain"] += 1

            if decision.optimization_applied == "model_downgrade":
                plan["cost_breakdown"]["downgrade"] += decision.estimated_cost
            elif decision.optimization_applied == "context_optimization":
                plan["cost_breakdown"]["optimize"] += decision.estimated_cost
            elif decision.recommended_model == "stub":
                plan["cost_breakdown"]["fallback"] += decision.estimated_cost
            else:
                plan["cost_breakdown"]["normal"] += decision.estimated_cost

            running_budget -= decision.estimated_cost

    plan["total_estimated_cost"] = (
        plan["cost_breakdown"]["downgrade"]
        + plan["cost_breakdown"]["optimize"]
        + plan["cost_breakdown"]["normal"]
        + plan["cost_breakdown"]["fallback"]
    )
    plan["can_complete_all"] = (
        plan["total_estimated_cost"] <= budget_remaining_usd
        and plan["action_breakdown"]["defer"] == 0
    )

    # Generate recommendations
    if plan["action_breakdown"]["skip"] > 0:
        plan["recommendations"].append(
            f"Skip {plan['action_breakdown']['skip']} trivial changes (save ${plan['action_breakdown']['skip'] * 0.03:.2f})"
        )

    if plan["action_breakdown"]["reuse"] > 0:
        plan["recommendations"].append(
            f"Reuse {plan['action_breakdown']['reuse']} cached/similar (save ${plan['action_breakdown']['reuse'] * 0.03:.2f})"
        )

    if plan["cost_breakdown"]["downgrade"] > 0:
        downgrade_count = sum(
            1 for d in plan["decisions"] if d["optimization"] == "model_downgrade"
        )
        saved = (downgrade_count * 0.03) - plan["cost_breakdown"]["downgrade"]
        plan["recommendations"].append(
            f"Downgrade {downgrade_count} to GPT-3.5-turbo (save ${saved:.2f})"
        )

    if plan["cost_breakdown"]["optimize"] > 0:
        optimize_count = sum(
            1 for d in plan["decisions"] if d["optimization"] == "context_optimization"
        )
        saved = (optimize_count * 0.03) - plan["cost_breakdown"]["optimize"]
        plan["recommendations"].append(
            f"Optimize context for {optimize_count} commits (save ${saved:.2f})"
        )

    if not plan["can_complete_all"]:
        processable = sum(
            1
            for d in plan["decisions"]
            if d["action"] != "defer"
        )
        plan["recommendations"].append(
            f"Over budget: {plan['action_breakdown']['defer']} commits deferred to next month"
        )

    return plan


def calculate_total_savings(plan: dict[str, Any]) -> dict[str, Any]:
    """Calculate savings from optimizations compared to no optimization.

    Args:
        plan: Plan dictionary from plan_batch_explanations

    Returns:
        Savings summary
    """
    # Calculate what costs would be with no optimization
    full_cost_per_commit = 0.03  # Approximate GPT-4 average

    no_optimization_cost = (
        full_cost_per_commit * plan["action_breakdown"]["explain"]
    )

    actual_cost = plan["total_estimated_cost"]
    absolute_savings = no_optimization_cost - actual_cost
    percentage_savings = (
        (absolute_savings / no_optimization_cost * 100)
        if no_optimization_cost > 0
        else 0
    )

    return {
        "cost_without_optimization": round(no_optimization_cost, 2),
        "cost_with_optimization": round(actual_cost, 2),
        "absolute_savings_usd": round(absolute_savings, 2),
        "percentage_savings": round(percentage_savings, 1),
        "breakdown": {
            "skip_savings": round(
                plan["action_breakdown"]["skip"] * full_cost_per_commit, 2
            ),
            "reuse_savings": round(
                plan["action_breakdown"]["reuse"] * full_cost_per_commit, 2
            ),
            "downgrade_savings": round(
                (plan["action_breakdown"]["explain"] * full_cost_per_commit)
                - (plan["cost_breakdown"]["downgrade"])
                if plan["cost_breakdown"]["downgrade"] > 0
                else 0,
                2,
            ),
            "optimize_savings": round(
                (plan["action_breakdown"]["explain"] * full_cost_per_commit)
                - (plan["cost_breakdown"]["optimize"])
                if plan["cost_breakdown"]["optimize"] > 0
                else 0,
                2,
            ),
        },
    }
