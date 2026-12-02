"""Durable webhook ingestion and retry regressions."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from prism.api.routes import webhooks
from prism.models import (
    Branch,
    BranchSyncStatus,
    PullRequest,
    RepoProvider,
    Repository,
    WebhookEvent,
)

REPO_URL = "https://github.com/team/repo.git"
OLD_SHA = "1" * 40
NEW_SHA = "2" * 40


async def _seed_repo(
    session,
    *,
    repo_id="webhook-repo",
    url=REPO_URL,
    full_name="team/repo",
    provider=RepoProvider.GITHUB,
):
    session.add(Repository(
        id=repo_id,
        url=url,
        provider=provider,
        full_name=full_name,
        default_branch="main",
    ))
    session.add(Branch(
        id=f"{repo_id}-branch",
        repository_id=repo_id,
        name="feature",
        head_commit_sha=OLD_SHA,
        sync_status=BranchSyncStatus.SYNCED,
    ))
    await session.commit()


def _push_payload():
    return {
        "ref": "refs/heads/feature",
        "after": NEW_SHA,
        "repository": {"full_name": "team/repo", "clone_url": REPO_URL},
    }


@pytest.mark.asyncio
async def test_push_webhook_preserves_branch_and_previous_head(client, db_session, monkeypatch):
    await _seed_repo(db_session)
    captured = {}

    async def fake_enqueue(**kwargs):
        captured.update(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    response = await client.post(
        "/api/webhooks/github",
        json=_push_payload(),
        headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "push-delivery"},
    )
    assert response.status_code == 200
    assert captured["branch_name"] == "feature"
    assert captured["commit_sha"] == NEW_SHA
    assert captured["previous_head_sha"] == OLD_SHA
    assert captured["job_type"] == "incremental_index"
    delivery = (await db_session.execute(select(WebhookEvent))).scalar_one()
    assert delivery.status == "processed"
    assert delivery.repository_id == "webhook-repo"


@pytest.mark.asyncio
async def test_failed_delivery_can_be_retried_without_duplicate_processing(client, db_session, monkeypatch):
    await _seed_repo(db_session)
    calls = 0

    async def flaky_enqueue(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("queue unavailable")
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", flaky_enqueue)
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "retry-delivery"}
    first = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)
    assert first.status_code == 503
    delivery = (await db_session.execute(select(WebhookEvent))).scalar_one()
    assert delivery.status == "failed"

    second = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)
    assert second.status_code == 200
    assert calls == 2
    await db_session.refresh(delivery)
    assert delivery.status == "processed"
    assert (await db_session.execute(select(func.count(WebhookEvent.id)))).scalar_one() == 1


@pytest.mark.asyncio
async def test_pull_request_webhook_upserts_pr_and_passes_pr_id(client, db_session, monkeypatch):
    await _seed_repo(db_session)
    captured = {}

    async def fake_enqueue(**kwargs):
        captured.update(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    payload = {
        "action": "opened",
        "repository": {"full_name": "team/repo", "clone_url": REPO_URL},
        "pull_request": {
            "number": 9,
            "title": "Add review flow",
            "body": "Stated intent",
            "user": {"login": "developer"},
            "base": {"sha": OLD_SHA, "ref": "main"},
            "head": {"sha": NEW_SHA, "ref": "feature"},
        },
    }
    response = await client.post(
        "/api/webhooks/github",
        json=payload,
        headers={"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": "pr-delivery"},
    )
    assert response.status_code == 200
    pr = (await db_session.execute(select(PullRequest))).scalar_one()
    assert pr.pr_number == 9
    assert captured["pr_id"] == pr.id
    assert captured["head_sha"] == NEW_SHA


@pytest.mark.parametrize(
    "url",
    [
        REPO_URL,
        "https://GITHUB.com:443/team/repo/",
        "git@github.com:team/repo.git",
        "ssh://git@github.com:22/team/repo.git",
    ],
)
def test_canonical_clone_url_normalizes_github_transports(url):
    assert webhooks._canonical_clone_url(url) == "github.com/team/repo"


@pytest.mark.asyncio
async def test_repository_matching_prefers_provider_and_canonical_url(
    client, db_session, monkeypatch
):
    await _seed_repo(
        db_session,
        repo_id="full-name-first",
        url="https://github.com/team/different.git",
    )
    await _seed_repo(
        db_session,
        repo_id="wrong-provider",
        provider=RepoProvider.GITLAB,
    )
    await _seed_repo(
        db_session,
        repo_id="canonical-url",
        url="git@github.com:team/repo.git",
    )
    captured = {}

    async def fake_enqueue(**kwargs):
        captured.update(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    response = await client.post(
        "/api/webhooks/github",
        json=_push_payload(),
        headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "canonical-delivery"},
    )

    assert response.status_code == 200
    assert captured["repository_id"] == "canonical-url"


@pytest.mark.asyncio
async def test_repository_matching_uses_a_unique_github_name_as_fallback(
    client, db_session, monkeypatch
):
    await _seed_repo(
        db_session,
        repo_id="legacy-url",
        url="https://git.example.com/team/repo.git",
    )
    captured = {}

    async def fake_enqueue(**kwargs):
        captured.update(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    response = await client.post(
        "/api/webhooks/github",
        json=_push_payload(),
        headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "fallback-delivery"},
    )

    assert response.status_code == 200
    assert captured["repository_id"] == "legacy-url"


@pytest.mark.asyncio
async def test_ambiguous_unmatched_delivery_stays_retryable_and_reresolves(
    client, db_session, monkeypatch
):
    await _seed_repo(
        db_session,
        repo_id="ambiguous-first",
        url="https://github.com/team/first.git",
    )
    await _seed_repo(
        db_session,
        repo_id="ambiguous-second",
        url="https://github.com/team/second.git",
    )
    calls = []

    async def fake_enqueue(**kwargs):
        calls.append(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "ambiguous-delivery"}
    first = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)

    assert first.status_code == 200
    assert first.json()["accepted"] is False
    assert "team/repo" not in first.text
    assert calls == []
    delivery = (await db_session.execute(select(WebhookEvent))).scalar_one()
    assert delivery.status == "pending"
    assert delivery.repository_id is None
    assert delivery.processed_at is None
    assert "team/repo" not in (delivery.error_message or "")

    repo = (
        await db_session.execute(
            select(Repository).where(Repository.id == "ambiguous-second")
        )
    ).scalar_one()
    repo.url = REPO_URL
    await db_session.commit()

    second = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)

    assert second.status_code == 200
    assert second.json()["accepted"] is True
    assert [call["repository_id"] for call in calls] == ["ambiguous-second"]
    await db_session.refresh(delivery)
    assert delivery.status == "processed"
    assert delivery.repository_id == "ambiguous-second"
    assert (await db_session.execute(select(func.count(WebhookEvent.id)))).scalar_one() == 1


@pytest.mark.asyncio
async def test_processed_delivery_remains_idempotent(client, db_session, monkeypatch):
    await _seed_repo(db_session)
    calls = []

    async def fake_enqueue(**kwargs):
        calls.append(kwargs)
        return "job-id"

    monkeypatch.setattr(webhooks, "create_and_enqueue_job", fake_enqueue)
    headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "duplicate-delivery"}
    first = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)
    second = await client.post("/api/webhooks/github", json=_push_payload(), headers=headers)

    assert first.status_code == second.status_code == 200
    assert second.json()["message"] == "Event already processed."
    assert len(calls) == 1
    assert (await db_session.execute(select(func.count(WebhookEvent.id)))).scalar_one() == 1
