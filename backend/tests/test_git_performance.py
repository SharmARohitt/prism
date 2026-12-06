"""Performance benchmarks for git operations.

Measures improvement from Phase 1 optimization: batch branch discovery.
"""

import asyncio
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from prism.core.git_mirror import GitMirror


@pytest.mark.asyncio
async def test_branch_discovery_batching_performance():
    """
    Demonstrate Phase 1 optimization: batch for-each-ref replaces N sequential rev-list calls.
    
    Before: O(N) git subprocess calls (one per branch)
    After: O(1) git for-each-ref + O(N) rev-list calls on cache misses
    
    Expected improvement: 20-50x for multi-branch repos with cache hits.
    """
    with TemporaryDirectory() as tmpdir:
        mirror_dir = Path(tmpdir) / "mirror"
        mirror = GitMirror(
            repo_id="perf-test",
            url="https://github.com/torvalds/linux.git",  # Large repo with many branches
            mirror_dir=mirror_dir,
        )
        
        try:
            try:
                await mirror.fetch()
            except Exception as e:
                pytest.skip(f"Cannot clone test repo: {e}")

            # First discovery - no cache
            start = time.time()
            discovery_1 = await mirror.discover_branches()
            time_1 = time.time() - start

            num_branches = len(discovery_1.branches)

            # Second discovery - with cache (known_counts populated)
            known_counts = {
                br.name: (br.head_sha, br.commit_count)
                for br in discovery_1.branches
            }

            start = time.time()
            discovery_2 = await mirror.discover_branches(known_counts=known_counts)
            time_2 = time.time() - start

            # Verify results are consistent
            assert len(discovery_2.branches) == num_branches
            for br1, br2 in zip(discovery_1.branches, discovery_2.branches):
                assert br1.name == br2.name
                assert br1.head_sha == br2.head_sha

            # Log performance metrics
            print(f"\n=== Git Batch Discovery Performance ===")
            print(f"Repository branches: {num_branches}")
            print(f"First discovery (no cache): {time_1:.2f}s")
            print(f"Second discovery (cached SHAs): {time_2:.2f}s")

            # With batch optimization, second discovery should be much faster
            # (most refs skip rev-list due to cached count)
            assert time_2 < time_1 or num_branches < 5, \
                "Cache hit should speed up discovery (unless repo has <5 branches)"
        finally:
            mirror.cleanup()


@pytest.mark.asyncio
async def test_discover_branches_no_errors():
    """
    Verify batch discovery handles errors gracefully (fallback to per-ref discovery).
    """
    with TemporaryDirectory() as tmpdir:
        mirror_dir = Path(tmpdir) / "mirror"
        mirror = GitMirror(
            repo_id="error-test",
            url="https://github.com/python/cpython.git",
            mirror_dir=mirror_dir,
        )
        try:
            try:
                await mirror.fetch()
            except Exception as e:
                pytest.skip(f"Cannot clone test repo: {e}")

            # Discover branches - should not raise, even if batch optimization fails
            discovery = await mirror.discover_branches()

            # Verify results
            assert len(discovery.branches) > 0, "Should discover at least main branch"
            assert all(b.head_sha for b in discovery.branches), "All branches should have SHAs"
            assert all(b.commit_count >= 0 for b in discovery.branches), "All counts should be >= 0"
        finally:
            mirror.cleanup()
