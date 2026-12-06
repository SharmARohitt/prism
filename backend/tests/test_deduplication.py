"""Tests for storage deduplication (PHASE 10)."""

import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from sqlalchemy.ext.asyncio import AsyncSession

from prism.core.deduplication import DeduplicationEngine
from prism.models import RepositorySnapshot


@pytest.fixture
def mock_session():
    """Create a mock async session."""
    session = AsyncMock(spec=AsyncSession)
    return session


@pytest.fixture
def engine(mock_session):
    """Create a deduplication engine."""
    return DeduplicationEngine(mock_session)


def _create_mock_result(snapshots):
    """Helper to create a properly chained mock for session.execute()."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = snapshots
    return result


@pytest.mark.asyncio
async def test_find_no_duplicates(engine, mock_session):
    """Test finding duplicates when none exist."""
    snap1 = MagicMock(spec=RepositorySnapshot)
    snap1.id = "snap1"
    snap1.tree_sha = "tree1"
    snap1.repository_id = "repo1"
    snap1.is_published = True
    
    snap2 = MagicMock(spec=RepositorySnapshot)
    snap2.id = "snap2"
    snap2.tree_sha = "tree2"
    snap2.repository_id = "repo1"
    snap2.is_published = True
    
    mock_session.execute.return_value = _create_mock_result([snap1, snap2])
    
    duplicates = await engine.find_duplicate_snapshots("repo1")
    
    assert len(duplicates) == 0


@pytest.mark.asyncio
async def test_find_duplicate_snapshots(engine, mock_session):
    """Test finding duplicate snapshots with same tree SHA."""
    snap1 = MagicMock(spec=RepositorySnapshot)
    snap1.id = "snap1"
    snap1.tree_sha = "tree1"
    snap1.repository_id = "repo1"
    snap1.is_published = True
    
    snap2 = MagicMock(spec=RepositorySnapshot)
    snap2.id = "snap2"
    snap2.tree_sha = "tree1"  # Same tree
    snap2.repository_id = "repo1"
    snap2.is_published = True
    
    mock_session.execute.return_value = _create_mock_result([snap1, snap2])
    
    duplicates = await engine.find_duplicate_snapshots("repo1")
    
    assert "tree1" in duplicates
    assert len(duplicates["tree1"]) == 2
    assert "snap1" in duplicates["tree1"]
    assert "snap2" in duplicates["tree1"]


@pytest.mark.asyncio
async def test_consolidate_duplicates(engine, mock_session):
    """Test consolidating duplicate snapshots."""
    snap1 = MagicMock(spec=RepositorySnapshot)
    snap1.id = "snap1"
    snap1.tree_sha = "tree1"
    snap1.repository_id = "repo1"
    snap1.is_published = True
    snap1.published_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    
    snap2 = MagicMock(spec=RepositorySnapshot)
    snap2.id = "snap2"
    snap2.tree_sha = "tree1"
    snap2.repository_id = "repo1"
    snap2.is_published = True
    snap2.published_at = datetime(2026, 1, 2, tzinfo=timezone.utc)  # Newer
    
    # Mock responses for find_duplicate_snapshots and consolidate query
    mock_session.execute.side_effect = [
        _create_mock_result([snap1, snap2]),  # find_duplicate_snapshots
        _create_mock_result([snap1, snap2]),  # consolidate query
    ]
    
    deleted_count = await engine.consolidate_duplicates("repo1")
    
    assert deleted_count == 1
    mock_session.delete.assert_called_once()
    mock_session.commit.assert_called_once()


@pytest.mark.asyncio
async def test_calculate_storage_savings(engine, mock_session):
    """Test calculating storage savings."""
    snap1 = MagicMock(spec=RepositorySnapshot)
    snap1.id = "snap1"
    snap1.tree_sha = "tree1"
    snap1.repository_id = "repo1"
    snap1.is_published = True
    
    snap2 = MagicMock(spec=RepositorySnapshot)
    snap2.id = "snap2"
    snap2.tree_sha = "tree1"
    snap2.repository_id = "repo1"
    snap2.is_published = True
    
    snap3 = MagicMock(spec=RepositorySnapshot)
    snap3.id = "snap3"
    snap3.tree_sha = "tree1"
    snap3.repository_id = "repo1"
    snap3.is_published = True
    
    mock_session.execute.return_value = _create_mock_result([snap1, snap2, snap3])
    
    savings = await engine.calculate_storage_savings("repo1")
    
    assert savings["duplicate_snapshots"] == 2  # 3 total, keep 1
    assert savings["potential_savings_mb"] == 2 * 1024
    assert savings["trees_with_duplicates"] == 1


@pytest.mark.asyncio
async def test_storage_savings_no_duplicates(engine, mock_session):
    """Test storage savings calculation with no duplicates."""
    mock_session.execute.return_value = _create_mock_result([])
    
    savings = await engine.calculate_storage_savings("repo1")
    
    assert savings["duplicate_snapshots"] == 0
    assert savings["potential_savings_mb"] == 0
    assert savings["trees_with_duplicates"] == 0


@pytest.mark.asyncio
async def test_multiple_duplicate_groups(engine, mock_session):
    """Test with multiple groups of duplicates."""
    snap1 = MagicMock(spec=RepositorySnapshot)
    snap1.id = "snap1"
    snap1.tree_sha = "tree1"
    snap1.is_published = True
    
    snap2 = MagicMock(spec=RepositorySnapshot)
    snap2.id = "snap2"
    snap2.tree_sha = "tree1"
    snap2.is_published = True
    
    snap3 = MagicMock(spec=RepositorySnapshot)
    snap3.id = "snap3"
    snap3.tree_sha = "tree2"
    snap3.is_published = True
    
    snap4 = MagicMock(spec=RepositorySnapshot)
    snap4.id = "snap4"
    snap4.tree_sha = "tree2"
    snap4.is_published = True
    
    mock_session.execute.return_value = _create_mock_result([snap1, snap2, snap3, snap4])
    
    duplicates = await engine.find_duplicate_snapshots("repo1")
    
    assert len(duplicates) == 2
    assert len(duplicates["tree1"]) == 2
    assert len(duplicates["tree2"]) == 2
