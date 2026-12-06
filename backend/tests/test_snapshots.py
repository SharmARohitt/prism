"""Tests for RepositorySnapshot creation and lifecycle management."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prism.core.git_mirror import GitMirror
from prism.core.snapshots import SnapshotBuilder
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
    """Create a test repository in the database."""
    import uuid
    repo_id = f"test-repo-{uuid.uuid4().hex[:8]}"
    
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
async def index_version_in_db(repo_in_db, setup_db):
    """Create a test index version."""
    async with get_session() as session:
        repo = (
            await session.execute(select(Repository).where(Repository.id == repo_in_db))
        ).scalar_one()
        
        index_version = IndexVersion(
            id="test-index-v1",
            repository_id=repo.id,
            status=IndexStatus.COMPLETE.value,
            symbols_count=100,
            files_indexed=50,
        )
        session.add(index_version)
        await session.commit()
        return "test-index-v1"


class TestSnapshotBuilder:
    """Test RepositorySnapshot builder functionality."""

    async def test_create_snapshot(self, repo_in_db, setup_db):
        """Test creating a new snapshot."""
        async with get_session() as session:
            # Create unpublished snapshot
            snapshot = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="a" * 40,
                tree_sha="b" * 40,
                file_count=100,
                byte_count=50000,
                language_counts={"python": 60, "javascript": 40},
            )
            session.add(snapshot)
            await session.commit()
            
            # Retrieve and verify
            saved = (
                await session.execute(
                    select(RepositorySnapshot).where(
                        RepositorySnapshot.id == snapshot.id
                    )
                )
            ).scalar_one()
            
            assert saved.commit_sha == "a" * 40
            assert saved.file_count == 100
            assert saved.language_counts["python"] == 60

    async def test_publish_snapshot(self, repo_in_db, setup_db):
        """Test publishing a snapshot."""
        async with get_session() as session:
            # Create unpublished snapshot
            snapshot = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="c" * 40,
                tree_sha="d" * 40,
                file_count=50,
                byte_count=25000,
            )
            session.add(snapshot)
            await session.commit()
            snapshot_id = snapshot.id
            
            builder = SnapshotBuilder(session, repo_in_db)
            published = await builder.publish_snapshot(snapshot_id)
            
            assert published is not None
            assert published.is_published
            assert published.published_at is not None
            assert published.retain_until is not None

    async def test_publish_nonexistent_snapshot(self, repo_in_db, setup_db):
        """Test publishing a snapshot that doesn't exist."""
        async with get_session() as session:
            builder = SnapshotBuilder(session, repo_in_db)
            result = await builder.publish_snapshot("nonexistent")
            assert result is None

    async def test_get_latest_published_snapshot(self, repo_in_db, setup_db):
        """Test retrieving the latest published snapshot."""
        async with get_session() as session:
            # Create multiple snapshots
            snapshots_data = [
                ("e" * 40, "f" * 40),
                ("1" * 40, "2" * 40),
                ("3" * 40, "4" * 40),
            ]
            
            for commit_sha, tree_sha in snapshots_data:
                snapshot = RepositorySnapshot(
                    repository_id=repo_in_db,
                    commit_sha=commit_sha,
                    tree_sha=tree_sha,
                    file_count=10,
                    byte_count=5000,
                )
                session.add(snapshot)
            await session.commit()
            
            # Publish only the last one
            snapshots = (
                await session.execute(
                    select(RepositorySnapshot).where(
                        RepositorySnapshot.repository_id == repo_in_db
                    )
                )
            ).scalars().all()
            
            last_snapshot = snapshots[-1]
            last_snapshot.is_published = True
            last_snapshot.published_at = datetime.now(timezone.utc)
            await session.commit()
            
            builder = SnapshotBuilder(session, repo_in_db)
            latest = await builder.get_latest_published_snapshot()
            
            assert latest is not None
            assert latest.id == last_snapshot.id
            assert latest.is_published

    async def test_set_retention_policy(self, repo_in_db, setup_db):
        """Test updating retention policy for a snapshot."""
        async with get_session() as session:
            snapshot = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="5" * 40,
                tree_sha="6" * 40,
                file_count=20,
                byte_count=10000,
            )
            session.add(snapshot)
            await session.commit()
            snapshot_id = snapshot.id
            
            builder = SnapshotBuilder(session, repo_in_db)
            
            # Update retention to 30 days
            result = await builder.set_retention_policy(snapshot_id, 30)
            assert result
            
            # Verify the retention was updated
            updated = (
                await session.execute(
                    select(RepositorySnapshot).where(RepositorySnapshot.id == snapshot_id)
                )
            ).scalar_one()
            
            assert updated.retain_until is not None
            # Check that retain_until is roughly 30 days from now
            now = datetime.now(timezone.utc)
            expected = now + timedelta(days=30)
            diff = abs((updated.retain_until - expected).total_seconds())
            assert diff < 60  # Within 1 minute

    async def test_set_retention_policy_nonexistent(self, repo_in_db, setup_db):
        """Test setting retention on nonexistent snapshot."""
        async with get_session() as session:
            builder = SnapshotBuilder(session, repo_in_db)
            result = await builder.set_retention_policy("nonexistent", 30)
            assert not result

    async def test_cleanup_expired_snapshots(self, repo_in_db, setup_db):
        """Test cleaning up expired snapshots."""
        async with get_session() as session:
            # Create expired snapshot
            expired = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="7" * 40,
                tree_sha="8" * 40,
                file_count=15,
                byte_count=7500,
                retain_until=datetime.now(timezone.utc) - timedelta(days=1),
            )
            # Create valid snapshot
            valid = RepositorySnapshot(
                repository_id=repo_in_db,
                commit_sha="9" * 40,
                tree_sha="a" * 40,
                file_count=15,
                byte_count=7500,
                retain_until=datetime.now(timezone.utc) + timedelta(days=30),
            )
            session.add_all([expired, valid])
            await session.commit()
            
            builder = SnapshotBuilder(session, repo_in_db)
            deleted = await builder.cleanup_expired_snapshots(repo_in_db)
            
            assert deleted == 1
            
            # Verify expired was deleted, valid remains
            remaining = (
                await session.execute(
                    select(RepositorySnapshot).where(
                        RepositorySnapshot.repository_id == repo_in_db
                    )
                )
            ).scalars().all()
            
            assert len(remaining) == 1
            assert remaining[0].commit_sha == "9" * 40
