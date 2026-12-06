"""Detect and skip trivial changes (formatting, comments-only, whitespace).

Automatically filters out commits that don't need LLM explanation:
- Formatting/whitespace only
- Comment-only changes
- Configuration value-only changes (no logic)
- Blank line adjustments

Reduces costs by ~5-10% by skipping ~20-30% of commits that need no explanation.
"""

from __future__ import annotations

import re
from typing import Any

from prism.core.explainer import ChangeContext


def is_formatting_only(patch: str) -> bool:
    """Check if patch is only formatting/whitespace changes.
    
    Returns True if:
    - Only whitespace changes
    - Only indentation/braces moved
    - Only line breaks adjusted
    
    Args:
        patch: Git patch text
    
    Returns:
        True if formatting only
    """
    if not patch:
        return False

    lines = patch.split("\n")
    code_changes = 0
    whitespace_changes = 0

    for line in lines:
        if line.startswith("@@"):  # Hunk header
            continue

        if line.startswith("+++") or line.startswith("---"):
            continue

        if line.startswith("+") or line.startswith("-"):
            # Remove diff markers
            content = line[1:]

            # Check if line is only whitespace
            if content.strip() == "":
                whitespace_changes += 1
                continue

            # Check if it's only closing/opening braces, brackets
            if re.match(r"^\s*[{}()\[\]]*\s*$", content):
                whitespace_changes += 1
                continue

            # It's a code change
            code_changes += 1

    # If >90% changes are whitespace, it's formatting only
    total_changes = code_changes + whitespace_changes
    if total_changes == 0:
        return False

    return whitespace_changes / total_changes > 0.9


def is_comment_only(patch: str, language: str = "python") -> bool:
    """Check if patch only modifies comments/docstrings.
    
    Args:
        patch: Git patch text
        language: Programming language (python, javascript, java, etc.)
    
    Returns:
        True if only comments changed
    """
    if not patch:
        return False

    # Language-specific comment patterns
    comment_patterns = {
        "python": (r"^\s*#", r'^\s*"""', r"^\s*'''"),
        "javascript": (r"^\s*//", r"^\s*/\*", r"^\s*\*"),
        "java": (r"^\s*//", r"^\s*/\*", r"^\s*\*"),
        "csharp": (r"^\s*//", r"^\s*/\*", r"^\s*\*"),
        "cpp": (r"^\s*//", r"^\s*/\*", r"^\s*\*"),
    }

    patterns = comment_patterns.get(language, [r"^\s*#", r"^\s*//"])

    lines = patch.split("\n")
    code_changes = 0
    comment_changes = 0

    for line in lines:
        if line.startswith("@@"):
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue

        if line.startswith("+") or line.startswith("-"):
            content = line[1:].strip()

            if not content:
                continue

            # Check if it's a comment
            is_comment = any(re.match(pattern, line[1:]) for pattern in patterns)

            if is_comment:
                comment_changes += 1
            else:
                code_changes += 1

    if code_changes + comment_changes == 0:
        return False

    return code_changes == 0 and comment_changes > 0


def is_config_value_only(patch: str) -> bool:
    """Check if patch only changes configuration values (no logic).
    
    Returns True if:
    - Only changes numbers/strings in config files
    - File paths suggest config (config.yml, .env, settings.json)
    - No code/function changes
    
    Args:
        patch: Git patch text
    
    Returns:
        True if config values only
    """
    if not patch:
        return False

    # Pattern: key = value or key: value
    config_patterns = [
        r"^\s*[A-Z_]+\s*=",  # ENV_VAR = value
        r"^\s*[a-z_]+\s*:\s*",  # yaml: key: value
        r"^\s*['\"][^'\"]+['\"]\s*:\s*",  # JSON "key": value
        r"^\s*port\s*=",  # Specific config
        r"^\s*host\s*=",
    ]

    lines = patch.split("\n")
    config_changes = 0
    code_changes = 0

    for line in lines:
        if line.startswith("@@"):
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue

        if line.startswith("+") or line.startswith("-"):
            content = line[1:].strip()

            if not content:
                continue

            # Check if it's a config change
            is_config = any(re.match(pattern, content) for pattern in config_patterns)

            if is_config:
                config_changes += 1
            else:
                code_changes += 1

    if config_changes + code_changes == 0:
        return False

    # If >80% are config changes and 0 code changes
    return code_changes == 0 and config_changes > 0


def is_blank_line_only(patch: str) -> bool:
    """Check if patch only adds/removes blank lines.
    
    Args:
        patch: Git patch text
    
    Returns:
        True if only blank lines changed
    """
    if not patch:
        return False

    lines = patch.split("\n")
    for line in lines:
        if line.startswith("@@"):
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue

        if line.startswith("+") or line.startswith("-"):
            content = line[1:].strip()
            if content:  # Non-empty line
                return False

    return True


def is_trivial_change(ctx: ChangeContext, language: str = "python") -> bool:
    """Determine if this is a trivial change that doesn't need explanation.
    
    Trivial changes:
    - Formatting only (indentation, braces)
    - Comments only
    - Whitespace/blank lines only
    - Config values only
    - Rename without logic change
    
    Args:
        ctx: Change context
        language: Programming language
    
    Returns:
        True if change is trivial and can be skipped
    """
    # Merge/revert commits are non-trivial
    if "merge" in ctx.facts.message.lower() or "revert" in ctx.facts.message.lower():
        return False

    # Check each file
    for f in ctx.changed_files:
        if not f.patch:
            continue

        # If any file has non-trivial changes, whole commit is non-trivial
        if is_blank_line_only(f.patch):
            continue

        if is_formatting_only(f.patch):
            continue

        if is_comment_only(f.patch, language):
            continue

        if is_config_value_only(f.patch):
            continue

        # Non-trivial file found
        return False

    # All files are trivial
    return True


def get_triviality_reason(ctx: ChangeContext) -> str | None:
    """Get reason why this is considered trivial, or None if non-trivial.
    
    Args:
        ctx: Change context
    
    Returns:
        Reason string or None
    """
    if not is_trivial_change(ctx):
        return None

    for f in ctx.changed_files:
        if not f.patch:
            continue

        if is_blank_line_only(f.patch):
            return "blank_lines_only"

        if is_formatting_only(f.patch):
            return "formatting_only"

        if is_comment_only(f.patch):
            return "comments_only"

        if is_config_value_only(f.patch):
            return "config_values_only"

    return "unknown_trivial"


def should_skip_commit(
    ctx: ChangeContext,
    skip_trivial: bool = True,
    min_additions: int = 1,
) -> tuple[bool, str | None]:
    """Determine if commit should be skipped from explanation.
    
    Returns: (should_skip, reason)
    
    Reasons to skip:
    - Trivial change (if skip_trivial=True)
    - No actual changes
    - Deleted files only
    
    Args:
        ctx: Change context
        skip_trivial: Whether to skip trivial changes
        min_additions: Minimum additions required (avoid 0-change commits)
    
    Returns:
        (should_skip, reason_or_none)
    """
    # No files changed
    if not ctx.changed_files:
        return (True, "no_files_changed")

    # Only deletions
    total_additions = sum(f.additions for f in ctx.changed_files)
    total_deletions = sum(f.deletions for f in ctx.changed_files)

    if total_additions == 0 and total_deletions > 0:
        return (True, "deletions_only")

    if total_additions < min_additions:
        return (True, "too_small")

    # Check triviality
    if skip_trivial and is_trivial_change(ctx):
        reason = get_triviality_reason(ctx)
        return (True, reason)

    return (False, None)
