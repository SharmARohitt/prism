"""Append-only explanation generations with a legacy compatibility cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.explainer import ChangeContext
from prism.models import Commit, ExplanationVersion


def context_hash(ctx: ChangeContext, branch_context: str | None = None) -> str:
    changed_files = sorted(
        (
            {
                "path": getattr(changed, "path", ""),
                "old_path": getattr(changed, "old_path", None),
                "status": getattr(changed, "status", ""),
                "additions": getattr(changed, "additions", 0) or 0,
                "deletions": getattr(changed, "deletions", 0) or 0,
            }
            for changed in ctx.changed_files
        ),
        key=lambda changed: changed["path"],
    )
    payload = {
        "sha": ctx.facts.sha,
        "parents": ctx.facts.parent_shas,
        "message": ctx.facts.message,
        "files": changed_files or list(ctx.facts.files),
        "patch": ctx.patch,
        "has_diff": ctx.has_diff,
        "omitted_files": sorted(ctx.omitted_files),
        "truncated_files": sorted(ctx.truncated_files),
        "index_evidence": ctx.index_evidence or {},
        "branch_context": branch_context,
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def version_dict(version: ExplanationVersion) -> dict[str, Any]:
    return {
        "id": version.id,
        "generation": version.generation,
        "summary": version.summary,
        "detail": version.detail or {},
        "analyzer_version": version.analyzer_version,
        "model": version.model,
        "fallback_reason": version.fallback_reason,
        "branch_context": version.branch_context,
        "context_hash": version.context_hash,
        "evidence": version.evidence or [],
        "uncertainty": version.uncertainty,
        "is_current": version.is_current,
        "supersedes_id": version.supersedes_id,
        "created_at": version.created_at.isoformat() if version.created_at else None,
    }


def _exact_branch_condition(branch_context: str | None):
    if branch_context is None:
        return ExplanationVersion.branch_context.is_(None)
    return ExplanationVersion.branch_context == branch_context


async def current_explanation(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
    *,
    branch_context: str | None = None,
    fallback_to_canonical: bool = False,
) -> ExplanationVersion | None:
    version = (
        await session.execute(
            select(ExplanationVersion)
            .where(
                ExplanationVersion.repository_id == repository_id,
                ExplanationVersion.commit_sha == commit_sha,
                ExplanationVersion.is_current.is_(True),
                _exact_branch_condition(branch_context),
            )
            .order_by(ExplanationVersion.generation.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if version is None and branch_context is not None and fallback_to_canonical:
        return await current_explanation(session, repository_id, commit_sha)
    return version


async def list_explanations(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
    *,
    branch_context: str | None = None,
) -> list[ExplanationVersion]:
    conditions = [
        ExplanationVersion.repository_id == repository_id,
        ExplanationVersion.commit_sha == commit_sha,
    ]
    if branch_context is not None:
        conditions.append(or_(
            ExplanationVersion.branch_context == branch_context,
            ExplanationVersion.branch_context.is_(None),
        ))
    return list((
        await session.execute(
            select(ExplanationVersion)
            .where(*conditions)
            .order_by(ExplanationVersion.generation.desc())
        )
    ).scalars())


_MAX_APPEND_ATTEMPTS = 5


def _retryable_append_error(exc: Exception) -> bool:
    """Only retry conflicts that are safe to replay from a fresh transaction."""
    if isinstance(exc, IntegrityError):
        message = str(exc.orig).lower()
        return (
            ("unique" in message or "duplicate key" in message)
            and "generation" in message
        )
    if isinstance(exc, OperationalError):
        sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if sqlstate in {"40001", "40P01"}:  # serialization failure or deadlock
            return True
        message = str(exc.orig).lower()
        return "locked" in message or "busy" in message
    return False


async def _locked_commit(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
) -> Commit:
    """Serialize history appends before any generation or current-row read."""
    statement = select(Commit).where(
        Commit.repository_id == repository_id,
        Commit.sha == commit_sha,
    )
    if session.get_bind().dialect.name == "sqlite":
        # SQLite has no row locks. A write transaction must be acquired before
        # reading max(generation), otherwise two readers can choose the same
        # value. The append owns this session's transaction, so finish any prior
        # work first rather than attempting an unsafe read-to-write upgrade.
        if session.in_transaction():
            await session.commit()
        await session.execute(text("BEGIN IMMEDIATE"))
    else:
        # PostgreSQL writers for the same commit wait on this row. Once the
        # lock is granted, READ COMMITTED sees the preceding append; stricter
        # isolation levels surface a retryable serialization failure instead.
        statement = statement.with_for_update()
    return (await session.execute(statement)).scalar_one()


async def _append_explanation_once(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
    *,
    summary: str,
    detail: dict[str, Any],
    analyzer_version: str,
    model: str | None,
    ctx: ChangeContext,
    branch_context: str | None,
    fingerprint: str,
    force: bool,
    requested_provider: str | None = None,
    requested_model: str | None = None,
    actual_provider: str | None = None,
    actual_model: str | None = None,
    fallback_reason: str | None = None,
    generation_status: str = "deterministic_fallback",
) -> ExplanationVersion:
    commit = await _locked_commit(session, repository_id, commit_sha)
    current = await current_explanation(
        session,
        repository_id,
        commit_sha,
        branch_context=branch_context,
    )
    if (
        current
        and not force
        and current.analyzer_version == analyzer_version
        and current.context_hash == fingerprint
    ):
        await session.commit()
        return current

    generation = (
        await session.execute(
            select(func.coalesce(func.max(ExplanationVersion.generation), 0) + 1).where(
                ExplanationVersion.repository_id == repository_id,
                ExplanationVersion.commit_sha == commit_sha,
            )
        )
    ).scalar_one()

    # Demote only rows in this explanation scope. Canonical and branch-specific
    # generations remain independently current, and legacy duplicate currents
    # are repaired without discarding history.
    await session.execute(
        update(ExplanationVersion)
        .where(
            ExplanationVersion.repository_id == repository_id,
            ExplanationVersion.commit_sha == commit_sha,
            ExplanationVersion.is_current.is_(True),
            _exact_branch_condition(branch_context),
        )
        .values(is_current=False)
    )

    evidence = [{
        "kind": detail.get("evidence", ""),
        "commit_sha": commit_sha,
        "files": ctx.facts.files[:80],
        "diff_available": ctx.has_diff,
        "omitted_files": ctx.omitted_files[:80],
        "truncated_files": ctx.truncated_files[:80],
        "snapshot_sha": (ctx.index_evidence or {}).get("snapshot_sha"),
        "analyzer_version": (ctx.index_evidence or {}).get("analyzer_version"),
        "code_model_manifest": (ctx.index_evidence or {}).get("manifest", {}),
        "context_hash": fingerprint,
    }]
    version = ExplanationVersion(
        repository_id=repository_id,
        commit_sha=commit_sha,
        generation=generation,
        supersedes_id=current.id if current else None,
        summary=summary,
        detail=detail,
        analyzer_version=analyzer_version,
        model=model,
        requested_provider=requested_provider,
        requested_model=requested_model,
        actual_provider=actual_provider,
        actual_model=actual_model,
        fallback_reason=fallback_reason,
        generation_status=generation_status,
        branch_context=branch_context,
        context_hash=fingerprint,
        evidence=evidence,
        uncertainty=detail.get("uncertainty") or detail.get("review_note") or None,
        is_current=True,
    )
    session.add(version)

    if branch_context is None:
        commit.explanation = summary
        commit.explanation_model = analyzer_version
        commit.explanation_detail = detail
    await session.commit()
    return version


async def append_explanation(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
    *,
    summary: str,
    detail: dict[str, Any],
    analyzer_version: str,
    model: str | None,
    ctx: ChangeContext,
    branch_context: str | None = None,
    force: bool = True,
    requested_provider: str | None = None,
    requested_model: str | None = None,
    actual_provider: str | None = None,
    actual_model: str | None = None,
    fallback_reason: str | None = None,
    generation_status: str = "deterministic_fallback",
) -> ExplanationVersion:
    """Append one generation and make it current within its branch scope.

    ``None`` is the canonical scope and owns the legacy commit cache. Other
    scopes retain independent current versions and generation chains. This
    function owns the supplied session's transaction; retries recompute
    generation and current state after rolling back the failed append attempt.
    """
    fingerprint = context_hash(ctx, branch_context)
    for attempt in range(_MAX_APPEND_ATTEMPTS):
        try:
            version = await _append_explanation_once(
                session,
                repository_id,
                commit_sha,
                summary=summary,
                detail=detail,
                analyzer_version=analyzer_version,
                model=model,
                ctx=ctx,
                branch_context=branch_context,
                fingerprint=fingerprint,
                force=force,
                requested_provider=requested_provider,
                requested_model=requested_model,
                actual_provider=actual_provider,
                actual_model=actual_model,
                fallback_reason=fallback_reason,
                generation_status=generation_status,
            )
        except Exception as exc:
            await session.rollback()
            if attempt + 1 == _MAX_APPEND_ATTEMPTS or not _retryable_append_error(exc):
                raise
            await asyncio.sleep(0.02 * (2 ** attempt))
            continue

        # Refresh opens a new transaction; close it so SQLite does not retain a
        # read lock after returning and custom expire-on-commit sessions work.
        await session.refresh(version)
        await session.commit()
        return version
    raise RuntimeError("unreachable append retry state")
