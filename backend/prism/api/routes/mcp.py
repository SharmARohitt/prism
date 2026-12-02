"""MCP tools API routes.

Exposes the MCP tool registry and allows tool execution through the API.
All tools are read-only and enforce repository/commit scope.
"""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prism.config import get_settings
from prism.database import get_db
from prism.logging_config import get_logger
from prism.models import (
    CommitSecurityReview,
    Finding,
    Repository,
    ReviewReport,
    ScannerResult,
)
from prism.mcp.tools import ToolContext, execute_tool, list_tool_contracts
from prism.schemas import McpToolRequest, McpToolResponse

logger = get_logger("prism.api.mcp")
router = APIRouter(prefix="/api/mcp", tags=["mcp"])


def _finding_dict(finding: Finding) -> dict:
    return {
        "id": finding.id,
        "title": finding.title,
        "description": finding.description,
        "severity": finding.severity.value,
        "confidence": finding.confidence.value,
        "file_path": finding.file_path,
        "line_range": finding.line_range or [],
        "category": finding.category,
        "rule_id": finding.rule_id,
        "scanner_source": finding.scanner_source,
        "is_blocking": finding.is_blocking,
    }


def _scanner_dict(result: ScannerResult) -> dict:
    return {
        "id": result.id,
        "scanner_type": result.scanner_type.value,
        "commit_sha": result.commit_sha,
        "status": result.status,
        "summary": result.summary or {},
        "created_at": result.created_at.isoformat() if result.created_at else None,
    }


@router.get("/tools")
async def list_tools():
    """List all available MCP tools and their contracts."""
    return {"tools": list_tool_contracts()}


@router.post("/tools/execute", response_model=McpToolResponse)
async def execute_mcp_tool(req: McpToolRequest, db: AsyncSession = Depends(get_db)):
    """Execute a read-only tool within a server-resolved repository mirror."""
    args = req.arguments
    repository_id = args.get("repository_id", "")
    commit_sha = args.get("commit_sha", "HEAD")
    branch = args.get("branch")

    if not repository_id:
        raise HTTPException(status_code=400, detail="repository_id is required in arguments.")
    try:
        repository_uuid = str(UUID(str(repository_id)))
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail="Connected repository not found.") from exc
    if commit_sha != "HEAD" and not re.fullmatch(r"[0-9a-fA-F]{40,64}", str(commit_sha)):
        raise HTTPException(status_code=400, detail="commit_sha must be HEAD or a full SHA.")

    repo = (
        await db.execute(
            select(Repository).where(
                Repository.id == repository_uuid,
                Repository.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Connected repository not found.")

    from git.exc import GitCommandError

    from prism.core.git_mirror import GitMirror, is_valid_ref_name

    mirror_path = repo.mirror_path or str(get_settings().git_mirror_path / repo.id)
    mirror = GitMirror(repo.id, repo.url, mirror_path)

    if not mirror.exists:
        raise HTTPException(status_code=404, detail="Repository mirror not found. Ensure ingestion has completed.")

    branch_name = str(branch) if branch is not None else None
    branch_head: str | None = None
    if branch_name is not None:
        if not is_valid_ref_name(branch_name):
            raise HTTPException(status_code=400, detail="Invalid branch name.")
        try:
            branch_head = await mirror.get_head_sha(branch_name)
        except GitCommandError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Branch '{branch_name}' is not readable in this repository.",
            ) from exc

    scope_sha = str(commit_sha)
    if scope_sha == "HEAD":
        scope_sha = branch_head if branch_head is not None else await mirror.get_head_sha()
    elif branch_name is not None and not await mirror.contains_commit(branch_name, scope_sha):
        raise HTTPException(
            status_code=403,
            detail=f"Commit {scope_sha} is not reachable from branch '{branch_name}'.",
        )

    coverage = None
    findings: list[dict] = []
    scanner_results: list[dict] = []
    if req.tool_name in {"get_existing_security_findings", "get_analysis_coverage"}:
        report = (
            await db.execute(
                select(ReviewReport)
                .where(
                    ReviewReport.repository_id == repo.id,
                    ReviewReport.commit_sha == scope_sha,
                )
                .order_by(ReviewReport.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if report:
            coverage = report.analysis_coverage or None

        report_findings = (
            await db.execute(
                select(Finding)
                .join(ReviewReport, ReviewReport.id == Finding.review_report_id)
                .where(
                    ReviewReport.repository_id == repo.id,
                    ReviewReport.commit_sha == scope_sha,
                )
                .order_by(Finding.created_at.desc())
                .limit(100)
            )
        ).scalars().all()
        commit_conditions = [
            CommitSecurityReview.repository_id == repo.id,
            CommitSecurityReview.commit_sha == scope_sha,
        ]
        if branch is not None:
            commit_conditions.append(or_(
                CommitSecurityReview.branch_context == str(branch),
                CommitSecurityReview.branch_context.is_(None),
            ))
        commit_findings = (
            await db.execute(
                select(Finding)
                .join(CommitSecurityReview, CommitSecurityReview.id == Finding.commit_review_id)
                .where(*commit_conditions)
                .order_by(Finding.created_at.desc())
                .limit(100)
            )
        ).scalars().all()
        findings_by_id = {
            finding.id: _finding_dict(finding)
            for finding in [*report_findings, *commit_findings]
        }
        findings = list(findings_by_id.values())
        scanner_rows = (
            await db.execute(
                select(ScannerResult)
                .where(
                    ScannerResult.repository_id == repo.id,
                    ScannerResult.commit_sha == scope_sha,
                )
                .order_by(ScannerResult.created_at.desc())
                .limit(50)
            )
        ).scalars().all()
        scanner_results = [_scanner_dict(result) for result in scanner_rows]

    ctx = ToolContext(
        mirror=mirror,
        repository_id=repo.id,
        commit_sha=scope_sha,
        allowed_branch=str(branch) if branch is not None else None,
        analysis_coverage=coverage,
        security_findings=findings,
        scanner_results=scanner_results,
    )

    try:
        result = await execute_tool(req.tool_name, ctx, args)
        return McpToolResponse(
            tool_name=req.tool_name,
            success=True,
            result=result,
        )
    except PermissionError as e:
        return McpToolResponse(
            tool_name=req.tool_name,
            success=False,
            error=f"Permission denied: {e}",
        )
    except ValueError as e:
        return McpToolResponse(
            tool_name=req.tool_name,
            success=False,
            error=str(e),
        )
    except Exception as e:
        logger.error("mcp_tool_error", tool=req.tool_name, error=str(e))
        return McpToolResponse(
            tool_name=req.tool_name,
            success=False,
            error=f"Tool execution failed: {e}",
        )
