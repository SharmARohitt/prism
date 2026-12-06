"""Shared branch and snapshot resolution for repository-scoped APIs."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.models import Branch, IndexStatus, IndexVersion, Repository


async def resolve_repository(db: AsyncSession, repo_id: str) -> Repository:
    repo = (await db.execute(select(Repository).where(Repository.id == repo_id))).scalar_one_or_none()
    if not repo:
        raise ValueError("Repository not found")
    return repo


async def resolve_branch(
    db: AsyncSession,
    repo_id: str,
    branch_name: str | None = None,
) -> tuple[Repository, Branch]:
    repo = await resolve_repository(db, repo_id)
    if branch_name:
        branch = (
            await db.execute(
                select(Branch).where(
                    Branch.repository_id == repo_id,
                    Branch.name == branch_name,
                    Branch.is_deleted == False,
                    Branch.is_accessible == True,
                )
            )
        ).scalar_one_or_none()
        if not branch:
            raise ValueError("Branch not found or not accessible")
        return repo, branch

    candidates = [
        candidate
        for candidate in (repo.selected_branch, repo.default_branch, "main", "master")
        if candidate
    ]
    for candidate in candidates:
        branch = (
            await db.execute(
                select(Branch).where(
                    Branch.repository_id == repo_id,
                    Branch.name == candidate,
                    Branch.is_deleted == False,
                    Branch.is_accessible == True,
                )
            )
        ).scalar_one_or_none()
        if branch:
            return repo, branch

    fallback = (
        await db.execute(
            select(Branch)
            .where(
                Branch.repository_id == repo_id,
                Branch.is_deleted == False,
                Branch.is_accessible == True,
            )
            .order_by(Branch.is_default.desc(), Branch.last_synced_at.desc(), Branch.name)
            .limit(1)
        )
    ).scalar_one_or_none()
    if not fallback:
        raise ValueError("Branch not found or not accessible")
    return repo, fallback


async def resolve_snapshot(
    db: AsyncSession,
    repo_id: str,
    branch_name: str | None = None,
) -> tuple[Repository, Branch, IndexVersion | None]:
    repo, branch = await resolve_branch(db, repo_id, branch_name)
    sha = branch.analyzed_commit_sha or branch.head_commit_sha
    snapshot = None
    if sha:
        snapshot = (
            await db.execute(
                select(IndexVersion).where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha == sha,
                    IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
                )
            )
        ).scalar_one_or_none()
    return repo, branch, snapshot
