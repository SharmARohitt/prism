"""Multi-call LLM chunking for large diffs.

Phase 2 optimization: Split large diffs across multiple LLM API calls to maximize
context budget utilization. Gather explanations for each chunk and synthesize into
a cohesive final explanation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from prism.core.context_budget import ContextBudget, should_include_file


@dataclass
class DiffChunk:
    """A chunk of a diff to be explained separately."""

    chunk_id: int  # Chunk number (1, 2, 3, ...)
    files: list[str]  # File paths in this chunk
    diff_text: str  # Actual diff content
    char_count: int  # Character count
    priority: float  # Average priority of files (0-1)


def split_diff_into_chunks(
    diff_text: str,
    file_paths: list[str],
    max_chars_per_chunk: int = 7000,
    max_files_per_chunk: int = 10,
) -> list[DiffChunk]:
    """Split a large diff into smaller chunks for multi-call LLM processing.

    Args:
        diff_text: Unified diff output
        file_paths: List of files in the diff (in priority order)
        max_chars_per_chunk: Max characters per chunk
        max_files_per_chunk: Max files per chunk

    Returns:
        List of DiffChunk objects, each suitable for one LLM call
    """
    chunks: list[DiffChunk] = []
    current_chunk_id = 0
    current_files: list[str] = []
    current_lines: list[str] = []
    current_chars = 0

    # Parse diff into sections by file
    file_sections: dict[str, list[str]] = {}
    current_file = None
    current_section: list[str] = []

    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            # New file section
            if current_file and current_section:
                file_sections[current_file] = current_section
            current_file = None
            current_section = [line]
        elif line.startswith("--- a/") or line.startswith("+++ b/"):
            # Extract file path
            if line.startswith("--- a/"):
                current_file = line[6:]  # Remove "--- a/"
            current_section.append(line)
        else:
            if current_section:
                current_section.append(line)

    if current_file and current_section:
        file_sections[current_file] = current_section

    # Group file sections into chunks respecting limits
    for file_path in file_paths:
        section_lines = file_sections.get(file_path, [])
        section_chars = sum(len(line) for line in section_lines)

        # Check if adding this file would exceed limits
        would_exceed_char_limit = (current_chars + section_chars) > max_chars_per_chunk
        would_exceed_file_limit = len(current_files) >= max_files_per_chunk

        if current_files and (would_exceed_char_limit or would_exceed_file_limit):
            # Save current chunk and start new one
            chunk_text = "\n".join(current_lines)
            avg_priority = sum(1.0 for _ in current_files) / len(current_files)  # Simplified
            chunks.append(
                DiffChunk(
                    chunk_id=current_chunk_id,
                    files=current_files,
                    diff_text=chunk_text,
                    char_count=current_chars,
                    priority=avg_priority,
                )
            )
            current_chunk_id += 1
            current_files = []
            current_lines = []
            current_chars = 0

        # Add file to current chunk
        current_files.append(file_path)
        current_lines.extend(section_lines)
        current_chars += section_chars

    # Save final chunk if non-empty
    if current_files:
        chunk_text = "\n".join(current_lines)
        avg_priority = sum(1.0 for _ in current_files) / len(current_files)
        chunks.append(
            DiffChunk(
                chunk_id=current_chunk_id,
                files=current_files,
                diff_text=chunk_text,
                char_count=current_chars,
                priority=avg_priority,
            )
        )

    return chunks


def merge_chunk_explanations(
    explanations: list[str],
    chunk_metadata: list[DiffChunk],
) -> str:
    """Merge multiple chunk explanations into a cohesive summary.

    Args:
        explanations: List of LLM explanations (one per chunk)
        chunk_metadata: List of DiffChunk objects (metadata about each chunk)

    Returns:
        Merged explanation
    """
    if len(explanations) == 1:
        # Single chunk, return as-is
        return explanations[0]

    # Multi-chunk: synthesize into overview
    merged = "# Multi-Chunk Analysis\n\n"

    # Add per-chunk summaries
    for i, (explanation, metadata) in enumerate(zip(explanations, chunk_metadata)):
        merged += f"## Chunk {i + 1}: {', '.join(metadata.files[:3])}"
        if len(metadata.files) > 3:
            merged += f" (and {len(metadata.files) - 3} more)"
        merged += f"\n{explanation}\n\n"

    # Add cross-chunk analysis
    merged += "## Combined Impact\n"
    all_files = set()
    for metadata in chunk_metadata:
        all_files.update(metadata.files)
    merged += (
        f"This diff affects {len(all_files)} files. "
        f"Security impact: Review auth and crypto changes first. "
        f"See individual chunks above for details.\n"
    )

    return merged


def should_use_multi_call_chunking(
    diff_char_count: int,
    file_count: int,
    context_budget: ContextBudget,
) -> bool:
    """Determine if a diff should use multi-call chunking.

    Args:
        diff_char_count: Total diff character count
        file_count: Number of files in diff
        context_budget: LLM context budget

    Returns:
        True if multi-call chunking would be beneficial
    """
    # Use multi-call if:
    # 1. Diff is larger than 50% of available budget (can't fit in one call)
    # 2. File count is large (many independent changes)

    available_budget = context_budget.available_for_evidence
    patch_budget = context_budget.allocate_patch(priority=1.0)

    # If diff uses >70% of patch budget and there are multiple files,
    # chunking might help
    would_overflow = diff_char_count > (patch_budget * 0.7)
    multiple_files = file_count > 3

    return would_overflow and multiple_files


def estimate_llm_calls_needed(
    diff_char_count: int,
    max_chars_per_call: int = 7000,
) -> int:
    """Estimate number of LLM API calls needed for a diff.

    Args:
        diff_char_count: Total diff size
        max_chars_per_call: Max chars per LLM call

    Returns:
        Estimated number of API calls
    """
    return max(1, (diff_char_count + max_chars_per_call - 1) // max_chars_per_call)
