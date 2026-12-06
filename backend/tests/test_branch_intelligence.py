"""Regression tests for branch-aware history and snapshot analysis."""

from __future__ import annotations

import git
import pytest
from pathlib import Path
from sqlalchemy import func, select

from prism.core.explainer import ChangeContext, CommitFacts
from prism.core.explanation_history import append_explanation, current_explanation
from prism.core.git_mirror import BranchDiscovery, BranchRef, GitMirror
from prism.database import get_session
from prism.models import (
    AnalysisJob,
    Branch,
    BranchSyncStatus,
    Commit,
    ExplanationVersion,
    IndexVersion,
    JobStatus,
    JobType,
    PullRequest,
    RepoProvider,
    Repository,
    branch_commits,
)
from prism.worker.branches import (
    ANALYZER_VERSION,
    analyze_snapshot,
    persist_branch_discovery,
    persist_commit_changes,
    record_branch_history,
)
from prism.worker.tasks import (
    _record_mirror_storage,
    create_and_enqueue_job,
    requeue_pending_jobs,
)


async def _stored_repo(mock_git_repo, tmp_path):
    async with get_session() as session:
        repo = Repository(
            id="branch-test-repo",
            url=mock_git_repo,
            provider=RepoProvider.LOCAL,
            full_name="local/branch-test",
            mirror_path=str(tmp_path / "mirror"),
        )
        session.add(repo)
        await session.commit()
    return GitMirror(repo.id, repo.url, repo.mirror_path)


def _commit_file(repo: git.Repo, path: str, content: str, message: str) -> str:
    Path(repo.working_tree_dir, path).write_text(content, encoding="utf-8")
    repo.index.add([path])
    return repo.index.commit(message).hexsha


@pytest.mark.asyncio
async def test_branch_history_is_canonical_and_snapshots_reuse_files(
    db_setup, mock_git_repo, tmp_path
):
    source = git.Repo(mock_git_repo)
    initial = source.head.commit.hexsha
    source.git.checkout("-b", "feature")
    feature_head = _commit_file(
        source, "feature.py", "def feature():\n    return True\n", "Add feature"
    )
    source.git.checkout("master")
    main_head = _commit_file(source, "main.py", "VALUE = 1\n", "Update main")

    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    discovery, changed = await persist_branch_discovery(mirror, "branch-test-repo")
    assert {branch.name for branch in discovery.branches} == {"master", "feature"}
    assert set(changed) == {"master", "feature"}

    await record_branch_history(mirror, "branch-test-repo", "master")
    await record_branch_history(mirror, "branch-test-repo", "feature")
    discovery, changed = await persist_branch_discovery(
        mirror, "branch-test-repo", only_branch="master"
    )
    assert [branch.name for branch in discovery.branches] == ["master"]
    assert changed == ["master"]
    async with get_session() as session:
        assert (await session.execute(select(func.count(Commit.id)))).scalar() == 3
        accessible = (await session.execute(
            select(func.count(Branch.id)).where(
                Branch.repository_id == "branch-test-repo",
                Branch.is_accessible.is_(True),
                Branch.is_deleted.is_(False),
            )
        )).scalar()
        assert accessible == 2
        links = (
            await session.execute(select(func.count()).select_from(branch_commits))
        ).scalar()
        assert links == 4

    base = await analyze_snapshot(mirror, "branch-test-repo", initial, branch_name="master")
    feature = await analyze_snapshot(
        mirror, "branch-test-repo", feature_head, branch_name="feature"
    )
    main = await analyze_snapshot(mirror, "branch-test-repo", main_head, branch_name="master")
    assert base["files_indexed"] == 1
    assert feature["reused_files"] >= 1
    assert main["reused_files"] >= 1
    async with get_session() as session:
        versions = (await session.execute(select(IndexVersion))).scalars().all()
        assert len(versions) == 3
        assert all(version.analyzer_version == ANALYZER_VERSION for version in versions)


@pytest.mark.asyncio
async def test_deleted_and_force_pushed_branches_are_reconciled(
    db_setup, mock_git_repo, tmp_path
):
    source = git.Repo(mock_git_repo)
    initial = source.head.commit.hexsha
    source.git.checkout("-b", "feature")
    feature_head = _commit_file(source, "feature.py", "VALUE = 2\n", "Feature work")
    source.git.checkout("master")

    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    await record_branch_history(mirror, "branch-test-repo", "feature")

    source.git.branch("-D", "feature")
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    async with get_session() as session:
        branch = (await session.execute(select(Branch).where(Branch.name == "feature"))).scalar_one()
        assert branch.is_deleted
        assert not branch.is_accessible

    source.git.checkout("-B", "feature", "master")
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    async with get_session() as session:
        branch = (await session.execute(select(Branch).where(Branch.name == "feature"))).scalar_one()
        assert not branch.is_deleted
        assert branch.is_accessible
        assert branch.head_commit_sha == source.head.commit.hexsha

    source.git.checkout("master")
    source.git.branch("-f", "feature", initial)
    await mirror.fetch()
    discovery, changed = await persist_branch_discovery(mirror, "branch-test-repo")
    remote = next(branch for branch in discovery.branches if branch.name == "feature")
    assert remote.head_sha == initial
    assert remote.head_sha != feature_head
    assert "feature" in changed

    await record_branch_history(
        mirror,
        "branch-test-repo",
        "feature",
        incremental=True,
        previous_head_sha=initial,
    )
    async with get_session() as session:
        branch = (await session.execute(select(Branch).where(Branch.name == "feature"))).scalar_one()
        linked_shas = set((await session.execute(
            select(Commit.sha)
            .join(branch_commits, branch_commits.c.commit_id == Commit.id)
            .where(branch_commits.c.branch_id == branch.id)
        )).scalars())
        assert linked_shas == {initial}
        assert (await session.execute(select(func.count(Commit.id)))).scalar() == 2


@pytest.mark.asyncio
async def test_incremental_history_reads_only_new_commit_stats(
    db_setup, mock_git_repo, tmp_path, monkeypatch
):
    source = git.Repo(mock_git_repo)
    initial = source.head.commit.hexsha
    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    await record_branch_history(mirror, "branch-test-repo", "master")

    source.git.checkout("-b", "feature")
    feature_head = _commit_file(source, "feature.py", "VALUE = 2\n", "Feature work")
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    calls = []
    original = mirror.get_branch_history_snapshot

    async def tracked_history(*args, **kwargs):
        calls.append(kwargs)
        return await original(*args, **kwargs)

    monkeypatch.setattr(mirror, "get_branch_history_snapshot", tracked_history)
    stored = await record_branch_history(
        mirror,
        "branch-test-repo",
        "feature",
        incremental=True,
        previous_head_sha=initial,
    )
    assert stored == 1
    assert calls[0]["since_sha"] == initial
    async with get_session() as session:
        branch = (await session.execute(select(Branch).where(Branch.name == "feature"))).scalar_one()
        linked_shas = set((await session.execute(
            select(Commit.sha)
            .join(branch_commits, branch_commits.c.commit_id == Commit.id)
            .where(branch_commits.c.branch_id == branch.id)
        )).scalars())
        assert linked_shas == {initial, feature_head}
        assert branch.commit_count == 2


@pytest.mark.asyncio
async def test_incremental_retry_indexes_head_when_range_is_empty(
    db_setup, mock_git_repo, tmp_path
):
    head = git.Repo(mock_git_repo).head.commit.hexsha
    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    async with get_session() as session:
        assert (await session.execute(select(func.count(Commit.id)))).scalar() == 0

    stored = await record_branch_history(
        mirror,
        "branch-test-repo",
        "master",
        incremental=True,
        previous_head_sha=head,
    )
    assert stored == 1
    assert await persist_commit_changes(mirror, "branch-test-repo", head) == 1
    async with get_session() as session:
        commit = (await session.execute(select(Commit).where(Commit.sha == head))).scalar_one()
        branch = (await session.execute(select(Branch).where(Branch.name == "master"))).scalar_one()
        linked_shas = set((await session.execute(
            select(Commit.sha)
            .join(branch_commits, branch_commits.c.commit_id == Commit.id)
            .where(branch_commits.c.branch_id == branch.id)
        )).scalars())
        assert linked_shas == {head}
        assert commit.files_changed == ["app.py"]
        assert branch.commit_count == 1


@pytest.mark.asyncio
async def test_branch_comparison_and_merge_diff_use_real_ancestry(
    db_setup, mock_git_repo, tmp_path
):
    source = git.Repo(mock_git_repo)
    initial = source.head.commit.hexsha
    source.git.checkout("-b", "feature")
    feature_head = _commit_file(source, "feature.py", "VALUE = 2\n", "Feature work")
    source.git.checkout("master")
    main_head = _commit_file(source, "main.py", "VALUE = 1\n", "Main work")
    source.git.checkout("feature")
    source.git.merge("master")
    merge_head = source.head.commit.hexsha

    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    comparison = await mirror.compare_branches("master", "feature")
    assert comparison.merge_base_sha == main_head
    assert comparison.base_only_shas == []
    assert feature_head in comparison.head_only_shas
    assert merge_head in comparison.head_only_shas
    assert comparison.head_sha == merge_head

    changes = await mirror.get_commit_changes(merge_head)
    assert changes["is_merge"]
    assert len(changes["parent_shas"]) == 2
    assert changes["base_sha"] == feature_head
    assert "main.py" in {changed.path for changed in changes["changed_files"]}


@pytest.mark.asyncio
async def test_explanation_versions_are_append_only(db_setup, mock_git_repo, tmp_path):
    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    await record_branch_history(mirror, "branch-test-repo", "master")
    async with get_session() as session:
        commit = (await session.execute(select(Commit))).scalar_one()
        sha = commit.sha
        ctx = ChangeContext(facts=CommitFacts.from_commit(commit))
        first = await append_explanation(
            session, "branch-test-repo", sha,
            summary="Original explanation", detail={"evidence": "commit note"},
            analyzer_version="deterministic@v10", model="deterministic", ctx=ctx,
        )
        second = await append_explanation(
            session, "branch-test-repo", sha,
            summary="Improved explanation", detail={"evidence": "diff"},
            analyzer_version="deterministic@v10", model="deterministic", ctx=ctx,
        )
        assert first.generation == 1
        assert second.generation == 2
        assert second.supersedes_id == first.id

    async with get_session() as session:
        versions = (await session.execute(
            select(ExplanationVersion).order_by(ExplanationVersion.generation)
        )).scalars().all()
        assert [version.summary for version in versions] == [
            "Original explanation", "Improved explanation"
        ]
        assert [version.is_current for version in versions] == [False, True]
        current = await current_explanation(session, "branch-test-repo", sha)
        assert current.id == second.id
        cached = (await session.execute(select(Commit).where(Commit.sha == sha))).scalar_one()
        assert cached.explanation == "Improved explanation"


@pytest.mark.asyncio
async def test_job_idempotency_and_restart_recovery(db_setup):
    async with get_session() as session:
        session.add(Repository(
            id="missing-repo", url="local", provider=RepoProvider.LOCAL,
            full_name="local/jobs",
        ))
        await session.commit()
    first = await create_and_enqueue_job(
        "missing-repo", JobType.INCREMENTAL_INDEX,
        branch_name="main", idempotency_key="same-head",
    )
    second = await create_and_enqueue_job(
        "missing-repo", JobType.INCREMENTAL_INDEX,
        branch_name="main", idempotency_key="same-head",
    )
    assert first == second
    async with get_session() as session:
        jobs = (await session.execute(select(AnalysisJob))).scalars().all()
        assert len(jobs) == 1
        jobs[0].status = JobStatus.RUNNING
        jobs[0].lease_until = None
        await session.commit()

    assert await requeue_pending_jobs() == 1
    async with get_session() as session:
        job = (await session.execute(select(AnalysisJob))).scalar_one()
        assert job.status == JobStatus.QUEUED
        assert job.payload["branch_name"] == "main"


@pytest.mark.asyncio
async def test_branch_and_commit_api_contract(
    client, db_setup, mock_git_repo, tmp_path, monkeypatch
):
    source = git.Repo(mock_git_repo)
    initial = source.head.commit.hexsha
    source.git.checkout("-b", "feature")
    feature_head = _commit_file(source, "feature.py", "VALUE = 2\n", "Feature work")
    source.git.checkout("master")

    mirror = await _stored_repo(mock_git_repo, tmp_path)
    await mirror.fetch()
    await persist_branch_discovery(mirror, "branch-test-repo")
    await record_branch_history(mirror, "branch-test-repo", "master")
    await record_branch_history(mirror, "branch-test-repo", "feature")
    await analyze_snapshot(mirror, "branch-test-repo", feature_head, branch_name="feature")
    await _record_mirror_storage(mirror, "branch-test-repo")
    async with get_session() as session:
        repo = (await session.execute(
            select(Repository).where(Repository.id == "branch-test-repo")
        )).scalar_one()
        expected_mirror_bytes = repo.mirror_size_bytes
        version = (await session.execute(
            select(IndexVersion).where(IndexVersion.commit_sha == feature_head)
        )).scalar_one()
        expected_source_bytes = version.source_size_bytes
        assert expected_mirror_bytes is not None and expected_mirror_bytes > 0
        assert expected_source_bytes is not None and expected_source_bytes > 0
        session.add(PullRequest(
            repository_id="branch-test-repo",
            pr_number=7,
            title="Feature PR",
            base_sha=initial,
            head_sha=feature_head,
            base_branch="master",
            head_branch="feature",
            state="open",
        ))
        commit = (await session.execute(select(Commit).where(Commit.sha == feature_head))).scalar_one()
        ctx = ChangeContext(facts=CommitFacts.from_commit(commit))
        await append_explanation(
            session,
            "branch-test-repo",
            feature_head,
            summary="The feature branch adds a new setting.",
            detail={"evidence": "commit diff"},
            analyzer_version="deterministic@v10",
            model="deterministic",
            ctx=ctx,
        )
        await session.commit()

    def reject_disk_measurement(_self):
        raise AssertionError("overview must use cached storage measurements")

    monkeypatch.setattr(GitMirror, "measure_source_snapshot", reject_disk_measurement)
    monkeypatch.setattr(GitMirror, "measure_mirror_storage", reject_disk_measurement)

    response = await client.get("/api/repositories/branch-test-repo/branches")
    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    feature = next(item for item in payload["branches"] if item["name"] == "feature")
    assert "pr_source" in feature["roles"]
    assert feature["analysis_current"]
    assert feature["commit_count"] == 2

    response = await client.get(
        "/api/repositories/branch-test-repo/overview",
        params={"branch": "feature"},
    )
    assert response.status_code == 200
    feature_overview = response.json()
    assert feature_overview["selected_branch"] == "feature"
    assert feature_overview["commit_sha"] == feature_head
    assert feature_overview["analysis_current"]
    assert feature_overview["storage"] == {
        "status": "ready",
        "snapshot_sha": feature_head,
        "source_bytes": expected_source_bytes,
        "source_file_count": 2,
        "source_measured_at": feature_overview["storage"]["source_measured_at"],
        "mirror_bytes": expected_mirror_bytes,
        "mirror_measured_at": feature_overview["storage"]["mirror_measured_at"],
    }
    assert feature_overview["storage"]["source_measured_at"] is not None
    assert feature_overview["storage"]["mirror_measured_at"] is not None
    assert feature_overview["recent_commits"][0]["sha"] == feature_head[:12]
    assert feature_overview["total_files"] == 2

    response = await client.get(
        "/api/repositories/branch-test-repo/overview",
        params={"branch": "master"},
    )
    assert response.status_code == 200
    master_overview = response.json()
    assert master_overview["selected_branch"] == "master"
    assert master_overview["commit_sha"] is None
    assert not master_overview["analysis_current"]
    assert master_overview["storage"]["status"] == "preparing"
    assert master_overview["storage"]["source_bytes"] is None
    assert master_overview["storage"]["mirror_bytes"] == expected_mirror_bytes
    assert [item["sha"] for item in master_overview["recent_commits"]] == [initial[:12]]

    response = await client.get(
        "/api/repositories/branch-test-repo/overview",
        params={"branch": "missing"},
    )
    assert response.status_code == 404

    response = await client.post(
        "/api/repositories/branch-test-repo/branches/select",
        json={"branch": "master", "purpose": "view"},
    )
    assert response.status_code == 200
    assert response.json()["selected_branch"] == "master"

    response = await client.post(
        "/api/repositories/branch-test-repo/branches/select",
        json={"branch": "feature", "purpose": "production"},
    )
    assert response.status_code == 200
    assert response.json()["production_branch"] == "feature"

    response = await client.post(
        "/api/repositories/branch-test-repo/branches/select",
        json={"branch": "", "purpose": "production"},
    )
    assert response.status_code == 200
    assert response.json()["production_branch"] is None

    response = await client.post(
        "/api/repositories/branch-test-repo/branches/select",
        json={"branch": "", "purpose": "view"},
    )
    assert response.status_code == 400

    response = await client.get(
        "/api/repositories/branch-test-repo/branches/compare",
        params={"base": "master", "head": "feature"},
    )
    assert response.status_code == 200
    comparison = response.json()
    assert comparison["merge_base_sha"] == initial
    assert comparison["head_only_shas"] == [feature_head]
    assert comparison["files_changed_count"] == 1

    response = await client.get(
        "/api/repositories/branch-test-repo/commits",
        params={"branch": "feature", "page": 1, "page_size": 1},
    )
    assert response.status_code == 200
    history = response.json()
    assert history["total"] == 2
    assert history["pages"] == 2
    assert history["items"][0]["sha"] in {initial, feature_head}

    response = await client.get(
        "/api/repositories/branch-test-repo/commits",
        params={"branch": "feature", "search": "Feature"},
    )
    assert response.status_code == 200
    assert [item["sha"] for item in response.json()["commits"]] == [feature_head]

    response = await client.get(
        f"/api/repositories/branch-test-repo/commits/{feature_head}",
        params={"branch": "feature"},
    )
    assert response.status_code == 200
    detail = response.json()
    assert detail["branches"] == ["feature"]
    assert detail["branch_context"]["name"] == "feature"
    assert detail["changes"][0]["path"] == "feature.py"
    assert detail["explanation_generation"] == 1
    assert detail["explanation_model"] == "deterministic"

    response = await client.get(
        f"/api/repositories/branch-test-repo/commits/{feature_head}",
        params={"branch": "master"},
    )
    assert response.status_code == 409

    response = await client.get(
        f"/api/repositories/branch-test-repo/commits/{feature_head}/source",
        params={"file_path": "feature.py", "start": 1, "end": 5},
    )
    assert response.status_code == 200
    assert response.json()["lines"] == ["VALUE = 2"]

    response = await client.get(
        f"/api/repositories/branch-test-repo/commits/{feature_head}/explanations"
    )
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1

    response = await client.get(
        f"/api/repositories/branch-test-repo/commits/{feature_head}/source",
        params={"file_path": "../secret"},
    )
    assert response.status_code == 400

    response = await client.get("/api/repositories/unknown/commits")
    assert response.status_code == 404

    async with get_session() as session:
        session.add(Repository(
            id="other-repo",
            url=mock_git_repo,
            provider=RepoProvider.LOCAL,
            full_name="local/other",
        ))
        await session.commit()
    response = await client.get(f"/api/repositories/other-repo/commits/{feature_head}")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_manual_review_request_persists_branch_context(db_setup, client, monkeypatch):
    from prism.api.routes import repositories as repository_routes

    captured: dict = {}

    async def fake_enqueue(**kwargs):
        captured.update(kwargs)
        return "review-job"

    monkeypatch.setattr(repository_routes, "create_and_enqueue_job", fake_enqueue)

    async with get_session() as session:
        session.add(Repository(
            id="review-branch-repo",
            url="local",
            provider=RepoProvider.LOCAL,
            full_name="local/review-branch",
        ))
        await session.commit()

    response = await client.post(
        "/api/repositories/review-branch-repo/reviews",
        json={
            "base_sha": "a" * 40,
            "head_sha": "b" * 40,
            "pr_number": 3,
            "pr_title": "Branch-aware review",
            "base_branch": "master",
            "head_branch": "feature",
        },
    )
    assert response.status_code == 202
    assert captured["branch_name"] == "feature"
    assert captured["pr_info"]["base_branch"] == "master"
    assert captured["pr_info"]["head_branch"] == "feature"

    async with get_session() as session:
        pr = (await session.execute(select(PullRequest))).scalar_one()
        assert pr.base_branch == "master"
        assert pr.head_branch == "feature"



async def test_branch_discovery_transient_error_retry(db_setup):
    """Test that branches with transient errors stay PENDING for retry, not FAILED."""
    async with get_session() as session:
        repo = Repository(
            id="transient-error-repo",
            url="https://github.com/test/repo",
            full_name="test/repo",
            provider=RepoProvider.GITHUB,
            selected_branch="main",
        )
        session.add(repo)
        await session.flush()

        # Simulate branches from first discovery
        main_branch = Branch(
            repository_id="transient-error-repo",
            name="main",
            head_commit_sha="a" * 40,
            is_default=True,
        )
        feature_branch = Branch(
            repository_id="transient-error-repo",
            name="feature",
            head_commit_sha="b" * 40,
        )
        session.add_all([main_branch, feature_branch])
        await session.commit()

    # Simulate discovery with transient error on feature branch
    discovery = BranchDiscovery(
        branches=[BranchRef(name="main", head_sha="a" * 40)],
        default_branch="main",
        errors=["feature: temporary network error - will retry"],
    )

    async def discover_branches(self, **kwargs):
        return discovery

    _, changed = await persist_branch_discovery(
        type("Mirror", (), {"discover_branches": discover_branches})(),
        "transient-error-repo",
    )

    async with get_session() as session:
        feature = (
            await session.execute(
                select(Branch).where(
                    Branch.repository_id == "transient-error-repo",
                    Branch.name == "feature",
                )
            )
        ).scalar_one()

        # Branch should be PENDING (not FAILED) so it retries on next sync
        assert feature.sync_status == BranchSyncStatus.PENDING
        assert "[TRANSIENT]" in (feature.analysis_error or "")
        assert feature.is_accessible == False

        repo = (
            await session.execute(
                select(Repository).where(Repository.id == "transient-error-repo")
            )
        ).scalar_one()
        # Repo should be "degraded", not "failed"
        assert repo.sync_state == "degraded"
        assert "will retry" in repo.sync_error


async def test_branch_discovery_permanent_error_failed(db_setup):
    """Test that branches with permanent errors are marked FAILED and don't retry."""
    async with get_session() as session:
        repo = Repository(
            id="permanent-error-repo",
            url="https://github.com/test/repo",
            full_name="test/repo",
            provider=RepoProvider.GITHUB,
            selected_branch="main",
        )
        session.add(repo)
        await session.flush()

        main_branch = Branch(
            repository_id="permanent-error-repo",
            name="main",
            head_commit_sha="a" * 40,
            is_default=True,
        )
        restricted_branch = Branch(
            repository_id="permanent-error-repo",
            name="restricted",
            head_commit_sha="b" * 40,
        )
        session.add_all([main_branch, restricted_branch])
        await session.commit()

    # Simulate discovery with permanent error (permission denied)
    discovery = BranchDiscovery(
        branches=[BranchRef(name="main", head_sha="a" * 40)],
        default_branch="main",
        errors=["restricted: Permission denied accessing branch"],
    )

    async def discover_branches(self, **kwargs):
        return discovery

    _, changed = await persist_branch_discovery(
        type("Mirror", (), {"discover_branches": discover_branches})(),
        "permanent-error-repo",
    )

    async with get_session() as session:
        restricted = (
            await session.execute(
                select(Branch).where(
                    Branch.repository_id == "permanent-error-repo",
                    Branch.name == "restricted",
                )
            )
        ).scalar_one()

        # Branch should be FAILED (permanent error)
        assert restricted.sync_status == BranchSyncStatus.FAILED
        assert "[TRANSIENT]" not in (restricted.analysis_error or "")
        assert "Permission denied" in restricted.analysis_error
        assert restricted.is_accessible == False
