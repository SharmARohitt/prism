from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import unquote

import httpx
import pytest

from prism.config import BitbucketDataCenterInstance, Settings
from prism.core.security import prepare_git_connection, validate_repo_url
from prism.api.routes import repositories as repository_routes
from prism.api.routes import webhooks as webhook_routes
from prism.integrations.bitbucket import (
    BranchMetadata,
    BitbucketCloudClient,
    BitbucketDataCenterClient,
    RepositoryMetadata,
    git_authorization_header,
)
from prism.integrations.bitbucket_config import (
    bitbucket_repository_coordinates,
    match_data_center_instance,
)
from prism.integrations.bitbucket_webhooks import (
    parse_bitbucket_events,
    verify_bitbucket_signature,
)
from prism.models import RepoProvider, Repository


@pytest.fixture
def dc_instance():
    return BitbucketDataCenterInstance(
        id="corp",
        base_url="https://bitbucket.corp.local/bitbucket",
        ssh_port=7999,
        username="prism-service",
        access_token="dc-token-secret",
        webhook_secret="dc-webhook-secret",
    )


def test_allowlisted_data_center_url_uses_connection_and_private_network(
    monkeypatch, dc_instance
):
    settings = Settings(
        bitbucket_dc_instances_json=json.dumps([dc_instance.model_dump()])
    )
    monkeypatch.setattr(
        "prism.integrations.bitbucket_config.get_settings", lambda: settings
    )
    monkeypatch.setattr(
        "prism.core.security._resolve_host", lambda hostname, port=None: ["10.20.1.5"]
    )
    url = "https://bitbucket.corp.local/bitbucket/scm/PLAT/api.git"

    validation = validate_repo_url(url)
    target = prepare_git_connection(url)

    assert validation.is_valid
    assert validation.provider == "bitbucket"
    assert validation.full_name == "PLAT/api"
    assert target.addresses == ("10.20.1.5",)
    assert match_data_center_instance(url, settings) == dc_instance
    assert bitbucket_repository_coordinates(url, dc_instance) == ("PLAT", "api")


def test_private_data_center_host_is_not_allowed_without_exact_configuration(
    monkeypatch, dc_instance
):
    settings = Settings(
        bitbucket_dc_instances_json=json.dumps([dc_instance.model_dump()])
    )
    monkeypatch.setattr(
        "prism.integrations.bitbucket_config.get_settings", lambda: settings
    )
    monkeypatch.setattr(
        "prism.core.security._resolve_host", lambda hostname, port=None: ["10.20.1.5"]
    )

    assert not validate_repo_url(
        "https://bitbucket.corp.local/not-the-configured-context/repo"
    ).is_valid
    assert not validate_repo_url("https://other.corp.local/PLAT/api").is_valid


def test_cloud_git_auth_uses_header_not_credentials_in_remote_url():
    settings = Settings(
        bitbucket_cloud_access_token="cloud-token-secret",
        bitbucket_cloud_username="",
    )

    header = git_authorization_header(
        "https://bitbucket.org/workspace/repository.git", settings
    )

    assert header == "Basic eC10b2tlbi1hdXRoOmNsb3VkLXRva2VuLXNlY3JldA=="
    assert "cloud-token-secret" not in header


@pytest.mark.asyncio
async def test_cloud_client_normalizes_repository_and_branches():
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/refs/branches"):
            return httpx.Response(200, json={
                "values": [{
                    "name": "main",
                    "target": {"hash": "a" * 40},
                }]
            })
        return httpx.Response(200, json={
            "uuid": "{repo-uuid}",
            "name": "api",
            "description": "Service",
            "is_private": True,
            "language": "python",
            "mainbranch": {"name": "main"},
        })

    client = BitbucketCloudClient(
        Settings(bitbucket_cloud_access_token="cloud-token"),
        transport=httpx.MockTransport(handler),
    )
    repository = await client.get_repository("workspace/api")
    branches = await client.list_branches("workspace/api")

    assert repository is not None
    assert repository.external_id == "{repo-uuid}"
    assert repository.default_branch == "main"
    assert repository.is_private
    assert branches[0].sha == "a" * 40
    assert branches[0].is_default
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cloud_oauth_client_credentials_are_cached_for_api_calls():
    oauth_calls = 0
    api_authorizations = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal oauth_calls
        if str(request.url) == BitbucketCloudClient.OAUTH_TOKEN_URL:
            oauth_calls += 1
            return httpx.Response(200, json={
                "access_token": "temporary-access-token",
                "expires_in": 3600,
            })
        api_authorizations.append(request.headers.get("Authorization"))
        if request.url.path.endswith("/refs/branches"):
            return httpx.Response(200, json={"values": []})
        return httpx.Response(200, json={
            "name": "api",
            "is_private": False,
            "mainbranch": {"name": "main"},
        })

    client = BitbucketCloudClient(
        Settings(
            bitbucket_cloud_oauth_client_id="oauth-client-id",
            bitbucket_cloud_oauth_client_secret="oauth-client-secret",
        ),
        transport=httpx.MockTransport(handler),
    )

    await client.get_repository("workspace/api")
    await client.list_branches("workspace/api")

    assert oauth_calls == 1
    assert api_authorizations == [
        "Bearer temporary-access-token",
        "Bearer temporary-access-token",
    ]


@pytest.mark.asyncio
async def test_data_center_client_preserves_context_path_and_uses_bearer_auth(dc_instance):
    observed = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers.get("Authorization")
        return httpx.Response(200, json={
            "id": 27,
            "name": "api",
            "description": "Service",
            "defaultBranch": {"displayId": "main"},
            "project": {"public": False},
        })

    client = BitbucketDataCenterClient(
        dc_instance, "PLAT", "api", transport=httpx.MockTransport(handler)
    )
    repository = await client.get_repository("PLAT/api")

    assert repository is not None
    assert repository.external_id == "27"
    assert unquote(observed["url"]).startswith(
        "https://bitbucket.corp.local/bitbucket/rest/api/1.0/projects/PLAT/repos/api"
    )
    assert observed["authorization"] == "Bearer dc-token-secret"


@pytest.mark.asyncio
async def test_cloud_merge_is_disabled_without_atomic_expected_head_guard():
    async def handler(_request: httpx.Request) -> httpx.Response:
        pytest.fail("Bitbucket Cloud merge must not make an unsafe merge request")

    client = BitbucketCloudClient(
        Settings(bitbucket_cloud_access_token="cloud-token"),
        transport=httpx.MockTransport(handler),
    )

    result = await client.merge_pr(
        "workspace/api", 7, expected_head_sha="a" * 40
    )

    assert not result.success
    assert "expected-head precondition" in result.message


@pytest.mark.asyncio
async def test_data_center_merge_uses_live_pull_request_version(dc_instance):
    observed = []

    async def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={
                "id": 7,
                "state": "OPEN",
                "version": 9,
                "fromRef": {"latestCommit": "a" * 40},
                "toRef": {"latestCommit": "b" * 40},
            })
        return httpx.Response(200, json={
            "properties": {"mergeCommit": {"id": "c" * 40}},
        })

    client = BitbucketDataCenterClient(
        dc_instance, "PLAT", "api", transport=httpx.MockTransport(handler)
    )

    result = await client.merge_pr(
        "PLAT/api", 7, expected_head_sha="a" * 40, merge_method="squash"
    )

    assert result.success
    assert result.merge_commit_sha == "c" * 40
    assert len(observed) == 2
    assert observed[1].url.params["version"] == "9"
    assert observed[1].read() == b'{"strategyId":"squash"}'


def test_bitbucket_webhook_signature_and_multiple_push_changes():
    body = b'{"push":{}}'
    secret = "webhook-secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_bitbucket_signature(body, signature, secret)
    assert not verify_bitbucket_signature(body, signature, "wrong-secret")

    events = parse_bitbucket_events("repo:push", {
        "repository": {
            "full_name": "workspace/api",
            "links": {"clone": [{"href": "https://bitbucket.org/workspace/api.git"}]},
        },
        "push": {"changes": [
            {
                "ref": {"type": "branch", "name": "main"},
                "new": {"target": {"hash": "a" * 40}},
            },
            {
                "ref": {"type": "branch", "name": "release"},
                "new": None,
            },
        ]},
    })

    assert len(events) == 2
    assert events[0].ref == "refs/heads/main"
    assert events[0].commit_sha == "a" * 40
    assert events[1].commit_sha == "0" * 40


@pytest.mark.asyncio
async def test_inspection_and_connect_use_bitbucket_metadata_and_stable_identity(
    client, monkeypatch
):
    class FakeBitbucket:
        is_configured = True

        async def get_repository(self, full_name):
            return RepositoryMetadata(
                full_name=full_name,
                name="api",
                external_id="{stable-repo-id}",
                description="Service",
                default_branch="trunk",
                language="python",
                is_private=True,
            )

        async def list_branches(self, full_name):
            return [BranchMetadata("trunk", "a" * 40, True)]

    monkeypatch.setattr(
        "prism.core.security._resolve_host",
        lambda hostname, port=None: ["104.192.143.3"],
    )
    monkeypatch.setattr(
        repository_routes, "get_bitbucket_client", lambda *args: FakeBitbucket()
    )

    inspect = await client.get(
        "/api/repositories/inspect",
        params={"url": "https://bitbucket.org/workspace/api"},
    )
    assert inspect.status_code == 200
    assert inspect.json()["deployment_type"] == "cloud"
    assert inspect.json()["default_branch"] == "trunk"
    assert inspect.json()["branches"][0]["sha"] == "a" * 12

    async def enqueue(**_kwargs):
        return "job-id"

    monkeypatch.setattr(repository_routes, "create_and_enqueue_job", enqueue)
    connected = await client.post("/api/repositories", json={
        "url": "https://bitbucket.org/workspace/api",
        "provider": "bitbucket",
    })

    assert connected.status_code == 200
    assert connected.json()["provider"] == "bitbucket"
    assert connected.json()["provider_connection_id"] == "bitbucket-cloud"
    assert connected.json()["external_id"] == "{stable-repo-id}"
    assert connected.json()["default_branch"] == "trunk"


@pytest.mark.asyncio
async def test_cloud_webhook_requires_signature_and_deduplicates_delivery(
    client, db_session, monkeypatch
):
    settings = Settings(bitbucket_cloud_webhook_secret="cloud-webhook-secret")
    monkeypatch.setattr(webhook_routes, "get_settings", lambda: settings)
    db_session.add(Repository(
        id="bitbucket-webhook-repo",
        url="https://bitbucket.org/workspace/api.git",
        provider=RepoProvider.BITBUCKET,
        provider_connection_id="bitbucket-cloud",
        full_name="workspace/api",
        default_branch="main",
    ))
    await db_session.commit()
    payload = {
        "repository": {
            "full_name": "workspace/api",
            "links": {"clone": [{
                "href": "https://bitbucket.org/workspace/api.git",
            }]},
        },
        "push": {"changes": [{
            "ref": {"type": "branch", "name": "main"},
            "new": {"target": {"hash": "b" * 40}},
        }]},
    }
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(
        b"cloud-webhook-secret", body, hashlib.sha256
    ).hexdigest()
    queued = []

    async def enqueue(**kwargs):
        queued.append(kwargs)
        return "job-id"

    monkeypatch.setattr(webhook_routes, "create_and_enqueue_job", enqueue)
    invalid = await client.post(
        "/api/webhooks/bitbucket-cloud",
        content=body,
        headers={"X-Event-Key": "repo:push", "X-Request-UUID": "delivery-1"},
    )
    assert invalid.status_code == 401

    headers = {
        "X-Event-Key": "repo:push",
        "X-Request-UUID": "delivery-1",
        "X-Hub-Signature": signature,
    }
    first = await client.post("/api/webhooks/bitbucket-cloud", content=body, headers=headers)
    second = await client.post("/api/webhooks/bitbucket-cloud", content=body, headers=headers)

    assert first.status_code == 200
    assert first.json()["accepted"] is True
    assert second.status_code == 200
    assert second.json()["message"] == "Event already processed."
    assert len(queued) == 1
