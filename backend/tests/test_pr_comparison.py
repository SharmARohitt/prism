"""Tests for PR snapshot comparison (PHASE 9)."""

import pytest
from unittest.mock import AsyncMock, MagicMock

from prism.core.pr_comparison import PRChangeInfo, PRComparator
from prism.models import RepositorySnapshot


@pytest.fixture
def base_snapshot():
    """Create a base snapshot."""
    snap = MagicMock(spec=RepositorySnapshot)
    snap.id = "snap1"
    snap.commit_sha = "abc123"
    snap.tree_sha = "tree1"
    return snap


@pytest.fixture
def head_snapshot():
    """Create a head snapshot."""
    snap = MagicMock(spec=RepositorySnapshot)
    snap.id = "snap2"
    snap.commit_sha = "def456"
    snap.tree_sha = "tree2"
    return snap


@pytest.fixture
def comparator():
    """Create a comparator."""
    return PRComparator()


@pytest.mark.asyncio
async def test_no_code_changes(comparator, base_snapshot, head_snapshot):
    """Test PR with no code changes."""
    base_snapshot.tree_sha = "same_tree"
    head_snapshot.tree_sha = "same_tree"
    
    mirror = AsyncMock()
    info = await comparator.analyze_pr(mirror, base_snapshot, head_snapshot)
    
    assert info.impact_level == "minimal"
    assert info.files_added == 0
    assert info.files_modified == 0


@pytest.mark.asyncio
async def test_low_impact_pr(comparator, base_snapshot, head_snapshot):
    """Test PR with low impact (few files changed)."""
    mirror = AsyncMock()
    
    # Mock diff with 5 file changes
    changed_file1 = MagicMock()
    changed_file1.status = "added"
    changed_file1.additions = 10
    changed_file1.deletions = 0
    
    changed_file2 = MagicMock()
    changed_file2.status = "modified"
    changed_file2.additions = 5
    changed_file2.deletions = 2
    
    diff = MagicMock()
    diff.changed_files = [changed_file1, changed_file2]
    
    mirror.get_diff = AsyncMock(return_value=diff)
    
    info = await comparator.analyze_pr(mirror, base_snapshot, head_snapshot)
    
    assert info.impact_level == "low"
    assert info.files_added == 1
    assert info.files_modified == 1
    assert info.total_additions == 15
    assert info.total_deletions == 2


@pytest.mark.asyncio
async def test_medium_impact_pr(comparator, base_snapshot, head_snapshot):
    """Test PR with medium impact."""
    mirror = AsyncMock()
    
    changed_files = []
    for i in range(25):
        cf = MagicMock()
        cf.status = "modified"
        cf.additions = 5
        cf.deletions = 1
        changed_files.append(cf)
    
    diff = MagicMock()
    diff.changed_files = changed_files
    mirror.get_diff = AsyncMock(return_value=diff)
    
    info = await comparator.analyze_pr(mirror, base_snapshot, head_snapshot)
    
    assert info.impact_level == "medium"
    assert info.files_modified == 25


@pytest.mark.asyncio
async def test_high_impact_pr(comparator, base_snapshot, head_snapshot):
    """Test PR with high impact."""
    mirror = AsyncMock()
    
    changed_files = []
    for i in range(60):
        cf = MagicMock()
        cf.status = "added"
        cf.additions = 100
        cf.deletions = 0
        changed_files.append(cf)
    
    diff = MagicMock()
    diff.changed_files = changed_files
    mirror.get_diff = AsyncMock(return_value=diff)
    
    info = await comparator.analyze_pr(mirror, base_snapshot, head_snapshot)
    
    assert info.impact_level == "high"
    assert info.files_added == 60


@pytest.mark.asyncio
async def test_pr_change_info():
    """Test PRChangeInfo dataclass."""
    info = PRChangeInfo()
    assert info.files_added == 0
    assert info.files_deleted == 0
    assert info.total_additions == 0
    assert info.impact_level == "low"


@pytest.mark.asyncio
async def test_pr_with_deleted_files(comparator, base_snapshot, head_snapshot):
    """Test PR with deleted files."""
    mirror = AsyncMock()
    
    deleted_file = MagicMock()
    deleted_file.status = "deleted"
    deleted_file.additions = 0
    deleted_file.deletions = 50
    
    diff = MagicMock()
    diff.changed_files = [deleted_file]
    mirror.get_diff = AsyncMock(return_value=diff)
    
    info = await comparator.analyze_pr(mirror, base_snapshot, head_snapshot)
    
    assert info.files_deleted == 1
    assert info.total_deletions == 50
