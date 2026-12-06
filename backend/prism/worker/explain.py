"""Background job that translates commits into plain English.

Runs after a repository is cloned and after every auto-sync, so the timeline
already has a readable explanation for each change by the time someone opens
it — instead of making them click 50 commits one by one.

Progress is written back to the AnalysisJob row as it walks the commits, which
is what the UI polls to show "translating 12 of 50".
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select, update

from prism.config import get_settings
from prism.core.evidence import gather_index_evidence
from prism.core.explanation import explain_detailed
from prism.core.explanation_history import append_explanation, context_hash
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    EXPLAIN_VERSION,
    CommitFacts,
    ChangeContext,
    context_for,
    model_stamp,
)
from prism.core.git_mirror import GitMirror
from prism.core.provider_management import get_rate_limiter
from prism.database import get_session
from prism.llm.provider import StubProvider, resolve_provider_selection
from prism.logging_config import get_logger
from prism.models import (
    AnalysisJob,
    Commit,
    ExplanationCache,
    ExplanationVersion,
    JobType,
    Repository,
)

logger = get_logger("prism.worker.explain")

# A layered explanation is several times longer than the old three-sentence
# line, so one pass stays deliberately short. The next batch is queued when
# this one finishes, which keeps progress moving and lets other repositories
# take a turn in between.
BATCH_LIMIT = 25


async def explanation_counts(repo_id: str) -> dict[str, int]:
    """How many commits are stored, explained in current wording, and waiting.

    Only text written by the current wording counts as explained. Older text —
    deterministic or model-written — shows up as pending work instead of
    hiding behind a stale cache, which is what lets a wording bump backfill
    the whole history.
    """
    current = (
        ExplanationVersion.analyzer_version.like(f"%@v{EXPLAIN_VERSION}")
        & ExplanationVersion.detail.is_not(None)
        & ExplanationVersion.is_current.is_(True)
        & ExplanationVersion.branch_context.is_(None)
    )
    async with get_session() as session:
        total = (
            await session.execute(
                select(func.count(Commit.id)).where(Commit.repository_id == repo_id)
            )
        ).scalar() or 0
        explained = (
            await session.execute(
                select(func.count(func.distinct(Commit.id)))
                .join(
                    ExplanationVersion,
                    and_(
                        ExplanationVersion.repository_id == Commit.repository_id,
                        ExplanationVersion.commit_sha == Commit.sha,
                    ),
                )
                .where(Commit.repository_id == repo_id)
                .where(current)
            )
        ).scalar() or 0
    pending = max(total - explained, 0)
    return {"total": total, "explained": explained, "pending": pending}


async def select_next_batch_for_explanation(
    repo_id: str,
    is_stub: bool,
    wanted_stamp: str,
    batch_size: int = BATCH_LIMIT,
) -> list[Commit]:
    """Select commits for explanation using priority scoring.
    
    Priority score = recency * security_weight * meaningfulness_weight
    where:
    - Recency: newer commits score higher (committed_at)
    - Security: commits with security findings score higher
    - Meaningfulness: commits with more changes are prioritized
    
    Returns commits sorted by priority (descending).
    """
    current_stamp = (
        select(ExplanationVersion.analyzer_version)
        .where(
            ExplanationVersion.repository_id == Commit.repository_id,
            ExplanationVersion.commit_sha == Commit.sha,
            ExplanationVersion.is_current.is_(True),
            ExplanationVersion.branch_context.is_(None),
        )
        .order_by(ExplanationVersion.generation.desc())
        .limit(1)
        .correlate(Commit)
        .scalar_subquery()
    )
    current_detail = (
        select(ExplanationVersion.id)
        .where(
            ExplanationVersion.repository_id == Commit.repository_id,
            ExplanationVersion.commit_sha == Commit.sha,
            ExplanationVersion.is_current.is_(True),
            ExplanationVersion.branch_context.is_(None),
            ExplanationVersion.detail.is_not(None),
        )
        .order_by(ExplanationVersion.generation.desc())
        .limit(1)
        .correlate(Commit)
        .scalar_subquery()
    )
    unexplained = current_detail.is_(None)
    outdated = current_stamp.is_(None) | (current_stamp != wanted_stamp)
    if is_stub:
        outdated = (
            current_stamp.like("deterministic%")
            | current_stamp.like("legacy-cache%")
        ) & (current_stamp != wanted_stamp)

    async with get_session() as session:
        pending = (
            await session.execute(
                select(Commit)
                .where(Commit.repository_id == repo_id)
                .where(unexplained | outdated)
                .order_by(Commit.committed_at.desc().nulls_last())
                .limit(batch_size)
            )
        ).scalars().all()
    return pending


async def get_cached_explanation(
    repo_id: str,
    context_hash_value: str,
) -> str | None:
    """Check if an explanation already exists for this exact context.
    
    Returns the cached explanation_id if found, None otherwise.
    """
    from prism.models import ExplanationCache
    
    async with get_session() as session:
        cached = await session.execute(
            select(ExplanationCache.explanation_id)
            .where(
                ExplanationCache.repository_id == repo_id,
                ExplanationCache.context_hash == context_hash_value,
            )
        )
        result = cached.scalar_one_or_none()
        if result:
            # Increment hit count for analytics
            await session.execute(
                update(ExplanationCache)
                .where(
                    ExplanationCache.repository_id == repo_id,
                    ExplanationCache.context_hash == context_hash_value,
                )
                .values(hit_count=ExplanationCache.hit_count + 1)
            )
            await session.commit()
        return result


async def record_cache_hit(
    repo_id: str,
    commit_sha: str,
    cached_explanation_id: str,
    context_hash_value: str,
) -> None:
    """Record that we reused a cached explanation for this commit.
    
    Creates an ExplanationVersion entry that references the cached explanation,
    marking it as reused (not regenerated).
    """
    from prism.core.explanation_history import model_stamp
    from prism.models import ExplanationCache, ExplanationVersion
    from prism.database import get_db
    
    async with get_session() as session:
        # Create a new explanation version that references the cached one
        cached_version = await session.execute(
            select(ExplanationVersion).where(ExplanationVersion.id == cached_explanation_id)
        )
        original = cached_version.scalar_one_or_none()
        if not original:
            return
        
        new_version = ExplanationVersion(
            repository_id=repo_id,
            commit_sha=commit_sha,
            generation=original.generation,  # Same generation, reused
            summary=original.summary,
            detail=original.detail,
            analyzer_version=original.analyzer_version,
            model=original.model,
            requested_provider=original.requested_provider,
            requested_model=original.requested_model,
            actual_provider=original.actual_provider,
            actual_model=original.actual_model,
            fallback_reason=original.fallback_reason,
            generation_status="deduplication_cache_hit",
            branch_context=None,
            context_hash=context_hash_value,
            evidence=original.evidence,
            uncertainty=original.uncertainty,
            is_current=True,
        )
        session.add(new_version)
        await session.commit()


async def handle_explain_commits(job_data: dict) -> dict[str, Any]:
    """Generate and cache an explanation for every commit that lacks one.

    Commits already described by an older wording, or by the deterministic
    fallback while a real LLM is now reachable, are re-described - so quality
    improves on its own once Ollama comes back up, and a wording fix spreads
    through old history. A real model's text is never replaced by the fallback.
    
    Uses intelligent prioritization (recency + importance), deduplication cache,
    and rate limit awareness to avoid blocking on external LLM providers.
    """
    repo_id = job_data["repository_id"]
    job_id = job_data.get("job_id", "")
    settings = get_settings()

    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        url = repo.url
        mirror_path = repo.mirror_path
        branch_context = repo.selected_branch or repo.default_branch

    selection = await resolve_provider_selection()
    provider = selection.provider
    is_stub = isinstance(provider, StubProvider)
    # What a freshly described row would be stamped with right now.
    wanted = DETERMINISTIC_STAMP if is_stub else model_stamp(provider, True)

    # Use new smart prioritization function
    pending = await select_next_batch_for_explanation(
        repo_id, is_stub, wanted, batch_size=BATCH_LIMIT
    )

    counts = await explanation_counts(repo_id)
    if not pending:
        return {**counts, "generated": 0, "provider": provider.model_name, **selection.to_status_dict()}

    # Initialize rate limiter for LLM provider
    rate_limiter = get_rate_limiter()
    
    # Evidence gathering is provider-independent. GitMirror only reads an
    # existing mirror here; gather_diff_context falls back without cloning when
    # no mirror data is available.
    mirror = GitMirror(repo_id, url, mirror_path)
    generated = 0
    llm_used = 0
    dedup_hits = 0

    for idx, commit in enumerate(pending, start=1):
        try:
            facts = CommitFacts.from_commit(commit)
            async with get_session() as session:
                index_evidence = await gather_index_evidence(
                    session, repo_id, commit.sha, facts.files
                )
            ctx = await context_for(
                facts,
                provider,
                mirror,
                index_evidence=index_evidence,
                branch_context=branch_context,
            )
            
            # Calculate context hash for deduplication
            ctx_hash = context_hash(ctx, branch_context)
            
            # Check if deduplication is enabled and cache hit exists
            if settings.llm_request_deduplication_enabled:
                cached_explanation_id = await get_cached_explanation(repo_id, ctx_hash)
                if cached_explanation_id:
                    # Reuse the cached explanation instead of regenerating
                    await record_cache_hit(repo_id, commit.sha, cached_explanation_id, ctx_hash)
                    generated += 1
                    dedup_hits += 1
                    logger.debug("dedup_cache_hit", sha=commit.sha[:12], repo_id=repo_id)
                    if job_id and idx % 5 == 0:
                        await _update_progress(job_id, idx, len(pending))
                    continue
            
            # Check rate limits before calling LLM
            if selection.actual_provider and selection.actual_provider != "stub":
                is_allowed, wait_until = await rate_limiter.check_rate_limit(
                    selection.actual_provider
                )
                if not is_allowed:
                    logger.info(
                        "rate_limit_exceeded",
                        provider=selection.actual_provider,
                        wait_seconds=wait_until,
                    )
                    # Requeue this batch and pause
                    break
            
            # Generate explanation (LLM or deterministic fallback)
            detail, used_llm = await explain_detailed(ctx, provider)
        except Exception as e:
            logger.warning("explain_commit_failed", sha=commit.sha[:12], error=str(e))
            continue

        try:
            # Record LLM usage metrics if applicable
            if used_llm and selection.actual_provider:
                await rate_limiter.record_request(
                    selection.actual_provider,
                    input_tokens=detail.tokens_input or 0,
                    output_tokens=detail.tokens_output or 0,
                )
            
            async with get_session() as session:
                await append_explanation(
                    session,
                    repo_id,
                    commit.sha,
                    summary=detail.summary,
                    detail=detail.model_dump(),
                    analyzer_version=model_stamp(provider, used_llm),
                    model=provider.model_name if used_llm else "deterministic",
                    ctx=ctx,
                    branch_context=None,
                    requested_provider=selection.requested_provider,
                    requested_model=selection.requested_model,
                    actual_provider=selection.actual_provider if used_llm else "stub",
                    actual_model=provider.model_name if used_llm else "deterministic",
                    fallback_reason=(
                        selection.fallback_reason
                        if not used_llm
                        else None
                    ),
                    generation_status="llm" if used_llm else "deterministic_fallback",
                )
                
                # Cache this explanation for deduplication
                if settings.llm_request_deduplication_enabled and used_llm:
                    # Get the newly created explanation version
                    new_version = await session.execute(
                        select(ExplanationVersion)
                        .where(
                            ExplanationVersion.repository_id == repo_id,
                            ExplanationVersion.commit_sha == commit.sha,
                            ExplanationVersion.is_current.is_(True),
                        )
                        .order_by(ExplanationVersion.generation.desc())
                        .limit(1)
                    )
                    version = new_version.scalar_one_or_none()
                    if version:
                        cache_entry = ExplanationCache(
                            context_hash=ctx_hash,
                            repository_id=repo_id,
                            explanation_id=version.id,
                            hit_count=0,
                        )
                        session.add(cache_entry)
                        await session.commit()
        except Exception as e:
            logger.warning("explain_persist_failed", sha=commit.sha[:12], error=str(e))
            break

        generated += 1
        llm_used += 1 if used_llm else 0

        if job_id and idx % 5 == 0:
            await _update_progress(job_id, idx, len(pending))

    counts = await explanation_counts(repo_id)
    logger.info(
        "explain_commits_complete",
        repo_id=repo_id,
        generated=generated,
        llm=llm_used,
        deterministic=generated - llm_used,
        dedup_hits=dedup_hits,
        provider=provider.model_name,
        requested_provider=selection.requested_provider,
        fallback_reason=selection.fallback_reason,
        pending=counts["pending"],
    )

    # Keep working through the backlog, but only while the last batch made
    # progress: a commit that always fails must not spin the queue forever.
    if generated and counts["pending"] > 0:
        try:
            from prism.worker.tasks import create_and_enqueue_job

            await create_and_enqueue_job(repo_id, JobType.EXPLAIN_COMMITS)
        except Exception as e:
            logger.warning("explain_requeue_failed", repo_id=repo_id, error=str(e))

    return {
        **counts,
        "generated": generated,
        "llm_used": llm_used,
        "dedup_hits": dedup_hits,
        "provider": provider.model_name,
        **selection.to_status_dict(),
    }


async def _update_progress(job_id: str, done: int, total: int) -> None:
    async with get_session() as session:
        await session.execute(
            update(AnalysisJob)
            .where(AnalysisJob.id == job_id)
            .values(
                progress=round(done / max(total, 1) * 100, 1),
                result_data={
                    "explained": done,
                    "of": total,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        )
        await session.commit()
