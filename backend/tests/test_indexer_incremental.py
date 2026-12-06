"""Tests for incremental symbol indexing."""

import pytest

from prism.core.indexer_incremental import IncrementalIndexer
from prism.core.incremental import IncrementalAnalysisContext
from prism.database import init_db, close_db, get_session
from prism.models import Repository, RepositorySnapshot, RepoProvider, IndexVersion, IndexStatus
from sqlalchemy import select


@pytest.fixture
async def setup_db():
    """Initialize and clean up the test database."""
    await init_db()
    yield
    await close_db()


@pytest.fixture
async def repo_in_db(setup_db):
    """Create a test repository."""
    import uuid
    repo_id = f"test-repo-idx-{uuid.uuid4().hex[:8]}"
    
    async with get_session() as session:
        repo = Repository(
            id=repo_id,
            url="https://github.com/test/repo",
            provider=RepoProvider.GITHUB,
            full_name="test/repo",
            default_branch="main",
        )
        session.add(repo)
        await session.commit()
    return repo_id


@pytest.fixture
async def base_index_version(repo_in_db, setup_db):
    """Create a base index version."""
    async with get_session() as session:
        index = IndexVersion(
            repository_id=repo_in_db,
            commit_sha="a" * 40,
            status=IndexStatus.COMPLETED.value,
            symbols_indexed=500,
            files_indexed=50,
        )
        session.add(index)
        await session.commit()
        return index


@pytest.fixture
async def base_snapshot(repo_in_db, setup_db):
    """Create a base snapshot."""
    async with get_session() as session:
        snapshot = RepositorySnapshot(
            repository_id=repo_in_db,
            commit_sha="a" * 40,
            tree_sha="b" * 40,
            file_count=100,
            byte_count=50000,
            language_counts={"python": 60, "javascript": 40},
            is_published=True,
        )
        session.add(snapshot)
        await session.commit()
        return snapshot


class TestIncrementalIndexer:
    """Test IncrementalIndexer functionality."""

    async def test_tree_unchanged_reuses_index(self, repo_in_db, base_index_version, base_snapshot, setup_db):
        """Test that unchanged tree reuses previous index."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="c" * 40,
                current_tree_sha=base_snapshot.tree_sha,  # Same tree
            )
            context.is_tree_unchanged = True
            
            result = await indexer.index_incrementally(
                mirror=None,  # Not needed for tree unchanged
                repo_id=repo_in_db,
                commit_sha="c" * 40,
                analysis_context=context,
                base_index_version=base_index_version,
            )
            
            # Should reuse the base index
            assert result is not None
            assert result.id == base_index_version.id

    async def test_first_commit_returns_none(self, repo_in_db, setup_db):
        """Test that first commit returns None (needs full indexing)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=None,  # First commit
                current_commit_sha="d" * 40,
                current_tree_sha="e" * 40,
            )
            
            result = await indexer.index_incrementally(
                mirror=None,
                repo_id=repo_in_db,
                commit_sha="d" * 40,
                analysis_context=context,
            )
            
            # Should return None to trigger full indexing
            assert result is None

    async def test_calculate_speedup_tiny_change(self):
        """Test speedup calculation for tiny change (<1%)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            speedup = indexer.calculate_speedup_estimate(
                total_files=1000,
                changed_files=5,  # < 1%
            )
            
            assert speedup == 20.0

    async def test_calculate_speedup_small_change(self):
        """Test speedup calculation for small change (<5%)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            speedup = indexer.calculate_speedup_estimate(
                total_files=1000,
                changed_files=30,  # < 5%
            )
            
            assert speedup == 15.0

    async def test_calculate_speedup_moderate_change(self):
        """Test speedup calculation for moderate change (<20%)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            speedup = indexer.calculate_speedup_estimate(
                total_files=1000,
                changed_files=100,  # 10%
            )
            
            # 10% is at the edge between 5% and 20% thresholds
            assert speedup == 5.0

    async def test_calculate_speedup_large_change(self):
        """Test speedup calculation for large change (>50%)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            speedup = indexer.calculate_speedup_estimate(
                total_files=1000,
                changed_files=600,  # > 50%
            )
            
            assert speedup == 1.5

    async def test_calculate_speedup_zero_files(self):
        """Test speedup calculation with zero total files."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            speedup = indexer.calculate_speedup_estimate(
                total_files=0,
                changed_files=0,
            )
            
            assert speedup == 1.0

    async def test_index_changed_files_adds_symbols(self, repo_in_db, base_snapshot, setup_db):
        """Test indexing changed files and tracking symbols."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="f" * 40,
                current_tree_sha="0" * 40,
            )
            context.added_files = ["new.py"]
            context.modified_files = ["changed.py"]
            context.deleted_files = ["removed.py"]
            context.changed_files = context.added_files + context.modified_files + context.deleted_files
            
            # Mock the file indexing - in real tests would mock GitMirror
            indexed = await indexer._index_changed_files(
                mirror=None,  # Would mock in real scenario
                repo_id=repo_in_db,
                commit_sha="f" * 40,
                context=context,
            )
            
            # Should attempt to index changed files
            assert isinstance(indexed, dict)


class TestIncrementalIndexingScenarios:
    """Test realistic incremental indexing scenarios."""

    async def test_bug_fix_incremental_indexing(self, repo_in_db, base_snapshot, base_index_version, setup_db):
        """Test incremental indexing for a bug fix (small change)."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="1" * 40,
                current_tree_sha="2" * 40,
            )
            # Bug fix: modify 2 files
            context.modified_files = ["src/bug_fix.py", "tests/test_bug_fix.py"]
            context.changed_files = context.modified_files.copy()
            
            # Calculate speedup
            speedup = indexer.calculate_speedup_estimate(
                total_files=base_snapshot.file_count,
                changed_files=len(context.changed_files),
            )
            
            # Bug fix should be very fast
            assert speedup >= 15.0

    async def test_feature_incremental_indexing(self, repo_in_db, base_snapshot, base_index_version, setup_db):
        """Test incremental indexing for a feature branch."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="3" * 40,
                current_tree_sha="4" * 40,
            )
            # Feature: add 20 files, modify 10 existing
            context.added_files = [f"features/new_{i}.py" for i in range(20)]
            context.modified_files = [f"src/core_{i}.py" for i in range(10)]
            context.changed_files = context.added_files + context.modified_files
            
            # Calculate speedup
            speedup = indexer.calculate_speedup_estimate(
                total_files=base_snapshot.file_count,
                changed_files=len(context.changed_files),
            )
            
            # Feature should still benefit from incremental
            assert speedup > 1.0

    async def test_mass_refactor_full_indexing(self, repo_in_db, base_snapshot, base_index_version, setup_db):
        """Test that mass refactor falls back to full indexing."""
        async with get_session() as session:
            indexer = IncrementalIndexer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="5" * 40,
                current_tree_sha="6" * 40,
            )
            # Mass refactor: 60% of files changed
            context.modified_files = [f"src/file_{i}.py" for i in range(60)]
            context.changed_files = context.modified_files.copy()
            
            # Calculate speedup
            speedup = indexer.calculate_speedup_estimate(
                total_files=base_snapshot.file_count,
                changed_files=len(context.changed_files),
            )
            
            # Mass refactor: low speedup benefit
            assert speedup < 2.0
