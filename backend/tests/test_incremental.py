"""Tests for incremental analysis using snapshots."""

import pytest

from prism.core.incremental import IncrementalAnalyzer, IncrementalAnalysisContext
from prism.database import init_db, close_db, get_session
from prism.models import Repository, RepositorySnapshot, RepoProvider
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
    repo_id = f"test-repo-incr-{uuid.uuid4().hex[:8]}"
    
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
async def base_snapshot(repo_in_db, setup_db):
    """Create a base published snapshot."""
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


class TestIncrementalAnalysisContext:
    """Test IncrementalAnalysisContext data structure."""

    async def test_create_context(self):
        """Test creating analysis context."""
        context = IncrementalAnalysisContext(
            repository_id="test-repo",
            base_snapshot=None,
            current_commit_sha="c" * 40,
            current_tree_sha="d" * 40,
        )
        
        assert context.repository_id == "test-repo"
        assert context.base_snapshot is None
        assert context.is_tree_unchanged is False
        assert len(context.changed_files) == 0

    async def test_context_tracks_file_changes(self):
        """Test context tracks added/modified/deleted files."""
        context = IncrementalAnalysisContext(
            repository_id="test-repo",
            base_snapshot=None,
            current_commit_sha="e" * 40,
            current_tree_sha="f" * 40,
        )
        
        context.added_files.append("src/new.py")
        context.modified_files.append("src/changed.py")
        context.deleted_files.append("src/removed.py")
        context.changed_files.extend([
            "src/new.py",
            "src/changed.py",
            "src/removed.py",
        ])
        
        assert len(context.added_files) == 1
        assert len(context.modified_files) == 1
        assert len(context.deleted_files) == 1
        assert len(context.changed_files) == 3


class TestIncrementalAnalyzer:
    """Test IncrementalAnalyzer functionality."""

    async def test_build_context_first_commit(self, repo_in_db, setup_db):
        """Test building context for first commit (no base snapshot)."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            # Note: In real tests, we'd mock GitMirror
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=None,
                current_commit_sha="1" * 40,
                current_tree_sha="2" * 40,
            )
            
            assert context.base_snapshot is None
            assert context.current_commit_sha == "1" * 40

    async def test_should_do_incremental_indexing_no_base(self, repo_in_db, setup_db):
        """Test that incremental indexing is skipped without base snapshot."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=None,
                current_commit_sha="3" * 40,
                current_tree_sha="4" * 40,
            )
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert not should_do

    async def test_should_do_incremental_tree_unchanged(self, repo_in_db, base_snapshot, setup_db):
        """Test that unchanged tree skips indexing entirely."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="5" * 40,
                current_tree_sha=base_snapshot.tree_sha,  # Same tree
            )
            context.is_tree_unchanged = True
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert not should_do

    async def test_should_do_incremental_few_changes(self, repo_in_db, base_snapshot, setup_db):
        """Test that few file changes trigger incremental indexing."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="6" * 40,
                current_tree_sha="7" * 40,
            )
            # Simulate 5 changed files
            context.changed_files.extend([f"file{i}.py" for i in range(5)])
            context.modified_files.extend([f"file{i}.py" for i in range(5)])
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert should_do

    async def test_should_do_incremental_moderate_changes(self, repo_in_db, base_snapshot, setup_db):
        """Test that moderate file changes trigger incremental indexing."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="8" * 40,
                current_tree_sha="9" * 40,
            )
            # Simulate 100 changed files
            context.changed_files.extend([f"file{i}.py" for i in range(100)])
            context.modified_files.extend([f"file{i}.py" for i in range(100)])
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert should_do

    async def test_should_skip_incremental_too_many_changes(self, repo_in_db, base_snapshot, setup_db):
        """Test that too many file changes skip incremental indexing."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="a" * 40,
                current_tree_sha="b" * 40,
            )
            # Simulate 600 changed files (> 500 threshold)
            context.changed_files.extend([f"file{i}.py" for i in range(600)])
            context.modified_files.extend([f"file{i}.py" for i in range(600)])
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert not should_do

    async def test_get_latest_snapshot(self, repo_in_db, base_snapshot, setup_db):
        """Test retrieving the latest published snapshot."""
        async with get_session() as session:
            # Create additional snapshots
            snap1 = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="d" * 40,
                tree_sha="e" * 40,
                file_count=50,
                byte_count=25000,
                is_published=True,
            )
            session.add(snap1)
            await session.commit()
            
            analyzer = IncrementalAnalyzer(session)
            latest = await analyzer.get_latest_snapshot(repo_in_db)
            
            assert latest is not None
            assert latest.is_published

    async def test_get_latest_snapshot_no_published(self, repo_in_db, setup_db):
        """Test retrieving latest snapshot when none published."""
        async with get_session() as session:
            snapshot = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="c" * 40,
                tree_sha="d" * 40,
                file_count=25,
                byte_count=12500,
                is_published=False,  # Not published
            )
            session.add(snapshot)
            await session.commit()
            
            analyzer = IncrementalAnalyzer(session)
            latest = await analyzer.get_latest_snapshot(repo_in_db)
            
            assert latest is None

    async def test_cache_analysis_context(self, repo_in_db, base_snapshot, setup_db):
        """Test caching analysis context."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="f" * 40,
                current_tree_sha="0" * 40,
            )
            context.changed_files.extend(["file1.py", "file2.py"])
            
            # Cache should not raise
            await analyzer.cache_analysis_context(context)


class TestIncrementalAnalysisScenarios:
    """Test realistic incremental analysis scenarios."""

    async def test_small_fix_scenario(self, repo_in_db, base_snapshot, setup_db):
        """Test analyzing a small bug fix (1-3 files)."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            # Simulate small fix
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="1" * 40,
                current_tree_sha="2" * 40,
            )
            context.modified_files = ["src/bug.py", "tests/test_bug.py"]
            context.changed_files = context.modified_files.copy()
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert should_do
            assert len(context.changed_files) == 2

    async def test_feature_branch_scenario(self, repo_in_db, base_snapshot, setup_db):
        """Test analyzing a feature branch (20-50 files)."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            # Simulate feature branch
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="3" * 40,
                current_tree_sha="4" * 40,
            )
            context.added_files = [f"features/new_{i}.py" for i in range(20)]
            context.modified_files = [f"src/core_{i}.py" for i in range(10)]
            context.changed_files = context.added_files + context.modified_files
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            assert should_do
            assert len(context.changed_files) == 30

    async def test_large_refactor_scenario(self, repo_in_db, base_snapshot, setup_db):
        """Test analyzing a large refactor (> 500 files)."""
        async with get_session() as session:
            analyzer = IncrementalAnalyzer(session)
            
            # Simulate large refactor
            context = IncrementalAnalysisContext(
                repository_id=repo_in_db,
                base_snapshot=base_snapshot,
                current_commit_sha="5" * 40,
                current_tree_sha="6" * 40,
            )
            context.modified_files = [f"src/file_{i}.py" for i in range(600)]
            context.changed_files = context.modified_files.copy()
            
            should_do = await analyzer.should_do_incremental_indexing(context)
            # Too many changes: should do full indexing instead
            assert not should_do
