"""RepositorySnapshot builder and lifecycle management.

Snapshots capture the state of a repository tree at one commit, enabling:
- Fast incremental analysis (compare snapshots, not full re-index)
- Minimal storage (store diffs, not full trees)
- Deterministic results (snapshots are immutable after publication)
- Recovery (unpublished snapshots can be retried or discarded)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.git_mirror import GitMirror
from prism.logging_config import get_logger
from prism.models import IndexVersion, Repository, RepositorySnapshot

logger = get_logger("prism.snapshots")


class SnapshotBuilder:
    """Builder for creating and publishing repository snapshots."""

    def __init__(self, session: AsyncSession, repo_id: str):
        self.session = session
        self.repo_id = repo_id

    async def create_snapshot(
        self,
        mirror: GitMirror,
        commit_sha: str,
        index_version_id: str | None = None,
    ) -> RepositorySnapshot:
        """Create a new unpublished snapshot at a commit.
        
        Args:
            mirror: GitMirror instance for accessing repository data
            commit_sha: Git commit SHA to snapshot
            index_version_id: Optional IndexVersion ID if snapshot was indexed
            
        Returns:
            RepositorySnapshot record (not yet published)
        """
        # Get tree information from the repository
        tree_sha = await mirror.get_tree_sha(commit_sha)
        source_size = await mirror.measure_source_snapshot(commit_sha)
        structure = await mirror.analyze_structure(commit_sha)

        # Check if snapshot already exists
        existing = (
            await self.session.execute(
                select(RepositorySnapshot).where(
                    and_(
                        RepositorySnapshot.repository_id == self.repo_id,
                        RepositorySnapshot.commit_sha == commit_sha,
                    )
                )
            )
        ).scalar_one_or_none()

        if existing:
            if not existing.is_published:
                # Update unpublished snapshot with new index results
                existing.index_version_id = index_version_id
                existing.indexed_at = datetime.now(timezone.utc)
                await self.session.commit()
                logger.info(
                    "snapshot_updated",
                    repo_id=self.repo_id,
                    commit=commit_sha[:12],
                    index_version_id=index_version_id,
                )
                return existing
            # Published snapshot cannot be modified; return as-is
            logger.info(
                "snapshot_already_published",
                repo_id=self.repo_id,
                commit=commit_sha[:12],
            )
            return existing

        # Create new snapshot
        snapshot = RepositorySnapshot(
            repository_id=self.repo_id,
            commit_sha=commit_sha,
            tree_sha=tree_sha,
            file_count=source_size.file_count,
            byte_count=source_size.byte_count,
            language_counts=structure.languages,
            index_version_id=index_version_id,
            indexed_at=datetime.now(timezone.utc) if index_version_id else None,
        )
        self.session.add(snapshot)
        await self.session.commit()

        logger.info(
            "snapshot_created",
            repo_id=self.repo_id,
            commit=commit_sha[:12],
            files=source_size.file_count,
            bytes=source_size.byte_count,
            languages=structure.languages,
        )
        return snapshot

    async def publish_snapshot(self, snapshot_id: str) -> RepositorySnapshot | None:
        """Publish a snapshot, making it immutable and available for incremental analysis.
        
        Args:
            snapshot_id: ID of the snapshot to publish
            
        Returns:
            Published snapshot or None if not found
        """
        snapshot = (
            await self.session.execute(
                select(RepositorySnapshot).where(RepositorySnapshot.id == snapshot_id)
            )
        ).scalar_one_or_none()

        if not snapshot:
            logger.warning("snapshot_not_found", snapshot_id=snapshot_id)
            return None

        if snapshot.is_published:
            logger.info("snapshot_already_published", snapshot_id=snapshot_id)
            return snapshot

        # Set publication timestamp and retention policy
        now = datetime.now(timezone.utc)
        snapshot.is_published = True
        snapshot.published_at = now
        snapshot.retain_until = now + timedelta(days=90)  # Default 90-day retention

        await self.session.commit()
        logger.info(
            "snapshot_published",
            snapshot_id=snapshot_id,
            repo_id=snapshot.repository_id,
            commit=snapshot.commit_sha[:12],
        )
        return snapshot

    async def cleanup_expired_snapshots(self, repo_id: str) -> int:
        """Delete snapshots that have exceeded their retention period.
        
        Args:
            repo_id: Repository ID
            
        Returns:
            Number of snapshots deleted
        """
        now = datetime.now(timezone.utc)
        result = await self.session.execute(
            delete(RepositorySnapshot).where(
                and_(
                    RepositorySnapshot.repository_id == repo_id,
                    RepositorySnapshot.retain_until < now,
                )
            )
        )
        await self.session.commit()

        deleted_count = result.rowcount or 0
        if deleted_count > 0:
            logger.info(
                "snapshots_cleanup",
                repo_id=repo_id,
                deleted=deleted_count,
            )
        return deleted_count

    async def get_latest_published_snapshot(self) -> RepositorySnapshot | None:
        """Get the most recent published snapshot for the repository.
        
        Returns:
            Latest published snapshot or None
        """
        snapshot = (
            await self.session.execute(
                select(RepositorySnapshot)
                .where(
                    and_(
                        RepositorySnapshot.repository_id == self.repo_id,
                        RepositorySnapshot.is_published,
                    )
                )
                .order_by(RepositorySnapshot.published_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return snapshot

    async def set_retention_policy(
        self,
        snapshot_id: str,
        retain_days: int,
    ) -> bool:
        """Update the retention policy for a snapshot.
        
        Args:
            snapshot_id: Snapshot ID
            retain_days: Number of days to retain (0 = delete immediately)
            
        Returns:
            True if updated, False if not found
        """
        snapshot = (
            await self.session.execute(
                select(RepositorySnapshot).where(RepositorySnapshot.id == snapshot_id)
            )
        ).scalar_one_or_none()

        if not snapshot:
            return False

        if retain_days == 0:
            snapshot.retain_until = datetime.now(timezone.utc)
        else:
            snapshot.retain_until = datetime.now(timezone.utc) + timedelta(days=retain_days)

        await self.session.commit()
        logger.info(
            "snapshot_retention_updated",
            snapshot_id=snapshot_id,
            retain_days=retain_days,
        )
        return True
