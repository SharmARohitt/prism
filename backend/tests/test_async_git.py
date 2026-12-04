"""Tests for async git operations (Phase 2 optimization).

Verifies that async git commands work correctly and can be executed in parallel.
"""

import asyncio
import tempfile
from pathlib import Path

import pytest

from prism.core.async_git import (
    git_command,
    parallel_git_commands,
)


@pytest.mark.asyncio
async def test_git_command_basic():
    """Test basic git command execution."""
    # Test with a simple, universally available git command
    output = await git_command("--version")
    assert "git version" in output


@pytest.mark.asyncio
async def test_git_command_with_cwd():
    """Test git command with working directory."""
    with tempfile.TemporaryDirectory() as tmpdir:
        repo_path = Path(tmpdir) / "test-repo"
        repo_path.mkdir()

        # Initialize a git repo
        await git_command("init", cwd=str(repo_path))

        # Verify it worked
        output = await git_command("rev-parse", "--git-dir", cwd=str(repo_path))
        assert ".git" in output or output == ".git"


@pytest.mark.asyncio
async def test_git_command_invalid_args():
    """Test that invalid git commands raise errors."""
    with pytest.raises(RuntimeError):
        await git_command("invalid-subcommand-that-does-not-exist")


@pytest.mark.asyncio
async def test_parallel_git_commands():
    """Test parallel execution of multiple git commands."""
    # Execute the same simple command 3 times in parallel
    commands = [
        ("--version", {}),
        ("--version", {}),
        ("--version", {}),
    ]

    results = await parallel_git_commands(commands, max_concurrent=2)

    # All should succeed
    assert len(results) == 3
    assert all("git version" in r for r in results)
