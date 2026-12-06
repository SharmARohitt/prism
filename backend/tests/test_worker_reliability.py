"""Focused regressions for audited worker and snapshot reliability fixes."""

from __future__ import annotations

import asyncio
import git
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError

from prism.core.git_mirror import (
    BranchDiscovery,
    BranchRef,
    GitMirror,
    SourceSnapshotSize,
)
from prism.database import get_session
from prism.models import (
    AnalysisJob,
    Branch,
    BranchSyncStatus,
    Commit,
    CommitSecurityReview,
    EvidenceRef,
    FileEntry,
    Finding,
    IndexStatus,
    IndexVersion,
    JobStatus,
    JobType,
    Policy,
    PullRequest,
    RepoProvider,
    Repository,
    ReviewReport,
    ReviewState,
    Symbol,
    branch_commits,
)
from prism.worker import branches as branch_worker
from prism.worker import tasks as task_worker
from prism.worker.branches import ANALYZER_VERSION, analyze_snapshot, persist_branch_discovery
from prism.worker.tasks import (
    JobExecutionError,
    JobQueue,
    _idempotency_digest,
    create_and_enqueue_job,
    handle_incremental_index,
    handle_initial_ingestion,
    handle_pr_analysis,
    requeue_pending_jobs,
)


class RecordingQueue:
    def __init__(self):
        self.jobs: list[dict] = []

    async def enqueue(self, job_data: dict) -> str:
        self.jobs.append(job_data)
        return job_data["job_id"]


REVIEW_BASE_SHA = "a" * 40
REVIEW_HEAD_SHA = "b" * 40


async def _seed_review_repo() -> None:
    async with get_session() as session:
        session.add(Repository(
            id="review-repo",
            url="https://example.com/review.git",
            provider=RepoProvider.GITHUB,
            full_name="example/review",
            mirror_path="/tmp/review-mirror",
        ))
        session.add(PullRequest(
            id="review-pr",
            repository_id="review-repo",
            pr_number=3,
            base_sha=REVIEW_BASE_SHA,
            head_sha=REVIEW_HEAD_SHA,
            base_branch="main",
            head_branch="feature",
        ))
        session.add(Branch(
            repository_id="review-repo",
            name="feature",
            head_commit_sha=REVIEW_HEAD_SHA,
        ))
        await session.commit()


def _install_fake_review(monkeypatch) -> dict:
    captured = {}

    class FakeMirror:
        exists = True

        def __init__(self, *args, **kwargs):
            pass

        async def fetch(self, branches=None):
            return None

    class FakeReviewEngine:
        def __init__(self, *args, **kwargs):
            captured["require_scanner_results"] = kwargs.get(
                "require_scanner_results", False
            )

        async def gather_context(self, base_sha, head_sha):
            return SimpleNamespace(evidence=[SimpleNamespace(
                file_path="src/app.py",
                line_start=1,
                line_end=2,
                commit_sha=head_sha,
                code_snippet="def render():\n    return 2\n",
                source_type="source",
                description="Head source evidence",
            )])

        async def generate_report(self, ctx, pr_info):
            return {
                "commit_sha": REVIEW_HEAD_SHA,
                "base_sha": REVIEW_BASE_SHA,
                "review_state": ReviewState.REVIEW_REQUIRED.value,
                "change_summary": "Adjusted rendering",
                "functional_purpose": "Render a value",
                "affected_components": [{"file_path": "src/app.py"}],
                "potential_security_impacts": [],
                "executive_summary": {"what_changed": "Adjusted rendering"},
                "technical_evidence": {
                    "findings_count": 1,
                    "limitations": ["Repository-wide callsites were not searched."],
                },
                "uncertainty": "The concern remains a hypothesis.",
                "analysis_coverage": {"complete": False},
                "recommended_action": "Review the concern.",
                "required_checks": [],
                "llm_model": None,
                "findings": [{
                    "title": "Possible rendering regression",
                    "description": "Rendering may differ for callers.",
                    "severity": "low",
                    "confidence": "hypothesis",
                    "file_path": "src/app.py",
                    "line_range": [1, 2],
                    "category": "llm_analysis",
                    "rule_id": "PRISM-LLM-CONCERN",
                    "scanner_source": "prism",
                    "is_blocking": False,
                    "_note": "Model-identified concern without a resolved evidence location.",
                    "evidence": [{
                        "file_path": "src/app.py",
                        "line_range": [1, 2],
                        "source": "diff",
                        "commit_sha": REVIEW_HEAD_SHA,
                        "code_snippet": "def render():\n    return 2\n",
                        "description": "Exact changed symbol",
                    }],
                }],
            }

    monkeypatch.setattr(task_worker, "GitMirror", FakeMirror)
    monkeypatch.setattr(task_worker, "ReviewEngine", FakeReviewEngine)
    return captured


async def _local_mirror(mock_git_repo, tmp_path) -> GitMirror:
    async with get_session() as session:
        session.add(Repository(
            id="reliability-repo",
            url=mock_git_repo,
            provider=RepoProvider.LOCAL,
            full_name="local/reliability",
            mirror_path=str(tmp_path / "mirror"),
        ))
        await session.commit()
    mirror = GitMirror(
        "reliability-repo",
        mock_git_repo,
        tmp_path / "mirror",
        allow_local=True,
    )
    await mirror.fetch()
    await persist_branch_discovery(mirror, "reliability-repo")
    return mirror


@pytest.mark.asyncio
async def test_concurrent_shared_snapshot_has_one_writer_and_reuses_winner(
    db_setup, mock_git_repo, tmp_path, monkeypatch
):
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    head = await mirror.get_head_sha("master")
    async with get_session() as session:
        session.add(Branch(
            repository_id="reliability-repo",
            name="shared-alias",
            head_commit_sha=head,
            analyzed_commit_sha=head,
        ))
        await session.commit()

    original = branch_worker.CodeIndexer()
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    class BlockingIndexer:
        async def index_repository(self, *args, **kwargs):
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return await original.index_repository(*args, **kwargs)

    monkeypatch.setattr(branch_worker, "CodeIndexer", lambda: BlockingIndexer())
    first = asyncio.create_task(
        analyze_snapshot(mirror, "reliability-repo", head, branch_name="master")
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.create_task(
        analyze_snapshot(mirror, "reliability-repo", head, branch_name="shared-alias")
    )
    await asyncio.sleep(0.2)
    release.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)

    assert calls == 1
    assert results[0]["index_version_id"] == results[1]["index_version_id"]
    assert sorted(result["reused_snapshot"] for result in results) == [False, True]
    async with get_session() as session:
        versions = (await session.execute(select(IndexVersion))).scalars().all()
        assert len(versions) == 1
        assert versions[0].status == IndexStatus.COMPLETED
        branches = (await session.execute(select(Branch))).scalars().all()
        assert all(branch.sync_status == BranchSyncStatus.SYNCED for branch in branches)
        assert all(branch.analyzed_commit_sha == head for branch in branches)


@pytest.mark.asyncio
async def test_losing_writer_reloads_success_instead_of_marking_shared_snapshot_failed(
    db_setup, mock_git_repo, tmp_path, monkeypatch
):
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    head = await mirror.get_head_sha("master")

    class ReplacingIndexer:
        async def index_repository(self, *args, **kwargs):
            async with get_session() as session:
                await session.execute(
                    update(IndexVersion)
                    .where(
                        IndexVersion.repository_id == "reliability-repo",
                        IndexVersion.commit_sha == head,
                    )
                    .values(
                        status=IndexStatus.COMPLETED,
                        files_indexed=1,
                        symbols_indexed=1,
                        relationships_indexed=0,
                        reused_files=0,
                        errors=[],
                        completed_at=datetime.now(timezone.utc),
                    )
                )
                await session.commit()
            raise RuntimeError("stale writer failed after replacement")

    monkeypatch.setattr(branch_worker, "CodeIndexer", lambda: ReplacingIndexer())
    result = await analyze_snapshot(
        mirror, "reliability-repo", head, branch_name="master"
    )

    assert result["reused_snapshot"] is True
    assert result["status"] == IndexStatus.COMPLETED.value
    async with get_session() as session:
        version = (await session.execute(select(IndexVersion))).scalar_one()
        assert version.status == IndexStatus.COMPLETED
        assert version.errors == []
        branch = (await session.execute(select(Branch))).scalar_one()
        assert branch.sync_status == BranchSyncStatus.SYNCED


@pytest.mark.asyncio
async def test_snapshot_reuse_rejects_non_ancestor_branch_snapshot(
    db_setup, mock_git_repo, tmp_path
):
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    head = await mirror.get_head_sha("master")
    hashes = await mirror.get_file_hashes(head)
    unrelated_sha = "f" * 40

    async with get_session() as session:
        unrelated = IndexVersion(
            repository_id="reliability-repo",
            commit_sha=unrelated_sha,
            analyzer_version=ANALYZER_VERSION,
            status=IndexStatus.COMPLETED,
            files_indexed=1,
        )
        session.add(unrelated)
        await session.flush()
        for path, content_hash in hashes.items():
            session.add(FileEntry(
                index_version_id=unrelated.id,
                path=path,
                content_hash=content_hash,
            ))
        branch = (await session.execute(select(Branch))).scalar_one()
        branch.analyzed_commit_sha = unrelated_sha
        await session.commit()

    result = await analyze_snapshot(
        mirror, "reliability-repo", head, branch_name="master"
    )
    assert result["reused_files"] == 0
    async with get_session() as session:
        version = (
            await session.execute(
                select(IndexVersion).where(IndexVersion.commit_sha == head)
            )
        ).scalar_one()
        assert version.parent_index_version_id is None
        assert version.base_sha is None


@pytest.mark.asyncio
async def test_existing_idempotent_queued_job_is_dispatched_with_stored_payload(
    db_setup, monkeypatch
):
    async with get_session() as session:
        session.add(Repository(
            id="job-repo",
            url="https://example.com/repo.git",
            provider=RepoProvider.GITHUB,
            full_name="example/repo",
        ))
        session.add(AnalysisJob(
            id="persisted-job",
            repository_id="job-repo",
            job_type=JobType.PR_ANALYSIS,
            status=JobStatus.QUEUED,
            commit_sha="a" * 40,
            idempotency_key="same-pr-head",
            payload={
                "repository_id": "job-repo",
                "base_sha": "b" * 40,
                "head_sha": "a" * 40,
                "pr_info": {"pr_title": "Stored title"},
                "branch_name": "feature",
            },
        ))
        await session.commit()

    queue = RecordingQueue()
    monkeypatch.setattr(task_worker, "get_job_queue", lambda: queue)
    job_id = await create_and_enqueue_job(
        "job-repo",
        JobType.PR_ANALYSIS,
        base_sha="c" * 40,
        head_sha="d" * 40,
        pr_info={"pr_title": "Replacement title"},
        idempotency_key="same-pr-head",
    )

    assert job_id == "persisted-job"
    assert len(queue.jobs) == 1
    assert queue.jobs[0]["head_sha"] == "a" * 40
    assert queue.jobs[0]["pr_info"] == {"pr_title": "Stored title"}
    async with get_session() as session:
        assert (await session.execute(select(func.count(AnalysisJob.id)))).scalar_one() == 1


@pytest.mark.asyncio
async def test_expired_running_leases_recover_without_stealing_live_work(
    db_setup, monkeypatch
):
    now = datetime.now(timezone.utc)
    async with get_session() as session:
        session.add(Repository(
            id="lease-repo",
            url="https://example.com/lease.git",
            provider=RepoProvider.GITHUB,
            full_name="example/lease",
        ))
        session.add_all([
            AnalysisJob(
                id="expired-retry",
                repository_id="lease-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.RUNNING,
                attempt=1,
                max_attempts=3,
                progress=55.0,
                error_message="Previous attempt failed",
                result_data={"stale": True},
                lease_until=now - timedelta(seconds=1),
                payload={"repository_id": "lease-repo", "branch_name": "main"},
            ),
            AnalysisJob(
                id="live-job",
                repository_id="lease-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.RUNNING,
                attempt=1,
                max_attempts=3,
                lease_until=now + timedelta(minutes=5),
            ),
            AnalysisJob(
                id="expired-final",
                repository_id="lease-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.RUNNING,
                attempt=3,
                max_attempts=3,
                lease_until=now - timedelta(seconds=1),
            ),
        ])
        await session.commit()

    queue = RecordingQueue()
    assert await requeue_pending_jobs(queue) == 1
    assert [job["job_id"] for job in queue.jobs] == ["expired-retry"]

    async with get_session() as session:
        expired = (await session.execute(
            select(AnalysisJob).where(AnalysisJob.id == "expired-retry")
        )).scalar_one()
        live = (await session.execute(
            select(AnalysisJob).where(AnalysisJob.id == "live-job")
        )).scalar_one()
        final = (await session.execute(
            select(AnalysisJob).where(AnalysisJob.id == "expired-final")
        )).scalar_one()
        assert expired.status == JobStatus.QUEUED
        assert expired.attempt == 1
        assert live.status == JobStatus.RUNNING
        assert final.status == JobStatus.FAILED
        assert "final attempt" in final.error_message

    worker_queue = JobQueue(concurrency=1)
    claimed = await worker_queue._claim_job("expired-retry")
    assert claimed["attempt"] == 2
    assert await worker_queue._update_job_status(
        "expired-retry",
        JobStatus.COMPLETED,
        expected_attempt=1,
    ) is False
    await worker_queue._retry_or_fail(
        "expired-retry",
        claimed,
        "stale failure",
        expected_attempt=1,
    )
    async with get_session() as session:
        current = (await session.execute(
            select(AnalysisJob).where(AnalysisJob.id == "expired-retry")
        )).scalar_one()
        assert current.status == JobStatus.RUNNING
        assert current.attempt == 2
        assert current.progress == 0.0
        assert current.error_message is None
        assert current.result_data == {}


@pytest.mark.asyncio
async def test_worker_pool_recovers_leases_periodically(db_setup, monkeypatch):
    recovered = asyncio.Event()

    async def fake_recovery(queue):
        recovered.set()
        return 0

    monkeypatch.setattr(task_worker, "requeue_pending_jobs", fake_recovery)
    monkeypatch.setattr(
        task_worker,
        "get_settings",
        lambda: SimpleNamespace(job_timeout_seconds=3),
    )
    queue = JobQueue(concurrency=1)
    await queue.start()
    try:
        await asyncio.wait_for(recovered.wait(), timeout=3)
    finally:
        await queue.stop()


@pytest.mark.asyncio
async def test_initial_ingestion_reports_partial_branch_failure(
    db_setup, mock_git_repo, tmp_path, monkeypatch
):
    source = git.Repo(mock_git_repo)
    source.git.checkout("-b", "feature")
    Path(source.working_tree_dir, "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    source.index.add(["feature.py"])
    source.index.commit("Feature work")
    source.git.checkout("master")
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    real_git_mirror = task_worker.GitMirror

    def local_git_mirror(*args, **kwargs):
        kwargs["allow_local"] = True
        return real_git_mirror(*args, **kwargs)

    monkeypatch.setattr(task_worker, "GitMirror", local_git_mirror)
    monkeypatch.setattr(
        task_worker,
        "get_settings",
        lambda: SimpleNamespace(
            initial_ingestion_branch_limit=8,
            sync_interval_seconds=0,
            mirror_size_measurement_interval_seconds=0,
        ),
    )

    async def fake_history(_mirror, _repo_id, branch_name, **_kwargs):
        if branch_name == "feature":
            raise RuntimeError("feature history unavailable")
        return 0

    async def fake_changes(*_args, **_kwargs):
        return 0

    async def fake_snapshot(_mirror, _repo_id, _sha, *, branch_name, **_kwargs):
        return {
            "index_version_id": f"snapshot-{branch_name}",
            "commit_sha": _sha,
            "files_indexed": 1,
            "symbols_indexed": 1,
            "relationships_indexed": 0,
            "status": IndexStatus.COMPLETED.value,
            "errors": [],
            "reused_files": 0,
            "reused_snapshot": False,
        }

    async def no_explanations(_repo_id):
        return None

    monkeypatch.setattr(branch_worker, "record_branch_history", fake_history)
    monkeypatch.setattr(branch_worker, "persist_commit_changes", fake_changes)
    monkeypatch.setattr(branch_worker, "analyze_snapshot", fake_snapshot)
    monkeypatch.setattr(task_worker, "_schedule_commit_explanations", no_explanations)

    with pytest.raises(JobExecutionError) as raised:
        await handle_initial_ingestion({
            "job_id": "partial-ingestion",
            "repository_id": "reliability-repo",
        })

    result = raised.value.result_data
    assert result["branches_discovered"] == 2
    assert [snapshot["index_version_id"] for snapshot in result["snapshots"]] == [
        "snapshot-master"
    ]
    assert result["failed_branches"] == [{
        "branches": ["feature"],
        "commit_sha": source.commit("feature").hexsha,
        "stage": "history",
        "error": "feature history unavailable",
    }]
    assert "feature" in str(raised.value)
    async with get_session() as session:
        branch = (await session.execute(
            select(Branch).where(Branch.name == "feature")
        )).scalar_one()
        assert branch.sync_status == BranchSyncStatus.FAILED
        assert branch.analysis_error == "feature history unavailable"


@pytest.mark.asyncio
async def test_explanation_batch_with_no_progress_fails_explicitly(db_setup):
    result = {"generated": 0, "pending": 4, "explained": 2, "total": 6}
    with pytest.raises(JobExecutionError) as raised:
        task_worker._validate_job_result(JobType.EXPLAIN_COMMITS.value, result)
    assert raised.value.result_data == result
    task_worker._validate_job_result(
        JobType.EXPLAIN_COMMITS.value,
        {"generated": 1, "pending": 3},
    )
    task_worker._validate_job_result(JobType.EXPLAIN_COMMITS.value, {"generated": 0, "pending": 0})

    async with get_session() as session:
        session.add(Repository(
            id="explain-repo",
            url="https://example.com/explain.git",
            provider=RepoProvider.GITHUB,
            full_name="example/explain",
        ))
        session.add(AnalysisJob(
            id="stalled-explain",
            repository_id="explain-repo",
            job_type=JobType.EXPLAIN_COMMITS,
            status=JobStatus.RUNNING,
            attempt=1,
            max_attempts=1,
        ))
        await session.commit()

    queue = JobQueue(concurrency=1)
    await queue._retry_or_fail(
        "stalled-explain",
        {"job_type": JobType.EXPLAIN_COMMITS.value},
        str(raised.value),
        result_data=result,
        expected_attempt=1,
    )
    async with get_session() as session:
        job = (await session.execute(select(AnalysisJob))).scalar_one()
        assert job.status == JobStatus.FAILED
        assert job.result_data == result
        assert "no progress" in job.error_message


@pytest.mark.asyncio
async def test_pr_review_persists_report_findings_evidence_and_context_atomically(
    db_setup, monkeypatch
):
    await _seed_review_repo()
    _install_fake_review(monkeypatch)

    result = await handle_pr_analysis({
        "repository_id": "review-repo",
        "pr_id": "review-pr",
        "base_sha": REVIEW_BASE_SHA,
        "head_sha": REVIEW_HEAD_SHA,
        "pr_info": {"head_branch": "feature"},
    })

    assert result["is_stale"] is False
    async with get_session() as session:
        report = await session.get(ReviewReport, result["report_id"])
        finding = (await session.execute(select(Finding))).scalar_one()
        evidence = (await session.execute(select(EvidenceRef))).scalars().all()
        context = (await session.execute(select(CommitSecurityReview))).scalar_one()
        pr = await session.get(PullRequest, "review-pr")

        assert report.uncertainty == "The concern remains a hypothesis."
        assert report.technical_evidence["branch_context"]["name"] == "feature"
        assert finding.review_report_id == report.id
        assert "Model-identified concern" in finding.description
        assert len(evidence) == 2
        assert sum(item.finding_id == finding.id for item in evidence) == 1
        assert sum(item.review_report_id == report.id and item.finding_id is None for item in evidence) == 1
        assert any(item.code_snippet == "def render():\n    return 2\n" for item in evidence)
        assert context.branch_context == "feature"
        assert context.questions[0]["title"] == finding.title
        assert "The concern remains a hypothesis." in context.limitations
        assert pr.review_state == ReviewState.REVIEW_REQUIRED.value


@pytest.mark.asyncio
async def test_pr_review_uses_repository_scanner_policy(db_setup, monkeypatch):
    await _seed_review_repo()
    async with get_session() as session:
        session.add(Policy(
            repository_id="review-repo",
            name="require-scanners",
            is_default=True,
            require_scanner_results=True,
        ))
        await session.commit()
    captured = _install_fake_review(monkeypatch)

    await handle_pr_analysis({
        "repository_id": "review-repo",
        "pr_id": "review-pr",
        "base_sha": REVIEW_BASE_SHA,
        "head_sha": REVIEW_HEAD_SHA,
    })

    assert captured["require_scanner_results"] is True


@pytest.mark.asyncio
async def test_pr_review_rollback_leaves_no_partial_report_or_state(db_setup, monkeypatch):
    await _seed_review_repo()
    _install_fake_review(monkeypatch)
    async with get_session() as session:
        pr = await session.get(PullRequest, "review-pr")
        pr.review_state = "prior-state"
        await session.commit()

    def fail_evidence(*args, **kwargs):
        raise RuntimeError("evidence insert failed")

    monkeypatch.setattr(task_worker, "EvidenceRef", fail_evidence)
    with pytest.raises(RuntimeError, match="evidence insert failed"):
        await handle_pr_analysis({
            "repository_id": "review-repo",
            "pr_id": "review-pr",
            "base_sha": REVIEW_BASE_SHA,
            "head_sha": REVIEW_HEAD_SHA,
        })

    async with get_session() as session:
        assert (await session.execute(select(func.count(ReviewReport.id)))).scalar_one() == 0
        assert (await session.execute(select(func.count(Finding.id)))).scalar_one() == 0
        assert (await session.execute(select(func.count(CommitSecurityReview.id)))).scalar_one() == 0
        pr = await session.get(PullRequest, "review-pr")
        assert pr.review_state == "prior-state"


@pytest.mark.asyncio
async def test_stale_pr_review_is_persisted_without_regressing_current_pr_state(
    db_setup, monkeypatch
):
    await _seed_review_repo()
    _install_fake_review(monkeypatch)
    job = {
        "repository_id": "review-repo",
        "pr_id": "review-pr",
        "base_sha": REVIEW_BASE_SHA,
        "head_sha": REVIEW_HEAD_SHA,
    }
    current = await handle_pr_analysis(job)
    async with get_session() as session:
        pr = await session.get(PullRequest, "review-pr")
        pr.head_sha = "c" * 40
        pr.review_state = "current-state"
        await session.commit()

    stale = await handle_pr_analysis(job)

    assert stale["is_stale"] is True
    async with get_session() as session:
        reports = (await session.execute(select(ReviewReport))).scalars().all()
        assert len(reports) == 2
        assert all(report.is_stale for report in reports)
        pr = await session.get(PullRequest, "review-pr")
        assert pr.head_sha == "c" * 40
        assert pr.review_state == "current-state"
        assert await session.get(ReviewReport, current["report_id"]) is not None


@pytest.mark.asyncio
async def test_heartbeat_survives_transient_database_error_and_renews(db_setup, monkeypatch):
    now = datetime.now(timezone.utc)
    async with get_session() as session:
        session.add(Repository(
            id="heartbeat-repo",
            url="https://example.com/heartbeat.git",
            provider=RepoProvider.GITHUB,
            full_name="example/heartbeat",
        ))
        session.add(AnalysisJob(
            id="heartbeat-job",
            repository_id="heartbeat-repo",
            job_type=JobType.PR_ANALYSIS,
            status=JobStatus.RUNNING,
            attempt=1,
            lease_until=now + timedelta(minutes=1),
        ))
        await session.commit()

    real_get_session = task_worker.get_session
    renewed = asyncio.Event()
    calls = 0

    @asynccontextmanager
    async def flaky_get_session():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("UPDATE", {}, Exception("transient connection loss"))
        async with real_get_session() as session:
            async def commit():
                await session.commit()
                renewed.set()

            yield SimpleNamespace(execute=session.execute, commit=commit)

    monkeypatch.setattr(task_worker, "get_session", flaky_get_session)
    monkeypatch.setattr(
        task_worker,
        "get_settings",
        lambda: SimpleNamespace(job_timeout_seconds=1),
    )
    queue = JobQueue(concurrency=1)
    heartbeat = asyncio.create_task(queue._heartbeat_job("heartbeat-job", 1))
    try:
        await asyncio.wait_for(renewed.wait(), timeout=3)
        assert heartbeat.done() is False
    finally:
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)

    async with get_session() as session:
        job = await session.get(AnalysisJob, "heartbeat-job")
        assert job.status == JobStatus.RUNNING
        assert calls >= 2
        assert _as_utc_for_test(job.lease_until) > _as_utc_for_test(job.updated_at)
        assert _as_utc_for_test(job.lease_until) > now


def _as_utc_for_test(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@pytest.mark.asyncio
async def test_incremental_idempotency_uses_fixed_length_digest(db_setup, monkeypatch):
    async with get_session() as session:
        session.add(Repository(
            id="digest-repo",
            url="https://example.com/digest.git",
            provider=RepoProvider.GITHUB,
            full_name="example/digest",
        ))
        await session.commit()
    queue = RecordingQueue()
    monkeypatch.setattr(task_worker, "get_job_queue", lambda: queue)
    sha = "d" * 40

    first = await create_and_enqueue_job(
        "digest-repo", JobType.INCREMENTAL_INDEX,
        commit_sha=sha, branch_name="feature/team",
        idempotency_key=f"webhook:github:digest-repo:push:feature/team:{sha}",
    )
    second = await create_and_enqueue_job(
        "digest-repo", JobType.INCREMENTAL_INDEX,
        commit_sha=sha, branch_name="feature/team",
        idempotency_key=f"incremental:digest-repo:feature/team:{sha}",
    )

    assert first == second
    async with get_session() as session:
        jobs = (await session.execute(select(AnalysisJob))).scalars().all()
        assert len(jobs) == 1
        expected = _idempotency_digest(
            "incremental", "digest-repo", "feature/team", sha, ANALYZER_VERSION,
        )
        assert jobs[0].idempotency_key == expected
        assert len(jobs[0].idempotency_key) == 64


@pytest.mark.asyncio
async def test_incremental_handlers_are_serialized_per_repository_branch(
    db_setup, monkeypatch
):
    async with get_session() as session:
        session.add(Repository(
            id="serial-repo",
            url="https://example.com/serial.git",
            provider=RepoProvider.GITHUB,
            full_name="example/serial",
            default_branch="main",
            mirror_path="/tmp/serial-mirror",
        ))
        await session.commit()

    monkeypatch.setattr(task_worker, "_incremental_locks", {})
    started = asyncio.Event()
    release = asyncio.Event()
    active = 0
    max_active = 0

    class BlockingMirror:
        exists = True

        def __init__(self, *args, **kwargs):
            pass

        async def fetch(self, branches=None):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            started.set()
            await release.wait()
            active -= 1

        async def get_branch_ref(self, branch):
            return BranchRef(name=branch, head_sha="e" * 40)

    discovery = BranchDiscovery(
        branches=[BranchRef(name="main", head_sha="e" * 40)],
        default_branch="main",
    )
    monkeypatch.setattr(task_worker, "GitMirror", BlockingMirror)
    monkeypatch.setattr(
        branch_worker,
        "persist_branch_discovery",
        AsyncMock(return_value=(discovery, [])),
    )
    monkeypatch.setattr(branch_worker, "record_branch_history", AsyncMock(return_value=0))
    monkeypatch.setattr(branch_worker, "persist_commit_changes", AsyncMock(return_value=0))
    monkeypatch.setattr(
        branch_worker,
        "analyze_snapshot",
        AsyncMock(return_value={"status": IndexStatus.COMPLETED.value}),
    )
    monkeypatch.setattr(task_worker, "_schedule_commit_explanations", AsyncMock())
    monkeypatch.setattr(task_worker, "_set_job_progress", AsyncMock())

    first = asyncio.create_task(handle_incremental_index({
        "repository_id": "serial-repo", "job_id": "old-job",
        "branch_name": "main", "commit_sha": "d" * 40,
    }))
    await asyncio.wait_for(started.wait(), timeout=2)
    second = asyncio.create_task(handle_incremental_index({
        "repository_id": "serial-repo", "job_id": "new-job",
        "branch_name": "main", "commit_sha": "e" * 40,
    }))
    await asyncio.sleep(0.1)
    assert active == 1
    release.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), timeout=5)

    assert max_active == 1
    assert [result["requested_commit_sha"] for result in results] == ["d" * 40, "e" * 40]
    assert results[0]["followed_force_push"] is True
    assert results[1]["followed_force_push"] is False
    assert all(
        call.kwargs.get("only_branch") == "main"
        for call in branch_worker.persist_branch_discovery.await_args_list
    )


@pytest.mark.asyncio
async def test_snapshot_success_does_not_move_branch_analyzed_sha_backwards(db_setup):
    old_sha = "a" * 40
    new_sha = "b" * 40
    async with get_session() as session:
        session.add(Repository(
            id="stale-snapshot-repo",
            url="https://example.com/stale.git",
            provider=RepoProvider.GITHUB,
            full_name="example/stale",
        ))
        session.add(Commit(
            repository_id="stale-snapshot-repo", sha=old_sha, message="Old head",
        ))
        session.add(IndexVersion(
            repository_id="stale-snapshot-repo",
            commit_sha=old_sha,
            analyzer_version=ANALYZER_VERSION,
            status=IndexStatus.COMPLETED,
            files_indexed=1,
        ))
        session.add(Branch(
            repository_id="stale-snapshot-repo",
            name="main",
            head_commit_sha=new_sha,
            analyzed_commit_sha=None,
            sync_status=BranchSyncStatus.PENDING,
        ))
        await session.commit()

    mirror = AsyncMock()
    mirror.measure_source_snapshot.return_value = SourceSnapshotSize(
        byte_count=128,
        file_count=1,
    )
    result = await analyze_snapshot(
        mirror, "stale-snapshot-repo", old_sha, branch_name="main",
    )

    assert result["reused_snapshot"] is True
    async with get_session() as session:
        branch = (await session.execute(select(Branch))).scalar_one()
        commit = (await session.execute(select(Commit))).scalar_one()
        assert branch.head_commit_sha == new_sha
        assert branch.analyzed_commit_sha is None
        assert branch.sync_status == BranchSyncStatus.PENDING
        assert commit.analysis_status == IndexStatus.COMPLETED


@pytest.mark.asyncio
async def test_stale_discovery_cannot_regress_a_newer_branch_head(db_setup):
    old_sha = "a" * 40
    new_sha = "b" * 40
    async with get_session() as session:
        session.add(Repository(
            id="stale-discovery-repo",
            url="https://example.com/discovery.git",
            provider=RepoProvider.GITHUB,
            full_name="example/discovery",
            default_branch="main",
        ))
        session.add(Branch(
            repository_id="stale-discovery-repo",
            name="main",
            head_commit_sha=old_sha,
            analyzed_commit_sha=old_sha,
            sync_status=BranchSyncStatus.SYNCED,
        ))
        await session.commit()

    class StaleMirror:
        async def discover_branches(self, known_counts=None):
            async with get_session() as session:
                await session.execute(
                    update(Branch)
                    .where(Branch.repository_id == "stale-discovery-repo")
                    .values(
                        head_commit_sha=new_sha,
                        analyzed_commit_sha=new_sha,
                        sync_status=BranchSyncStatus.SYNCED,
                    )
                )
                await session.commit()
            return BranchDiscovery(
                branches=[BranchRef(name="main", head_sha=old_sha)],
                default_branch="main",
            )

    _, changed = await persist_branch_discovery(StaleMirror(), "stale-discovery-repo")

    assert changed == []
    async with get_session() as session:
        branch = (await session.execute(select(Branch))).scalar_one()
        assert branch.head_commit_sha == new_sha
        assert branch.analyzed_commit_sha == new_sha
        assert branch.sync_status == BranchSyncStatus.SYNCED


@pytest.mark.asyncio
async def test_stale_history_cannot_delete_newer_branch_links(db_setup):
    old_sha = "a" * 40
    new_sha = "b" * 40
    async with get_session() as session:
        session.add(Repository(
            id="stale-history-repo",
            url="https://example.com/history.git",
            provider=RepoProvider.GITHUB,
            full_name="example/history",
        ))
        session.add(Commit(
            id="new-commit", repository_id="stale-history-repo", sha=new_sha,
            message="New head",
        ))
        await session.flush()
        session.add(Branch(
            id="stale-history-branch",
            repository_id="stale-history-repo",
            name="main",
            head_commit_sha=new_sha,
            commit_count=1,
        ))
        await session.flush()
        await session.execute(branch_commits.insert().values(
            branch_id="stale-history-branch", commit_id="new-commit",
        ))
        await session.commit()

    mirror = AsyncMock()
    mirror.get_commit_history.return_value = [{
        "sha": old_sha,
        "message": "Old head",
        "author_name": "Test",
        "author_email": "test@example.com",
        "committed_at": "2026-01-01T00:00:00+00:00",
        "parent_shas": [],
        "is_merge": False,
        "stats_additions": 1,
        "stats_deletions": 0,
        "files_changed": ["app.py"],
    }]

    await branch_worker.record_branch_history(mirror, "stale-history-repo", "main")
    mirror.get_commit_history.return_value = []
    await branch_worker.record_branch_history(mirror, "stale-history-repo", "main")

    async with get_session() as session:
        linked = set((await session.execute(
            select(branch_commits.c.commit_id).where(
                branch_commits.c.branch_id == "stale-history-branch"
            )
        )).scalars())
        branch = await session.get(Branch, "stale-history-branch")
        assert linked == {"new-commit"}
        assert branch.commit_count == 1


@pytest.mark.asyncio
async def test_job_queue_orders_priorities_and_isolates_worker_lanes():
    queue = JobQueue(concurrency=1, interactive_concurrency=1, explain_concurrency=1)

    await queue.enqueue({
        "job_id": "old-branch",
        "job_type": JobType.INCREMENTAL_INDEX.value,
        "_dispatch_priority": 6,
    })
    await queue.enqueue({
        "job_id": "selected-branch",
        "job_type": JobType.INCREMENTAL_INDEX.value,
        "_dispatch_priority": 2,
    })
    await queue.enqueue({
        "job_id": "onboarding",
        "job_type": JobType.INITIAL_INGESTION.value,
    })
    await queue.enqueue({
        "job_id": "review",
        "job_type": JobType.PR_ANALYSIS.value,
    })
    await queue.enqueue({
        "job_id": "explanations",
        "job_type": JobType.EXPLAIN_COMMITS.value,
    })

    assert queue._queue.qsize() == 2
    assert queue._interactive_queue.qsize() == 2
    assert queue._explain_queue.qsize() == 1
    assert (await queue._queue.get())[2]["job_id"] == "selected-branch"
    assert (await queue._queue.get())[2]["job_id"] == "old-branch"
    assert (await queue._interactive_queue.get())[2]["job_id"] == "onboarding"
    assert (await queue._interactive_queue.get())[2]["job_id"] == "review"
    assert (await queue._explain_queue.get())[2]["job_id"] == "explanations"


@pytest.mark.asyncio
async def test_interactive_worker_starts_while_normal_worker_is_blocked(monkeypatch):
    queue = JobQueue(concurrency=1, interactive_concurrency=1, explain_concurrency=1)
    normal_started = asyncio.Event()
    interactive_done = asyncio.Event()
    release_normal = asyncio.Event()
    normal_done = asyncio.Event()

    async def claim(job_id):
        job_type = (
            JobType.INITIAL_INGESTION.value
            if job_id == "onboarding"
            else JobType.INCREMENTAL_INDEX.value
        )
        return {"job_id": job_id, "job_type": job_type, "attempt": 1}

    async def heartbeat(*_args):
        await asyncio.Event().wait()

    async def normal_handler(_job):
        normal_started.set()
        await release_normal.wait()
        normal_done.set()
        return {"ok": True}

    async def interactive_handler(_job):
        interactive_done.set()
        return {"ok": True}

    monkeypatch.setattr(queue, "_claim_job", claim)
    monkeypatch.setattr(queue, "_heartbeat_job", heartbeat)
    monkeypatch.setattr(queue, "_update_job_status", AsyncMock(return_value=True))
    queue.register_handler(JobType.INCREMENTAL_INDEX.value, normal_handler)
    queue.register_handler(JobType.INITIAL_INGESTION.value, interactive_handler)
    await queue.enqueue({"job_id": "normal", "job_type": JobType.INCREMENTAL_INDEX.value})
    await queue.enqueue({"job_id": "onboarding", "job_type": JobType.INITIAL_INGESTION.value})

    await queue.start()
    try:
        await asyncio.wait_for(normal_started.wait(), timeout=2)
        await asyncio.wait_for(interactive_done.wait(), timeout=2)
        release_normal.set()
        await asyncio.wait_for(normal_done.wait(), timeout=2)
    finally:
        release_normal.set()
        await queue.stop()


@pytest.mark.asyncio
async def test_pending_dispatch_orders_onboarding_and_role_branches_first(db_setup):
    async with get_session() as session:
        session.add(Repository(
            id="dispatch-repo",
            url="https://example.com/dispatch.git",
            provider=RepoProvider.GITHUB,
            full_name="example/dispatch",
            selected_branch="main",
            default_branch="main",
        ))
        session.add_all([
            AnalysisJob(
                id="old-branch",
                repository_id="dispatch-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.QUEUED,
                payload={"branch_name": "old"},
            ),
            AnalysisJob(
                id="selected-branch",
                repository_id="dispatch-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.QUEUED,
                payload={"branch_name": "main"},
            ),
            AnalysisJob(
                id="onboarding",
                repository_id="dispatch-repo",
                job_type=JobType.INITIAL_INGESTION,
                status=JobStatus.QUEUED,
            ),
            AnalysisJob(
                id="explanations",
                repository_id="dispatch-repo",
                job_type=JobType.EXPLAIN_COMMITS,
                status=JobStatus.QUEUED,
            ),
        ])
        await session.commit()

    queue = RecordingQueue()

    assert await requeue_pending_jobs(queue) == 4
    assert [job["job_id"] for job in queue.jobs] == [
        "onboarding",
        "selected-branch",
        "old-branch",
        "explanations",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "branch_count, sync_interval, expected_processed",
    [(4, 300, 1), (9, 300, 1), (9, 0, 9)],
)
async def test_initial_ingestion_prioritizes_selected_branch_and_defers_backlog(
    db_setup,
    mock_git_repo,
    tmp_path,
    monkeypatch,
    branch_count,
    sync_interval,
    expected_processed,
):
    source = git.Repo(mock_git_repo)
    for index in range(branch_count - 1):
        source.git.branch(f"feature-{index}")
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    async with get_session() as session:
        repo = (await session.execute(
            select(Repository).where(Repository.id == "reliability-repo")
        )).scalar_one()
        repo.selected_branch = "master"
        repo.default_branch = "master"
        await session.commit()

    real_git_mirror = task_worker.GitMirror

    def local_git_mirror(*args, **kwargs):
        kwargs["allow_local"] = True
        return real_git_mirror(*args, **kwargs)

    history_branches: list[str] = []
    snapshot_branches: list[str] = []

    async def fake_history(_mirror, _repo_id, branch_name, **_kwargs):
        history_branches.append(branch_name)
        return 0

    async def fake_snapshot(_mirror, _repo_id, sha, *, branch_name, **_kwargs):
        snapshot_branches.append(branch_name)
        return {
            "index_version_id": f"snapshot-{branch_name}",
            "commit_sha": sha,
            "files_indexed": 1,
            "symbols_indexed": 1,
            "relationships_indexed": 0,
            "status": IndexStatus.COMPLETED.value,
            "errors": [],
            "reused_files": 0,
            "reused_snapshot": False,
        }

    monkeypatch.setattr(task_worker, "GitMirror", local_git_mirror)
    monkeypatch.setattr(
        task_worker,
        "get_settings",
        lambda: SimpleNamespace(
            initial_ingestion_branch_limit=8,
            sync_interval_seconds=sync_interval,
            mirror_size_measurement_interval_seconds=0,
            job_timeout_seconds=600,
        ),
    )
    monkeypatch.setattr(branch_worker, "record_branch_history", fake_history)
    monkeypatch.setattr(branch_worker, "persist_commit_changes", AsyncMock(return_value=0))
    monkeypatch.setattr(branch_worker, "analyze_snapshot", fake_snapshot)
    monkeypatch.setattr(task_worker, "_schedule_commit_explanations", AsyncMock())
    monkeypatch.setattr(task_worker, "_set_job_progress", AsyncMock())

    result = await handle_initial_ingestion({
        "job_id": "bounded-ingestion",
        "repository_id": "reliability-repo",
    })

    assert result["branches_discovered"] == branch_count
    assert result["branches_processed"] == expected_processed
    assert result["branches_deferred"] == branch_count - expected_processed
    assert len(history_branches) == expected_processed
    assert len(snapshot_branches) == expected_processed
    if sync_interval > 0:
        assert history_branches == ["master"]
        assert snapshot_branches == ["master"]


@pytest.mark.asyncio
async def test_incremental_snapshot_parses_only_exact_parent_changes(
    db_setup, mock_git_repo, tmp_path, monkeypatch
):
    source = git.Repo(mock_git_repo)
    source_path = Path(source.working_tree_dir)
    (source_path / "stable.py").write_text(
        "def stable():\n    return 1\n", encoding="utf-8"
    )
    source.index.add(["stable.py"])
    source.index.commit("Add stable file")
    mirror = await _local_mirror(mock_git_repo, tmp_path)
    first = await analyze_snapshot(
        mirror, "reliability-repo", source.head.commit.hexsha, branch_name="master"
    )

    (source_path / "app.py").write_text(
        "def hello():\n    print('updated')\n", encoding="utf-8"
    )
    source.index.add(["app.py"])
    source.index.commit("Update app only")
    await mirror.fetch(branches=["master"])
    await persist_branch_discovery(mirror, "reliability-repo", only_branch="master")

    real_indexer = branch_worker.CodeIndexer
    parsed_paths: list[list[str]] = []

    class RecordingIndexer:
        async def index_repository(self, *args, **kwargs):
            parsed_paths.append(list(kwargs.get("file_paths") or []))
            return await real_indexer().index_repository(*args, **kwargs)

    monkeypatch.setattr(branch_worker, "CodeIndexer", RecordingIndexer)
    second = await analyze_snapshot(
        mirror, "reliability-repo", source.head.commit.hexsha, branch_name="master"
    )

    assert first["index_version_id"] != second["index_version_id"]
    assert parsed_paths == [["app.py"]]
    assert second["reused_files"] == 1
    async with get_session() as session:
        stable_file = (await session.execute(
            select(FileEntry)
            .where(
                FileEntry.index_version_id == second["index_version_id"],
                FileEntry.path == "stable.py",
            )
        )).scalar_one()
        stable_symbol = (await session.execute(
            select(Symbol).where(Symbol.file_entry_id == stable_file.id)
        )).scalar_one()
        assert stable_symbol.previous_symbol_id is not None
        assert stable_symbol.name == "stable"


@pytest.mark.asyncio
async def test_auto_sync_bounds_branch_fanout_and_prioritizes_selected_branch(
    db_setup, monkeypatch
):
    names = ["main", *[f"feature-{index:02d}" for index in range(24)]]
    async with get_session() as session:
        session.add(Repository(
            id="sync-repo",
            url="https://example.com/sync.git",
            provider=RepoProvider.GITHUB,
            full_name="example/sync",
            mirror_path="/tmp/sync-mirror",
            selected_branch="main",
            default_branch="main",
        ))
        session.add_all([
            Branch(
                repository_id="sync-repo",
                name=name,
                head_commit_sha="a" * 40,
            )
            for name in names
        ])
        await session.commit()

    class FakeMirror:
        exists = True

        def __init__(self, *args, **kwargs):
            pass

        async def fetch(self, branches=None):
            return None

    discovery = BranchDiscovery(
        branches=[BranchRef(name=name, head_sha="b" * 40) for name in names],
        default_branch="main",
    )
    enqueue = AsyncMock(side_effect=lambda _repo_id, _job_type, **kwargs: f"job-{kwargs['branch_name']}")
    monkeypatch.setattr("prism.worker.sync.GitMirror", FakeMirror)
    monkeypatch.setattr(
        "prism.worker.sync.get_settings",
        lambda: SimpleNamespace(sync_branch_batch_size=20),
    )
    monkeypatch.setattr(
        branch_worker,
        "persist_branch_discovery",
        AsyncMock(return_value=(discovery, names)),
    )
    monkeypatch.setattr(task_worker, "create_and_enqueue_job", enqueue)

    from prism.worker.sync import AutoSyncScheduler

    result = await AutoSyncScheduler()._check_repository({
        "id": "sync-repo",
        "url": "https://example.com/sync.git",
        "full_name": "example/sync",
        "mirror_path": "/tmp/sync-mirror",
        "selected_branch": "main",
        "default_branch": "main",
        "production_branch": None,
        "security_review_branch": None,
    })

    assert result["branches_changed"] == 25
    assert len(result["scheduled"]) == 20
    assert result["scheduled"][0]["branch"] == "main"
    assert result["deferred"] == 5
    assert enqueue.await_count == 20
    assert all(
        call.kwargs["previous_head_sha"] is None
        for call in enqueue.await_args_list
    )


@pytest.mark.asyncio
async def test_auto_sync_skips_repository_during_initial_ingestion(db_setup, monkeypatch):
    async with get_session() as session:
        session.add(Repository(
            id="initial-sync-repo",
            url="https://example.com/initial-sync.git",
            provider=RepoProvider.GITHUB,
            full_name="example/initial-sync",
            mirror_path="/tmp/initial-sync-mirror",
        ))
        session.add(AnalysisJob(
            id="initial-sync-job",
            repository_id="initial-sync-repo",
            job_type=JobType.INITIAL_INGESTION,
            status=JobStatus.RUNNING,
        ))
        await session.commit()

    fetch = AsyncMock()
    enqueue = AsyncMock()

    class FakeMirror:
        exists = True

        def __init__(self, *args, **kwargs):
            pass

        async def fetch(self, branches=None):
            await fetch(branches)

    monkeypatch.setattr("prism.worker.sync.GitMirror", FakeMirror)
    monkeypatch.setattr(task_worker, "create_and_enqueue_job", enqueue)

    from prism.worker.sync import AutoSyncScheduler

    result = await AutoSyncScheduler()._check_repository({
        "id": "initial-sync-repo",
        "url": "https://example.com/initial-sync.git",
        "full_name": "example/initial-sync",
        "mirror_path": "/tmp/initial-sync-mirror",
        "selected_branch": "main",
        "default_branch": "main",
        "production_branch": None,
        "security_review_branch": None,
    })

    assert result == {
        "initial_ingestion_active": True,
        "job_id": "initial-sync-job",
    }
    fetch.assert_not_awaited()
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_incremental_job_skips_while_initial_ingestion_is_active(db_setup, monkeypatch):
    async with get_session() as session:
        session.add(Repository(
            id="incremental-wait-repo",
            url="https://example.com/incremental-wait.git",
            provider=RepoProvider.GITHUB,
            full_name="example/incremental-wait",
        ))
        session.add_all([
            AnalysisJob(
                id="incremental-wait-initial",
                repository_id="incremental-wait-repo",
                job_type=JobType.INITIAL_INGESTION,
                status=JobStatus.RUNNING,
            ),
            AnalysisJob(
                id="incremental-wait-job",
                repository_id="incremental-wait-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.RUNNING,
            ),
        ])
        await session.commit()

    def unexpected_mirror(*args, **kwargs):
        pytest.fail("incremental job must not access the mirror during initial ingestion")

    monkeypatch.setattr(task_worker, "GitMirror", unexpected_mirror)

    result = await handle_incremental_index({
        "job_id": "incremental-wait-job",
        "repository_id": "incremental-wait-repo",
        "branch_name": "main",
    })

    assert result == {
        "skipped": True,
        "reason": "initial_ingestion_active",
        "initial_job_id": "incremental-wait-initial",
    }


@pytest.mark.asyncio
async def test_ingestion_status_tracks_selected_running_job_before_other_queued_jobs(db_setup):
    selected_sha = "a" * 40
    async with get_session() as session:
        session.add(Repository(
            id="status-repo",
            url="https://example.com/status.git",
            provider=RepoProvider.GITHUB,
            full_name="example/status",
            selected_branch="main",
            default_branch="main",
        ))
        session.add_all([
            Branch(
                repository_id="status-repo",
                name="main",
                head_commit_sha=selected_sha,
                is_accessible=True,
                sync_status=BranchSyncStatus.PENDING,
            ),
            AnalysisJob(
                id="status-initial",
                repository_id="status-repo",
                job_type=JobType.INITIAL_INGESTION,
                status=JobStatus.RUNNING,
                progress=5,
                result_data={"stage": "cloning"},
            ),
            AnalysisJob(
                id="status-main",
                repository_id="status-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.RUNNING,
                progress=25,
                payload={"branch_name": "main"},
                result_data={"stage": "history"},
            ),
            AnalysisJob(
                id="status-feature",
                repository_id="status-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.QUEUED,
                payload={"branch_name": "feature"},
            ),
        ])
        await session.commit()

    from prism.api.routes.repositories import get_ingestion_status

    async with get_session() as session:
        response = await get_ingestion_status("status-repo", session)

    assert response.job_id == "status-main"
    assert response.status == "running"
    assert response.progress == 25
    assert response.current_step == "history"
    assert response.has_accessible_branches is True
    assert response.selected_branch_ready is False
    assert response.indexing_status == "pending"


@pytest.mark.asyncio
async def test_retry_ignores_multiple_queued_nonselected_branch_jobs(db_setup, monkeypatch):
    async with get_session() as session:
        session.add(Repository(
            id="retry-repo",
            url="https://example.com/retry.git",
            provider=RepoProvider.GITHUB,
            full_name="example/retry",
            selected_branch="main",
            default_branch="main",
        ))
        session.add_all([
            AnalysisJob(
                id="retry-feature-one",
                repository_id="retry-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.QUEUED,
                payload={"branch_name": "feature-one"},
            ),
            AnalysisJob(
                id="retry-feature-two",
                repository_id="retry-repo",
                job_type=JobType.INCREMENTAL_INDEX,
                status=JobStatus.QUEUED,
                payload={"branch_name": "feature-two"},
            ),
        ])
        await session.commit()

    enqueue = AsyncMock(return_value="retry-initial")
    monkeypatch.setattr(
        "prism.api.routes.repositories.create_and_enqueue_job",
        enqueue,
    )
    from prism.api.routes.repositories import retry_ingestion

    async with get_session() as session:
        response = await retry_ingestion("retry-repo", session)

    assert response == {"scheduled": True, "job_id": "retry-initial"}
    enqueue.assert_awaited_once_with(
        repository_id="retry-repo",
        job_type=JobType.INITIAL_INGESTION,
    )


@pytest.mark.asyncio
async def test_sync_can_requeue_a_completed_incremental_for_a_branch_rewind(
    db_setup, monkeypatch
):
    async with get_session() as session:
        session.add(Repository(
            id="rewind-repo",
            url="https://example.com/rewind.git",
            provider=RepoProvider.GITHUB,
            full_name="example/rewind",
        ))
        await session.commit()

    queue = RecordingQueue()
    monkeypatch.setattr(task_worker, "get_job_queue", lambda: queue)
    job_id = await create_and_enqueue_job(
        "rewind-repo",
        JobType.INCREMENTAL_INDEX,
        commit_sha="c" * 40,
        branch_name="main",
        previous_head_sha="a" * 40,
    )
    async with get_session() as session:
        await session.execute(
            update(AnalysisJob)
            .where(AnalysisJob.id == job_id)
            .values(
                status=JobStatus.COMPLETED,
                attempt=1,
                progress=100.0,
                result_data={"status": "completed"},
                completed_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    queue.jobs.clear()

    repeated = await create_and_enqueue_job(
        "rewind-repo",
        JobType.INCREMENTAL_INDEX,
        commit_sha="c" * 40,
        branch_name="main",
        previous_head_sha="b" * 40,
        retry_terminal=True,
    )

    assert repeated == job_id
    assert len(queue.jobs) == 1
    assert queue.jobs[0]["previous_head_sha"] == "b" * 40
    async with get_session() as session:
        job = await session.get(AnalysisJob, job_id)
        assert job.status == JobStatus.QUEUED
        assert job.attempt == 0
        assert job.progress == 0.0
        assert job.result_data == {}
        assert job.completed_at is None
        assert job.payload["previous_head_sha"] == "b" * 40
