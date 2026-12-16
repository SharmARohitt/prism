"""Commit explanation API routes.

Two things live here:

* ``/explain`` for a single commit — cached on the Commit row after the first run.
* Repo-wide plain-English endpoints the monitoring UI uses:
  ``/commits/digest`` (what happened lately), ``/commits/explain-status``
  (progress of the background translation pass) and ``POST /commits/explain``
  (run that pass now).

Explanation generation itself is in :mod:`prism.core.explainer`, shared with the
worker, so a commit reads the same whether it was translated in the background
or asked for directly.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.branch_context import resolve_branch, resolve_repository
from prism.core.digest import generate_digest
from prism.core.evidence import gather_index_evidence
from prism.core.explanation import deterministic_detail, explain_detailed
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    CommitFacts,
    categorise,
    context_for,
    deterministic,
    is_current_stamp,
    model_stamp,
    touches_security,
)
from prism.core.explanation_history import (
    append_explanation,
    current_explanation,
    list_explanations,
    version_dict,
)
from prism.core.git_mirror import GitMirror, is_safe_file_path
from prism.core.provider_links import commit_external_url
from prism.database import get_db
from prism.llm.provider import StubProvider, get_available_provider, resolve_provider_selection
from prism.models import (
    AnalysisJob,
    Branch,
    Commit,
    CommitFileChange,
    CommitSecurityReview,
    JobStatus,
    JobType,
    PullRequest,
    Repository,
    branch_commits,
)
from prism.worker.branches import persist_commit_changes
from prism.worker.explain import explanation_counts

router = APIRouter(prefix="/api/repositories", tags=["commits"])
MAX_WINDOW_DAYS = 90
MAX_PATCH_CHARS = 30000


def _source_excerpt(content: str, start: int, end: int) -> tuple[int, list[str]]:
    lines = content.splitlines()
    return len(lines), lines[start - 1:end]


async def _require_repository(db: AsyncSession, repo_id: str):
    try:
        return await resolve_repository(db, repo_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _commit_dict(commit: Commit, repo: Repository | None = None) -> dict:
    facts = CommitFacts.from_commit(commit)
    # Always surface a plain-English explanation, never the raw commit message.
    # If the LLM or background worker has not generated one yet, build a
    # deterministic fallback instantly — it is honest and readable, and the
    # background worker will upgrade it later when Ollama is available.
    explanation = commit.explanation
    if not explanation:
        explanation = deterministic(facts)
    return {
        "id": commit.id,
        "sha": commit.sha,
        "short_sha": commit.sha[:12],
        "message": commit.message,
        "message_headline": commit.message.split("\n")[0][:120],
        "author_name": (commit.author_name or "").strip() or "Unknown author",
        "author_email": commit.author_email,
        "external_commit_url": commit_external_url(repo, commit.sha) if repo else None,
        "committed_at": commit.committed_at.isoformat() if commit.committed_at else None,
        "parent_shas": commit.parent_shas or [],
        "is_merge": commit.is_merge,
        "stats_additions": commit.stats_additions or 0,
        "stats_deletions": commit.stats_deletions or 0,
        "files_changed": commit.files_changed or [],
        "files_changed_count": len(commit.files_changed or []),
        "linked_pr": None,
        "extracted_pr_number": None,
        "category": categorise(facts),
        "security_relevant": touches_security(facts),
        "analysis_status": commit.analysis_status.value if commit.analysis_status else None,
        "analysis_version": commit.analysis_version,
        "explanation": explanation,
        "explanation_model": commit.explanation_model or ("deterministic" if not commit.explanation else None),
        "explanation_detail": commit.explanation_detail,
    }


async def _branch_filter(
    db: AsyncSession,
    repo_id: str,
    branch_name: str | None,
) -> Branch | None:
    if not branch_name:
        return None
    try:
        _, branch = await resolve_branch(db, repo_id, branch_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return branch


async def _require_commit(db: AsyncSession, repo_id: str, commit_sha: str) -> Commit:
    commit = (
        await db.execute(
            select(Commit).where(
                Commit.repository_id == repo_id,
                Commit.sha == commit_sha,
            )
        )
    ).scalar_one_or_none()
    if not commit:
        raise HTTPException(status_code=404, detail="Commit not found in index")
    return commit


async def _require_branch_membership(
    db: AsyncSession,
    branch: Branch | None,
    commit: Commit,
) -> None:
    if branch is None:
        return
    belongs = (
        await db.execute(
            select(branch_commits.c.commit_id)
            .where(
                branch_commits.c.branch_id == branch.id,
                branch_commits.c.commit_id == commit.id,
            )
            .limit(1)
        )
    ).first()
    if not belongs:
        raise HTTPException(status_code=409, detail="Commit is not part of the selected branch")


async def _ensure_commit_explanation(
    db: AsyncSession,
    repo,
    commit_sha: str,
    selected_branch: Branch | None,
):
    """Return stored explanation data without running slow model work in a page request."""
    version = await current_explanation(
        db,
        repo.id,
        commit_sha,
        branch_context=selected_branch.name if selected_branch else None,
        fallback_to_canonical=selected_branch is not None,
    )
    if (
        version
        and version.summary
        and isinstance(version.detail, dict)
        and version.detail
    ):
        return version

    return None



@router.get("/{repo_id}/commits")
async def list_commits(
    repo_id: str,
    branch: str | None = None,
    search: str | None = Query(None, max_length=200),
    days: int | None = Query(None, ge=1, le=MAX_WINDOW_DAYS),
    page: int | None = Query(None, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    limit: int = Query(200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Return stored history, or a paginated result when ``page`` is supplied."""
    repo = await _require_repository(db, repo_id)
    selected = await _branch_filter(db, repo_id, branch)
    conditions = [Commit.repository_id == repo_id]
    if selected:
        conditions.append(
            Commit.id.in_(
                select(branch_commits.c.commit_id).where(
                    branch_commits.c.branch_id == selected.id
                )
            )
        )
    if search:
        term = f"%{search.strip()}%"
        conditions.append(or_(
            Commit.message.ilike(term),
            Commit.author_name.ilike(term),
            Commit.sha.ilike(term),
        ))
    if days:
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
        conditions.append(Commit.committed_at >= cutoff)

    statement = select(Commit).where(*conditions).order_by(
        Commit.committed_at.desc().nulls_last(), Commit.sha.desc()
    )
    total = (
        await db.execute(select(func.count(Commit.id)).where(*conditions))
    ).scalar() or 0
    if page is None:
        rows = (await db.execute(statement.limit(limit))).scalars().all()
    else:
        rows = (
            await db.execute(statement.offset((page - 1) * page_size).limit(page_size))
        ).scalars().all()

    pull_requests = (
        await db.execute(select(PullRequest).where(PullRequest.repository_id == repo_id))
    ).scalars().all()
    pr_by_merge = {pr.merge_commit_sha: pr for pr in pull_requests if pr.merge_commit_sha}
    pr_by_head = {pr.head_sha: pr for pr in pull_requests if pr.head_sha}
    items = []
    for commit in rows:
        item = _commit_dict(commit, repo)
        linked = pr_by_merge.get(commit.sha) or pr_by_head.get(commit.sha)
        if linked:
            item["linked_pr"] = {
                "id": linked.id,
                "pr_number": linked.pr_number,
                "title": linked.title,
                "state": linked.state,
                "review_state": linked.review_state,
            }
        if not linked and commit.is_merge:
            match = re.search(r"Merge pull request #(\d+)", commit.message)
            if not match:
                match = re.search(r"\(#(\d+)\)\s*$", commit.message.split("\n")[0])
            if match:
                item["extracted_pr_number"] = int(match.group(1))
        items.append(item)

    if page is None:
        return {"commits": items, "total": total}
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
        "branch": selected.name if selected else branch,
        "days": days,
        "search": search,
    }


@router.get("/{repo_id}/commits/{commit_sha}/explain")
async def explain_commit(
    repo_id: str,
    commit_sha: str,
    refresh: bool = Query(False, description="Re-generate instead of returning the cache"),
    branch: str | None = Query(None, max_length=255),
    db: AsyncSession = Depends(get_db),
):
    """Return the current explanation or append a newly generated version."""
    repo = await _require_repository(db, repo_id)
    selected = await _branch_filter(db, repo_id, branch)
    commit = await _require_commit(db, repo_id, commit_sha)
    await _require_branch_membership(db, selected, commit)
    facts = CommitFacts.from_commit(commit)
    version = await current_explanation(
        db,
        repo_id,
        commit_sha,
        branch_context=selected.name if selected else None,
        fallback_to_canonical=selected is not None,
    )

    if (
        version
        and is_current_stamp(version.analyzer_version)
        and isinstance(version.detail, dict)
        and not refresh
    ):
        return {
            "sha": commit_sha,
            "explanation": version.summary,
            "detail": version.detail,
            "category": categorise(facts),
            "security_relevant": touches_security(facts),
            "cached": True,
            "model": version.model,
            "generation": version.generation,
            "context_hash": version.context_hash,
            "branch_context": version.branch_context,
            "analyzer_version": version.analyzer_version,
            "fallback_reason": version.fallback_reason,
        }

    selection = await resolve_provider_selection()
    provider = selection.provider
    branch_context = selected.name if selected else repo.selected_branch or repo.default_branch
    index_evidence = await gather_index_evidence(
        db, repo_id, commit_sha, facts.files
    )
    ctx = await context_for(
        facts,
        provider,
        GitMirror(repo_id, repo.url, repo.mirror_path),
        index_evidence=index_evidence,
        branch_context=branch_context,
    )
    explanation, used_llm = await explain_detailed(ctx, provider)
    stamp = model_stamp(provider, used_llm)
    try:
        version = await append_explanation(
            db,
            repo_id,
            commit_sha,
            summary=explanation.summary,
            detail=explanation.model_dump(),
            analyzer_version=stamp,
            model=provider.model_name if used_llm else "deterministic",
            ctx=ctx,
            branch_context=selected.name if selected else None,
            requested_provider=selection.requested_provider,
            requested_model=selection.requested_model,
            actual_provider=selection.actual_provider,
            actual_model=selection.actual_model,
            fallback_reason=(
                (
                    selection.fallback_reason
                    or explanation.generation_fallback_reason
                )
                if not used_llm
                else None
            ),
            generation_status="llm" if used_llm else "deterministic_fallback",
        )
    except Exception as exc:
        await db.rollback()
        raise HTTPException(
            status_code=503,
            detail=f"Explanation could not be saved: {exc}",
        ) from exc

    return {
        "sha": commit_sha,
        "explanation": version.summary,
        "detail": version.detail,
        "category": categorise(facts),
        "security_relevant": touches_security(facts),
        "cached": False,
        "model": version.model,
        "generation": version.generation,
        "context_hash": version.context_hash,
        "branch_context": version.branch_context,
        "analyzer_version": version.analyzer_version,
        "fallback_reason": version.fallback_reason,
    }


@router.get("/{repo_id}/commits/digest")
async def activity_digest(
    repo_id: str,
    limit: int = Query(12, ge=1, le=50),
    refresh: bool = Query(False),
    branch: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """Summarise the latest recorded commits without implying they are recent."""
    await _require_repository(db, repo_id)
    selected = await _branch_filter(db, repo_id, branch)
    statement = select(Commit).where(Commit.repository_id == repo_id)
    if selected:
        statement = statement.join(
            branch_commits,
            branch_commits.c.commit_id == Commit.id,
        ).where(branch_commits.c.branch_id == selected.id)
    commits = (
        await db.execute(
            statement.order_by(Commit.committed_at.desc().nulls_last()).limit(limit)
        )
    ).scalars().all()

    provider = await get_available_provider()
    # A running translation pass owns the model; don't make the digest wait in
    # that queue. The overview still carries every fact and number.
    translating = (
        await db.execute(
            select(AnalysisJob.id)
            .where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type == JobType.EXPLAIN_COMMITS,
                AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
            .limit(1)
        )
    ).first() is not None
    digest = await generate_digest(
        list(commits),
        repo_id=repo_id,
        provider=provider,
        use_cache=not refresh,
        allow_llm=refresh and not translating,
        branch=selected.name if selected else branch,
    )
    return digest.to_dict()


@router.get("/{repo_id}/commits/explain-status")
async def explain_status(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Progress of the background plain-English pass, for the UI banner."""
    await _require_repository(db, repo_id)
    counts = await explanation_counts(repo_id)

    job = (
        await db.execute(
            select(AnalysisJob)
            .where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type == JobType.EXPLAIN_COMMITS,
            )
            .order_by(AnalysisJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    return {
        **counts,
        "running": bool(job and job.status.value in ("queued", "running")),
        "job_status": job.status.value if job else None,
        "job_progress": job.progress if job else None,
    }


@router.post("/{repo_id}/commits/explain", status_code=202)
async def trigger_explanations(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Queue the plain-English pass for commits that have none yet."""
    await _require_repository(db, repo_id)

    from prism.worker.tasks import create_and_enqueue_job

    pending = await explanation_counts(repo_id)
    job_id = (
        await db.execute(
            select(AnalysisJob.id).where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type == JobType.EXPLAIN_COMMITS,
                AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
    ).scalar_one_or_none()

    if not job_id:
        job_id = await create_and_enqueue_job(repo_id, JobType.EXPLAIN_COMMITS)

    return {"scheduled": True, "job_id": job_id, **pending}


@router.get("/{repo_id}/ingestion/status")
async def ingestion_status(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Get the status of repository ingestion and indexing.
    
    Returns current ingestion job status, progress, and counts of branches/commits.
    """
    await _require_repository(db, repo_id)
    
    from prism.models import Branch, Commit
    
    # Get the most recent initial ingestion job
    ingestion_job = (
        await db.execute(
            select(AnalysisJob)
            .where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type == JobType.INITIAL_INGEST,
            )
            .order_by(AnalysisJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    
    # Get branch and commit counts
    branch_count = (
        await db.execute(
            select(func.count(Branch.id)).where(Branch.repository_id == repo_id)
        )
    ).scalar() or 0
    
    commit_count = (
        await db.execute(
            select(func.count(Commit.id)).where(Commit.repository_id == repo_id)
        )
    ).scalar() or 0
    
    return {
        "repository_id": repo_id,
        "ingestion_running": bool(ingestion_job and ingestion_job.status.value in ("queued", "running")),
        "ingestion_status": ingestion_job.status.value if ingestion_job else "not_started",
        "ingestion_progress": ingestion_job.progress if ingestion_job else None,
        "ingestion_error": ingestion_job.error_message if ingestion_job else None,
        "branches_discovered": branch_count,
        "commits_indexed": commit_count,
        "last_ingestion": ingestion_job.created_at.isoformat() if ingestion_job else None,
    }


@router.get("/{repo_id}/explanations/status")
async def explanations_status(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Get the status of commit explanation generation.
    
    Returns explanation counts (total, explained, pending), current job status,
    and provider information for cost/rate limit awareness.
    """
    await _require_repository(db, repo_id)
    
    from prism.core.provider_management import get_rate_limiter
    from prism.llm.provider import resolve_provider_selection
    from prism.core.cost_estimation import get_budget_status
    
    # Get explanation counts
    counts = await explanation_counts(repo_id)
    
    # Get the most recent explanation job
    explanation_job = (
        await db.execute(
            select(AnalysisJob)
            .where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type == JobType.EXPLAIN_COMMITS,
            )
            .order_by(AnalysisJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    
    # Get provider info and rate limit status
    selection = await resolve_provider_selection()
    rate_limiter = get_rate_limiter()
    provider_status = await rate_limiter.get_provider_status()
    budget = await get_budget_status()
    
    return {
        "repository_id": repo_id,
        **counts,  # total, explained, pending
        "explanation_running": bool(explanation_job and explanation_job.status.value in ("queued", "running")),
        "explanation_status": explanation_job.status.value if explanation_job else "not_started",
        "explanation_progress": explanation_job.progress if explanation_job else None,
        "explanation_error": explanation_job.error_message if explanation_job else None,
        "last_explanation": explanation_job.created_at.isoformat() if explanation_job else None,
        "provider": {
            "requested": selection.requested_provider,
            "actual": selection.actual_provider,
            "fallback_reason": selection.fallback_reason,
            "status": provider_status.get(selection.actual_provider, {}) if selection.actual_provider else {},
        },
        "budget": budget,
    }


@router.get("/{repo_id}/commits/{commit_sha}")
async def commit_detail(
    repo_id: str,
    commit_sha: str,
    branch: str | None = Query(None, max_length=255),
    db: AsyncSession = Depends(get_db),
):
    repo = await _require_repository(db, repo_id)
    selected_branch = await _branch_filter(db, repo_id, branch)
    commit = await _require_commit(db, repo_id, commit_sha)
    await _require_branch_membership(db, selected_branch, commit)
    changes = list((
        await db.execute(
            select(CommitFileChange).where(
                CommitFileChange.repository_id == repo_id,
                CommitFileChange.commit_sha == commit_sha,
            ).order_by(CommitFileChange.path)
        )
    ).scalars())
    mirror = GitMirror(repo_id, repo.url, repo.mirror_path)
    if not changes and mirror.exists:
        await persist_commit_changes(mirror, repo_id, commit_sha)
        changes = list((
            await db.execute(
                select(CommitFileChange).where(
                    CommitFileChange.repository_id == repo_id,
                    CommitFileChange.commit_sha == commit_sha,
                ).order_by(CommitFileChange.path)
            )
        ).scalars())

    branches = list((
        await db.execute(
            select(Branch.name)
            .join(branch_commits, branch_commits.c.branch_id == Branch.id)
            .where(branch_commits.c.commit_id == commit.id)
            .order_by(Branch.name)
        )
    ).scalars())
    review_conditions = [
        CommitSecurityReview.repository_id == repo_id,
        CommitSecurityReview.commit_sha == commit_sha,
    ]
    if selected_branch:
        review_conditions.append(or_(
            CommitSecurityReview.branch_context == selected_branch.name,
            CommitSecurityReview.branch_context.is_(None),
        ))
    review = (
        await db.execute(
            select(CommitSecurityReview)
            .where(*review_conditions)
            .order_by(
                (CommitSecurityReview.branch_context == selected_branch.name).desc()
                if selected_branch else CommitSecurityReview.created_at.desc(),
                CommitSecurityReview.created_at.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    version = await _ensure_commit_explanation(db, repo, commit.sha, selected_branch)
    payload = _commit_dict(commit, repo)
    if version:
        payload.update({
            "explanation": version.summary,
            "explanation_model": version.model or version.analyzer_version,
            "explanation_analyzer_version": version.analyzer_version,
            "explanation_fallback_reason": version.fallback_reason,
            "explanation_detail": version.detail,
            "explanation_branch_context": version.branch_context,
            "explanation_fallback_to_canonical": bool(
                selected_branch and version.branch_context is None
            ),
        })
    facts = CommitFacts.from_commit(commit)
    payload.update({
        "category": categorise(facts),
        "security_relevant": touches_security(facts),
        "branches": branches,
        "changes": [
            {
                **{
                    key: getattr(change, key)
                    for key in (
                        "path", "old_path", "status", "additions", "deletions",
                        "old_content_hash", "content_hash", "hunks",
                    )
                },
                "patch": (change.patch or "")[:MAX_PATCH_CHARS],
                "patch_truncated": len(change.patch or "") > MAX_PATCH_CHARS,
            }
            for change in changes
        ],
        "explanation_generation": version.generation if version else None,
        "explanation_needs_refresh": (
            version is None or not is_current_stamp(version.analyzer_version)
        ),
        "branch_context": {
            "name": selected_branch.name,
            "head_commit_sha": selected_branch.head_commit_sha,
            "analyzed_commit_sha": selected_branch.analyzed_commit_sha,
            "analysis_current": bool(
                selected_branch.head_commit_sha
                and selected_branch.analyzed_commit_sha == selected_branch.head_commit_sha
                and selected_branch.sync_status.value == "synced"
            ),
        } if selected_branch else None,
        "security_review": {
            "status": review.status,
            "summary": review.summary,
            "changed_components": review.changed_components,
            "questions": review.questions,
            "controls": review.controls,
            "limitations": review.limitations,
        } if review else None,
    })
    if not payload["explanation_detail"]:
        payload["explanation_detail"] = deterministic_detail(facts).model_dump()
    return payload


@router.get("/{repo_id}/commits/{commit_sha}/explanations")
async def explanation_history(
    repo_id: str,
    commit_sha: str,
    branch: str | None = Query(None, max_length=255),
    db: AsyncSession = Depends(get_db),
):
    await _require_repository(db, repo_id)
    selected = await _branch_filter(db, repo_id, branch)
    commit = await _require_commit(db, repo_id, commit_sha)
    await _require_branch_membership(db, selected, commit)
    versions = await list_explanations(
        db,
        repo_id,
        commit_sha,
        branch_context=selected.name if selected else None,
    )
    return {
        "items": [version_dict(version) for version in versions],
        "branch": selected.name if selected else None,
    }


@router.get("/{repo_id}/commits/{commit_sha}/source")
async def commit_source(
    repo_id: str,
    commit_sha: str,
    file_path: str,
    start: int = Query(1, ge=1),
    end: int = Query(400, ge=1),
    db: AsyncSession = Depends(get_db),
):
    repo = await _require_repository(db, repo_id)
    await _require_commit(db, repo_id, commit_sha)
    if not is_safe_file_path(repo.mirror_path, file_path) or end < start or end - start > 500:
        raise HTTPException(status_code=400, detail="Invalid file path or line range")
    mirror = GitMirror(repo_id, repo.url, repo.mirror_path)
    content = await mirror.get_file_content(file_path, commit_sha) if mirror.exists else None
    if content is None:
        raise HTTPException(status_code=404, detail="Source file not found")
    total_lines, lines = await asyncio.to_thread(_source_excerpt, content, start, end)
    return {
        "path": file_path,
        "commit_sha": commit_sha,
        "start": start,
        "end": min(end, total_lines),
        "total_lines": total_lines,
        "lines": lines,
    }
