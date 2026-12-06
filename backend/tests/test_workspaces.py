"""Tests for ephemeral workspace lifecycle management."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from prism.core.workspaces import WorkspaceConfig, WorkspaceManager, WorkspaceStatus


@pytest.fixture
async def temp_workspace_dir(tmp_path):
    """Create a temporary workspace directory."""
    ws_dir = tmp_path / "workspaces"
    ws_dir.mkdir()
    return ws_dir


@pytest.fixture
async def workspace_manager(temp_workspace_dir):
    """Create a WorkspaceManager with temporary directory."""
    config = WorkspaceConfig(
        base_dir=temp_workspace_dir,
        idle_timeout_seconds=10,
        cleanup_interval_seconds=1,
        abandoned_grace_period_seconds=60,  # 1 minute for testing
    )
    return WorkspaceManager(config)


class TestWorkspaceCreation:
    async def test_create_workspace(self, workspace_manager, temp_workspace_dir):
        """Test creating a new workspace."""
        status = await workspace_manager.create_workspace("job-1", "repo-1")
        
        assert status.job_id == "job-1"
        assert status.repository_id == "repo-1"
        assert status.status == "pending"
        assert status.workspace_path.parent == temp_workspace_dir
        assert (status.workspace_path / "git").exists()
        assert (status.workspace_path / "extract").exists()

    async def test_create_duplicate_workspace_fails(self, workspace_manager):
        """Test that creating duplicate job workspace raises error."""
        await workspace_manager.create_workspace("job-1", "repo-1")
        
        with pytest.raises(ValueError, match="already exists"):
            await workspace_manager.create_workspace("job-1", "repo-1")

    async def test_get_workspace(self, workspace_manager):
        """Test retrieving workspace status."""
        created = await workspace_manager.create_workspace("job-2", "repo-2")
        
        retrieved = await workspace_manager.get_workspace("job-2")
        
        assert retrieved is not None
        assert retrieved.job_id == "job-2"
        assert retrieved.status == "pending"

    async def test_get_nonexistent_workspace_returns_none(self, workspace_manager):
        """Test that getting nonexistent workspace returns None."""
        result = await workspace_manager.get_workspace("nonexistent")
        assert result is None


class TestWorkspaceLifecycle:
    async def test_mark_completed(self, workspace_manager):
        """Test marking workspace as completed."""
        await workspace_manager.create_workspace("job-3", "repo-3")
        
        status = await workspace_manager.mark_completed("job-3")
        
        assert status.status == "completed"
        assert status.error is None

    async def test_mark_failed(self, workspace_manager):
        """Test marking workspace as failed."""
        await workspace_manager.create_workspace("job-4", "repo-4")
        
        status = await workspace_manager.mark_failed("job-4", "Analysis timeout")
        
        assert status.status == "failed"
        assert status.error == "Analysis timeout"

    async def test_cleanup_workspace(self, workspace_manager):
        """Test cleaning up a workspace."""
        status = await workspace_manager.create_workspace("job-5", "repo-5")
        workspace_path = status.workspace_path
        
        assert workspace_path.exists()
        
        result = await workspace_manager.cleanup_workspace("job-5")
        
        assert result is True
        assert not workspace_path.exists()
        assert await workspace_manager.get_workspace("job-5") is None

    async def test_cleanup_nonexistent_workspace_returns_false(self, workspace_manager):
        """Test that cleanup of nonexistent workspace returns False."""
        result = await workspace_manager.cleanup_workspace("nonexistent")
        assert result is False


class TestWorkspaceDiskLimits:
    async def test_disk_usage_measurement(self, workspace_manager):
        """Test measuring workspace disk usage."""
        status = await workspace_manager.create_workspace("job-6", "repo-6")
        
        # Create a test file
        test_file = status.workspace_path / "git" / "test.txt"
        test_file.write_text("x" * 1000)
        
        # Measure disk usage
        retrieved = await workspace_manager.get_workspace("job-6")
        
        assert retrieved is not None
        assert retrieved.disk_usage_bytes >= 1000

    async def test_disk_limit_exceeded(self, workspace_manager):
        """Test workspace marked as failed when disk limit exceeded."""
        # Set very low disk limit
        workspace_manager.config.max_workspace_size_bytes = 100
        
        status = await workspace_manager.create_workspace("job-7", "repo-7")
        
        # Create large file
        test_file = status.workspace_path / "git" / "large.bin"
        test_file.write_bytes(b"x" * 1000)
        
        # Retrieve and check status
        retrieved = await workspace_manager.get_workspace("job-7")
        
        assert retrieved is not None
        assert retrieved.status == "failed"
        assert "exceeded size limit" in retrieved.error


class TestWorkspaceCleanup:
    async def test_cleanup_completed_workspace(self, workspace_manager):
        """Test that completed workspaces are cleaned immediately."""
        await workspace_manager.create_workspace("job-8", "repo-8")
        await workspace_manager.mark_completed("job-8")
        
        cleaned = await workspace_manager.cleanup_abandoned_workspaces()
        
        assert cleaned >= 1
        assert await workspace_manager.get_workspace("job-8") is None

    async def test_cleanup_idle_workspace_after_timeout(self, workspace_manager, monkeypatch):
        """Test that idle workspaces are cleaned after timeout."""
        status = await workspace_manager.create_workspace("job-9", "repo-9")
        
        # Fake time passing by modifying last_updated_at
        workspace_manager._workspaces["job-9"]["status"].last_updated_at = (
            datetime.now(timezone.utc) - timedelta(seconds=20)
        )
        
        cleaned = await workspace_manager.cleanup_abandoned_workspaces()
        
        assert cleaned >= 1
        assert not status.workspace_path.exists()

    async def test_cleanup_failed_workspace_after_grace_period(self, workspace_manager):
        """Test that failed workspaces are cleaned after grace period."""
        status = await workspace_manager.create_workspace("job-10", "repo-10")
        await workspace_manager.mark_failed("job-10", "Test error")
        
        # Fake time passing
        workspace_manager._workspaces["job-10"]["status"].created_at = (
            datetime.now(timezone.utc) - timedelta(seconds=100000)
        )
        
        cleaned = await workspace_manager.cleanup_abandoned_workspaces()
        
        assert cleaned >= 1
        assert not status.workspace_path.exists()

    async def test_cleanup_orphaned_directories(self, workspace_manager, temp_workspace_dir):
        """Test cleaning orphaned directories on disk."""
        # Create a workspace tracked by manager
        status1 = await workspace_manager.create_workspace("job-11", "repo-11")
        
        # Create orphaned directory (not tracked)
        orphan_dir = temp_workspace_dir / "job-orphan-repo-orphan"
        orphan_dir.mkdir()
        (orphan_dir / "test.txt").write_text("orphan")
        
        assert orphan_dir.exists()
        
        cleaned = await workspace_manager.cleanup_abandoned_workspaces()
        
        # At least the orphaned directory should be cleaned
        assert cleaned >= 1
        assert not orphan_dir.exists()
        # Tracked workspace should still exist
        assert status1.workspace_path.exists()


class TestCleanupLoop:
    async def test_cleanup_loop_starts_and_stops(self, workspace_manager):
        """Test cleanup loop lifecycle."""
        await workspace_manager.start_cleanup_loop()
        assert workspace_manager._cleanup_task is not None
        
        await workspace_manager.stop_cleanup_loop()
        assert workspace_manager._cleanup_task is None

    async def test_cleanup_loop_does_not_restart(self, workspace_manager):
        """Test that cleanup loop doesn't restart if already running."""
        await workspace_manager.start_cleanup_loop()
        task1 = workspace_manager._cleanup_task
        
        await workspace_manager.start_cleanup_loop()
        task2 = workspace_manager._cleanup_task
        
        assert task1 is task2  # Same task
        
        await workspace_manager.stop_cleanup_loop()
