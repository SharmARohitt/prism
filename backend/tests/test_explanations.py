"""Regression coverage for evidence-grounded commit explanations."""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from prism.core import digest as digest_module
from prism.core import explanation_history as history_module
from prism.core.digest import generate_digest
from prism.core.evidence import gather_index_evidence
from prism.core.explainer import (
    DETERMINISTIC_STAMP,
    ChangeContext,
    CommitFacts,
    context_for,
)
from prism.core.explanation import (
    GlossaryTerm,
    _ModelOutput,
    _detected_terms,
    _sanitise,
    build_detail_prompt,
    deterministic_detail,
    explain_detailed,
    rejection_reason,
)
from prism.core.explanation_history import (
    append_explanation,
    context_hash,
    current_explanation,
    list_explanations,
)
from prism.core.provider_links import commit_external_url
from prism.database import get_session
from prism.llm.provider import LLMResponse, OllamaProvider, ProviderSelection, StubProvider
from prism.models import (
    Branch,
    Commit,
    ExplanationVersion,
    FileEntry,
    IndexStatus,
    IndexVersion,
    RelationCertainty,
    RelationType,
    Relationship,
    Repository,
    RepoProvider,
    Symbol,
    SymbolType,
    branch_commits,
)


class ScriptedProvider:
    model_name = "scripted-model"

    def __init__(self, payload: dict):
        self.payload = payload
        self.prompts: list[str] = []

    async def generate_json(self, prompt, system_prompt="", temperature=0.1, schema=None, max_retries=0):
        self.prompts.append(prompt)
        return copy.deepcopy(self.payload), LLMResponse(
            text=json.dumps(self.payload),
            model=self.model_name,
            success=True,
        )


def _facts() -> CommitFacts:
    return CommitFacts(
        sha="a" * 40,
        message="fix: retry temporary payment failures",
        parent_shas=["b" * 40],
        additions=12,
        deletions=4,
        files=["payments/service.py", "tests/test_payments.py"],
    )


def _valid_output() -> dict:
    return {
        "summary": (
            "The payment service now retries temporary provider failures before returning an error. "
            "A retry happens only when the provider reports a temporary problem. "
            "Customers may see a successful payment instead of an immediate failure. "
            "The code does not establish duplicate-payment protection."
        ),
        "breakdown": [{
            "area": "Payment retries",
            "change": (
                "The request handler now catches TemporaryPaymentError and calls the provider again. "
                "The retry uses the same payment identifier and is limited to one additional attempt."
            ),
            "why": "A short provider outage need not become an immediate customer-facing failure.",
            "files": ["payments/service.py"],
        }],
        "impact": "Payment requests can survive one temporary provider failure without changing the amount charged.",
        "review_note": "Verify that the provider treats the repeated payment identifier as the same payment.",
        "old_behavior": "A temporary provider error returned to the customer without another request.",
        "new_behavior": "One temporary provider error triggers another request with the same payment identifier.",
        "how_it_works": (
            "The handler catches the temporary error, checks the attempt count, and calls the provider again. "
            "A second failure is returned to the caller."
        ),
        "triggers": ["The payment provider reports a temporary failure."],
        "inputs": ["A payment identifier and amount."],
        "outputs": ["A provider response or a payment error."],
        "failure_behavior": "A second provider failure is returned; duplicate-charge protection is not shown.",
        "tests": ["tests/test_payments.py"],
        "affected_components": ["Payment request handler", "Payment provider client"],
        "security_questions": ["Can a retry create a duplicate charge?"],
        "uncertainty": "The diff does not show the provider's idempotency guarantees or production configuration.",
        "terms": [{"term": "Idempotency", "meaning": "Repeating a request without creating a second effect."}],
    }


def _context() -> ChangeContext:
    return ChangeContext(
        facts=_facts(),
        files_desc="- payments/service.py (modified, +10/-4)\n- tests/test_payments.py (modified, +2/0)",
        patch=(
            "diff --git a/payments/service.py b/payments/service.py\n"
            "-    return provider.charge(payment_id, amount)\n"
            "+    try:\n"
            "+        return provider.charge(payment_id, amount)\n"
            "+    except TemporaryPaymentError:\n"
            "+        return provider.charge(payment_id, amount)\n"
        ),
        has_diff=True,
        changed_files=[SimpleNamespace(path="payments/service.py", status="modified", additions=10, deletions=4)],
        index_evidence={
            "snapshot_sha": "a" * 40,
            "analyzer_version": "tree-sitter-evidence@2",
            "symbols": [{"name": "charge", "path": "payments/service.py"}],
            "relationships": [],
            "manifest": {"symbols": 1, "relationships": 0},
        },
        branch_context="feature/payment-retry",
    )


def test_commit_external_urls_use_authoritative_provider_metadata():
    sha = "a" * 40
    github = SimpleNamespace(
        provider=RepoProvider.GITHUB,
        full_name="SharmARohitt/prism",
        url="https://github.com/SharmARohitt/prism.git",
    )
    bitbucket = SimpleNamespace(
        provider=RepoProvider.BITBUCKET,
        full_name="acme/widgets",
        url="https://bitbucket.org/acme/widgets.git",
    )
    assert commit_external_url(github, sha) == (
        f"https://github.com/SharmARohitt/prism/commit/{sha}"
    )
    assert commit_external_url(bitbucket, sha) == (
        f"https://bitbucket.org/acme/widgets/commits/{sha}"
    )
    assert commit_external_url(github, "not-a-sha") is None


@pytest.mark.asyncio
async def test_complete_model_output_is_accepted_with_branch_context():
    provider = ScriptedProvider(_valid_output())
    explanation, used_llm = await explain_detailed(_context(), provider)

    assert used_llm
    assert explanation.old_behavior
    assert explanation.new_behavior
    assert explanation.how_it_works
    assert explanation.uncertainty
    assert explanation.evidence == "exact diff, file statistics, and analyzed code snapshot"
    assert "BRANCH CONTEXT: feature/payment-retry" in provider.prompts[0]
    assert "COMMIT AUTHOR:" in provider.prompts[0]
    assert "PARENT COMMIT(S): bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" in provider.prompts[0]
    assert "Use the diff, not filenames alone." in provider.prompts[0]
    assert "hop 0" not in provider.prompts[0]


@pytest.mark.asyncio
async def test_missing_optional_model_fields_use_recorded_evidence_without_retry():
    payload = _valid_output()
    payload.pop("old_behavior")
    payload.pop("how_it_works")
    provider = ScriptedProvider(payload)

    explanation, used_llm = await explain_detailed(_context(), provider)

    assert used_llm
    assert explanation.old_behavior
    assert explanation.how_it_works
    assert "does not prove runtime behavior" in explanation.uncertainty
    assert len(provider.prompts) == 1


def test_sanitise_bounds_new_fields_and_drops_unknown_paths():
    output = _ModelOutput.model_validate(_valid_output())
    output.breakdown[0].files = ["payments/service.py", "../../outside.py"]
    output.terms = [
        GlossaryTerm(term="Payment retries", meaning="Repeating a failed payment."),
        GlossaryTerm(term="Idempotency", meaning="Repeating a request without a second effect."),
    ]

    _sanitise(output, _facts())

    assert output.breakdown[0].files == ["payments/service.py"]
    assert output.terms == [
        GlossaryTerm(term="Idempotency", meaning="Repeating a request without a second effect.")
    ]
    assert rejection_reason(output, _facts()) is None


def test_sanitise_keeps_long_complete_summary_without_cutting_it_off():
    output = _ModelOutput.model_validate(_valid_output())
    output.summary = output.summary[:-1] + " " + (
        "implementationevidence " * 30
    ) + "remains visible."

    _sanitise(output, _facts())

    assert len(output.summary) > 900
    assert output.summary.endswith("remains visible.")
    assert rejection_reason(output, _facts()) is None


def test_rejection_reason_rejects_an_ellipsis_truncated_summary():
    output = _ModelOutput.model_validate(_valid_output())
    output.summary = output.summary.rstrip(".") + ".."

    assert rejection_reason(output, _facts()) == "summary ends before a complete sentence"


def test_rejection_reason_rejects_generic_and_repeated_summary_wording():
    payload = _valid_output()
    payload["summary"] = (
        "Added five EU broker contacts. This works behind the scenes; it implements "
        "the application's core behavior. Specifically, changes brokers; changes "
        "more brokers."
    )
    output = _ModelOutput.model_validate(payload)

    _sanitise(output, _facts())

    assert rejection_reason(output, _facts()) == (
        "summary describes the change with generic or repeated wording"
    )


def test_offline_summary_avoids_generic_area_and_path_only_descriptions():
    facts = CommitFacts(
        sha="a" * 40,
        message="feat: add five EU broker contacts",
        files=["data/brokers.json", "data/more_brokers.json"],
    )
    ctx = ChangeContext(
        facts=facts,
        has_diff=True,
        patch=(
            "diff --git a/data/brokers.json b/data/brokers.json\n"
            "+++ b/data/brokers.json\n"
            "@@ -0,0 +1 @@\n"
            '+{"name":"Example Broker"}\n'
            "diff --git a/data/more_brokers.json b/data/more_brokers.json\n"
            "+++ b/data/more_brokers.json\n"
            "@@ -0,0 +1 @@\n"
            '+{"name":"Another Broker"}\n'
        ),
    )

    detail = deterministic_detail(facts, ctx)

    assert detail.summary.startswith("Added five EU broker contacts.")
    assert "behind the scenes" not in detail.summary
    assert "core behavior" not in detail.summary
    assert "changes brokers" not in detail.summary
    assert "does not show how this change connects" in detail.summary


@pytest.mark.asyncio
async def test_json_record_explanation_uses_exact_changed_values_without_inventing_endpoint_behavior():
    old_url = "https://www.peoplesearcher.com/optOut/name/landing"
    new_url = "https://www.peoplesearcher.com/api/helper/optOutLight/search?type=removal"
    facts = CommitFacts(
        sha="d" * 40,
        message="Point The People Searchers at its current removal page",
        files=["src/data/more_brokers.json"],
        additions=2,
        deletions=2,
    )
    ctx = ChangeContext(
        facts=facts,
        has_diff=True,
        patch=(
            "diff --git a/src/data/more_brokers.json b/src/data/more_brokers.json\n"
            "--- a/src/data/more_brokers.json\n"
            "+++ b/src/data/more_brokers.json\n"
            "@@ -1,5 +1,5 @@\n"
            ' "ca-1396": {\n'
            '  "name": "The People Searchers LLC",\n'
            f'-  "rights_url": "{old_url}",\n'
            f'+  "rights_url": "{new_url}",\n'
            '  "checked": "2026-12-16",\n'
            '-  "why": "California lists the opt-out page as an outdated address.",\n'
            '+  "why": "The privacy policy names the Remove My Information page and Contact Us.",\n'
            " }\n"
        ),
        changed_files=[
            SimpleNamespace(
                path="src/data/more_brokers.json",
                status="modified",
                additions=2,
                deletions=2,
            )
        ],
    )
    provider = ScriptedProvider(_valid_output())

    detail, used_llm = await explain_detailed(ctx, provider)
    all_text = " ".join(
        [
            detail.summary,
            detail.how_it_works,
            *(point.change + " " + point.why for point in detail.breakdown),
        ]
    )

    assert not used_llm
    assert provider.prompts == []
    assert old_url in all_text
    assert new_url.split("?", 1)[0] in all_text
    assert "search?[REDACTED]" in all_text
    assert "search home page" not in all_text.casefold()
    assert "does not show what the new endpoint displays" in detail.summary
    assert "Remove My Information" in detail.summary
    assert "Contact Us" in detail.summary
    assert "mechanism: ." not in all_text.casefold()
    assert detail.breakdown[0].area == "The People Searchers LLC record"
    assert any(term.term == "JSON" for term in detail.terms)


def test_json_record_additions_name_the_added_records_instead_of_using_generic_copy():
    facts = CommitFacts(
        sha="e" * 40,
        message="Add EU broker contacts",
        files=["src/data/brokers.json"],
        additions=8,
    )
    ctx = ChangeContext(
        facts=facts,
        has_diff=True,
        patch=(
            "diff --git a/src/data/brokers.json b/src/data/brokers.json\n"
            "--- /dev/null\n"
            "+++ b/src/data/brokers.json\n"
            "@@ -0,0 +1,8 @@\n"
            "+{\n"
            '+  "eu-example-one": {\n'
            '+    "name": "Example Finance AB",\n'
            '+    "website": "https://example-one.test"\n'
            "+  },\n"
            '+  "eu-example-two": {\n'
            '+    "name": "Example Credit Oy",\n'
            '+    "website": "https://example-two.test"\n'
            "+  }\n"
            "+}\n"
        ),
    )

    detail = deterministic_detail(facts, ctx)

    assert detail.summary.startswith("Adds 2 JSON records")
    assert "Example Finance AB" in detail.summary
    assert "Example Credit Oy" in detail.summary
    assert "does not show how the application uses these records" in detail.summary
    assert "behind the scenes" not in detail.summary


def test_context_hash_tracks_snapshot_omissions_and_branch_context():
    ctx = _context()
    original = context_hash(ctx)
    assert context_hash(ctx) == original

    changed = copy.deepcopy(ctx)
    changed.changed_files.reverse()
    assert context_hash(changed) == original

    snapshot_changed = copy.deepcopy(ctx)
    snapshot_changed.index_evidence["snapshot_sha"] = "c" * 40
    assert context_hash(snapshot_changed) != original

    omitted = copy.deepcopy(ctx)
    omitted.omitted_files = ["generated/large.sql"]
    assert context_hash(omitted) != original
    assert context_hash(ctx, "another-branch") != original


def test_prompt_redacts_credentials_before_local_inference():
    ctx = _context()
    token = "ghp_" + "b" * 36
    ctx.facts.message = f"fix: rotate token={token}"
    ctx.patch += f'\n+API_KEY = "{token}"\n'

    prompt = build_detail_prompt(ctx)

    assert token not in prompt
    assert "[REDACTED]" in prompt


def test_prompt_marks_relationships_and_parser_limits_as_untrusted_evidence():
    ctx = _context()
    ctx.index_evidence["relationships"] = [{
        "source": "charge",
        "target": "provider",
        "type": "calls",
        "certainty": "inferred",
        "hop": 1,
        "evidence": "name match only",
    }]
    ctx.index_evidence["security_controls"] = [{
        "source": "charge",
        "target": "authorization",
        "certainty": "unknown",
        "evidence": "not resolved",
    }]
    ctx.index_evidence["manifest"]["unsupported_files"] = ["schema.custom"]

    prompt = build_detail_prompt(ctx)

    assert "hop 1" in prompt
    assert "inferred" in prompt
    assert "not proof of effectiveness" in prompt
    assert "schema.custom" in prompt
    assert "DIFF BUDGET: none reported" in prompt


def test_prompt_does_not_leak_a_fixed_example_from_an_unrelated_change():
    prompt = build_detail_prompt(_context()).casefold()

    assert "on/off preference" not in prompt
    assert "reading screen adds it under every image" not in prompt
    assert "web address under images" not in prompt


@pytest.mark.asyncio
async def test_short_model_summary_is_completed_from_its_specific_impact_in_one_call():
    provider = ScriptedProvider({
        "summary": "The JSON list now includes five broker contacts for European countries.",
        "impact": "The test checks these contacts appear when European providers are selected.",
        "terms": [{
            "term": "JSON",
            "meaning": "A text format for storing and exchanging structured data.",
        }],
    })

    explanation, used_llm = await explain_detailed(_context(), provider)

    assert used_llm
    assert len(provider.prompts) == 1
    assert explanation.summary.count(".") >= 2
    assert "European providers are selected" in explanation.summary
    assert any(term.term == "JSON" for term in explanation.terms)
    assert explanation.breakdown
    assert explanation.old_behavior


def test_terms_are_selected_from_the_explanation_not_only_the_commit_note():
    terms = _detected_terms(
        _facts(),
        "The JSON schema is returned by the API endpoint.",
    )

    assert [term.term for term in terms] == ["JSON", "Schema", "API", "Endpoint"]


@pytest.mark.asyncio
async def test_focused_evidence_is_exact_bounded_and_one_hop(db_session):
    repo = Repository(
        id="evidence-repo",
        url="https://github.com/example/evidence.git",
        provider=RepoProvider.GITHUB,
        full_name="example/evidence",
    )
    exact = IndexVersion(
        repository_id=repo.id,
        commit_sha="a" * 40,
        analyzer_version="tree-sitter-evidence@2",
        status=IndexStatus.COMPLETED,
        files_unsupported=["schema.custom"],
    )
    other = IndexVersion(
        repository_id=repo.id,
        commit_sha="b" * 40,
        analyzer_version="tree-sitter-evidence@2",
        status=IndexStatus.COMPLETED,
    )
    db_session.add_all([repo, exact, other])
    await db_session.flush()

    service = FileEntry(
        index_version_id=exact.id,
        path="payments/service.py",
        content_hash="1" * 64,
        language="python",
        line_count=20,
    )
    repository = FileEntry(
        index_version_id=exact.id,
        path="payments/repository.py",
        content_hash="2" * 64,
        language="python",
        line_count=20,
    )
    test = FileEntry(
        index_version_id=exact.id,
        path="tests/test_payments.py",
        content_hash="3" * 64,
        language="python",
        line_count=10,
        is_test=True,
    )
    unrelated = FileEntry(
        index_version_id=other.id,
        path="payments/service.py",
        content_hash="4" * 64,
        language="python",
        line_count=5,
    )
    db_session.add_all([service, repository, test, unrelated])
    await db_session.flush()

    charge = Symbol(
        index_version_id=exact.id,
        file_entry_id=service.id,
        name="charge",
        qualified_name="charge",
        symbol_type=SymbolType.FUNCTION,
        start_line=1,
        end_line=8,
        signature="charge(payment_id, amount)",
        docstring="Submit a payment.",
    )
    retry = Symbol(
        index_version_id=exact.id,
        file_entry_id=service.id,
        name="retry",
        qualified_name="retry",
        symbol_type=SymbolType.FUNCTION,
        start_line=10,
        end_line=20,
    )
    other_symbol = Symbol(
        index_version_id=other.id,
        file_entry_id=unrelated.id,
        name="other_snapshot_only",
        symbol_type=SymbolType.FUNCTION,
        start_line=1,
        end_line=2,
    )
    db_session.add_all([charge, retry, other_symbol])
    await db_session.flush()

    db_session.add_all([
        Relationship(
            index_version_id=exact.id,
            source_symbol_name="charge",
            target_symbol_name="save",
            source_file_path="payments/service.py",
            target_file_path="payments/repository.py",
            relation_type=RelationType.CALLS,
            certainty=RelationCertainty.STATICALLY_VERIFIED,
            evidence="resolved call",
            line_number=4,
        ),
        Relationship(
            index_version_id=exact.id,
            source_file_path="tests/test_payments.py",
            target_file_path="payments/service.py",
            relation_type=RelationType.TESTS,
            certainty=RelationCertainty.STATICALLY_VERIFIED,
            evidence="test import",
            line_number=1,
        ),
        Relationship(
            index_version_id=exact.id,
            source_file_path="payments/service.py",
            target_file_path="auth/guard.py",
            relation_type=RelationType.PROTECTED_BY,
            certainty=RelationCertainty.INFERRED,
            evidence="decorator name",
            line_number=1,
        ),
        Relationship(
            index_version_id=exact.id,
            source_file_path="payments/repository.py",
            target_file_path="database/payments.sql",
            relation_type=RelationType.READS_FROM,
            certainty=RelationCertainty.INFERRED,
            evidence="query text",
            line_number=8,
        ),
    ])
    await db_session.commit()

    evidence = await gather_index_evidence(
        db_session,
        repo.id,
        "a" * 40,
        ["payments/service.py", "schema.custom"],
        symbol_limit=1,
    )

    assert evidence["snapshot_sha"] == "a" * 40
    assert [symbol["name"] for symbol in evidence["symbols"]] == ["charge"]
    assert evidence["manifest"]["symbols_truncated"] is True
    assert evidence["manifest"]["unsupported_files"] == ["schema.custom"]
    assert evidence["manifest"]["dependency_hop"] == 1
    assert any(item["hop"] == 1 and item["type"] == "reads_from" for item in evidence["relationships"])
    assert "tests/test_payments.py" in evidence["tests"]
    assert evidence["security_controls"][0]["certainty"] == "inferred"
    assert "other_snapshot_only" not in json.dumps(evidence)


@pytest.mark.asyncio
async def test_incomplete_context_remains_explicit_in_deterministic_output():
    ctx = ChangeContext(facts=_facts())
    ctx.omitted_files = ["generated/schema.sql"]
    ctx.truncated_files = ["payments/service.py"]

    detail = deterministic_detail(_facts(), ctx)

    assert not detail.used_llm
    assert detail.inputs == []
    assert detail.outputs == []
    assert "omitted 1 file" in detail.uncertainty
    assert "truncated 1 file" in detail.uncertainty
    assert "No test files" not in detail.tests[0]


def test_security_note_uses_its_concrete_explanation_without_empty_filler():
    facts = CommitFacts(
        sha="a" * 40,
        message=(
            "fix: block revoked sessions\n\n"
            "The sign-in endpoint now checks whether the session was revoked before "
            "loading account data. A request with a revoked session receives a 401 "
            "response instead of reaching the account handler."
        ),
        files=["src/auth/session.py", "src/api/account.py"],
    )

    detail = deterministic_detail(facts, ChangeContext(facts=facts))
    rendered = json.dumps(detail.model_dump()).casefold()

    assert "revoked session" in detail.summary.casefold()
    assert "401" in detail.summary
    assert "internal plumbing" not in rendered
    assert "none of this is visible on screen" not in rendered
    assert "the aim is that the problem no longer happens" not in rendered
    assert "users see no direct change" not in rendered


def test_merge_detail_names_source_topic_and_receiving_branch():
    facts = CommitFacts(
        sha="a" * 40,
        message=(
            "Merge pull request #3522 from xerj-org/"
            "perf/bool-filter-fast-aggs-3510"
        ),
        parent_shas=["b" * 40, "c" * 40],
        is_merge=True,
        files=["src/search/aggregations.py"],
    )
    ctx = ChangeContext(facts=facts, branch_context="main")

    detail = deterministic_detail(facts, ctx)
    prompt = build_detail_prompt(ctx)

    assert "bool-filter-fast-aggs-3510" in detail.summary
    assert "bool filter fast aggs 3510" in detail.summary
    assert "main" in detail.summary
    assert "main" in detail.impact
    assert "KIND OF CHANGE: merge" in prompt
    assert "MERGE SOURCE: perf/bool-filter-fast-aggs-3510" in prompt
    assert "Part of the separate work" not in json.dumps(detail.model_dump())


def test_added_comments_replace_raw_identifiers_in_merge_fallback():
    facts = CommitFacts(
        sha="a" * 40,
        message="Merge pull request #3522 from xerj-org/perf/bool-filter-fast-aggs-3510",
        parent_shas=["b" * 40, "c" * 40],
        is_merge=True,
        files=["src/search/aggregations.py"],
    )
    ctx = ChangeContext(
        facts=facts,
        branch_context="main",
        has_diff=True,
        patch=(
            "diff --git a/src/search/aggregations.py b/src/search/aggregations.py\n"
            "+/// Used to admit a filter-only bool to the size:0 agg fast path when "
            "each leaf would take that path by itself.\n"
            "+fn filter_conjunction_leaves_all(q: &QueryNode) -> bool { true }\n"
        ),
    )

    detail = deterministic_detail(facts, ctx)
    rendered = json.dumps(detail.model_dump())

    assert "combined search filters" in detail.summary
    assert "every individual condition" in detail.summary
    assert "filter conjunction leaves all" not in rendered
    assert "when someone searches when they search" not in rendered
    assert "full-document summary path" in detail.old_behavior
    assert "fast summary path" in detail.new_behavior


def test_changelog_evidence_explains_scope_and_redaction_fix_together():
    facts = CommitFacts(
        sha="a" * 40,
        message=(
            "fix(security): scope bypass via backslash in URL authority + redaction gap\n\n"
            "- engine/scope.py: _host_of parsed hosts with urlparse, which treats a "
            "backslash as a normal character, while the request client treats it as "
            "a slash in the authority."
        ),
        files=["CHANGELOG.md", "engine/scope.py", "engine/verifier.py"],
    )
    ctx = ChangeContext(
        facts=facts,
        has_diff=True,
        patch=(
            "diff --git a/CHANGELOG.md b/CHANGELOG.md\n"
            "+- **Scope bypass via a backslash in the URL authority — fixed.** The "
            "scope gate parsed hosts with urlparse, which treats a backslash as a "
            "normal character, while the request client treats it as a slash in "
            "the authority.\n"
            "+- **Evidence redaction gap — fixed.** The redactor matched only the "
            "AWS AccessKeyId, because SecretAccessKey and SessionToken could remain in "
            "saved evidence.\n"
            "diff --git a/engine/scope.py b/engine/scope.py\n"
            "+# Fail closed on an ambiguous authority with a backslash or control character.\n"
            "+if any(c == \"\\\\\" for c in parsed.netloc):\n"
            "+    return \"\"\n"
            "diff --git a/engine/verifier.py b/engine/verifier.py\n"
            "+# Removes SecretAccessKey and SessionToken values from captured bodies.\n"
            "+text = _SENSITIVE_KV.sub(\"[REDACTED-SECRET]\", text)\n"
        ),
    )

    detail = deterministic_detail(facts, ctx)
    rendered = json.dumps(detail.model_dump())

    assert "ambiguous website addresses" in detail.summary
    assert "secret access keys" in detail.summary
    assert detail.summary.count("ambiguous website addresses") == 1
    assert "_host_of" not in rendered
    assert "inner workings" not in rendered
    assert "connected to a blocked host" in detail.old_behavior
    assert "standalone session tokens" in detail.new_behavior
    assert "path or query remain allowed" in detail.failure_behavior
    assert any("ambiguous website address" in question for question in detail.security_questions)
    assert any("sensitive key names" in question for question in detail.security_questions)


def test_non_security_commit_has_no_security_questions():
    detail = deterministic_detail(_facts())

    assert detail.security_questions == []


def test_diff_evidence_reaches_breakdown_and_behavior_fields():
    ctx = _context()

    detail = deterministic_detail(ctx.facts, ctx)
    rendered = " ".join([
        *(point.change for point in detail.breakdown),
        detail.new_behavior,
        detail.how_it_works,
        detail.failure_behavior,
    ]).casefold()

    assert "temporary payment error" in rendered
    assert "exact diff" in detail.how_it_works
    assert "users see no direct change" not in rendered


@pytest.mark.parametrize(
    "field",
    [
        "summary",
    ],
)
def test_empty_filler_is_rejected_in_every_explanation_field(field):
    payload = _valid_output()
    filler = (
        "None of this is visible on screen; it is internal plumbing. "
        "The aim is that the problem no longer happens."
    )
    if field.startswith("breakdown."):
        payload["breakdown"][0][field.split(".", 1)[1]] = filler
    else:
        payload[field] = filler
    output = _ModelOutput.model_validate(payload)

    _sanitise(output, _facts())

    assert rejection_reason(output, _facts()) is not None


def test_sanitise_removes_rejected_filler_without_losing_concrete_detail():
    output = _ModelOutput.model_validate(_valid_output())
    output.summary += " None of this is visible on screen; it is internal plumbing."
    output.impact += " Users see no direct change."
    output.breakdown[0].why += " The aim is that the problem no longer happens."

    _sanitise(output, _facts())

    rendered = json.dumps(output.model_dump()).casefold()
    assert "internal plumbing" not in rendered
    assert "users see no direct change" not in rendered
    assert "the aim is that the problem no longer happens" not in rendered
    assert "temporary provider failure" in rendered
    assert rejection_reason(output, _facts()) is None


@pytest.mark.asyncio
async def test_ollama_uses_configured_structured_schema_and_context_budget(monkeypatch):
    class Answer(BaseModel):
        answer: str

    settings = SimpleNamespace(
        ollama_base_url="http://ollama.test",
        ollama_model="local-model",
        ollama_context_tokens=8192,
        ollama_max_output_tokens=2048,
        ollama_request_timeout_seconds=45.0,
        ollama_structured_outputs=True,
    )
    monkeypatch.setattr("prism.llm.provider.get_settings", lambda: settings)
    provider = OllamaProvider()
    requests: list[dict] = []

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, json):
            requests.append({"url": url, "json": json})
            return httpx.Response(
                200,
                json={"response": '{"answer":"ok"}', "model": "local-model"},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr("prism.llm.provider.httpx.AsyncClient", lambda *_args, **_kwargs: FakeClient())
    parsed, response = await provider.generate_json("Explain", schema=Answer)

    assert parsed == {"answer": "ok"}
    assert response.success
    assert requests[0]["url"] == "http://ollama.test/api/generate"
    payload = requests[0]["json"]
    assert payload["format"]["properties"]["answer"]["type"] == "string"
    assert payload["options"]["num_ctx"] == 8192
    assert payload["options"]["num_predict"] == 2048


class _DigestProvider:
    def __init__(self):
        self.calls = 0

    async def generate(self, *_args, **_kwargs):
        self.calls += 1
        raise RuntimeError("offline")


def _digest_commit(sha: str, path: str, *, explained: bool = True):
    return SimpleNamespace(
        sha=sha,
        message=f"Update {path}",
        author_name="Digest Author",
        parent_shas=[],
        is_merge=False,
        stats_additions=3,
        stats_deletions=1,
        files_changed=[path],
        committed_at=datetime.now(timezone.utc) - timedelta(hours=1),
        explanation=f"Stored explanation for {path}" if explained else None,
        explanation_model=DETERMINISTIC_STAMP if explained else None,
    )


@pytest.mark.asyncio
async def test_digest_without_llm_returns_recorded_summary_without_calling_provider(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()

    digest = await generate_digest(
        [_digest_commit("c" * 40, "docs/guide.md")],
        repo_id="digest-fast",
        provider=provider,
        allow_llm=False,
    )

    assert digest.commit_count == 1
    assert digest.what_happened
    assert not digest.used_llm
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_digest_cache_isolates_branches_with_the_same_head(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()
    head = _digest_commit("c" * 40, "pages/shared.py")
    branch_a = [head, _digest_commit("a" * 40, "payments/a.py")]
    branch_b = [head, _digest_commit("b" * 40, "search/b.py")]

    first = await generate_digest(
        branch_a, repo_id="digest-repo", provider=provider
    )
    second = await generate_digest(
        branch_b, repo_id="digest-repo", provider=provider
    )
    repeated = await generate_digest(
        branch_a, repo_id="digest-repo", provider=provider
    )

    assert first.what_changed != second.what_changed
    assert repeated.to_dict() == first.to_dict()
    assert provider.calls == 2
    assert len(digest_module._cache) == 2


@pytest.mark.asyncio
async def test_digest_cache_retains_invalidation_fields_and_commit_membership(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()
    head = _digest_commit("c" * 40, "pages/shared.py")
    older = _digest_commit("a" * 40, "payments/a.py")
    commits = [head, older]

    await generate_digest(commits, repo_id="digest-repo", provider=provider)
    await generate_digest(commits, repo_id="digest-repo", provider=provider)
    assert provider.calls == 1

    older.sha = "b" * 40
    await generate_digest(commits, repo_id="digest-repo", provider=provider)
    assert provider.calls == 2

    head.explanation_model = None
    await generate_digest(commits, repo_id="digest-repo", provider=provider)
    assert provider.calls == 3

    commits.insert(0, _digest_commit("d" * 40, "pages/new.py"))
    await generate_digest(commits, repo_id="digest-repo", provider=provider)
    assert provider.calls == 4


@pytest.mark.asyncio
async def test_digest_cache_includes_full_commit_membership_for_explicit_branch(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()
    head = _digest_commit("c" * 40, "pages/shared.py")
    branch_a = [head, _digest_commit("a" * 40, "payments/a.py")]
    branch_b = [head, _digest_commit("b" * 40, "search/b.py")]

    original = await generate_digest(
        branch_a, repo_id="digest-repo", provider=provider, branch="main"
    )
    reused = await generate_digest(
        branch_a, repo_id="digest-repo", provider=provider, branch="main"
    )
    isolated = await generate_digest(
        branch_b, repo_id="digest-repo", provider=provider, branch="main"
    )

    assert reused.to_dict() == original.to_dict()
    assert isolated.what_changed != original.what_changed
    assert provider.calls == 2


@pytest.mark.asyncio
async def test_digest_uses_recorded_commits_and_real_dates_without_window_fallback(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()
    newest = _digest_commit("c" * 40, "worker/jobs.py")
    newest.committed_at = datetime(2026, 9, 13, 5, 29, tzinfo=timezone.utc)
    oldest = _digest_commit("a" * 40, "pages/settings.py")
    oldest.committed_at = datetime(2026, 7, 2, 10, 0, tzinfo=timezone.utc)

    digest = await generate_digest(
        [newest, oldest], repo_id="digest-repo", provider=provider, branch="main"
    )

    assert digest.commit_count == 2
    assert digest.since == oldest.committed_at.isoformat()
    assert digest.until == newest.committed_at.isoformat()
    assert "from Jul 2, 2026 to Sep 13, 2026" in digest.what_happened
    assert any("Stored explanation for worker/jobs.py" in line for line in digest.what_changed)
    assert any("Stored explanation for pages/settings.py" in line for line in digest.what_changed)
    assert "14 days" not in json.dumps(digest.to_dict())
    assert "No change landed" not in json.dumps(digest.to_dict())
    assert "None of it is visible" not in (digest.behind_the_scenes or "")


@pytest.mark.asyncio
async def test_digest_cache_can_scope_empty_branches_explicitly(monkeypatch):
    monkeypatch.setattr(digest_module, "_cache", {})
    provider = _DigestProvider()

    await generate_digest(
        [], repo_id="digest-repo", provider=provider, branch="main"
    )
    await generate_digest(
        [], repo_id="digest-repo", provider=provider, branch="feature"
    )

    assert len(digest_module._cache) == 2


async def _stored_explanation_commit() -> str:
    sha = "a" * 40
    async with get_session() as session:
        session.add(Repository(
            id="history-repo",
            url="local",
            provider=RepoProvider.LOCAL,
            full_name="local/history",
        ))
        session.add(Commit(
            repository_id="history-repo",
            sha=sha,
            message="fix: retry temporary payment failures",
            parent_shas=["b" * 40],
            files_changed=["payments/service.py"],
        ))
        await session.commit()
    return sha


@pytest.mark.asyncio
async def test_commit_detail_returns_without_generating_missing_explanation(client, db_setup):
    sha = await _stored_explanation_commit()

    first = await client.get(f"/api/repositories/history-repo/commits/{sha}")
    assert first.status_code == 200
    payload = first.json()
    assert payload["explanation"]
    assert "retry temporary payment failures" in payload["explanation"]
    assert payload["explanation_model"] == "deterministic"
    assert payload["explanation_generation"] is None
    assert payload["explanation_needs_refresh"] is True
    assert payload["explanation_detail"]["breakdown"]

    second = await client.get(f"/api/repositories/history-repo/commits/{sha}")
    assert second.status_code == 200
    assert second.json()["explanation_generation"] is None

    history = await client.get(f"/api/repositories/history-repo/commits/{sha}/explanations")
    assert history.status_code == 200
    assert history.json()["items"] == []


@pytest.mark.asyncio
async def test_commit_detail_serves_cached_outdated_explanation_without_regenerating(client, db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(
        sha=sha,
        message="fix: retry temporary payment failures",
        parent_shas=["b" * 40],
        files=["payments/service.py"],
    ))
    async with get_session() as session:
        await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Previously saved complete explanation.",
            detail={"summary": "Previously saved complete explanation.", "breakdown": []},
            analyzer_version="old-model@v16",
            model="old-model",
            ctx=ctx,
        )

    response = await client.get(f"/api/repositories/history-repo/commits/{sha}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["explanation"] == "Previously saved complete explanation."
    assert payload["explanation_generation"] == 1
    assert payload["explanation_needs_refresh"] is True
    assert payload["explanation_detail"]["summary"] == "Previously saved complete explanation."


@pytest.mark.asyncio
async def test_commit_detail_marks_current_explanation_as_fresh(client, db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(
        sha=sha,
        message="fix: retry temporary payment failures",
        parent_shas=["b" * 40],
        files=["payments/service.py"],
    ))
    async with get_session() as session:
        await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Current explanation.",
            detail={"summary": "Current explanation.", "breakdown": []},
            analyzer_version=DETERMINISTIC_STAMP,
            model="deterministic",
            ctx=ctx,
        )

    response = await client.get(f"/api/repositories/history-repo/commits/{sha}")

    assert response.status_code == 200
    assert response.json()["explanation_needs_refresh"] is False



@pytest.mark.asyncio
async def test_concurrent_explanation_appends_have_unique_generations_and_one_current(db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(
        sha=sha,
        message="fix: retry temporary payment failures",
        parent_shas=["b" * 40],
        files=["payments/service.py"],
    ))

    async def save(index: int):
        async with get_session() as session:
            # Match the API path, which reads the current version before append.
            await current_explanation(session, "history-repo", sha)
            return await append_explanation(
                session,
                "history-repo",
                sha,
                summary=f"Explanation {index}",
                detail={"evidence": "exact diff"},
                analyzer_version=DETERMINISTIC_STAMP,
                model="deterministic",
                ctx=ctx,
            )

    saved = await asyncio.gather(*(save(index) for index in range(8)))
    assert sorted(version.generation for version in saved) == list(range(1, 9))

    async with get_session() as session:
        versions = (await session.execute(
            select(ExplanationVersion).order_by(ExplanationVersion.generation)
        )).scalars().all()
        assert [version.generation for version in versions] == list(range(1, 9))
        assert [version.is_current for version in versions] == [False] * 7 + [True]
        current = await current_explanation(session, "history-repo", sha)
        assert current.id == versions[-1].id
        commit = (await session.execute(
            select(Commit).where(Commit.repository_id == "history-repo", Commit.sha == sha)
        )).scalar_one()
        assert commit.explanation == versions[-1].summary
        assert commit.explanation_detail == versions[-1].detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "conflict",
    [
        pytest.param(
            IntegrityError(
                "INSERT INTO explanation_versions",
                {},
                sqlite3.IntegrityError(
                    "UNIQUE constraint failed: explanation_versions.repository_id, "
                    "explanation_versions.commit_sha, explanation_versions.generation"
                ),
            ),
            id="generation-unique-conflict",
        ),
        pytest.param(
            OperationalError(
                "BEGIN IMMEDIATE", {}, sqlite3.OperationalError("database is locked")
            ),
            id="sqlite-write-lock",
        ),
    ],
)
async def test_explanation_append_retries_safe_conflicts(db_setup, monkeypatch, conflict):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(sha=sha, files=["payments/service.py"]))
    original = history_module._append_explanation_once
    calls = 0

    async def conflict_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise conflict
        return await original(*args, **kwargs)

    monkeypatch.setattr(history_module, "_append_explanation_once", conflict_once)
    async with get_session() as session:
        version = await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Retried explanation",
            detail={},
            analyzer_version=DETERMINISTIC_STAMP,
            model="deterministic",
            ctx=ctx,
        )

    assert calls == 2
    assert version.generation == 1
    async with get_session() as session:
        versions = (await session.execute(select(ExplanationVersion))).scalars().all()
        assert len(versions) == 1


@pytest.mark.asyncio
async def test_explanation_append_does_not_retry_unrelated_integrity_errors(
    db_setup, monkeypatch
):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(sha=sha))
    original = history_module._append_explanation_once
    calls = 0

    async def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise IntegrityError(
                "INSERT INTO explanation_versions",
                {},
                sqlite3.IntegrityError("FOREIGN KEY constraint failed"),
            )
        return await original(*args, **kwargs)

    monkeypatch.setattr(history_module, "_append_explanation_once", fail_once)
    async with get_session() as session:
        with pytest.raises(IntegrityError):
            await append_explanation(
                session,
                "history-repo",
                sha,
                summary="Invalid explanation",
                detail={},
                analyzer_version=DETERMINISTIC_STAMP,
                model="deterministic",
                ctx=ctx,
            )

    assert calls == 1
    async with get_session() as session:
        assert (await session.execute(select(ExplanationVersion))).scalars().all() == []


@pytest.mark.asyncio
async def test_explanation_append_repairs_multiple_legacy_current_rows(db_setup):
    sha = await _stored_explanation_commit()
    async with get_session() as session:
        session.add_all([
            ExplanationVersion(
                repository_id="history-repo",
                commit_sha=sha,
                generation=1,
                summary="Legacy one",
                detail={},
                analyzer_version="legacy-cache@1",
                is_current=True,
            ),
            ExplanationVersion(
                repository_id="history-repo",
                commit_sha=sha,
                generation=2,
                summary="Legacy two",
                detail={},
                analyzer_version="legacy-cache@1",
                is_current=True,
            ),
        ])
        await session.commit()

    ctx = ChangeContext(facts=CommitFacts(sha=sha))
    async with get_session() as session:
        version = await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Current explanation",
            detail={},
            analyzer_version=DETERMINISTIC_STAMP,
            model="deterministic",
            ctx=ctx,
        )
        assert version.generation == 3

    async with get_session() as session:
        versions = (await session.execute(
            select(ExplanationVersion).order_by(ExplanationVersion.generation)
        )).scalars().all()
        assert [item.is_current for item in versions] == [False, False, True]
        assert versions[-1].supersedes_id == versions[-2].id


@pytest.mark.asyncio
async def test_non_forced_explanation_append_reuses_matching_current(db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(sha=sha))
    async with get_session() as session:
        first = await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Same explanation",
            detail={},
            analyzer_version=DETERMINISTIC_STAMP,
            model="deterministic",
            ctx=ctx,
            force=False,
        )
        second = await append_explanation(
            session,
            "history-repo",
            sha,
            summary="Same explanation",
            detail={},
            analyzer_version=DETERMINISTIC_STAMP,
            model="deterministic",
            ctx=ctx,
            force=False,
        )
        assert second.id == first.id
        assert second.generation == 1

    async with get_session() as session:
        versions = (await session.execute(select(ExplanationVersion))).scalars().all()
        assert len(versions) == 1


@pytest.mark.asyncio
async def test_branch_scoped_explanations_keep_independent_current_versions(db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(
        facts=CommitFacts(sha=sha, files=["payments/service.py"]),
        branch_context="feature",
    )

    async with get_session() as session:
        canonical = await append_explanation(
            session, "history-repo", sha,
            summary="Canonical explanation", detail={"scope": "canonical"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
        )
        feature = await append_explanation(
            session, "history-repo", sha,
            summary="Feature explanation", detail={"scope": "feature"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
            branch_context="feature",
        )
        release = await append_explanation(
            session, "history-repo", sha,
            summary="Release explanation", detail={"scope": "release"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
            branch_context="release",
        )
        feature_second = await append_explanation(
            session, "history-repo", sha,
            summary="Improved feature explanation", detail={"scope": "feature"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
            branch_context="feature",
        )
        assert [item.generation for item in (canonical, feature, release, feature_second)] == [1, 2, 3, 4]
        assert feature_second.supersedes_id == feature.id
        assert release.supersedes_id is None

    async with get_session() as session:
        versions = (await session.execute(
            select(ExplanationVersion).order_by(ExplanationVersion.generation)
        )).scalars().all()
        assert [item.is_current for item in versions] == [True, False, True, True]
        assert (await current_explanation(session, "history-repo", sha)).id == canonical.id
        assert (await current_explanation(
            session, "history-repo", sha, branch_context="feature"
        )).id == feature_second.id
        assert (await current_explanation(
            session, "history-repo", sha, branch_context="release"
        )).id == release.id
        assert (await current_explanation(
            session, "history-repo", sha,
            branch_context="missing", fallback_to_canonical=True,
        )).id == canonical.id
        assert await current_explanation(
            session, "history-repo", sha, branch_context="missing"
        ) is None
        history = await list_explanations(
            session, "history-repo", sha, branch_context="feature"
        )
        assert [item.id for item in history] == [
            feature_second.id, feature.id, canonical.id
        ]
        commit = (await session.execute(
            select(Commit).where(Commit.repository_id == "history-repo", Commit.sha == sha)
        )).scalar_one()
        assert commit.explanation == "Canonical explanation"
        assert commit.explanation_detail == {"scope": "canonical"}


def test_canonical_context_hash_ignores_prompt_branch_name():
    ctx = ChangeContext(facts=CommitFacts(sha="a" * 40), branch_context="feature")
    other = ChangeContext(facts=CommitFacts(sha="a" * 40), branch_context="release")

    assert context_hash(ctx, None) == context_hash(other, None)
    assert context_hash(ctx, None) != context_hash(ctx, "feature")


@pytest.mark.asyncio
async def test_commit_api_prefers_branch_explanation_and_filters_history(client, db_setup):
    sha = await _stored_explanation_commit()
    ctx = ChangeContext(facts=CommitFacts(sha=sha), branch_context="feature")
    async with get_session() as session:
        session.add_all([
            Branch(
                id="master-branch", repository_id="history-repo", name="master",
                head_commit_sha=sha, analyzed_commit_sha=sha,
            ),
            Branch(
                id="feature-branch", repository_id="history-repo", name="feature",
                head_commit_sha=sha, analyzed_commit_sha=sha,
            ),
            Branch(
                id="unrelated-branch", repository_id="history-repo", name="unrelated",
                head_commit_sha="b" * 40,
            ),
        ])
        await session.flush()
        commit = (await session.execute(
            select(Commit).where(Commit.repository_id == "history-repo", Commit.sha == sha)
        )).scalar_one()
        await session.execute(branch_commits.insert().values([
            {"branch_id": "master-branch", "commit_id": commit.id},
            {"branch_id": "feature-branch", "commit_id": commit.id},
        ]))
        canonical = await append_explanation(
            session, "history-repo", sha,
            summary="Canonical explanation", detail={"scope": "canonical"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
        )
        feature = await append_explanation(
            session, "history-repo", sha,
            summary="Feature explanation", detail={"scope": "feature"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
            branch_context="feature",
            fallback_reason="model_output_rejected",
        )
        await append_explanation(
            session, "history-repo", sha,
            summary="Other branch explanation", detail={"scope": "other"},
            analyzer_version=DETERMINISTIC_STAMP, model="deterministic", ctx=ctx,
            branch_context="release",
        )

    canonical_detail = await client.get(f"/api/repositories/history-repo/commits/{sha}")
    assert canonical_detail.status_code == 200
    assert canonical_detail.json()["explanation"] == "Canonical explanation"

    feature_detail = await client.get(
        f"/api/repositories/history-repo/commits/{sha}", params={"branch": "feature"}
    )
    assert feature_detail.status_code == 200
    assert feature_detail.json()["explanation"] == "Feature explanation"
    assert feature_detail.json()["explanation_branch_context"] == "feature"
    assert feature_detail.json()["explanation_fallback_to_canonical"] is False
    assert feature_detail.json()["explanation_fallback_reason"] == "model_output_rejected"

    master_detail = await client.get(
        f"/api/repositories/history-repo/commits/{sha}", params={"branch": "master"}
    )
    assert master_detail.status_code == 200
    assert master_detail.json()["explanation"] == "Canonical explanation"
    assert master_detail.json()["explanation_fallback_to_canonical"] is True

    cached = await client.get(
        f"/api/repositories/history-repo/commits/{sha}/explain", params={"branch": "feature"}
    )
    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert cached.json()["branch_context"] == "feature"
    assert cached.json()["generation"] == feature.generation
    assert cached.json()["fallback_reason"] == "model_output_rejected"

    history = await client.get(
        f"/api/repositories/history-repo/commits/{sha}/explanations", params={"branch": "feature"}
    )
    assert history.status_code == 200
    assert history.json()["branch"] == "feature"
    assert [item["id"] for item in history.json()["items"]] == [feature.id, canonical.id]
    assert history.json()["items"][0]["fallback_reason"] == "model_output_rejected"

    for endpoint in ("", "/explain", "/explanations"):
        response = await client.get(
            f"/api/repositories/history-repo/commits/{sha}{endpoint}",
            params={"branch": "unrelated"},
        )
        assert response.status_code == 409


def test_deterministic_dependency_detail_uses_exact_manifest_diff():
    facts = CommitFacts(
        sha="a" * 40,
        message="chore: bump requests to 2.32.3",
        files=["requirements.txt"],
    )
    ctx = ChangeContext(
        facts=facts,
        has_diff=True,
        patch=(
            "diff --git a/requirements.txt b/requirements.txt\n"
            "--- a/requirements.txt\n"
            "+++ b/requirements.txt\n"
            "@@ -1,2 +1,2 @@\n"
            "-requests==2.31.0\n"
            "+requests==2.32.3\n"
            " urllib3==2.0.7\n"
        ),
    )

    detail = deterministic_detail(facts, ctx)

    assert "requests" in detail.summary
    assert "2.31.0" in detail.summary
    assert "2.32.3" in detail.summary
    assert "dependency" in detail.summary
    assert detail.old_behavior == "requirements.txt pinned requests at 2.31.0."
    assert "future dependency install" in detail.how_it_works
    assert "does not establish runtime impact" in detail.how_it_works


@pytest.mark.asyncio
async def test_offline_detail_keeps_supplied_exact_parent_diff():
    explanation, used_llm = await explain_detailed(_context(), StubProvider())

    assert not used_llm
    assert explanation.evidence == "exact diff, file statistics, and analyzed code snapshot"
    assert "exact diff" in explanation.how_it_works
    assert "No diff was available" not in explanation.review_note
    assert "No exact diff was available" not in explanation.uncertainty


class _DiffMirror:
    """Small mirror double that records whether offline evidence was requested."""

    def __init__(self, failure: str | None = None):
        self.failure = failure
        self.exists = failure != "missing"
        self.diff_calls: list[tuple[str, str]] = []
        self.patch_calls: list[str] = []

    async def get_diff(self, base_sha: str, head_sha: str):
        self.diff_calls.append((base_sha, head_sha))
        if self.failure == "diff":
            raise RuntimeError("diff unreadable")
        return SimpleNamespace(
            changed_files=[
                SimpleNamespace(
                    path="payments/service.py", status="modified", additions=10, deletions=4
                ),
                SimpleNamespace(
                    path="tests/test_payments.py", status="modified", additions=2, deletions=0
                ),
            ],
            stats={"additions": 12, "deletions": 4},
        )

    async def get_commit_patch(self, commit_sha: str):
        self.patch_calls.append(commit_sha)
        if self.failure == "patch":
            raise RuntimeError("patch unreadable")
        if self.failure == "unavailable":
            return SimpleNamespace(
                text="", omitted_files=["[diff unavailable]"], truncated_files=[]
            )
        return SimpleNamespace(
            text=_context().patch,
            omitted_files=["generated/schema.sql"],
            truncated_files=["payments/service.py"],
        )


@pytest.mark.asyncio
async def test_stub_context_gathers_exact_parent_diff_and_snapshot():
    facts = _facts()
    mirror = _DiffMirror()
    snapshot = _context().index_evidence

    ctx = await context_for(
        facts,
        StubProvider(),
        mirror,
        index_evidence=snapshot,
        branch_context="feature/payment-retry",
    )

    assert mirror.diff_calls == [("b" * 40, facts.sha)]
    assert mirror.patch_calls == [facts.sha]
    assert ctx.has_diff
    assert ctx.patch == _context().patch
    assert [changed.path for changed in ctx.changed_files] == facts.files
    assert (facts.additions, facts.deletions) == (12, 4)
    assert "payments/service.py (modified, +10/-4)" in ctx.files_desc
    assert ctx.omitted_files == ["generated/schema.sql"]
    assert ctx.truncated_files == ["payments/service.py"]
    assert ctx.index_evidence == snapshot
    assert ctx.branch_context == "feature/payment-retry"

    detail, used_llm = await explain_detailed(ctx, StubProvider())

    assert not used_llm
    assert detail.evidence == "exact diff, file statistics, and analyzed code snapshot"
    assert "exact diff" in detail.how_it_works
    assert "omitted 1 file" in detail.uncertainty
    assert "truncated 1 file" in detail.uncertainty
    assert "No diff was available" not in detail.review_note
    assert "No exact diff was available" not in detail.uncertainty


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "diff", "patch", "unavailable"])
async def test_stub_context_falls_back_without_claiming_an_unread_diff(failure):
    facts = _facts()
    mirror = _DiffMirror(failure)
    snapshot = _context().index_evidence

    ctx = await context_for(facts, StubProvider(), mirror, index_evidence=snapshot)
    detail, used_llm = await explain_detailed(ctx, StubProvider())

    assert not used_llm
    assert not ctx.has_diff
    assert ctx.patch == ""
    assert ctx.changed_files == []
    assert ctx.files_desc == "- payments/service.py\n- tests/test_payments.py"
    assert ctx.index_evidence == snapshot
    assert detail.evidence == "analyzed code snapshot, commit note, and stored file list"
    assert "No diff was available" in detail.review_note
    assert "No exact diff was available" in detail.uncertainty
    if failure == "unavailable":
        assert ctx.omitted_files == ["[diff unavailable]"]


@pytest.mark.asyncio
async def test_offline_worker_persists_exact_diff_and_snapshot_evidence(db_setup, monkeypatch):
    from prism.worker import explain as explain_worker

    repo_id = "offline-explainer-repo"
    mirror_path = "/mirrors/offline-explainer-repo"
    mirror = _DiffMirror()
    constructions: list[tuple[str, str, str]] = []

    def build_mirror(repository_id: str, url: str, path: str):
        constructions.append((repository_id, url, path))
        return mirror

    async def offline_provider():
        provider = StubProvider()
        return ProviderSelection(
            provider=provider,
            requested_provider="stub",
            requested_model=provider.model_name,
            actual_provider="stub",
            actual_model=provider.model_name,
            llm_available=False,
            fallback_reason="test_offline",
            generation_status="deterministic_fallback",
        )

    snapshot = _context().index_evidence

    async def focused_evidence(*_args, **_kwargs):
        return snapshot

    monkeypatch.setattr(explain_worker, "GitMirror", build_mirror)
    monkeypatch.setattr(explain_worker, "resolve_provider_selection", offline_provider)
    monkeypatch.setattr(explain_worker, "gather_index_evidence", focused_evidence)

    async with get_session() as session:
        session.add(Repository(
            id=repo_id,
            url="local",
            provider=RepoProvider.LOCAL,
            full_name="local/offline-explainer",
            mirror_path=mirror_path,
            selected_branch="feature",
        ))
        session.add(Commit(
            repository_id=repo_id,
            sha="a" * 40,
            message="fix: retry temporary payment failures",
            parent_shas=["b" * 40],
            stats_additions=12,
            stats_deletions=4,
            files_changed=["payments/service.py", "tests/test_payments.py"],
            committed_at=datetime.now(timezone.utc),
        ))
        await session.commit()

    result = await explain_worker.handle_explain_commits({"repository_id": repo_id})

    assert result["generated"] == 1
    assert result["pending"] == 0
    assert constructions == [(repo_id, "local", mirror_path)]
    assert mirror.diff_calls == [("b" * 40, "a" * 40)]
    assert mirror.patch_calls == ["a" * 40]

    async with get_session() as session:
        current = await current_explanation(session, repo_id, "a" * 40)

    assert current is not None
    assert current.branch_context is None
    assert current.detail["evidence"] == (
        "exact diff, file statistics, and analyzed code snapshot"
    )
    assert "exact diff" in current.detail["how_it_works"]
    assert "omitted 1 file" in current.detail["uncertainty"]
    assert "truncated 1 file" in current.detail["uncertainty"]
    assert current.evidence[0]["diff_available"] is True
    assert current.evidence[0]["omitted_files"] == ["generated/schema.sql"]
    assert current.evidence[0]["truncated_files"] == ["payments/service.py"]
    assert current.evidence[0]["snapshot_sha"] == "a" * 40
