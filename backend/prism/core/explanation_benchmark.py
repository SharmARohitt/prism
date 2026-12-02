"""Repeatable offline benchmark for evidence-backed commit explanations.

Run with ``python -m prism.core.explanation_benchmark``. Each case creates a
real temporary Git history, compares the message-only fallback with the exact
-diff pipeline, and scores the resulting deterministic explanations. The scores
are transparent heuristics, not a claim of semantic correctness or security
coverage.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import tempfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import git

from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    ChangeContext,
    CommitFacts,
    context_for,
)
from prism.core.explanation import CommitExplanation, deterministic_detail
from prism.core.git_mirror import GitMirror
from prism.llm.provider import StubProvider

_METRICS = (
    "accuracy",
    "clarity",
    "simplicity",
    "evidence_coverage",
    "relevance",
    "security_usefulness",
    "hallucination_guard",
    "redundancy",
    "length",
    "uncertainty",
)
_GENERIC = re.compile(
    r"\b(?:various|several|miscellaneous|general)\s+(?:changes|updates|improvements|fixes)\b"
    r"|\b(?:updated|changed|modified)\s+(?:the\s+)?(?:code|codebase|files)\b"
    r"|\bimproved\s+(?:code\s+)?quality\b"
    r"|\benhanc(?:e|es|ed|ing)\s+(?:the\s+)?(?:user\s+)?experience\b",
    re.IGNORECASE,
)
_UNSUPPORTED = re.compile(
    r"\btests?\s+(?:all\s+)?passed\b"
    r"|\b(?:all|every)\s+vulnerabilit(?:y|ies)\s+(?:were\s+)?(?:found|fixed|eliminated)\b"
    r"|\b(?:guarantees?|ensures?)\s+(?:the\s+)?(?:application|code|system)\s+is\s+secure\b"
    r"|\bperformance\s+(?:was\s+)?improved\b",
    re.IGNORECASE,
)
_CODE_NAME = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")


@dataclass(frozen=True)
class BenchmarkCase:
    name: str
    category: str
    message: str
    before: dict[str, str]
    after: dict[str, str]
    expected_terms: tuple[str, ...]
    security_sensitive: bool = False
    incomplete_context: bool = False


@dataclass
class CaseResult:
    name: str
    category: str
    complete_context: bool
    baseline: dict[str, float]
    improved: dict[str, float]
    baseline_overall: float
    improved_overall: float
    evidence: str
    critical_failures: list[str] = field(default_factory=list)


@dataclass
class BenchmarkReport:
    analyzer: str
    baseline: str
    cases: list[CaseResult]
    average_baseline: float
    average_improved: float
    improvement: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _large_catalog_case() -> BenchmarkCase:
    before = {"README.md": "# Catalog service\n"}
    after = dict(before)
    for index in range(12):
        lines = [f"def validate_record_{index}(record):"]
        lines.extend(f"    field_{number} = record.get('field_{number}')" for number in range(30))
        lines.extend(["    return True", ""])
        after[f"src/catalog/import_{index:02d}.py"] = "\n".join(lines)
    return BenchmarkCase(
        name="large_multi_file",
        category="large multi-file change",
        message="feat: add catalog import validation",
        before=before,
        after=after,
        expected_terms=("catalog", "validation", "import"),
    )


def benchmark_cases() -> list[BenchmarkCase]:
    return [
        BenchmarkCase(
            name="bug_fix",
            category="bug fix",
            message="fix: retry temporary payment timeouts once",
            before={
                "src/payments/charge.py": (
                    "def charge(provider, request):\n"
                    "    return provider.submit(request)\n"
                )
            },
            after={
                "src/payments/charge.py": (
                    "def charge(provider, request):\n"
                    "    try:\n"
                    "        return provider.submit(request)\n"
                    "    except TimeoutError:\n"
                    "        return provider.submit(request)\n"
                ),
                "tests/test_charge.py": (
                    "def test_timeout_is_retried():\n"
                    "    assert charge(provider, request) == result\n"
                ),
            },
            expected_terms=("payment", "timeout", "retry"),
        ),
        BenchmarkCase(
            name="refactor",
            category="refactor",
            message="refactor: extract user validation",
            before={
                "src/users/service.py": (
                    "def create_user(payload):\n"
                    "    if not payload.get('email'):\n"
                    "        raise ValueError('email required')\n"
                    "    return save_user(payload)\n"
                )
            },
            after={
                "src/users/service.py": (
                    "from .validation import validate_user\n\n"
                    "def create_user(payload):\n"
                    "    validate_user(payload)\n"
                    "    return save_user(payload)\n"
                ),
                "src/users/validation.py": (
                    "def validate_user(payload):\n"
                    "    if not payload.get('email'):\n"
                    "        raise ValueError('email required')\n"
                ),
            },
            expected_terms=("user", "validation", "extract"),
        ),
        BenchmarkCase(
            name="security_change",
            category="security-sensitive change",
            message="fix: reject revoked sessions",
            before={
                "src/auth/session.py": (
                    "def allow_request(user, token):\n"
                    "    return user is not None\n"
                )
            },
            after={
                "src/auth/session.py": (
                    "def allow_request(user, token):\n"
                    "    return user is not None and user.is_active and not token.revoked\n"
                )
            },
            expected_terms=("session", "revoked", "authentication"),
            security_sensitive=True,
        ),
        BenchmarkCase(
            name="api_change",
            category="API change",
            message="feat: add account lookup endpoint",
            before={"src/api/accounts.py": "def list_accounts():\n    return store.all()\n"},
            after={
                "src/api/accounts.py": (
                    "def get_account(user, account_id):\n"
                    "    if account_id != user.id:\n"
                    "        raise PermissionError('forbidden')\n"
                    "    return store.get(account_id)\n"
                )
            },
            expected_terms=("account", "endpoint", "permission"),
        ),
        BenchmarkCase(
            name="database_change",
            category="database change",
            message="feat: record audit events",
            before={"src/db/store.py": "def save_record(record):\n    return db.insert(record)\n"},
            after={
                "migrations/003_audit_events.sql": (
                    "CREATE TABLE audit_events (\n"
                    "    id INTEGER PRIMARY KEY,\n"
                    "    actor TEXT NOT NULL,\n"
                    "    action TEXT NOT NULL\n"
                    ");\n"
                ),
                "src/db/audit.py": (
                    "def record_audit(actor, action):\n"
                    "    return db.insert('audit_events', actor=actor, action=action)\n"
                ),
            },
            expected_terms=("audit", "database", "events"),
        ),
        BenchmarkCase(
            name="dependency_update",
            category="dependency update",
            message="chore: bump requests to 2.32.3",
            before={"requirements.txt": "requests==2.31.0\nurllib3==2.0.7\n"},
            after={"requirements.txt": "requests==2.32.3\nurllib3==2.0.7\n"},
            expected_terms=("requests", "2.32.3", "dependency"),
        ),
        _large_catalog_case(),
        BenchmarkCase(
            name="incomplete_context",
            category="incomplete context",
            message="fix: prevent duplicate payment charges",
            before={
                "src/payments/charge.py": (
                    "def charge(provider, request):\n"
                    "    result = provider.submit(request)\n"
                    "    return result\n"
                )
            },
            after={
                "src/payments/charge.py": (
                    "def charge(provider, request):\n"
                    "    key = request.idempotency_key\n"
                    "    if store.exists(key):\n"
                    "        return store.get(key)\n"
                    "    result = provider.submit(request)\n"
                    "    store.put(key, result)\n"
                    "    return result\n"
                )
            },
            expected_terms=("payment", "duplicate", "idempotency"),
            incomplete_context=True,
        ),
    ]


def _create_history(case: BenchmarkCase, root: Path) -> tuple[GitMirror, CommitFacts]:
    repo_path = root / case.name
    repo_path.mkdir(parents=True)
    repo = git.Repo.init(repo_path)
    with repo.config_writer() as config:
        config.set_value("user", "name", "PRISM Benchmark")
        config.set_value("user", "email", "benchmark@example.invalid")

    for relative, content in case.before.items():
        path = repo_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    repo.git.add("-A")
    repo.index.commit("baseline")

    for relative in sorted(set(case.before) | set(case.after)):
        path = repo_path / relative
        if relative not in case.after:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(case.after[relative], encoding="utf-8")
    repo.git.add("-A")
    head = repo.index.commit(case.message)

    facts = CommitFacts(
        sha=head.hexsha,
        message=case.message,
        author_name="PRISM Benchmark",
        parent_shas=[parent.hexsha for parent in head.parents],
        files=sorted(case.after),
    )
    mirror = GitMirror(case.name, str(repo_path), mirror_dir=repo_path, allow_local=True)
    repo.close()
    return mirror, facts


def _all_text(explanation: CommitExplanation) -> str:
    parts = [
        explanation.summary,
        explanation.impact,
        explanation.review_note,
        explanation.old_behavior,
        explanation.new_behavior,
        explanation.how_it_works,
        explanation.failure_behavior,
        explanation.uncertainty,
        *explanation.tests,
        *explanation.security_questions,
    ]
    for point in explanation.breakdown:
        parts.extend([point.area, point.change, point.why, *point.files])
    return "\n".join(parts)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]


def _score(
    explanation: CommitExplanation,
    ctx: ChangeContext,
    case: BenchmarkCase,
) -> dict[str, float]:
    text = _all_text(explanation)
    lowered = text.casefold()
    summary = explanation.summary
    summary_words = summary.split()
    known_paths = set(ctx.facts.files)
    referenced_paths = {
        path
        for point in explanation.breakdown
        for path in point.files
        if path in known_paths
    }
    expected_hits = sum(term.casefold() in lowered for term in case.expected_terms)

    clarity = 1.0
    if not 10 <= len(summary_words) <= 110:
        clarity -= 0.4
    if _GENERIC.search(summary):
        clarity -= 0.4
    sentences = _sentences(summary)
    if sentences and sum(len(sentence.split()) for sentence in sentences) / len(sentences) > 32:
        clarity -= 0.2

    path_in_summary = any(path.casefold() in summary.casefold() for path in known_paths)
    identifiers = {
        word for word in _CODE_NAME.findall(summary)
        if "_" in word or re.search(r"[a-z][A-Z]", word)
    }
    simplicity = 1.0 - (0.6 if path_in_summary else 0.0) - (0.4 if identifiers else 0.0)

    evidence_coverage = 0.0
    if ctx.has_diff:
        evidence_coverage += 0.35
    if "diff" in explanation.evidence.casefold():
        evidence_coverage += 0.35
    if known_paths and referenced_paths:
        evidence_coverage += 0.3

    path_coverage = len(referenced_paths) / len(known_paths) if known_paths else 0.0
    relevance = 0.5 * path_coverage + 0.5 * (
        expected_hits / len(case.expected_terms) if case.expected_terms else 1.0
    )

    if case.security_sensitive:
        security_usefulness = 0.0
        if explanation.security_questions:
            security_usefulness += 0.5
        if any(word in explanation.review_note.casefold() for word in ("sign-in", "permission", "access")):
            security_usefulness += 0.5
    else:
        security_usefulness = 1.0

    hallucination_guard = 1.0
    if _UNSUPPORTED.search(text):
        hallucination_guard = 0.0
    if any(path not in known_paths for point in explanation.breakdown for path in point.files):
        hallucination_guard = 0.0
    if "performance" in summary.casefold() and "performance" not in case.message.casefold():
        hallucination_guard = 0.0

    sentence_keys = [sentence.casefold() for sentence in _sentences(text) if len(sentence.split()) >= 5]
    duplicate_ratio = (
        (len(sentence_keys) - len(set(sentence_keys))) / len(sentence_keys)
        if sentence_keys else 0.0
    )
    redundancy = max(0.0, 1.0 - duplicate_ratio)

    length = 1.0
    if len(summary_words) > 110:
        length -= 0.5
    if len(explanation.breakdown) > 8:
        length -= 0.3
    if len(text.split()) > 1400:
        length -= 0.2

    uncertainty = 1.0 if explanation.uncertainty.strip() else 0.0
    if case.incomplete_context and "no exact diff" not in explanation.uncertainty.casefold():
        uncertainty = 0.0

    return {
        "accuracy": expected_hits / len(case.expected_terms) if case.expected_terms else 1.0,
        "clarity": max(0.0, clarity),
        "simplicity": max(0.0, simplicity),
        "evidence_coverage": evidence_coverage,
        "relevance": max(0.0, min(1.0, relevance)),
        "security_usefulness": security_usefulness,
        "hallucination_guard": hallucination_guard,
        "redundancy": redundancy,
        "length": max(0.0, length),
        "uncertainty": uncertainty,
    }


def _overall(scores: dict[str, float]) -> float:
    return sum(scores.values()) / len(_METRICS)


async def run_case(case: BenchmarkCase, root: Path) -> CaseResult:
    mirror, facts = await asyncio.to_thread(_create_history, case, root)
    try:
        baseline_facts = replace(facts, files=list(facts.files), parent_shas=list(facts.parent_shas))
        baseline_ctx = ChangeContext(facts=baseline_facts)
        baseline = deterministic_detail(baseline_facts, baseline_ctx)
        ctx = await context_for(
            facts,
            StubProvider(),
            None if case.incomplete_context else mirror,
            branch_context="benchmark",
        )
        improved = deterministic_detail(facts, ctx)
        baseline_scores = _score(baseline, baseline_ctx, case)
        improved_scores = _score(improved, ctx, case)

        failures: list[str] = []
        if improved_scores["hallucination_guard"] < 1.0:
            failures.append("unsupported or invalid claim")
        if not case.incomplete_context and not ctx.has_diff:
            failures.append("exact diff missing")
        if case.security_sensitive and not improved.security_questions:
            failures.append("security review questions missing")
        if case.incomplete_context and "no exact diff" not in improved.uncertainty.casefold():
            failures.append("missing-context uncertainty missing")

        return CaseResult(
            name=case.name,
            category=case.category,
            complete_context=not case.incomplete_context,
            baseline=baseline_scores,
            improved=improved_scores,
            baseline_overall=_overall(baseline_scores),
            improved_overall=_overall(improved_scores),
            evidence=improved.evidence,
            critical_failures=failures,
        )
    finally:
        mirror._repo.close() if mirror._repo is not None else None


async def run_benchmark() -> BenchmarkReport:
    with tempfile.TemporaryDirectory(prefix="prism-explanation-benchmark-") as directory:
        root = Path(directory)
        results = [await run_case(case, root) for case in benchmark_cases()]
    baseline = sum(result.baseline_overall for result in results) / len(results)
    improved = sum(result.improved_overall for result in results) / len(results)
    return BenchmarkReport(
        analyzer=DETERMINISTIC_STAMP,
        baseline="message-only deterministic fallback",
        cases=results,
        average_baseline=round(baseline, 4),
        average_improved=round(improved, 4),
        improvement=round(improved - baseline, 4),
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when the pipeline does not improve or a critical check fails.",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    report = asyncio.run(run_benchmark())
    payload = json.dumps(report.to_dict(), indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    failed = (
        report.improvement <= 0
        or any(result.critical_failures for result in report.cases)
    )
    return 1 if args.check and failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
