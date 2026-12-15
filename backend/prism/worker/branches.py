"""Branch discovery, canonical history, and version-aware snapshot persistence."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from prism.config import get_settings
from prism.core.git_mirror import (
    BranchDiscovery,
    GitMirror,
    SourceSnapshotSize,
    detect_language,
)
from prism.core.indexer import CODE_LANGUAGES, CodeIndexer, is_parser_available
from prism.database import get_session
from prism.logging_config import get_logger
from prism.models import (
    Branch,
    BranchSyncStatus,
    Commit,
    CommitFileChange,
    FileEntry,
    IndexStatus,
    IndexVersion,
    RelationCertainty,
    Relationship,
    PullRequest,
    Repository,
    Symbol,
    _uuid,
    branch_commits,
)

logger = get_logger("prism.worker.branches")
ANALYZER_VERSION = "tree-sitter-evidence@2"


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    """SQLite drops timezone offsets; persisted worker timestamps are UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _next_timestamp(previous: datetime | None = None) -> datetime:
    value = _now()
    if previous is not None and value <= _as_utc(previous):
        value = _as_utc(previous) + timedelta(microseconds=1)
    return value


class SnapshotAnalysisError(RuntimeError):
    """A shared snapshot failed or could not be claimed by this writer."""


@dataclass
class _SnapshotLease:
    repository_id: str
    commit_sha: str
    index_version_id: str
    token: datetime
    guard: asyncio.Lock = field(default_factory=asyncio.Lock)
    lost: bool = False


def _completed_snapshot_is_usable(version: IndexVersion) -> bool:
    if version.status != IndexStatus.COMPLETED or version.analyzer_version != ANALYZER_VERSION:
        return False
    manifest = version.context_manifest or {}
    if not (version.files_indexed or manifest.get("empty_repository")):
        return False
    # Invalidate legacy C# snapshots that were marked COMPLETED with 0 symbols before C# parser support.
    if (version.languages or {}).get("csharp", 0) > 0 and version.symbols_indexed == 0 and is_parser_available("csharp"):
        return False
    return True


async def _prune_superseded_snapshots(
    session: AsyncSession,
    repo_id: str,
    keep_ids: set[str],
    retention_limit: int,
) -> int:
    """Delete unreferenced old IndexVersion snapshots beyond retention_limit."""
    if retention_limit < 1:
        return 0
    protected_shas: set[str] = set()
    for head_sha, analyzed_sha in (
        await session.execute(
            select(Branch.head_commit_sha, Branch.analyzed_commit_sha).where(
                Branch.repository_id == repo_id,
                Branch.is_deleted == False,
            )
        )
    ).all():
        if head_sha:
            protected_shas.add(head_sha)
        if analyzed_sha:
            protected_shas.add(analyzed_sha)
    for base_sha, pr_head_sha in (
        await session.execute(
            select(PullRequest.base_sha, PullRequest.head_sha).where(
                PullRequest.repository_id == repo_id
            )
        )
    ).all():
        if base_sha:
            protected_shas.add(base_sha)
        if pr_head_sha:
            protected_shas.add(pr_head_sha)

    versions = (
        await session.execute(
            select(IndexVersion)
            .where(
                IndexVersion.repository_id == repo_id,
                IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL, IndexStatus.FAILED]),
            )
            .order_by(IndexVersion.created_at.desc())
        )
    ).scalars().all()

    evict_ids: list[str] = []
    retained = 0
    for iv in versions:
        if iv.id in keep_ids or iv.is_active or iv.commit_sha in protected_shas:
            retained += 1
            continue
        if retained < retention_limit:
            retained += 1
            continue
        evict_ids.append(iv.id)

    if not evict_ids:
        return 0
    await session.execute(delete(Relationship).where(Relationship.index_version_id.in_(evict_ids)))
    await session.execute(delete(Symbol).where(Symbol.index_version_id.in_(evict_ids)))
    await session.execute(delete(FileEntry).where(FileEntry.index_version_id.in_(evict_ids)))
    await session.execute(
        update(IndexVersion)
        .where(IndexVersion.parent_index_version_id.in_(evict_ids))
        .values(parent_index_version_id=None)
    )
    await session.execute(delete(IndexVersion).where(IndexVersion.id.in_(evict_ids)))
    return len(evict_ids)


def _snapshot_result(version: IndexVersion, *, reused: bool) -> dict[str, Any]:
    return {
        "index_version_id": version.id,
        "commit_sha": version.commit_sha,
        "files_indexed": version.files_indexed,
        "symbols_indexed": version.symbols_indexed,
        "relationships_indexed": version.relationships_indexed,
        "status": version.status.value,
        "errors": list(version.errors or []),
        "reused_files": version.reused_files,
        "reused_snapshot": reused,
        "snapshot_version": version.snapshot_version,
        "git_tree_sha": version.git_tree_sha,
    }


def _snapshot_failure_message(version: IndexVersion) -> str:
    errors = [str(error) for error in (version.errors or []) if str(error).strip()]
    return "; ".join(errors) or f"Snapshot {version.commit_sha[:12]} is {version.status.value}"


async def _load_snapshot(
    session: AsyncSession,
    repo_id: str,
    commit_sha: str,
) -> IndexVersion | None:
    return (
        await session.execute(
            select(IndexVersion).where(
                IndexVersion.repository_id == repo_id,
                IndexVersion.commit_sha == commit_sha,
            )
        )
    ).scalar_one_or_none()


async def _renew_snapshot_lease_locked(lease: _SnapshotLease) -> bool:
    """Extend a lease only while the caller still owns its fencing token."""
    async with get_session() as session:
        token = _next_timestamp(lease.token)
        result = await session.execute(
            update(IndexVersion)
            .where(
                IndexVersion.id == lease.index_version_id,
                IndexVersion.status == IndexStatus.IN_PROGRESS,
                IndexVersion.started_at == lease.token,
            )
            .values(started_at=token)
        )
        await session.commit()
        if result.rowcount != 1:
            lease.lost = True
            return False
        lease.token = token
        return True


async def _renew_snapshot_lease(lease: _SnapshotLease) -> bool:
    async with lease.guard:
        if lease.lost:
            return False
        return await _renew_snapshot_lease_locked(lease)


async def _heartbeat_snapshot_lease(lease: _SnapshotLease, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            if not await _renew_snapshot_lease(lease):
                return
        except Exception as exc:
            # Keep the writer alive through transient database errors. Every
            # result/failure write is still protected by the fencing token.
            logger.warning(
                "snapshot_heartbeat_failed",
                repo_id=lease.repository_id,
                commit=lease.commit_sha[:12],
                error=str(exc),
            )


async def _stop_heartbeat(task: asyncio.Task | None) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logger.warning("snapshot_heartbeat_stop_failed", error=str(exc))


async def _acquire_snapshot_lease(
    repo_id: str,
    commit_sha: str,
    branch_name: str | None,
    *,
    force: bool,
) -> tuple[_SnapshotLease | None, IndexVersion]:
    """Claim the unique snapshot row, waiting for an existing writer if needed.

    ``started_at`` is both the lease expiry and a compare-and-swap fencing token.
    The unique constraint decides the winner when two processes first insert the
    same repository/SHA. A loser reloads that row instead of failing it.
    """
    timeout = max(1, get_settings().job_timeout_seconds)
    deadline = asyncio.get_running_loop().time() + timeout
    saw_conflict = False

    while True:
        delay = 0.0
        async with get_session() as session:
            existing = await _load_snapshot(session, repo_id, commit_sha)
            now = _now()

            if existing is not None and saw_conflict:
                if existing.status in (IndexStatus.COMPLETED, IndexStatus.PARTIAL) and (
                    existing.analyzer_version == ANALYZER_VERSION
                ):
                    return None, existing
                if existing.status == IndexStatus.FAILED:
                    raise SnapshotAnalysisError(_snapshot_failure_message(existing))

            if existing is not None and _completed_snapshot_is_usable(existing) and not force:
                return None, existing

            if existing is None:
                candidate = IndexVersion(
                    repository_id=repo_id,
                    commit_sha=commit_sha,
                    branch_name=branch_name,
                    analyzer_version=ANALYZER_VERSION,
                    status=IndexStatus.IN_PROGRESS,
                    started_at=now,
                    errors=[],
                    warnings=[],
                )
                session.add(candidate)
                try:
                    await session.flush()
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    saw_conflict = True
                else:
                    return _SnapshotLease(
                        repository_id=repo_id,
                        commit_sha=commit_sha,
                        index_version_id=candidate.id,
                        token=now,
                    ), candidate
                continue

            expired = (
                existing.started_at is None
                or _as_utc(existing.started_at) <= now - timedelta(seconds=timeout)
            )
            if existing.status == IndexStatus.IN_PROGRESS and not expired:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise SnapshotAnalysisError(
                        f"Timed out waiting for snapshot {commit_sha[:12]} analysis"
                    )
                delay = min(0.1, remaining)
                saw_conflict = True
            else:
                token = _next_timestamp(existing.started_at)
                result = await session.execute(
                    update(IndexVersion)
                    .where(
                        IndexVersion.id == existing.id,
                        IndexVersion.status == existing.status,
                        IndexVersion.started_at == existing.started_at,
                    )
                    .values(
                        branch_name=branch_name or existing.branch_name,
                        analyzer_version=ANALYZER_VERSION,
                        status=IndexStatus.IN_PROGRESS,
                        started_at=token,
                        completed_at=None,
                        errors=[],
                        warnings=[],
                    )
                )
                await session.commit()
                if result.rowcount == 1:
                    return _SnapshotLease(
                        repository_id=repo_id,
                        commit_sha=commit_sha,
                        index_version_id=existing.id,
                        token=token,
                    ), existing
                await session.rollback()
                saw_conflict = True

        if delay:
            await asyncio.sleep(delay)


async def _find_parent_snapshot(
    mirror: GitMirror,
    repo_id: str,
    commit_sha: str,
    branch_name: str | None,
    excluded_version_id: str | None,
) -> IndexVersion | None:
    """Choose a completed parent or prior branch snapshot proven to be an ancestor."""
    parent_shas = await mirror.get_parent_shas(commit_sha)
    analyzed_sha: str | None = None
    if branch_name:
        async with get_session() as session:
            analyzed_sha = (
                await session.execute(
                    select(Branch.analyzed_commit_sha).where(
                        Branch.repository_id == repo_id,
                        Branch.name == branch_name,
                    )
                )
            ).scalar_one_or_none()

    candidate_shas = set(parent_shas)
    if analyzed_sha:
        candidate_shas.add(analyzed_sha)
    if not candidate_shas:
        return None

    async with get_session() as session:
        query = select(IndexVersion).where(
            IndexVersion.repository_id == repo_id,
            IndexVersion.commit_sha.in_(candidate_shas),
            IndexVersion.status == IndexStatus.COMPLETED,
            IndexVersion.analyzer_version == ANALYZER_VERSION,
        )
        if excluded_version_id:
            query = query.where(IndexVersion.id != excluded_version_id)
        candidates = {
            version.commit_sha: version
            for version in (await session.execute(query)).scalars()
        }

    if analyzed_sha and analyzed_sha in candidates:
        if analyzed_sha in parent_shas or await mirror.contains_commit(commit_sha, analyzed_sha):
            return candidates[analyzed_sha]
        logger.info(
            "snapshot_parent_rejected",
            repo_id=repo_id,
            commit=commit_sha[:12],
            candidate=analyzed_sha[:12],
            reason="not_an_ancestor",
        )
    for parent_sha in parent_shas:
        if parent_sha in candidates:
            return candidates[parent_sha]
    return None


async def persist_branch_discovery(
    mirror: GitMirror,
    repo_id: str,
    discovery: BranchDiscovery | None = None,
    *,
    only_branch: str | None = None,
) -> tuple[BranchDiscovery, list[str]]:
    """Record current remote refs without allowing an older snapshot to regress them."""
    expected_states: dict[str, tuple[str | None, bool, bool]] | None = None
    expected_default_branch: str | None = None
    if discovery is None:
        # Capture the database state before reading the mirror. A concurrent
        # worker may persist a newer ref while this snapshot is being read; the
        # compare below then discards only the stale branch writes.
        async with get_session() as session:
            repo = (
                await session.execute(select(Repository).where(Repository.id == repo_id))
            ).scalar_one_or_none()
            if not repo:
                raise ValueError(f"Repository {repo_id} not found")
            expected_default_branch = repo.default_branch
            branch_query = select(Branch).where(Branch.repository_id == repo_id)
            if only_branch:
                branch_query = branch_query.where(Branch.name == only_branch)
            stored_branches = (await session.execute(branch_query)).scalars().all()
            expected_states = {
                branch.name: (
                    branch.head_commit_sha,
                    branch.is_deleted,
                    branch.is_accessible,
                )
                for branch in stored_branches
            }
            known_counts = {
                branch.name: (branch.head_commit_sha, branch.commit_count)
                for branch in stored_branches
            }
        if only_branch:
            remote = await mirror.get_branch_ref(only_branch)
            discovery = BranchDiscovery(
                branches=[remote],
                default_branch=expected_default_branch,
            )
        else:
            discovery = await mirror.discover_branches(known_counts=known_counts)
    changed: list[str] = []
    errors_by_branch = {
        error.split(":", 1)[0]: error for error in discovery.errors if ":" in error
    }
    discovered_names = {branch.name for branch in discovery.branches}

    async with get_session() as session:
        repo = (await session.execute(select(Repository).where(Repository.id == repo_id))).scalar_one_or_none()
        if not repo:
            raise ValueError(f"Repository {repo_id} not found")

        branch_query = select(Branch).where(Branch.repository_id == repo_id)
        if only_branch:
            branch_query = branch_query.where(Branch.name == only_branch)
        branches = {
            branch.name: branch
            for branch in (
                await session.execute(branch_query.with_for_update())
            ).scalars()
        }
        head_shas = {branch.head_sha for branch in discovery.branches}
        snapshots = {
            version.commit_sha: version
            for version in (
                await session.execute(
                    select(IndexVersion).where(
                        IndexVersion.repository_id == repo_id,
                        IndexVersion.commit_sha.in_(head_shas),
                    )
                )
            ).scalars()
        }

        skipped_names: set[str] = set()

        def branch_state_changed(name: str, branch: Branch | None) -> bool:
            if expected_states is None:
                return False
            expected = expected_states.get(name)
            if expected is None:
                return branch is not None
            return branch is None or (
                branch.head_commit_sha,
                branch.is_deleted,
                branch.is_accessible,
            ) != expected

        for remote in discovery.branches:
            branch = branches.get(remote.name)
            if branch_state_changed(remote.name, branch):
                skipped_names.add(remote.name)
                logger.info(
                    "branch_discovery_not_current",
                    repo_id=repo_id,
                    branch=remote.name,
                    observed=remote.head_sha[:12],
                )
                continue
            if branch is None:
                branch = Branch(repository_id=repo_id, name=remote.name)
                session.add(branch)
                branches[remote.name] = branch
                changed.append(remote.name)
            elif (
                branch.is_deleted
                or not branch.is_accessible
                or branch.head_commit_sha != remote.head_sha
                or branch.analyzed_commit_sha != remote.head_sha
                or snapshots.get(remote.head_sha) is None
                or snapshots[remote.head_sha].analyzer_version != ANALYZER_VERSION
                or snapshots[remote.head_sha].status not in (
                    IndexStatus.COMPLETED,
                    IndexStatus.PARTIAL,
                )
            ):
                changed.append(remote.name)

            branch.head_commit_sha = remote.head_sha
            branch.commit_count = remote.commit_count
            branch.is_accessible = True
            branch.is_deleted = False
            branch.deleted_at = None
            branch.last_synced_at = _now()
            branch.analysis_error = None
            branch.sync_status = (
                BranchSyncStatus.SYNCED
                if branch.analyzed_commit_sha == remote.head_sha
                else BranchSyncStatus.PENDING
            )

        skip_deletion_due_to_error = bool(not discovery.branches and discovery.errors)
        for name, branch in branches.items():
            if name in discovered_names or branch_state_changed(name, branch):
                continue
            if name in errors_by_branch:
                error_msg = errors_by_branch[name]
                # Classify the error to determine retry strategy
                is_transient = any(keyword in error_msg.lower() for keyword in [
                    "temporary", "timeout", "connection", "retry", "unavailable",
                    "temporarily"
                ])
                # Mark as FAILED for persistent errors (permissions, missing branches)
                # but keep PENDING for transient errors to retry next sync
                if is_transient:
                    branch.sync_status = BranchSyncStatus.PENDING
                    branch.is_accessible = False
                    branch.analysis_error = f"[TRANSIENT] {error_msg} - will retry on next sync"
                else:
                    branch.sync_status = BranchSyncStatus.FAILED
                    branch.is_accessible = False
                    branch.analysis_error = error_msg
                continue
            if skip_deletion_due_to_error:
                continue
            if not branch.is_deleted:
                branch.is_deleted = True
                branch.is_accessible = False
                branch.deleted_at = _now()
                branch.sync_status = BranchSyncStatus.DELETED
                branch.analysis_error = None

        if discovery.default_branch and (
            expected_default_branch is None or repo.default_branch == expected_default_branch
        ):
            repo.default_branch = discovery.default_branch

        accessible_names = {
            name
            for name, branch in branches.items()
            if not branch.is_deleted and branch.is_accessible
        }
        
        # If no accessible branches, try to find any branch (even with errors) for fallback selection
        # This ensures dashboard can still load partially
        any_synced_names = {
            name
            for name, branch in branches.items()
            if not branch.is_deleted and (branch.is_accessible or branch.sync_status in (BranchSyncStatus.PENDING, BranchSyncStatus.SYNCED))
        }
        
        if accessible_names and (
            not repo.selected_branch or repo.selected_branch not in accessible_names
        ):
            if repo.default_branch in accessible_names:
                repo.selected_branch = repo.default_branch
            else:
                repo.selected_branch = sorted(accessible_names)[0]
        elif not accessible_names and any_synced_names and not repo.selected_branch:
            # Fallback: select any synced branch even if marked pending
            # This allows dashboard to load with partial data
            if repo.default_branch in any_synced_names:
                repo.selected_branch = repo.default_branch
            else:
                repo.selected_branch = sorted(any_synced_names)[0]

        has_transient_errors = any(
            "[TRANSIENT]" in (branch.analysis_error or "")
            for branch in branches.values()
            if branch.sync_status == BranchSyncStatus.PENDING
        )
        if has_transient_errors:
            repo.sync_state = "degraded"
            repo.sync_error = "Some branches temporarily unavailable - will retry next sync"
        elif not accessible_names:
            if any_synced_names:
                # We have branches but they're in pending/error state - still show dashboard
                repo.sync_state = "degraded"
                repo.sync_error = "Branches detected but analysis pending - dashboard may be incomplete"
            elif discovery.errors:
                repo.sync_state = "failed"
                repo.sync_error = "; ".join(discovery.errors[:3])
            else:
                repo.sync_state = "no_branches"
                repo.sync_error = "No accessible branches found"
        elif discovery.errors:
            repo.sync_state = "partially_available"
            repo.sync_error = "; ".join(discovery.errors[:3])
        else:
            repo.sync_state = "ready"
            repo.sync_error = None

        for name, branch in branches.items():
            if name in skipped_names:
                continue
            branch.is_default = branch.name == repo.default_branch
            branch.is_production = branch.name == repo.production_branch
            branch.is_security_review = branch.name == repo.security_review_branch
        repo.updated_at = _now()
        await session.commit()

    return discovery, sorted(set(changed))


async def record_branch_history(
    mirror: GitMirror,
    repo_id: str,
    branch_name: str,
    *,
    limit: int | None = None,
    include_stats: bool = True,
    incremental: bool = False,
    previous_head_sha: str | None = None,
) -> int:
    """Persist canonical commits and reconcile current branch ancestry."""
    range_had_history = False
    if incremental and previous_head_sha:
        history, reachable = await mirror.get_branch_history_snapshot(
            branch_name,
            limit=limit,
            include_stats=include_stats,
            since_sha=previous_head_sha,
        )
        range_had_history = bool(history)
        # Empty retry ranges still need the observed head persisted.
        if incremental and previous_head_sha and not history and reachable:
            history = await mirror.get_commit_history(
                reachable[0],
                limit=1,
                include_stats=include_stats,
            )
        reachable_shas = set(reachable)
    else:
        history = await mirror.get_commit_history(
            branch_name,
            limit=limit,
            include_stats=include_stats,
        )
        reachable_shas = {info["sha"] for info in history} if limit is None else set()
    async with get_session() as session:
        branch = (
            await session.execute(
                select(Branch).where(
                    Branch.repository_id == repo_id,
                    Branch.name == branch_name,
                ).with_for_update()
            )
        ).scalar_one_or_none()
        if not branch:
            raise ValueError(f"Branch {branch_name} is not connected")

        # Git history is read before this transaction. If another worker has
        # already moved the branch head, retain canonical commits but never
        # reconcile links against the stale ref snapshot.
        observed_head_sha = branch.head_commit_sha
        history_head_sha = history[0]["sha"] if history else None
        reconcile_branch = (
            history_head_sha is not None
            and (observed_head_sha is None or history_head_sha == observed_head_sha)
        ) or (
            not history
            and observed_head_sha is not None
            and observed_head_sha in reachable_shas
        )
        previous_is_linked = False
        if incremental and previous_head_sha:
            previous_is_linked = bool((
                await session.execute(
                    select(branch_commits.c.commit_id)
                    .join(Commit, Commit.id == branch_commits.c.commit_id)
                    .where(
                        branch_commits.c.branch_id == branch.id,
                        Commit.repository_id == repo_id,
                        Commit.sha == previous_head_sha,
                    )
                )
            ).scalar_one_or_none())
        fast_forward = bool(
            incremental
            and previous_head_sha
            and range_had_history
            and previous_head_sha in reachable_shas
            and previous_is_linked
            and reconcile_branch
        )
        history_shas = {info["sha"] for info in history}
        
        # Phase 1 optimization: Lazy-load commits in batches instead of loading all commits
        # for the repository. For a 10,000-commit repo, this avoids loading 100MB into memory.
        # Batch size 1000 means max ~11MB per batch for typical commits.
        def batch_shas(shas: set[str], batch_size: int = 1000) -> list[set[str]]:
            """Split SHAs into batches for pagination."""
            shas_list = list(shas)
            return [set(shas_list[i:i+batch_size]) for i in range(0, len(shas_list), batch_size)]
        
        # Load both history SHAs and reachable SHAs (if doing full history), batched
        all_shas_to_load = history_shas | reachable_shas
        existing: dict[str, Commit] = {}
        for shas_batch in batch_shas(all_shas_to_load):
            existing_query = select(Commit).where(
                Commit.repository_id == repo_id,
                Commit.sha.in_(shas_batch),
            )
            for commit in (await session.execute(existing_query)).scalars():
                existing[commit.sha] = commit
        
        stored = 0

        for info in history:
            commit = existing.get(info["sha"])
            if commit is None:
                commit = Commit(
                    repository_id=repo_id,
                    sha=info["sha"],
                    message=info.get("message", ""),
                    author_name=info.get("author_name", ""),
                    author_email=info.get("author_email"),
                    committed_at=_parse_datetime(info.get("committed_at")),
                    parent_shas=info.get("parent_shas", []),
                    is_merge=info.get("is_merge", False),
                    stats_additions=info.get("stats_additions", 0),
                    stats_deletions=info.get("stats_deletions", 0),
                    files_changed=info.get("files_changed", []),
                    changed_files_detail=[],
                )
                session.add(commit)
                existing[info["sha"]] = commit
                stored += 1
            else:
                incoming_message = info.get("message")
                if incoming_message is not None and commit.message != incoming_message:
                    commit.message = incoming_message
                if not (commit.author_name or "").strip() and info.get("author_name"):
                    commit.author_name = info["author_name"]
                if not commit.files_changed and info.get("files_changed"):
                    commit.files_changed = info["files_changed"]
                if not commit.stats_additions and info.get("stats_additions"):
                    commit.stats_additions = info["stats_additions"]
                if not commit.stats_deletions and info.get("stats_deletions"):
                    commit.stats_deletions = info["stats_deletions"]

        await session.flush()

        relevant_ids = {existing[sha].id for sha in history_shas if sha in existing}
        linked_query = select(branch_commits.c.commit_id).where(
            branch_commits.c.branch_id == branch.id
        )
        if fast_forward:
            linked_query = linked_query.where(branch_commits.c.commit_id.in_(relevant_ids))
        linked = {
            row[0]
            for row in (await session.execute(linked_query)).all()
        }
        if reconcile_branch:
            # Phase 3 optimization: Bulk insert branch_commits instead of per-commit queries.
            # Collect all new links, then insert in batches (1 query instead of N).
            to_insert = []
            for info in history:
                commit = existing.get(info["sha"])
                if commit and commit.id not in linked:
                    to_insert.append({
                        "branch_id": branch.id,
                        "commit_id": commit.id,
                        "first_seen_at": _now(),
                    })
                    linked.add(commit.id)
            
            if to_insert:
                await session.execute(branch_commits.insert(), to_insert)

        if reconcile_branch and not fast_forward:
            # Phase 3 optimization: Bulk insert reachable_shas as well.
            to_insert = []
            for sha in reachable_shas:
                commit = existing.get(sha)
                if commit and commit.id not in linked:
                    to_insert.append({
                        "branch_id": branch.id,
                        "commit_id": commit.id,
                        "first_seen_at": _now(),
                    })
                    linked.add(commit.id)
            
            if to_insert:
                await session.execute(branch_commits.insert(), to_insert)

        if limit is None and reconcile_branch and not fast_forward:
            current_ids = {
                existing[sha].id for sha in reachable_shas if sha in existing
            }
            stale_ids = linked - current_ids
            if stale_ids:
                await session.execute(
                    delete(branch_commits).where(
                        branch_commits.c.branch_id == branch.id,
                        branch_commits.c.commit_id.in_(stale_ids),
                    )
                )
        if limit is None and reconcile_branch:
            branch.commit_count = len(reachable_shas)
        elif not reconcile_branch:
            logger.info(
                "branch_history_not_current",
                repo_id=repo_id,
                branch=branch_name,
                observed=observed_head_sha[:12] if observed_head_sha else None,
                history=history_head_sha[:12] if history_head_sha else None,
            )

        merge_updates: list[tuple[dict[str, Any], int]] = []
        if reconcile_branch:
            for info in history:
                if not info.get("is_merge"):
                    continue
                message = info.get("message", "")
                match = re.search(r"Merge pull request #(\d+)", message)
                if not match:
                    match = re.search(r"\(#(\d+)\)\s*$", message.split("\n")[0])
                if match:
                    merge_updates.append((info, int(match.group(1))))

        pull_requests = {}
        if merge_updates:
            pr_numbers = {number for _info, number in merge_updates}
            pull_requests = {
                pr.pr_number: pr
                for pr in (
                    await session.execute(
                        select(PullRequest).where(
                            PullRequest.repository_id == repo_id,
                            PullRequest.pr_number.in_(pr_numbers),
                        )
                    )
                ).scalars()
            }
        for info, pr_number in merge_updates:
            pull_request = pull_requests.get(pr_number)
            if pull_request:
                pull_request.merge_commit_sha = info["sha"]
                pull_request.state = "merged"
                pull_request.merged_at = _parse_datetime(info.get("committed_at"))

        await session.commit()

    if stored:
        logger.info(
            "branch_history_recorded",
            repo_id=repo_id,
            branch=branch_name,
            new_commits=stored,
        )
    return stored


async def persist_commit_changes(mirror: GitMirror, repo_id: str, commit_sha: str) -> int:
    """Store exact first-parent file changes, patches, and hunk ranges."""
    changes = await mirror.get_commit_changes(commit_sha)
    async with get_session() as session:
        commit = (
            await session.execute(
                select(Commit).where(Commit.repository_id == repo_id, Commit.sha == commit_sha)
            )
        ).scalar_one_or_none()
        if not commit:
            raise ValueError(f"Commit {commit_sha} is not indexed")

        await session.execute(
            delete(CommitFileChange).where(
                CommitFileChange.repository_id == repo_id,
                CommitFileChange.commit_sha == commit_sha,
            )
        )
        details: list[dict] = []
        for changed in changes["changed_files"]:
            values = asdict(changed)
            patch = values.pop("patch", None)
            session.add(CommitFileChange(
                repository_id=repo_id,
                commit_sha=commit_sha,
                patch=patch,
                **values,
            ))
            details.append(values)

        commit.parent_shas = changes["parent_shas"]
        commit.is_merge = changes["is_merge"]
        commit.files_changed = [changed.path for changed in changes["changed_files"]]
        commit.changed_files_detail = details
        commit.stats_additions = sum(changed.additions for changed in changes["changed_files"])
        commit.stats_deletions = sum(changed.deletions for changed in changes["changed_files"])
        await session.commit()
    return len(details)


async def _mark_analysis_success(
    repo_id: str,
    commit_sha: str,
    branch_name: str | None,
    index_version: IndexVersion,
) -> None:
    async with get_session() as session:
        commit = (
            await session.execute(
                select(Commit).where(Commit.repository_id == repo_id, Commit.sha == commit_sha)
            )
        ).scalar_one_or_none()
        if commit:
            commit.analysis_status = index_version.status
            commit.analysis_version = 2
            commit.analysis_error = None
            commit.last_analyzed_at = _now()
        if branch_name:
            # A slow job may finish after a newer head has been discovered. Its
            # canonical snapshot is still useful, but it must not move the
            # branch's current analyzed SHA backwards or clear a newer error.
            current = await session.execute(
                update(Branch)
                .where(
                    Branch.repository_id == repo_id,
                    Branch.name == branch_name,
                    Branch.head_commit_sha == commit_sha,
                )
                .values(
                    analyzed_commit_sha=commit_sha,
                    last_successful_analysis_at=_now(),
                    sync_status=BranchSyncStatus.SYNCED,
                    analysis_error=None,
                )
            )
            if current.rowcount != 1:
                logger.info(
                    "branch_analysis_not_current",
                    repo_id=repo_id,
                    branch=branch_name,
                    commit=commit_sha[:12],
                )
        await session.commit()


def _entity_key(path: str, symbol: Symbol) -> str:
    return f"{path}:{symbol.symbol_type.value}:{symbol.qualified_name or symbol.name}"


async def _measure_source_size(
    mirror: GitMirror,
    repo_id: str,
    commit_sha: str,
) -> SourceSnapshotSize | None:
    try:
        return await mirror.measure_source_snapshot(commit_sha)
    except Exception as exc:
        logger.warning(
            "snapshot_size_measurement_failed",
            repo_id=repo_id,
            commit=commit_sha[:12],
            error=str(exc),
        )
        return None


async def analyze_snapshot(
    mirror: GitMirror,
    repo_id: str,
    commit_sha: str,
    *,
    branch_name: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Analyze one canonical commit snapshot, reusing unchanged structured rows."""
    if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit_sha):
        raise ValueError("Invalid commit SHA")

    lease, existing = await _acquire_snapshot_lease(
        repo_id,
        commit_sha,
        branch_name,
        force=force,
    )
    if lease is None:
        if existing.source_size_bytes is None:
            measured = await _measure_source_size(mirror, repo_id, commit_sha)
            if measured is not None:
                measured_at = _now()
                async with get_session() as session:
                    await session.execute(
                        update(IndexVersion)
                        .where(
                            IndexVersion.id == existing.id,
                            IndexVersion.source_size_bytes.is_(None),
                        )
                        .values(
                            source_size_bytes=measured.byte_count,
                            source_file_count=measured.file_count,
                            source_size_measured_at=measured_at,
                        )
                    )
                    await session.commit()
                existing.source_size_bytes = measured.byte_count
                existing.source_file_count = measured.file_count
                existing.source_size_measured_at = measured_at
        await _mark_analysis_success(repo_id, commit_sha, branch_name, existing)
        return _snapshot_result(existing, reused=True)

    heartbeat = asyncio.create_task(
        _heartbeat_snapshot_lease(lease, max(1.0, get_settings().job_timeout_seconds / 3))
    )
    try:
        parent_iv = await _find_parent_snapshot(
            mirror,
            repo_id,
            commit_sha,
            branch_name,
            lease.index_version_id,
        )
        structure = await mirror.analyze_structure(commit_sha)
        git_tree_sha: str | None = None
        blob_shas: dict[str, str] = {}
        try:
            if hasattr(mirror, "get_tree_sha"):
                git_tree_sha = await mirror.get_tree_sha(commit_sha)
            if hasattr(mirror, "get_tree_blob_shas"):
                blob_shas = await mirror.get_tree_blob_shas(commit_sha) or {}
        except Exception as exc:
            logger.debug("tree_sha_lookup_skipped", commit=commit_sha[:12], error=str(exc))

        reuse_hashes: dict[str, str] = {}
        reuse_blobs: dict[str, str | None] = {}
        reuse_supported: dict[str, tuple[bool, str | None]] = {}
        if parent_iv:
            async with get_session() as session:
                for entry in (
                    await session.execute(
                        select(FileEntry).where(FileEntry.index_version_id == parent_iv.id)
                    )
                ).scalars():
                    reuse_hashes[entry.path] = entry.content_hash
                    reuse_blobs[entry.path] = entry.blob_sha
                    reuse_supported[entry.path] = (entry.is_supported, entry.language)

        current_paths = set(structure.file_paths)
        current_hashes = {
            path: content_hash
            for path, content_hash in reuse_hashes.items()
            if path in current_paths
        }

        def _needs_parser_upgrade(path: str) -> bool:
            if path not in reuse_supported:
                return False
            was_supported, prev_lang = reuse_supported[path]
            lang = prev_lang or detect_language(path)
            return bool(
                not was_supported
                and lang in CODE_LANGUAGES
                and is_parser_available(lang, path)
            )

        if parent_iv and blob_shas and any(reuse_blobs.values()):
            changed_paths = {
                path
                for path in structure.file_paths
                if (
                    path not in reuse_hashes
                    or not reuse_blobs.get(path)
                    or blob_shas.get(path) != reuse_blobs.get(path)
                    or _needs_parser_upgrade(path)
                )
            }
        elif parent_iv:
            changed_paths = set(await mirror.get_changed_paths(parent_iv.commit_sha, commit_sha))
            for path in structure.file_paths:
                if path not in reuse_hashes or _needs_parser_upgrade(path):
                    changed_paths.add(path)
        else:
            changed_paths = current_paths

        changed_current_paths = [
            path for path in structure.file_paths if path in changed_paths
        ]
        if changed_current_paths:
            current_hashes.update(await mirror.get_file_hashes(
                commit_sha,
                file_paths=changed_current_paths,
            ))

        unchanged_paths = {
            path
            for path in structure.file_paths
            if (
                path in reuse_hashes
                and path not in changed_paths
                and current_hashes.get(path) == reuse_hashes[path]
                and not _needs_parser_upgrade(path)
            )
        }

        indexer = CodeIndexer()
        result = await indexer.index_repository(
            mirror,
            commit_sha,
            file_paths=changed_current_paths,
        )
        source_size = await _measure_source_size(mirror, repo_id, commit_sha)
        parsed_files = {indexed.path: indexed for indexed in result.files}

        async with lease.guard, get_session() as session:
            index_version = (
                await session.execute(
                    select(IndexVersion).where(IndexVersion.id == lease.index_version_id)
                )
            ).scalar_one_or_none()
            token = _next_timestamp(lease.token)
            renewed = await session.execute(
                update(IndexVersion)
                .where(
                    IndexVersion.id == lease.index_version_id,
                    IndexVersion.status == IndexStatus.IN_PROGRESS,
                    IndexVersion.started_at == lease.token,
                )
                .values(started_at=token)
            )
            if renewed.rowcount != 1:
                lease.lost = True
                raise SnapshotAnalysisError(
                    f"Lost lease for snapshot {commit_sha[:12]} before writing results"
                )
            lease.token = token

            await session.execute(
                delete(Relationship).where(Relationship.index_version_id == index_version.id)
            )
            await session.execute(delete(Symbol).where(Symbol.index_version_id == index_version.id))
            await session.execute(delete(FileEntry).where(FileEntry.index_version_id == index_version.id))

            previous_files: dict[str, FileEntry] = {}
            previous_symbols: dict[str, Symbol] = {}
            previous_relationships: list[Relationship] = []
            if parent_iv:
                previous_files = {
                    entry.path: entry
                    for entry in (
                        await session.execute(
                            select(FileEntry).where(FileEntry.index_version_id == parent_iv.id)
                        )
                    ).scalars()
                }
                previous_symbols = {
                    symbol.id: symbol
                    for symbol in (
                        await session.execute(
                            select(Symbol).where(Symbol.index_version_id == parent_iv.id)
                        )
                    ).scalars()
                }
                previous_relationships = list((
                    await session.execute(
                        select(Relationship).where(Relationship.index_version_id == parent_iv.id)
                    )
                ).scalars())

            file_ids: dict[str, str] = {}
            old_to_new_symbol: dict[str, str] = {}
            symbols_by_name: dict[str, list[Symbol]] = {}
            symbols_by_file_name: dict[tuple[str, str], list[Symbol]] = {}
            symbol_paths: dict[str, str] = {}
            previous_symbols_by_file: dict[str, list[Symbol]] = defaultdict(list)
            for symbol in previous_symbols.values():
                previous_symbols_by_file[symbol.file_entry_id].append(symbol)
            previous_file_by_id = {entry.id: entry for entry in previous_files.values()}
            unsupported_paths: list[str] = []
            entries_to_add: list[FileEntry] = []
            symbols_to_add: list[Symbol] = []
            relationships_to_add: list[Relationship] = []

            for path in structure.file_paths:
                content_hash = current_hashes.get(path, "")
                previous = previous_files.get(path)
                indexed = parsed_files.get(path)
                unchanged = path in unchanged_paths and previous is not None
                entry_id = _uuid()
                entry = FileEntry(
                    id=entry_id,
                    index_version_id=index_version.id,
                    path=path,
                    content_hash=content_hash,
                    blob_sha=blob_shas.get(path) or (previous.blob_sha if unchanged and previous else None),
                    language=(
                        previous.language if unchanged
                        else indexed.language if indexed
                        else detect_language(path)
                    ),
                    line_count=(
                        previous.line_count if unchanged
                        else indexed.line_count if indexed
                        else 0
                    ),
                    is_supported=(
                        previous.is_supported if unchanged
                        else indexed.is_supported if indexed
                        else False
                    ),
                    is_test=(
                        previous.is_test if unchanged
                        else indexed.is_test if indexed
                        else any(part in path.lower() for part in ("test_", "_test.", ".test.", ".spec.", "tests/"))
                    ),
                )
                entries_to_add.append(entry)
                file_ids[path] = entry_id
                if not entry.is_supported:
                    unsupported_paths.append(path)

                if unchanged:
                    for old_symbol in previous_symbols_by_file.get(previous.id, []):
                        sym_id = _uuid()
                        symbol = Symbol(
                            id=sym_id,
                            file_entry_id=entry_id,
                            index_version_id=index_version.id,
                            name=old_symbol.name,
                            qualified_name=old_symbol.qualified_name,
                            parent_symbol=old_symbol.parent_symbol,
                            entity_key=old_symbol.entity_key or _entity_key(path, old_symbol),
                            previous_symbol_id=old_symbol.id,
                            symbol_type=old_symbol.symbol_type,
                            start_line=old_symbol.start_line,
                            end_line=old_symbol.end_line,
                            signature=old_symbol.signature,
                            content_hash=old_symbol.content_hash,
                            docstring=old_symbol.docstring,
                        )
                        symbols_to_add.append(symbol)
                        old_to_new_symbol[old_symbol.id] = sym_id
                        symbols_by_name.setdefault(symbol.name, []).append(symbol)
                        symbols_by_file_name.setdefault((path, symbol.name), []).append(symbol)
                        symbol_paths[sym_id] = path
                elif indexed:
                    for parsed in indexed.symbols:
                        sym_id = _uuid()
                        symbol = Symbol(
                            id=sym_id,
                            file_entry_id=entry_id,
                            index_version_id=index_version.id,
                            name=parsed.name,
                            qualified_name=parsed.qualified_name,
                            parent_symbol=parsed.parent_symbol,
                            symbol_type=parsed.symbol_type,
                            start_line=parsed.start_line,
                            end_line=parsed.end_line,
                            signature=parsed.signature,
                            content_hash=parsed.content_hash,
                            docstring=parsed.docstring,
                        )
                        symbol.entity_key = _entity_key(path, symbol)
                        symbols_to_add.append(symbol)
                        symbols_by_name.setdefault(symbol.name, []).append(symbol)
                        symbols_by_file_name.setdefault((path, symbol.name), []).append(symbol)
                        symbol_paths[sym_id] = path

            def resolve_target(
                name: str | None,
                source_path: str,
                target_path: str | None = None,
            ) -> tuple[str | None, str | None, RelationCertainty]:
                if not name:
                    return None, target_path, RelationCertainty.UNKNOWN
                local_name = name.rsplit(".", 1)[-1]
                local = symbols_by_file_name.get((target_path or source_path, local_name), [])
                if len(local) == 1:
                    return local[0].id, target_path or source_path, RelationCertainty.STATICALLY_VERIFIED
                candidates = symbols_by_name.get(local_name, [])
                if len(candidates) == 1:
                    symbol = candidates[0]
                    return symbol.id, symbol_paths.get(symbol.id), RelationCertainty.INFERRED
                return None, target_path, RelationCertainty.INFERRED

            relationship_keys: set[tuple] = set()

            def add_relationship(
                *,
                source_id: str | None,
                source_name: str | None,
                source_path: str | None,
                target_id: str | None,
                target_name: str | None,
                target_path: str | None,
                relation_type: Any,
                certainty: RelationCertainty,
                line_number: int | None,
                evidence: str | None,
            ) -> None:
                key = (
                    source_id, source_name, source_path, target_id, target_name,
                    target_path, relation_type.value, line_number,
                )
                if key in relationship_keys:
                    return
                relationship_keys.add(key)
                relationships_to_add.append(Relationship(
                    id=_uuid(),
                    index_version_id=index_version.id,
                    source_symbol_id=source_id,
                    source_symbol_name=source_name,
                    source_file_path=source_path,
                    target_symbol_id=target_id,
                    target_symbol_name=target_name,
                    target_file_path=target_path,
                    relation_type=relation_type,
                    certainty=certainty,
                    line_number=line_number,
                    evidence=evidence,
                ))

            for relation in previous_relationships:
                source_symbol = previous_symbols.get(relation.source_symbol_id or "")
                source_path = relation.source_file_path or (
                    previous_file_by_id[source_symbol.file_entry_id].path if source_symbol else None
                )
                if source_path not in unchanged_paths:
                    continue
                target_name = relation.target_symbol_name
                if not target_name and relation.target_symbol_id in previous_symbols:
                    target_name = previous_symbols[relation.target_symbol_id].name
                target_id, target_path, resolved_certainty = resolve_target(
                    target_name,
                    source_path,
                    None if relation.target_symbol_id else relation.target_file_path,
                )
                add_relationship(
                    source_id=old_to_new_symbol.get(relation.source_symbol_id or ""),
                    source_name=relation.source_symbol_name or (source_symbol.name if source_symbol else None),
                    source_path=source_path,
                    target_id=target_id,
                    target_name=target_name,
                    target_path=target_path,
                    relation_type=relation.relation_type,
                    certainty=resolved_certainty,
                    line_number=relation.line_number,
                    evidence=relation.evidence,
                )

            for path, indexed in parsed_files.items():
                local_symbols = symbols_by_file_name
                for relation in indexed.relationships:
                    source_candidates = local_symbols.get((path, relation.source_symbol or ""), [])
                    source_id = source_candidates[0].id if len(source_candidates) == 1 else None
                    target_id, target_path, certainty = resolve_target(
                        relation.target_symbol,
                        path,
                        relation.target_file_path,
                    )
                    add_relationship(
                        source_id=source_id,
                        source_name=relation.source_symbol,
                        source_path=path,
                        target_id=target_id,
                        target_name=relation.target_symbol,
                        target_path=target_path,
                        relation_type=relation.relation_type,
                        certainty=certainty,
                        line_number=relation.line_number,
                        evidence=relation.evidence,
                    )

            session.add_all(entries_to_add)
            session.add_all(symbols_to_add)
            session.add_all(relationships_to_add)

            max_ver = (
                await session.execute(
                    select(func.coalesce(func.max(IndexVersion.snapshot_version), 0)).where(
                        IndexVersion.repository_id == repo_id
                    )
                )
            ).scalar() or 0
            next_snapshot_version = int(max_ver) + 1
            total_symbols_count = sum(len(items) for items in symbols_by_name.values())
            manifest = {
                "files_total": len(structure.file_paths),
                "files_reused": len(unchanged_paths),
                "files_parsed": len(parsed_files),
                "code_files_processed": result.code_files_processed,
                "unsupported_files": len(unsupported_paths),
                "unsupported_languages": result.unsupported_languages,
                "symbols_indexed": total_symbols_count,
                "relationships_indexed": len(relationship_keys),
                "empty_repository": not structure.file_paths,
                "analyzer_version": ANALYZER_VERSION,
                "git_tree_sha": git_tree_sha,
                "snapshot_version": next_snapshot_version,
            }
            status = (
                IndexStatus.PARTIAL
                if (result.errors or result.unsupported_languages)
                else IndexStatus.COMPLETED
            )
            completed_at = _now()
            finished = await session.execute(
                update(IndexVersion)
                .where(
                    IndexVersion.id == lease.index_version_id,
                    IndexVersion.status == IndexStatus.IN_PROGRESS,
                    IndexVersion.started_at == lease.token,
                )
                .values(
                    branch_name=branch_name or index_version.branch_name,
                    parent_index_version_id=parent_iv.id if parent_iv else None,
                    base_sha=parent_iv.commit_sha if parent_iv else None,
                    analyzer_version=ANALYZER_VERSION,
                    languages=structure.languages,
                    files_indexed=len(file_ids),
                    symbols_indexed=total_symbols_count,
                    relationships_indexed=len(relationship_keys),
                    files_unsupported=unsupported_paths,
                    errors=result.errors,
                    warnings=result.warnings,
                    reused_files=len(unchanged_paths),
                    context_manifest=manifest,
                    source_size_bytes=source_size.byte_count if source_size else None,
                    source_file_count=source_size.file_count if source_size else None,
                    source_size_measured_at=_now() if source_size else None,
                    git_tree_sha=git_tree_sha,
                    snapshot_version=next_snapshot_version,
                    is_active=True,
                    is_archived=False,
                    status=status,
                    completed_at=completed_at,
                )
            )
            if finished.rowcount != 1:
                lease.lost = True
                raise SnapshotAnalysisError(
                    f"Lost lease for snapshot {commit_sha[:12]} before committing results"
                )
            # Deactivate older active snapshots for this branch only after this snapshot commits.
            resolved_branch_name = branch_name or index_version.branch_name
            if resolved_branch_name:
                await session.execute(
                    update(IndexVersion)
                    .where(
                        IndexVersion.repository_id == repo_id,
                        IndexVersion.branch_name == resolved_branch_name,
                        IndexVersion.id != lease.index_version_id,
                        IndexVersion.is_active == True,
                    )
                    .values(is_active=False)
                )
            repo_row = (
                await session.execute(select(Repository).where(Repository.id == repo_id))
            ).scalar_one_or_none()
            if repo_row and (
                not repo_row.active_index_version_id
                or resolved_branch_name in (repo_row.selected_branch, repo_row.default_branch)
            ):
                repo_row.active_index_version_id = lease.index_version_id

            await _prune_superseded_snapshots(
                session,
                repo_id,
                keep_ids={lease.index_version_id},
                retention_limit=get_settings().snapshot_retention_count,
            )
            await session.commit()
            await session.refresh(index_version)

        await _mark_analysis_success(repo_id, commit_sha, branch_name, index_version)
    except Exception as exc:
        await _stop_heartbeat(heartbeat)
        winner: IndexVersion | None = None
        marked_failure = False
        async with lease.guard:
            if not lease.lost:
                async with get_session() as session:
                    failed = await session.execute(
                        update(IndexVersion)
                        .where(
                            IndexVersion.id == lease.index_version_id,
                            IndexVersion.status == IndexStatus.IN_PROGRESS,
                            IndexVersion.started_at == lease.token,
                        )
                        .values(
                            status=IndexStatus.FAILED,
                            errors=[str(exc)],
                            completed_at=_now(),
                        )
                    )
                    await session.commit()
                    marked_failure = failed.rowcount == 1
                    if not marked_failure:
                        lease.lost = True
            async with get_session() as session:
                winner = await _load_snapshot(session, repo_id, commit_sha)

        if winner and winner.status in (IndexStatus.COMPLETED, IndexStatus.PARTIAL) and (
            winner.analyzer_version == ANALYZER_VERSION
        ):
            logger.warning(
                "snapshot_writer_replaced",
                repo_id=repo_id,
                commit=commit_sha[:12],
                winner=winner.id,
            )
            await _mark_analysis_success(repo_id, commit_sha, branch_name, winner)
            return _snapshot_result(winner, reused=True)

        if branch_name and (marked_failure or winner is None or winner.status == IndexStatus.FAILED):
            async with get_session() as session:
                failed_branch = await session.execute(
                    update(Branch)
                    .where(
                        Branch.repository_id == repo_id,
                        Branch.name == branch_name,
                        Branch.head_commit_sha == commit_sha,
                    )
                    .values(
                        sync_status=BranchSyncStatus.FAILED,
                        analysis_error=(
                            _snapshot_failure_message(winner) if winner else str(exc)
                        ),
                    )
                )
                await session.commit()
                if failed_branch.rowcount != 1:
                    logger.info(
                        "branch_failure_not_current",
                        repo_id=repo_id,
                        branch=branch_name,
                        commit=commit_sha[:12],
                    )
        raise
    finally:
        await _stop_heartbeat(heartbeat)

    logger.info(
        "snapshot_analyzed",
        repo_id=repo_id,
        branch=branch_name,
        commit=commit_sha[:12],
        files=index_version.files_indexed,
        symbols=index_version.symbols_indexed,
        relationships=index_version.relationships_indexed,
        reused=index_version.reused_files,
    )
    return _snapshot_result(index_version, reused=False)
