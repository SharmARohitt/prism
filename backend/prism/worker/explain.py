"""Background job that translates commits into plain English.

Runs after a repository is cloned and after every auto-sync, so the timeline
already has a readable explanation for each change by the time someone opens
it — instead of making them click 50 commits one by one.

Progress is written back to the AnalysisJob row as it walks the commits, which
is what the UI polls to show "translating 12 of 50".
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select, update

from prism.core.evidence import gather_index_evidence
from prism.core.explanation import explain_detailed
from prism.core.explanation_history import append_explanation
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    EXPLAIN_VERSION,
    CommitFacts,
    context_for,
    model_stamp,
)
from prism.core.git_mirror import GitMirror
from prism.database import get_session
from prism.llm.provider import StubProvider, get_available_provider
from prism.logging_config import get_logger
from prism.models import AnalysisJob, Commit, ExplanationVersion, JobType, Repository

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


async def handle_explain_commits(job_data: dict) -> dict[str, Any]:
    """Generate and cache an explanation for every commit that lacks one.

    Commits already described by an older wording, or by the deterministic
    fallback while a real LLM is now reachable, are re-described - so quality
    improves on its own once Ollama comes back up, and a wording fix spreads
    through old history. A real model's text is never replaced by the fallback.
    """
    repo_id = job_data["repository_id"]
    job_id = job_data.get("job_id", "")

    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_id))
        ).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")
        url = repo.url
        mirror_path = repo.mirror_path
        branch_context = repo.selected_branch or repo.default_branch

    provider = await get_available_provider()
    is_stub = isinstance(provider, StubProvider)
    # What a freshly described row would be stamped with right now.
    wanted = DETERMINISTIC_STAMP if is_stub else model_stamp(provider, True)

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
    outdated = current_stamp.is_(None) | (current_stamp != wanted)
    if is_stub:
        outdated = (
            current_stamp.like("deterministic%")
            | current_stamp.like("legacy-cache%")
        ) & (current_stamp != wanted)

    async with get_session() as session:
        pending = (
            await session.execute(
                select(Commit)
                .where(Commit.repository_id == repo_id)
                .where(unexplained | outdated)
                .order_by(Commit.committed_at.desc().nulls_last())
                .limit(BATCH_LIMIT)
            )
        ).scalars().all()

    counts = await explanation_counts(repo_id)
    if not pending:
        return {**counts, "generated": 0, "provider": provider.model_name}

    # Evidence gathering is provider-independent. GitMirror only reads an
    # existing mirror here; gather_diff_context falls back without cloning when
    # no mirror data is available.
    mirror = GitMirror(repo_id, url, mirror_path)
    generated = 0
    llm_used = 0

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
            detail, used_llm = await explain_detailed(ctx, provider)
        except Exception as e:
            logger.warning("explain_commit_failed", sha=commit.sha[:12], error=str(e))
            continue

        try:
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
                )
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
        provider=provider.model_name,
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

    return {**counts, "generated": generated, "provider": provider.model_name}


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
