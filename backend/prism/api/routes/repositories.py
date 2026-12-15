"""Repository API routes.

Endpoints for connecting, ingesting, and querying repository intelligence.
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from prism.config import get_settings
from prism.core.branch_context import resolve_branch
from prism.core.explanation import deterministic_detail
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    CommitFacts,
    categorise,
    touches_security,
)
from prism.core.git_mirror import GitMirror, safe_repo_url
from prism.core.provider_links import commit_external_url
from prism.core.indexer import CODE_LANGUAGES, CodeIndexer, detect_language
from prism.core.security import validate_repo_url
from prism.integrations.bitbucket import BitbucketDataCenterClient, get_bitbucket_client
from prism.integrations.bitbucket_config import match_data_center_instance
from prism.core.workspaces import EphemeralWorkspaceManager, directory_size_bytes
from prism.database import get_db
from prism.logging_config import get_logger
from prism.models import (
    AnalysisJob,
    AuditEvent,
    Branch,
    BranchImpact,
    Commit,
    CommitFileChange,
    CommitSecurityReview,
    EvidenceRef,
    ExplanationVersion,
    FileEntry,
    Finding,
    IndexStatus,
    IndexVersion,
    JobStatus,
    JobType,
    Policy,
    PullRequest,
    Relationship,
    Repository,
    RepoProvider,
    ReviewReport,
    ScannerResult,
    Symbol,
    UnusedAnalysis,
    WebhookEvent,
    branch_commits,
)
from prism.schemas import (
    CodeGraphResponse,
    CommitResponse,
    GraphEdge,
    GraphNode,
    IngestionStageStatus,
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
from prism.worker.tasks import cancel_repository_jobs, create_and_enqueue_job, get_job_queue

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
    data_center_instance = (
        match_data_center_instance(url) if provider == "bitbucket" else None
    )
    result: dict = {
        "url": url,
        "provider": provider,
        "deployment_type": (
            "data_center" if data_center_instance else
            "cloud" if provider == "bitbucket" else None
        ),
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

    if provider == "bitbucket" and "/" in full_name:
        try:
            bitbucket = get_bitbucket_client(url, full_name)
            if isinstance(bitbucket, BitbucketDataCenterClient) and not bitbucket.is_configured:
                result["fetch_error"] = (
                    "No access token is configured for this Bitbucket Data Center instance."
                )
            else:
                metadata = await bitbucket.get_repository(full_name)
                if metadata:
                    result.update({
                        "name": metadata.name,
                        "description": metadata.description,
                        "default_branch": metadata.default_branch,
                        "language": metadata.language,
                        "is_public": not metadata.is_private,
                    })
                    branches = await bitbucket.list_branches(full_name)
                    result["branches"] = [
                        {
                            "name": branch.name,
                            "sha": branch.sha[:12],
                            "is_default": branch.is_default,
                            "protected": branch.protected,
                        }
                        for branch in branches
                    ]
                else:
                    result["fetch_error"] = (
                        "Bitbucket could not read this repository. For private repositories, "
                        "configure a deployment-managed token with repository read access."
                    )
        except (ValueError, RuntimeError) as exc:
            result["fetch_error"] = str(exc)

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

    provider = req.provider or validation.provider
    if provider != validation.provider:
        raise HTTPException(
            status_code=400,
            detail="The selected provider does not match the repository URL.",
        )
    connection_id = None
    if provider == "bitbucket":
        instance = match_data_center_instance(raw_url)
        connection_id = instance.id if instance else "bitbucket-cloud"

    # Check if already connected
    existing_repo = None
    if connection_id:
        identity = await db.execute(
            select(Repository).where(
                Repository.provider == provider,
                Repository.provider_connection_id == connection_id,
                func.lower(Repository.full_name) == validation.full_name.casefold(),
            )
        )
        existing_repo = identity.scalar_one_or_none()
    if existing_repo is None:
        existing = await db.execute(
            select(Repository).where(Repository.url == repo_url)
        )
        existing_repo = existing.scalar_one_or_none()
    if existing_repo:
        if connection_id and not existing_repo.provider_connection_id:
            existing_repo.provider_connection_id = connection_id
            await db.commit()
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

    external_id = None
    if provider == "bitbucket":
        instance = match_data_center_instance(raw_url)

        bitbucket = get_bitbucket_client(raw_url, validation.full_name)
        if bitbucket.is_configured or connection_id == "bitbucket-cloud":
            metadata = await bitbucket.get_repository(validation.full_name)
            if metadata:
                external_id = metadata.external_id
                if metadata.default_branch:
                    req.branch = req.branch or metadata.default_branch
        if external_id:
            existing_external = await db.execute(
                select(Repository).where(
                    Repository.provider_connection_id == connection_id,
                    Repository.external_id == external_id,
                )
            )
            existing_repo = existing_external.scalar_one_or_none()
            if existing_repo:
                return RepositoryResponse.model_validate(existing_repo)

    repo = Repository(
        url=repo_url,
        provider=provider,
        full_name=validation.full_name,
        provider_connection_id=connection_id,
        external_id=external_id,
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


class ClearAllRequest(BaseModel):
    confirm: str = ""


def _repo_disk_usage(repo: Repository) -> dict[str, int]:
    """Measure mirror and workspace bytes on disk for one repository."""
    mirror_path = Path(repo.mirror_path) if repo.mirror_path else (get_settings().git_mirror_path / repo.id)
    mirror_bytes = directory_size_bytes(mirror_path) if mirror_path.exists() else int(repo.mirror_size_bytes or 0)
    workspace_mgr = EphemeralWorkspaceManager()
    try:
        ws_root = (workspace_mgr.base_dir / repo.id).resolve()
        ws_bytes = directory_size_bytes(ws_root) if ws_root.exists() else 0
    except Exception:
        ws_bytes = 0
    return {"mirror_bytes": mirror_bytes, "workspace_bytes": ws_bytes}


async def _delete_repositories_tx(db: AsyncSession, repo_ids: list[str]) -> dict[str, int]:
    """Delete repositories and every repository-scoped child record in safe FK order."""
    if not repo_ids:
        return {"repositories": 0, "index_versions": 0, "commits": 0, "branches": 0}

    iv_count = (
        await db.execute(select(func.count(IndexVersion.id)).where(IndexVersion.repository_id.in_(repo_ids)))
    ).scalar() or 0
    commit_count = (
        await db.execute(select(func.count(Commit.id)).where(Commit.repository_id.in_(repo_ids)))
    ).scalar() or 0
    branch_count = (
        await db.execute(select(func.count(Branch.id)).where(Branch.repository_id.in_(repo_ids)))
    ).scalar() or 0

    report_ids = list((
        await db.execute(select(ReviewReport.id).where(ReviewReport.repository_id.in_(repo_ids)))
    ).scalars())
    commit_review_ids = list((
        await db.execute(select(CommitSecurityReview.id).where(CommitSecurityReview.repository_id.in_(repo_ids)))
    ).scalars())
    branch_ids = list((
        await db.execute(select(Branch.id).where(Branch.repository_id.in_(repo_ids)))
    ).scalars())

    if report_ids or commit_review_ids:
        clauses = []
        if report_ids:
            clauses.append(EvidenceRef.review_report_id.in_(report_ids))
        if commit_review_ids:
            clauses.append(EvidenceRef.commit_review_id.in_(commit_review_ids))
        await db.execute(delete(EvidenceRef).where(or_(*clauses)))

        f_clauses = []
        if report_ids:
            f_clauses.append(Finding.review_report_id.in_(report_ids))
        if commit_review_ids:
            f_clauses.append(Finding.commit_review_id.in_(commit_review_ids))
        await db.execute(delete(Finding).where(or_(*f_clauses)))

    await db.execute(delete(ReviewReport).where(ReviewReport.repository_id.in_(repo_ids)))
    await db.execute(delete(CommitSecurityReview).where(CommitSecurityReview.repository_id.in_(repo_ids)))
    await db.execute(delete(ScannerResult).where(ScannerResult.repository_id.in_(repo_ids)))
    await db.execute(delete(PullRequest).where(PullRequest.repository_id.in_(repo_ids)))

    iv_ids = list((
        await db.execute(select(IndexVersion.id).where(IndexVersion.repository_id.in_(repo_ids)))
    ).scalars())
    if iv_ids:
        await db.execute(delete(Relationship).where(Relationship.index_version_id.in_(iv_ids)))
        await db.execute(delete(Symbol).where(Symbol.index_version_id.in_(iv_ids)))
        await db.execute(delete(FileEntry).where(FileEntry.index_version_id.in_(iv_ids)))
        await db.execute(
            update(IndexVersion)
            .where(IndexVersion.id.in_(iv_ids))
            .values(parent_index_version_id=None)
        )
        await db.execute(delete(IndexVersion).where(IndexVersion.id.in_(iv_ids)))

    await db.execute(delete(CommitFileChange).where(CommitFileChange.repository_id.in_(repo_ids)))
    await db.execute(delete(BranchImpact).where(BranchImpact.repository_id.in_(repo_ids)))
    await db.execute(delete(UnusedAnalysis).where(UnusedAnalysis.repository_id.in_(repo_ids)))
    await db.execute(
        update(ExplanationVersion)
        .where(ExplanationVersion.repository_id.in_(repo_ids))
        .values(supersedes_id=None)
    )
    await db.execute(delete(ExplanationVersion).where(ExplanationVersion.repository_id.in_(repo_ids)))

    if branch_ids:
        await db.execute(delete(branch_commits).where(branch_commits.c.branch_id.in_(branch_ids)))
    await db.execute(delete(Branch).where(Branch.repository_id.in_(repo_ids)))
    await db.execute(delete(Commit).where(Commit.repository_id.in_(repo_ids)))
    await db.execute(delete(WebhookEvent).where(WebhookEvent.repository_id.in_(repo_ids)))
    await db.execute(delete(AuditEvent).where(AuditEvent.repository_id.in_(repo_ids)))
    await db.execute(delete(AnalysisJob).where(AnalysisJob.repository_id.in_(repo_ids)))
    # Preserve global policies (repository_id IS NULL); remove only repository-scoped policies.
    await db.execute(delete(Policy).where(Policy.repository_id.in_(repo_ids)))
    await db.execute(delete(Repository).where(Repository.id.in_(repo_ids)))
    await db.commit()

    return {
        "repositories": len(repo_ids),
        "index_versions": int(iv_count),
        "commits": int(commit_count),
        "branches": int(branch_count),
    }


def _cleanup_repo_files(repos: list[Repository]) -> dict[str, int]:
    """Remove persistent Git mirrors and ephemeral job workspaces for deleted repositories."""
    freed_mirror_bytes = 0
    freed_workspace_bytes = 0
    workspace_mgr = EphemeralWorkspaceManager()
    for repo in repos:
        mirror = GitMirror(repo.id, repo.url, Path(repo.mirror_path) if repo.mirror_path else None)
        if mirror.mirror_dir.exists():
            freed_mirror_bytes += directory_size_bytes(mirror.mirror_dir)
            mirror.cleanup()
        freed_workspace_bytes += workspace_mgr.cleanup_repository(repo.id)
    return {
        "freed_mirror_bytes": freed_mirror_bytes,
        "freed_workspace_bytes": freed_workspace_bytes,
        "freed_bytes": freed_mirror_bytes + freed_workspace_bytes,
    }


@router.get("/storage-summary")
async def get_repositories_storage_summary(db: AsyncSession = Depends(get_db)):
    """Report real per-repository and aggregate disk/snapshot storage metrics."""
    repos = (
        await db.execute(select(Repository).order_by(Repository.created_at.desc()))
    ).scalars().all()
    iv_counts = dict(
        (
            await db.execute(
                select(IndexVersion.repository_id, func.count(IndexVersion.id)).group_by(IndexVersion.repository_id)
            )
        ).all()
    )
    active_job_counts = dict(
        (
            await db.execute(
                select(AnalysisJob.repository_id, func.count(AnalysisJob.id))
                .where(AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
                .group_by(AnalysisJob.repository_id)
            )
        ).all()
    )

    items = []
    total_mirror_bytes = 0
    total_workspace_bytes = 0
    total_snapshots = 0
    for repo in repos:
        usage = await asyncio.to_thread(_repo_disk_usage, repo)
        snap_count = int(iv_counts.get(repo.id, 0))
        total_mirror_bytes += usage["mirror_bytes"]
        total_workspace_bytes += usage["workspace_bytes"]
        total_snapshots += snap_count
        items.append({
            "repository_id": repo.id,
            "full_name": repo.full_name,
            "is_active": repo.is_active,
            "snapshot_count": snap_count,
            "active_jobs": int(active_job_counts.get(repo.id, 0)),
            "mirror_bytes": usage["mirror_bytes"],
            "workspace_bytes": usage["workspace_bytes"],
            "total_bytes": usage["mirror_bytes"] + usage["workspace_bytes"],
        })

    return {
        "repository_count": len(repos),
        "total_snapshots": total_snapshots,
        "total_mirror_bytes": total_mirror_bytes,
        "total_workspace_bytes": total_workspace_bytes,
        "total_bytes": total_mirror_bytes + total_workspace_bytes,
        "repositories": items,
    }


@router.post("/clear", status_code=200)
async def clear_all_repositories(
    body: ClearAllRequest = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """Destructively purge ALL repositories, jobs, snapshots, mirrors, and workspaces after explicit confirmation."""
    if body.confirm != "CLEAR_ALL_REPOSITORIES":
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation token 'CLEAR_ALL_REPOSITORIES' is required.",
        )

    repos = list((await db.execute(select(Repository))).scalars())
    repo_ids = [r.id for r in repos]
    cancelled_jobs = await cancel_repository_jobs(None, reason="Cleared all repositories")
    db_counts = await _delete_repositories_tx(db, repo_ids)
    disk_counts = await asyncio.to_thread(_cleanup_repo_files, repos)
    EphemeralWorkspaceManager().clear_all()

    remaining_repos = (await db.execute(select(func.count(Repository.id)))).scalar() or 0
    remaining_jobs = (await db.execute(select(func.count(AnalysisJob.id)))).scalar() or 0
    logger.info(
        "all_repositories_cleared",
        **db_counts,
        cancelled_jobs=cancelled_jobs,
        **disk_counts,
        verified_clean=(remaining_repos == 0 and remaining_jobs == 0),
    )
    return {
        "cleared": True,
        "deleted": db_counts["repositories"],
        "deleted_repository_ids": repo_ids,
        "cancelled_jobs": cancelled_jobs,
        **db_counts,
        **disk_counts,
        "verified_clean": remaining_repos == 0 and remaining_jobs == 0,
        "message": f"Cleared {db_counts['repositories']} repository(ies) and reclaimed {disk_counts['freed_bytes']} bytes.",
    }


@router.delete("", status_code=200)
async def delete_all_repositories(
    confirm: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Purge all repositories, cancelling active jobs and deleting DB rows, mirrors, and workspaces."""
    if confirm is not None and confirm != "CLEAR_ALL_REPOSITORIES":
        raise HTTPException(
            status_code=400,
            detail="Invalid confirmation token for clearing all repositories.",
        )
    repos = list((await db.execute(select(Repository))).scalars())
    repo_ids = [r.id for r in repos]
    cancelled_jobs = await cancel_repository_jobs(None, reason="Cleared all repositories")
    db_counts = await _delete_repositories_tx(db, repo_ids)
    disk_counts = await asyncio.to_thread(_cleanup_repo_files, repos)
    EphemeralWorkspaceManager().clear_all()

    remaining_repos = (await db.execute(select(func.count(Repository.id)))).scalar() or 0
    logger.info(
        "all_repositories_deleted",
        **db_counts,
        cancelled_jobs=cancelled_jobs,
        **disk_counts,
    )
    return {
        "deleted": db_counts["repositories"],
        "deleted_repository_ids": repo_ids,
        "cancelled_jobs": cancelled_jobs,
        **db_counts,
        **disk_counts,
        "verified_clean": remaining_repos == 0,
        "message": f"Deleted {db_counts['repositories']} repositories",
    }


@router.delete("/{repo_id}", status_code=200)
async def delete_repository(repo_id: str, db: AsyncSession = Depends(get_db)):
    """Delete a repository, cancelling active jobs and removing all DB rows, mirror, and temp workspaces."""
    repo = (
        await db.execute(select(Repository).where(Repository.id == repo_id))
    ).scalar_one_or_none()

    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    cancelled_jobs = await cancel_repository_jobs(repo_id, reason="Repository deleted")
    db_counts = await _delete_repositories_tx(db, [repo_id])
    disk_counts = await asyncio.to_thread(_cleanup_repo_files, [repo])

    orphan_jobs = (
        await db.execute(select(func.count(AnalysisJob.id)).where(AnalysisJob.repository_id == repo_id))
    ).scalar() or 0
    logger.info(
        "repository_deleted",
        repo_id=repo_id,
        cancelled_jobs=cancelled_jobs,
        **disk_counts,
        verified_clean=(orphan_jobs == 0),
    )
    return {
        "deleted": True,
        "repository_id": repo_id,
        "cancelled_jobs": cancelled_jobs,
        **db_counts,
        **disk_counts,
        "verified_clean": orphan_jobs == 0,
    }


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
        sync_state=getattr(repo, "sync_state", None),
        sync_error=getattr(repo, "sync_error", None),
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
                "message": c.message or "",
                "author": (c.author_name or "").strip() or "Unknown author",
                "external_commit_url": commit_external_url(repo, c.sha),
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
    indexed and ready. Branch discovery alone does not mean the selected
    branch has been analyzed.
    """
    repo = (
        await db.execute(select(Repository).where(Repository.id == repo_id))
    ).scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")

    branches_result = await db.execute(
        select(Branch).where(
            Branch.repository_id == repo_id,
            Branch.is_deleted == False,
        )
    )
    all_branches = branches_result.scalars().all()
    branches_accessible = sum(1 for branch in all_branches if branch.is_accessible)
    branches_discovered = len(all_branches)
    selected_branch_name = repo.selected_branch or repo.default_branch
    selected_branch = next(
        (branch for branch in all_branches if branch.name == selected_branch_name),
        None,
    )
    selected_branch_ready = bool(
        selected_branch
        and selected_branch.is_accessible
        and selected_branch.head_commit_sha
        and selected_branch.analyzed_commit_sha == selected_branch.head_commit_sha
        and selected_branch.sync_status.value == "synced"
    )

    selected_branch_job = and_(
        AnalysisJob.job_type == JobType.INCREMENTAL_INDEX,
        AnalysisJob.payload["branch_name"].as_string() == selected_branch_name,
    )
    initial_job = AnalysisJob.job_type == JobType.INITIAL_INGESTION
    job_priority = case(
        (
            and_(
                selected_branch_job,
                AnalysisJob.status == JobStatus.RUNNING,
            ),
            0,
        ),
        (
            and_(initial_job, AnalysisJob.status == JobStatus.RUNNING),
            1,
        ),
        (
            and_(initial_job, AnalysisJob.status == JobStatus.QUEUED),
            2,
        ),
        (
            and_(
                selected_branch_job,
                AnalysisJob.status == JobStatus.QUEUED,
            ),
            3,
        ),
        (initial_job, 4),
        (selected_branch_job, 5),
        else_=6,
    )
    job_result = await db.execute(
        select(AnalysisJob)
        .where(
            AnalysisJob.repository_id == repo_id,
            AnalysisJob.job_type.in_(INGESTION_JOB_TYPES),
        )
        .order_by(job_priority, AnalysisJob.created_at.desc())
        .limit(1)
    )
    job = job_result.scalar_one_or_none()

    iv_query = select(IndexVersion).where(IndexVersion.repository_id == repo_id)
    if selected_branch and selected_branch.head_commit_sha:
        iv_query = iv_query.where(IndexVersion.commit_sha == selected_branch.head_commit_sha)
    iv_result = await db.execute(iv_query.order_by(IndexVersion.created_at.desc()).limit(1))
    index_version = iv_result.scalar_one_or_none()

    if not job and not index_version:
        raise HTTPException(status_code=404, detail="No ingestion job found for this repository.")

    result_data = job.result_data if (job and isinstance(job.result_data, dict)) else {}
    status = job.status.value if job else (index_version.status.value if index_version else "unknown")
    stage = str(result_data.get("stage")) if result_data.get("stage") else None

    manifest = (index_version.context_manifest or {}) if index_version else {}
    has_symbols = bool(index_version and (index_version.symbols_indexed or 0) > 0)
    files_indexed = index_version.files_indexed if index_version else 0
    relationships_indexed = index_version.relationships_indexed if index_version else 0
    languages_detected = dict(index_version.languages or {}) if index_version else {}
    unsupported_languages = dict(manifest.get("unsupported_languages") or {}) if isinstance(manifest, dict) else {}
    has_code_files = any(lang in CODE_LANGUAGES for lang in languages_detected)

    indexing_status: Literal["complete", "partial", "failed", "pending"] = "pending"
    indexing_summary = ""

    if selected_branch_ready:
        if unsupported_languages or (index_version and index_version.errors):
            indexing_status = "partial"
            indexing_summary = (
                f"Selected branch indexed {files_indexed} file(s), {index_version.symbols_indexed} symbol(s), "
                "with parser or coverage gaps."
            )
        elif has_symbols or not has_code_files:
            indexing_status = "complete"
            indexing_summary = (
                f"Selected branch ready: {index_version.symbols_indexed} symbols extracted "
                f"from {files_indexed} files"
            )
        else:
            indexing_status = "partial"
            indexing_summary = (
                "The selected branch is ready, but 0 symbols were extracted from detected source files."
            )
    elif job and job.status == JobStatus.FAILED:
        indexing_status = "failed"
        indexing_summary = f"Ingestion failed: {job.error_message or 'Unknown error'}"
    elif index_version and index_version.status == IndexStatus.FAILED:
        indexing_status = "failed"
        errors = index_version.errors or []
        indexing_summary = f"Indexing failed: {errors[0]}" if errors else "Indexing failed without details"
    elif job and job.status == JobStatus.CANCELLED:
        indexing_status = "failed"
        indexing_summary = job.error_message or "Ingestion was cancelled."
    elif job and job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        indexing_status = "pending"
        if job.status == JobStatus.QUEUED:
            indexing_summary = (
                f"Retrying ingestion (attempt {job.attempt}/{job.max_attempts})."
                if (job.attempt or 0) > 0
                else "Waiting for a worker to analyze the selected branch."
            )
        elif stage == "cloning":
            indexing_summary = "Cloning or refreshing persistent Git mirror."
        elif stage == "discovering":
            indexing_summary = "Analyzing repository structure and branch layout."
        elif stage == "history":
            indexing_summary = "Recording branch commit history."
        elif stage == "finishing":
            indexing_summary = "Synthesizing repository overview."
        else:
            indexing_summary = "Indexing files, symbols, and relationships."
    else:
        indexing_status = "pending"
        if selected_branch:
            indexing_summary = "The selected branch is available, but its analysis has not finished."
        elif branches_discovered:
            indexing_summary = "Branches were discovered; waiting for selected-branch analysis."
        else:
            indexing_summary = "Waiting for branch discovery and indexing to start."

    if status == JobStatus.QUEUED.value:
        current_step = None
    elif selected_branch_ready:
        current_step = "completed"
    elif status == JobStatus.COMPLETED.value:
        current_step = None
    elif stage:
        current_step = stage
    elif index_version and index_version.status == IndexStatus.IN_PROGRESS:
        current_step = "indexing"
    elif job and job.status == JobStatus.RUNNING:
        current_step = "starting"
    else:
        current_step = None

    raw_stages = result_data.get("stages")
    parsed_stages: list[IngestionStageStatus] = []
    if isinstance(raw_stages, list):
        for s in raw_stages:
            if isinstance(s, dict) and s.get("name"):
                parsed_stages.append(IngestionStageStatus(
                    name=str(s["name"]),
                    key=s.get("key"),
                    status=s.get("status") or "pending",
                    detail=s.get("detail") or s.get("operation"),
                    operation=s.get("operation"),
                    started_at=s.get("started_at"),
                    completed_at=s.get("completed_at"),
                    duration_ms=s.get("duration_ms"),
                    processed=s.get("processed"),
                    total=s.get("total"),
                    error=s.get("error"),
                    metrics=s.get("metrics") or {},
                ))

    queue_health = get_job_queue().health_snapshot()
    overall_status = (
        "complete" if indexing_status == "complete"
        else "partially_complete" if indexing_status == "partial"
        else "failed" if indexing_status == "failed"
        else "running" if status == JobStatus.RUNNING.value
        else "pending"
    )

    return IngestionStatusResponse(
        repository_id=repo_id,
        job_id=job.id if job else "",
        job_type=job.job_type.value if job else "initial_ingestion",
        status=status,
        overall_status=overall_status,
        progress=100.0 if selected_branch_ready else (job.progress if job else 0.0),
        commit_sha=(
            index_version.commit_sha if index_version else (
                selected_branch.head_commit_sha if selected_branch else (job.commit_sha if job else None)
            )
        ),
        current_step=current_step,
        worker_status=str(queue_health["worker_status"]),
        worker_ready=bool(queue_health["running"]),
        worker_id=getattr(job, "worker_id", None) if job else None,
        queue_wait_ms=(result_data.get("metrics") or {}).get("queue_wait_ms") if isinstance(result_data.get("metrics"), dict) else None,
        retry_count=max(0, int(job.attempt or 1) - 1) if (job and job.attempt) else 0,
        max_retries=int(job.max_attempts) if job else 3,
        next_retry_at=job.next_retry_at.isoformat() if (job and getattr(job, "next_retry_at", None)) else None,
        languages_detected=languages_detected,
        files_indexed=files_indexed,
        symbols_indexed=index_version.symbols_indexed if index_version else 0,
        relationships_indexed=relationships_indexed,
        unsupported_languages=unsupported_languages,
        branches_discovered=branches_discovered,
        branches_accessible=branches_accessible,
        stages=parsed_stages,
        llm_status=dict(result_data.get("llm_status") or {}),
        metrics=dict(result_data.get("metrics") or {}),
        repository_overview=result_data.get("repository_overview"),
        errors=index_version.errors if index_version else [],
        warnings=index_version.warnings if index_version else [],
        error_message=job.error_message if job else None,
        has_symbols=bool(has_symbols),
        has_accessible_branches=bool(branches_accessible > 0),
        selected_branch_ready=selected_branch_ready,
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

    selected_branch = repo.selected_branch or repo.default_branch
    active_id = (
        await db.execute(
            select(AnalysisJob.id).where(
                AnalysisJob.repository_id == repo_id,
                AnalysisJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
            .where(
                or_(
                    AnalysisJob.job_type == JobType.INITIAL_INGESTION,
                    and_(
                        AnalysisJob.job_type == JobType.INCREMENTAL_INDEX,
                        AnalysisJob.payload["branch_name"].as_string() == selected_branch,
                    ),
                )
            )
            .order_by(
                case(
                    (AnalysisJob.job_type == JobType.INITIAL_INGESTION, 0),
                    else_=1,
                ),
                AnalysisJob.created_at.desc(),
            )
            .limit(1)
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
    """List pull requests with review state and merge info from the configured provider."""
    from prism.models import PullRequest as PR

    repo_result = await db.execute(select(Repository).where(Repository.id == repo_id))
    repo = repo_result.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    if repo.provider == RepoProvider.GITHUB:
        from prism.integrations.github_api import get_github_client

        provider_client = get_github_client(repo.full_name)
    elif repo.provider == RepoProvider.BITBUCKET:
        provider_client = get_bitbucket_client(repo.url, repo.full_name)
    else:
        provider_client = None

    provider_configured = bool(provider_client and provider_client.is_configured)
    can_sync_public_cloud = (
        repo.provider == RepoProvider.BITBUCKET
        and not isinstance(provider_client, BitbucketDataCenterClient)
    )
    if provider_client and (provider_configured or can_sync_public_cloud):
        try:
            provider_prs = await provider_client.list_prs(
                repo.full_name, state="all", per_page=50
            )
            for provider_pr in provider_prs:
                pr_result = await db.execute(
                    select(PR).where(
                        PR.repository_id == repo_id,
                        PR.pr_number == provider_pr.number,
                    )
                )
                pr_rec = pr_result.scalar_one_or_none()
                if pr_rec:
                    pr_rec.state = "merged" if provider_pr.merged else provider_pr.state
                    pr_rec.merged_at = (
                        _parse_gh_dt(provider_pr.merged_at) if provider_pr.merged_at else None
                    )
                    pr_rec.merge_commit_sha = provider_pr.merge_commit_sha
                    pr_rec.additions = provider_pr.additions
                    pr_rec.deletions = provider_pr.deletions
                    pr_rec.changed_files = provider_pr.changed_files
                    if provider_pr.review_state:
                        pr_rec.review_state = provider_pr.review_state
                else:
                    new_pr = PR(
                        repository_id=repo_id,
                        pr_number=provider_pr.number,
                        title=provider_pr.title or "",
                        author=provider_pr.author,
                        base_sha=provider_pr.base_sha,
                        head_sha=provider_pr.head_sha,
                        base_branch=provider_pr.base_branch,
                        head_branch=provider_pr.head_branch,
                        body=provider_pr.body,
                        state="merged" if provider_pr.merged else provider_pr.state,
                        merged_at=(
                            _parse_gh_dt(provider_pr.merged_at)
                            if provider_pr.merged_at else None
                        ),
                        merge_commit_sha=provider_pr.merge_commit_sha,
                        additions=provider_pr.additions,
                        deletions=provider_pr.deletions,
                        changed_files=provider_pr.changed_files,
                        review_state=provider_pr.review_state,
                    )
                    db.add(new_pr)
            await db.commit()
        except Exception as e:
            logger.warning(
                "provider_pr_sync_failed",
                provider=repo.provider.value,
                error=str(e),
            )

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
                "github_configured": bool(
                    repo.provider == RepoProvider.GITHUB and provider_configured
                ),
            }
            for pr in prs
        ],
        "total": len(prs),
        "github_configured": bool(
            repo.provider == RepoProvider.GITHUB and provider_configured
        ),
        "provider_configured": provider_configured,
        "provider": repo.provider.value,
    }


# ── Approve PR ──────────────────────────────────────────────


async def _verified_live_pr(db, repo, pr, report, gh):
    live = await gh.get_pr(repo.full_name, pr.pr_number)
    provider_name = (
        "Bitbucket" if repo.provider == RepoProvider.BITBUCKET else "GitHub"
    )
    if not live:
        raise HTTPException(
            status_code=422,
            detail=f"Unable to verify the current pull request on {provider_name}.",
        )
    pr.title = live.title
    pr.base_sha = live.base_sha
    pr.head_sha = live.head_sha
    pr.base_branch = live.base_branch
    pr.head_branch = live.head_branch
    pr.state = "merged" if live.merged else live.state
    if live.merged or live.state != "open":
        await db.commit()
        raise HTTPException(
            status_code=409,
            detail=f"Pull request is not open on {provider_name}.",
        )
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
    """Submit an approving review on the configured provider for a PR.

    Only allowed when:
    - Provider credentials are configured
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

    if repo.provider == RepoProvider.GITHUB:
        from prism.integrations.github_api import get_github_client

        provider_client = get_github_client(repo.full_name)
    elif repo.provider == RepoProvider.BITBUCKET:
        provider_client = get_bitbucket_client(repo.url, repo.full_name)
    else:
        provider_client = None

    if not provider_client or not provider_client.is_configured:
        provider_name = (
            "Bitbucket" if repo.provider == RepoProvider.BITBUCKET else "GitHub"
        )
        raise HTTPException(
            status_code=422,
            detail=f"{provider_name} credentials are not configured to enable PR approvals.",
        )

    await _verified_live_pr(db, repo, pr, report, provider_client)
    approval_body = (
        f"**PRISM Security Review — {report.review_state.value.upper().replace('_', ' ')}**\n\n"
        f"{report.recommended_action or 'Analysis complete.'}\n\n"
        f"Analysis run at commit `{report.commit_sha[:12]}`. "
        f"Model: `{report.llm_model or 'fallback'}`."
    )

    result = await provider_client.approve_pr(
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
    """Merge a PR via the configured provider API.

    Only allowed when:
    - Provider credentials are configured with merge permission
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

    if repo.provider == RepoProvider.GITHUB:
        from prism.integrations.github_api import get_github_client

        provider_client = get_github_client(repo.full_name)
    elif repo.provider == RepoProvider.BITBUCKET:
        provider_client = get_bitbucket_client(repo.url, repo.full_name)
    else:
        provider_client = None
    if not provider_client or not provider_client.is_configured:
        provider_name = (
            "Bitbucket" if repo.provider == RepoProvider.BITBUCKET else "GitHub"
        )
        raise HTTPException(
            status_code=422,
            detail=f"{provider_name} credentials are not configured.",
        )

    live = await _verified_live_pr(db, repo, pr, report, provider_client)
    if live.mergeable is False:
        raise HTTPException(status_code=409, detail="GitHub reports that this pull request is not mergeable.")
    if live.review_state == "CHANGES_REQUESTED":
        raise HTTPException(status_code=409, detail="GitHub has requested changes on this pull request.")

    result = await provider_client.merge_pr(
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


