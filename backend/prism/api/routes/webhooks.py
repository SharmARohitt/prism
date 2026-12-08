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

from prism.config import get_settings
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
        raise ValueError("Invalid webhook delivery ID")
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


async def _resolve_repository(
    db: AsyncSession,
    event,
    provider: RepoProvider = RepoProvider.GITHUB,
    connection_id: str | None = None,
) -> Repository | None:
    """Prefer a unique provider/URL identity; never guess from an ambiguous name."""
    query = select(Repository).where(Repository.provider == provider)
    if connection_id:
        query = query.where(
            (Repository.provider_connection_id == connection_id)
            | (Repository.provider_connection_id.is_(None))
        )
    repositories = (await db.execute(query)).scalars().all()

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


async def _process_normalized_events(
    db: AsyncSession,
    delivery: WebhookEvent,
    delivery_id: str,
    provider: RepoProvider,
    events: list,
    connection_id: str | None = None,
) -> WebhookResponse:
    """Resolve and enqueue normalized provider events through shared PRISM jobs."""
    if not events:
        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(
            accepted=False,
            message="Event type not supported.",
            event_type=delivery.event_type,
        )
    if events[0].event_type == "ping":
        await _finish_delivery(db, delivery, "processed")
        return WebhookResponse(accepted=True, message="Ping received.", event_type="ping")

    last_message = "Event type requires no action."
    did_action = False
    for event in events:
        delivery.event_type = event.event_type[:128]
        repo = await _resolve_repository(db, event, provider, connection_id)
        if not repo:
            await _finish_delivery(
                db, delivery, "pending",
                "No connected repository matches this delivery.",
            )
            logger.info("webhook_repo_not_found", event_type=event.event_type)
            return WebhookResponse(
                accepted=False,
                message="Repository is not available for this delivery.",
                event_type=event.event_type,
            )

        delivery.repository_id = repo.id
        await db.commit()

        if event.event_type == "pull_request":
            if not event.pr_number:
                await _finish_delivery(
                    db, delivery, "failed", "Pull request webhook has no valid number."
                )
                raise HTTPException(status_code=400, detail="Pull request webhook has no valid number.")
            if event.action in ("closed", "merged"):
                pr = (
                    await db.execute(
                        select(PullRequest).where(
                            PullRequest.repository_id == repo.id,
                            PullRequest.pr_number == event.pr_number,
                        )
                    )
                ).scalar_one_or_none()
                if pr:
                    pr.state = "merged" if event.action == "merged" else "closed"
                    await db.commit()
                last_message = f"Pull request #{event.pr_number} state updated."
                did_action = True
                continue
            if (
                not event.head_sha
                or not event.base_sha
                or not _SHA_RE.fullmatch(event.head_sha)
                or not _SHA_RE.fullmatch(event.base_sha)
            ):
                await _finish_delivery(
                    db, delivery, "failed",
                    "Pull request webhook has invalid scope data.",
                )
                raise HTTPException(
                    status_code=400,
                    detail="Pull request webhook has invalid scope data.",
                )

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
                pr.state = "open"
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
                        f"webhook:{provider.value}:{repo.id}:pr:{event.pr_number}:"
                        f"{event.action}:{event.head_sha}"
                    ),
                )
            except Exception as exc:
                await _finish_delivery(db, delivery, "failed", str(exc)[:1000])
                logger.error("webhook_enqueue_failed", delivery_id=delivery_id, error=str(exc))
                raise HTTPException(status_code=503, detail="Webhook job could not be queued.") from exc
            last_message = f"PR analysis started for PR #{event.pr_number}."
            did_action = True
            continue

        if event.event_type == "push" and event.commit_sha:
            branch = _branch_from_ref(event.ref)
            if not branch:
                await _finish_delivery(
                    db, delivery, "failed", "Push webhook has no valid branch ref."
                )
                raise HTTPException(status_code=400, detail="Push webhook has no valid branch ref.")
            if not _SHA_RE.fullmatch(event.commit_sha):
                await _finish_delivery(
                    db, delivery, "failed", "Push webhook has an invalid commit SHA."
                )
                raise HTTPException(status_code=400, detail="Push webhook has an invalid commit SHA.")
            if set(event.commit_sha) == {"0"}:
                last_message = "Branch deletion recorded; the next sync will reconcile it."
                did_action = True
                continue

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
                        f"webhook:{provider.value}:{repo.id}:push:{branch}:"
                        f"{event.commit_sha}:{ANALYZER_VERSION}"
                    ),
                )
            except Exception as exc:
                await _finish_delivery(db, delivery, "failed", str(exc)[:1000])
                logger.error("webhook_enqueue_failed", delivery_id=delivery_id, error=str(exc))
                raise HTTPException(status_code=503, detail="Webhook job could not be queued.") from exc
            last_message = "Incremental indexing started for new commit."
            did_action = True

    await _finish_delivery(db, delivery, "processed")
    return WebhookResponse(
        accepted=did_action,
        message=last_message,
        event_type=events[0].event_type,
    )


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
    return await _process_normalized_events(
        db,
        delivery,
        delivery_id,
        RepoProvider.GITHUB,
        [event] if event else [],
    )


@router.post("/bitbucket-cloud", response_model=WebhookResponse)
async def bitbucket_cloud_webhook(
    request: Request,
    x_event_key: str | None = Header(None, alias="X-Event-Key"),
    x_hub_signature: str | None = Header(None, alias="X-Hub-Signature"),
    x_request_uuid: str | None = Header(None, alias="X-Request-UUID"),
    db: AsyncSession = Depends(get_db),
):
    """Verify and queue a Bitbucket Cloud webhook delivery."""
    from prism.integrations.bitbucket_webhooks import (
        parse_bitbucket_events,
        verify_bitbucket_signature,
    )

    settings = get_settings()
    if not settings.bitbucket_cloud_webhook_secret:
        raise HTTPException(status_code=503, detail="Bitbucket Cloud webhook secret is not configured.")
    body = await request.body()
    if not verify_bitbucket_signature(
        body, x_hub_signature, settings.bitbucket_cloud_webhook_secret
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")
    try:
        payload = json.loads(body) if body else {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Webhook body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook body must be a JSON object.")

    payload_hash = hashlib.sha256(body).hexdigest()
    delivery_id = _delivery_id(x_request_uuid, payload_hash)
    delivery = WebhookEvent(
        provider="bitbucket-cloud",
        delivery_id=delivery_id,
        event_type=(x_event_key or "")[:128],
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
                    WebhookEvent.provider == "bitbucket-cloud",
                    WebhookEvent.delivery_id == delivery_id,
                )
            )
        ).scalar_one()
        if delivery.status == "processed":
            return WebhookResponse(
                accepted=True, message="Event already processed.", event_type=x_event_key
            )

    events = parse_bitbucket_events(x_event_key or "", payload)
    return await _process_normalized_events(
        db, delivery, delivery_id, RepoProvider.BITBUCKET, events, "bitbucket-cloud"
    )


@router.post("/bitbucket-data-center/{instance_id}", response_model=WebhookResponse)
async def bitbucket_data_center_webhook(
    instance_id: str,
    request: Request,
    x_event_key: str | None = Header(None, alias="X-Event-Key"),
    x_hub_signature: str | None = Header(None, alias="X-Hub-Signature"),
    x_request_id: str | None = Header(None, alias="X-Request-Id"),
    db: AsyncSession = Depends(get_db),
):
    """Verify and queue a configured Data Center webhook delivery."""
    from prism.integrations.bitbucket_webhooks import (
        parse_bitbucket_events,
        verify_bitbucket_signature,
    )

    instances = get_settings().bitbucket_data_center_instances
    instance = next((item for item in instances if item.id == instance_id), None)
    if not instance:
        raise HTTPException(status_code=404, detail="Bitbucket Data Center instance not found.")
    if not instance.webhook_secret:
        raise HTTPException(status_code=503, detail="Bitbucket Data Center webhook secret is not configured.")
    body = await request.body()
    if not verify_bitbucket_signature(body, x_hub_signature, instance.webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")
    try:
        payload = json.loads(body) if body else {}
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Webhook body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook body must be a JSON object.")

    payload_hash = hashlib.sha256(body).hexdigest()
    delivery_id = _delivery_id(x_request_id, payload_hash)
    instance_key = hashlib.sha256(instance.id.encode()).hexdigest()[:16]
    provider_key = f"bbdc-{instance_key}"
    delivery = WebhookEvent(
        provider=provider_key,
        delivery_id=delivery_id,
        event_type=(x_event_key or "")[:128],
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
                    WebhookEvent.provider == provider_key,
                    WebhookEvent.delivery_id == delivery_id,
                )
            )
        ).scalar_one()
        if delivery.status == "processed":
            return WebhookResponse(
                accepted=True, message="Event already processed.", event_type=x_event_key
            )

    events = parse_bitbucket_events(x_event_key or "", payload, instance=instance)
    return await _process_normalized_events(
        db,
        delivery,
        delivery_id,
        RepoProvider.BITBUCKET,
        events,
        instance.id,
    )
