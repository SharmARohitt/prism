"""Enhanced architecture graph API routes.

Provides multi-level graph data (module, file, symbol), node details with
incoming/outgoing relationships, search, and path tracing.

Every node and edge carries evidence and confidence metadata so the frontend
can explain why a relationship exists and whether it is verified or inferred.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from prism.core.branch_context import resolve_branch
from prism.database import get_db
from prism.logging_config import get_logger
from prism.models import (
    Branch,
    Commit,
    CommitFileChange,
    FileEntry,
    IndexStatus,
    IndexVersion,
    Relationship,
    Repository,
    Symbol,
    branch_commits,
)
from prism.worker.branches import ANALYZER_VERSION

logger = get_logger("prism.api.graph")
router = APIRouter(prefix="/api/repositories", tags=["graph"])

PATH_MAX_SYMBOLS = 20_000
PATH_MAX_FILES = 20_000
PATH_MAX_RELATIONSHIPS = 5_000


# ── Helpers ─────────────────────────────────────────────────


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


async def _resolve_graph_snapshot(
    db: AsyncSession,
    repo_id: str,
    branch_name: str | None,
    commit_sha: str | None,
) -> tuple[Repository, Branch | None, IndexVersion | None]:
    repo = (await db.execute(select(Repository).where(Repository.id == repo_id))).scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    branch = None
    if branch_name:
        try:
            repo, branch = await resolve_branch(db, repo_id, branch_name)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    if commit_sha:
        if len(commit_sha) not in (40, 64) or any(char not in "0123456789abcdefABCDEF" for char in commit_sha):
            raise HTTPException(status_code=400, detail="commit_sha must be a full Git commit SHA")
        selected_sha = commit_sha.lower()
        if branch:
            belongs = (
                await db.execute(
                    select(branch_commits.c.commit_id)
                    .join(Commit, Commit.id == branch_commits.c.commit_id)
                    .where(
                        branch_commits.c.branch_id == branch.id,
                        Commit.repository_id == repo_id,
                        Commit.sha == selected_sha,
                    )
                    .limit(1)
                )
            ).first()
            if not belongs:
                raise HTTPException(
                    status_code=409,
                    detail="Commit is not part of the selected branch",
                )
    else:
        if branch is None:
            try:
                repo, branch = await resolve_branch(db, repo_id, None)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        selected_sha = branch.analyzed_commit_sha or branch.head_commit_sha

    snapshot = None
    if selected_sha:
        snapshot = (
            await db.execute(
                select(IndexVersion).where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha == selected_sha,
                    IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
                )
            )
        ).scalar_one_or_none()
    return repo, branch, snapshot


def _graph_context(
    snapshot: IndexVersion | None,
    branch: Branch | None,
    requested_commit_sha: str | None = None,
) -> dict[str, Any]:
    return {
        "snapshot": {
            "id": snapshot.id,
            "repository_id": snapshot.repository_id,
            "commit_sha": snapshot.commit_sha,
            "analyzer_version": snapshot.analyzer_version,
            "analyzer_current": snapshot.analyzer_version == ANALYZER_VERSION,
            "status": snapshot.status.value,
            "created_at": _iso(snapshot.created_at),
            "completed_at": _iso(snapshot.completed_at),
        } if snapshot else None,
        "branch": {
            "name": branch.name,
            "head_commit_sha": branch.head_commit_sha,
            "analyzed_commit_sha": branch.analyzed_commit_sha,
            "analysis_current": bool(
                branch.head_commit_sha
                and branch.analyzed_commit_sha == branch.head_commit_sha
                and snapshot
                and snapshot.commit_sha == branch.head_commit_sha
                and snapshot.analyzer_version == ANALYZER_VERSION
            ),
        } if branch else None,
        "requested_commit_sha": requested_commit_sha,
    }


def _empty_graph(level: str, message: str) -> dict[str, Any]:
    return {
        "nodes": [],
        "edges": [],
        "level": level,
        "total_symbols": 0,
        "total_files": 0,
        "coverage": {
            "languages_analyzed": [],
            "relationship_types": [],
            "unsupported_files": 0,
            "limitations": [message],
        },
    }


def _symbol_node_id(symbol: Symbol) -> str:
    return f"symbol:{symbol.index_version_id}:{symbol.id}"


def _get_module(path: str) -> str:
    """Extract the parent directory from a file path as the module name."""
    parts = path.rsplit("/", 1)
    if len(parts) == 1:
        return parts[0]
    return parts[0] if parts[0] else "/"


def _get_short_name(path: str) -> str:
    """Get the file name without directory."""
    return path.rsplit("/", 1)[-1]


def _get_fallback_module(path: str) -> str:
    """Coarse folder for repositories with no parsed symbols.

    Kotlin, XML and other unparsed languages would otherwise produce one module
    per parent directory (hundreds of nodes). Two path levels keep the map
    readable: app/src, app/schemas, site/themes, ...
    """
    parts = path.split("/")
    if len(parts) <= 1:
        return "(project root)"
    if len(parts) == 2:
        return parts[0]
    return "/".join(parts[:2])


def _is_security_sensitive_name(name: str) -> bool:
    keywords = {
        "auth", "password", "token", "secret", "crypt", "hash", "permission",
        "validate", "input", "sql", "query", "exec", "shell", "file", "path",
        "cookie", "session", "jwt", "oauth", "admin", "privilege", "encrypt",
    }
    name_lower = name.lower()
    return any(kw in name_lower for kw in keywords)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n == 1 else ''}"


def _file_summary(label: str, path: str, language: str | None, symbol_count: int,
                  is_sec: bool) -> str:
    """One plain-English sentence describing a file, shown on hover."""
    parts = [f"{label} is a {language or 'source'} file"]
    parent = path.rsplit("/", 1)[0] if "/" in path else None
    if parent:
        parts.append(f"inside {parent}")
    if symbol_count > 0:
        parts.append(f"holding {_plural(symbol_count, 'parsed code part')}")
    summary = ", ".join(parts) + "."
    if is_sec:
        summary += " It touches security-sensitive code, so review changes carefully."
    return summary


def _module_summary(label: str, file_count: int, symbol_count: int,
                    is_sec: bool) -> str:
    """One plain-English sentence describing a module, shown on hover."""
    parts = [f"{label} is an area of the project"]
    if file_count > 0:
        parts.append(f"with {_plural(file_count, 'file')}")
    if symbol_count > 0:
        parts.append(_plural(symbol_count, "parsed code part"))
    summary = ", ".join(parts) + "."
    if is_sec:
        summary += " It contains security-sensitive code, so review changes carefully."
    return summary


def _symbol_summary(sym_name: str, sym_type: str, docstring: str | None,
                    language: str | None, is_sec: bool) -> str:
    """One plain-English sentence describing a symbol, shown on hover."""
    parts = [f"{sym_name} is a {sym_type}"
             f"{' written in ' + language if language else ''}"]
    summary = "".join(parts) + "."
    if docstring:
        clean = " ".join(docstring.split())
        if clean:
            summary += f" Its own description says: {clean[:200]}"
    if is_sec:
        summary += " It is security-sensitive based on its name."
    return summary


# ── Main graph endpoint ──────────────────────────────────────


@router.get("/{repo_id}/architecture-graph")
async def get_architecture_graph(
    repo_id: str,
    level: str = Query("module", pattern="^(module|file|symbol)$"),
    limit: int = Query(200, ge=1, le=2000),
    branch: str | None = Query(None, max_length=255),
    commit_sha: str | None = Query(None, description="Exact historical commit snapshot"),
    db: AsyncSession = Depends(get_db),
):
    """Get a graph from one exact analyzed branch or commit snapshot."""
    _, selected_branch, index_version = await _resolve_graph_snapshot(
        db, repo_id, branch, commit_sha
    )
    if not index_version:
        message = (
            f"No analyzed snapshot exists for commit {commit_sha}."
            if commit_sha
            else "The selected branch has no analyzed snapshot yet. Run an analysis first."
        )
        data = _empty_graph(level, message)
        data.update(_graph_context(None, selected_branch, commit_sha))
        return data

    files_result = await db.execute(
        select(FileEntry)
        .options(load_only(
            FileEntry.id,
            FileEntry.path,
            FileEntry.language,
            FileEntry.is_supported,
        ))
        .where(FileEntry.index_version_id == index_version.id)
        .order_by(FileEntry.path, FileEntry.id)
    )
    files = {fe.id: fe for fe in files_result.scalars().all()}
    path_to_fe: dict[str, FileEntry] = {fe.path: fe for fe in files.values()}

    symbol_columns = [
        Symbol.id,
        Symbol.file_entry_id,
        Symbol.name,
    ]
    if level == "symbol":
        symbol_columns.extend([
            Symbol.index_version_id,
            Symbol.symbol_type,
            Symbol.qualified_name,
            Symbol.start_line,
            Symbol.end_line,
            Symbol.signature,
            Symbol.docstring,
        ])
    # For file/module level we only need symbols to count them per file;
    # loading all 3×limit symbols is wasteful. For symbol level we need them all.
    sym_limit = limit * 3 if level == "symbol" else min(limit * 2, 3000)
    symbol_rows = (
        await db.execute(
            select(Symbol)
            .options(load_only(*symbol_columns))
            .where(Symbol.index_version_id == index_version.id)
            .order_by(Symbol.id)
            .limit(sym_limit + 1)
        )
    ).scalars().all()
    symbols_truncated = len(symbol_rows) > sym_limit
    symbols = symbol_rows[:sym_limit]
    relationship_columns = [
        Relationship.id,
        Relationship.source_symbol_id,
        Relationship.target_symbol_id,
        Relationship.source_file_path,
        Relationship.target_file_path,
        Relationship.relation_type,
        Relationship.certainty,
    ]
    if level in {"file", "symbol"}:
        relationship_columns.append(Relationship.line_number)

    # For file and module level, cross-file relationships are all we need.
    # Limit hard to avoid loading tens of thousands of intra-file symbol calls.
    rel_limit = limit * 2 if level == "symbol" else min(limit * 3, 2000)
    relationship_rows = (
        await db.execute(
            select(Relationship)
            .options(load_only(*relationship_columns))
            .where(Relationship.index_version_id == index_version.id)
            .order_by(Relationship.id)
            .limit(rel_limit + 1)
        )
    ).scalars().all()
    relationships_truncated = len(relationship_rows) > rel_limit
    relationships = relationship_rows[:rel_limit]

    if level == "module":
        data = await asyncio.to_thread(
            _build_module_graph, symbols, files, relationships, index_version, limit
        )
    elif level == "file":
        data = await asyncio.to_thread(
            _build_file_graph, symbols, files, relationships, index_version, path_to_fe, limit
        )
    else:
        data = await asyncio.to_thread(
            _build_symbol_graph, symbols, files, relationships, index_version, limit
        )

    relationship_ids = {edge["_relationship_id"] for edge in data["edges"]}
    # Evidence text can be large; load it only for edges that survive aggregation and limits.
    if relationship_ids:
        evidence_rows = await db.execute(
            select(Relationship.id, Relationship.evidence).where(
                Relationship.id.in_(relationship_ids)
            )
        )
        evidence_by_id = dict(evidence_rows.all())
        for edge in data["edges"]:
            edge["evidence"] = evidence_by_id.get(edge.pop("_relationship_id"))

    total_symbols = await db.scalar(
        select(func.count())
        .select_from(Symbol)
        .where(Symbol.index_version_id == index_version.id)
    )
    data["total_symbols"] = total_symbols or 0
    data.update(_graph_context(index_version, selected_branch, commit_sha))
    if index_version.analyzer_version != ANALYZER_VERSION:
        data["coverage"]["limitations"].append(
            "This snapshot was produced by an older analyzer version; re-analysis is required for current graph evidence."
        )
    relationships_truncated = relationships_truncated or bool(data.get("relationships_truncated"))
    data["relationships_truncated"] = relationships_truncated
    data["symbols_truncated"] = symbols_truncated or bool(data.get("symbols_truncated"))
    if relationships_truncated:
        data["coverage"]["limitations"].append(
            "Only a bounded set of relationships was loaded; narrow the view for complete coverage."
        )
    return data


def _build_module_graph(
    symbols: list[Symbol],
    files: dict[str, FileEntry],
    relationships: list[Relationship],
    index_version: IndexVersion,
    limit: int,
) -> dict[str, Any]:
    """Aggregate symbols into module (directory) level nodes."""

    # Group symbols by module (parent directory)
    module_symbols: dict[str, list[Symbol]] = defaultdict(list)
    module_langs: dict[str, set[str]] = defaultdict(set)
    module_sec: dict[str, bool] = defaultdict(bool)

    for sym in symbols:
        fe = files.get(sym.file_entry_id)
        if not fe:
            continue
        module = _get_module(fe.path)
        module_symbols[module].append(sym)
        if fe.language:
            module_langs[module].add(fe.language)
        if _is_security_sensitive_name(sym.name):
            module_sec[module] = True

    # Files per module, so an area can still say how big it is even when its
    # language produced no symbols.
    module_file_counts: dict[str, int] = defaultdict(int)
    for fe in files.values():
        module_file_counts[_get_module(fe.path)] += 1

    used_fallback = not module_symbols
    nodes = []

    if used_fallback:
        # No parser produced symbols (e.g. a Kotlin/XML Android app). Show a
        # folder map with file counts rather than an empty canvas.
        fallback_files: dict[str, list[FileEntry]] = defaultdict(list)
        for fe in files.values():
            fallback_files[_get_fallback_module(fe.path)].append(fe)

        for module, fes in sorted(fallback_files.items(), key=lambda x: (-len(x[1]), x[0])):
            short_name = module.rsplit("/", 1)[-1] if "/" in module else module
            langs = sorted({fe.language for fe in fes if fe.language})
            nodes.append({
                "id": f"mod:{module}",
                "label": short_name,
                "type": "module",
                "file_path": module,
                "language": ",".join(langs) if langs else None,
                "module": module,
                "symbol_count": 0,
                "file_count": len(fes),
                "incoming_count": 0,
                "outgoing_count": 0,
                "change_count": 0,
                "last_modified": None,
                "is_security_sensitive": _is_security_sensitive_name(module),
                "evidence_class": "statically_verified",
                "qualified_name": module,
                "start_line": None,
                "end_line": None,
                "signature": None,
                "is_possibly_dead": False,
                "summary": _module_summary(
                    short_name, len(fes), 0,
                    _is_security_sensitive_name(module),
                ),
            })
    else:
        for module, syms in sorted(module_symbols.items(), key=lambda x: (-len(x[1]), x[0])):
            short_name = module.rsplit("/", 1)[-1] if "/" in module else module
            nodes.append({
                "id": f"mod:{module}",
                "label": short_name,
                "type": "module",
                "file_path": module,
                "language": ",".join(sorted(module_langs[module])) if module_langs[module] else None,
                "module": module,
                "symbol_count": len(syms),
                "file_count": module_file_counts.get(module, 0),
                "incoming_count": 0,
                "outgoing_count": 0,
                "change_count": 0,
                "last_modified": None,
                "is_security_sensitive": module_sec[module],
                "evidence_class": "statically_verified",
                "qualified_name": module,
                "start_line": None,
                "end_line": None,
                "signature": None,
                "is_possibly_dead": False,
                "summary": _module_summary(
                    short_name,
                    module_file_counts.get(module, 0),
                    len(syms),
                    module_sec[module],
                ),
            })

    # Build module-level edges by aggregating symbol relationships
    module_edges_map: dict[tuple[str, str, str, str], dict] = {}
    incoming_count: dict[str, int] = defaultdict(int)
    outgoing_count: dict[str, int] = defaultdict(int)

    # Relationships often store a resolved symbol but no file path, so map
    # symbols back to their files before deciding which module an edge joins.
    sym_to_file: dict[str, str] = {}
    for sym in symbols:
        fe = files.get(sym.file_entry_id)
        if fe:
            sym_to_file[sym.id] = fe.path

    for rel in relationships:
        src_file = rel.source_file_path or (
            sym_to_file.get(rel.source_symbol_id) if rel.source_symbol_id else None
        )
        tgt_file = rel.target_file_path or (
            sym_to_file.get(rel.target_symbol_id) if rel.target_symbol_id else None
        )
        if not src_file or not tgt_file:
            continue
        src_mod = _get_module(src_file)
        tgt_mod = _get_module(tgt_file)
        if src_mod == tgt_mod:
            continue  # Skip intra-module edges at module level

        src_id = f"mod:{src_mod}"
        tgt_id = f"mod:{tgt_mod}"
        edge_key = (src_id, tgt_id, rel.relation_type.value, rel.certainty.value)
        if edge_key not in module_edges_map:
            module_edges_map[edge_key] = {
                "id": f"e:{len(module_edges_map)}",
                "source": src_id,
                "target": tgt_id,
                "relation_type": rel.relation_type.value,
                "evidence_class": rel.certainty.value,
                "line_number": None,
                "source_file": src_file,
                "target_file": tgt_file,
                "source_symbol": rel.source_symbol_id,
                "target_symbol": rel.target_symbol_id,
                "evidence": None,
                "_relationship_id": rel.id,
                "relationship_count": 1,
            }
        else:
            module_edges_map[edge_key]["relationship_count"] += 1
        outgoing_count[src_id] += 1
        incoming_count[tgt_id] += 1

    # Update node counts
    for node in nodes:
        node["incoming_count"] = incoming_count.get(node["id"], 0)
        node["outgoing_count"] = outgoing_count.get(node["id"], 0)

    all_edges = sorted(
        module_edges_map.values(),
        key=lambda edge: (edge["source"], edge["target"], edge["relation_type"], edge["evidence_class"]),
    )
    visible_nodes = nodes[:limit]
    visible_ids = {node["id"] for node in visible_nodes}
    edge_limit = min(500, limit * 2)
    edges = [
        edge for edge in all_edges
        if edge["source"] in visible_ids and edge["target"] in visible_ids
    ][:edge_limit]

    languages = set()
    for fe in files.values():
        if fe.language:
            languages.add(fe.language)

    return {
        "nodes": visible_nodes,
        "edges": edges,
        "nodes_truncated": len(nodes) > limit,
        "relationships_truncated": len(all_edges) > len(edges),
        "level": "module",
        "total_symbols": len(symbols),
        "total_files": len(files),
        "coverage": {
            "languages_analyzed": sorted(languages),
            "relationship_types": sorted(set(e["relation_type"] for e in all_edges)),
            "unsupported_files": sum(1 for fe in files.values() if not fe.is_supported),
            "limitations": [
                "Module-level view aggregates symbols by directory. Individual function calls are not shown.",
                "Intra-module relationships are hidden at this level.",
            ] + ([
                "No parsed functions or classes were found, so this map shows folders and file counts instead of code relationships.",
            ] if used_fallback else []),
        },
    }


def _build_file_graph(
    symbols: list[Symbol],
    files: dict[str, FileEntry],
    relationships: list[Relationship],
    index_version: IndexVersion,
    path_to_fe: dict[str, FileEntry],
    limit: int,
) -> dict[str, Any]:
    """Build file-level graph nodes."""

    # Group symbols by file
    file_symbols: dict[str, list[Symbol]] = defaultdict(list)
    for sym in symbols:
        fe = files.get(sym.file_entry_id)
        if not fe:
            continue
        file_symbols[fe.path].append(sym)

    nodes = []
    for fe in files.values():
        path = fe.path
        syms = file_symbols.get(path, [])
        is_sec = any(_is_security_sensitive_name(s.name) for s in syms)
        # Files in languages PRISM cannot parse still belong on the Files tab.
        # They use the coarse folder from the map view so an unparsed repo
        # renders a handful of islands instead of hundreds of one-file groups.
        module = _get_module(path) if fe.is_supported else _get_fallback_module(path)
        nodes.append({
            "id": f"file:{path}",
            "label": _get_short_name(path),
            "type": "file",
            "file_path": path,
            "language": fe.language,
            "module": module,
            "symbol_count": len(syms),
            "incoming_count": 0,
            "outgoing_count": 0,
            "change_count": 0,
            "last_modified": None,
            "is_security_sensitive": is_sec,
            "evidence_class": "statically_verified",
            "qualified_name": path,
            "start_line": None,
            "end_line": None,
            "signature": None,
            "is_possibly_dead": False,
            "summary": _file_summary(
                _get_short_name(path), path, fe.language, len(syms), is_sec
            ),
        })

    # Build file-level edges — use both file-path relationships AND
    # symbol-based relationships (resolving file paths via the file entry map)
    file_edges_map: dict[tuple[str, str, str, str], dict] = {}
    incoming_count: dict[str, int] = defaultdict(int)
    outgoing_count: dict[str, int] = defaultdict(int)

    # Build symbol_id → file_path map for symbol-based relationship resolution
    sym_to_file: dict[str, str] = {}
    for sym in symbols:
        fe = files.get(sym.file_entry_id)
        if fe:
            sym_to_file[sym.id] = fe.path

    for rel in relationships:
        # Resolve source file path
        src_path = rel.source_file_path
        if not src_path and rel.source_symbol_id:
            src_path = sym_to_file.get(rel.source_symbol_id)

        # Resolve target file path
        tgt_path = rel.target_file_path
        if not tgt_path and rel.target_symbol_id:
            tgt_path = sym_to_file.get(rel.target_symbol_id)

        if not src_path or not tgt_path:
            continue
        if src_path == tgt_path:
            continue  # skip self-loops

        if src_path not in path_to_fe or tgt_path not in path_to_fe:
            continue

        src_id = f"file:{src_path}"
        tgt_id = f"file:{tgt_path}"
        edge_key = (src_id, tgt_id, rel.relation_type.value, rel.certainty.value)
        if edge_key not in file_edges_map:
            file_edges_map[edge_key] = {
                "id": f"fe:{len(file_edges_map)}",
                "source": src_id,
                "target": tgt_id,
                "relation_type": rel.relation_type.value,
                "evidence_class": rel.certainty.value,
                "line_number": rel.line_number,
                "source_file": src_path,
                "target_file": tgt_path,
                "source_symbol": None,
                "target_symbol": None,
                "evidence": None,
                "_relationship_id": rel.id,
                "relationship_count": 1,
            }
        else:
            file_edges_map[edge_key]["relationship_count"] += 1
        outgoing_count[src_id] += 1
        incoming_count[tgt_id] += 1

    for node in nodes:
        inc = incoming_count.get(node["id"], 0)
        out = outgoing_count.get(node["id"], 0)
        node["incoming_count"] = inc
        node["outgoing_count"] = out
        # Mark as possibly dead only if truly isolated:
        # - 0 incoming AND 0 outgoing (orphaned — nobody calls it, it calls nobody)
        # - NOT a test file, config file, or obvious entry point
        # This is a conservative heuristic — "no references" ≠ "definitely dead"
        basename = (node.get("file_path") or "").rsplit("/", 1)[-1].lower()
        is_entry = basename in ("main.py", "index.ts", "index.js", "app.py", "server.py",
                                "__init__.py", "setup.py", "manage.py", "cli.py",
                                "index.tsx", "index.jsx", "_app.tsx", "layout.tsx")
        is_test = "test" in basename or ".test." in basename or ".spec." in basename
        is_config = basename.endswith((".yml", ".yaml", ".json", ".toml", ".env", ".ini", ".cfg"))
        fe = path_to_fe.get(node.get("file_path") or "")
        # Only parsed files can be judged by the no-links heuristic — a file in
        # a language PRISM cannot read is unknown, not dead.
        node["is_possibly_dead"] = (
            bool(fe and fe.is_supported)
            and inc == 0
            and out == 0
            and not is_entry
            and not is_test
            and not is_config
            and not node.get("is_security_sensitive", False)
        )

    nodes.sort(key=lambda node: node["file_path"] or node["id"])
    all_edges = sorted(
        file_edges_map.values(),
        key=lambda edge: (edge["source"], edge["target"], edge["relation_type"], edge["evidence_class"]),
    )
    visible_nodes = nodes[:limit]
    visible_ids = {node["id"] for node in visible_nodes}
    edge_limit = min(500, limit * 2)
    edges = [
        edge for edge in all_edges
        if edge["source"] in visible_ids and edge["target"] in visible_ids
    ][:edge_limit]

    languages = set(fe.language for fe in files.values() if fe.language)

    return {
        "nodes": visible_nodes,
        "edges": edges,
        "nodes_truncated": len(nodes) > limit,
        "relationships_truncated": len(all_edges) > len(edges),
        "level": "file",
        "total_symbols": len(symbols),
        "total_files": len(files),
        "coverage": {
            "languages_analyzed": sorted(languages),
            "relationship_types": sorted(set(e["relation_type"] for e in all_edges)),
            "unsupported_files": sum(1 for fe in files.values() if not fe.is_supported),
            "limitations": ["File-level view shows inter-file relationships. Intra-file calls are hidden."],
        },
    }


def _build_symbol_graph(
    symbols: list[Symbol],
    files: dict[str, FileEntry],
    relationships: list[Relationship],
    index_version: IndexVersion,
    limit: int,
) -> dict[str, Any]:
    """Build symbol-level graph (individual functions/classes/methods)."""

    # Show the busiest parts, not whichever rows the database happened to
    # return first — otherwise most drawn parts have no links at all.
    degree: dict[str, int] = defaultdict(int)
    for rel in relationships:
        if rel.source_symbol_id:
            degree[rel.source_symbol_id] += 1
        if rel.target_symbol_id:
            degree[rel.target_symbol_id] += 1
    ranked = sorted(
        symbols,
        key=lambda symbol: (
            -degree.get(symbol.id, 0),
            symbol.name.lower(),
            symbol.qualified_name or "",
            symbol.id,
        ),
    )

    nodes = []
    for sym in ranked[:limit]:
        fe = files.get(sym.file_entry_id)
        path = fe.path if fe else None
        module = _get_module(path) if path else None
        nodes.append({
            "id": _symbol_node_id(sym),
            "label": sym.name,
            "type": sym.symbol_type.value,
            "file_path": path,
            "language": fe.language if fe else None,
            "module": module,
            "symbol_count": 1,
            "incoming_count": 0,
            "outgoing_count": 0,
            "change_count": 0,
            "last_modified": None,
            "is_security_sensitive": _is_security_sensitive_name(sym.name),
            "evidence_class": "statically_verified",
            "qualified_name": sym.qualified_name,
            "start_line": sym.start_line,
            "end_line": sym.end_line,
            "signature": sym.signature,
            "summary": _symbol_summary(
                sym.name,
                sym.symbol_type.value,
                sym.docstring,
                fe.language if fe else None,
                _is_security_sensitive_name(sym.name),
            ),
        })

    symbols_by_id = {symbol.id: symbol for symbol in symbols}
    node_ids = {n["id"] for n in nodes}

    edges = []
    incoming_count: dict[str, int] = defaultdict(int)
    outgoing_count: dict[str, int] = defaultdict(int)

    for rel in relationships:
        raw_source = rel.source_symbol_id
        raw_target = rel.target_symbol_id
        if not raw_source or not raw_target:
            continue
        if raw_source not in symbols_by_id or raw_target not in symbols_by_id:
            continue
        src_id = _symbol_node_id(symbols_by_id[raw_source])
        tgt_id = _symbol_node_id(symbols_by_id[raw_target])
        if src_id not in node_ids or tgt_id not in node_ids:
            continue

        edges.append({
            "id": f"se:{rel.id}",
            "source": src_id,
            "target": tgt_id,
            "relation_type": rel.relation_type.value,
            "evidence_class": rel.certainty.value,
            "line_number": rel.line_number,
            "source_file": rel.source_file_path,
            "target_file": rel.target_file_path,
            "source_symbol": raw_source,
            "target_symbol": raw_target,
            "evidence": None,
            "_relationship_id": rel.id,
            "relationship_count": 1,
        })
        outgoing_count[src_id] += 1
        incoming_count[tgt_id] += 1

    for node in nodes:
        inc = incoming_count.get(node["id"], 0)
        node["incoming_count"] = inc
        node["outgoing_count"] = outgoing_count.get(node["id"], 0)
        # Conservative: only mark as possibly dead if nobody calls it AND
        # it doesn't call anything (truly orphaned) and it's not a special name
        name_lower = (node.get("label") or "").lower()
        is_special = name_lower in ("main", "__init__", "__main__", "run", "start",
                                     "create_app", "app", "handler", "cli")
        node["is_possibly_dead"] = (
            inc == 0
            and outgoing_count.get(node["id"], 0) == 0
            and not is_special
            and not node.get("is_security_sensitive", False)
        )

    all_edges = sorted(
        edges,
        key=lambda edge: (edge["source"], edge["target"], edge["relation_type"], edge["id"]),
    )
    edge_limit = limit * 2
    edges = all_edges[:edge_limit]

    languages = set(fe.language for fe in files.values() if fe.language)

    return {
        "nodes": nodes,
        "edges": edges,
        "nodes_truncated": len(symbols) > limit,
        "relationships_truncated": len(all_edges) > len(edges),
        "level": "symbol",
        "total_symbols": len(symbols),
        "total_files": len(files),
        "coverage": {
            "languages_analyzed": sorted(languages),
            "relationship_types": sorted(set(e["relation_type"] for e in all_edges)),
            "unsupported_files": sum(1 for fe in files.values() if not fe.is_supported),
            "limitations": [
                "Symbol-level view shows direct relationships. Cross-file call resolution is limited.",
                "Dynamic dispatch, reflection, and framework registration may hide relationships.",
            ],
        },
    }


# ── Commit impact ────────────────────────────────────────────


def _group_impact_symbols(
    symbols: list[Symbol],
    files_by_id: dict[str, FileEntry],
) -> tuple[dict[str, list[Symbol]], dict[str, str]]:
    symbols_by_file: dict[str, list[Symbol]] = defaultdict(list)
    symbol_paths: dict[str, str] = {}
    for symbol in symbols:
        file_entry = files_by_id.get(symbol.file_entry_id)
        if file_entry:
            symbols_by_file[file_entry.path].append(symbol)
            symbol_paths[symbol.id] = file_entry.path
    return symbols_by_file, symbol_paths


@router.get("/{repo_id}/architecture-graph/impact")
async def get_commit_impact(
    repo_id: str,
    commit_sha: str = Query(..., description="Exact commit to explain"),
    branch: str | None = Query(None, max_length=255),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """Highlight a commit's changes against its exact or selected-branch snapshot."""
    repo, selected_branch, commit_snapshot = await _resolve_graph_snapshot(
        db, repo_id, None, commit_sha
    )
    if not commit_snapshot:
        raise HTTPException(status_code=404, detail="No analyzed snapshot exists for this commit")

    index_version = commit_snapshot
    if branch:
        try:
            repo, selected_branch = await resolve_branch(db, repo_id, branch)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        belongs = (
            await db.execute(
                select(branch_commits.c.commit_id)
                .join(Commit, Commit.id == branch_commits.c.commit_id)
                .where(
                    branch_commits.c.branch_id == selected_branch.id,
                    Commit.repository_id == repo_id,
                    Commit.sha == commit_sha.lower(),
                )
                .limit(1)
            )
        ).first()
        if not belongs:
            raise HTTPException(status_code=409, detail="Commit is not part of the selected branch")
        branch_snapshot = (
            await db.execute(
                select(IndexVersion).where(
                    IndexVersion.repository_id == repo_id,
                    IndexVersion.commit_sha == (
                        selected_branch.analyzed_commit_sha or selected_branch.head_commit_sha
                    ),
                    IndexVersion.status.in_([IndexStatus.COMPLETED, IndexStatus.PARTIAL]),
                )
            )
        ).scalar_one_or_none()
        if not branch_snapshot:
            raise HTTPException(
                status_code=409,
                detail="The selected branch has no analyzed snapshot for impact context",
            )
        index_version = branch_snapshot

    changes = (
        await db.execute(
            select(CommitFileChange)
            .where(
                CommitFileChange.repository_id == repo_id,
                CommitFileChange.commit_sha == commit_sha.lower(),
            )
            .order_by(CommitFileChange.path, CommitFileChange.id)
        )
    ).scalars().all()
    if not changes:
        commit = (
            await db.execute(
                select(Commit).where(Commit.repository_id == repo_id, Commit.sha == commit_sha.lower())
            )
        ).scalar_one_or_none()
        if commit:
            changes = [
                CommitFileChange(
                    repository_id=repo_id,
                    commit_sha=commit_sha.lower(),
                    path=item.get("path", ""),
                    old_path=item.get("old_path"),
                    status=item.get("status", "modified"),
                    additions=item.get("additions", 0) or 0,
                    deletions=item.get("deletions", 0) or 0,
                )
                for item in commit.changed_files_detail
                if item.get("path")
            ]

    changed_by_path = {change.path: change for change in changes}
    changed_paths = set(changed_by_path)
    files = {
        file_entry.path: file_entry
        for file_entry in (
            await db.execute(
                select(FileEntry)
                .where(FileEntry.index_version_id == index_version.id)
                .order_by(FileEntry.path, FileEntry.id)
            )
        ).scalars()
    }
    symbols = (
        await db.execute(
            select(Symbol)
            .where(Symbol.index_version_id == index_version.id)
            .order_by(Symbol.id)
        )
    ).scalars().all()
    files_by_id = {file_entry.id: file_entry for file_entry in files.values()}
    symbols_by_file, symbol_paths = await asyncio.to_thread(
        _group_impact_symbols, symbols, files_by_id
    )
    changed_symbol_ids = {
        symbol.id for path in changed_paths for symbol in symbols_by_file.get(path, [])
    }

    direct_conditions = []
    if changed_paths:
        direct_conditions.extend([
            Relationship.source_file_path.in_(changed_paths),
            Relationship.target_file_path.in_(changed_paths),
        ])
    if changed_symbol_ids:
        direct_conditions.extend([
            Relationship.source_symbol_id.in_(changed_symbol_ids),
            Relationship.target_symbol_id.in_(changed_symbol_ids),
        ])
    direct_rows = (
        await db.execute(
            select(Relationship)
            .where(Relationship.index_version_id == index_version.id, or_(*direct_conditions))
            .order_by(Relationship.id)
            .limit(1001)
        )
    ).scalars().all() if direct_conditions else []
    direct_truncated = len(direct_rows) > 1000
    direct_relationships = direct_rows[:1000]

    def endpoints(rel: Relationship) -> tuple[str | None, str | None]:
        return (
            rel.source_file_path or symbol_paths.get(rel.source_symbol_id or ""),
            rel.target_file_path or symbol_paths.get(rel.target_symbol_id or ""),
        )

    direct_neighbors = {
        path
        for rel in direct_relationships
        for path in endpoints(rel)
        if path and path not in changed_paths
    }
    indirect_rows = (
        await db.execute(
            select(Relationship)
            .where(
                Relationship.index_version_id == index_version.id,
                or_(
                    Relationship.source_file_path.in_(direct_neighbors),
                    Relationship.target_file_path.in_(direct_neighbors),
                ),
            )
            .order_by(Relationship.id)
            .limit(1001)
        )
    ).scalars().all() if direct_neighbors else []
    indirect_truncated = len(indirect_rows) > 1000
    direct_ids = {rel.id for rel in direct_relationships}
    indirect_relationships = [rel for rel in indirect_rows[:1000] if rel.id not in direct_ids]

    depths: dict[str, int] = {path: 0 for path in changed_paths}
    for rel in direct_relationships:
        for path in endpoints(rel):
            if path:
                depths[path] = min(depths.get(path, 1), 1)
    for rel in indirect_relationships:
        for path in endpoints(rel):
            if path:
                depths[path] = min(depths.get(path, 2), 2)

    nodes = []
    ordered_paths = sorted(depths, key=lambda path: (depths[path], path))[:limit]
    for path in ordered_paths:
        file_entry = files.get(path)
        change = changed_by_path.get(path)
        path_symbols = symbols_by_file.get(path, [])
        nodes.append({
            "id": f"file:{path}",
            "label": _get_short_name(path),
            "type": "file",
            "file_path": path,
            "language": file_entry.language if file_entry else None,
            "module": (
                _get_module(path) if file_entry and file_entry.is_supported
                else _get_fallback_module(path)
            ),
            "symbol_count": len(path_symbols),
            "file_count": 1,
            "incoming_count": 0,
            "outgoing_count": 0,
            "change_count": 1 if change else 0,
            "last_modified": None,
            "is_security_sensitive": _is_security_sensitive_name(path) or any(
                _is_security_sensitive_name(symbol.name) for symbol in path_symbols
            ),
            "evidence_class": "statically_verified",
            "qualified_name": path,
            "start_line": None,
            "end_line": None,
            "signature": None,
            "is_possibly_dead": False,
            "is_changed": change is not None,
            "change_status": change.status if change else None,
            "impact_depth": depths[path],
            "present_in_snapshot": file_entry is not None,
        })

    node_ids = {node["id"] for node in nodes}
    edges = []
    incoming: dict[str, int] = defaultdict(int)
    outgoing: dict[str, int] = defaultdict(int)
    for rel in [*direct_relationships, *indirect_relationships]:
        source_path, target_path = endpoints(rel)
        if not source_path or not target_path:
            continue
        source_id = f"file:{source_path}"
        target_id = f"file:{target_path}"
        if source_id not in node_ids or target_id not in node_ids or source_id == target_id:
            continue
        is_direct = rel.id in direct_ids
        edges.append({
            "id": f"impact:{rel.id}",
            "source": source_id,
            "target": target_id,
            "relation_type": rel.relation_type.value,
            "evidence_class": rel.certainty.value,
            "line_number": rel.line_number,
            "source_file": source_path,
            "target_file": target_path,
            "source_symbol": rel.source_symbol_id,
            "target_symbol": rel.target_symbol_id,
            "evidence": rel.evidence,
            "relationship_count": 1,
            "impact_kind": "changed" if source_path in changed_paths or target_path in changed_paths else "indirect",
            "dependency_hop": 0 if is_direct else 1,
        })
        outgoing[source_id] += 1
        incoming[target_id] += 1
    for node in nodes:
        node["incoming_count"] = incoming[node["id"]]
        node["outgoing_count"] = outgoing[node["id"]]

    security_relationships = [
        edge for edge in edges if edge["relation_type"] == "protected_by"
    ]
    return {
        "nodes": nodes,
        "edges": edges,
        "level": "file",
        "total_symbols": len(symbols),
        "total_files": len(files),
        "nodes_truncated": len(depths) > limit,
        "relationships_truncated": direct_truncated or indirect_truncated,
        "changed_components": [
            {"path": path, "status": change.status, "additions": change.additions, "deletions": change.deletions}
            for path, change in sorted(changed_by_path.items())
        ],
        "affected_symbols": [
            {
                "id": _symbol_node_id(symbol),
                "name": symbol.name,
                "qualified_name": symbol.qualified_name,
                "file_path": path,
                "signature": symbol.signature,
            }
            for path in sorted(changed_paths)
            for symbol in symbols_by_file.get(path, [])[:100]
        ],
        "security_controls": security_relationships,
        "coverage": {
            "languages_analyzed": sorted({file_entry.language for file_entry in files.values() if file_entry.language}),
            "relationship_types": sorted({edge["relation_type"] for edge in edges}),
            "unsupported_files": sum(1 for file_entry in files.values() if not file_entry.is_supported),
            "limitations": [
                "Impact includes changed files, direct static relationships, and one indirect dependency hop.",
                "Static relationships do not prove runtime reachability or vulnerability impact.",
                "Removed files are shown from commit metadata; relationships from their previous snapshot are not inferred.",
                *(
                    ["Dependencies are resolved from the selected branch's current analyzed snapshot, not the commit snapshot."]
                    if selected_branch else []
                ),
                *(
                    ["This snapshot was produced by an older analyzer version; re-analysis is required for current graph evidence."]
                    if index_version.analyzer_version != ANALYZER_VERSION else []
                ),
            ],
        },
        "commit_snapshot_sha": commit_snapshot.commit_sha,
        "impact_snapshot_sha": index_version.commit_sha,
        **_graph_context(index_version, selected_branch, commit_sha),
    }


# ── Node details ─────────────────────────────────────────────


@router.get("/{repo_id}/architecture-graph/node")
async def get_node_details(
    repo_id: str,
    node_id: str = Query(..., description="Snapshot-scoped symbol, 'mod:path', or 'file:path'"),
    branch: str | None = Query(None, max_length=255),
    commit_sha: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Get node evidence from the same exact snapshot used by the graph."""
    _, selected_branch, index_version = await _resolve_graph_snapshot(
        db, repo_id, branch, commit_sha
    )
    if not index_version:
        raise HTTPException(status_code=404, detail="No analyzed snapshot available.")

    if node_id.startswith("symbol:"):
        parts = node_id.split(":", 2)
        if len(parts) != 3 or parts[1] != index_version.id:
            raise HTTPException(status_code=409, detail="Node belongs to a different graph snapshot")
        node_id = parts[2]

    if node_id.startswith("mod:"):
        details = await _get_module_details(node_id, index_version, db)
    elif node_id.startswith("file:"):
        details = await _get_file_details(node_id, index_version, db)
    else:
        details = await _get_symbol_details(node_id, index_version, db)
    details.update(_graph_context(index_version, selected_branch, commit_sha))
    return details


async def _get_symbol_details(node_id: str, index_version: IndexVersion, db: AsyncSession) -> dict:
    sym_result = await db.execute(
        select(Symbol).where(
            Symbol.id == node_id,
            Symbol.index_version_id == index_version.id,
        )
    )
    sym = sym_result.scalar_one_or_none()
    if not sym:
        raise HTTPException(status_code=404, detail="Node not found.")

    fe_result = await db.execute(select(FileEntry).where(FileEntry.id == sym.file_entry_id))
    fe = fe_result.scalar_one_or_none()
    file_path = fe.path if fe else None
    language = fe.language if fe else None
    module = _get_module(file_path) if file_path else None

    # Get incoming relationships (things that call/reference this symbol)
    incoming_rels = await db.execute(
        select(Relationship).where(
            Relationship.index_version_id == index_version.id,
            Relationship.target_symbol_id == node_id,
        ).limit(50)
    )
    incoming = []
    for rel in incoming_rels.scalars().all():
        src_sym = None
        if rel.source_symbol_id:
            src_result = await db.execute(select(Symbol).where(Symbol.id == rel.source_symbol_id))
            src_sym = src_result.scalar_one_or_none()
        incoming.append({
            "node_id": _symbol_node_id(src_sym) if src_sym else f"file:{rel.source_file_path}",
            "label": src_sym.name if src_sym else _get_short_name(rel.source_file_path or "Unknown"),
            "type": src_sym.symbol_type.value if src_sym else "file",
            "file_path": rel.source_file_path,
            "relation_type": rel.relation_type.value,
            "evidence_class": rel.certainty.value,
            "direction": "incoming",
            "line_number": rel.line_number,
            "evidence": rel.evidence,
        })

    # Get outgoing relationships (things this symbol calls/imports)
    outgoing_rels = await db.execute(
        select(Relationship).where(
            Relationship.index_version_id == index_version.id,
            Relationship.source_symbol_id == node_id,
        ).limit(50)
    )
    outgoing = []
    for rel in outgoing_rels.scalars().all():
        tgt_sym = None
        if rel.target_symbol_id:
            tgt_result = await db.execute(select(Symbol).where(Symbol.id == rel.target_symbol_id))
            tgt_sym = tgt_result.scalar_one_or_none()
        outgoing.append({
            "node_id": _symbol_node_id(tgt_sym) if tgt_sym else f"file:{rel.target_file_path}",
            "label": tgt_sym.name if tgt_sym else _get_short_name(rel.target_file_path or "Unknown"),
            "type": tgt_sym.symbol_type.value if tgt_sym else "file",
            "file_path": rel.target_file_path,
            "relation_type": rel.relation_type.value,
            "evidence_class": rel.certainty.value,
            "direction": "outgoing",
            "line_number": rel.line_number,
            "evidence": rel.evidence,
        })

    is_sec = _is_security_sensitive_name(sym.name)

    # Build plain-English explanation
    pe_parts = [f"'{sym.name}' is a {sym.symbol_type.value}"]
    if file_path:
        pe_parts.append(f"defined in {file_path}")
    if sym.start_line:
        pe_parts.append(f"at line {sym.start_line}")
    if language:
        pe_parts.append(f"(written in {language})")
    plain_english = ", ".join(pe_parts) + "."
    if sym.docstring:
        plain_english += f" Its source documentation says: {sym.docstring[:300]}"

    if is_sec:
        plain_english += " This component appears to be security-sensitive based on its name."

    what_uses_it = [f"{r['label']} ({r['relation_type']})" for r in incoming[:5]]
    what_it_uses = [f"{r['label']} ({r['relation_type']})" for r in outgoing[:5]]

    evidence = []
    if file_path and sym.start_line:
        evidence.append(f"Defined at {file_path}:{sym.start_line}-{sym.end_line}")
    evidence.append(f"Indexed at commit {index_version.commit_sha[:12]}")
    if is_sec:
        evidence.append("Flagged as security-sensitive by name-based heuristic analysis.")

    impact_parts = []
    if incoming:
        impact_parts.append(f"{len(incoming)} component(s) depend on this, so changes here may affect them.")
    else:
        impact_parts.append("No direct dependents found — changes here have limited detected impact.")
    if is_sec:
        impact_parts.append("Because this is security-sensitive, changes should be reviewed carefully.")

    return {
        "node_id": node_id,
        "label": sym.name,
        "type": sym.symbol_type.value,
        "file_path": file_path,
        "language": language,
        "module": module,
        "qualified_name": sym.qualified_name,
        "signature": sym.signature,
        "start_line": sym.start_line,
        "end_line": sym.end_line,
        "incoming": incoming,
        "outgoing": outgoing,
        "incoming_count": len(incoming),
        "outgoing_count": len(outgoing),
        "change_count": 0,
        "last_modified": None,
        "is_security_sensitive": is_sec,
        "plain_english": plain_english,
        "what_uses_it": what_uses_it,
        "what_it_uses": what_it_uses,
        "evidence": evidence,
        "impact": " ".join(impact_parts),
    }


async def _related_node(
    db: AsyncSession,
    index_version: IndexVersion,
    symbol_id: str | None,
    file_path: str | None,
) -> dict[str, Any] | None:
    if symbol_id:
        row = (
            await db.execute(
                select(Symbol, FileEntry)
                .join(FileEntry, Symbol.file_entry_id == FileEntry.id)
                .where(
                    Symbol.id == symbol_id,
                    Symbol.index_version_id == index_version.id,
                )
            )
        ).first()
        if row:
            symbol, file_entry = row
            return {
                "node_id": _symbol_node_id(symbol),
                "label": symbol.name,
                "type": symbol.symbol_type.value,
                "file_path": file_entry.path,
            }
    if file_path:
        return {
            "node_id": f"file:{file_path}",
            "label": _get_short_name(file_path),
            "type": "file",
            "file_path": file_path,
        }
    return None


async def _collect_node_relationships(
    db: AsyncSession,
    index_version: IndexVersion,
    paths: set[str],
    symbol_ids: set[str],
) -> tuple[list[dict], list[dict]]:
    conditions = []
    if paths:
        conditions.extend([
            Relationship.source_file_path.in_(paths),
            Relationship.target_file_path.in_(paths),
        ])
    if symbol_ids:
        conditions.extend([
            Relationship.source_symbol_id.in_(symbol_ids),
            Relationship.target_symbol_id.in_(symbol_ids),
        ])
    if not conditions:
        return [], []

    relationships = (
        await db.execute(
            select(Relationship)
            .where(Relationship.index_version_id == index_version.id, or_(*conditions))
            .limit(100)
        )
    ).scalars().all()
    incoming: list[dict] = []
    outgoing: list[dict] = []
    for rel in relationships:
        source = await _related_node(db, index_version, rel.source_symbol_id, rel.source_file_path)
        target = await _related_node(db, index_version, rel.target_symbol_id, rel.target_file_path)
        if not source or not target:
            continue
        source_selected = source["node_id"] in {f"file:{path}" for path in paths}
        target_selected = target["node_id"] in {f"file:{path}" for path in paths}
        if symbol_ids:
            source_selected = source_selected or rel.source_symbol_id in symbol_ids
            target_selected = target_selected or rel.target_symbol_id in symbol_ids
        common = {
            "relation_type": rel.relation_type.value,
            "evidence_class": rel.certainty.value,
            "line_number": rel.line_number,
            "evidence": rel.evidence,
        }
        if target_selected and not source_selected:
            incoming.append({**source, **common, "direction": "incoming"})
        elif source_selected and not target_selected:
            outgoing.append({**target, **common, "direction": "outgoing"})
    return incoming, outgoing


async def _get_module_details(node_id: str, index_version: IndexVersion, db: AsyncSession) -> dict:
    module = node_id[4:]
    short_name = module.rsplit("/", 1)[-1] if "/" in module else module
    files = (
        await db.execute(select(FileEntry).where(FileEntry.index_version_id == index_version.id))
    ).scalars().all()
    member_files = [
        file_entry for file_entry in files
        if (_get_module(file_entry.path) if file_entry.is_supported else _get_fallback_module(file_entry.path))
        == module
    ]
    if not member_files:
        raise HTTPException(status_code=404, detail="Module not found in this snapshot")
    paths = {file_entry.path for file_entry in member_files}
    symbols = (
        await db.execute(
            select(Symbol).where(
                Symbol.index_version_id == index_version.id,
                Symbol.file_entry_id.in_([file_entry.id for file_entry in member_files]),
            )
        )
    ).scalars().all()
    incoming, outgoing = await _collect_node_relationships(
        db, index_version, paths, {symbol.id for symbol in symbols}
    )
    languages = sorted({file_entry.language for file_entry in member_files if file_entry.language})
    is_security = any(_is_security_sensitive_name(symbol.name) for symbol in symbols) or _is_security_sensitive_name(module)
    return {
        "node_id": node_id,
        "label": short_name,
        "type": "module",
        "file_path": module,
        "language": ",".join(languages) if languages else None,
        "module": module,
        "qualified_name": module,
        "signature": None,
        "start_line": None,
        "end_line": None,
        "incoming": incoming,
        "outgoing": outgoing,
        "incoming_count": len(incoming),
        "outgoing_count": len(outgoing),
        "change_count": 0,
        "last_modified": None,
        "is_security_sensitive": is_security,
        "plain_english": f"'{short_name}' is an area containing {len(member_files)} files and {len(symbols)} parsed code entities at commit {index_version.commit_sha[:12]}.",
        "what_uses_it": [f"{item['label']} ({item['relation_type']})" for item in incoming[:5]],
        "what_it_uses": [f"{item['label']} ({item['relation_type']})" for item in outgoing[:5]],
        "evidence": [f"Module derived from repository file structure at commit {index_version.commit_sha[:12]}."],
        "impact": (
            f"{len(incoming)} incoming and {len(outgoing)} outgoing relationships were found. "
            "Missing dynamic or unresolved relationships may not appear here."
        ),
    }


async def _get_file_details(node_id: str, index_version: IndexVersion, db: AsyncSession) -> dict:
    file_path = node_id[5:]
    file_entry = (
        await db.execute(
            select(FileEntry).where(
                FileEntry.index_version_id == index_version.id,
                FileEntry.path == file_path,
            )
        )
    ).scalar_one_or_none()
    if not file_entry:
        raise HTTPException(status_code=404, detail="File not found in this snapshot")
    symbols = (
        await db.execute(
            select(Symbol).where(
                Symbol.index_version_id == index_version.id,
                Symbol.file_entry_id == file_entry.id,
            )
        )
    ).scalars().all()
    incoming, outgoing = await _collect_node_relationships(
        db, index_version, {file_path}, {symbol.id for symbol in symbols}
    )
    is_security = any(_is_security_sensitive_name(symbol.name) for symbol in symbols) or _is_security_sensitive_name(file_path)
    short_name = _get_short_name(file_path)
    return {
        "node_id": node_id,
        "label": short_name,
        "type": "file",
        "file_path": file_path,
        "language": file_entry.language,
        "module": _get_module(file_path) if file_entry.is_supported else _get_fallback_module(file_path),
        "qualified_name": file_path,
        "signature": None,
        "start_line": None,
        "end_line": None,
        "incoming": incoming,
        "outgoing": outgoing,
        "incoming_count": len(incoming),
        "outgoing_count": len(outgoing),
        "change_count": 0,
        "last_modified": None,
        "is_security_sensitive": is_security,
        "plain_english": f"'{short_name}' is a {file_entry.language or 'source'} file containing {len(symbols)} parsed functions or classes at commit {index_version.commit_sha[:12]}.",
        "what_uses_it": [f"{item['label']} ({item['relation_type']})" for item in incoming[:5]],
        "what_it_uses": [f"{item['label']} ({item['relation_type']})" for item in outgoing[:5]],
        "evidence": [f"File indexed at commit {index_version.commit_sha[:12]}."],
        "impact": (
            f"{len(incoming)} incoming and {len(outgoing)} outgoing relationships were found. "
            "This static view does not prove runtime reachability."
        ),
    }


# ── Search ──────────────────────────────────────────────────


@router.get("/{repo_id}/architecture-graph/search")
async def search_graph(
    repo_id: str,
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    branch: str | None = Query(None, max_length=255),
    commit_sha: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Search only the selected branch or exact commit snapshot."""
    _, selected_branch, index_version = await _resolve_graph_snapshot(
        db, repo_id, branch, commit_sha
    )
    if not index_version:
        return {
            "results": [],
            "total": 0,
            **_graph_context(None, selected_branch, commit_sha),
        }

    query_lower = q.lower()

    # Search symbols
    sym_result = await db.execute(
        select(Symbol, FileEntry)
        .join(FileEntry, Symbol.file_entry_id == FileEntry.id)
        .where(Symbol.index_version_id == index_version.id)
        .where(
            (func.lower(Symbol.name).contains(query_lower))
            | (func.lower(FileEntry.path).contains(query_lower))
        )
        .limit(limit)
    )

    results = []
    for sym, fe in sym_result.all():
        results.append({
            "node_id": _symbol_node_id(sym),
            "label": sym.name,
            "type": sym.symbol_type.value,
            "file_path": fe.path,
            "module": _get_module(fe.path),
            "language": fe.language,
        })

    # Also search file names
    file_result = await db.execute(
        select(FileEntry).where(
            FileEntry.index_version_id == index_version.id,
            func.lower(FileEntry.path).contains(query_lower),
        ).limit(limit)
    )
    for fe in file_result.scalars().all():
        file_node_id = f"file:{fe.path}"
        if not any(r["node_id"] == file_node_id for r in results):
            results.append({
                "node_id": file_node_id,
                "label": _get_short_name(fe.path),
                "type": "file",
                "file_path": fe.path,
                "module": _get_module(fe.path),
                "language": fe.language,
            })

    return {
        "results": results[:limit],
        "total": len(results),
        **_graph_context(index_version, selected_branch, commit_sha),
    }


# ── Path tracing ─────────────────────────────────────────────


def _trace_snapshot_path(
    symbols: list[Symbol],
    files: list[FileEntry],
    relationships: list[Relationship],
    source: str,
    target: str,
    max_depth: int,
    context: dict[str, Any],
    path_limits: dict[str, Any],
) -> dict[str, Any]:
    symbols_by_id = {symbol.id: symbol for symbol in symbols}
    files_by_id = {file_entry.id: file_entry for file_entry in files}
    known_paths = {file_entry.path for file_entry in files}
    labels: dict[str, dict[str, Any]] = {}
    for symbol in symbols:
        file_entry = files_by_id.get(symbol.file_entry_id)
        labels[_symbol_node_id(symbol)] = {
            "label": symbol.name,
            "type": symbol.symbol_type.value,
            "file_path": file_entry.path if file_entry else None,
        }
    for path in known_paths:
        labels[f"file:{path}"] = {
            "label": _get_short_name(path),
            "type": "file",
            "file_path": path,
        }
        labels[f"mod:{_get_module(path)}"] = {
            "label": _get_module(path).rsplit("/", 1)[-1],
            "type": "module",
            "file_path": _get_module(path),
        }

    adjacency: dict[str, list[tuple[str, Relationship]]] = defaultdict(list)
    for rel in relationships:
        if rel.source_symbol_id in symbols_by_id and rel.target_symbol_id in symbols_by_id:
            adjacency[_symbol_node_id(symbols_by_id[rel.source_symbol_id])].append(
                (_symbol_node_id(symbols_by_id[rel.target_symbol_id]), rel)
            )
        source_path = rel.source_file_path
        target_path = rel.target_file_path
        if not source_path and rel.source_symbol_id in symbols_by_id:
            source_file = files_by_id.get(symbols_by_id[rel.source_symbol_id].file_entry_id)
            source_path = source_file.path if source_file else None
        if not target_path and rel.target_symbol_id in symbols_by_id:
            target_file = files_by_id.get(symbols_by_id[rel.target_symbol_id].file_entry_id)
            target_path = target_file.path if target_file else None
        if source_path in known_paths and target_path in known_paths:
            adjacency[f"file:{source_path}"].append((f"file:{target_path}", rel))
            source_module = _get_module(source_path)
            target_module = _get_module(target_path)
            if source_module != target_module:
                adjacency[f"mod:{source_module}"].append((f"mod:{target_module}", rel))

    for neighbors in adjacency.values():
        neighbors.sort(key=lambda item: (item[0], item[1].id))

    if source not in labels or target not in labels:
        missing = source if source not in labels else target
        return {
            "found": False,
            "steps": [],
            "message": f"Node {missing} is not present in this analyzed snapshot.",
            **context,
            **path_limits,
        }

    if source == target:
        return {
            "found": True,
            "steps": [{
                "node_id": source,
                **labels[source],
                "relation_type": None,
                "evidence_class": None,
                "plain_english": "Starting point and destination are the same.",
            }],
            "message": "The source and destination are the same node.",
            **context,
            **path_limits,
        }

    visited = {source}
    queue: deque[tuple[str, list[tuple[str, Relationship]]]] = deque([(source, [])])
    while queue:
        current, path = queue.popleft()
        if current == target and path:
            steps = [{
                "node_id": source,
                **labels.get(source, {
                    "label": source,
                    "type": "unknown",
                    "file_path": None,
                }),
                "relation_type": None,
                "evidence_class": None,
                "plain_english": "Starting point.",
            }]
            for node_id, rel in path:
                steps.append({
                    "node_id": node_id,
                    **labels.get(node_id, {
                        "label": node_id,
                        "type": "unknown",
                        "file_path": None,
                    }),
                    "relation_type": rel.relation_type.value,
                    "evidence_class": rel.certainty.value,
                    "plain_english": f"Connected by a {rel.certainty.value} {rel.relation_type.value} relationship.",
                })
            return {
                "found": True,
                "steps": steps,
                "message": f"Path found with {len(path)} static relationship step(s).",
                **context,
                **path_limits,
            }
        if len(path) >= max_depth:
            continue
        for neighbor_id, rel in adjacency.get(current, []):
            if neighbor_id not in visited:
                visited.add(neighbor_id)
                queue.append((neighbor_id, path + [(neighbor_id, rel)]))

    return {
        "found": False,
        "steps": [],
        "message": f"No static path found within {max_depth} steps. This does not prove no runtime relationship exists.",
        **context,
        **path_limits,
    }


@router.get("/{repo_id}/architecture-graph/path")
async def trace_path(
    repo_id: str,
    source: str = Query(...),
    target: str = Query(...),
    max_depth: int = Query(5, ge=1, le=10),
    branch: str | None = Query(None, max_length=255),
    commit_sha: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Find a bounded static relationship path inside one exact snapshot."""
    _, selected_branch, index_version = await _resolve_graph_snapshot(
        db, repo_id, branch, commit_sha
    )
    context = _graph_context(index_version, selected_branch, commit_sha)
    if not index_version:
        return {
            "found": False,
            "steps": [],
            "message": "No analyzed snapshot available.",
            **context,
            "max_depth": max_depth,
            "symbols_truncated": False,
            "files_truncated": False,
            "relationships_truncated": False,
            "truncated": False,
        }

    symbol_rows = (
        await db.execute(
            select(Symbol)
            .where(Symbol.index_version_id == index_version.id)
            .order_by(Symbol.id)
            .limit(PATH_MAX_SYMBOLS + 1)
        )
    ).scalars().all()
    file_rows = (
        await db.execute(
            select(FileEntry)
            .where(FileEntry.index_version_id == index_version.id)
            .order_by(FileEntry.path, FileEntry.id)
            .limit(PATH_MAX_FILES + 1)
        )
    ).scalars().all()
    relationship_rows = (
        await db.execute(
            select(Relationship)
            .where(Relationship.index_version_id == index_version.id)
            .order_by(Relationship.id)
            .limit(PATH_MAX_RELATIONSHIPS + 1)
        )
    ).scalars().all()
    symbols_truncated = len(symbol_rows) > PATH_MAX_SYMBOLS
    files_truncated = len(file_rows) > PATH_MAX_FILES
    relationships_truncated = len(relationship_rows) > PATH_MAX_RELATIONSHIPS
    symbols = symbol_rows[:PATH_MAX_SYMBOLS]
    files = file_rows[:PATH_MAX_FILES]
    relationships = relationship_rows[:PATH_MAX_RELATIONSHIPS]
    path_limits = {
        "max_depth": max_depth,
        "symbols_truncated": symbols_truncated,
        "files_truncated": files_truncated,
        "relationships_truncated": relationships_truncated,
        "truncated": symbols_truncated or files_truncated or relationships_truncated,
    }
    return await asyncio.to_thread(
        _trace_snapshot_path,
        symbols,
        files,
        relationships,
        source,
        target,
        max_depth,
        context,
        path_limits,
    )


# ── Unused & orphaned components ─────────────────────────────


@router.get("/{repo_id}/architecture-graph/unused")
async def get_unused_components(
    repo_id: str,
    branch: str | None = Query(None, max_length=255),
    commit_sha: str | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Deterministic unused & orphaned component analysis for one snapshot.

    Pure static analysis over the already-indexed snapshot — no LLM
    involved. Results are cached by (repo, commit_sha, analyzer_version)
    so repeated Architecture page loads do not rescan the same snapshot.
    """
    from prism.core.usage import (
        USAGE_ANALYZER_VERSION,
        UsageFile,
        UsageRelationship,
        UsageSymbol,
        analyze_usage,
        find_unused_dependencies,
        parse_package_json,
        parse_requirements,
    )
    from prism.models import UnusedAnalysis

    repo, selected_branch, index_version = await _resolve_graph_snapshot(
        db, repo_id, branch, commit_sha
    )
    context = _graph_context(index_version, selected_branch, commit_sha)

    if not index_version:
        return {
            "status": "no_snapshot",
            "message": (
                f"No analyzed snapshot exists for commit {commit_sha}."
                if commit_sha
                else "The selected branch has no analyzed snapshot yet."
            ),
            "summary": {},
            "entry_points": [],
            "findings": [],
            "limitations": [],
            "analysis_status": "incomplete",
            **context,
        }

    # Cache hit check — same commit + same analyzer version
    cached = (
        await db.execute(
            select(UnusedAnalysis).where(
                UnusedAnalysis.repository_id == repo_id,
                UnusedAnalysis.commit_sha == index_version.commit_sha,
                UnusedAnalysis.analyzer_version == USAGE_ANALYZER_VERSION,
            )
        )
    ).scalar_one_or_none()
    if cached:
        return {
            **cached.result,
            **context,
            "cached": True,
        }

    # Load full snapshot: FileEntry, Symbol, Relationship
    file_rows = (
        await db.execute(
            select(FileEntry)
            .options(load_only(
                FileEntry.id,
                FileEntry.path,
                FileEntry.language,
                FileEntry.is_supported,
                FileEntry.is_test,
            ))
            .where(FileEntry.index_version_id == index_version.id)
            .order_by(FileEntry.path)
        )
    ).scalars().all()

    _USAGE_SYM_LIMIT = 20_000
    sym_rows = (
        await db.execute(
            select(Symbol)
            .options(load_only(
                Symbol.id,
                Symbol.file_entry_id,
                Symbol.name,
                Symbol.qualified_name,
                Symbol.symbol_type,
                Symbol.start_line,
                Symbol.end_line,
                Symbol.signature,
            ))
            .where(Symbol.index_version_id == index_version.id)
            .order_by(Symbol.id)
            .limit(_USAGE_SYM_LIMIT + 1)
        )
    ).scalars().all()
    sym_truncated = len(sym_rows) > _USAGE_SYM_LIMIT

    _USAGE_REL_LIMIT = 50_000
    rel_rows = (
        await db.execute(
            select(Relationship)
            .options(load_only(
                Relationship.id,
                Relationship.source_symbol_id,
                Relationship.target_symbol_id,
                Relationship.source_symbol_name,
                Relationship.target_symbol_name,
                Relationship.source_file_path,
                Relationship.target_file_path,
                Relationship.relation_type,
                Relationship.certainty,
                Relationship.line_number,
                Relationship.evidence,
            ))
            .where(Relationship.index_version_id == index_version.id)
            .order_by(Relationship.id)
            .limit(_USAGE_REL_LIMIT + 1)
        )
    ).scalars().all()
    rel_truncated = len(rel_rows) > _USAGE_REL_LIMIT

    file_id_map = {fe.id: fe for fe in file_rows}

    usage_files = [
        UsageFile(
            path=fe.path,
            language=fe.language,
            is_supported=fe.is_supported,
            is_test=fe.is_test,
        )
        for fe in file_rows
    ]
    usage_symbols = [
        UsageSymbol(
            id=sym.id,
            file_path=file_id_map[sym.file_entry_id].path
            if sym.file_entry_id in file_id_map
            else "",
            name=sym.name,
            symbol_type=sym.symbol_type.value,
            start_line=sym.start_line,
            end_line=sym.end_line,
            signature=sym.signature,
            qualified_name=sym.qualified_name,
        )
        for sym in sym_rows[:_USAGE_SYM_LIMIT]
        if sym.file_entry_id in file_id_map
    ]
    usage_rels = [
        UsageRelationship(
            source_symbol_id=rel.source_symbol_id,
            target_symbol_id=rel.target_symbol_id,
            source_symbol_name=rel.source_symbol_name,
            target_symbol_name=rel.target_symbol_name,
            source_file_path=rel.source_file_path,
            target_file_path=rel.target_file_path,
            relation_type=rel.relation_type.value,
            certainty=rel.certainty.value,
            line_number=rel.line_number,
            evidence=rel.evidence,
        )
        for rel in rel_rows[:_USAGE_REL_LIMIT]
    ]

    analyzer_current = (
        index_version.analyzer_version == ANALYZER_VERSION
    )
    truncated = sym_truncated or rel_truncated
    # Run pure analysis off the event loop to avoid blocking async workers
    analysis = await asyncio.to_thread(
        analyze_usage,
        usage_files,
        usage_symbols,
        usage_rels,
        analyzer_current=analyzer_current,
        truncated=truncated,
    )

    # ── Dependency category: manifests read from the local mirror ──
    dependency_findings: list[dict] = []
    dependency_limitation: str | None = None
    if repo.mirror_path:
        try:
            from prism.core.git_mirror import GitMirror

            mirror = GitMirror(repo.id, repo.url, repo.mirror_path)
            if mirror.exists:
                import_targets = set(analysis.get("import_targets", ()))

                async def _read_manifest(path: str) -> str | None:
                    try:
                        return await mirror.get_file_content(path, index_version.commit_sha)
                    except Exception:
                        return None

                requirements_text = await _read_manifest("requirements.txt")
                if requirements_text:
                    for unused in find_unused_dependencies(
                        parse_requirements(requirements_text), import_targets
                    ):
                        unused["component"] = f"requirements.txt:{unused['name']}"
                        unused["component_type"] = "dependency"
                        unused["file_path"] = "requirements.txt"
                        unused["category"] = "unused_dependency"
                        unused["reachable_from_entry"] = False
                        unused["commit_sha"] = index_version.commit_sha
                        unused["analyzer"] = f"prism-{USAGE_ANALYZER_VERSION}"
                        unused["node_id"] = None
                        unused["start_line"] = None
                        unused["end_line"] = None
                        unused["incoming_references"] = 0
                        unused["outgoing_relationships"] = 0
                        dependency_findings.append(unused)

                package_text = await _read_manifest("package.json")
                if package_text:
                    runtime, dev = parse_package_json(package_text)
                    for is_dev, declared in ((False, runtime), (True, dev)):
                        for unused in find_unused_dependencies(
                            declared, import_targets, is_dev=is_dev
                        ):
                            unused["component"] = f"package.json:{unused['name']}"
                            unused["component_type"] = "dependency"
                            unused["file_path"] = "package.json"
                            unused["category"] = "unused_dependency"
                            unused["reachable_from_entry"] = False
                            unused["commit_sha"] = index_version.commit_sha
                            unused["analyzer"] = f"prism-{USAGE_ANALYZER_VERSION}"
                            unused["node_id"] = None
                            unused["start_line"] = None
                            unused["end_line"] = None
                            unused["incoming_references"] = 0
                            unused["outgoing_relationships"] = 0
                            dependency_findings.append(unused)
        except Exception:
            dependency_limitation = (
                "Dependency manifests could not be read from the local mirror, "
                "so the unused-dependency category is not covered for this snapshot."
            )

    commit_sha_actual = index_version.commit_sha
    serialized_findings = [
        f.as_dict(commit_sha_actual) for f in analysis["findings"]
    ] + dependency_findings

    limitations_all = analysis["limitations"] + (
        [dependency_limitation] if dependency_limitation else []
    )

    dep_summary: dict = {
        "unused_dependencies": len([f for f in dependency_findings if f["category"] == "unused_dependency"]),
    }
    merged_summary = {**analysis["summary"], **dep_summary}

    result_payload = {
        "summary": merged_summary,
        "entry_points": analysis["entry_points"],
        "findings": serialized_findings,
        "reachable_files": analysis["reachable_files"],
        "analysis_status": analysis["analysis_status"],
        "limitations": limitations_all,
        "sym_truncated": sym_truncated,
        "rel_truncated": rel_truncated,
    }

    # Cache the result (upsert)
    try:
        db.add(UnusedAnalysis(
            repository_id=repo_id,
            commit_sha=commit_sha_actual,
            analyzer_version=USAGE_ANALYZER_VERSION,
            result=result_payload,
        ))
        await db.commit()
    except Exception:
        await db.rollback()
        # Non-fatal — serve the result even if caching fails

    return {
        **result_payload,
        **context,
        "cached": False,
    }
