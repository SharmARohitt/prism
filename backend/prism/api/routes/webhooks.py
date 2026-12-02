"""Durable, signature-verified GitHub webhook ingestion."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from prism.database import get_db
from prism.integrations.github import parse_github_event, verify_github_signature
from prism.logging_config import get_logger
from prism.models import Branch, PullRequest, RepoProvider, Repository, WebhookEvent
from prism.schemas import WebhookResponse
from prism.worker.branches import ANALYZER_VERSION
from prism.worker.tasks import create_and_enqueue_job

logger = get_logger("prism.api.webhooks")
router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])
_SHA_RE = re.compile(r"[0-9a-fA-F]{40,64}")


def _delivery_id(header: str | None, payload_hash: str) -> str:
    if not header:
        return f"sha256-{payload_hash}"
    if len(header) > 200 or any(ord(char) < 32 for char in header):
        raise ValueError("Invalid GitHub delivery ID")
    return header


def _branch_from_ref(ref: str | None) -> str | None:
    if not ref or not ref.startswith("refs/heads/"):
        return None
    branch = ref[len("refs/heads/"):]
    if (
        not branch
        or len(branch) > 255
        or any(ord(char) < 32 for char in branch)
        or ".." in branch
        or "@{" in branch
        or branch.endswith((".", "/"))
    ):
        return None
    return branch


_SCP_CLONE_URL_RE = re.compile(
    r"(?:[^/@:\s]+@)?(?P<host>\[[^\]]+\]|[^/:\s]+):(?P<path>[^\s]+)"
)
_DEFAULT_GIT_PORTS = {"http": 80, "https": 443, "ssh": 22, "git": 9418}


def _canonical_clone_url(url: str) -> str | None:
    """Identify a clone endpoint independently of transport and .git suffix."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url or any(ord(char) < 32 or char.isspace() for char in url):
        return None

    port: int | None = None
    try:
        if "://" not in url:
            match = _SCP_CLONE_URL_RE.fullmatch(url)
            if not match:
                return None
            host = match.group("host")
            path = match.group("path")
        else:
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in _DEFAULT_GIT_PORTS or not parsed.hostname:
                return None
            host = parsed.hostname
            path = parsed.path
            port = parsed.port
            if port == _DEFAULT_GIT_PORTS[parsed.scheme.lower()]:
                port = None
    except ValueError:
        return None

    host = host.lower().rstrip(".")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not path or any(part in ("", ".", "..") for part in path.split("/")):
        return None
    authority = f"{host}:{port}" if port is not None else host
    return f"{authority}/{path}"


async def _resolve_repository(db: AsyncSession, event) -> Repository | None:
    """Prefer a unique provider/URL identity; never guess from an ambiguous name."""
    repositories = (
        await db.execute(
            select(Repository).where(Repository.provider == RepoProvider.GITHUB)
        )
    ).scalars().all()

    canonical_url = _canonical_clone_url(event.repository_url)
    if canonical_url:
        matches = [
            repo for repo in repositories
            if _canonical_clone_url(repo.url) == canonical_url
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None

    full_name = event.repository_full_name.strip()
    if full_name:
        matches = [
            repo for repo in repositories
            if repo.full_name.strip().casefold() == full_name.casefold()
        ]
        if len(matches) == 1:
            return matches[0]
    return None


async def _finish_delivery(
    db: AsyncSession,
    delivery: WebhookEvent,
    status: str,
    error: str | None = None,
) -> None:
    delivery.status = status
    delivery.error_message = error
    delivery.processed_at = datetime.now(timezone.utc) if status == "processed" else None
    await db.commit()


@router.post("/github", response_model=WebhookResponse)
async def github_webhook(
    request: Request,
    x_github_event: str | None = Header(None),
    x_hub_signature_256: str | None = Header(None),
    x_github_delivery: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Verify, durably record, and enqueue one GitHub delivery."""
    body = await request.body()
    if not verify_github_signature(body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")

    try:
        payload = json.loads(body) if body else {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Webhook body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook body must be a JSON object.")

    payload_hash = hashlib.sha256(body).hexdigest()
    try:
        delivery_id = _delivery_id(x_github_delivery, payload_hash)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    delivery = WebhookEvent(
        provider="github",
        delivery_id=delivery_id,
        event_type=(x_github_event or "")[:128],
        payload_hash=payload_hash,
        status="received",
    )
    db.add(delivery)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        delivery = (
            await db.execute(
                select(WebhookEvent).where(
                    WebhookEvent.provider == "github",
                    WebhookEvent.delivery_id == delivery_id,
                )
            )
        ).scalar_one()
        if delivery.status == "processed":
            return WebhookResponse(
                accepted=True,
                message="Event already processed.",
                event_type=x_github_event,
            )

    event = parse_github_event({"X-GitHub-Event": x_github_event or ""}, payload)
    if event is None:
        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(
            accepted=False,
            message="Event type not supported.",
            event_type=x_github_event,
        )

    if event.event_type == "ping":
        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(accepted=True, message="Ping received.", event_type="ping")

    delivery.event_type = event.event_type
    repo = await _resolve_repository(db, event)
    if not repo:
        # Leave the durable delivery retryable. A later redelivery with the same
        # ID will resolve again after the repository is connected or corrected.
        await _finish_delivery(
            db, delivery, "pending", "No connected repository matches this delivery."
        )
        logger.info("webhook_repo_not_found", event_type=event.event_type)
        return WebhookResponse(
            accepted=False,
            message="Repository is not available for this delivery.",
            event_type=event.event_type,
        )

    delivery.repository_id = repo.id
    await db.commit()

    if event.event_type == "pull_request" and event.head_sha and event.base_sha:
        if (
            not event.pr_number
            or not _SHA_RE.fullmatch(event.head_sha)
            or not _SHA_RE.fullmatch(event.base_sha)
        ):
            await _finish_delivery(db, delivery, "failed", "Pull request webhook has invalid scope data.")
            raise HTTPException(status_code=400, detail="Pull request webhook has invalid scope data.")

        pr = (
            await db.execute(
                select(PullRequest).where(
                    PullRequest.repository_id == repo.id,
                    PullRequest.pr_number == event.pr_number,
                )
            )
        ).scalar_one_or_none()
        if pr:
            pr.title = event.pr_title or pr.title
            pr.author = event.pr_author or pr.author
            pr.body = event.pr_body
            pr.base_sha = event.base_sha
            pr.head_sha = event.head_sha
            pr.base_branch = event.base_branch or pr.base_branch
            pr.head_branch = event.head_branch or pr.head_branch
            pr.state = "closed" if event.action == "closed" else "open"
        else:
            pr = PullRequest(
                repository_id=repo.id,
                pr_number=event.pr_number,
                title=event.pr_title or "",
                author=event.pr_author,
                body=event.pr_body,
                base_sha=event.base_sha,
                head_sha=event.head_sha,
                base_branch=event.base_branch or "",
                head_branch=event.head_branch or "",
                state="open",
            )
            db.add(pr)
        await db.commit()

        try:
            await create_and_enqueue_job(
                repository_id=repo.id,
                job_type="pr_analysis",
                pr_id=pr.id,
                base_sha=event.base_sha,
                head_sha=event.head_sha,
                pr_info={
                    "pr_number": event.pr_number,
                    "pr_title": event.pr_title,
                    "pr_author": event.pr_author,
                    "pr_body": event.pr_body,
                    "base_branch": event.base_branch,
                    "head_branch": event.head_branch,
                },
                idempotency_key=(
                    f"webhook:github:{repo.id}:pr:{event.pr_number}:"
                    f"{event.action}:{event.head_sha}"
                ),
            )
        except Exception as exc:
            await _finish_delivery(db, delivery, "failed", str(exc)[:1000])
            logger.error("webhook_enqueue_failed", delivery_id=delivery_id, error=str(exc))
            raise HTTPException(status_code=503, detail="Webhook job could not be queued.") from exc

        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(
            accepted=True,
            message=f"PR analysis started for PR #{event.pr_number}.",
            event_type=event.event_type,
        )

    if event.event_type == "push" and event.commit_sha:
        branch = _branch_from_ref(event.ref)
        if not branch:
            await _finish_delivery(db, delivery, "failed", "Push webhook has no valid branch ref.")
            raise HTTPException(status_code=400, detail="Push webhook has no valid branch ref.")
        if not _SHA_RE.fullmatch(event.commit_sha):
            await _finish_delivery(db, delivery, "failed", "Push webhook has an invalid commit SHA.")
            raise HTTPException(status_code=400, detail="Push webhook has an invalid commit SHA.")
        if set(event.commit_sha) == {"0"}:
            await _finish_delivery(db, delivery, "processed")
            return WebhookResponse(
                accepted=True,
                message="Branch deletion recorded; the next sync will reconcile it.",
                event_type=event.event_type,
            )

        previous = (
            await db.execute(
                select(Branch.head_commit_sha).where(
                    Branch.repository_id == repo.id,
                    Branch.name == branch,
                )
            )
        ).scalar_one_or_none()
        try:
            await create_and_enqueue_job(
                repository_id=repo.id,
                job_type="incremental_index",
                commit_sha=event.commit_sha,
                branch_name=branch,
                previous_head_sha=previous,
                idempotency_key=(
                    f"webhook:github:{repo.id}:push:{branch}:"
                    f"{event.commit_sha}:{ANALYZER_VERSION}"
                ),
            )
        except Exception as exc:
            await _finish_delivery(db, delivery, "failed", str(exc)[:1000])
            logger.error("webhook_enqueue_failed", delivery_id=delivery_id, error=str(exc))
            raise HTTPException(status_code=503, detail="Webhook job could not be queued.") from exc

        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(
            accepted=True,
            message="Incremental indexing started for new commit.",
            event_type=event.event_type,
        )

    await _finish_delivery(db, delivery, "processed")
    return WebhookResponse(
        accepted=False,
        message="Event type requires no action.",
        event_type=event.event_type,
    )
