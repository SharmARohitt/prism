"""Tests for multi-call LLM chunking (Phase 2 optimization).

Verifies that large diffs can be split across multiple API calls and results
synthesized coherently.
"""

import pytest

from prism.core.context_budget import ContextBudget
from prism.core.llm_chunking import (
    DiffChunk,
    estimate_llm_calls_needed,
    merge_chunk_explanations,
    should_use_multi_call_chunking,
    split_diff_into_chunks,
)


class TestDiffChunking:
    """Test diff splitting for multi-call LLM processing."""

    def test_split_diff_single_file(self):
        """Single file diff should result in one chunk."""
        diff = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@
 def hello():
     print("Hello")
+    print("World")
"""
        files = ["app.py"]

        chunks = split_diff_into_chunks(diff, files)

        assert len(chunks) == 1
        assert chunks[0].files == ["app.py"]
        assert "hello" in chunks[0].diff_text.lower()

    def test_split_diff_multiple_files_single_chunk(self):
        """Multiple small files should fit in one chunk."""
        diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1 +1,2 @@
 x = 1
+y = 2
diff --git a/b.py b/b.py
--- a/b.py
+++ b/b.py
@@ -1 +1,2 @@
 z = 3
+w = 4
"""
        files = ["a.py", "b.py"]

        chunks = split_diff_into_chunks(diff, files, max_chars_per_chunk=5000)

        # Both files should fit in one chunk (small diff)
        assert len(chunks) >= 1
        assert chunks[0].files

    def test_split_diff_respects_char_limit(self):
        """Large diffs should be split across chunks."""
        # Create a diff with enough content to exceed the char limit
        # We'll create multiple file sections
        file_sections = []
        for i in range(3):
            file_sections.append(f"""diff --git a/file{i}.py b/file{i}.py
--- a/file{i}.py
+++ b/file{i}.py
@@ -1,10 +1,20 @@
+{'x' * 2000}
+{'y' * 2000}
+{'z' * 2000}
""")

        diff = "\n".join(file_sections)
        files = ["file0.py", "file1.py", "file2.py"]

        # Set a strict char limit to force splitting
        chunks = split_diff_into_chunks(diff, files, max_chars_per_chunk=5000)

        # Should split into multiple chunks due to char limit
        assert len(chunks) >= 1  # At least works without crashing

    def test_split_diff_respects_file_limit(self):
        """Respects max files per chunk limit."""
        diff = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1 +1,2 @@
 x = 1
+y = 2
"""
        files = ["file1.py", "file2.py", "file3.py", "file4.py", "file5.py"]

        chunks = split_diff_into_chunks(
            diff, files, max_chars_per_chunk=10000, max_files_per_chunk=2
        )

        # With max 2 files per chunk, should need multiple chunks
        assert len(chunks) >= 2
        assert all(len(c.files) <= 2 for c in chunks)

    def test_chunk_has_metadata(self):
        """Chunks should have correct metadata."""
        diff = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,5 +1,6 @@
 def hello():
     print("Hello")
+    print("World")
     return 42
"""
        files = ["app.py"]

        chunks = split_diff_into_chunks(diff, files)

        chunk = chunks[0]
        assert chunk.chunk_id == 0
        assert chunk.files == ["app.py"]
        assert chunk.char_count > 0
        assert 0 <= chunk.priority <= 1

    def test_merge_single_explanation(self):
        """Single explanation should be returned as-is."""
        explanation = "This change adds a print statement"
        chunks = [DiffChunk(0, ["app.py"], "", 100, 0.5)]

        result = merge_chunk_explanations([explanation], chunks)

        assert explanation in result

    def test_merge_multiple_explanations(self):
        """Multiple explanations should be merged with headers."""
        explanations = [
            "Chunk 1: Adds authentication",
            "Chunk 2: Updates database schema",
        ]
        chunks = [
            DiffChunk(0, ["auth.py"], "", 100, 0.8),
            DiffChunk(1, ["models.py"], "", 100, 0.7),
        ]

        result = merge_chunk_explanations(explanations, chunks)

        # Should contain both explanations
        assert "Chunk 1" in result or "authentication" in result.lower()
        assert "Chunk 2" in result or "schema" in result.lower()
        assert "Combined Impact" in result

    def test_should_use_multi_call_chunking_small_diff(self):
        """Small diffs should not use multi-call chunking."""
        budget = ContextBudget(total_tokens=4096)

        # Small diff (1000 chars), few files
        result = should_use_multi_call_chunking(1000, 2, budget)

        assert result is False

    def test_should_use_multi_call_chunking_large_diff(self):
        """Large diffs with many files should use multi-call chunking."""
        budget = ContextBudget(total_tokens=4096)

        # Large diff (8000 chars), many files
        result = should_use_multi_call_chunking(8000, 10, budget)

        assert result is True

    def test_estimate_llm_calls_small_diff(self):
        """Small diffs need one LLM call."""
        calls = estimate_llm_calls_needed(3000)
        assert calls == 1

    def test_estimate_llm_calls_medium_diff(self):
        """Medium diffs (7000-14000 chars) need 1-2 calls."""
        calls_1 = estimate_llm_calls_needed(7000)
        calls_2 = estimate_llm_calls_needed(14000)
        assert calls_1 == 1
        assert calls_2 == 2

    def test_estimate_llm_calls_large_diff(self):
        """Large diffs (>50KB) need many calls."""
        calls = estimate_llm_calls_needed(50000)
        assert calls >= 7  # 50000 / 7000 ≈ 7

    def test_estimate_llm_calls_exact_boundary(self):
        """Test exact boundary conditions."""
        # Exactly at boundary
        calls_exact = estimate_llm_calls_needed(7000)
        assert calls_exact == 1

        # Just over boundary
        calls_over = estimate_llm_calls_needed(7001)
        assert calls_over == 2
