"""Normalized Bitbucket Cloud and Data Center REST clients."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from prism.config import BitbucketDataCenterInstance, Settings, get_settings
from prism.integrations.bitbucket_config import (
    bitbucket_repository_coordinates,
    match_data_center_instance,
)
from prism.logging_config import get_logger

logger = get_logger("prism.bitbucket")

_oauth_cache: dict[str, tuple[str, float]] = {}
_oauth_cache_lock = threading.Lock()


@dataclass(frozen=True)
class RepositoryMetadata:
    full_name: str
    name: str
    external_id: str | None
    description: str | None
    default_branch: str
    language: str | None
    is_private: bool


@dataclass(frozen=True)
class BranchMetadata:
    name: str
    sha: str
    is_default: bool
    protected: bool = False


@dataclass(frozen=True)
class PullRequestMetadata:
    number: int
    title: str
    state: str
    merged: bool
    merged_at: str | None
    merge_commit_sha: str | None
    author: str | None
    base_branch: str
    head_branch: str
    base_sha: str
    head_sha: str
    additions: int
    deletions: int
    changed_files: int
    body: str | None
    html_url: str
    draft: bool
    mergeable: bool | None
    review_state: str | None = None
    version: int | None = None


@dataclass(frozen=True)
class ActionResult:
    success: bool
    message: str
    html_url: str | None = None
    merge_commit_sha: str | None = None


class BitbucketAsyncOperation(RuntimeError):
    """A provider accepted an action but has not confirmed completion."""


class BitbucketClient:
    """Small normalized API surface shared by the Cloud and DC adapters."""

    is_configured = False

    async def get_repository(self, full_name: str) -> RepositoryMetadata | None:
        raise NotImplementedError

    async def list_branches(self, full_name: str) -> list[BranchMetadata]:
        raise NotImplementedError

    async def list_prs(self, full_name: str, state: str = "all", per_page: int = 50):
        raise NotImplementedError

    async def get_pr(self, full_name: str, number: int) -> PullRequestMetadata | None:
        raise NotImplementedError

    async def approve_pr(
        self,
        full_name: str,
        number: int,
        body: str = "",
        commit_id: str | None = None,
    ) -> ActionResult:
        raise NotImplementedError

    async def merge_pr(
        self,
        full_name: str,
        number: int,
        *,
        commit_title: str | None = None,
        commit_message: str | None = None,
        merge_method: str = "squash",
        expected_head_sha: str | None = None,
    ) -> ActionResult:
        raise NotImplementedError


class BitbucketCloudClient(BitbucketClient):
    API_BASE = "https://api.bitbucket.org/2.0"
    OAUTH_TOKEN_URL = "https://bitbucket.org/site/oauth2/access_token"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings or get_settings()
        self._transport = transport
        self._oauth_lock = asyncio.Lock()
        self._access_token = self.settings.bitbucket_cloud_access_token
        self._api_token = self.settings.bitbucket_cloud_api_token
        self._username = self.settings.bitbucket_cloud_username
        self._client_id = self.settings.bitbucket_cloud_oauth_client_id
        self._client_secret = self.settings.bitbucket_cloud_oauth_client_secret
        self._default_branches: dict[str, str] = {}
        self.is_configured = bool(
            self._access_token
            or (self._api_token and self._username)
            or (self._client_id and self._client_secret)
        )

    async def _oauth_access_token(self) -> str:
        cache_key = hashlib.sha256(
            f"{self._client_id}\0{self._client_secret}".encode()
        ).hexdigest()
        now = time.monotonic()
        with _oauth_cache_lock:
            cached = _oauth_cache.get(cache_key)
            if cached and cached[1] > now:
                return cached[0]

        async with self._oauth_lock:
            now = time.monotonic()
            with _oauth_cache_lock:
                cached = _oauth_cache.get(cache_key)
                if cached and cached[1] > now:
                    return cached[0]
            async with httpx.AsyncClient(
                timeout=15.0,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self.OAUTH_TOKEN_URL,
                    auth=(self._client_id, self._client_secret),
                    data={"grant_type": "client_credentials"},
                )
                response.raise_for_status()
                data = response.json()
            token = data.get("access_token")
            if not isinstance(token, str) or not token:
                raise RuntimeError("Bitbucket OAuth response did not contain an access token.")
            expires_in = data.get("expires_in", 3600)
            if not isinstance(expires_in, (int, float)) or expires_in <= 0:
                raise RuntimeError("Bitbucket OAuth response had an invalid expiry.")
            with _oauth_cache_lock:
                _oauth_cache[cache_key] = (token, time.monotonic() + max(1, expires_in - 60))
            return token

    async def _headers(self) -> dict[str, str]:
        if self._client_id and self._client_secret:
            token = await self._oauth_access_token()
            authorization = f"Bearer {token}"
        elif self._access_token:
            authorization = f"Bearer {self._access_token}"
        elif self._api_token and self._username:
            encoded = base64.b64encode(
                f"{self._username}:{self._api_token}".encode()
            ).decode("ascii")
            authorization = f"Basic {encoded}"
        else:
            return {"Accept": "application/json"}
        return {"Authorization": authorization, "Accept": "application/json"}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not path.startswith("/"):
            raise ValueError("Bitbucket API paths must be relative to the configured API origin.")
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            response = await client.request(
                method,
                f"{self.API_BASE}{path}",
                headers=await self._headers(),
                params=params,
                json=json_body,
            )
            if response.status_code == 202:
                raise BitbucketAsyncOperation(
                    response.headers.get("Location", "merge-status-pending")
                )
            response.raise_for_status()
            payload = response.json() if response.content else {}
        if not isinstance(payload, dict):
            raise RuntimeError("Bitbucket Cloud returned an unexpected response.")
        return payload

    @staticmethod
    def _repo_path(full_name: str) -> str:
        parts = full_name.split("/", 1)
        if len(parts) != 2 or not all(parts):
            raise ValueError("Bitbucket Cloud repositories must use workspace/repository names.")
        return "/repositories/" + "/".join(quote(part, safe="") for part in parts)

    async def _pages(self, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        values: list[dict[str, Any]] = []
        query = dict(params or {})
        query["pagelen"] = 100
        for _ in range(20):
            payload = await self._request("GET", path, params=query)
            page_values = payload.get("values", [])
            if not isinstance(page_values, list):
                raise RuntimeError("Bitbucket Cloud returned an invalid page.")
            values.extend(item for item in page_values if isinstance(item, dict))
            next_url = payload.get("next")
            if not next_url:
                return values
            parsed = urlsplit(next_url)
            if (
                parsed.scheme != "https"
                or parsed.hostname != "api.bitbucket.org"
                or parsed.port not in (None, 443)
                or not parsed.path.startswith("/2.0/")
            ):
                raise RuntimeError("Bitbucket Cloud returned an unsafe pagination URL.")
            path = parsed.path[len("/2.0"):]
            query = httpx.QueryParams(parsed.query)
        raise RuntimeError("Bitbucket Cloud pagination exceeded its safety limit.")

    async def get_repository(self, full_name: str) -> RepositoryMetadata | None:
        try:
            data = await self._request("GET", self._repo_path(full_name))
            mainbranch = data.get("mainbranch") or {}
            default_branch = mainbranch.get("name") or "main"
            self._default_branches[full_name] = default_branch
            return RepositoryMetadata(
                full_name=full_name,
                name=data.get("name") or full_name.rsplit("/", 1)[-1],
                external_id=str(data["uuid"]) if data.get("uuid") else None,
                description=data.get("description"),
                default_branch=default_branch,
                language=data.get("language"),
                is_private=bool(data.get("is_private", False)),
            )
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_cloud_repository_fetch_failed", status=getattr(
                getattr(exc, "response", None), "status_code", None
            ))
            return None

    async def list_branches(self, full_name: str) -> list[BranchMetadata]:
        try:
            repo = self._repo_path(full_name)
            default_branch = self._default_branches.get(full_name)
            if default_branch is None:
                metadata = await self._request("GET", repo)
                default_branch = (
                    (metadata.get("mainbranch") or {}).get("name") or "main"
                )
                self._default_branches[full_name] = default_branch
            items = await self._pages(f"{repo}/refs/branches", {"sort": "name"})
            return [
                BranchMetadata(
                    name=item.get("name", ""),
                    sha=(item.get("target") or {}).get("hash", ""),
                    is_default=item.get("name") == default_branch,
                )
                for item in items
                if item.get("name")
            ]
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_cloud_branch_fetch_failed", status=getattr(
                getattr(exc, "response", None), "status_code", None
            ))
            return []

    @staticmethod
    def _normalize_pr(data: dict[str, Any]) -> PullRequestMetadata:
        source = data.get("source") or {}
        destination = data.get("destination") or {}
        destination_repository = destination.get("repository") or {}
        state = str(data.get("state", "OPEN")).upper()
        merged = state == "MERGED"
        author = data.get("author") or {}
        return PullRequestMetadata(
            number=int(data["id"]),
            title=str(data.get("title") or ""),
            state="closed" if merged or state in ("DECLINED", "SUPERSEDED") else "open",
            merged=merged,
            merged_at=data.get("updated_on") if merged else None,
            merge_commit_sha=(data.get("merge_commit") or {}).get("hash"),
            author=(author.get("display_name") or author.get("nickname")),
            base_branch=(destination.get("branch") or {}).get("name", ""),
            head_branch=(source.get("branch") or {}).get("name", ""),
            base_sha=(destination.get("commit") or {}).get("hash", ""),
            head_sha=(source.get("commit") or {}).get("hash", ""),
            additions=0,
            deletions=0,
            changed_files=0,
            body=((data.get("summary") or {}).get("raw")),
            html_url=((data.get("links") or {}).get("html") or {}).get(
                "href",
                f"https://bitbucket.org/{destination_repository.get('full_name', '')}"
                f"/pull-requests/{data.get('id')}",
            ),
            draft=bool(data.get("draft", False)),
            mergeable=None,
            version=data.get("version") if isinstance(data.get("version"), int) else None,
        )

    async def list_prs(
        self,
        full_name: str,
        state: str = "all",
        per_page: int = 50,
    ) -> list[PullRequestMetadata]:
        try:
            states = (
                ["OPEN", "MERGED", "DECLINED", "SUPERSEDED"]
                if state == "all"
                else [state.upper()]
            )
            data = await self._pages(
                f"{self._repo_path(full_name)}/pullrequests",
                {"state": states, "sort": "-updated_on"},
            )
            return [self._normalize_pr(item) for item in data[:per_page]]
        except (httpx.HTTPError, ValueError, RuntimeError, KeyError) as exc:
            logger.warning("bitbucket_cloud_pr_list_failed", status=getattr(
                getattr(exc, "response", None), "status_code", None
            ))
            return []

    async def get_pr(self, full_name: str, number: int) -> PullRequestMetadata | None:
        try:
            data = await self._request(
                "GET", f"{self._repo_path(full_name)}/pullrequests/{number}"
            )
            return self._normalize_pr(data)
        except (httpx.HTTPError, ValueError, RuntimeError, KeyError) as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) != 404:
                logger.warning("bitbucket_cloud_pr_fetch_failed", status=getattr(
                    getattr(exc, "response", None), "status_code", None
                ))
            return None

    async def approve_pr(
        self,
        full_name: str,
        number: int,
        body: str = "",
        commit_id: str | None = None,
    ) -> ActionResult:
        if not self.is_configured:
            return ActionResult(False, "Bitbucket Cloud credentials are not configured.")
        try:
            await self._request(
                "POST", f"{self._repo_path(full_name)}/pullrequests/{number}/approve"
            )
            if body:
                try:
                    await self._request(
                        "POST",
                        f"{self._repo_path(full_name)}/pullrequests/{number}/comments",
                        json_body={"content": {"raw": body}},
                    )
                except (httpx.HTTPError, ValueError, RuntimeError):
                    return ActionResult(
                        True,
                        f"Bitbucket pull request #{number} approved; the review comment could not be posted.",
                        f"https://bitbucket.org/{full_name}/pull-requests/{number}",
                    )
            return ActionResult(
                True,
                f"Bitbucket pull request #{number} approved.",
                f"https://bitbucket.org/{full_name}/pull-requests/{number}",
            )
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_cloud_approve_failed", status=getattr(
                getattr(exc, "response", None), "status_code", None
            ))
            return ActionResult(False, "Bitbucket Cloud could not approve this pull request.")

    async def merge_pr(
        self,
        full_name: str,
        number: int,
        *,
        commit_title: str | None = None,
        commit_message: str | None = None,
        merge_method: str = "squash",
        expected_head_sha: str | None = None,
    ) -> ActionResult:
        if not self.is_configured:
            return ActionResult(False, "Bitbucket Cloud credentials are not configured.")
        return ActionResult(
            False,
            "PRISM cannot safely merge this Bitbucket Cloud pull request because the Cloud API "
            "does not accept an expected-head precondition. Merge it in Bitbucket after review.",
        )


class BitbucketDataCenterClient(BitbucketClient):
    API_PATH = "/rest/api/1.0"

    def __init__(
        self,
        instance: BitbucketDataCenterInstance,
        project: str,
        repository: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.instance = instance
        self.project = project
        self.repository = repository
        self._transport = transport
        self._default_branch = "main"
        self.is_configured = bool(instance.access_token)

    def _path(self, suffix: str) -> str:
        return (
            f"{self.API_PATH}/projects/{quote(self.project, safe='')}"
            f"/repos/{quote(self.repository, safe='')}{suffix}"
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not path.startswith(self.API_PATH + "/"):
            raise ValueError("Bitbucket Data Center API path is invalid.")
        if self._transport is None:
            from prism.core.security import prepare_git_connection

            prepare_git_connection(self.instance.base_url)
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as client:
            response = await client.request(
                method,
                f"{self.instance.base_url}{path}",
                headers={
                    "Authorization": f"Bearer {self.instance.access_token}",
                    "Accept": "application/json",
                },
                params=params,
                json=json_body,
            )
            if response.status_code == 202:
                raise BitbucketAsyncOperation(
                    response.headers.get("Location", "merge-status-pending")
                )
            response.raise_for_status()
            payload = response.json() if response.content else {}
        if not isinstance(payload, dict):
            raise RuntimeError("Bitbucket Data Center returned an unexpected response.")
        return payload

    async def get_repository(self, full_name: str) -> RepositoryMetadata | None:
        if not self.is_configured:
            return None
        try:
            data = await self._request(
                "GET", self._path(""), params={"withLinks": "true"}
            )
            default_ref = (data.get("defaultBranch") or {}).get("displayId") or "main"
            self._default_branch = default_ref
            return RepositoryMetadata(
                full_name=full_name,
                name=data.get("name") or self.repository,
                external_id=str(data["id"]) if data.get("id") is not None else None,
                description=data.get("description"),
                default_branch=default_ref,
                language=None,
                is_private=bool(data.get("project", {}).get("public") is False),
            )
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_dc_repository_fetch_failed", instance=self.instance.id,
                           status=getattr(getattr(exc, "response", None), "status_code", None))
            return None

    async def list_branches(self, full_name: str) -> list[BranchMetadata]:
        if not self.is_configured:
            return []
        try:
            results: list[BranchMetadata] = []
            start = 0
            default_branch = self._default_branch
            for _ in range(20):
                page = await self._request(
                    "GET", self._path("/branches"),
                    params={"start": start, "limit": 100},
                )
                values = page.get("values", [])
                if not isinstance(values, list):
                    raise RuntimeError("Bitbucket Data Center returned an invalid branch page.")
                results.extend(
                    BranchMetadata(
                        name=str(item.get("displayId") or ""),
                        sha=str(item.get("latestCommit") or ""),
                        is_default=(item.get("displayId") == default_branch),
                    )
                    for item in values if isinstance(item, dict) and item.get("displayId")
                )
                if page.get("isLastPage", True):
                    return results
                next_start = page.get("nextPageStart")
                if not isinstance(next_start, int) or next_start <= start:
                    raise RuntimeError("Bitbucket Data Center returned invalid pagination.")
                start = next_start
            raise RuntimeError("Bitbucket Data Center pagination exceeded its safety limit.")
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_dc_branch_fetch_failed", instance=self.instance.id,
                           status=getattr(getattr(exc, "response", None), "status_code", None))
            return []

    @staticmethod
    def _normalize_pr(data: dict[str, Any]) -> PullRequestMetadata:
        from_ref = data.get("fromRef") or {}
        to_ref = data.get("toRef") or {}
        author = (data.get("author") or {}).get("user") or {}
        state = str(data.get("state", "OPEN")).upper()
        merged = state == "MERGED"
        links = (data.get("links") or {}).get("self") or []
        html_url = (
            links[0].get("href", "") if isinstance(links, list) and links else ""
        )
        return PullRequestMetadata(
            number=int(data["id"]),
            title=str(data.get("title") or ""),
            state="closed" if state in ("MERGED", "DECLINED") else "open",
            merged=merged,
            merged_at=None,
            merge_commit_sha=(data.get("properties") or {}).get("mergeCommit", {}).get("id"),
            author=author.get("displayName"),
            base_branch=(to_ref.get("displayId") or ""),
            head_branch=(from_ref.get("displayId") or ""),
            base_sha=(to_ref.get("latestCommit") or ""),
            head_sha=(from_ref.get("latestCommit") or ""),
            additions=0,
            deletions=0,
            changed_files=0,
            body=data.get("description"),
            html_url=html_url,
            draft=bool(data.get("draft", False)),
            mergeable=None,
            version=data.get("version") if isinstance(data.get("version"), int) else None,
        )

    async def list_prs(
        self,
        full_name: str,
        state: str = "all",
        per_page: int = 50,
    ) -> list[PullRequestMetadata]:
        if not self.is_configured:
            return []
        try:
            states = ["ALL"] if state == "all" else [state.upper()]
            start = 0
            result: list[PullRequestMetadata] = []
            for _ in range(20):
                page = await self._request(
                    "GET", self._path("/pull-requests"),
                    params={"state": states[0], "start": start, "limit": min(100, per_page)},
                )
                values = page.get("values", [])
                if not isinstance(values, list):
                    raise RuntimeError("Bitbucket Data Center returned an invalid pull request page.")
                result.extend(
                    self._normalize_pr(item) for item in values
                    if isinstance(item, dict) and item.get("id") is not None
                )
                if page.get("isLastPage", True) or len(result) >= per_page:
                    return result[:per_page]
                next_start = page.get("nextPageStart")
                if not isinstance(next_start, int) or next_start <= start:
                    raise RuntimeError("Bitbucket Data Center returned invalid pagination.")
                start = next_start
            raise RuntimeError("Bitbucket Data Center pagination exceeded its safety limit.")
        except (httpx.HTTPError, ValueError, RuntimeError, KeyError) as exc:
            logger.warning("bitbucket_dc_pr_list_failed", instance=self.instance.id,
                           status=getattr(getattr(exc, "response", None), "status_code", None))
            return []

    async def get_pr(self, full_name: str, number: int) -> PullRequestMetadata | None:
        if not self.is_configured:
            return None
        try:
            data = await self._request("GET", self._path(f"/pull-requests/{number}"))
            return self._normalize_pr(data)
        except (httpx.HTTPError, ValueError, RuntimeError, KeyError) as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) != 404:
                logger.warning("bitbucket_dc_pr_fetch_failed", instance=self.instance.id,
                               status=getattr(getattr(exc, "response", None), "status_code", None))
            return None

    async def approve_pr(
        self,
        full_name: str,
        number: int,
        body: str = "",
        commit_id: str | None = None,
    ) -> ActionResult:
        if not self.is_configured:
            return ActionResult(False, "Bitbucket Data Center credentials are not configured.")
        try:
            await self._request(
                "POST", self._path(f"/pull-requests/{number}/approve")
            )
            return ActionResult(True, f"Bitbucket pull request #{number} approved.")
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_dc_approve_failed", instance=self.instance.id,
                           status=getattr(getattr(exc, "response", None), "status_code", None))
            return ActionResult(False, "Bitbucket Data Center could not approve this pull request.")

    async def merge_pr(
        self,
        full_name: str,
        number: int,
        *,
        commit_title: str | None = None,
        commit_message: str | None = None,
        merge_method: str = "squash",
        expected_head_sha: str | None = None,
    ) -> ActionResult:
        if not self.is_configured:
            return ActionResult(False, "Bitbucket Data Center credentials are not configured.")
        current = await self.get_pr(full_name, number)
        if not current or current.state != "open":
            return ActionResult(False, "The live Bitbucket pull request is unavailable or closed.")
        if expected_head_sha and current.head_sha.lower() != expected_head_sha.lower():
            return ActionResult(False, "The pull request changed after PRISM analysis.")
        if current.version is None:
            return ActionResult(False, "Cannot safely merge: Data Center did not provide a pull request version.")
        strategy = {
            "merge": "no-ff",
            "squash": "squash",
            "rebase": "rebase",
        }.get(merge_method)
        if not strategy:
            return ActionResult(False, "Unsupported Bitbucket merge strategy.")
        try:
            data = await self._request(
                "POST",
                self._path(f"/pull-requests/{number}/merge"),
                params={"version": current.version},
                json_body={"strategyId": strategy},
            )
            return ActionResult(
                True,
                f"Bitbucket pull request #{number} merged.",
                merge_commit_sha=(data.get("properties") or {}).get("mergeCommit", {}).get("id"),
            )
        except BitbucketAsyncOperation:
            return ActionResult(
                False,
                "Bitbucket Data Center accepted the merge asynchronously; completion has not been confirmed.",
            )
        except (httpx.HTTPError, ValueError, RuntimeError) as exc:
            logger.warning("bitbucket_dc_merge_failed", instance=self.instance.id,
                           status=getattr(getattr(exc, "response", None), "status_code", None))
            return ActionResult(False, "Bitbucket Data Center could not merge this pull request.")


def get_bitbucket_client(
    url: str,
    full_name: str,
    settings: Settings | None = None,
) -> BitbucketClient:
    """Select the client from a recognized Cloud origin or configured DC instance."""
    settings = settings or get_settings()
    parsed = urlsplit(url)
    if parsed.hostname and parsed.hostname.casefold().rstrip(".") == "bitbucket.org":
        return BitbucketCloudClient(settings)
    instance = match_data_center_instance(url, settings)
    if instance is None:
        return BitbucketClient()
    coordinates = bitbucket_repository_coordinates(url, instance)
    if not coordinates:
        coordinates = tuple(full_name.split("/", 1)) if "/" in full_name else None
    if not coordinates:
        raise ValueError("Bitbucket Data Center repository identity is invalid.")
    return BitbucketDataCenterClient(instance, *coordinates)


def cloud_oauth_access_token_sync(settings: Settings | None = None) -> str:
    """Fetch/cache an OAuth client-credentials token for Git HTTPS operations."""
    settings = settings or get_settings()
    client_id = settings.bitbucket_cloud_oauth_client_id
    client_secret = settings.bitbucket_cloud_oauth_client_secret
    cache_key = hashlib.sha256(f"{client_id}\0{client_secret}".encode()).hexdigest()
    now = time.monotonic()
    with _oauth_cache_lock:
        cached = _oauth_cache.get(cache_key)
        if cached and cached[1] > now:
            return cached[0]
    with httpx.Client(timeout=15.0, follow_redirects=False, trust_env=False) as client:
        response = client.post(
            BitbucketCloudClient.OAUTH_TOKEN_URL,
            auth=(client_id, client_secret),
            data={"grant_type": "client_credentials"},
        )
        response.raise_for_status()
        data = response.json()
    token = data.get("access_token")
    expires_in = data.get("expires_in", 3600)
    if not isinstance(token, str) or not token:
        raise RuntimeError("Bitbucket OAuth response did not contain an access token.")
    if not isinstance(expires_in, (int, float)) or expires_in <= 0:
        raise RuntimeError("Bitbucket OAuth response had an invalid expiry.")
    with _oauth_cache_lock:
        _oauth_cache[cache_key] = (token, time.monotonic() + max(1, expires_in - 60))
    return token


def git_authorization_header(url: str, settings: Settings | None = None) -> str | None:
    """Return a Basic credential header only for the configured provider origin."""
    settings = settings or get_settings()
    parsed = urlsplit(url)
    if not parsed.hostname:
        return None

    username: str
    secret: str
    host = parsed.hostname.casefold().rstrip(".")
    if host == "bitbucket.org" and parsed.scheme.lower() == "https":
        if settings.bitbucket_cloud_api_token and settings.bitbucket_cloud_username:
            username = settings.bitbucket_cloud_username
            secret = settings.bitbucket_cloud_api_token
        elif settings.bitbucket_cloud_access_token:
            username = "x-token-auth"
            secret = settings.bitbucket_cloud_access_token
        elif settings.bitbucket_cloud_oauth_client_id and settings.bitbucket_cloud_oauth_client_secret:
            username = "x-token-auth"
            secret = cloud_oauth_access_token_sync(settings)
        else:
            return None
    elif parsed.scheme.lower() == "https":
        instance = match_data_center_instance(url, settings)
        if instance is None or not instance.access_token or not instance.username:
            return None
        username = instance.username
        secret = instance.access_token
    else:
        return None

    if any(char in username + secret for char in "\r\n\x00"):
        raise ValueError("Bitbucket credentials contain invalid control characters.")
    encoded = base64.b64encode(f"{username}:{secret}".encode()).decode("ascii")
    return f"Basic {encoded}"
