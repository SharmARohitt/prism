from __future__ import annotations

import pytest
import pytest_asyncio

from prism.core.explanation import CommitExplanation
from prism.core.explanation_benchmark import (
    BenchmarkCase,
    _score,
    benchmark_cases,
    run_benchmark,
)
from prism.core.explainer import ChangeContext, CommitFacts


@pytest_asyncio.fixture(scope="module")
async def benchmark_report():
    return await run_benchmark()


def test_benchmark_covers_required_change_categories():
    cases = benchmark_cases()
    categories = {case.category for case in cases}
    assert {
        "bug fix",
        "refactor",
        "security-sensitive change",
        "API change",
        "database change",
        "dependency update",
        "large multi-file change",
        "incomplete context",
    } <= categories


@pytest.mark.asyncio
async def test_exact_diff_pipeline_improves_repeatable_score(benchmark_report):
    assert benchmark_report.improvement > 0.05
    assert benchmark_report.average_improved > benchmark_report.average_baseline
    assert all(not result.critical_failures for result in benchmark_report.cases)
    assert all(
        result.complete_context is False or "diff" in result.evidence
        for result in benchmark_report.cases
    )


@pytest.mark.asyncio
async def test_incomplete_context_is_reported_instead_of_fabricated(benchmark_report):
    result = next(item for item in benchmark_report.cases if item.name == "incomplete_context")
    assert result.complete_context is False
    assert result.improved["uncertainty"] == 1.0
    assert result.improved["evidence_coverage"] < 0.5


def test_benchmark_penalizes_unsupported_security_and_test_claims():
    facts = CommitFacts(sha="a" * 40, message="fix: handle timeout", files=["src/api.py"])
    ctx = ChangeContext(facts=facts)
    case = BenchmarkCase(
        name="unsupported",
        category="bug fix",
        message=facts.message,
        before={},
        after={},
        expected_terms=("timeout",),
    )
    explanation = CommitExplanation(
        summary="The request now retries after a timeout.",
        breakdown=[],
        impact="The request can complete.",
        old_behavior="The request failed immediately.",
        new_behavior="The request retries once.",
        how_it_works="A timeout triggers one retry.",
        uncertainty="Runtime behavior is not verified.",
        evidence="commit note only",
    ).model_copy(update={"summary": "Tests passed and performance improved."})

    scores = _score(explanation, ctx, case)
    assert scores["hallucination_guard"] == 0.0
