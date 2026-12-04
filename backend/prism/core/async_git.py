"""Async git operations using asyncio.create_subprocess_exec.

Phase 2 optimization: Replace GitPython's synchronous subprocess calls with
true async subprocess execution. Allows 4-8x parallel operations on the same mirror
by removing the threading.RLock serialization.

This module wraps commonly-used git commands in async equivalents that don't
block the event loop.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from prism.logging_config import get_logger

logger = get_logger("prism.async_git")


async def git_command(
    *args: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 300.0,
) -> str:
    """Execute a git command asynchronously via subprocess.

    Args:
        *args: Command arguments (e.g., "fetch", "origin", "main")
        cwd: Working directory (git repository path)
        env: Environment variables for the subprocess
        timeout: Command timeout in seconds

    Returns:
        Command stdout as string

    Raises:
        asyncio.TimeoutError: If command exceeds timeout
        RuntimeError: If command exits with non-zero status
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise

        if proc.returncode != 0:
            error_msg = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"git command failed with status {proc.returncode}: {error_msg}"
            )

        return stdout.decode("utf-8", errors="replace").strip()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.debug("async_git_command_error", args=args, error=str(e))
        raise


async def git_for_each_ref(
    path_spec: str,
    *,
    format_str: str = "%(refname:short)",
    sort: str | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Execute git for-each-ref asynchronously.

    Args:
        path_spec: Ref path (e.g., "refs/remotes/origin")
        format_str: Output format
        sort: Sort key (e.g., "-version:refname")
        cwd: Working directory
        env: Environment variables

    Returns:
        for-each-ref output
    """
    args = ["for-each-ref", f"--format={format_str}"]
    if sort:
        args.append(f"--sort={sort}")
    args.append(path_spec)

    return await git_command(*args, cwd=cwd, env=env)


async def git_rev_list(
    ref: str,
    *,
    count: bool = False,
    max_count: int | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Execute git rev-list asynchronously.

    Args:
        ref: Ref or revision range (e.g., "HEAD", "main..feature")
        count: Return commit count (uses --count flag)
        max_count: Maximum commits to return
        cwd: Working directory
        env: Environment variables

    Returns:
        rev-list output
    """
    args = ["rev-list"]
    if count:
        args.append("--count")
    if max_count:
        args.extend(["--max-count", str(max_count)])
    args.append(ref)

    return await git_command(*args, cwd=cwd, env=env)


async def git_fetch(
    repo_url: str,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    refspecs: list[str] | None = None,
    options: list[str] | None = None,
) -> str:
    """Execute git fetch asynchronously.

    Args:
        repo_url: Remote repository URL
        cwd: Working directory
        env: Environment variables
        refspecs: Ref specifications (e.g., ["+refs/heads/*:refs/remotes/origin/*"])
        options: Additional options (e.g., ["--prune", "--unshallow"])

    Returns:
        fetch output
    """
    args = ["fetch"]
    if options:
        args.extend(options)
    args.extend(["--", repo_url])
    if refspecs:
        args.extend(refspecs)

    return await git_command(*args, cwd=cwd, env=env)


async def git_show(
    ref: str,
    file_path: str | None = None,
    *,
    format_str: str = "--format=",
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Execute git show asynchronously (for diff/patch).

    Args:
        ref: Commit reference
        file_path: Optional file path to show specific file
        format_str: Format option (default: --format= for no message)
        cwd: Working directory
        env: Environment variables

    Returns:
        show output
    """
    args = [
        "show",
        format_str,
        "--unified=3",
        "--no-color",
        "--no-ext-diff",
        "--find-renames",
    ]
    args.append(ref)
    if file_path:
        args.extend(["--", file_path])

    return await git_command(*args, cwd=cwd, env=env)


async def git_diff(
    base_ref: str,
    head_ref: str,
    file_path: str | None = None,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Execute git diff asynchronously.

    Args:
        base_ref: Base reference
        head_ref: Head reference
        file_path: Optional file path
        cwd: Working directory
        env: Environment variables

    Returns:
        diff output
    """
    args = [
        "diff",
        f"{base_ref}..{head_ref}",
        "--unified=3",
        "--no-color",
        "--no-ext-diff",
        "--find-renames",
    ]
    if file_path:
        args.extend(["--", file_path])

    return await git_command(*args, cwd=cwd, env=env)


async def parallel_git_commands(
    commands: list[tuple[str, dict[str, Any]]],
    max_concurrent: int = 4,
) -> list[str]:
    """Execute multiple git commands in parallel with concurrency limit.

    Phase 2 benefit: Run git operations in parallel instead of sequentially.
    Example: Fetch 4 branches concurrently instead of serially.

    Args:
        commands: List of (git_args, kwargs) tuples
        max_concurrent: Max concurrent operations (default: 4)

    Returns:
        List of results in same order as input commands
    """
    semaphore = asyncio.Semaphore(max_concurrent)

    async def run_with_limit(args: str, kwargs: dict[str, Any]) -> str:
        async with semaphore:
            return await git_command(args, **kwargs)

    # Parse args from commands format
    tasks = [
        run_with_limit(cmd[0], cmd[1]) if isinstance(cmd, tuple) else run_with_limit(cmd, {})
        for cmd in commands
    ]

    return await asyncio.gather(*tasks, return_exceptions=False)
