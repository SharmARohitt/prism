"""Regression tests for snapshot-aware architecture and commit impact graphs."""

from __future__ import annotations

import pytest

from prism.models import (
    Branch,
    BranchSyncStatus,
    Commit,
    CommitFileChange,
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
    branch_commits,
)
from prism.worker.branches import ANALYZER_VERSION

MAIN_SHA = "a" * 40
FEATURE_SHA = "b" * 40


async def _seed_snapshots(session):
    session.add(Repository(
        id="graph-repo",
        url="https://example.com/team/graph.git",
        provider=RepoProvider.GITHUB,
        full_name="team/graph",
        default_branch="master",
        selected_branch="feature",
        mirror_path="/tmp/graph-repo",
    ))
    session.add_all([
        Branch(
            id="master-branch",
            repository_id="graph-repo",
            name="master",
            head_commit_sha=MAIN_SHA,
            analyzed_commit_sha=MAIN_SHA,
            is_default=True,
            sync_status=BranchSyncStatus.SYNCED,
        ),
        Branch(
            id="feature-branch",
            repository_id="graph-repo",
            name="feature",
            head_commit_sha=FEATURE_SHA,
            analyzed_commit_sha=FEATURE_SHA,
            sync_status=BranchSyncStatus.SYNCED,
        ),
        IndexVersion(
            id="main-index",
            repository_id="graph-repo",
            commit_sha=MAIN_SHA,
            branch_name="master",
            analyzer_version=ANALYZER_VERSION,
            status=IndexStatus.COMPLETED,
        ),
        IndexVersion(
            id="feature-index",
            repository_id="graph-repo",
            commit_sha=FEATURE_SHA,
            branch_name="feature",
            analyzer_version=ANALYZER_VERSION,
            status=IndexStatus.COMPLETED,
        ),
    ])
    await session.flush()
    session.add(Commit(
        id="feature-commit",
        repository_id="graph-repo",
        sha=FEATURE_SHA,
        message="Feature change",
    ))
    await session.flush()
    await session.execute(branch_commits.insert().values(
        branch_id="feature-branch",
        commit_id="feature-commit",
    ))

    for index_id, prefix, changed_file in (
        ("main-index", "main", "main.py"),
        ("feature-index", "feature", "feature.py"),
    ):
        for path in (changed_file, "shared.py", "consumer.py", "telemetry.py", "auth.py"):
            session.add(FileEntry(
                id=f"{prefix}-{path}",
                index_version_id=index_id,
                path=path,
                content_hash=f"{prefix}-{path}",
                language="python",
                is_supported=True,
            ))
        await session.flush()
        for path in (changed_file, "shared.py", "consumer.py", "telemetry.py", "auth.py"):
            session.add(Symbol(
                id=f"{prefix}-symbol-{path}",
                index_version_id=index_id,
                file_entry_id=f"{prefix}-{path}",
                name=path.removesuffix(".py"),
                qualified_name=path.removesuffix(".py"),
                symbol_type=SymbolType.FUNCTION,
                start_line=1,
                end_line=2,
                signature=f"def {path.removesuffix('.py')}():",
                content_hash=f"{prefix}-{path}",
                docstring=f"Implementation of {path}",
            ))
        await session.flush()
        session.add_all([
            _relationship(prefix, changed_file, "shared.py", RelationType.CALLS),
            _relationship(prefix, changed_file, "shared.py", RelationType.IMPORTS),
            _relationship(prefix, "shared.py", "consumer.py", RelationType.REFERENCES),
            _relationship(prefix, "consumer.py", "telemetry.py", RelationType.DEPENDS_ON),
            _relationship(prefix, changed_file, "auth.py", RelationType.PROTECTED_BY),
        ])

    session.add(CommitFileChange(
        id="feature-change",
        repository_id="graph-repo",
        commit_sha=FEATURE_SHA,
        path="feature.py",
        status="modified",
        additions=4,
        deletions=2,
    ))
    await session.commit()


def _relationship(prefix, source, target, relation_type):
    suffix = f"{source}-{target}-{relation_type.value}"
    return Relationship(
        id=f"{prefix}-{suffix}",
        index_version_id=f"{prefix}-index",
        source_symbol_id=f"{prefix}-symbol-{source}",
        target_symbol_id=f"{prefix}-symbol-{target}",
        source_file_path=source,
        target_file_path=target,
        relation_type=relation_type,
        certainty=(
            RelationCertainty.STATICALLY_VERIFIED
            if relation_type == RelationType.CALLS
            else RelationCertainty.INFERRED
        ),
        evidence=f"Static {relation_type.value} evidence",
        line_number=1,
    )


@pytest.mark.asyncio
async def test_selected_branch_and_historical_commit_use_distinct_snapshots(client, db_session):
    await _seed_snapshots(db_session)

    selected = await client.get("/api/repositories/graph-repo/architecture-graph?level=file")
    assert selected.status_code == 200
    assert selected.json()["snapshot"]["commit_sha"] == FEATURE_SHA
    assert "file:feature.py" in {node["id"] for node in selected.json()["nodes"]}
    assert "file:main.py" not in {node["id"] for node in selected.json()["nodes"]}

    historical = await client.get(
        f"/api/repositories/graph-repo/architecture-graph?level=file&commit_sha={MAIN_SHA}"
    )
    assert historical.status_code == 200
    assert historical.json()["snapshot"]["commit_sha"] == MAIN_SHA
    assert "file:main.py" in {node["id"] for node in historical.json()["nodes"]}
    assert "file:feature.py" not in {node["id"] for node in historical.json()["nodes"]}

    missing = await client.get(
        f"/api/repositories/graph-repo/architecture-graph?commit_sha={'c' * 40}"
    )
    assert missing.status_code == 200
    assert missing.json()["snapshot"] is None
    assert missing.json()["nodes"] == []


@pytest.mark.asyncio
async def test_symbol_nodes_are_snapshot_scoped_and_edges_keep_relationship_types(client, db_session):
    await _seed_snapshots(db_session)

    graph = await client.get(
        "/api/repositories/graph-repo/architecture-graph?level=file&branch=feature"
    )
    pair_edges = [
        edge for edge in graph.json()["edges"]
        if edge["source"] == "file:feature.py" and edge["target"] == "file:shared.py"
    ]
    assert {edge["relation_type"] for edge in pair_edges} == {"calls", "imports"}
    assert {edge["evidence_class"] for edge in pair_edges} == {"statically_verified", "inferred"}
    assert {edge["evidence"] for edge in pair_edges} == {
        "Static calls evidence",
        "Static imports evidence",
    }

    symbols = await client.get(
        "/api/repositories/graph-repo/architecture-graph?level=symbol&branch=feature"
    )
    node_id = symbols.json()["nodes"][0]["id"]
    assert node_id.startswith("symbol:feature-index:")
    details = await client.get(
        "/api/repositories/graph-repo/architecture-graph/node",
        params={"node_id": node_id, "branch": "feature"},
    )
    assert details.status_code == 200
    assert details.json()["snapshot"]["commit_sha"] == FEATURE_SHA

    stale = await client.get(
        "/api/repositories/graph-repo/architecture-graph/node",
        params={"node_id": node_id, "branch": "master"},
    )
    assert stale.status_code == 409


@pytest.mark.asyncio
async def test_file_details_include_real_relationships(client, db_session):
    await _seed_snapshots(db_session)
    response = await client.get(
        "/api/repositories/graph-repo/architecture-graph/node",
        params={"node_id": "file:feature.py", "branch": "feature"},
    )
    assert response.status_code == 200
    details = response.json()
    assert details["language"] == "python"
    assert {item["relation_type"] for item in details["outgoing"]} == {
        "calls", "imports", "protected_by",
    }


@pytest.mark.asyncio
async def test_commit_impact_marks_changed_direct_and_indirect_components(client, db_session):
    await _seed_snapshots(db_session)
    response = await client.get(
        "/api/repositories/graph-repo/architecture-graph/impact",
        params={"commit_sha": FEATURE_SHA},
    )
    assert response.status_code == 200
    impact = response.json()
    depths = {node["file_path"]: node["impact_depth"] for node in impact["nodes"]}
    assert depths["feature.py"] == 0
    assert depths["shared.py"] == 1
    assert depths["auth.py"] == 1
    assert depths["consumer.py"] == 2
    assert "telemetry.py" not in depths
    assert impact["changed_components"] == [{
        "path": "feature.py",
        "status": "modified",
        "additions": 4,
        "deletions": 2,
    }]
    assert impact["security_controls"]
    assert impact["snapshot"]["commit_sha"] == FEATURE_SHA
    assert all("runtime reachability" in item for item in impact["coverage"]["limitations"] if "Static" in item)

    response = await client.get(
        "/api/repositories/graph-repo/architecture-graph/impact",
        params={"commit_sha": FEATURE_SHA, "branch": "feature"},
    )
    assert response.status_code == 200
    branch_impact = response.json()
    assert branch_impact["branch"]["name"] == "feature"
    assert branch_impact["impact_snapshot_sha"] == FEATURE_SHA
    assert any("selected branch" in item for item in branch_impact["coverage"]["limitations"])

    response = await client.get(
        "/api/repositories/graph-repo/architecture-graph/impact",
        params={"commit_sha": FEATURE_SHA, "branch": "master"},
    )
    assert response.status_code == 409


@pytest.mark.asyncio
async def test_bounded_graph_is_deterministic_and_has_no_dangling_edges(client, db_session):
    await _seed_snapshots(db_session)

    first = await client.get(
        "/api/repositories/graph-repo/architecture-graph",
        params={"level": "file", "branch": "feature", "limit": 1},
    )
    second = await client.get(
        "/api/repositories/graph-repo/architecture-graph",
        params={"level": "file", "branch": "feature", "limit": 1},
    )
    assert first.status_code == 200
    assert first.json() == second.json()
    assert first.json()["nodes_truncated"] is True
    assert first.json()["relationships_truncated"] is True
    node_ids = {node["id"] for node in first.json()["nodes"]}
    assert all(edge["source"] in node_ids and edge["target"] in node_ids for edge in first.json()["edges"])

    symbols = await client.get(
        "/api/repositories/graph-repo/architecture-graph",
        params={"level": "symbol", "branch": "feature"},
    )
    assert all("is_possibly_dead" in node for node in symbols.json()["nodes"])


@pytest.mark.asyncio
async def test_path_trace_reports_depth_identity_and_unknown_nodes(client, db_session):
    await _seed_snapshots(db_session)

    shallow = await client.get(
        "/api/repositories/graph-repo/architecture-graph/path",
        params={"source": "file:feature.py", "target": "file:telemetry.py", "max_depth": 2, "branch": "feature"},
    )
    assert shallow.json()["found"] is False
    assert shallow.json()["max_depth"] == 2

    traced = await client.get(
        "/api/repositories/graph-repo/architecture-graph/path",
        params={"source": "file:feature.py", "target": "file:telemetry.py", "max_depth": 3, "branch": "feature"},
    )
    assert traced.json()["found"] is True
    assert len(traced.json()["steps"]) == 4
    assert traced.json()["snapshot"]["commit_sha"] == FEATURE_SHA

    same = await client.get(
        "/api/repositories/graph-repo/architecture-graph/path",
        params={"source": "file:feature.py", "target": "file:feature.py", "branch": "feature"},
    )
    assert same.json()["found"] is True
    assert len(same.json()["steps"]) == 1

    unknown = await client.get(
        "/api/repositories/graph-repo/architecture-graph/path",
        params={"source": "file:missing.py", "target": "file:feature.py", "branch": "feature"},
    )
    assert unknown.json()["found"] is False
    assert "not present" in unknown.json()["message"]


@pytest.mark.asyncio
async def test_commit_override_must_belong_to_selected_branch(client, db_session):
    await _seed_snapshots(db_session)

    valid = await client.get(
        "/api/repositories/graph-repo/architecture-graph",
        params={"level": "file", "branch": "feature", "commit_sha": FEATURE_SHA},
    )
    assert valid.status_code == 200
    assert valid.json()["snapshot"]["commit_sha"] == FEATURE_SHA
    assert valid.json()["branch"]["name"] == "feature"

    unrelated = await client.get(
        "/api/repositories/graph-repo/architecture-graph",
        params={"level": "file", "branch": "master", "commit_sha": FEATURE_SHA},
    )
    assert unrelated.status_code == 409
    assert "not part" in unrelated.json()["detail"]


@pytest.mark.asyncio
async def test_graph_marks_older_analyzer_snapshot_as_stale(client, db_session):
    await _seed_snapshots(db_session)
    feature_index = await db_session.get(IndexVersion, "feature-index")
    feature_index.analyzer_version = "tree-sitter@old"
    await db_session.commit()

    response = await client.get(
        "/api/repositories/graph-repo/architecture-graph?level=file&branch=feature"
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["snapshot"]["analyzer_current"] is False
    assert payload["branch"]["analysis_current"] is False
    assert any("older analyzer" in item for item in payload["coverage"]["limitations"])
