"""PR snapshot comparison engine (PHASE 9)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prism.core.git_mirror import GitMirror
from prism.logging_config import get_logger
from prism.models import RepositorySnapshot

logger = get_logger("prism.pr_comparison")


@dataclass
class PRChangeInfo:
    """PR change analysis result."""

    files_added: int = 0
    files_modified: int = 0
    files_deleted: int = 0
    total_additions: int = 0
    total_deletions: int = 0
    impact_level: str = "low"  # low, medium, high


class PRComparator:
    """Compares PR changes using snapshots."""

    async def analyze_pr(
        self,
        mirror: GitMirror,
        base_snapshot: RepositorySnapshot,
        head_snapshot: RepositorySnapshot,
    ) -> PRChangeInfo:
        """Analyze PR impact by comparing snapshots."""
        
        # Compare trees
        if base_snapshot.tree_sha == head_snapshot.tree_sha:
            logger.info("pr_no_code_changes")
            return PRChangeInfo(impact_level="minimal")

        # Get diff
        diff = await mirror.get_diff(base_snapshot.commit_sha, head_snapshot.commit_sha)
        
        info = PRChangeInfo()
        for cf in diff.changed_files:
            if cf.status == "added":
                info.files_added += 1
            elif cf.status == "deleted":
                info.files_deleted += 1
            else:
                info.files_modified += 1
            info.total_additions += cf.additions
            info.total_deletions += cf.deletions

        # Determine impact
        if info.files_modified + info.files_added > 50:
            info.impact_level = "high"
        elif info.files_modified + info.files_added > 20:
            info.impact_level = "medium"
        else:
            info.impact_level = "low"

        logger.info(
            "pr_analysis_complete",
            impact=info.impact_level,
            files_added=info.files_added,
            files_modified=info.files_modified,
        )
        return info
