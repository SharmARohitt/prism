"""Bitbucket webhook signature verification and event normalization."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from prism.config import BitbucketDataCenterInstance
from prism.schemas import WebhookEvent


def verify_bitbucket_signature(
    payload_body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    if not secret or not signature_header:
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), payload_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def _repository_identity(
    payload: dict[str, Any],
    instance: BitbucketDataCenterInstance | None,
) -> tuple[str, str]:
    repo = payload.get("repository") or {}
    clone_links = ((repo.get("links") or {}).get("clone") or [])
    urls = [
        item.get("href")
        for item in clone_links
        if isinstance(item, dict) and isinstance(item.get("href"), str)
    ] if isinstance(clone_links, list) else []
    repository_url = next(
        (url for url in urls if url.startswith("https://")),
        urls[0] if urls else "",
    )
    project = repo.get("project") or {}
    full_name = repo.get("full_name") or repo.get("fullName")
    if not full_name and project.get("key") and repo.get("slug"):
        full_name = f"{project['key']}/{repo['slug']}"
    if not full_name and repo.get("name"):
        full_name = repo["name"]
    if not repository_url and instance and project.get("key") and repo.get("slug"):
        repository_url = (
            f"{instance.base_url}/scm/{project['key']}/{repo['slug']}.git"
        )
    return repository_url, str(full_name or "")


def parse_bitbucket_events(
    event_key: str,
    payload: dict[str, Any],
    *,
    instance: BitbucketDataCenterInstance | None = None,
) -> list[WebhookEvent]:
    """Convert supported Cloud/DC event shapes to PRISM's provider-neutral event."""
    repository_url, full_name = _repository_identity(payload, instance)
    if not full_name:
        return []

    if event_key in ("repo:push", "repo:refs_changed"):
        push = payload.get("push") or {}
        changes = push.get("changes") or payload.get("changes") or []
        events: list[WebhookEvent] = []
        if not isinstance(changes, list):
            return events
        for change in changes:
            if not isinstance(change, dict):
                continue
            ref = change.get("ref") or {}
            ref_id = ref.get("id") or ref.get("name") or change.get("refId")
            ref_type = str(ref.get("type") or change.get("type") or "").casefold()
            if ref_id and not str(ref_id).startswith("refs/heads/"):
                ref_id = f"refs/heads/{ref_id}"
            if ref_type and ref_type not in ("branch", "branches"):
                continue
            new_ref = change.get("new")
            if new_ref is None and "new" in change:
                commit_sha = "0" * 40
            else:
                commit = (new_ref or {}).get("target") or {}
                commit_sha = (
                    commit.get("hash")
                    or change.get("toHash")
                    or change.get("to_hash")
                    or ""
                )
            events.append(WebhookEvent(
                event_type="push",
                repository_url=repository_url,
                repository_full_name=full_name,
                action="push",
                commit_sha=str(commit_sha),
                ref=str(ref_id or ""),
                raw_payload=payload,
            ))
        return events

    is_cloud_pr = event_key.startswith("pullrequest:")
    is_dc_pr = event_key.startswith("pr:")
    if is_cloud_pr or is_dc_pr:
        pr = payload.get("pullrequest") or payload.get("pullRequest") or {}
        suffix = event_key.split(":", 1)[-1].casefold()
        if suffix in ("created", "opened"):
            action = "opened"
        elif suffix in ("fulfilled", "merged"):
            action = "merged"
        elif suffix in ("rejected", "declined", "deleted", "closed"):
            action = "closed"
        elif suffix in ("updated", "modified", "from_ref_updated", "synchronize"):
            action = "synchronize"
        else:
            return []

        source = pr.get("source") or pr.get("fromRef") or {}
        destination = pr.get("destination") or pr.get("toRef") or {}
        source_commit = source.get("commit") or {}
        return [WebhookEvent(
            event_type="pull_request",
            repository_url=repository_url,
            repository_full_name=full_name,
            action=action,
            pr_number=pr.get("id"),
            pr_title=pr.get("title"),
            pr_author=(
                ((pr.get("author") or {}).get("display_name"))
                or (((pr.get("author") or {}).get("user") or {}).get("displayName"))
            ),
            pr_body=pr.get("description"),
            base_sha=(
                (destination.get("commit") or {}).get("hash")
                or destination.get("latestCommit")
            ),
            head_sha=source_commit.get("hash") or source.get("latestCommit"),
            base_branch=(
                (destination.get("branch") or {}).get("name")
                or destination.get("displayId")
            ),
            head_branch=(
                (source.get("branch") or {}).get("name")
                or source.get("displayId")
            ),
            raw_payload=payload,
        )]
    return []
