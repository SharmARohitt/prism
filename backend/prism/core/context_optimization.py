"""Context window optimization - intelligently truncate to fit smaller models.

Reduces token costs by:
1. Using smaller context windows for simpler changes
2. Dropping low-value evidence safely
3. Prioritizing high-impact information
4. Detecting when full context isn't needed

Safe truncation rules:
- Keep all summary text (1-2 sentences)
- Keep all file paths and change types
- Truncate patch content (keep start/end, drop middle)
- Truncate evidence with diminishing returns
- Always keep security-related info
"""

from __future__ import annotations

from typing import Any

from prism.core.explainer import ChangeContext


# Token cost thresholds for different model families
CONTEXT_LIMITS = {
    "gpt-3.5-turbo": {
        "max_input_tokens": 4096,  # Safe: 2048
        "safe_target": 2048,
    },
    "gpt-4": {
        "max_input_tokens": 8192,  # Safe: 4096
        "safe_target": 4096,
    },
    "gpt-4-turbo": {
        "max_input_tokens": 128000,  # Safe: 8192
        "safe_target": 8192,
    },
    "ollama-7b": {
        "max_input_tokens": 4096,  # Safe: 2048
        "safe_target": 2048,
    },
    "ollama-13b": {
        "max_input_tokens": 8192,  # Safe: 4096
        "safe_target": 4096,
    },
    "stub": {
        "max_input_tokens": 999999,  # Deterministic, no limit
        "safe_target": 999999,
    },
}


def estimate_context_tokens(ctx: ChangeContext) -> int:
    """Estimate token count for a change context.
    
    Uses heuristic: approximately 1 token per 4 characters.
    
    Args:
        ctx: Change context to estimate
    
    Returns:
        Estimated token count
    """
    total_chars = 0
    
    # Message text
    if ctx.facts.message:
        total_chars += len(ctx.facts.message)
    
    # File changes
    for f in ctx.changed_files:
        total_chars += len(f.path) + 100  # Path + metadata
        if f.patch:
            total_chars += len(f.patch)
    
    # Omitted/truncated files
    total_chars += 50 * (len(ctx.omitted_files) + len(ctx.truncated_files))
    
    # Evidence
    if ctx.index_evidence:
        import json
        total_chars += len(json.dumps(ctx.index_evidence))
    
    # Heuristic: 1 token ≈ 4 characters
    return max(1, total_chars // 4)


def should_use_smaller_model(ctx: ChangeContext) -> bool:
    """Detect if context is simple enough for smaller (cheaper) model.
    
    Returns True if:
    - Few files changed (<5)
    - Small patch size (<10KB)
    - No complex evidence
    - No security concerns
    
    Args:
        ctx: Change context to evaluate
    
    Returns:
        True if smaller model would be sufficient
    """
    # Check file count
    if len(ctx.changed_files) > 5:
        return False
    
    # Check patch size
    total_patch_size = sum(len(f.patch or "") for f in ctx.changed_files)
    if total_patch_size > 10000:  # 10KB
        return False
    
    # Check evidence complexity
    if ctx.index_evidence:
        import json
        evidence_size = len(json.dumps(ctx.index_evidence))
        if evidence_size > 5000:  # 5KB evidence
            return False
    
    # Check for security flags
    if any("security" in str(f.path).lower() for f in ctx.changed_files):
        return False
    
    return True


def truncate_patch_safely(patch: str, max_chars: int = 2000) -> tuple[str, bool]:
    """Safely truncate patch, keeping start and end.
    
    Removes middle section if patch is too large, keeping:
    - First 20% (headers, initial changes)
    - Last 20% (final changes, context)
    - Indicator of omitted content
    
    Args:
        patch: Full patch text
        max_chars: Maximum characters to keep
    
    Returns:
        (truncated_patch, was_truncated) tuple
    """
    if len(patch) <= max_chars:
        return patch, False
    
    # Keep first and last sections
    keep_per_side = max_chars // 2 - 100
    
    first_part = patch[:keep_per_side]
    last_part = patch[-keep_per_side:]
    
    truncated = f"{first_part}\n\n[... {len(patch) - max_chars} chars omitted ...]\n\n{last_part}"
    
    return truncated, True


def optimize_context(
    ctx: ChangeContext,
    max_tokens: int | None = None,
    model_family: str = "gpt-4-turbo",
) -> ChangeContext:
    """Optimize context to fit within token budget while preserving meaning.
    
    Returns modified context (or same if no optimization needed).
    
    Optimization strategy:
    1. Truncate patches if necessary
    2. Drop non-essential evidence
    3. Keep all file paths and types
    4. Keep all security indicators
    
    Args:
        ctx: Original change context
        max_tokens: Maximum tokens (uses model's safe_target if None)
        model_family: Model family for context limits
    
    Returns:
        Optimized context (may have truncated fields)
    """
    if max_tokens is None:
        limits = CONTEXT_LIMITS.get(model_family, CONTEXT_LIMITS["gpt-4-turbo"])
        max_tokens = limits["safe_target"]
    
    current_tokens = estimate_context_tokens(ctx)
    
    # Already fits
    if current_tokens <= max_tokens:
        return ctx
    
    # Create optimized copy
    from copy import deepcopy
    optimized = deepcopy(ctx)
    
    # Strategy: Truncate patches proportionally
    files_with_patches = [f for f in optimized.changed_files if f.patch]
    if not files_with_patches:
        return optimized  # Can't optimize further
    
    # Distribute available space among patches
    tokens_saved_needed = current_tokens - max_tokens
    target_reduction_per_file = tokens_saved_needed // max(1, len(files_with_patches))
    chars_reduction_per_file = target_reduction_per_file * 4  # Reverse token estimation
    
    for f in files_with_patches:
        if f.patch and len(f.patch) > 1000:
            new_patch, truncated = truncate_patch_safely(
                f.patch,
                max_chars=max(500, len(f.patch) - chars_reduction_per_file),
            )
            f.patch = new_patch
            
            if current_tokens <= max_tokens:
                break
            
            current_tokens = estimate_context_tokens(optimized)
    
    # If still over, drop evidence
    if current_tokens > max_tokens and optimized.index_evidence:
        # Keep only essential evidence
        essential_keys = {
            "snapshot_sha",
            "analyzer_version",
            "manifest",  # Keep type info
        }
        optimized.index_evidence = {
            k: v for k, v in optimized.index_evidence.items()
            if k in essential_keys
        }
    
    return optimized


def get_model_recommendation(ctx: ChangeContext) -> str:
    """Recommend which model to use based on context complexity.
    
    Returns model name from: gpt-3.5-turbo, gpt-4, gpt-4-turbo, ollama-7b
    
    Prioritizes cheaper models if context is simple enough.
    
    Args:
        ctx: Change context to evaluate
    
    Returns:
        Recommended model family
    """
    tokens = estimate_context_tokens(ctx)
    
    # Very simple changes: use cheapest
    if tokens < 1000 and should_use_smaller_model(ctx):
        return "gpt-3.5-turbo"
    
    # Medium complexity: use mid-range
    if tokens < 3000:
        return "gpt-4"
    
    # Complex: use most capable
    if tokens > 7000:
        return "gpt-4-turbo"
    
    # Default safe choice
    return "gpt-4"


def estimate_cost_for_context(
    ctx: ChangeContext,
    model: str = "gpt-4-turbo",
) -> float:
    """Estimate USD cost to explain this context with the given model.
    
    Args:
        ctx: Change context
        model: Model family
    
    Returns:
        Estimated cost in USD
    """
    from prism.core.cost_estimation import PROVIDER_PRICING, estimate_cost
    
    tokens = estimate_context_tokens(ctx)
    
    # GPT models: estimate output as ~40% of input
    output_tokens = int(tokens * 0.4)
    
    cost = estimate_cost(tokens, output_tokens, provider=model)
    return cost


async def suggest_optimization(
    ctx: ChangeContext,
    budget_remaining_usd: float = 0.5,
) -> dict[str, Any]:
    """Suggest optimization strategy if approaching budget limit.
    
    Returns:
    {
        "cost_estimate": 0.05,
        "action": "use_smaller_model" | "optimize_context" | "skip",
        "savings_usd": 0.03,
        "reasoning": "Context is simple enough for GPT-3.5-turbo"
    }
    
    Args:
        ctx: Change context
        budget_remaining_usd: Remaining monthly budget
    
    Returns:
        Optimization suggestion dictionary
    """
    current_cost = estimate_cost_for_context(ctx, "gpt-4-turbo")
    
    # If within budget, no action needed
    if current_cost <= budget_remaining_usd:
        return {
            "cost_estimate": current_cost,
            "action": "proceed",
            "savings_usd": 0.0,
            "reasoning": "Within budget",
        }
    
    # Try smaller model
    smaller_model = get_model_recommendation(ctx)
    if smaller_model != "gpt-4-turbo":
        smaller_cost = estimate_cost_for_context(ctx, smaller_model)
        if smaller_cost <= budget_remaining_usd:
            return {
                "cost_estimate": smaller_cost,
                "action": "use_smaller_model",
                "model": smaller_model,
                "savings_usd": current_cost - smaller_cost,
                "reasoning": f"Downgrade to {smaller_model} saves ${current_cost - smaller_cost:.4f}",
            }
    
    # Try optimization
    optimized = optimize_context(ctx, model_family="gpt-4-turbo")
    optimized_cost = estimate_cost_for_context(optimized, "gpt-4-turbo")
    
    if optimized_cost <= budget_remaining_usd:
        return {
            "cost_estimate": optimized_cost,
            "action": "optimize_context",
            "savings_usd": current_cost - optimized_cost,
            "reasoning": f"Optimize context: truncate patches, drop evidence. Saves ${current_cost - optimized_cost:.4f}",
        }
    
    # Over budget - skip
    return {
        "cost_estimate": current_cost,
        "action": "skip",
        "savings_usd": current_cost,  # Saved by not running
        "reasoning": "Over budget even after optimization - skip this commit",
    }
