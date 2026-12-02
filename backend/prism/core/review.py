"""PR review engine — gathers evidence, generates structured report.

This is the core workflow:
1. Compare base and head commits.
2. Identify changed symbols and files.
3. Retrieve relevant context (callers, callees, dependencies, tests).
4. Detect security-sensitive changes.
5. Generate a plain-English explanation via LLM.
6. Apply deterministic policy rules for review state.
7. Store the report with evidence links.

Every significant claim must link to source evidence. The system never
claims a change is safe without evidence.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from prism.core.git_mirror import GitMirror, detect_language
from prism.core.indexer import (
    CodeIndexer,
    IndexedFile,
    IndexedSymbol,
    SECURITY_KEYWORDS,
    _is_security_sensitive,
)
from prism.core.policy import CheckResult, PolicyDecision, PolicyEngine, PolicyInput
from prism.llm.provider import LLMProvider, get_available_provider
from prism.logging_config import get_logger
from prism.models import RelationType, ReviewState

logger = get_logger("prism.review")

_NON_CODE_LANGUAGES = {"markdown", "json", "yaml", "toml", "xml", "html", "css", "scss"}
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class _ReviewAnalysis(BaseModel):
    """Strictly validated narrative fields; absent evidence must remain absent."""

    model_config = ConfigDict(extra="forbid", strict=True)

    change_summary: str | None = None
    functional_purpose: str | None = None
    what_could_go_wrong: str | None = None
    who_or_what_affected: str | None = None
    evidence_quality: Literal["strong", "moderate", "weak", "insufficient"] | None = None
    confidence_level: Literal["high", "moderate", "low"] | None = None


@dataclass
class ChangedSymbol:
    name: str
    file_path: str
    start_line: int
    end_line: int
    change_type: str  # added, modified, removed
    before_code: str | None = None
    after_code: str | None = None
    signature: str | None = None
    before_hash: str | None = None
    after_hash: str | None = None
    change_evidence: str = "unknown"


@dataclass
class EvidenceItem:
    file_path: str
    line_start: int
    line_end: int
    commit_sha: str
    code_snippet: str
    source_type: str  # source, diff, caller, callee, test, scanner, config
    description: str


@dataclass
class ReviewContext:
    """All gathered context for a review."""
    base_sha: str
    head_sha: str
    changed_files: list[dict] = field(default_factory=list)
    changed_symbols: list[ChangedSymbol] = field(default_factory=list)
    callers: list[dict] = field(default_factory=list)
    callees: list[dict] = field(default_factory=list)
    affected_dependencies: list[dict] = field(default_factory=list)
    related_tests: list[dict] = field(default_factory=list)
    config_changes: list[dict] = field(default_factory=list)
    security_sensitive: bool = False
    security_sensitive_reasons: list[str] = field(default_factory=list)
    evidence: list[EvidenceItem] = field(default_factory=list)
    diff_stats: dict = field(default_factory=dict)
    analyzed_files: list[str] = field(default_factory=list)
    index_candidates: list[str] = field(default_factory=list)
    successfully_indexed_files: list[str] = field(default_factory=list)
    unsupported_files: list[str] = field(default_factory=list)
    index_errors: list[str] = field(default_factory=list)
    analysis_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    diff_complete: bool = False
    symbol_detection_complete: bool = False
    scanner_results: list[dict[str, Any]] = field(default_factory=list)
    test_results: list[dict[str, Any]] = field(default_factory=list)
    call_graph_status: str = "unknown"
    call_graph_limitations: list[str] = field(default_factory=list)


class ReviewEngine:
    """Orchestrates the full PR review workflow."""

    def __init__(
        self,
        mirror: GitMirror,
        indexer: CodeIndexer,
        *,
        require_scanner_results: bool = False,
    ):
        self.mirror = mirror
        self.indexer = indexer
        self.policy = PolicyEngine()
        self.require_scanner_results = require_scanner_results

    async def gather_context(self, base_sha: str, head_sha: str) -> ReviewContext:
        """
        Gather commit, symbol, and static call evidence without inventing context.

        Symbols are reported only when their parsed content is present on one side
        of the diff or their content hash differs between base and head.
        """
        ctx = ReviewContext(base_sha=base_sha, head_sha=head_sha)
        ctx.symbol_detection_complete = True
        diff = await self.mirror.get_diff(base_sha, head_sha)
        ctx.diff_stats = diff.stats
        ctx.diff_complete = True

        indexed_by_path: dict[str, IndexedFile] = {}
        content_by_path: dict[str, str] = {}

        for cf in diff.changed_files:
            ctx.changed_files.append({
                "path": cf.path,
                "status": cf.status,
                "additions": cf.additions,
                "deletions": cf.deletions,
                "language": detect_language(cf.path),
            })
            base_path = getattr(cf, "old_path", None) or cf.path
            head_content: str | None = None
            base_content: str | None = None

            if cf.status != "deleted":
                head_content = await self.mirror.get_file_content(cf.path, head_sha)
                if head_content is None:
                    ctx.analysis_errors.append(f"Could not read head file {cf.path} at {head_sha[:12]}")
                else:
                    content_by_path[cf.path] = head_content
                    self._add_source_evidence(ctx, cf.path, head_content, head_sha, cf.status)
            if cf.status in ("modified", "renamed", "deleted"):
                base_content = await self.mirror.get_file_content(base_path, base_sha)
                if base_content is None:
                    ctx.analysis_errors.append(f"Could not read base file {base_path} at {base_sha[:12]}")
                elif cf.status == "deleted":
                    self._add_source_evidence(ctx, base_path, base_content, base_sha, cf.status)

            patch = getattr(cf, "patch", None)
            if patch is None:
                try:
                    retrieved_patch = await self.mirror.get_file_patch(base_sha, head_sha, cf.path)
                    if isinstance(retrieved_patch, str):
                        patch = retrieved_patch
                except Exception as exc:
                    ctx.warnings.append(f"Could not retrieve patch for {cf.path}: {exc}")
            self._add_diff_evidence(ctx, cf, patch if isinstance(patch, str) else "", base_sha, head_sha)

            if self._requires_symbol_index(cf.path):
                self._append_unique(ctx.index_candidates, cf.path)
                head_indexed: IndexedFile | None = None
                base_indexed: IndexedFile | None = None

                if head_content is not None:
                    head_indexed = await self.indexer.index_file(cf.path, head_content, self.mirror)
                    self._record_index_result(ctx, cf.path, head_indexed)
                    if head_indexed.is_supported and not head_indexed.errors:
                        indexed_by_path[cf.path] = head_indexed
                if base_content is not None:
                    base_indexed = await self.indexer.index_file(base_path, base_content, self.mirror)
                    self._record_index_result(ctx, base_path, base_indexed)

                can_compare = (
                    (cf.status == "added" and head_indexed is not None
                     and head_indexed.is_supported and not head_indexed.errors)
                    or (cf.status in ("modified", "renamed") and head_indexed is not None
                        and base_indexed is not None
                        and head_indexed.is_supported and base_indexed.is_supported
                        and not head_indexed.errors and not base_indexed.errors)
                    or (cf.status == "deleted" and base_indexed is not None
                        and base_indexed.is_supported and not base_indexed.errors)
                )
                if not can_compare:
                    ctx.symbol_detection_complete = False
                else:
                    changed = await asyncio.to_thread(
                        self._changed_symbols,
                        before_indexed=base_indexed,
                        after_indexed=head_indexed,
                        before_content=base_content or "",
                        after_content=head_content or "",
                        file_path=cf.path,
                        base_sha=base_sha,
                        head_sha=head_sha,
                        default_change_type="modified" if cf.status == "renamed" else cf.status,
                    )
                    ctx.changed_symbols.extend(changed)

                    for sym in changed:
                        self._add_symbol_evidence(ctx, sym)
                        if _is_security_sensitive(sym.name, sym.signature):
                            ctx.security_sensitive = True
                            self._append_unique(ctx.security_sensitive_reasons, (
                                f"Symbol '{sym.name}' in {cf.path} matches security-sensitive keywords"
                            ))

            file_lower = cf.path.lower()
            for keyword in SECURITY_KEYWORDS:
                if keyword in file_lower:
                    ctx.security_sensitive = True
                    self._append_unique(ctx.security_sensitive_reasons, (
                        f"File path '{cf.path}' contains security keyword: {keyword}"
                    ))
                    break

            if self._is_config_path(cf.path):
                ctx.config_changes.append({"path": cf.path, "status": cf.status})
                ctx.security_sensitive = True
                self._append_unique(ctx.security_sensitive_reasons, (
                    f"Configuration file changed: {cf.path}"
                ))

        # Related tests are discovery evidence only; finding one does not mean it ran.
        for cf in diff.changed_files:
            if cf.status == "deleted":
                continue
            source = PurePosixPath(cf.path)
            stem, suffix = source.stem, source.suffix
            test_names = [
                f"test_{stem}{suffix}",
                f"{stem}_test{suffix}",
                f"tests/test_{stem}{suffix}",
                f"tests/{stem}_test{suffix}",
                cf.path.replace("/src/", "/tests/"),
            ]
            for test_name in dict.fromkeys(test_names):
                content = await self.mirror.get_file_content(test_name, head_sha)
                if content is not None and not any(
                    test["path"] == test_name and test["for"] == cf.path
                    for test in ctx.related_tests
                ):
                    ctx.related_tests.append({"path": test_name, "for": cf.path})

        await asyncio.to_thread(self._gather_call_graph, ctx, indexed_by_path, content_by_path)
        ctx.symbol_detection_complete = ctx.symbol_detection_complete and self._index_complete(ctx)

        logger.info(
            "gathered_context",
            base=base_sha[:12],
            head=head_sha[:12],
            changed_files=len(ctx.changed_files),
            changed_symbols=len(ctx.changed_symbols),
            security_sensitive=ctx.security_sensitive,
            evidence_count=len(ctx.evidence),
            index_complete=self._index_complete(ctx),
        )

        return ctx

    @staticmethod
    def _append_unique(values: list[str], value: str) -> None:
        if value not in values:
            values.append(value)

    @staticmethod
    def _is_config_path(path: str) -> bool:
        name = PurePosixPath(path).name.lower()
        return (
            name in {"makefile", "dockerfile", "jenkinsfile"}
            or name.startswith((".env", "dockerfile", "docker-compose"))
            or name.endswith((".yml", ".yaml", ".json", ".toml", ".ini", ".cfg", ".conf"))
        )

    @classmethod
    def _requires_symbol_index(cls, path: str) -> bool:
        if cls._is_config_path(path):
            return False
        return detect_language(path) not in _NON_CODE_LANGUAGES

    def _record_index_result(self, ctx: ReviewContext, path: str, indexed: IndexedFile) -> None:
        if indexed.errors:
            for error in indexed.errors:
                self._append_unique(ctx.index_errors, f"{path}: {error}")
            if path in ctx.successfully_indexed_files:
                ctx.successfully_indexed_files.remove(path)
        elif not indexed.is_supported:
            self._append_unique(ctx.unsupported_files, path)
            if path in ctx.successfully_indexed_files:
                ctx.successfully_indexed_files.remove(path)
        elif not any(error.startswith(f"{path}:") for error in ctx.index_errors):
            self._append_unique(ctx.successfully_indexed_files, path)

    def _add_source_evidence(
        self,
        ctx: ReviewContext,
        path: str,
        content: str,
        commit_sha: str,
        status: str,
    ) -> None:
        self._append_unique(ctx.analyzed_files, path)
        lines = content.splitlines()
        if not lines:
            return
        line_end = min(50, len(lines))
        side = "Base" if status == "deleted" else "Head"
        ctx.evidence.append(EvidenceItem(
            file_path=path,
            line_start=1,
            line_end=line_end,
            commit_sha=commit_sha,
            code_snippet="\n".join(lines[:line_end]),
            source_type="source",
            description=f"{side} version of {path} ({status}); first {line_end} line(s)",
        ))

    def _add_diff_evidence(
        self,
        ctx: ReviewContext,
        changed_file: Any,
        patch: str,
        base_sha: str,
        head_sha: str,
    ) -> None:
        if not patch.strip():
            return
        match = next((_HUNK_HEADER.match(line) for line in patch.splitlines() if _HUNK_HEADER.match(line)), None)
        if match is None:
            return
        if changed_file.status == "deleted":
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            commit_sha = base_sha
        else:
            start = int(match.group(3))
            count = int(match.group(4) or 1)
            commit_sha = head_sha
        ctx.evidence.append(EvidenceItem(
            file_path=changed_file.path,
            line_start=start,
            line_end=start + max(0, count - 1),
            commit_sha=commit_sha,
            code_snippet=patch[:6000],
            source_type="diff",
            description=f"Exact base-to-head patch for {changed_file.path} ({changed_file.status})",
        ))

    @staticmethod
    def _symbol_code(content: str, symbol: IndexedSymbol) -> str:
        return "\n".join(content.splitlines()[symbol.start_line - 1:symbol.end_line])

    def _changed_symbols(
        self,
        *,
        before_indexed: IndexedFile | None,
        after_indexed: IndexedFile | None,
        before_content: str,
        after_content: str,
        file_path: str,
        base_sha: str,
        head_sha: str,
        default_change_type: str,
    ) -> list[ChangedSymbol]:
        before_symbols = list(before_indexed.symbols) if before_indexed else []
        after_symbols = list(after_indexed.symbols) if after_indexed else []
        before_groups: dict[tuple[str, str], list[IndexedSymbol]] = defaultdict(list)
        after_groups: dict[tuple[str, str], list[IndexedSymbol]] = defaultdict(list)
        for symbol in before_symbols:
            before_groups[(symbol.symbol_type.value, symbol.name)].append(symbol)
        for symbol in after_symbols:
            after_groups[(symbol.symbol_type.value, symbol.name)].append(symbol)

        changed: list[ChangedSymbol] = []
        for key in sorted(set(before_groups) | set(after_groups)):
            remaining_before = list(before_groups.get(key, []))
            unmatched_after: list[IndexedSymbol] = []
            for after in after_groups.get(key, []):
                same_hash = next((
                    index for index, before in enumerate(remaining_before)
                    if before.content_hash == after.content_hash
                ), None)
                if same_hash is None:
                    unmatched_after.append(after)
                else:
                    # Identical parsed content is direct evidence this symbol did not change.
                    remaining_before.pop(same_hash)

            for after in unmatched_after:
                before = remaining_before.pop(0) if remaining_before else None
                change_type = default_change_type if before else "added"
                evidence_kind = "content_hash_diff" if before else "present_only_in_head"
                changed.append(self._make_changed_symbol(
                    before=before,
                    after=after,
                    before_content=before_content,
                    after_content=after_content,
                    file_path=file_path,
                    base_sha=base_sha,
                    head_sha=head_sha,
                    change_type=change_type,
                    evidence_kind=evidence_kind,
                ))
            for before in remaining_before:
                changed.append(self._make_changed_symbol(
                    before=before,
                    after=None,
                    before_content=before_content,
                    after_content=after_content,
                    file_path=file_path,
                    base_sha=base_sha,
                    head_sha=head_sha,
                    change_type="removed",
                    evidence_kind="present_only_in_base",
                ))

        return sorted(changed, key=lambda item: (
            item.file_path, item.start_line, item.change_type, item.name,
        ))

    def _make_changed_symbol(
        self,
        *,
        before: IndexedSymbol | None,
        after: IndexedSymbol | None,
        before_content: str,
        after_content: str,
        file_path: str,
        base_sha: str,
        head_sha: str,
        change_type: str,
        evidence_kind: str,
    ) -> ChangedSymbol:
        symbol = after or before
        assert symbol is not None
        before_code = self._symbol_code(before_content, before) if before else None
        after_code = self._symbol_code(after_content, after) if after else None
        changed = ChangedSymbol(
            name=symbol.name,
            file_path=file_path,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            change_type=change_type,
            before_code=before_code,
            after_code=after_code,
            signature=(after.signature if after else None) or (before.signature if before else None),
            before_hash=before.content_hash if before else None,
            after_hash=after.content_hash if after else None,
            change_evidence=evidence_kind,
        )
        return changed

    def _add_symbol_evidence(self, ctx: ReviewContext, changed: ChangedSymbol) -> None:
        code = changed.after_code if changed.after_code is not None else changed.before_code
        commit_sha = ctx.head_sha if changed.after_code is not None else ctx.base_sha
        ctx.evidence.append(EvidenceItem(
            file_path=changed.file_path,
            line_start=changed.start_line,
            line_end=changed.end_line,
            commit_sha=commit_sha,
            code_snippet=(code or "")[:6000],
            source_type="diff",
            description=(
                f"Symbol {changed.name} is {changed.change_type}; "
                f"evidence: {changed.change_evidence}"
            ),
        ))

    def _gather_call_graph(
        self,
        ctx: ReviewContext,
        indexed_by_path: dict[str, IndexedFile],
        content_by_path: dict[str, str],
    ) -> None:
        if not indexed_by_path:
            ctx.call_graph_status = "unknown"
            ctx.call_graph_limitations = [
                "No parsed head snapshot was available for symbol-level call graph analysis."
            ]
            return

        ctx.call_graph_status = "partial"
        ctx.call_graph_limitations = [
            "Caller/callee evidence covers only statically extracted calls in changed files at the head commit.",
            "Repository-wide callers in unchanged files, dynamic dispatch, reflection, and external callers were not searched.",
        ]
        absent_at_head = False
        for changed in ctx.changed_symbols:
            indexed = indexed_by_path.get(changed.file_path)
            if changed.after_code is None or indexed is None:
                absent_at_head = True
                continue
            calls = [
                relation for relation in indexed.relationships
                if relation.relation_type == RelationType.CALLS
            ]
            callees: list[dict[str, Any]] = []
            callers: list[dict[str, Any]] = []
            for relation in calls:
                if relation.source_symbol != changed.name:
                    continue
                if relation.line_number is not None and not (
                    changed.start_line <= relation.line_number <= changed.end_line
                ):
                    continue
                callees.append(self._call_reference(
                    ctx, changed, relation, "callee", content_by_path, head_sha=ctx.head_sha,
                ))
            for relation in calls:
                target = (relation.target_symbol or "").rsplit(".", 1)[-1]
                if target != changed.name:
                    continue
                callers.append(self._call_reference(
                    ctx, changed, relation, "caller", content_by_path, head_sha=ctx.head_sha,
                ))

            callees = list({(item["symbol"], item["file"], item["line"]): item for item in callees}.values())
            callers = list({(item["symbol"], item["file"], item["line"]): item for item in callers}.values())
            # Empty per-symbol records were placeholders, not retrieved call
            # evidence. Persist only calls actually found in the parsed scope.
            if callees:
                ctx.callees.append({
                    "symbol": changed.name,
                    "file": changed.file_path,
                    "status": "partial",
                    "scope": "changed_files",
                    "calls": callees,
                    "limitation": "Only changed files were searched; repository-wide callsites remain unknown.",
                })
            if callers:
                ctx.callers.append({
                    "symbol": changed.name,
                    "file": changed.file_path,
                    "status": "partial",
                    "scope": "changed_files",
                    "calls": callers,
                    "limitation": "Only changed files were searched; repository-wide callers remain unknown.",
                })
        if absent_at_head:
            ctx.call_graph_limitations.append(
                "Symbols absent at head (or without a parsed head snapshot) have unknown callers and callees."
            )

        for path, indexed in indexed_by_path.items():
            imports = [
                {
                    "symbol": relation.target_symbol,
                    "line": relation.line_number,
                    "evidence": relation.evidence,
                    "certainty": relation.certainty.value,
                }
                for relation in indexed.relationships
                if relation.relation_type == RelationType.IMPORTS
            ]
            if imports:
                ctx.affected_dependencies.append({"file": path, "imports": imports})

    def _call_reference(
        self,
        ctx: ReviewContext,
        changed: ChangedSymbol,
        relation: Any,
        source_type: str,
        content_by_path: dict[str, str],
        *,
        head_sha: str,
    ) -> dict[str, Any]:
        related = relation.target_symbol if source_type == "callee" else relation.source_symbol
        line = relation.line_number
        reference = {
            "symbol": related or "<module>",
            "file": relation.source_file_path,
            "line": line,
            "evidence": relation.evidence,
            "certainty": relation.certainty.value,
        }
        if line is not None and line >= 1:
            lines = content_by_path.get(relation.source_file_path, "").splitlines()
            snippet = lines[line - 1] if line <= len(lines) else ""
            ctx.evidence.append(EvidenceItem(
                file_path=relation.source_file_path,
                line_start=line,
                line_end=line,
                commit_sha=head_sha,
                code_snippet=snippet,
                source_type=source_type,
                description=(
                    f"Static {source_type} evidence for {changed.name}: "
                    f"{reference['symbol']} at {relation.source_file_path}:{line}"
                ),
            ))
        return reference

    @staticmethod
    def _index_complete(ctx: ReviewContext) -> bool:
        return (
            ctx.diff_complete
            and not ctx.index_errors
            and not ctx.analysis_errors
            and set(ctx.index_candidates).issubset(ctx.successfully_indexed_files)
        )

    @classmethod
    def _analysis_complete(cls, ctx: ReviewContext, llm_report: dict[str, Any]) -> bool:
        """Completion requires parsed evidence, not merely a non-empty narrative."""
        return (
            cls._index_complete(ctx)
            and ctx.symbol_detection_complete
            and bool(ctx.evidence)
            and bool(llm_report)
        )

    async def generate_report(
        self,
        ctx: ReviewContext,
        pr_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate a report whose state and coverage reflect available evidence."""
        pr_info = pr_info or {}
        provider = await get_available_provider()
        llm_report = await self._generate_llm_explanation(ctx, pr_info, provider)
        findings = await self._build_findings(ctx, llm_report)
        checks = self._build_checks(ctx)
        coverage = self._build_coverage(ctx, llm_report, checks)

        # Policy receives the same evidence-backed completion values that are
        # exposed in the report; a fallback narrative cannot make missing source
        # evidence complete, and scanner rows are not assumed to exist.
        policy_input = PolicyInput(
            findings=findings,
            checks=checks,
            analysis_complete=coverage["analysis_complete"],
            index_complete=coverage["index_complete"],
            security_sensitive=ctx.security_sensitive,
            has_scanner_results=coverage["scanner_results_available"],
            requires_scanner_results=self.require_scanner_results,
        )
        policy_decision = self.policy.evaluate(policy_input)
        used_llm = llm_report.get("_provider") != "fallback"

        report = {
            "commit_sha": ctx.head_sha,
            "base_sha": ctx.base_sha,
            "review_state": policy_decision.state.value,
            "change_summary": llm_report.get("change_summary") or self._fallback_summary(ctx),
            "functional_purpose": llm_report.get("functional_purpose"),
            "affected_components": self._build_affected_components(ctx),
            "potential_security_impacts": self._build_security_impacts(ctx, llm_report),
            "executive_summary": self._build_executive_summary(
                ctx, llm_report, policy_decision, pr_info, checks,
            ),
            "technical_evidence": self._build_technical_evidence(ctx, findings, llm_report),
            "findings": findings,
            "uncertainty": self._build_uncertainty(ctx, llm_report),
            "analysis_coverage": coverage,
            "analysis_mode": "llm" if used_llm else "deterministic",
            "recommended_action": self._build_recommendation(policy_decision, coverage),
            "required_checks": [c.__dict__ for c in checks],
            "llm_model": provider.model_name if used_llm else None,
            "is_stale": False,
        }

        logger.info(
            "generated_report",
            review_state=report["review_state"],
            findings=len(findings),
            model=report["llm_model"] or "deterministic",
            coverage_complete=coverage["complete"],
        )

        return report

    async def _generate_llm_explanation(
        self,
        ctx: ReviewContext,
        pr_info: dict,
        provider: LLMProvider,
    ) -> dict[str, Any]:
        """Generate the plain-English explanation via LLM."""
        # Build a focused prompt with only relevant context
        changed_files_desc = "\n".join(
            f"- {f['path']} ({f['status']}, +{f['additions']}/-{f['deletions']})"
            for f in ctx.changed_files[:20]
        )

        changed_symbols_desc = "\n".join(
            f"- {s.name} ({s.change_type}) in {s.file_path}:{s.start_line}-{s.end_line}"
            f"  Signature: {s.signature or 'N/A'}"
            for s in ctx.changed_symbols[:20]
        )

        evidence_desc = "\n".join(
            f"- [{e.source_type}] {e.file_path}:{e.line_start}-{e.line_end} ({e.description})"
            for e in ctx.evidence[:15]
        )

        security_note = ""
        if ctx.security_sensitive:
            security_note = (
                "\n\nSECURITY-SIGNIFICANT AREAS DETECTED:\n"
                + "\n".join(f"- {r}" for r in ctx.security_sensitive_reasons)
                + "\n\nPay special attention to authorization checks, input validation, and data access patterns."
            )

        prompt = f"""Analyze this code change and explain it in clear English for security reviewers.

CHANGE SUMMARY:
- Base commit: {ctx.base_sha[:12]}
- Head commit: {ctx.head_sha[:12]}
- Files changed: {len(ctx.changed_files)}
- Stats: +{ctx.diff_stats.get('additions', 0)}/-{ctx.diff_stats.get('deletions', 0)}
{f"- PR: {pr_info.get('pr_title', 'N/A')} by {pr_info.get('pr_author', 'N/A')}" if pr_info else ""}

CHANGED FILES:
{changed_files_desc}

CHANGED SYMBOLS:
{changed_symbols_desc or "No symbols detected."}

EVIDENCE GATHERED:
{evidence_desc or "Limited evidence available."}{security_note}

Respond with a JSON object containing these fields:
{{
  "change_summary": "Plain English description of what changed",
  "functional_purpose": "What the affected feature does, in simple terms",
  "what_could_go_wrong": "What could go wrong, if any risk exists",
  "who_or_what_affected": "Who or what could be affected",
  "evidence_quality": "Assessment of evidence quality (strong/moderate/weak/insufficient)",
  "confidence_level": "Your confidence in this analysis (high/moderate/low)"
}}

IMPORTANT RULES:
- Do NOT claim the change is safe or unsafe without evidence.
- Distinguish confirmed findings from hypotheses.
- If evidence is insufficient, say so explicitly.
- Use plain English, avoid unexplained acronyms.
- Explain consequences, not just vulnerability class names."""

        try:
            parsed, response = await provider.generate_json(
                prompt,
                temperature=0.1,
                schema=_ReviewAnalysis,
                max_retries=2,
            )
        except Exception as exc:
            logger.warning("llm_explanation_failed", model=provider.model_name, error=str(exc))
            parsed, response = None, None

        if parsed is not None and response is not None and response.success and ctx.evidence:
            try:
                narrative = _ReviewAnalysis.model_validate(parsed).model_dump()
            except ValidationError as exc:
                logger.warning("llm_explanation_invalid", model=provider.model_name, error=str(exc))
            else:
                if any(narrative.values()):
                    narrative["_provider"] = provider.model_name
                    return narrative

        # Deterministic analysis remains available after transport, parse, or
        # schema failures, but is never labelled as model-generated.
        logger.info(
            "using_fallback_analysis",
            model=provider.model_name,
            error=response.error if response else "No validated response",
        )
        return self._fallback_analysis(ctx)

    def _fallback_analysis(self, ctx: ReviewContext) -> dict[str, Any]:
        """Generate a deterministic, honest analysis when validated LLM output is unavailable."""
        files_desc = ", ".join(f["path"] for f in ctx.changed_files[:5]) or "no changed files"
        return {
            "change_summary": f"This change modifies {len(ctx.changed_files)} file(s): {files_desc}. "
            "Deterministic heuristics were used because a validated LLM explanation was unavailable.",
            "functional_purpose": None,
            "what_could_go_wrong": (
                "Security-sensitive areas were detected; the evidence does not establish whether controls were weakened."
                if ctx.security_sensitive
                else "No specific risk was identified by deterministic analysis; this is not evidence that the change is safe."
            ),
            "who_or_what_affected": (
                "Unknown from the available evidence; users or systems depending on the changed components may be affected."
            ),
            "evidence_quality": "moderate" if ctx.evidence and self._index_complete(ctx) else "weak",
            "confidence_level": "low",
            "_provider": "fallback",
            "_note": "This analysis used deterministic heuristics rather than a validated LLM explanation.",
        }

    def _fallback_summary(self, ctx: ReviewContext) -> str:
        return (
            f"Changes to {len(ctx.changed_files)} file(s) with "
            f"{len(ctx.changed_symbols)} content-verified symbol change(s)."
        )

    @staticmethod
    def _path_mentioned(text: str, ctx: ReviewContext) -> str | None:
        paths = {file["path"] for file in ctx.changed_files}
        paths.update(item.file_path for item in ctx.evidence)
        return next((path for path in sorted(paths, key=len, reverse=True) if path and path in text), None)

    @staticmethod
    def _evidence_payload(evidence: list[EvidenceItem]) -> list[dict[str, Any]]:
        return [
            {
                "file_path": item.file_path,
                "line_range": [item.line_start, item.line_end],
                "source": item.source_type,
                "commit_sha": item.commit_sha,
                "code_snippet": item.code_snippet,
                "description": item.description,
            }
            for item in evidence
        ]

    async def _build_findings(self, ctx: ReviewContext, llm_report: dict) -> list[dict]:
        """Build findings without assuming a reason contains a quoted filename."""
        findings: list[dict] = []

        if ctx.security_sensitive:
            for reason in ctx.security_sensitive_reasons:
                path = ReviewEngine._path_mentioned(reason, ctx)
                matching = [item for item in ctx.evidence if path and item.file_path == path]
                findings.append({
                    "title": "Security-sensitive code area affected",
                    "description": f"{reason}. This identifies a security-relevant area, not a proven vulnerability. "
                    "Manual review is recommended to verify authorization, input validation, and data protection controls.",
                    "severity": "medium",
                    "confidence": "likely",
                    "file_path": path,
                    "line_range": [matching[0].line_start, matching[0].line_end] if matching else [],
                    "category": "security_sensitive_change",
                    "rule_id": "PRISM-SEC-SENSITIVE",
                    "scanner_source": "prism",
                    "is_blocking": False,
                    "evidence": self._evidence_payload(matching[:3]),
                })

        concern = llm_report.get("what_could_go_wrong")
        if (
            llm_report.get("_provider") != "fallback"
            and isinstance(concern, str)
            and concern.strip()
            and concern.strip().lower() not in {"none", "no specific risk identified."}
        ):
            path = ReviewEngine._path_mentioned(concern, ctx)
            matching = [item for item in ctx.evidence if path and item.file_path == path]
            confidence = llm_report.get("confidence_level", "low")
            is_hypothesis = confidence not in ("high", "moderate") or not matching
            findings.append({
                "title": "LLM-identified concern",
                "description": concern,
                "severity": "low",
                "confidence": "hypothesis" if is_hypothesis else "likely",
                "file_path": path,
                "line_range": [matching[0].line_start, matching[0].line_end] if matching else [],
                "category": "llm_analysis",
                "rule_id": "PRISM-LLM-CONCERN",
                "scanner_source": "prism",
                "is_blocking": False,
                "evidence": self._evidence_payload(matching[:3]),
                "_note": (
                    "Model-identified concern; verify against the cited evidence."
                    if not is_hypothesis
                    else "Model-identified concern without a resolved evidence location; treat as a hypothesis."
                ),
            })

        return findings

    @staticmethod
    def _results_status(results: list[dict[str, Any]], unavailable: str) -> str:
        if not results:
            return unavailable
        statuses = [str(result.get("status", "unknown")).lower() for result in results]
        if any(status in {"failed", "error", "cancelled"} for status in statuses):
            return "failed"
        if statuses and all(status in {"passed", "success", "completed"} for status in statuses):
            return "passed"
        return "unknown"

    def _build_checks(self, ctx: ReviewContext) -> list[CheckResult]:
        """Build checks from actual evidence; discovery is not execution."""
        checks: list[CheckResult] = []
        index_complete = self._index_complete(ctx)
        checks.append(CheckResult(
            name="code_indexing",
            status="passed" if index_complete else "incomplete",
            source="prism",
            details=(
                f"Indexed {len(ctx.successfully_indexed_files)} file(s) and verified "
                f"{len(ctx.changed_symbols)} changed symbol(s)."
                if index_complete
                else "Code indexing is incomplete: "
                + ("; ".join([*ctx.index_errors, *ctx.analysis_errors]) or "required files were not indexed")
            ),
        ))
        checks.append(CheckResult(
            name="diff_analysis",
            status="passed" if ctx.diff_complete else "incomplete",
            source="prism",
            details=(
                f"Committed diff: +{ctx.diff_stats.get('additions', 0)}/-{ctx.diff_stats.get('deletions', 0)}."
                if ctx.diff_complete
                else "The base-to-head diff was not available."
            ),
        ))
        checks.append(CheckResult(
            name="test_discovery",
            status="passed" if ctx.related_tests else "incomplete",
            source="prism",
            details=(
                f"Found {len(ctx.related_tests)} related test file(s); execution is reported separately."
                if ctx.related_tests
                else "No related test files were detected; test coverage is unknown."
            ),
        ))
        test_status = self._results_status(ctx.test_results, "unknown")
        checks.append(CheckResult(
            name="test_execution",
            status=test_status,
            source="test",
            details=(
                f"Received {len(ctx.test_results)} test execution result(s)."
                if ctx.test_results
                else "Tests were not executed by this review; related test discovery does not prove coverage."
            ),
        ))
        scanner_status = self._results_status(ctx.scanner_results, "unknown")
        checks.append(CheckResult(
            name="scanner_results",
            status=scanner_status,
            source="external",
            details=(
                f"Received {len(ctx.scanner_results)} scanner result(s)."
                if ctx.scanner_results
                else "No Coverity or Black Duck scanner results are available for this review."
            ),
        ))
        if ctx.security_sensitive:
            checks.append(CheckResult(
                name="security_review",
                status="incomplete",
                source="prism",
                details=f"Security-sensitive areas require human review: {', '.join(ctx.security_sensitive_reasons[:2])}.",
            ))
        return checks

    def _build_affected_components(self, ctx: ReviewContext) -> list[dict]:
        """Build the affected components list."""
        components = []
        seen_paths = set()
        for f in ctx.changed_files:
            if f["path"] not in seen_paths:
                seen_paths.add(f["path"])
                components.append({
                    "file_path": f["path"],
                    "status": f["status"],
                    "language": f.get("language"),
                    "symbols_changed": sum(1 for s in ctx.changed_symbols if s.file_path == f["path"]),
                })
        return components

    def _build_security_impacts(self, ctx: ReviewContext, llm_report: dict) -> list[dict]:
        """Build potential security impacts list."""
        impacts = []
        if ctx.security_sensitive:
            impacts.append({
                "description": llm_report.get("what_could_go_wrong") or "Security-sensitive code was modified; a vulnerability is not established.",
                "severity": "medium",
                "confidence": "hypothesis",
                "evidence_ref": ctx.security_sensitive_reasons,
            })

        for cc in ctx.config_changes:
            impacts.append({
                "description": f"Configuration file '{cc['path']}' was {cc['status']}. This may affect deployment, permissions, or security posture.",
                "severity": "low",
                "confidence": "hypothesis",
                "evidence_ref": [cc["path"]],
            })

        return impacts

    def _evidence_quality(self, ctx: ReviewContext, llm_report: dict) -> str:
        if not ctx.evidence:
            return "insufficient"
        if not self._index_complete(ctx):
            return "weak"
        if (
            self._results_status(ctx.scanner_results, "unavailable") == "passed"
            and self._results_status(ctx.test_results, "not_run") == "passed"
        ):
            return "strong"
        # A model cannot strengthen evidence beyond the checks actually available.
        return "moderate"

    def _build_executive_confidence(self, ctx: ReviewContext, llm_report: dict) -> str:
        if llm_report.get("_provider") == "fallback" or not ctx.evidence:
            return "low"
        quality = self._evidence_quality(ctx, llm_report)
        if quality in {"weak", "insufficient"}:
            return "low"
        confidence = llm_report.get("confidence_level", "low")
        if quality == "moderate" and confidence == "high":
            return "moderate"
        return confidence if confidence in {"high", "moderate", "low"} else "low"

    def _build_executive_summary(
        self,
        ctx: ReviewContext,
        llm_report: dict,
        policy_decision: PolicyDecision,
        pr_info: dict,
        checks: list[CheckResult] | None = None,
    ) -> dict:
        """Build an executive summary with explicit unknowns and real check lists."""
        checks = checks if checks is not None else self._build_checks(ctx)
        title = pr_info.get("pr_title")
        return {
            "what_changed": (
                llm_report.get("change_summary") or self._fallback_summary(ctx)
                if ctx.evidence
                else "No committed source evidence was available to describe the change."
            ),
            "why_made": (
                f"Pull request title: {title}. The motivation is not independently verified by code evidence."
                if title
                else "Reason not determined from the available evidence."
            ),
            "what_feature_does": (
                llm_report.get("functional_purpose")
                or "Feature purpose is unknown from the available evidence."
            ),
            "what_could_go_wrong": (
                llm_report.get("what_could_go_wrong")
                or (
                    "Security-sensitive areas were detected; whether controls were weakened is not established."
                    if ctx.security_sensitive
                    else "No specific risk was identified by the available analysis; this is not proof of safety."
                )
            ),
            "who_affected": (
                llm_report.get("who_or_what_affected")
                or "Unknown from the available evidence; dependent users or systems may be affected."
            ),
            "evidence_quality": self._evidence_quality(ctx, llm_report),
            "confidence": self._build_executive_confidence(ctx, llm_report),
            "checks_passed": [check.name for check in checks if check.status == "passed"],
            "checks_failed": [check.name for check in checks if check.status == "failed"],
            "checks_incomplete": [
                check.name for check in checks if check.status in {"incomplete", "unknown", "missing"}
            ],
            "reviewer_action": " ".join(policy_decision.reasons) or "Review the available evidence and limitations.",
        }

    def _build_technical_evidence(
        self,
        ctx: ReviewContext,
        findings: list[dict],
        llm_report: dict | None = None,
    ) -> dict:
        """Build the technical evidence view, including static graph scope."""
        return {
            "base_commit": ctx.base_sha,
            "head_commit": ctx.head_sha,
            "diff_stats": ctx.diff_stats,
            "changed_files": ctx.changed_files,
            "changed_symbols": [
                {
                    "name": symbol.name,
                    "file": symbol.file_path,
                    "lines": [symbol.start_line, symbol.end_line],
                    "change_type": symbol.change_type,
                    "signature": symbol.signature,
                    "has_before": symbol.before_code is not None,
                    "before_hash": symbol.before_hash,
                    "after_hash": symbol.after_hash,
                    "change_evidence": symbol.change_evidence,
                }
                for symbol in ctx.changed_symbols
            ],
            "evidence_items": [
                {
                    "file_path": item.file_path,
                    "line_range": [item.line_start, item.line_end],
                    "commit": item.commit_sha,
                    "source_type": item.source_type,
                    "description": item.description,
                    "snippet_preview": (
                        item.code_snippet[:500] + "..."
                        if len(item.code_snippet) > 500
                        else item.code_snippet
                    ),
                }
                for item in ctx.evidence
            ],
            "callers": ctx.callers,
            "callees": ctx.callees,
            "call_graph": {
                "status": ctx.call_graph_status,
                "scope": "changed_files",
                "limitations": ctx.call_graph_limitations,
            },
            "index_errors": ctx.index_errors,
            "unsupported_files": ctx.unsupported_files,
            "analysis_errors": ctx.analysis_errors,
            "findings_count": len(findings),
            "analysis_scope": (
                f"Read {len(ctx.analyzed_files)} of {len(ctx.changed_files)} changed files; "
                f"verified {len(ctx.changed_symbols)} symbol change(s) and retrieved "
                f"{len(ctx.evidence)} evidence item(s)."
            ),
            "limitations": self._build_limitations(ctx, llm_report or {}),
        }

    def _build_limitations(self, ctx: ReviewContext, llm_report: dict | None = None) -> list[str]:
        """Expose unavailable evidence and incomplete checks explicitly."""
        llm_report = llm_report or {}
        limits: list[str] = []
        if not ctx.diff_complete:
            limits.append("The committed base-to-head diff was not available.")
        if not ctx.evidence:
            limits.append("No source or diff evidence was gathered; findings must be verified manually.")
        if ctx.index_errors:
            limits.append("Indexing errors: " + "; ".join(ctx.index_errors))
        if ctx.analysis_errors:
            limits.append("Evidence retrieval errors: " + "; ".join(ctx.analysis_errors))
        if ctx.unsupported_files:
            limits.append("Unsupported or unparsed files: " + ", ".join(ctx.unsupported_files))
        missing = sorted(set(ctx.index_candidates) - set(ctx.successfully_indexed_files))
        if missing:
            limits.append("Required files were not indexed: " + ", ".join(missing))
        if ctx.index_candidates and not ctx.changed_symbols:
            limits.append("No content-changed symbols were detected; module-level changes may not be represented.")
        if not ctx.related_tests:
            limits.append("No related test files were detected; test coverage is unknown.")
        if not ctx.test_results:
            limits.append("Tests were not executed by this review; test discovery does not establish coverage.")
        if not ctx.scanner_results:
            limits.append("Coverity and Black Duck scanner results are unavailable; external security validation is incomplete.")
        limits.extend(ctx.call_graph_limitations)
        if llm_report.get("_provider") == "fallback":
            limits.append("A validated LLM explanation was unavailable; deterministic heuristics were used.")
        limits.extend(ctx.warnings)
        return list(dict.fromkeys(limits))

    def _build_uncertainty(self, ctx: ReviewContext, llm_report: dict) -> str:
        """Build an uncertainty statement from actual coverage gaps."""
        parts: list[str] = []
        confidence = self._build_executive_confidence(ctx, llm_report)
        parts.append(f"Overall analysis confidence: {confidence}.")
        if not ctx.evidence:
            parts.append("Limited evidence is available; findings require manual verification.")
        if not self._index_complete(ctx):
            parts.append("Code indexing or symbol detection is incomplete.")
        if ctx.security_sensitive:
            parts.append("Security-sensitive areas require human review; sensitivity is not proof of a vulnerability.")
        if not ctx.test_results:
            parts.append("Test execution results are unavailable.")
        if not ctx.scanner_results:
            parts.append("External scanner validation is unavailable.")
        if ctx.call_graph_limitations:
            parts.append(ctx.call_graph_limitations[-1])
        if llm_report.get("_provider") == "fallback":
            parts.append("The narrative uses deterministic heuristics rather than validated model output.")
        return " ".join(parts)

    def _build_coverage(
        self,
        ctx: ReviewContext,
        llm_report: dict | None = None,
        checks: list[CheckResult] | None = None,
    ) -> dict:
        """Report core completion separately from complete validation coverage."""
        llm_report = llm_report or {}
        checks = checks if checks is not None else self._build_checks(ctx)
        index_complete = self._index_complete(ctx)
        analysis_complete = self._analysis_complete(ctx, llm_report)
        llm_available = bool(llm_report) and llm_report.get("_provider") != "fallback"
        test_status = self._results_status(ctx.test_results, "not_run")
        scanner_status = self._results_status(ctx.scanner_results, "unavailable")
        incomplete: list[str] = []
        if not ctx.diff_complete:
            incomplete.append("diff_analysis")
        if not index_complete:
            incomplete.append("code_indexing")
        if ctx.unsupported_files:
            incomplete.append("unsupported_files")
        if not ctx.symbol_detection_complete:
            incomplete.append("symbol_detection")
        if not ctx.evidence:
            incomplete.append("source_evidence")
        if not llm_available:
            incomplete.append("llm_explanation")
        if not ctx.related_tests:
            incomplete.append("test_discovery")
        if test_status != "passed":
            incomplete.append("test_execution")
        if scanner_status != "passed":
            incomplete.append("scanner_results")
        if ctx.call_graph_status != "complete":
            incomplete.append("repository_call_graph")
        incomplete.extend(
            check.name for check in checks
            if check.status in {"failed", "unknown", "incomplete", "missing"}
            and check.name not in incomplete
        )
        analyzed = set(ctx.analyzed_files)
        analyzed.update(item.file_path for item in ctx.evidence)
        return {
            "files_changed": len(ctx.changed_files),
            "files_analyzed": len(analyzed),
            "symbols_analyzed": len(ctx.changed_symbols),
            "evidence_items": len(ctx.evidence),
            "index_complete": index_complete,
            "analysis_complete": analysis_complete,
            "diff_complete": ctx.diff_complete,
            "symbol_detection_complete": ctx.symbol_detection_complete,
            "callers_retrieved": sum(len(entry["calls"]) for entry in ctx.callers),
            "callees_retrieved": sum(len(entry["calls"]) for entry in ctx.callees),
            "call_graph_status": ctx.call_graph_status,
            "tests_found": len(ctx.related_tests),
            "tests_executed": bool(ctx.test_results),
            "test_execution_status": test_status,
            "config_changes": len(ctx.config_changes),
            "security_sensitive": ctx.security_sensitive,
            "scanner_results_available": bool(ctx.scanner_results),
            "scanner_status": scanner_status,
            "llm_available": llm_available,
            "complete": not incomplete,
            "incomplete_items": list(dict.fromkeys(incomplete)),
        }

    def _build_recommendation(
        self,
        decision: PolicyDecision,
        coverage: dict | None = None,
    ) -> str:
        """Build recommended action text without overstating incomplete coverage."""
        if decision.state == ReviewState.READY_FOR_POLICY_REVIEW:
            if coverage and not coverage.get("complete"):
                return (
                    "All required checks passed, but analysis coverage remains incomplete. "
                    "Review the listed limitations before approval; passing checks do not guarantee safety."
                )
            return (
                "All required checks passed. This change is eligible for approval under configured policy, "
                "but automated checks do not guarantee safety."
            )
        base = {
            ReviewState.REVIEW_REQUIRED: "Manual review is required. Review the evidence and verify the findings before approving.",
            ReviewState.BLOCKED_BY_FINDING: "This change is blocked by high-severity findings. Address the blocking findings before proceeding.",
            ReviewState.ANALYSIS_INCOMPLETE: "Analysis is incomplete. Resolve indexing or evidence failures before relying on this report.",
            ReviewState.FAILED_CHECKS: "One or more checks failed. Resolve the failures before proceeding.",
            ReviewState.HUMAN_SECURITY_REVIEW_REQUIRED: "This change touches security-sensitive code and requires human security review. Verify that authorization, validation, and data protection controls are not weakened.",
        }
        return base.get(decision.state, "Review the evidence and limitations before approving.")
