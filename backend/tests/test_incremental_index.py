"""Tests for incremental code indexing via content-hash tracking (Phase 2).

Verifies that files with unchanged content can be skipped from re-parsing.
"""

import pytest

from prism.core.incremental_index import batch_files_by_reindexing_need


class TestIncrementalIndexing:
    """Test incremental indexing by content hash."""

    def test_batch_files_all_unchanged(self):
        """Files with matching content hashes should be reused."""
        files = [
            ("src/app.py", "abc123"),
            ("src/utils.py", "def456"),
            ("tests/test_app.py", "ghi789"),
        ]
        cached_hashes = {
            "src/app.py": "abc123",
            "src/utils.py": "def456",
            "tests/test_app.py": "ghi789",
        }

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        assert to_reindex == []
        assert to_reuse == ["src/app.py", "src/utils.py", "tests/test_app.py"]

    def test_batch_files_all_changed(self):
        """Files with different content hashes should be reindexed."""
        files = [
            ("src/app.py", "new_hash_1"),
            ("src/utils.py", "new_hash_2"),
            ("tests/test_app.py", "new_hash_3"),
        ]
        cached_hashes = {
            "src/app.py": "old_hash_1",
            "src/utils.py": "old_hash_2",
            "tests/test_app.py": "old_hash_3",
        }

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        assert to_reindex == ["src/app.py", "src/utils.py", "tests/test_app.py"]
        assert to_reuse == []

    def test_batch_files_mixed(self):
        """Mix of changed and unchanged files should be partitioned correctly."""
        files = [
            ("src/app.py", "hash1"),
            ("src/utils.py", "hash2_new"),
            ("tests/test_app.py", "hash3"),
            ("src/new_file.py", "hash4"),
        ]
        cached_hashes = {
            "src/app.py": "hash1",  # Unchanged
            "src/utils.py": "hash2_old",  # Changed
            "tests/test_app.py": "hash3",  # Unchanged
            # src/new_file.py not in cache (new file)
        }

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        assert set(to_reindex) == {"src/utils.py", "src/new_file.py"}
        assert set(to_reuse) == {"src/app.py", "tests/test_app.py"}

    def test_batch_files_new_files_only(self):
        """New files not in cache should all be reindexed."""
        files = [
            ("src/feature_a.py", "hash_a"),
            ("src/feature_b.py", "hash_b"),
        ]
        cached_hashes = {}  # Empty cache

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        assert to_reindex == ["src/feature_a.py", "src/feature_b.py"]
        assert to_reuse == []

    def test_batch_files_preserves_order(self):
        """Order of results should match input order."""
        files = [
            ("z.py", "z1"),
            ("a.py", "a1"),
            ("m.py", "m1"),
        ]
        cached_hashes = {
            "z.py": "z1",  # Unchanged
            "a.py": "a_old",  # Changed
            "m.py": "m1",  # Unchanged
        }

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        # Order should be preserved from input
        assert to_reindex == ["a.py"]  # Only changed file
        assert to_reuse == ["z.py", "m.py"]  # Unchanged in order

    def test_batch_files_empty_input(self):
        """Empty input should return empty results."""
        files = []
        cached_hashes = {}

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        assert to_reindex == []
        assert to_reuse == []

    def test_batch_files_estimate_speedup(self):
        """Test performance benefit: large repo with mostly unchanged files."""
        # Simulate 1000-file repo where 95% are unchanged
        total_files = 1000
        changed_count = 50  # 5% changed
        unchanged_count = total_files - changed_count

        files = []
        cached_hashes = {}

        # Create files and cache hashes
        for i in range(total_files):
            file_path = f"src/module_{i}.py"
            hash_val = f"hash_{i}"
            files.append((file_path, hash_val))

            # Cache all hashes
            cached_hashes[file_path] = hash_val

        # Now "change" 50 files by updating their hashes in files but not cache
        for i in range(changed_count):
            file_path = f"src/module_{i}.py"
            # Update hash in files list (but not cache)
            files[i] = (file_path, f"hash_{i}_changed")

        to_reindex, to_reuse = batch_files_by_reindexing_need(files, cached_hashes)

        # Should have correct partitioning
        assert len(to_reindex) == changed_count
        assert len(to_reuse) == unchanged_count

        # Reuse count should be much higher than reindex
        reuse_ratio = len(to_reuse) / (len(to_reindex) + len(to_reuse))
        assert reuse_ratio == 0.95  # 95% reused
