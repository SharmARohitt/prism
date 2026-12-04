"""Tests for the unused & orphaned component analysis feature.

Covers every Phase 7 scenario:
  - Genuinely unreferenced file
  - Function with no incoming calls
  - Component reachable through multiple files
  - Framework-registered component (entry-point name heuristic)
  - Dynamic import host
  - Public API / export
  - Test-only reference
  - Disconnected module
  - Incomplete index
  - Multi-language snapshot
  - New commit that changes component reachability
  - Historical index/version isolation

All tests use the same DB seeding style as test_graph_intelligence.py and
confirm that the existing graph API and Architecture page remain unaffected.
"""

from __future__ import annotations

import pytest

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
from prism.models import (
    Branch,
    BranchSyncStatus,
    Commit,
    FileEntry,
    IndexStatus,
    IndexVersion,
    RelationCertainty,
    RelationType,
    Relationship,
    RepoProvider,
    Repository,
    Symbol,
    SymbolType,
    UnusedAnalysis,
    branch_commits,
)
from prism.worker.branches import ANALYZER_VERSION

# ── Shared SHA constants ─────────────────────────────────────

SHA_A = "a" * 40
SHA_B = "b" * 40

# ── Pure-unit tests (analyze_usage directly) ────────────────


def _file(path: str, language: str = "python", is_supported: bool = True, is_test: bool = False) -> UsageFile:
    return UsageFile(path=path, language=language, is_supported=is_supported, is_test=is_test)


def _sym(id: str, file_path: str, name: str, sym_type: str = "function",
         start_line: int = 1, end_line: int = 5) -> UsageSymbol:
    return UsageSymbol(id=id, file_path=file_path, name=name, symbol_type=sym_type,
                       start_line=start_line, end_line=end_line)


def _rel(src_path: str, tgt_path: str, rel_type: str = "imports",
         src_sym: str | None = None, tgt_sym: str | None = None,
         tgt_sym_name: str | None = None) -> UsageRelationship:
    return UsageRelationship(
        source_symbol_id=src_sym,
        target_symbol_id=tgt_sym,
        source_symbol_name=None,
        target_symbol_name=tgt_sym_name,
        source_file_path=src_path,
        target_file_path=tgt_path,
        relation_type=rel_type,
        certainty="inferred",
    )


# ── 1. Genuinely unreferenced file ──────────────────────────

def test_unreferenced_file_is_found():
    files = [
        _file("src/main.py"),        # entry point
        _file("src/orphan.py"),      # genuinely unused
    ]
    relationships: list[UsageRelationship] = []
    result = analyze_usage(files, [], relationships)
    finding_paths = {f.file_path for f in result["findings"] if f.category == "unused_file"}
    assert "src/orphan.py" in finding_paths
    assert "src/main.py" not in finding_paths


# ── 2. Function with no incoming calls ──────────────────────

def test_symbol_with_no_incoming_calls_is_found():
    files = [_file("app/main.py"), _file("app/helpers.py")]
    syms = [
        _sym("s1", "app/helpers.py", "dead_helper"),
    ]
    relationships = [
        _rel("app/main.py", "app/helpers.py", "imports"),
    ]
    result = analyze_usage(files, syms, relationships)
    # helpers.py itself IS reachable via main.py
    sym_findings = [f for f in result["findings"] if f.category == "unused_symbol"]
    sym_names = {f.name for f in sym_findings}
    assert "dead_helper" in sym_names


# ── 3. Component reachable through multiple files ───────────

def test_multiply_reachable_component_not_flagged():
    files = [
        _file("app/index.ts"),       # entry
        _file("app/module_a.ts"),    # depends on shared
        _file("app/module_b.ts"),    # also depends on shared
        _file("app/shared.ts"),      # used by both
    ]
    relationships = [
        _rel("app/index.ts", "app/module_a.ts", "imports"),
        _rel("app/index.ts", "app/module_b.ts", "imports"),
        _rel("app/module_a.ts", "app/shared.ts", "imports"),
        _rel("app/module_b.ts", "app/shared.ts", "imports"),
    ]
    result = analyze_usage(files, [], relationships)
    unused_paths = {f.file_path for f in result["findings"] if f.category == "unused_file"}
    assert "app/shared.ts" not in unused_paths
    assert "app/module_a.ts" not in unused_paths


# ── 4. Framework-registered component ───────────────────────

def test_entry_point_symbol_name_excludes_from_dead_code():
    files = [_file("server/main.py")]
    syms = [_sym("s1", "server/main.py", "run")]   # 'run' is a known entry-point name
    result = analyze_usage(files, syms, [])
    # 'run' should not appear in unused findings at high confidence
    high_sym_findings = [
        f for f in result["findings"]
        if f.category in ("unused_symbol",) and f.confidence == "high" and f.name == "run"
    ]
    assert len(high_sym_findings) == 0


def test_framework_path_component_recognized_as_entry():
    files = [
        _file("app/routes/users.ts"),    # Next.js / Express route pattern
        _file("app/pages/index.tsx"),    # Next.js pages
        _file("app/api/auth.ts"),        # API route
        _file("lib/orphan.ts"),          # truly orphaned
    ]
    result = analyze_usage(files, [], [])
    entry_paths = {ep["path"] for ep in result["entry_points"]}
    assert "app/routes/users.ts" in entry_paths
    assert "app/pages/index.tsx" in entry_paths
    assert "app/api/auth.ts" in entry_paths


# ── 5. Dynamic import host ───────────────────────────────────

def test_dynamic_import_area_lowers_confidence():
    files = [
        _file("src/main.py"),
        _file("src/plugins/plugin_a.py"),   # could be loaded dynamically
    ]
    syms = [
        _sym("s1", "src/main.py", "loader"),
    ]
    # main.py calls import_module (dynamic import)
    relationships = [
        UsageRelationship(
            source_symbol_id="s1",
            target_symbol_id=None,
            source_symbol_name="loader",
            target_symbol_name="import_module",
            source_file_path="src/main.py",
            target_file_path=None,
            relation_type="calls",
            certainty="inferred",
        ),
    ]
    result = analyze_usage(files, [], relationships)
    plugin_findings = [
        f for f in result["findings"]
        if f.file_path == "src/plugins/plugin_a.py"
    ]
    # Must not be high confidence since the host uses dynamic imports
    for f in plugin_findings:
        assert f.confidence != "high", (
            f"Plugin should not be high-confidence dead: {f}"
        )


# ── 6. Public API / export ───────────────────────────────────

def test_public_package_api_root_not_marked_high_confidence():
    # setup.py present → top-level package is a public API surface
    files = [
        _file("setup.py"),
        _file("mypackage/__init__.py"),
        _file("mypackage/core.py"),
    ]
    result = analyze_usage(files, [], [])
    pkg_findings = [
        f for f in result["findings"]
        if f.file_path and f.file_path.startswith("mypackage/")
        and f.confidence == "high"
    ]
    assert len(pkg_findings) == 0


# ── 7. Test-only reference ───────────────────────────────────

def test_symbol_used_only_in_tests_is_categorized_correctly():
    files = [
        _file("app/main.py"),
        _file("app/utils.py"),
        _file("tests/test_utils.py", is_test=True),
    ]
    syms = [
        _sym("s_utils", "app/utils.py", "helper_fn"),
    ]
    # Only a test file imports this symbol
    relationships = [
        _rel("app/main.py", "app/utils.py", "imports"),
        UsageRelationship(
            source_symbol_id=None,
            target_symbol_id="s_utils",
            source_symbol_name="test_helper",
            target_symbol_name="helper_fn",
            source_file_path="tests/test_utils.py",
            target_file_path="app/utils.py",
            relation_type="calls",
            certainty="inferred",
        ),
    ]
    result = analyze_usage(files, syms, relationships)
    test_only = [f for f in result["findings"] if f.category == "test_only_symbol"]
    assert any(f.name == "helper_fn" for f in test_only)


# ── 8. Disconnected module ───────────────────────────────────

def test_orphaned_module_detected():
    files = [
        _file("app/main.py"),           # entry
        _file("app/routes/api.py"),     # connected
        _file("legacy/old_service.py"), # fully disconnected module
        _file("legacy/helper.py"),      # also in legacy module
    ]
    relationships = [
        _rel("app/main.py", "app/routes/api.py", "imports"),
    ]
    result = analyze_usage(files, [], relationships)
    orphan_names = {f.component for f in result["findings"] if f.category == "orphaned_module"}
    assert "legacy" in orphan_names


# ── 9. Incomplete index ──────────────────────────────────────

def test_incomplete_index_lowers_confidence():
    files = [_file("app/main.py"), _file("app/unused.py")]
    result = analyze_usage(files, [], [], analyzer_current=False, truncated=False)
    high_conf = [f for f in result["findings"] if f.confidence == "high"]
    # With a stale analyzer, no finding should be high confidence
    assert len(high_conf) == 0
    assert result["analysis_status"] == "incomplete"


def test_truncated_index_marks_incomplete():
    files = [_file("app/main.py"), _file("app/orphan.py")]
    result = analyze_usage(files, [], [], analyzer_current=True, truncated=True)
    assert result["analysis_status"] == "incomplete"
    assert any("exceeded analysis limits" in lim for lim in result["limitations"])


# ── 10. Multi-language snapshot ──────────────────────────────

def test_multi_language_snapshot():
    files = [
        _file("server/main.py", language="python"),
        _file("server/unused_py.py", language="python"),
        _file("client/index.ts", language="typescript"),
        _file("client/unused_ts.ts", language="typescript"),
    ]
    relationships = [
        _rel("server/main.py", "server/unused_py.py"),   # connected
    ]
    result = analyze_usage(files, [], relationships)
    unused_paths = {f.file_path for f in result["findings"] if f.category == "unused_file"}
    # unused_ts.ts has no connections and is not an entry
    assert "client/unused_ts.ts" in unused_paths


# ── 11. No entry points → low confidence ────────────────────

def test_no_entry_points_forces_low_confidence():
    files = [_file("lib/core.py"), _file("lib/utils.py")]
    result = analyze_usage(files, [], [])
    assert result["analysis_status"] == "incomplete"
    for f in result["findings"]:
        assert f.confidence != "high"


# ── 12. Version isolation (HTTP test) ───────────────────────

async def _seed_usage_snapshot(session, sha: str, index_id: str, files: list[tuple], rels: list[tuple]) -> None:
    """Helper for HTTP tests: seed a minimal index snapshot."""
    session.add(Repository(
        id="usage-repo", url="https://example.com/u/r.git",
        provider=RepoProvider.GITHUB, full_name="u/r",
        default_branch="main", selected_branch="main",
        mirror_path="/tmp/usage-repo",
    ))
    session.add_all([
        Branch(id="main-branch", repository_id="usage-repo", name="main",
               head_commit_sha=sha, analyzed_commit_sha=sha,
               is_default=True, sync_status=BranchSyncStatus.SYNCED),
        IndexVersion(id=index_id, repository_id="usage-repo",
                     commit_sha=sha, branch_name="main",
                     analyzer_version=ANALYZER_VERSION,
                     status=IndexStatus.COMPLETED),
    ])
    await session.flush()
    session.add(Commit(id=f"commit-{sha[:6]}", repository_id="usage-repo", sha=sha, message="test"))
    await session.flush()
    await session.execute(branch_commits.insert().values(
        branch_id="main-branch", commit_id=f"commit-{sha[:6]}"
    ))
    for path, language in files:
        session.add(FileEntry(
            id=f"{index_id}-{path}", index_version_id=index_id,
            path=path, content_hash=f"{index_id}-{path}",
            language=language, is_supported=True, is_test=False,
        ))
    await session.flush()
    for src, tgt, rel_type in rels:
        session.add(Relationship(
            id=f"{index_id}-rel-{src}-{tgt}",
            index_version_id=index_id,
            source_file_path=src, target_file_path=tgt,
            relation_type=RelationType(rel_type),
            certainty=RelationCertainty.INFERRED,
        ))
    await session.commit()


@pytest.mark.asyncio
async def test_unused_endpoint_returns_200_with_snapshot(client, db_session):
    await _seed_usage_snapshot(
        db_session,
        SHA_A,
        "usage-idx-a",
        [("main.py", "python"), ("orphan.py", "python")],
        [],  # no relationships: orphan.py has nothing
    )
    resp = await client.get(
        "/api/repositories/usage-repo/architecture-graph/unused?branch=main"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "findings" in body
    assert "summary" in body
    assert body["summary"]["files_scanned"] == 2


@pytest.mark.asyncio
async def test_unused_endpoint_caches_result(client, db_session):
    """Second request must return cached=True."""
    await _seed_usage_snapshot(
        db_session, SHA_A, "usage-idx-a",
        [("main.py", "python"), ("orphan.py", "python")], [],
    )
    await client.get("/api/repositories/usage-repo/architecture-graph/unused?branch=main")
    second = await client.get(
        "/api/repositories/usage-repo/architecture-graph/unused?branch=main"
    )
    assert second.status_code == 200
    # Second call should hit the cache
    assert second.json().get("cached") is True


@pytest.mark.asyncio
async def test_unused_endpoint_no_snapshot_returns_graceful_response(client, db_session):
    """When no snapshot exists, the endpoint returns a usable response (not 500)."""
    session = db_session
    session.add(Repository(
        id="no-snap-repo", url="https://example.com/u/r2.git",
        provider=RepoProvider.GITHUB, full_name="u/r2",
        default_branch="main", selected_branch="main",
        mirror_path="/tmp/no-snap",
    ))
    session.add(Branch(
        id="ns-branch", repository_id="no-snap-repo", name="main",
        head_commit_sha=SHA_A, analyzed_commit_sha=None,
        is_default=True, sync_status=BranchSyncStatus.SYNCED,
    ))
    await session.commit()
    resp = await client.get(
        "/api/repositories/no-snap-repo/architecture-graph/unused?branch=main"
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "no_snapshot"


@pytest.mark.asyncio
async def test_historical_version_isolation(client, db_session):
    """Results for one commit SHA must not bleed into another snapshot."""
    # Seed TWO distinct snapshots
    session = db_session
    session.add(Repository(
        id="iso-repo", url="https://example.com/u/iso.git",
        provider=RepoProvider.GITHUB, full_name="u/iso",
        default_branch="main", selected_branch="main",
        mirror_path="/tmp/iso-repo",
    ))
    for sha, idx_id, files in [
        (SHA_A, "iso-idx-a", [("file_a.py", "python"), ("orphan_a.py", "python")]),
        (SHA_B, "iso-idx-b", [("file_b.py", "python"), ("orphan_b.py", "python")]),
    ]:
        session.add_all([
            Branch(
                id=f"iso-branch-{sha[:4]}", repository_id="iso-repo",
                name=f"branch-{sha[:4]}", head_commit_sha=sha,
                analyzed_commit_sha=sha, sync_status=BranchSyncStatus.SYNCED,
            ),
            IndexVersion(
                id=idx_id, repository_id="iso-repo",
                commit_sha=sha, branch_name=f"branch-{sha[:4]}",
                analyzer_version=ANALYZER_VERSION,
                status=IndexStatus.COMPLETED,
            ),
        ])
        await session.flush()
        session.add(Commit(id=f"iso-commit-{sha[:6]}", repository_id="iso-repo", sha=sha, message="x"))
        await session.flush()
        await session.execute(branch_commits.insert().values(
            branch_id=f"iso-branch-{sha[:4]}", commit_id=f"iso-commit-{sha[:6]}"
        ))
        for path, lang in files:
            session.add(FileEntry(
                id=f"{idx_id}-{path}", index_version_id=idx_id,
                path=path, content_hash=f"{idx_id}-{path}",
                language=lang, is_supported=True, is_test=False,
            ))
        await session.flush()
    await session.commit()

    resp_a = await client.get(
        f"/api/repositories/iso-repo/architecture-graph/unused"
        f"?branch=branch-{SHA_A[:4]}"
    )
    resp_b = await client.get(
        f"/api/repositories/iso-repo/architecture-graph/unused"
        f"?branch=branch-{SHA_B[:4]}"
    )
    assert resp_a.status_code == 200
    assert resp_b.status_code == 200
    snapshot_a = resp_a.json()["snapshot"]["commit_sha"]
    snapshot_b = resp_b.json()["snapshot"]["commit_sha"]
    assert snapshot_a == SHA_A
    assert snapshot_b == SHA_B
    # Files from snapshot A must not appear in snapshot B results
    finding_paths_a = {f["file_path"] for f in resp_a.json()["findings"]}
    finding_paths_b = {f["file_path"] for f in resp_b.json()["findings"]}
    # orphan_a.py belongs to snapshot A only
    assert "orphan_a.py" not in finding_paths_b


@pytest.mark.asyncio
async def test_reachability_changes_with_new_commit(client, db_session):
    """A file unused in an older snapshot but connected in a newer one is not flagged."""
    session = db_session
    session.add(Repository(
        id="reach-repo", url="https://example.com/u/reach.git",
        provider=RepoProvider.GITHUB, full_name="u/reach",
        default_branch="main", selected_branch="main",
        mirror_path="/tmp/reach-repo",
    ))
    # Old snapshot: orphan.py has no edges
    session.add_all([
        Branch(
            id="reach-old", repository_id="reach-repo", name="old",
            head_commit_sha=SHA_A, analyzed_commit_sha=SHA_A,
            sync_status=BranchSyncStatus.SYNCED,
        ),
        IndexVersion(
            id="reach-idx-old", repository_id="reach-repo",
            commit_sha=SHA_A, branch_name="old",
            analyzer_version=ANALYZER_VERSION, status=IndexStatus.COMPLETED,
        ),
    ])
    await session.flush()
    session.add(Commit(id="reach-c-a", repository_id="reach-repo", sha=SHA_A, message="old"))
    await session.flush()
    await session.execute(branch_commits.insert().values(branch_id="reach-old", commit_id="reach-c-a"))
    for path in ("main.py", "orphan.py"):
        session.add(FileEntry(
            id=f"old-{path}", index_version_id="reach-idx-old",
            path=path, content_hash=f"old-{path}",
            language="python", is_supported=True, is_test=False,
        ))
    await session.flush()
    # No relationships in old snapshot

    # New snapshot: main.py now imports orphan.py
    session.add_all([
        Branch(
            id="reach-new", repository_id="reach-repo", name="new",
            head_commit_sha=SHA_B, analyzed_commit_sha=SHA_B,
            sync_status=BranchSyncStatus.SYNCED,
        ),
        IndexVersion(
            id="reach-idx-new", repository_id="reach-repo",
            commit_sha=SHA_B, branch_name="new",
            analyzer_version=ANALYZER_VERSION, status=IndexStatus.COMPLETED,
        ),
    ])
    await session.flush()
    session.add(Commit(id="reach-c-b", repository_id="reach-repo", sha=SHA_B, message="new"))
    await session.flush()
    await session.execute(branch_commits.insert().values(branch_id="reach-new", commit_id="reach-c-b"))
    for path in ("main.py", "orphan.py"):
        session.add(FileEntry(
            id=f"new-{path}", index_version_id="reach-idx-new",
            path=path, content_hash=f"new-{path}",
            language="python", is_supported=True, is_test=False,
        ))
    await session.flush()
    session.add(Relationship(
        id="reach-rel", index_version_id="reach-idx-new",
        source_file_path="main.py", target_file_path="orphan.py",
        relation_type=RelationType.IMPORTS, certainty=RelationCertainty.INFERRED,
    ))
    await session.commit()

    old_resp = await client.get(
        "/api/repositories/reach-repo/architecture-graph/unused?branch=old"
    )
    new_resp = await client.get(
        "/api/repositories/reach-repo/architecture-graph/unused?branch=new"
    )
    assert old_resp.status_code == 200
    assert new_resp.status_code == 200

    old_unused = {f["file_path"] for f in old_resp.json()["findings"] if f["category"] == "unused_file"}
    new_unused = {f["file_path"] for f in new_resp.json()["findings"] if f["category"] == "unused_file"}

    assert "orphan.py" in old_unused
    assert "orphan.py" not in new_unused


# ── Existing graph API unaffected ────────────────────────────

@pytest.mark.asyncio
async def test_existing_graph_endpoint_unaffected(client, db_session):
    """The main architecture-graph endpoint still works after the new additions."""
    await _seed_usage_snapshot(
        db_session, SHA_A, "compat-idx",
        [("main.py", "python")], [],
    )
    resp = await client.get(
        "/api/repositories/usage-repo/architecture-graph?level=file&branch=main"
    )
    assert resp.status_code == 200
    assert "nodes" in resp.json()
    assert "edges" in resp.json()


# ── Dependency manifest unit tests ───────────────────────────

def test_parse_requirements_txt():
    text = """
# header
requests>=2.28
flask==2.3.0
-r other.txt
numpy~=1.24
"""
    names = parse_requirements(text)
    assert "requests" in names
    assert "flask" in names
    assert "numpy" in names


def test_parse_package_json():
    import json
    data = {
        "dependencies": {"react": "18.3.1", "next": "14.2.35"},
        "devDependencies": {"eslint": "8.0.0", "prettier": "3.0.0"},
    }
    runtime, dev = parse_package_json(json.dumps(data))
    assert "react" in runtime
    assert "next" in runtime
    assert "eslint" in dev
    assert "prettier" in dev


def test_find_unused_dependencies_basic():
    declared = ["requests", "flask", "numpy", "obsolete-lib"]
    imported = {"requests", "flask", "numpy"}
    unused = find_unused_dependencies(declared, imported)
    unused_names = {u["name"] for u in unused}
    assert "obsolete-lib" in unused_names
    assert "requests" not in unused_names
    assert "flask" not in unused_names


def test_find_unused_dependencies_dev_tools_excluded():
    declared = ["pytest", "eslint", "black", "my-real-dep"]
    imported: set[str] = set()
    unused = find_unused_dependencies(declared, imported, is_dev=True)
    names = {u["name"] for u in unused}
    assert "pytest" not in names
    assert "eslint" not in names
    assert "my-real-dep" in names


def test_find_unused_dependencies_alias():
    """beautifulsoup4 is imported as bs4."""
    declared = ["beautifulsoup4", "pillow"]
    imported = {"bs4", "PIL"}
    unused = find_unused_dependencies(declared, imported)
    assert len(unused) == 0


def test_normalize_import_target_python_from_form():
    """'fastapi import APIRouter' (from fastapi import APIRouter) resolves to 'fastapi'."""
    from prism.core.usage import _normalize_import_target

    assert "fastapi" in _normalize_import_target("fastapi import APIRouter")
    assert "prism" in _normalize_import_target("prism.core.usage import analyze_usage")
    assert "react" in _normalize_import_target("react from \"react\"")
    assert "express" in _normalize_import_target("express")
