"""Tests for the review workflow and deterministic policy engine."""

from unittest.mock import AsyncMock

import pytest

from prism.core.git_mirror import ChangedFile, DiffResult
from prism.core.indexer import CodeIndexer
from prism.core.policy import (
    CheckResult,
    PolicyDecision,
    PolicyEngine,
    PolicyInput,
    ReviewState,
)
from prism.core.review import ChangedSymbol, EvidenceItem, ReviewContext, ReviewEngine
from prism.llm.provider import LLMProvider, LLMResponse, StubProvider


class TestPolicyEngine:
    """Test the deterministic review state computation."""

    def setup_method(self):
        self.engine = PolicyEngine()

    def test_analysis_incomplete_when_index_not_done(self):
        inp = PolicyInput(index_complete=False, analysis_complete=True)
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.ANALYSIS_INCOMPLETE
        assert "Indexing has not completed" in decision.reasons[0]

    def test_analysis_incomplete_when_analysis_not_done(self):
        inp = PolicyInput(index_complete=True, analysis_complete=False)
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.ANALYSIS_INCOMPLETE
        assert "Code analysis has not completed" in decision.reasons[0]

    def test_failed_checks_takes_priority(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            checks=[
                CheckResult(name="ci", status="failed", source="ci"),
                CheckResult(name="lint", status="passed", source="ci"),
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.FAILED_CHECKS
        assert len(decision.failed_checks) == 1
        assert decision.failed_checks[0].name == "ci"

    def test_blocking_finding_blocks_review(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            findings=[
                {
                    "title": "SQL Injection",
                    "severity": "high",
                    "confidence": "confirmed",
                    "is_blocking": True,
                },
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.BLOCKED_BY_FINDING
        assert len(decision.blocking_findings) == 1

    def test_hypothesis_high_severity_does_not_block(self):
        """A hypothesis (unconfirmed) high-severity finding should not block."""
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            findings=[
                {
                    "title": "Possible issue",
                    "severity": "high",
                    "confidence": "hypothesis",
                    "is_blocking": False,
                },
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.READY_FOR_POLICY_REVIEW

    def test_security_sensitive_requires_human_review(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            security_sensitive=True,
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.HUMAN_SECURITY_REVIEW_REQUIRED

    def test_security_sensitive_with_incomplete_checks(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            security_sensitive=True,
            checks=[
                CheckResult(name="scanner", status="incomplete", source="external"),
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.HUMAN_SECURITY_REVIEW_REQUIRED
        assert len(decision.incomplete_checks) == 1

    def test_incomplete_checks_require_review(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            checks=[
                CheckResult(name="scanner", status="incomplete", source="external"),
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.REVIEW_REQUIRED
        assert len(decision.incomplete_checks) == 1

    def test_all_clear_ready_for_policy_review(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            checks=[
                CheckResult(name="ci", status="passed", source="ci"),
                CheckResult(name="tests", status="passed", source="test"),
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.READY_FOR_POLICY_REVIEW

    def test_low_severity_findings_require_review(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            findings=[
                {
                    "title": "Minor issue",
                    "severity": "low",
                    "confidence": "likely",
                    "is_blocking": False,
                },
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.REVIEW_REQUIRED

    def test_required_scanner_results_missing(self):
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            requires_scanner_results=True,
            has_scanner_results=False,
        )
        decision = self.engine.evaluate(inp)
        # Scanner results are required but missing → incomplete check
        assert decision.state == ReviewState.REVIEW_REQUIRED
        assert any(c.name == "scanner_results" for c in decision.incomplete_checks)

    def test_priority_order_failed_before_blocked(self):
        """Failed checks take priority over blocking findings."""
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            checks=[
                CheckResult(name="ci", status="failed", source="ci"),
            ],
            findings=[
                {
                    "title": "Critical",
                    "severity": "critical",
                    "confidence": "confirmed",
                    "is_blocking": True,
                },
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.FAILED_CHECKS

    def test_blocked_before_security_sensitive(self):
        """Blocking findings take priority over security-sensitive flag."""
        inp = PolicyInput(
            index_complete=True,
            analysis_complete=True,
            security_sensitive=True,
            findings=[
                {
                    "title": "Critical",
                    "severity": "high",
                    "confidence": "confirmed",
                    "is_blocking": True,
                },
            ],
        )
        decision = self.engine.evaluate(inp)
        assert decision.state == ReviewState.BLOCKED_BY_FINDING


BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40


def _mirror_with_files(changed_files, base_files, head_files):
    mirror = AsyncMock()
    mirror.get_diff.return_value = DiffResult(
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=changed_files,
        stats={"additions": 2, "deletions": 1},
    )

    async def get_file_content(path, commit_sha):
        files = base_files if commit_sha == BASE_SHA else head_files
        return files.get(path)

    mirror.get_file_content.side_effect = get_file_content
    mirror.get_file_patch.return_value = ""
    return mirror


def _report_context():
    return ReviewContext(
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        changed_files=[{
            "path": "src/app.py",
            "status": "modified",
            "additions": 1,
            "deletions": 1,
            "language": "python",
        }],
        changed_symbols=[ChangedSymbol(
            name="render",
            file_path="src/app.py",
            start_line=1,
            end_line=2,
            change_type="modified",
            after_code="def render():\n    return 2\n",
            after_hash="2" * 64,
            change_evidence="content_hash_diff",
        )],
        evidence=[EvidenceItem(
            file_path="src/app.py",
            line_start=1,
            line_end=2,
            commit_sha=HEAD_SHA,
            code_snippet="def render():\n    return 2\n",
            source_type="diff",
            description="Content-verified symbol change",
        )],
        analyzed_files=["src/app.py"],
        index_candidates=["src/app.py"],
        successfully_indexed_files=["src/app.py"],
        diff_complete=True,
        symbol_detection_complete=True,
        call_graph_status="partial",
        call_graph_limitations=["Repository-wide callsites were not searched."],
    )


def _use_stub_provider(monkeypatch):
    provider = StubProvider()
    monkeypatch.setattr(
        "prism.core.review.get_available_provider",
        AsyncMock(return_value=provider),
    )
    return provider


class _InvalidNarrativeProvider(LLMProvider):
    def __init__(self):
        self.calls = 0

    @property
    def model_name(self):
        return "invalid-narrative-test"

    @property
    def provider_name(self):
        return "invalid-narrative-test"

    async def is_available(self):
        return True

    async def generate(self, prompt, system_prompt="", temperature=0.1, response_schema=None):
        self.calls += 1
        return LLMResponse(
            text='{"evidence_quality":"definitely-perfect"}',
            model=self.model_name,
            success=True,
        )


class _ExtraNarrativeProvider(LLMProvider):
    def __init__(self):
        self.calls = 0

    @property
    def model_name(self):
        return "extra-narrative-test"

    @property
    def provider_name(self):
        return "extra-narrative-test"

    async def is_available(self):
        return True

    async def generate(self, prompt, system_prompt="", temperature=0.1, response_schema=None):
        self.calls += 1
        return LLMResponse(
            text=(
                '{"change_summary":"Adjusted rendering",'
                '"evidence_quality":"moderate","confidence_level":"low",'
                '"approved":true,"safety_claim":"safe"}'
            ),
            model=self.model_name,
            success=True,
        )


class _ValidNarrativeProvider(LLMProvider):
    @property
    def model_name(self):
        return "valid-narrative-test"

    @property
    def provider_name(self):
        return "valid-narrative-test"

    async def is_available(self):
        return True

    async def generate(self, prompt, system_prompt="", temperature=0.1, response_schema=None):
        return LLMResponse(
            text=(
                '{"change_summary":"Adjusted rendering",'
                '"functional_purpose":"Render the updated value",'
                '"what_could_go_wrong":"No specific risk identified.",'
                '"who_or_what_affected":"Callers of render",'
                '"evidence_quality":"moderate","confidence_level":"moderate"}'
            ),
            model=self.model_name,
            success=True,
        )


class TestReviewEvidenceIntegrity:
    async def test_configuration_reason_without_quotes_builds_finding(self):
        path = "deploy/settings.yaml"
        changed = ChangedFile(
            path=path,
            status="modified",
            patch="@@ -1 +1 @@\n-enabled: false\n+enabled: true\n",
        )
        mirror = _mirror_with_files(
            [changed],
            {path: "enabled: false\n"},
            {path: "enabled: true\n"},
        )
        engine = ReviewEngine(mirror, CodeIndexer())

        ctx = await engine.gather_context(BASE_SHA, HEAD_SHA)
        findings = await engine._build_findings(ctx, engine._fallback_analysis(ctx))

        assert f"Configuration file changed: {path}" in ctx.security_sensitive_reasons
        finding = next(item for item in findings if item["rule_id"] == "PRISM-SEC-SENSITIVE")
        assert finding["file_path"] == path
        assert finding["evidence"]
        assert finding["evidence"][0]["commit_sha"] == HEAD_SHA

    async def test_security_reason_without_filename_does_not_fabricate_evidence(self):
        engine = ReviewEngine(AsyncMock(), CodeIndexer())
        ctx = ReviewContext(
            base_sha=BASE_SHA,
            head_sha=HEAD_SHA,
            security_sensitive=True,
            security_sensitive_reasons=["Organization-wide dependency policy changed"],
        )

        findings = await engine._build_findings(ctx, {"_provider": "fallback"})

        assert len(findings) == 1
        assert findings[0]["file_path"] is None
        assert findings[0]["line_range"] == []
        assert findings[0]["evidence"] == []

    async def test_changed_symbols_use_base_and_head_content_hashes(self):
        path = "src/service.py"
        base = (
            "def unchanged():\n"
            "    return 1\n\n"
            "def modified():\n"
            "    return 2\n\n"
            "def removed():\n"
            "    return 3\n"
        )
        head = (
            "def unchanged():\n"
            "    return 1\n\n"
            "def modified():\n"
            "    return 20\n\n"
            "def added():\n"
            "    return 4\n"
        )
        changed = ChangedFile(
            path=path,
            status="modified",
            patch="@@ -1,9 +1,9 @@\n def unchanged():\n",
        )
        mirror = _mirror_with_files([changed], {path: base}, {path: head})
        engine = ReviewEngine(mirror, CodeIndexer())

        ctx = await engine.gather_context(BASE_SHA, HEAD_SHA)
        symbols = {symbol.name: symbol for symbol in ctx.changed_symbols}

        assert set(symbols) == {"added", "modified", "removed"}
        assert symbols["added"].change_type == "added"
        assert symbols["added"].change_evidence == "present_only_in_head"
        assert symbols["modified"].change_type == "modified"
        assert symbols["modified"].change_evidence == "content_hash_diff"
        assert symbols["modified"].before_hash != symbols["modified"].after_hash
        assert symbols["removed"].change_type == "removed"
        assert symbols["removed"].change_evidence == "present_only_in_base"
        assert ctx.symbol_detection_complete
        assert ReviewEngine._index_complete(ctx)

        callers = {entry["symbol"]: entry for entry in ctx.callers}
        callees = {entry["symbol"]: entry for entry in ctx.callees}
        assert "removed" not in callers
        assert "removed" not in callees
        assert any("absent at head" in limitation for limitation in ctx.call_graph_limitations)

    async def test_review_separates_parse_errors_from_unsupported_files(self):
        path = "src/broken.py"
        mirror = _mirror_with_files(
            [ChangedFile(path=path, status="modified", patch="@@ -1 +1 @@\n")],
            {path: "def render():\n    return 1\n"},
            {path: "def render(:\n    return 2\n"},
        )
        engine = ReviewEngine(mirror, CodeIndexer())

        ctx = await engine.gather_context(BASE_SHA, HEAD_SHA)

        assert ctx.index_errors
        assert any(error.startswith(f"{path}:") for error in ctx.index_errors)
        assert path not in ctx.unsupported_files
        assert path not in ctx.successfully_indexed_files
        assert not ctx.symbol_detection_complete
        assert not ReviewEngine._index_complete(ctx)

    async def test_callers_and_callees_are_static_evidence_not_placeholders(self):
        path = "src/calls.py"
        base = (
            "def helper():\n"
            "    return 1\n\n"
            "def caller():\n"
            "    return helper()\n"
        )
        head = (
            "def helper():\n"
            "    return 2\n\n"
            "def caller():\n"
            "    return helper() + 1\n"
        )
        mirror = _mirror_with_files(
            [ChangedFile(path=path, status="modified", patch="@@ -1,5 +1,5 @@\n")],
            {path: base},
            {path: head},
        )
        engine = ReviewEngine(mirror, CodeIndexer())

        ctx = await engine.gather_context(BASE_SHA, HEAD_SHA)
        callers = {entry["symbol"]: entry for entry in ctx.callers}
        callees = {entry["symbol"]: entry for entry in ctx.callees}

        assert ctx.call_graph_status == "partial"
        assert callers["helper"]["status"] == "partial"
        assert callers["helper"]["calls"] == [{
            "symbol": "caller",
            "file": path,
            "line": 5,
            "evidence": f"Call syntax at {path}:5",
            "certainty": "inferred",
        }]
        assert callees["caller"]["status"] == "partial"
        assert callees["caller"]["calls"] == [{
            "symbol": "helper",
            "file": path,
            "line": 5,
            "evidence": f"Call syntax at {path}:5",
            "certainty": "inferred",
        }]
        assert "helper" not in callees
        assert any(
            item.source_type == "caller"
            and item.file_path == path
            and item.line_start == 5
            and item.code_snippet == "    return helper() + 1"
            and item.commit_sha == HEAD_SHA
            for item in ctx.evidence
        )
        assert any("unchanged files" in limitation for limitation in ctx.call_graph_limitations)

    async def test_report_exposes_unavailable_tests_scanners_and_partial_graph(self, monkeypatch):
        _use_stub_provider(monkeypatch)
        engine = ReviewEngine(AsyncMock(), CodeIndexer())

        report = await engine.generate_report(
            _report_context(),
            {"pr_title": "Adjust rendering"},
        )
        checks = {check["name"]: check for check in report["required_checks"]}
        coverage = report["analysis_coverage"]
        summary = report["executive_summary"]

        assert checks["test_discovery"]["status"] == "incomplete"
        assert checks["test_execution"]["status"] == "unknown"
        assert checks["scanner_results"]["status"] == "unknown"
        assert "test_execution" in summary["checks_incomplete"]
        assert "scanner_results" in summary["checks_incomplete"]
        assert "not independently verified" in summary["why_made"]
        assert "unknown" in summary["what_feature_does"].lower()
        assert coverage["index_complete"] is True
        assert coverage["analysis_complete"] is True
        assert coverage["complete"] is False
        assert coverage["tests_executed"] is False
        assert coverage["scanner_results_available"] is False
        assert {"test_execution", "scanner_results", "repository_call_graph"}.issubset(
            coverage["incomplete_items"]
        )
        assert report["analysis_mode"] == "deterministic"
        assert report["llm_model"] is None

    async def test_index_errors_make_analysis_incomplete(self, monkeypatch):
        _use_stub_provider(monkeypatch)
        engine = ReviewEngine(AsyncMock(), CodeIndexer())
        ctx = _report_context()
        ctx.successfully_indexed_files = []
        ctx.index_errors = ["src/app.py: ValueError: syntax errors"]
        ctx.symbol_detection_complete = False

        report = await engine.generate_report(ctx)
        coverage = report["analysis_coverage"]
        checks = {check["name"]: check for check in report["required_checks"]}

        assert coverage["index_complete"] is False
        assert coverage["analysis_complete"] is False
        assert coverage["complete"] is False
        assert "code_indexing" in coverage["incomplete_items"]
        assert checks["code_indexing"]["status"] == "incomplete"
        assert report["review_state"] == ReviewState.ANALYSIS_INCOMPLETE.value
        assert any("Indexing errors" in limitation for limitation in coverage["incomplete_items"] + report["technical_evidence"]["limitations"])

    async def test_schema_failure_uses_deterministic_caller_fallback(self, monkeypatch):
        provider = _InvalidNarrativeProvider()
        monkeypatch.setattr(
            "prism.core.review.get_available_provider",
            AsyncMock(return_value=provider),
        )
        engine = ReviewEngine(AsyncMock(), CodeIndexer())

        report = await engine.generate_report(_report_context())

        assert provider.calls == 3
        assert report["analysis_mode"] == "deterministic"
        assert report["llm_model"] is None
        assert report["analysis_coverage"]["llm_available"] is False
        assert "deterministic" in report["change_summary"].lower()
        assert any(
            "deterministic heuristics" in limitation
            for limitation in report["technical_evidence"]["limitations"]
        )

    async def test_extra_llm_fields_are_rejected_instead_of_trusted(self, monkeypatch):
        provider = _ExtraNarrativeProvider()
        monkeypatch.setattr(
            "prism.core.review.get_available_provider",
            AsyncMock(return_value=provider),
        )
        engine = ReviewEngine(AsyncMock(), CodeIndexer())

        report = await engine.generate_report(_report_context())

        assert provider.calls == 3
        assert report["analysis_mode"] == "deterministic"
        assert report["llm_model"] is None
        assert "approved" not in report["technical_evidence"]
        assert "safety_claim" not in report["technical_evidence"]

    async def test_policy_receives_evidence_backed_completion_values(self, monkeypatch):
        _use_stub_provider(monkeypatch)
        engine = ReviewEngine(
            AsyncMock(), CodeIndexer(), require_scanner_results=True,
        )
        ctx = _report_context()
        ctx.evidence = []
        ctx.successfully_indexed_files = []
        ctx.index_errors = ["src/app.py: parse failed"]
        ctx.symbol_detection_complete = False
        ctx.scanner_results = [{"status": "failed", "summary": {}}]
        captured = {}

        def evaluate(policy_input):
            captured["analysis_complete"] = policy_input.analysis_complete
            captured["index_complete"] = policy_input.index_complete
            captured["has_scanner_results"] = policy_input.has_scanner_results
            captured["requires_scanner_results"] = policy_input.requires_scanner_results
            return PolicyEngine().evaluate(policy_input)

        monkeypatch.setattr(engine.policy, "evaluate", evaluate)
        report = await engine.generate_report(ctx)

        assert captured == {
            "analysis_complete": False,
            "index_complete": False,
            "has_scanner_results": True,
            "requires_scanner_results": True,
        }
        assert report["review_state"] == ReviewState.ANALYSIS_INCOMPLETE.value

    async def test_coverage_complete_requires_real_validation_evidence(self, monkeypatch):
        monkeypatch.setattr(
            "prism.core.review.get_available_provider",
            AsyncMock(return_value=_ValidNarrativeProvider()),
        )
        engine = ReviewEngine(AsyncMock(), CodeIndexer())
        ctx = _report_context()
        ctx.related_tests = [{"path": "tests/test_app.py", "for": "src/app.py"}]
        ctx.test_results = [{"status": "passed"}]
        ctx.scanner_results = [{"status": "passed"}]
        ctx.call_graph_status = "complete"
        ctx.call_graph_limitations = []

        complete = await engine.generate_report(ctx)
        assert complete["analysis_coverage"]["complete"] is True
        assert complete["analysis_coverage"]["incomplete_items"] == []

        ctx.scanner_results = []
        incomplete = await engine.generate_report(ctx)
        assert incomplete["analysis_coverage"]["complete"] is False
        assert "scanner_results" in incomplete["analysis_coverage"]["incomplete_items"]
