"""Branch discovery, role selection, and ancestry-aware comparison APIs."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.branch_context import resolve_branch, resolve_repository
from prism.core.git_mirror import GitMirror, is_valid_ref_name
from prism.database import get_db
from prism.models import Branch, Commit, IndexStatus, IndexVersion, PullRequest, Repository
from prism.worker.branches import ANALYZER_VERSION

router = APIRouter(prefix="/api/repositories", tags=["branches"])


class BranchSelection(BaseModel):
    branch: str
    purpose: Literal["view", "security_review", "production"] = "view"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@router.get("/{repo_id}/branches")
async def list_branches(
    repo_id: str,
    include_deleted: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    try:
        repo = await resolve_repository(db, repo_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    query = select(Branch).where(Branch.repository_id == repo_id)
    if not include_deleted:
        query = query.where(Branch.is_deleted == False)
    branches = (await db.execute(query.order_by(Branch.is_default.desc(), Branch.name))).scalars().all()
    head_shas = {branch.head_commit_sha for branch in branches if branch.head_commit_sha}
    commits = {
        commit.sha: commit
        for commit in (
            await db.execute(
                select(Commit).where(
                    Commit.repository_id == repo_id,
                    Commit.sha.in_(head_shas),
                )
            )
        ).scalars()
    } if head_shas else {}
    snapshots = {
        version.commit_sha: version
        for version in (
            await db.execute(
                select(IndexVersion).where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha.in_(head_shas),
                )
            )
        ).scalars()
    } if head_shas else {}
    pull_requests = (
        await db.execute(select(PullRequest).where(PullRequest.repository_id == repo_id))
    ).scalars().all()
    pr_sources = {pr.head_branch for pr in pull_requests if pr.head_branch}
    pr_targets = {pr.base_branch for pr in pull_requests if pr.base_branch}
    selected = repo.selected_branch or repo.default_branch

    items = []
    for branch in branches:
        commit = commits.get(branch.head_commit_sha or "")
        roles = []
        if branch.is_default:
            roles.append("default")
        if branch.name == selected:
            roles.append("selected")
        if branch.is_security_review:
            roles.append("security_review")
        if branch.is_production:
            roles.append("production")
        if branch.name in pr_sources:
            roles.append("pr_source")
        if branch.name in pr_targets:
            roles.append("pr_target")
        snapshot = snapshots.get(branch.head_commit_sha or "")
        items.append({
            "id": branch.id,
            "name": branch.name,
            "roles": roles,
            "is_default": branch.is_default,
            "is_accessible": branch.is_accessible,
            "is_deleted": branch.is_deleted,
            "head_commit_sha": branch.head_commit_sha,
            "analyzed_commit_sha": branch.analyzed_commit_sha,
            "analysis_current": bool(
                branch.head_commit_sha
                and branch.analyzed_commit_sha == branch.head_commit_sha
                and branch.sync_status.value == "synced"
                and snapshot
                and snapshot.analyzer_version == ANALYZER_VERSION
                and snapshot.status in (IndexStatus.COMPLETED, IndexStatus.PARTIAL)
            ),
            "analysis_version": snapshot.analyzer_version if snapshot else None,
            "analysis_status": snapshot.status.value if snapshot else None,
            "latest_commit": {
                "sha": commit.sha,
                "short_sha": commit.sha[:12],
                "message": commit.message.split("\n")[0] if commit.message else "",
                "committed_at": _iso(commit.committed_at),
            } if commit else None,
            "commit_count": branch.commit_count,
            "sync_status": branch.sync_status.value,
            "last_synced_at": _iso(branch.last_synced_at),
            "last_successful_analysis_at": _iso(branch.last_successful_analysis_at),
            "review_state": branch.review_state.value,
            "analysis_error": branch.analysis_error,
            "deleted_at": _iso(branch.deleted_at),
        })

    return {
        "branches": items,
        "total": len(items),
        "selected_branch": selected,
        "default_branch": repo.default_branch,
        "production_branch": repo.production_branch,
        "security_review_branch": repo.security_review_branch,
    }


@router.post("/{repo_id}/branches/select")
async def select_branch_role(
    repo_id: str,
    selection: BranchSelection,
    db: AsyncSession = Depends(get_db),
):
    try:
        if not selection.branch:
            if selection.purpose == "view":
                raise HTTPException(status_code=400, detail="A branch must be selected for viewing")
            repo = await resolve_repository(db, repo_id)
            branch = None
        else:
            if not is_valid_ref_name(selection.branch):
                raise HTTPException(status_code=400, detail="Invalid branch name")
            repo, branch = await resolve_branch(db, repo_id, selection.branch)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if selection.purpose == "view":
        repo.selected_branch = branch.name
    elif selection.purpose == "security_review":
        repo.security_review_branch = branch.name if branch else None
    else:
        repo.production_branch = branch.name if branch else None

    branches = (
        await db.execute(select(Branch).where(Branch.repository_id == repo_id))
    ).scalars().all()
    for item in branches:
        item.is_security_review = item.name == repo.security_review_branch
        item.is_production = item.name == repo.production_branch
    await db.commit()
    return {
        "selected_branch": repo.selected_branch,
        "security_review_branch": repo.security_review_branch,
        "production_branch": repo.production_branch,
    }


@router.get("/{repo_id}/branches/compare")
async def compare_branches(
    repo_id: str,
    base: str = Query(..., min_length=1, max_length=255),
    head: str = Query(..., min_length=1, max_length=255),
    commit_limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    if not is_valid_ref_name(base) or not is_valid_ref_name(head):
        raise HTTPException(status_code=400, detail="Invalid branch name")
    try:
        repo = await resolve_repository(db, repo_id)
        await resolve_branch(db, repo_id, base)
        await resolve_branch(db, repo_id, head)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    mirror = GitMirror(repo.id, repo.url, Path(repo.mirror_path) if repo.mirror_path else None)
    try:
        comparison = await mirror.compare_branches(base, head)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Unable to compare branches") from exc

    base_files = {changed.path: changed for changed in comparison.base_changed_files}
    head_files = {changed.path: changed for changed in comparison.head_changed_files}
    files = []
    for path in sorted(set(base_files) | set(head_files)):
        in_base = path in base_files
        in_head = path in head_files
        changed = head_files.get(path) or base_files[path]
        files.append({
            "path": path,
            "old_path": changed.old_path,
            "side": "both" if in_base and in_head else "head" if in_head else "base",
            "status": changed.status,
            "additions": changed.additions,
            "deletions": changed.deletions,
        })

    return {
        "base_branch": comparison.base_branch,
        "head_branch": comparison.head_branch,
        "base_sha": comparison.base_sha,
        "head_sha": comparison.head_sha,
        "merge_base_sha": comparison.merge_base_sha,
        "base_only_count": len(comparison.base_only_shas),
        "head_only_count": len(comparison.head_only_shas),
        "base_only_shas": comparison.base_only_shas[:commit_limit],
        "head_only_shas": comparison.head_only_shas[:commit_limit],
        "commits_truncated": (
            len(comparison.base_only_shas) > commit_limit
            or len(comparison.head_only_shas) > commit_limit
        ),
        "files_changed": files,
        "files_changed_count": len(files),
        "semantics": "Commits and files are compared from the Git merge base, not tip-to-tip.",
    }
