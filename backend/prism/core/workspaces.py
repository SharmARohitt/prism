"""Ephemeral job workspace lifecycle management.

Manages temporary directories for repository processing jobs with automatic
cleanup, timeout monitoring, disk limits, and crash recovery.

Workspace Lifecycle:
1. Create: allocate temp directory for job
2. Use: job performs extraction, analysis, snapshot
3. Complete: mark success, persist results
4. Cleanup: delete temp workspace (immediate or on timeout)
5. Recovery: clean abandoned workspaces from crashed jobs
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from prism.logging_config import get_logger

logger = get_logger("prism.workspaces")


@dataclass
class WorkspaceConfig:
    """Configuration for workspace management."""
    
    base_dir: Path = Path("./data/workspaces")
    max_workspace_size_bytes: int = 5 * 1024 * 1024 * 1024  # 5GB
    idle_timeout_seconds: int = 3600  # 1 hour
    cleanup_interval_seconds: int = 300  # 5 minutes
    abandoned_grace_period_seconds: int = 48 * 3600  # 48 hours


@dataclass
class WorkspaceStatus:
    """Current status of a workspace."""
    
    job_id: str
    repository_id: str
    workspace_path: Path
    status: str  # "pending", "running", "completed", "failed"
    created_at: datetime
    last_updated_at: datetime
    disk_usage_bytes: int
    error: str | None = None


class WorkspaceManager:
    """Manages ephemeral job workspaces with lifecycle tracking."""
    
    def __init__(self, config: WorkspaceConfig | None = None):
        self.config = config or WorkspaceConfig()
        self.config.base_dir.mkdir(parents=True, exist_ok=True)
        self._workspaces: dict[str, dict[str, Any]] = {}
        self._cleanup_task: asyncio.Task[None] | None = None
    
    async def create_workspace(
        self,
        job_id: str,
        repository_id: str,
    ) -> WorkspaceStatus:
        """Create a new ephemeral workspace for a job.
        
        Returns:
            WorkspaceStatus with the allocated workspace path
            
        Raises:
            ValueError if job_id already exists
        """
        if job_id in self._workspaces:
            existing = self._workspaces[job_id]
            if existing["status"].status != "failed":
                raise ValueError(f"Workspace already exists for job {job_id}")
        
        workspace_path = self.config.base_dir / f"{job_id}-{repository_id}"
        
        # Ensure clean state - remove if it exists but isn't tracked
        if workspace_path.exists():
            if job_id not in self._workspaces:
                logger.info("workspace_cleanup_on_create_orphaned", job_id=job_id, path=workspace_path)
                await self._delete_workspace(workspace_path)
            else:
                raise ValueError(f"Workspace already exists for job {job_id}")
        
        try:
            workspace_path.mkdir(parents=True, exist_ok=True)
            (workspace_path / "git").mkdir(exist_ok=True)
            (workspace_path / "extract").mkdir(exist_ok=True)
        except FileExistsError:
            # Another process created it, that's fine
            logger.info("workspace_created_by_other_process", job_id=job_id, path=workspace_path)
        except Exception as e:
            logger.error("workspace_create_failed", job_id=job_id, error=str(e))
            raise
        
        now = datetime.now(timezone.utc)
        status = WorkspaceStatus(
            job_id=job_id,
            repository_id=repository_id,
            workspace_path=workspace_path,
            status="pending",
            created_at=now,
            last_updated_at=now,
            disk_usage_bytes=0,
        )
        
        self._workspaces[job_id] = {
            "status": status,
            "git_path": workspace_path / "git",
            "extract_path": workspace_path / "extract",
        }
        
        logger.info(
            "workspace_created",
            job_id=job_id,
            repository_id=repository_id,
            path=workspace_path,
        )
        
        return status
    
    async def get_workspace(self, job_id: str) -> WorkspaceStatus | None:
        """Get current status of a workspace."""
        if job_id not in self._workspaces:
            return None
        
        ws = self._workspaces[job_id]
        status = ws["status"]
        
        # Update disk usage
        status.disk_usage_bytes = await self._measure_disk_usage(status.workspace_path)
        status.last_updated_at = datetime.now(timezone.utc)
        
        # Check if exceeded size limit
        if status.disk_usage_bytes > self.config.max_workspace_size_bytes:
            logger.error(
                "workspace_size_exceeded",
                job_id=job_id,
                size_bytes=status.disk_usage_bytes,
                limit_bytes=self.config.max_workspace_size_bytes,
            )
            status.status = "failed"
            status.error = f"Workspace exceeded size limit: {status.disk_usage_bytes} > {self.config.max_workspace_size_bytes}"
        
        return status
    
    async def mark_completed(self, job_id: str) -> WorkspaceStatus:
        """Mark workspace as successfully completed."""
        if job_id not in self._workspaces:
            raise ValueError(f"Workspace not found for job {job_id}")
        
        ws = self._workspaces[job_id]
        ws["status"].status = "completed"
        ws["status"].last_updated_at = datetime.now(timezone.utc)
        
        logger.info("workspace_completed", job_id=job_id)
        
        return ws["status"]
    
    async def mark_failed(self, job_id: str, error: str) -> WorkspaceStatus:
        """Mark workspace as failed."""
        if job_id not in self._workspaces:
            raise ValueError(f"Workspace not found for job {job_id}")
        
        ws = self._workspaces[job_id]
        ws["status"].status = "failed"
        ws["status"].error = error
        ws["status"].last_updated_at = datetime.now(timezone.utc)
        
        logger.error("workspace_failed", job_id=job_id, error=error)
        
        return ws["status"]
    
    async def cleanup_workspace(self, job_id: str) -> bool:
        """Clean up a workspace immediately.
        
        Returns:
            True if cleaned, False if not found
        """
        if job_id not in self._workspaces:
            return False
        
        ws = self._workspaces[job_id]
        workspace_path = ws["status"].workspace_path
        
        try:
            await self._delete_workspace(workspace_path)
            del self._workspaces[job_id]
            logger.info("workspace_cleanup", job_id=job_id, path=workspace_path)
            return True
        except Exception as e:
            logger.error(
                "workspace_cleanup_failed",
                job_id=job_id,
                path=workspace_path,
                error=str(e),
            )
            return False
    
    async def cleanup_abandoned_workspaces(self) -> int:
        """Find and clean workspaces that have been idle or failed.
        
        Returns:
            Number of workspaces cleaned
        """
        cleaned = 0
        now = datetime.now(timezone.utc)
        grace_period = timedelta(seconds=self.config.abandoned_grace_period_seconds)
        idle_timeout = timedelta(seconds=self.config.idle_timeout_seconds)
        
        job_ids_to_clean = []
        
        for job_id, ws_data in self._workspaces.items():
            status = ws_data["status"]
            
            # Clean completed workspaces immediately
            if status.status == "completed":
                job_ids_to_clean.append(job_id)
                continue
            
            # Clean failed workspaces after grace period
            if status.status == "failed":
                age = now - status.created_at
                if age > grace_period:
                    job_ids_to_clean.append(job_id)
                continue
            
            # Clean idle workspaces after timeout
            idle_duration = now - status.last_updated_at
            if idle_duration > idle_timeout:
                logger.warning(
                    "workspace_timeout",
                    job_id=job_id,
                    idle_duration_seconds=idle_duration.total_seconds(),
                )
                job_ids_to_clean.append(job_id)
        
        for job_id in job_ids_to_clean:
            if await self.cleanup_workspace(job_id):
                cleaned += 1
        
        # Also clean orphaned directories on disk
        disk_cleaned = await self._cleanup_orphaned_directories()
        
        return cleaned + disk_cleaned
    
    async def _cleanup_orphaned_directories(self) -> int:
        """Find and clean workspace directories that aren't tracked."""
        cleaned = 0
        tracked_paths = {ws["status"].workspace_path for ws in self._workspaces.values()}
        
        if not self.config.base_dir.exists():
            return 0
        
        for item in self.config.base_dir.iterdir():
            if item.is_dir() and item not in tracked_paths:
                try:
                    await self._delete_workspace(item)
                    cleaned += 1
                    logger.info("workspace_orphan_cleanup", path=item)
                except Exception as e:
                    logger.error("workspace_orphan_cleanup_failed", path=item, error=str(e))
        
        return cleaned
    
    async def start_cleanup_loop(self) -> None:
        """Start background cleanup loop."""
        if self._cleanup_task is not None:
            return
        
        async def cleanup_loop():
            while True:
                try:
                    await asyncio.sleep(self.config.cleanup_interval_seconds)
                    await self.cleanup_abandoned_workspaces()
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.error("cleanup_loop_error", error=str(e))
        
        self._cleanup_task = asyncio.create_task(cleanup_loop())
        logger.info("cleanup_loop_started")
    
    async def stop_cleanup_loop(self) -> None:
        """Stop background cleanup loop."""
        if self._cleanup_task is None:
            return
        
        self._cleanup_task.cancel()
        try:
            await self._cleanup_task
        except asyncio.CancelledError:
            pass
        finally:
            self._cleanup_task = None
            logger.info("cleanup_loop_stopped")
    
    @staticmethod
    async def _measure_disk_usage(path: Path) -> int:
        """Measure total disk usage of a directory."""
        if not path.exists():
            return 0
        
        total = 0
        try:
            for entry in path.rglob("*"):
                if entry.is_file():
                    total += entry.stat().st_size
        except Exception as e:
            logger.warning("disk_usage_measurement_failed", path=path, error=str(e))
        
        return total
    
    @staticmethod
    async def _delete_workspace(path: Path) -> None:
        """Safely delete a workspace directory."""
        if path.exists():
            # Remove read-only flag on Windows
            def on_error(func, path_str, exc_info):
                import stat
                if not Path(path_str).stat().st_mode & stat.S_IWRITE:
                    Path(path_str).chmod(Path(path_str).stat().st_mode | stat.S_IWRITE)
                    func(path_str)
                else:
                    raise exc_info[1]
            
            shutil.rmtree(path, onerror=on_error)


# Global workspace manager instance
_workspace_manager: WorkspaceManager | None = None


def get_workspace_manager(config: WorkspaceConfig | None = None) -> WorkspaceManager:
    """Get or create global workspace manager."""
    global _workspace_manager
    if _workspace_manager is None:
        _workspace_manager = WorkspaceManager(config)
    return _workspace_manager


_SAFE_SEGMENT_RE = None


def _validate_segment(value: str, label: str) -> str:
    import re

    global _SAFE_SEGMENT_RE
    if _SAFE_SEGMENT_RE is None:
        _SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
    if not value or value in (".", "..") or not _SAFE_SEGMENT_RE.fullmatch(value):
        raise ValueError(f"Unsafe workspace {label}: {value!r}")
    return value


def directory_size_bytes(root: Path) -> int:
    """Measure regular files inside ``root`` without following symlinks."""
    import os

    if not root.exists():
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not (base / d).is_symlink()]
        for filename in filenames:
            target = base / filename
            try:
                if target.is_symlink():
                    continue
                stat = target.lstat()
            except OSError:
                continue
            if target.is_file():
                total += stat.st_size
    return total


@dataclass(frozen=True)
class WorkspaceCleanupReport:
    removed_paths: list[str]
    skipped_active: list[str]
    freed_bytes: int


class EphemeralWorkspaceManager:
    """Job-scoped temporary directory helper with quota, cleanup, and stale sweep."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        from prism.config import get_settings

        settings = get_settings()
        self.base_dir = Path(base_dir or getattr(settings, "workspace_dir", "./data/workspaces")).resolve()
        self.max_disk_bytes = getattr(settings, "workspace_max_disk_mb", 2048) * 1024 * 1024
        self.ttl_seconds = getattr(settings, "workspace_ttl_seconds", 3600)

    def workspace_path(self, repo_id: str, job_id: str) -> Path:
        safe_repo = _validate_segment(repo_id, "repository id")
        safe_job = _validate_segment(job_id, "job id")
        candidate = (self.base_dir / safe_repo / safe_job).resolve()
        if self.base_dir not in candidate.parents:
            raise ValueError("Workspace path escapes workspace root")
        return candidate

    def create(self, repo_id: str, job_id: str) -> Path:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        used = directory_size_bytes(self.base_dir)
        if used >= self.max_disk_bytes:
            raise RuntimeError(f"Workspace storage limit exceeded ({used} >= {self.max_disk_bytes})")
        path = self.workspace_path(repo_id, job_id)
        if path.exists():
            shutil.rmtree(path, ignore_errors=False)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def cleanup_job(self, repo_id: str, job_id: str) -> int:
        path = self.workspace_path(repo_id, job_id)
        if not path.exists():
            return 0
        freed = directory_size_bytes(path)
        shutil.rmtree(path, ignore_errors=True)
        try:
            if path.parent.exists() and not any(path.parent.iterdir()):
                path.parent.rmdir()
        except OSError:
            pass
        return freed

    def cleanup_repository(self, repo_id: str) -> int:
        safe_repo = _validate_segment(repo_id, "repository id")
        repo_root = (self.base_dir / safe_repo).resolve()
        if not repo_root.exists():
            return 0
        if self.base_dir not in repo_root.parents:
            raise ValueError("Repository workspace path escapes workspace root")
        freed = directory_size_bytes(repo_root)
        shutil.rmtree(repo_root, ignore_errors=True)
        return freed

    def cleanup_stale(
        self,
        *,
        active_job_ids: set[str] | None = None,
        max_age_seconds: int | None = None,
    ) -> WorkspaceCleanupReport:
        import time

        active = set(active_job_ids or ())
        cutoff = time.time() - (self.ttl_seconds if max_age_seconds is None else max_age_seconds)
        removed: list[str] = []
        skipped: list[str] = []
        freed = 0

        if not self.base_dir.exists():
            return WorkspaceCleanupReport(removed_paths=[], skipped_active=[], freed_bytes=0)

        for repo_dir in list(self.base_dir.iterdir()):
            if repo_dir.is_symlink() or not repo_dir.is_dir():
                continue
            for job_dir in list(repo_dir.iterdir()):
                if job_dir.is_symlink() or not job_dir.is_dir():
                    continue
                if job_dir.name in active:
                    skipped.append(str(job_dir))
                    continue
                try:
                    mtime = job_dir.lstat().st_mtime
                except OSError:
                    continue
                if mtime <= cutoff:
                    size = directory_size_bytes(job_dir)
                    shutil.rmtree(job_dir, ignore_errors=True)
                    removed.append(str(job_dir))
                    freed += size
            try:
                if not any(repo_dir.iterdir()):
                    repo_dir.rmdir()
            except OSError:
                pass

        return WorkspaceCleanupReport(removed_paths=removed, skipped_active=skipped, freed_bytes=freed)

    def clear_all(self) -> int:
        if not self.base_dir.exists():
            return 0
        freed = directory_size_bytes(self.base_dir)
        shutil.rmtree(self.base_dir, ignore_errors=True)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        return freed

