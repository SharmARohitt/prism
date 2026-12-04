"""Focused, version-aware code evidence for commit explanations."""

from __future__ import annotations

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.models import FileEntry, IndexStatus, IndexVersion, Relationship, Symbol


async def gather_index_evidence(
    session: AsyncSession,
    repository_id: str,
    commit_sha: str,
    changed_files: list[str],
    *,
    symbol_limit: int = 60,
    relationship_limit: int = 80,
) -> dict[str, Any]:
    """Return only code-model rows tied to this commit and its changed files."""
    paths = list(dict.fromkeys(changed_files))[:200]
    if not paths:
        return {}

    snapshot = (
        await session.execute(
            select(IndexVersion)
            .where(
                IndexVersion.repository_id == repository_id,
                IndexVersion.commit_sha == commit_sha,
                IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
            )
            .order_by(IndexVersion.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not snapshot:
        return {}

    file_rows = list((
        await session.execute(
            select(FileEntry)
            .where(
                FileEntry.index_version_id == snapshot.id,
                FileEntry.path.in_(paths),
            )
            .order_by(FileEntry.path)
        )
    ).scalars())
    file_by_id = {file.id: file for file in file_rows}
    if not file_by_id:
        return {
            "snapshot_sha": snapshot.commit_sha,
            "analyzer_version": snapshot.analyzer_version,
            "files": [],
            "symbols": [],
            "relationships": [],
            "tests": [],
            "manifest": {"changed_files": len(paths), "matched_files": 0},
        }

    # Phase 1 optimization: Eager load symbols with file entries in a single query
    # instead of separate Symbol query followed by in-memory file lookup (N+1 pattern).
    # Join Symbol → FileEntry to fetch both in one query, then associate inline.
    symbol_rows = list((
        await session.execute(
            select(Symbol, FileEntry)
            .join(FileEntry, Symbol.file_entry_id == FileEntry.id)
            .where(
                Symbol.index_version_id == snapshot.id,
                Symbol.file_entry_id.in_(file_by_id),
            )
            .order_by(Symbol.file_entry_id, Symbol.start_line)
            .limit(symbol_limit + 1)
        )
    ).all())
    relationship_rows = list((
        await session.execute(
            select(Relationship)
            .where(
                Relationship.index_version_id == snapshot.id,
                or_(
                    Relationship.source_file_path.in_(paths),
                    Relationship.target_file_path.in_(paths),
                ),
            )
            .order_by(Relationship.line_number, Relationship.id)
            .limit(relationship_limit + 1)
        )
    ).scalars())
    relationships_truncated = len(relationship_rows) > relationship_limit
    relationship_rows = relationship_rows[:relationship_limit]

    neighbor_paths: set[str] = set()
    if not relationships_truncated and len(relationship_rows) < relationship_limit:
        for relationship in relationship_rows:
            for path in (relationship.source_file_path, relationship.target_file_path):
                if path and path not in paths:
                    neighbor_paths.add(path)
        remaining = relationship_limit - len(relationship_rows)
        if neighbor_paths and remaining > 0:
            direct_ids = [relationship.id for relationship in relationship_rows]
            expanded = list((
                await session.execute(
                    select(Relationship)
                    .where(
                        Relationship.index_version_id == snapshot.id,
                        Relationship.id.not_in(direct_ids),
                        or_(
                            Relationship.source_file_path.in_(neighbor_paths),
                            Relationship.target_file_path.in_(neighbor_paths),
                        ),
                    )
                    .order_by(Relationship.line_number, Relationship.id)
                    .limit(remaining + 1)
                )
            ).scalars())
            relationships_truncated = relationships_truncated or len(expanded) > remaining
            relationship_rows.extend(expanded[:remaining])

    related_test_rows = list((
        await session.execute(
            select(FileEntry.path)
            .where(
                FileEntry.index_version_id == snapshot.id,
                FileEntry.path.in_(neighbor_paths),
                FileEntry.is_test.is_(True),
            )
            .order_by(FileEntry.path)
            .limit(25)
        )
    ).scalars()) if neighbor_paths else []

    symbols = []
    for symbol, file in symbol_rows[:symbol_limit]:
        symbols.append({
            "path": file.path,
            "name": symbol.name,
            "qualified_name": symbol.qualified_name,
            "type": symbol.symbol_type.value,
            "signature": symbol.signature,
            "docstring": (symbol.docstring or "")[:300] or None,
            "start_line": symbol.start_line,
            "end_line": symbol.end_line,
        })

    relationships = []
    related_tests: list[dict[str, Any]] = []
    security_controls: list[dict[str, Any]] = []
    for relationship in relationship_rows:
        item = {
            "source": relationship.source_symbol_name or relationship.source_file_path,
            "target": relationship.target_symbol_name or relationship.target_file_path,
            "source_path": relationship.source_file_path,
            "target_path": relationship.target_file_path,
            "type": relationship.relation_type.value,
            "certainty": relationship.certainty.value,
            "evidence": relationship.evidence,
            "line": relationship.line_number,
            "hop": 0 if (
                relationship.source_file_path in paths
                or relationship.target_file_path in paths
            ) else 1,
        }
        relationships.append(item)
        if relationship.relation_type.value in {"tests", "tested_by"}:
            for path in (relationship.source_file_path, relationship.target_file_path):
                if path and path not in paths:
                    related_tests.append({
                        "path": path,
                        "relationship": relationship.relation_type.value,
                        "certainty": relationship.certainty.value,
                    })
        if relationship.relation_type.value == "protected_by":
            security_controls.append(item)

    unsupported = set(snapshot.files_unsupported or [])
    return {
        "snapshot_sha": snapshot.commit_sha,
        "snapshot_status": snapshot.status.value,
        "analyzer_version": snapshot.analyzer_version,
        "context_manifest": snapshot.context_manifest or {},
        "files": [
            {
                "path": file.path,
                "language": file.language,
                "line_count": file.line_count,
                "is_test": file.is_test,
            }
            for file in file_rows
        ],
        "symbols": symbols,
        "relationships": relationships,
        "tests": list(dict.fromkeys([
            *[file.path for file in file_rows if file.is_test],
            *related_test_rows,
        ]))[:25],
        "test_relationships": related_tests[:25],
        "security_controls": security_controls[:25],
        "manifest": {
            "changed_files": len(paths),
            "matched_files": len(file_rows),
            "unsupported_files": [path for path in paths if path in unsupported],
            "symbols": len(symbols),
            "symbols_truncated": len(symbol_rows) > symbol_limit,
            "relationships": len(relationships),
            "relationships_truncated": relationships_truncated,
            "dependency_hop": 1 if neighbor_paths else 0,
        },
    }
