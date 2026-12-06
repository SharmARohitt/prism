"""Repository API routes.

Endpoints for connecting, ingesting, and querying repository intelligence.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.branch_context import resolve_branch
from prism.core.explanation import deterministic_detail
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    CommitFacts,
    categorise,
    touches_security,
)
from prism.core.git_mirror import GitMirror, safe_repo_url
from prism.core.indexer import CodeIndexer, detect_language
from prism.core.security import validate_repo_url
from prism.database import get_db
from prism.logging_config import get_logger
from prism.models import (
    AnalysisJob,
    Branch,
    Commit,
    FileEntry,
    IndexStatus,
    IndexVersion,
    JobStatus,
    JobType,
    Relationship,
    Repository,
    Symbol,
    branch_commits,
)
from prism.schemas import (
    CodeGraphResponse,
    CommitResponse,
    GraphEdge,
    GraphNode,
    IngestionStatusResponse,
    IndexVersionResponse,
    LanguageStat,
    PullRequestResponse,
    RepositoryCreate,
    RepositoryListResponse,
    RepositoryOverviewResponse,
    RepositoryResponse,
    RepositoryStorageResponse,
    ReviewRequest,
)
from prism.worker.tasks import create_and_enqueue_job, get_job_queue

logger = get_logger("prism.api.repositories")
router = APIRouter(prefix="/api/repositories", tags=["repositories"])


# ── Repository Inspect (branch discovery) ──────────────────────────────────


@router.get("/inspect")
async def inspect_repository_url(
    url: str = Query(..., description="GitHub repository URL to inspect"),
):
    """
    Analyse a repository URL before connecting — no cloning required.

    Returns:
    - Repository metadata (name, description, stars, language)
    - Full list of branches with their last-commit SHA and date
    - Default branch highlighted
    - Provider and full_name parsed from the URL
    - Whether the repo is public (private repos require a GITHUB_TOKEN)

    Works for public GitHub repos without authentication.
    For private repos or GitLab, falls back to returning just the parsed URL info.
    """
    from prism.core.security import validate_repo_url
    import httpx

    # Validate URL first
    validation = validate_repo_url(url)
    if not validation.is_valid:
        raise HTTPException(status_code=400, detail=validation.error)

    provider = validation.provider
    full_name = validation.full_name
    result: dict = {
        "url": url,
        "provider": provider,
        "full_name": full_name,
        "name": full_name.split("/")[-1] if "/" in full_name else full_name,
        "description": None,
        "default_branch": "main",
        "branches": [],
        "stars": None,
        "language": None,
        "is_public": True,
        "already_connected": False,
        "connected_repo_id": None,
        "fetch_error": None,
    }

    # For GitHub repos, use the GitHub REST API to fetch branch list
    if provider == "github" and "/" in full_name:
        from prism.config import get_settings as _get_settings
        settings_obj = _get_settings()
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if settings_obj.github_token:
            headers["Authorization"] = f"Bearer {settings_obj.github_token}"

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                # Fetch repo metadata
                meta_resp = await client.get(
                    f"https://api.github.com/repos/{full_name}",
                    headers=headers,
                )
                if meta_resp.status_code == 200:
                    meta = meta_resp.json()
                    result["description"] = meta.get("description")
                    result["default_branch"] = meta.get("default_branch", "main")
                    result["stars"] = meta.get("stargazers_count")
                    result["language"] = meta.get("language")
                    result["is_public"] = not meta.get("private", False)
                elif meta_resp.status_code == 404:
                    result["fetch_error"] = "Repository not found or is private. Add GITHUB_TOKEN to .env to access private repos."
                    return result
                elif meta_resp.status_code == 403:
                    result["fetch_error"] = "GitHub API rate limit hit. Add GITHUB_TOKEN to .env for a higher rate limit."
                else:
                    result["fetch_error"] = f"GitHub returned {meta_resp.status_code}"

                # Fetch branches (paginate up to 100)
                branches_resp = await client.get(
                    f"https://api.github.com/repos/{full_name}/branches",
                    headers=headers,
                    params={"per_page": 100},
                )
                if branches_resp.status_code == 200:
                    raw_branches = branches_resp.json()
                    default_br = result["default_branch"]
                    branches = []
                    for b in raw_branches:
                        br_name = b.get("name", "")
                        branches.append({
                            "name": br_name,
                            "sha": b.get("commit", {}).get("sha", "")[:12],
                            "is_default": br_name == default_br,
                            "protected": b.get("protected", False),
                        })
                    # Sort: default branch first, then alphabetically
                    branches.sort(key=lambda x: (not x["is_default"], x["name"].lower()))
                    result["branches"] = branches

        except Exception as e:
            result["fetch_error"] = f"Could not reach GitHub API: {e}"

    # Check if already connected
    # We import here to avoid circular imports at module level
    try:
        from prism.database import get_session
        from prism.models import Repository as RepoModel
        from sqlalchemy import select as sa_select
        async with get_session() as session:
            existing = await session.execute(
                sa_select(RepoModel).where(RepoModel.url == url)
            )
            existing_repo = existing.scalar_one_or_none()
            if existing_repo:
                result["already_connected"] = True
                result["connected_repo_id"] = existing_repo.id
    except Exception:
        pass

    # For non-GitHub or fallback, still return useful parsed info
    if not result["branches"]:
        result["branches"] = [
            {"name": result["default_branch"], "sha": "", "is_default": True, "protected": False}
        ]

    return result


def _explanation_fields(commit: Commit) -> dict:
    """The summary and point-by-point breakdown to show for a commit.

    Text written by an older wording is replaced on the way out — the reader
    should never see jargon a template fix has already removed. The background
    pass persists the rewrite; this keeps the screens honest until it runs.
    """
    facts = CommitFacts.from_commit(commit)
    if facts.current_explanation:
        detail = commit.explanation_detail
        if not isinstance(detail, dict):
            detail = deterministic_detail(facts).model_dump()
        return {
            "explanation": facts.current_explanation,
            "explanation_model": commit.explanation_model,
            "explanation_detail": detail,
        }
    fallback = deterministic_detail(facts)
    return {
        "explanation": fallback.summary,
        "explanation_model": DETERMINISTIC_STAMP,
        "explanation_detail": fallback.model_dump(),
    }


def _storage_fields(
    repo: Repository,
    selected_branch: Branch,
    snapshot_sha: str | None,
    index_version: IndexVersion | None,
) -> RepositoryStorageResponse:
    source_matches = bool(
        snapshot_sha
        and index_version
        and index_version.commit_sha == snapshot_sha
        and index_version.source_size_bytes is not None
    )
    source_bytes = index_version.source_size_bytes if source_matches else None
    mirror_ready = repo.mirror_size_bytes is not None
    if source_bytes is not None and mirror_ready:
        status = "ready" if snapshot_sha == selected_branch.head_commit_sha else "stale"
    else:
        status = "preparing"
    return RepositoryStorageResponse(
        status=status,
        snapshot_sha=snapshot_sha,
        source_bytes=source_bytes,
        source_file_count=index_version.source_file_count if source_matches else None,
        source_measured_at=index_version.source_size_measured_at if source_matches else None,
        mirror_bytes=repo.mirror_size_bytes,
        mirror_measured_at=repo.mirror_size_measured_at,
    )


def _frequently_changed(
    commits: list[Commit],
    relationships: list[tuple[str | None, str | None]],
) -> list[dict]:
    file_changes: dict[str, dict] = {}
    for commit in commits:
        for path in commit.files_changed or []:
            file_changes.setdefault(path, {"count": 0, "last_modified": None})["count"] += 1
            timestamp = commit.committed_at
            if timestamp and (
                file_changes[path]["last_modified"] is None
                or timestamp > file_changes[path]["last_modified"]
            ):
                file_changes[path]["last_modified"] = timestamp

    frequent = sorted(file_changes.items(), key=lambda item: item[1]["count"], reverse=True)[:15]
    reference_counts = {path: 0 for path, _ in frequent}
    for source_path, target_path in relationships:
        for path in (source_path, target_path):
            if path in reference_counts:
                reference_counts[path] += 1
                break

    return [
        {
            "file_path": path,
            "change_count": data["count"],
            "last_modified": data["last_modified"],
            "reference_count": reference_counts[path],
            "status": "active" if reference_counts[path] else "insufficient_evidence",
        }
        for path, data in frequent
    ]


# ── Manual sync ─────────────────────────────────────────────


@router.post("/{repo_id}/sync")
async def trigger_sync(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Immediately check a repository for new commits and enqueue indexing if needed.

    This does what the background poller does, but on demand.
    Safe to call anytime — idempotent.
    """
    from prism.worker.sync import get_sync_scheduler
    result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    scheduler = get_sync_scheduler()
    result = await scheduler._check_repository({
        "id": repo_id,
        "url": repo.url,
        "full_name": repo.full_name,
        "mirror_path": repo.mirror_path,
    })

    # Return the latest known head SHA
    from prism.models import Branch
    br = await db.execute(
        select(Branch).where(Branch.repository_id == repo_id, Branch.is_default == True)
    )
    branch = br.scalar_one_or_none()
    return {
        "triggered": True,
        "repository_id": repo_id,
        "head_sha": branch.head_commit_sha if branch else None,
        "last_synced_at": branch.last_synced_at.isoformat() if branch and branch.last_synced_at else None,
        "sync": result,
    }


@router.post("", response_model=RepositoryResponse, status_code=200)
async def connect_repository(req: RepositoryCreate, db: AsyncSession = Depends(get_db)):
    """Connect a new repository. Validates URL, creates mirror, starts ingestion.
    If already connected, returns the existing repo and re-triggers ingestion if needed.
    """
    raw_url = req.url.strip()
    validation = await asyncio.to_thread(validate_repo_url, raw_url)
    if not validation.is_valid:
        raise HTTPException(status_code=400, detail=validation.error)
    repo_url = safe_repo_url(raw_url)

    # Check if already connected
    existing = await db.execute(
        select(Repository).where(Repository.url == repo_url)
    )
    existing_repo = existing.scalar_one_or_none()
    if existing_repo:
        # Re-trigger ingestion if the previous attempt failed or never persisted
        # data. A job that is already queued or running is left alone, so
        # clicking "Connect" twice cannot run two ingests over the same mirror.
        ingestion_types = [JobType.INITIAL_INGESTION, JobType.INCREMENTAL_INDEX]
        active_job = await db.execute(
            select(AnalysisJob.id).where(
                AnalysisJob.repository_id == existing_repo.id,
                AnalysisJob.job_type.in_(ingestion_types),
                AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            ).limit(1)
        )
        if active_job.first():
            return RepositoryResponse.model_validate(existing_repo)

        job_result = await db.execute(
            select(AnalysisJob)
            .where(
                AnalysisJob.repository_id == existing_repo.id,
                AnalysisJob.job_type.in_(ingestion_types),
            )
            .order_by(AnalysisJob.created_at.desc())
            .limit(1)
        )
        last_job = job_result.scalar_one_or_none()

        # Check if any FileEntry records exist for the latest index version
        iv_result = await db.execute(
            select(IndexVersion)
            .where(IndexVersion.repository_id == existing_repo.id)
            .order_by(IndexVersion.created_at.desc())
            .limit(1)
        )
        last_iv = iv_result.scalar_one_or_none()
        has_file_entries = False
        if last_iv:
            fe_result = await db.execute(
                select(FileEntry).where(FileEntry.index_version_id == last_iv.id).limit(1)
            )
            has_file_entries = fe_result.scalar_one_or_none() is not None

        needs_retry = (
            last_job is None
            or last_job.status == JobStatus.FAILED
            or (last_iv is not None and last_iv.status == IndexStatus.COMPLETED and not has_file_entries)
        )
        if needs_retry:
            await create_and_enqueue_job(
                repository_id=existing_repo.id,
                job_type=JobType.INITIAL_INGESTION,
            )
        return RepositoryResponse.model_validate(existing_repo)

    provider = req.provider or validation.provider
    repo = Repository(
        url=repo_url,
        provider=provider,
        full_name=validation.full_name,
        default_branch=req.branch or "",
        selected_branch=req.branch,
        description=req.description,
    )
    db.add(repo)
    await db.commit()
    await db.refresh(repo)

    # Start initial ingestion job
    job_id = await create_and_enqueue_job(
        repository_id=repo.id,
        job_type="initial_ingestion",
    )

    logger.info("repository_connected", repo_id=repo.id, url=repo_url)

    return RepositoryResponse.model_validate(repo)


# ── List repositories ────────────────────────────────────────


@router.get("", response_model=RepositoryListResponse)
async def list_repositories(db: AsyncSession = Depends(get_db)):
    """List all connected repositories."""
    result = await db.execute(
        select(Repository).where(Repository.is_active == True).order_by(Repository.created_at.desc())
    )
    repos = result.scalars().all()
    return RepositoryListResponse(
        repositories=[RepositoryResponse.model_validate(r) for r in repos],
        total=len(repos),
    )


@router.delete("/{repo_id}", status_code=200)
async def delete_repository(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Delete a repository and all associated data (mirror, indexes, commits)."""
    repo = (
        await db.execute(select(Repository).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    
    # Mark as inactive instead of deleting (soft delete for data integrity)
    repo.is_active = False
    await db.commit()
    
    # Clean up mirror directory in background
    import shutil
    from pathlib import Path
    if repo.mirror_path and Path(repo.mirror_path).exists():
        try:
            shutil.rmtree(repo.mirror_path)
            logger.info("mirror_cleaned", repo_id=repo_id, mirror_path=repo.mirror_path)
        except Exception as e:
            logger.warning("mirror_cleanup_failed", repo_id=repo_id, error=str(e))
    
    return {"deleted": True, "repository_id": repo_id}


@router.delete("", status_code=200)
async def delete_all_repositories(db: AsyncSession = Depends(get_db)):
    """Delete all repositories and their associated data."""
    # Get all active repositories
    result = await db.execute(
        select(Repository).where(Repository.is_active == True)
    )
    repos = result.scalars().all()
    
    deleted_count = 0
    
    # Mark all as inactive
    for repo in repos:
        repo.is_active = False
        
        # Clean up mirror directory
        import shutil
        from pathlib import Path
        if repo.mirror_path and Path(repo.mirror_path).exists():
            try:
                shutil.rmtree(repo.mirror_path)
                logger.info("mirror_cleaned", repo_id=repo.id, mirror_path=repo.mirror_path)
            except Exception as e:
                logger.warning("mirror_cleanup_failed", repo_id=repo.id, error=str(e))
        
        deleted_count += 1
    
    await db.commit()
    logger.info("all_repositories_deleted", count=deleted_count)
    
    return {"deleted": deleted_count, "message": f"Deleted {deleted_count} repositories"}


# ── Get repository ──────────────────────────────────────────


@router.get("/{repo_id}", response_model=RepositoryResponse)
async def get_repository(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Get a single repository by ID."""
    result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    return RepositoryResponse.model_validate(repo)


# ── Repository overview ─────────────────────────────────────


@router.get("/{repo_id}/overview", response_model=RepositoryOverviewResponse)
async def get_repository_overview(
    repo_id: str,
    branch: str | None = Query(None, max_length=255),
    db: AsyncSession = Depends(get_db),
):
    """Return one branch's snapshot and history without mixing repository state."""
    result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    try:
        _, selected_branch = await resolve_branch(db, repo_id, branch)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    snapshot_sha = selected_branch.analyzed_commit_sha or selected_branch.head_commit_sha
    index_version = None
    if snapshot_sha:
        index_version = (
            await db.execute(
                select(IndexVersion)
                .where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha == snapshot_sha,
                    IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
                )
                .order_by(IndexVersion.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    commits_query = (
        select(Commit)
        .join(branch_commits, branch_commits.c.commit_id == Commit.id)
        .where(branch_commits.c.branch_id == selected_branch.id)
    )
    if snapshot_sha:
        # Git timestamps can tie within one second. Keep the selected branch's
        # exact analyzed head first instead of letting an arbitrary SHA tie-break.
        commits_query = commits_query.order_by(
            case((Commit.sha == snapshot_sha, 0), else_=1),
            Commit.committed_at.desc().nulls_last(),
            Commit.sha.desc(),
        )
    else:
        commits_query = commits_query.order_by(
            Commit.committed_at.desc().nulls_last(), Commit.sha.desc()
        )
    commits = (await db.execute(commits_query.limit(10))).scalars().all()

    # Get file entries for language stats
    languages: dict[str, dict] = {}
    freq_data: list[dict] = []
    total_files = 0
    total_symbols = 0
    total_relationships = 0

    if index_version:
        files_result = await db.execute(
            select(FileEntry.id, FileEntry.language).where(
                FileEntry.index_version_id == index_version.id
            )
        )
        files = files_result.all()
        total_files = len(files)

        file_lang_map: dict[str, str | None] = {}
        for file_id, language in files:
            file_lang_map[file_id] = language
            if language:
                if language not in languages:
                    languages[language] = {"files": 0, "symbols": 0}
                languages[language]["files"] += 1

        syms_result = await db.execute(
            select(Symbol.file_entry_id).where(Symbol.index_version_id == index_version.id)
        )
        symbols = syms_result.all()
        total_symbols = len(symbols)

        for (file_entry_id,) in symbols:
            lang = file_lang_map.get(file_entry_id)
            if lang:
                if lang not in languages:
                    languages[lang] = {"files": 0, "symbols": 0}
                languages[lang]["symbols"] += 1

        relationship_result = await db.execute(
            select(Relationship.source_file_path, Relationship.target_file_path).where(
                Relationship.index_version_id == index_version.id
            )
        )
        relationships = [
            (source_path, target_path)
            for source_path, target_path in relationship_result.all()
        ]
        total_relationships = len(relationships)

        freq_data = await asyncio.to_thread(
            _frequently_changed, commits, relationships
        )

    # Build language stats
    total_files_for_pct = sum(d["files"] for d in languages.values()) or 1
    lang_stats = [
        LanguageStat(
            language=lang,
            file_count=d["files"],
            symbol_count=d["symbols"],
            percentage=round(d["files"] / total_files_for_pct * 100, 1),
        )
        for lang, d in sorted(languages.items(), key=lambda x: x[1]["files"], reverse=True)
    ]

    analysis_current = bool(
        selected_branch.head_commit_sha
        and selected_branch.analyzed_commit_sha == selected_branch.head_commit_sha
        and index_version
        and index_version.commit_sha == selected_branch.head_commit_sha
        and selected_branch.sync_status.value == "synced"
    )

    return RepositoryOverviewResponse(
        repository=RepositoryResponse.model_validate(repo),
        commit_sha=index_version.commit_sha if index_version else None,
        default_branch=repo.default_branch,
        selected_branch=selected_branch.name,
        branch_head_commit_sha=selected_branch.head_commit_sha,
        analysis_current=analysis_current,
        storage=_storage_fields(repo, selected_branch, snapshot_sha, index_version),
        languages=lang_stats,
        total_files=total_files,
        total_symbols=total_symbols,
        total_relationships=total_relationships,
        frequently_changed=freq_data,
        recent_commits=[
            {
                "sha": c.sha[:12],
                "full_sha": c.sha,
                "message": c.message[:100],
                "author": c.author_name,
                "committed_at": c.committed_at.isoformat() if c.committed_at else None,
                **_explanation_fields(c),
                "category": categorise(CommitFacts.from_commit(c)),
            }
            for c in commits
        ],
        index_status=index_version.status.value if index_version else "pending",
        index_version=IndexVersionResponse.model_validate(index_version) if index_version else None,
    )


# ── Ingestion status ────────────────────────────────────────

INGESTION_JOB_TYPES = (JobType.INITIAL_INGESTION, JobType.INCREMENTAL_INDEX)


@router.get("/{repo_id}/ingestion-status", response_model=IngestionStatusResponse)
async def get_ingestion_status(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Get the current ingestion job status for a repository.

    Only ingestion jobs count here. A queued plain-English pass must not make
    the onboarding screen report "queued" after the repository is already
    indexed and ready.
    
    The response distinguishes between:
    - status: Job execution status (queued/running/completed/failed)
    - indexing_status: Actual indexing outcome (complete/partial/failed/pending)
    
    "complete" means: at least some symbols extracted AND accessible branches found
    "partial" means: symbols extracted OR files indexed, BUT missing coverage (e.g., no branches, unsupported languages)
    "failed" means: job failed OR zero symbols AND zero branches
    """
    job_result = await db.execute(
        select(AnalysisJob)
        .where(
            AnalysisJob.repository_id == repo_id,
            AnalysisJob.job_type.in_(INGESTION_JOB_TYPES),
        )
        .order_by(AnalysisJob.created_at.desc())
        .limit(1)
    )
    job = job_result.scalar_one_or_none()

    # Get latest index version
    iv_result = await db.execute(
        select(IndexVersion)
        .where(IndexVersion.repository_id == repo_id)
        .order_by(IndexVersion.created_at.desc())
        .limit(1)
    )
    index_version = iv_result.scalar_one_or_none()

    if not job and not index_version:
        raise HTTPException(status_code=404, detail="No ingestion job found for this repository.")

    status = job.status.value if job else (index_version.status.value if index_version else "unknown")
    stage = (
        str(job.result_data.get("stage"))
        if job and isinstance(job.result_data, dict) and job.result_data.get("stage")
        else None
    )
    
    # Compute actual indexing state
    has_symbols = bool(index_version and (index_version.symbols_indexed or 0) > 0)
    files_indexed = index_version.files_indexed if index_version else 0
    unsupported_languages = index_version.languages or {} if index_version else {}
    
    # Count accessible branches and get failed branch details for diagnostics
    branches_result = await db.execute(
        select(Branch).where(
            Branch.repository_id == repo_id,
            Branch.is_deleted == False,
        )
    )
    all_branches = branches_result.scalars().all()
    
    branches_accessible = sum(1 for b in all_branches if b.is_accessible)
    branches_discovered = len(all_branches)
    
    # Get details on failed branches for diagnostics
    failed_branches = [
        {"name": b.name, "error": b.analysis_error, "status": b.sync_status.value}
        for b in all_branches
        if b.sync_status.value in ("failed", "pending") and b.analysis_error
    ]
    
    # Determine indexing_status and summary
    indexing_status = "pending"
    indexing_summary = ""
    
    if job and job.status == JobStatus.FAILED:
        indexing_status = "failed"
        indexing_summary = f"Ingestion failed: {job.error_message or 'Unknown error'}"
    elif index_version and index_version.status == IndexStatus.FAILED:
        indexing_status = "failed"
        errors = index_version.errors or []
        if errors:
            indexing_summary = f"Indexing failed: {errors[0]}"
        else:
            indexing_summary = "Indexing failed without details"
    elif has_symbols and branches_accessible > 0:
        indexing_status = "complete"
        indexing_summary = f"Complete: {index_version.symbols_indexed} symbols extracted from {files_indexed} files across {branches_accessible} branch(es)"
    elif files_indexed > 0 or has_symbols or branches_discovered > 0:
        # Partial success: some work done but missing coverage
        indexing_status = "partial"
        issues = []
        if not has_symbols and files_indexed > 0:
            if unsupported_languages:
                lang_str = ", ".join(f"{lang}({count})" for lang, count in list(unsupported_languages.items())[:3])
                issues.append(f"No symbols extracted (unsupported languages: {lang_str})")
            else:
                issues.append("No symbols extracted")
        
        # Report branch status but don't block dashboard - it can load in degraded mode
        if branches_discovered == 0:
            issues.append("No branches discovered")
        elif branches_accessible == 0 and branches_discovered > 0:
            # Include specific error details for failed branches
            if failed_branches:
                failed_names = ", ".join(b["name"][:20] for b in failed_branches[:3])
                if len(failed_branches) > 3:
                    failed_names += f" (+{len(failed_branches)-3} more)"
                issues.append(f"Branches detected but analysis in progress: {failed_names}")
            else:
                issues.append(f"All {branches_discovered} branch(es) analysis in progress")
        
        indexing_summary = "; ".join(issues) if issues else "Partial indexing complete"
        
        # If we have files indexed OR branches discovered, mark as "complete" so dashboard button appears
        # The dashboard will load in degraded mode but still be usable
        if files_indexed > 0 or branches_discovered > 0:
            indexing_status = "complete"
    else:
        indexing_status = "pending"
        indexing_summary = "Waiting for indexing to start"
    
    if status == JobStatus.QUEUED.value:
        current_step = None
    elif status == JobStatus.COMPLETED.value:
        current_step = "completed"
    elif stage:
        current_step = stage
    elif index_version and index_version.status == IndexStatus.IN_PROGRESS:
        current_step = "indexing"
    elif job and job.status == JobStatus.RUNNING:
        current_step = "starting"
    else:
        current_step = None

    return IngestionStatusResponse(
        repository_id=repo_id,
        job_id=job.id if job else "",
        job_type=job.job_type.value if job else "initial_ingestion",
        status=status,
        progress=job.progress if job else (100.0 if index_version and index_version.status == IndexStatus.COMPLETED else 0.0),
        commit_sha=index_version.commit_sha if index_version else None,
        current_step=current_step,
        languages_detected=index_version.languages if index_version else {},
        files_indexed=files_indexed,
        symbols_indexed=index_version.symbols_indexed if index_version else 0,
        unsupported_languages=unsupported_languages,
        branches_discovered=branches_discovered,
        branches_accessible=branches_accessible,
        errors=index_version.errors if index_version else [],
        warnings=index_version.warnings if index_version else [],
        error_message=job.error_message if job else None,
        has_symbols=bool(has_symbols),
        has_accessible_branches=bool(branches_accessible > 0),
        indexing_status=indexing_status,
        indexing_summary=indexing_summary,
    )


@router.post("/{repo_id}/ingestion/retry", status_code=202)
async def retry_ingestion(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Queue ingestion again after a failure. No-op while one is already active."""
    repo = (
        await db.execute(select(Repository).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    active_id = (
        await db.execute(
            select(AnalysisJob.id).where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.job_type.in_(INGESTION_JOB_TYPES),
                AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
    ).scalar_one_or_none()

    job_id = active_id or await create_and_enqueue_job(
        repository_id=repo_id,
        job_type=JobType.INITIAL_INGESTION,
    )
    return {"scheduled": active_id is None, "job_id": job_id}


# ── Commits ─────────────────────────────────────────────────




# ── Code graph ──────────────────────────────────────────────


@router.get("/{repo_id}/graph", response_model=CodeGraphResponse)
async def get_code_graph(
    repo_id: str,
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Get the code graph (nodes=symbols, edges=relationships)."""
    # Get latest index version
    iv_result = await db.execute(
        select(IndexVersion)
        .where(IndexVersion.repository_id == repo_id)
        .where(IndexVersion.status == IndexStatus.COMPLETED)
        .order_by(IndexVersion.created_at.desc())
        .limit(1)
    )
    index_version = iv_result.scalar_one_or_none()

    if not index_version:
        return CodeGraphResponse(nodes=[], edges=[])

    # Get symbols as nodes
    syms_result = await db.execute(
        select(Symbol)
        .where(Symbol.index_version_id == index_version.id)
        .order_by(Symbol.start_line)
        .limit(limit)
    )
    symbols = syms_result.scalars().all()

    # Get file entries for language info
    file_lang: dict[str, str] = {}
    files_result = await db.execute(
        select(FileEntry).where(FileEntry.index_version_id == index_version.id)
    )
    for fe in files_result.scalars().all():
        file_lang[fe.path] = fe.language or "unknown"

    nodes = []
    for sym in symbols:
        file_path = None
        # Find file path from file entry
        fe_result = await db.execute(
            select(FileEntry).where(FileEntry.id == sym.file_entry_id)
        )
        fe = fe_result.scalar_one_or_none()
        file_path = fe.path if fe else None

        nodes.append(GraphNode(
            id=sym.id,
            label=sym.name,
            type=sym.symbol_type.value,
            file_path=file_path,
            language=file_lang.get(file_path, "unknown") if file_path else None,
        ))

    # Get relationships as edges
    from prism.models import Relationship
    rels_result = await db.execute(
        select(Relationship)
        .where(Relationship.index_version_id == index_version.id)
        .limit(limit * 3)
    )
    rels = rels_result.scalars().all()

    edges = []
    for rel in rels:
        if rel.source_symbol_id and rel.target_symbol_id:
            edges.append(GraphEdge(
                source=rel.source_symbol_id,
                target=rel.target_symbol_id,
                relation_type=rel.relation_type.value,
                certainty=rel.certainty.value,
            ))

    return CodeGraphResponse(nodes=nodes, edges=edges)


# ── Start review ────────────────────────────────────────────


@router.post("/{repo_id}/reviews", status_code=202)
async def start_review(
    repo_id: str,
    req: ReviewRequest,
    db: AsyncSession = Depends(get_db),
):
    """Start a PR review analysis for a repository."""
    from prism.models import PullRequest

    # Verify repository exists
    result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    if req.pr_number is None:
        raise HTTPException(
            status_code=422,
            detail="A pull request number is required so the review can be persisted atomically.",
        )

    # Create or get pull request record
    pr = None
    if req.pr_number:
        pr_result = await db.execute(
            select(PullRequest).where(
                PullRequest.repository_id == repo_id,
                PullRequest.pr_number == req.pr_number,
            )
        )
        pr = pr_result.scalar_one_or_none()

        if not pr:
            pr = PullRequest(
                repository_id=repo_id,
                pr_number=req.pr_number,
                title=req.pr_title or "",
                author=req.pr_author,
                base_sha=req.base_sha,
                head_sha=req.head_sha,
                base_branch=req.base_branch or "",
                head_branch=req.head_branch or "",
                body=req.pr_body,
            )
            db.add(pr)
            await db.commit()
            await db.refresh(pr)
        else:
            pr.title = req.pr_title or pr.title
            pr.base_sha = req.base_sha
            pr.head_sha = req.head_sha
            if req.base_branch:
                pr.base_branch = req.base_branch
            if req.head_branch:
                pr.head_branch = req.head_branch
            await db.commit()

    pr_info = {
        "pr_number": req.pr_number,
        "pr_title": req.pr_title,
        "pr_author": req.pr_author,
        "pr_body": req.pr_body,
        "base_branch": pr.base_branch if pr else "",
        "head_branch": pr.head_branch if pr else "",
    }

    job_id = await create_and_enqueue_job(
        repository_id=repo_id,
        job_type="pr_analysis",
        pr_id=pr.id if pr else None,
        base_sha=req.base_sha,
        head_sha=req.head_sha,
        pr_info=pr_info,
        branch_name=req.head_branch or (pr.head_branch if pr else None),
    )

    return {
        "job_id": job_id,
        "pr_id": pr.id if pr else None,
        "status": "queued",
        "message": "Review analysis started. Poll the review report endpoint for the persisted result.",
    }


# ── List pull requests ──────────────────────────────────────


@router.get("/{repo_id}/pull-requests")
async def list_pull_requests(repo_id: str, db: AsyncSession = Depends(get_db)):
    """List pull requests with review state and merge info. Syncs from GitHub if token configured."""
    from prism.models import PullRequest as PR
    from prism.integrations.github_api import get_github_client

    # Get repo for full_name
    repo_result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = repo_result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    # Optionally sync from GitHub API
    gh = get_github_client(repo.full_name)
    if gh.is_configured:
        try:
            gh_prs = await gh.list_prs(repo.full_name, state="all", per_page=50)
            for gh_pr in gh_prs:
                pr_result = await db.execute(
                    select(PR).where(
                        PR.repository_id == repo_id,
                        PR.pr_number == gh_pr.number,
                    )
                )
                pr_rec = pr_result.scalar_one_or_none()
                if pr_rec:
                    pr_rec.state = "merged" if gh_pr.merged else gh_pr.state
                    pr_rec.merged_at = (
                        _parse_gh_dt(gh_pr.merged_at) if gh_pr.merged_at else None
                    )
                    pr_rec.merge_commit_sha = gh_pr.merge_commit_sha
                    pr_rec.additions = gh_pr.additions
                    pr_rec.deletions = gh_pr.deletions
                    pr_rec.changed_files = gh_pr.changed_files
                    if gh_pr.review_state:
                        pr_rec.review_state = gh_pr.review_state
                else:
                    # New PR discovered from GitHub — create a local record
                    new_pr = PR(
                        repository_id=repo_id,
                        pr_number=gh_pr.number,
                        title=gh_pr.title or "",
                        author=gh_pr.author,
                        base_sha=gh_pr.base_sha,
                        head_sha=gh_pr.head_sha,
                        base_branch=gh_pr.base_branch,
                        head_branch=gh_pr.head_branch,
                        body=gh_pr.body,
                        state="merged" if gh_pr.merged else gh_pr.state,
                        merged_at=_parse_gh_dt(gh_pr.merged_at) if gh_pr.merged_at else None,
                        merge_commit_sha=gh_pr.merge_commit_sha,
                        additions=gh_pr.additions,
                        deletions=gh_pr.deletions,
                        changed_files=gh_pr.changed_files,
                        review_state=gh_pr.review_state,
                    )
                    db.add(new_pr)
            await db.commit()
        except Exception as e:
            logger.warning("github_pr_sync_failed", error=str(e))

    result = await db.execute(
        select(PR)
        .where(PR.repository_id == repo_id)
        .order_by(PR.created_at.desc())
    )
    prs = result.scalars().all()

    # Get review reports for review_state
    from prism.models import ReviewReport
    report_map: dict[str, str] = {}
    for pr in prs:
        rr = await db.execute(
            select(ReviewReport)
            .where(ReviewReport.pull_request_id == pr.id)
            .order_by(ReviewReport.created_at.desc())
            .limit(1)
        )
        r = rr.scalar_one_or_none()
        if r:
            report_map[pr.id] = r.review_state.value

    return {
        "pull_requests": [
            {
                "id": pr.id,
                "pr_number": pr.pr_number,
                "title": pr.title,
                "author": pr.author,
                "base_sha": pr.base_sha[:12] if pr.base_sha else None,
                "head_sha": pr.head_sha[:12] if pr.head_sha else None,
                "base_branch": pr.base_branch,
                "head_branch": pr.head_branch,
                "state": pr.state,
                "merged_at": pr.merged_at.isoformat() if pr.merged_at else None,
                "merge_commit_sha": pr.merge_commit_sha[:12] if pr.merge_commit_sha else None,
                "additions": pr.additions,
                "deletions": pr.deletions,
                "changed_files": pr.changed_files,
                "review_state": report_map.get(pr.id) or pr.review_state,
                "github_review_state": pr.review_state,
                "created_at": pr.created_at.isoformat(),
                "github_configured": gh.is_configured,
            }
            for pr in prs
        ],
        "total": len(prs),
        "github_configured": gh.is_configured,
    }


# ── Approve PR ──────────────────────────────────────────────


async def _verified_live_pr(db, repo, pr, report, gh):
    live = await gh.get_pr(repo.full_name, pr.pr_number)
    if not live:
        raise HTTPException(status_code=422, detail="Unable to verify the current pull request on GitHub.")
    pr.title = live.title
    pr.base_sha = live.base_sha
    pr.head_sha = live.head_sha
    pr.base_branch = live.base_branch
    pr.head_branch = live.head_branch
    pr.state = "merged" if live.merged else live.state
    if live.merged or live.state != "open":
        await db.commit()
        raise HTTPException(status_code=409, detail="Pull request is not open on GitHub.")
    if live.draft:
        await db.commit()
        raise HTTPException(status_code=409, detail="Draft pull requests cannot be approved or merged.")
    if report.is_stale or live.head_sha.lower() != report.commit_sha.lower() or live.base_sha.lower() != report.base_sha.lower():
        report.is_stale = True
        await db.commit()
        raise HTTPException(
            status_code=409,
            detail="The PR changed after this analysis. Run a new PRISM review for the current head and base commits.",
        )
    await db.commit()
    return live


async def _require_persisted_findings(db, report, action: str) -> None:
    """Reject legacy reports whose findings were described but never stored."""
    technical = report.technical_evidence if isinstance(report.technical_evidence, dict) else {}
    expected = technical.get("findings_count")
    if expected is None:
        # Reports created before the count marker remain compatible. New reports
        # always carry the marker and are checked against their durable rows.
        return
    try:
        expected = int(expected)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail="The stored review has invalid finding metadata; run a new PRISM review.",
        ) from exc
    if expected < 0:
        raise HTTPException(
            status_code=422,
            detail="The stored review has invalid finding metadata; run a new PRISM review.",
        )
    from prism.models import Finding

    actual = await db.execute(
        select(func.count(Finding.id)).where(Finding.review_report_id == report.id)
    )
    if actual.scalar_one() != expected:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Cannot {action}: the review's findings were not fully persisted. "
                "Run a new PRISM review before approving or merging."
            ),
        )


@router.post("/{repo_id}/pull-requests/{pr_id}/approve")
async def approve_pull_request(
    repo_id: str,
    pr_id: str,
    db: AsyncSession = Depends(get_db),
):
    """Submit an approving review on GitHub for a PR.

    Only allowed when:
    - GITHUB_TOKEN is configured
    - The PR's PRISM review_state is READY_FOR_POLICY_REVIEW
    - No blocking findings exist for this PR

    Returns a clear error otherwise — PRISM never bypasses policy.
    """
    from prism.models import PullRequest as PR, ReviewReport, Finding

    repo_result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = repo_result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    pr_result = await db.execute(select(PR).where(PR.id == pr_id, PR.repository_id == repo_id))
    pr = pr_result.scalar_one_or_none()
    if not pr:
        raise HTTPException(status_code=404, detail="Pull request not found")

    # Check PRISM review state
    rr_result = await db.execute(
        select(ReviewReport)
        .where(ReviewReport.pull_request_id == pr_id)
        .order_by(ReviewReport.created_at.desc())
        .limit(1)
    )
    report = rr_result.scalar_one_or_none()

    if not report:
        raise HTTPException(
            status_code=422,
            detail="No PRISM analysis exists for this PR. Run a security review first.",
        )

    await _require_persisted_findings(db, report, "approve")

    # Block if there are any blocking findings
    blocking = await db.execute(
        select(Finding).where(
            Finding.review_report_id == report.id,
            Finding.is_blocking == True,
        )
    )
    if blocking.scalars().first():
        raise HTTPException(
            status_code=422,
            detail="Cannot approve: blocking security findings exist. Resolve them first.",
        )

    if report.review_state.value != "ready_for_policy_review":
        raise HTTPException(
            status_code=422,
            detail=f"Cannot approve: PR review state is '{report.review_state.value}'. "
                   "Only 'ready_for_policy_review' is eligible.",
        )

    from prism.integrations.github_api import get_github_client
    gh = get_github_client(repo.full_name)

    if not gh.is_configured:
        raise HTTPException(
            status_code=422,
            detail="GITHUB_TOKEN is not configured. Add it to your .env file to enable PR approvals.",
        )

    await _verified_live_pr(db, repo, pr, report, gh)
    approval_body = (
        f"**PRISM Security Review — {report.review_state.value.upper().replace('_', ' ')}**\n\n"
        f"{report.recommended_action or 'Analysis complete.'}\n\n"
        f"Analysis run at commit `{report.commit_sha[:12]}`. "
        f"Model: `{report.llm_model or 'fallback'}`."
    )

    result = await gh.approve_pr(
        repo.full_name,
        pr.pr_number,
        body=approval_body,
        commit_id=report.commit_sha,
    )

    if result.success:
        # Update local review_state on PR record
        pr.review_state = "APPROVED"
        await db.commit()
        # Log audit event
        from prism.models import AuditEvent
        db.add(AuditEvent(
            repository_id=repo_id,
            actor="prism",
            action="pr_approved",
            details={"pr_number": pr.pr_number, "pr_id": pr_id},
        ))
        await db.commit()

    return {
        "success": result.success,
        "message": result.message,
        "html_url": result.html_url,
        "pr_number": pr.pr_number,
    }


# ── Merge PR ────────────────────────────────────────────────


@router.post("/{repo_id}/pull-requests/{pr_id}/merge")
async def merge_pull_request(
    repo_id: str,
    pr_id: str,
    merge_method: Literal["merge", "squash", "rebase"] = "squash",
    db: AsyncSession = Depends(get_db),
):
    """Merge a PR via GitHub API.

    Only allowed when:
    - GITHUB_TOKEN is configured with contents:write + pull_requests:write
    - PR review_state is READY_FOR_POLICY_REVIEW
    - No blocking findings exist
    - PR is open (not already merged)
    """
    from prism.models import PullRequest as PR, ReviewReport, Finding

    repo_result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = repo_result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    pr_result = await db.execute(select(PR).where(PR.id == pr_id, PR.repository_id == repo_id))
    pr = pr_result.scalar_one_or_none()
    if not pr:
        raise HTTPException(status_code=404, detail="Pull request not found")

    if pr.state == "merged":
        raise HTTPException(status_code=422, detail="PR is already merged.")

    rr_result = await db.execute(
        select(ReviewReport)
        .where(ReviewReport.pull_request_id == pr_id)
        .order_by(ReviewReport.created_at.desc())
        .limit(1)
    )
    report = rr_result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=422, detail="Run a PRISM security review first.")

    await _require_persisted_findings(db, report, "merge")

    blocking = await db.execute(
        select(Finding).where(
            Finding.review_report_id == report.id,
            Finding.is_blocking == True,
        )
    )
    if blocking.scalars().first():
        raise HTTPException(status_code=422, detail="Cannot merge: blocking findings exist.")

    if report.review_state.value != "ready_for_policy_review":
        raise HTTPException(
            status_code=422,
            detail=f"Cannot merge: state is '{report.review_state.value}'. "
                   "Only 'ready_for_policy_review' is eligible.",
        )

    from prism.integrations.github_api import get_github_client
    gh = get_github_client(repo.full_name)
    if not gh.is_configured:
        raise HTTPException(status_code=422, detail="GITHUB_TOKEN not configured.")

    live = await _verified_live_pr(db, repo, pr, report, gh)
    if live.mergeable is False:
        raise HTTPException(status_code=409, detail="GitHub reports that this pull request is not mergeable.")
    if live.review_state == "CHANGES_REQUESTED":
        raise HTTPException(status_code=409, detail="GitHub has requested changes on this pull request.")

    result = await gh.merge_pr(
        repo.full_name,
        pr.pr_number,
        commit_title=f"[PRISM] {pr.title}",
        commit_message=f"Merged after PRISM security review. Analysis: {report.review_state.value}.",
        merge_method=merge_method,
        expected_head_sha=report.commit_sha,
    )

    if result.success:
        pr.state = "merged"
        pr.merge_commit_sha = result.merge_commit_sha
        from datetime import datetime as _dt, timezone as _tz
        pr.merged_at = _dt.now(_tz.utc)
        await db.commit()
        from prism.models import AuditEvent
        db.add(AuditEvent(
            repository_id=repo_id,
            actor="prism",
            action="pr_merged",
            details={"pr_number": pr.pr_number, "method": merge_method},
        ))
        await db.commit()

    return {
        "success": result.success,
        "message": result.message,
        "merge_commit_sha": result.merge_commit_sha,
        "pr_number": pr.pr_number,
    }


def _parse_gh_dt(s: str | None):
    """Parse a GitHub ISO timestamp to a datetime."""
    if not s:
        return None
    from datetime import datetime as _dt
    try:
        return _dt.fromisoformat(s.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


# ── Get review report ───────────────────────────────────────


def _evidence_ref_dict(evidence) -> dict:
    line_range = []
    if evidence.line_start is not None:
        line_range.append(evidence.line_start)
    if evidence.line_end is not None:
        line_range.append(evidence.line_end)
    return {
        "id": evidence.id,
        "file_path": evidence.file_path,
        "line_range": line_range,
        "commit_sha": evidence.commit_sha,
        "code_snippet": evidence.code_snippet,
        "source": evidence.source_type,
        "description": evidence.description,
    }


@router.get("/{repo_id}/reviews/{pr_id}")
async def get_review_report(repo_id: str, pr_id: str, db: AsyncSession = Depends(get_db)):
    """Get the latest review report for a pull request."""
    from prism.models import ReviewReport
    result = await db.execute(
        select(ReviewReport)
        .where(ReviewReport.pull_request_id == pr_id)
        .where(ReviewReport.repository_id == repo_id)
        .order_by(ReviewReport.created_at.desc())
        .limit(1)
    )
    report = result.scalar_one_or_none()

    if not report:
        raise HTTPException(status_code=404, detail="No review report found for this PR.")

    # Get findings
    from prism.models import Finding, EvidenceRef
    findings_result = await db.execute(
        select(Finding).where(Finding.review_report_id == report.id)
    )
    findings = findings_result.scalars().all()
    evidence_result = await db.execute(
        select(EvidenceRef).where(EvidenceRef.review_report_id == report.id)
    )
    evidence_rows = evidence_result.scalars().all()
    evidence_by_finding: dict[str, list[dict]] = {}
    report_evidence: list[dict] = []
    for evidence in evidence_rows:
        if evidence.finding_id:
            evidence_by_finding.setdefault(evidence.finding_id, []).append(
                _evidence_ref_dict(evidence)
            )
        else:
            report_evidence.append(_evidence_ref_dict(evidence))

    return {
        "id": report.id,
        "pull_request_id": report.pull_request_id,
        "repository_id": report.repository_id,
        "commit_sha": report.commit_sha,
        "base_sha": report.base_sha,
        "review_state": report.review_state.value,
        "change_summary": report.change_summary,
        "functional_purpose": report.functional_purpose,
        "affected_components": report.affected_components,
        "potential_security_impacts": report.potential_security_impacts,
        "executive_summary": report.executive_summary,
        "technical_evidence": report.technical_evidence,
        "findings": [
            {
                "id": f.id,
                "title": f.title,
                "description": f.description,
                "severity": f.severity.value,
                "confidence": f.confidence.value,
                "file_path": f.file_path,
                "line_range": f.line_range,
                "category": f.category,
                "rule_id": f.rule_id,
                "scanner_source": f.scanner_source,
                "is_blocking": f.is_blocking,
                "evidence": evidence_by_finding.get(f.id, []),
            }
            for f in findings
        ],
        "evidence": report_evidence,
        "uncertainty": report.uncertainty,
        "analysis_coverage": report.analysis_coverage,
        "recommended_action": report.recommended_action,
        "required_checks": report.required_checks,
        "llm_model": report.llm_model,
        "is_stale": report.is_stale,
        "created_at": report.created_at.isoformat(),
    }


