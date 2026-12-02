"""Regression tests for evidence-backed MCP review context."""

from __future__ import annotations

import pytest

from prism.database import get_session
from prism.models import (
    CommitSecurityReview,
    Finding,
    FindingConfidence,
    FindingSeverity,
    PullRequest,
    RepoProvider,
    Repository,
    ReviewReport,
    ScannerResult,
    ScannerType,
)

REPO_ID = "11111111-1111-1111-1111-111111111111"
SHA = "a" * 40
BASE_SHA = "b" * 40


@pytest.mark.asyncio
async def test_mcp_review_tools_return_persisted_evidence(client, db_setup, monkeypatch):
    from prism.core import git_mirror

    class ExistingMirror:
        exists = True

        async def get_head_sha(self, branch=None):
            assert branch == "feature"
            return SHA

        async def contains_commit(self, branch, commit_sha):
            assert branch == "feature"
            return commit_sha == SHA

    monkeypatch.setattr(git_mirror, "GitMirror", lambda *_args, **_kwargs: ExistingMirror())

    async with get_session() as session:
        session.add(Repository(
            id=REPO_ID,
            url="local",
            provider=RepoProvider.LOCAL,
            full_name="local/mcp-review",
            mirror_path="/mirrors/mcp-review",
        ))
        session.add(PullRequest(
            id="mcp-pr",
            repository_id=REPO_ID,
            pr_number=1,
            title="Review context",
            base_sha=BASE_SHA,
            head_sha=SHA,
            base_branch="main",
            head_branch="feature",
        ))
        await session.flush()
        session.add(ReviewReport(
            id="mcp-report",
            pull_request_id="mcp-pr",
            repository_id=REPO_ID,
            commit_sha=SHA,
            base_sha=BASE_SHA,
            analysis_coverage={
                "files_analyzed": 2,
                "symbols_analyzed": 3,
                "tests_found": 1,
                "complete": False,
                "incomplete_items": ["scanner_results"],
            },
        ))
        session.add(CommitSecurityReview(
            id="mcp-commit-review",
            repository_id=REPO_ID,
            commit_sha=SHA,
            branch_context="feature",
            analyzer_version="review@test",
        ))
        await session.flush()
        session.add_all([
            Finding(
                id="report-finding",
                review_report_id="mcp-report",
                title="Verify permission check",
                description="The changed handler enforces an ownership check.",
                severity=FindingSeverity.MEDIUM,
                confidence=FindingConfidence.LIKELY,
                file_path="src/api/accounts.py",
                line_range=[4, 6],
            ),
            Finding(
                id="commit-finding",
                commit_review_id="mcp-commit-review",
                title="Review session invalidation",
                description="Confirm revoked sessions cannot reach the handler.",
                severity=FindingSeverity.HIGH,
                confidence=FindingConfidence.HYPOTHESIS,
                file_path="src/auth/session.py",
                line_range=[2, 4],
            ),
            ScannerResult(
                id="coverity-result",
                repository_id=REPO_ID,
                scanner_type=ScannerType.COVERITY,
                commit_sha=SHA,
                status="passed",
                summary={"finding_count": 0},
            ),
        ])
        await session.commit()

    coverage = await client.post(
        "/api/mcp/tools/execute",
        json={
            "tool_name": "get_analysis_coverage",
            "arguments": {"repository_id": REPO_ID, "commit_sha": SHA},
        },
    )
    assert coverage.status_code == 200
    assert coverage.json()["success"] is True
    assert coverage.json()["result"]["files_analyzed"] == 2
    assert coverage.json()["result"]["complete"] is False
    assert coverage.json()["result"]["incomplete_items"] == ["scanner_results"]

    findings = await client.post(
        "/api/mcp/tools/execute",
        json={
            "tool_name": "get_existing_security_findings",
            "arguments": {
                "repository_id": REPO_ID,
                "commit_sha": SHA,
                "branch": "feature",
            },
        },
    )
    assert findings.status_code == 200
    result = findings.json()["result"]
    assert {item["id"] for item in result["findings"]} == {
        "report-finding", "commit-finding",
    }
    assert result["scanners_configured"] == ["coverity"]
    assert result["scanner_results"][0]["summary"] == {"finding_count": 0}
    assert "not complete vulnerability coverage" in result["note"]


@pytest.mark.asyncio
async def test_mcp_coverage_does_not_invent_counts_from_arguments():
    from prism.mcp.tools import GetAnalysisCoverageTool, ToolContext

    class ExistingMirror:
        exists = True

    ctx = ToolContext(ExistingMirror(), REPO_ID, SHA)
    result = await GetAnalysisCoverageTool().execute(ctx, {
        "commit_sha": SHA,
        "files_count": 999,
        "symbols_count": 999,
        "tests_count": 999,
    })

    assert result["files_analyzed"] is None
    assert result["symbols_analyzed"] is None
    assert result["tests_found"] is None
    assert result["complete"] is False
    assert result["incomplete_items"] == ["persisted_review_report"]
