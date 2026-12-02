"""Regression tests for repository credentials and live PR review safety."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from prism.integrations import github_api
from prism.models import (
    AnalysisJob,
    PullRequest,
    RepoProvider,
    Repository,
    ReviewReport,
    ReviewState,
)

HEAD_SHA = "d" * 40
BASE_SHA = "e" * 40


async def _seed_pr(session):
    session.add(Repository(
        id="secure-repo",
        url="https://user:password@example.com/team/repo.git?access_token=secret",
        provider=RepoProvider.GITHUB,
        full_name="team/repo",
        default_branch="main",
    ))
    session.add(PullRequest(
        id="secure-pr",
        repository_id="secure-repo",
        pr_number=7,
        title="Change authentication",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        base_branch="main",
        head_branch="feature",
        state="open",
    ))
    session.add(ReviewReport(
        id="secure-report",
        repository_id="secure-repo",
        pull_request_id="secure-pr",
        commit_sha=HEAD_SHA,
        base_sha=BASE_SHA,
        review_state=ReviewState.READY_FOR_POLICY_REVIEW,
    ))
    await session.commit()


def _live_pr(head_sha=HEAD_SHA):
    return SimpleNamespace(
        number=7,
        title="Change authentication",
        state="open",
        merged=False,
        merged_at=None,
        merge_commit_sha=None,
        author="developer",
        base_branch="main",
        head_branch="feature",
        base_sha=BASE_SHA,
        head_sha=head_sha,
        additions=2,
        deletions=1,
        changed_files=1,
        body=None,
        html_url="https://example.com/team/repo/pull/7",
        draft=False,
        mergeable=True,
        review_state="APPROVED",
    )


@pytest.mark.asyncio
async def test_repository_api_redacts_legacy_credential_urls(client, db_session):
    await _seed_pr(db_session)
    response = await client.get("/api/repositories")
    assert response.status_code == 200
    url = response.json()["repositories"][0]["url"]
    assert url == "https://example.com/team/repo.git"
    assert "password" not in url
    assert "secret" not in url


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://127.0.0.1:3000"])
async def test_loopback_frontend_origins_pass_cors_preflight(client, origin):
    response = await client.options(
        "/api/repositories",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"


@pytest.mark.asyncio
async def test_untrusted_origin_does_not_pass_cors_preflight(client):
    response = await client.options(
        "/api/repositories",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.asyncio
async def test_review_requires_a_persistable_pull_request(client, db_session):
    await _seed_pr(db_session)
    response = await client.post(
        "/api/repositories/secure-repo/reviews",
        json={"base_sha": BASE_SHA, "head_sha": HEAD_SHA},
    )

    assert response.status_code == 422
    assert "pull request number is required" in response.json()["detail"]
    assert (await db_session.execute(
        select(func.count(AnalysisJob.id))
    )).scalar_one() == 0


@pytest.mark.asyncio
async def test_approval_is_bound_to_reviewed_commit(client, db_session, monkeypatch):
    await _seed_pr(db_session)
    captured = {}

    class FakeGitHub:
        is_configured = True

        async def get_pr(self, full_name, number):
            return _live_pr()

        async def approve_pr(self, full_name, number, body, commit_id):
            captured["commit_id"] = commit_id
            return github_api.ApproveResult(True, "approved", "https://example.com/review")

    monkeypatch.setattr(github_api, "get_github_client", lambda full_name: FakeGitHub())
    response = await client.post("/api/repositories/secure-repo/pull-requests/secure-pr/approve")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert captured["commit_id"] == HEAD_SHA


@pytest.mark.asyncio
async def test_changed_pr_head_blocks_approval_and_marks_report_stale(client, db_session, monkeypatch):
    await _seed_pr(db_session)

    class FakeGitHub:
        is_configured = True
        approve_called = False

        async def get_pr(self, full_name, number):
            return _live_pr("f" * 40)

        async def approve_pr(self, *args, **kwargs):
            self.approve_called = True
            return github_api.ApproveResult(True, "approved")

    fake = FakeGitHub()
    monkeypatch.setattr(github_api, "get_github_client", lambda full_name: fake)
    response = await client.post("/api/repositories/secure-repo/pull-requests/secure-pr/approve")
    assert response.status_code == 409
    assert "changed after this analysis" in response.json()["detail"]
    assert fake.approve_called is False
    report = await db_session.get(ReviewReport, "secure-report")
    await db_session.refresh(report)
    assert report.is_stale is True


@pytest.mark.asyncio
async def test_merge_is_bound_to_reviewed_head(client, db_session, monkeypatch):
    await _seed_pr(db_session)
    captured = {}

    class FakeGitHub:
        is_configured = True

        async def get_pr(self, full_name, number):
            return _live_pr()

        async def merge_pr(self, full_name, number, **kwargs):
            captured.update(kwargs)
            return github_api.MergeResult(True, "merged", "a" * 40)

    monkeypatch.setattr(github_api, "get_github_client", lambda full_name: FakeGitHub())
    response = await client.post(
        "/api/repositories/secure-repo/pull-requests/secure-pr/merge?merge_method=squash"
    )
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert captured["expected_head_sha"] == HEAD_SHA


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "merge"])
async def test_missing_persisted_findings_block_approval_and_merge(
    client, db_session, monkeypatch, action
):
    await _seed_pr(db_session)
    report = await db_session.get(ReviewReport, "secure-report")
    report.technical_evidence = {"findings_count": 1}
    await db_session.commit()

    class FakeGitHub:
        is_configured = True
        approve_called = False
        merge_called = False

        async def get_pr(self, full_name, number):
            return _live_pr()

        async def approve_pr(self, *args, **kwargs):
            self.approve_called = True
            return github_api.ApproveResult(True, "approved")

        async def merge_pr(self, *args, **kwargs):
            self.merge_called = True
            return github_api.MergeResult(True, "merged", "a" * 40)

    fake = FakeGitHub()
    monkeypatch.setattr(github_api, "get_github_client", lambda full_name: fake)
    response = await client.post(
        f"/api/repositories/secure-repo/pull-requests/secure-pr/{action}"
    )

    assert response.status_code == 422
    assert "findings were not fully persisted" in response.json()["detail"]
    assert fake.approve_called is False
    assert fake.merge_called is False
