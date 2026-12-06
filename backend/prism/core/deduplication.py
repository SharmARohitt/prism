"""Storage deduplication and consolidation (PHASE 10)."""

from __future__ import annotations

from sqlalchemy import and_, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.logging_config import get_logger
from prism.models import RepositorySnapshot

logger = get_logger("prism.dedup")


class DeduplicationEngine:
    """Deduplicates snapshots to reduce storage."""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_duplicate_snapshots(self, repo_id: str) -> dict[str, list[str]]:
        """Find snapshots with identical tree SHAs."""
        
        # Group by tree_sha
        snapshots = (
            await self.session.execute(
                select(RepositorySnapshot).where(
                    and_(
                        RepositorySnapshot.repository_id == repo_id,
                        RepositorySnapshot.is_published,
                    )
                )
            )
        ).scalars().all()

        duplicates_by_tree: dict[str, list[str]] = {}
        for snap in snapshots:
            if snap.tree_sha not in duplicates_by_tree:
                duplicates_by_tree[snap.tree_sha] = []
            duplicates_by_tree[snap.tree_sha].append(snap.id)

        # Return only groups with duplicates
        return {k: v for k, v in duplicates_by_tree.items() if len(v) > 1}

    async def consolidate_duplicates(self, repo_id: str) -> int:
        """Remove duplicate snapshots, keeping only the latest."""
        
        duplicates = await self.find_duplicate_snapshots(repo_id)
        deleted_count = 0

        for tree_sha, snapshot_ids in duplicates.items():
            if len(snapshot_ids) <= 1:
                continue

            # Keep the most recent, delete others
            snapshots = (
                await self.session.execute(
                    select(RepositorySnapshot).where(
                        RepositorySnapshot.id.in_(snapshot_ids)
                    )
                )
            ).scalars().all()

            snapshots.sort(key=lambda s: s.published_at, reverse=True)
            
            # Delete all but the first (most recent)
            for snap in snapshots[1:]:
                await self.session.delete(snap)
                deleted_count += 1

        await self.session.commit()
        logger.info("duplicates_consolidated", repo_id=repo_id, deleted=deleted_count)
        return deleted_count

    async def calculate_storage_savings(self, repo_id: str) -> dict[str, int]:
        """Calculate potential storage savings from deduplication."""
        
        duplicates = await self.find_duplicate_snapshots(repo_id)
        
        potential_savings = 0
        duplicate_count = 0
        
        for tree_sha, snapshot_ids in duplicates.items():
            if len(snapshot_ids) > 1:
                duplicate_count += len(snapshot_ids) - 1
                # Rough estimate: each snapshot ~1MB
                potential_savings += (len(snapshot_ids) - 1) * 1024

        return {
            "duplicate_snapshots": duplicate_count,
            "potential_savings_mb": potential_savings,
            "trees_with_duplicates": len(duplicates),
        }
