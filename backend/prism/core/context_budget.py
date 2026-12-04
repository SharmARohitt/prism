"""LLM context budgeting and intelligent patch truncation.

Allocates token budget across diffs, evidence, and reasoning space to maximize
explanation quality within fixed context windows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class ContextBudget:
    """Token budget for a single commit explanation."""

    total_tokens: int = 4096
    system_prompt_tokens: int = 500  # Security-focused system prompt
    output_reserve_tokens: int = 1024  # Reserved for model output
    metadata_tokens: int = 200  # Fact headers, file lists, etc.

    @property
    def available_for_evidence(self) -> int:
        """Tokens available for diff + evidence after reserves."""
        return self.total_tokens - self.system_prompt_tokens - self.output_reserve_tokens - self.metadata_tokens

    def allocate_patch(self, priority: float = 1.0) -> int:
        """Allocate tokens for patch diff based on priority (0-1)."""
        # Allocate 60% of evidence budget for patch, weighted by priority
        patch_portion = int(self.available_for_evidence * 0.6 * priority)
        return max(1000, min(patch_portion, 7000))  # Min 1000, max 7000

    def allocate_evidence(self, priority: float = 1.0) -> int:
        """Allocate tokens for code evidence (symbols, relationships)."""
        # Allocate remaining 40% for evidence, weighted by priority
        evidence_portion = int(self.available_for_evidence * 0.4 * priority)
        return max(500, min(evidence_portion, 3000))  # Min 500, max 3000


def _file_priority(file_path: str, is_security_context: bool = False) -> float:
    """Score a file by relevance to code explanation.

    Returns 0-1 priority score (1.0 = high priority, 0.0 = skip).
    Security files are higher priority in security audit context.
    """
    path_lower = file_path.lower()

    # Skip low-value files
    low_value_patterns = [
        # Lockfiles
        "package-lock.json",
        "yarn.lock",
        "poetry.lock",
        "cargo.lock",
        "requirements.txt",

        # Minified / generated
        ".min.js",
        ".min.css",
        ".bundle.js",
        "dist/",
        "build/",
        ".generated",

        # Binary / media
        ".png",
        ".jpg",
        ".gif",
        ".svg",
        ".mp3",
        ".mp4",

        # Build output
        ".pyc",
        ".o",
        ".so",
        "node_modules/",
        "__pycache__",
    ]

    for pattern in low_value_patterns:
        if pattern in path_lower:
            return 0.0

    # High-value patterns (checked first, in priority order)
    high_value_patterns = [
        # Tests (check first, highest priority)
        ("test_", 0.8),
        ("_test.", 0.8),
        ("spec.", 0.8),
        ("test/", 0.8),
        ("tests/", 0.8),
        ("__tests__", 0.8),

        # Security-critical
        ("auth", 0.9 if is_security_context else 0.7),
        ("security", 0.9 if is_security_context else 0.7),
        ("crypto", 0.9 if is_security_context else 0.8),
        ("password", 0.9 if is_security_context else 0.8),
        ("secret", 0.9 if is_security_context else 0.8),
        ("token", 0.8 if is_security_context else 0.6),
        ("permission", 0.8),
        ("role", 0.7),

        # API / Routes
        ("api", 0.8),
        ("route", 0.8),
        ("controller", 0.7),
        ("handler", 0.7),
        ("endpoint", 0.8),

        # Core logic
        ("service", 0.8),
        ("manager", 0.7),
        ("processor", 0.7),
        ("worker", 0.7),
        ("engine", 0.7),
        ("core", 0.7),
        ("lib", 0.7),

        # Configuration
        ("config", 0.6),
        ("settings", 0.6),
        ("environment", 0.6),
    ]

    for pattern, score in high_value_patterns:
        if pattern in path_lower:
            return score

    # Default priority for unknown files (assume normal importance)
    return 0.5


def should_include_file(file_path: str, is_security_context: bool = False) -> bool:
    """Determine if a file should be included in the diff.

    Low-priority files are skipped to preserve token budget for high-value changes.
    """
    priority = _file_priority(file_path, is_security_context)
    # Skip files with priority < 0.1 (essentially: low_value_patterns)
    return priority >= 0.1


def rank_files_by_priority(
    file_paths: list[str],
    is_security_context: bool = False,
) -> list[tuple[str, float]]:
    """Rank files by relevance, highest first."""
    scored = [
        (path, _file_priority(path, is_security_context))
        for path in file_paths
    ]
    # Sort by priority descending
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored
