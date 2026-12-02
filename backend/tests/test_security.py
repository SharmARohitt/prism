"""Tests for security utilities: URL validation, SSRF protection."""

import hashlib
import hmac
import os
import shlex
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import prism.core.git_mirror as git_mirror_module
from prism.core.git_mirror import GitMirror, safe_repo_url
from prism.core.security import (
    RepositoryConnectionError,
    detect_provider,
    prepare_git_connection,
    redact_secret,
    validate_repo_url,
)
from prism.integrations import github
from prism.logging_config import _redact_processor, redact_sensitive_text


class TestValidateRepoUrl:
    """Test repository URL validation with SSRF protection."""

    @pytest.fixture(autouse=True)
    def mock_public_dns(self, monkeypatch):
        monkeypatch.setattr(
            "prism.core.security._resolve_host",
            lambda hostname, port=None: ["93.184.216.34"],
        )

    def test_valid_github_url(self):
        result = validate_repo_url("https://github.com/owner/repo")
        assert result.is_valid
        assert result.provider == "github"
        assert result.full_name == "owner/repo"

    def test_valid_github_url_with_git_extension(self):
        result = validate_repo_url("https://github.com/owner/repo.git")
        assert result.is_valid
        assert result.provider == "github"
        assert result.full_name == "owner/repo"

    def test_valid_gitlab_url(self):
        result = validate_repo_url("https://gitlab.com/owner/repo")
        assert result.is_valid
        assert result.provider == "gitlab"

    def test_valid_bitbucket_url(self):
        result = validate_repo_url("https://bitbucket.org/owner/repo")
        assert result.is_valid
        assert result.provider == "bitbucket"

    def test_empty_url_rejected(self):
        result = validate_repo_url("")
        assert not result.is_valid
        assert "empty" in result.error.lower()

    def test_whitespace_url_rejected(self):
        result = validate_repo_url("   ")
        assert not result.is_valid

    def test_invalid_scheme_rejected(self):
        result = validate_repo_url("ftp://example.com/repo")
        assert not result.is_valid
        assert "scheme" in result.error.lower()

    def test_localhost_blocked_by_default(self):
        result = validate_repo_url("http://127.0.0.1/myrepo")
        # 127.0.0.1 is in blocked hosts
        assert not result.is_valid
        assert "ssrf" in result.error.lower() or "internal" in result.error.lower()

    def test_localhost_allowed_when_flag_set(self):
        result = validate_repo_url("http://127.0.0.1/myrepo", allow_local=True)
        assert result.is_valid

    def test_file_url_blocked_by_default(self):
        result = validate_repo_url("file:///path/to/repo")
        assert not result.is_valid
        assert "allow_local" in result.error

    def test_file_url_allowed_with_flag(self):
        result = validate_repo_url("file:///path/to/repo", allow_local=True)
        assert result.is_valid
        assert result.provider == "local"

    def test_ssh_private_literal_blocked(self):
        result = validate_repo_url("git@10.0.0.1:owner/repo.git")
        assert not result.is_valid
        assert "ssrf" in result.error.lower()

    def test_ssh_github_url(self):
        result = validate_repo_url("git@github.com:owner/repo.git")
        assert result.is_valid
        assert result.provider == "github"

    def test_metadata_endpoint_blocked(self):
        result = validate_repo_url("http://169.254.169.254/latest/meta-data/")
        assert not result.is_valid
        assert "metadata" in result.error.lower() or "ssrf" in result.error.lower()

    def test_embedded_credentials_rejected(self):
        result = validate_repo_url("https://user:secret@example.com/team/repo.git")
        assert not result.is_valid
        assert "GITHUB_TOKEN" in result.error
        assert "secret" not in result.error


class TestDetectProvider:
    def test_github(self):
        assert detect_provider("https://github.com/owner/repo") == "github"

    def test_gitlab(self):
        assert detect_provider("https://gitlab.com/owner/repo") == "gitlab"

    def test_bitbucket(self):
        assert detect_provider("https://bitbucket.org/owner/repo") == "bitbucket"

    def test_local(self):
        assert detect_provider("file:///path/to/repo") == "local"

    def test_other(self):
        assert detect_provider("https://custom-git.example.com/repo") == "other"


class TestRedactSecret:
    def test_none_value(self):
        assert redact_secret(None) == "[none]"

    def test_short_value(self):
        assert redact_secret("abc") == "[REDACTED]"

    def test_long_value_shows_prefix(self):
        result = redact_secret("very-long-secret-token-value")
        assert result.startswith("very")
        assert "[REDACTED]" in result

    def test_empty_string(self):
        assert redact_secret("") == "[none]"


def test_sensitive_text_redaction_covers_urls_tokens_and_nested_values():
    token = "ghp_" + "a" * 36
    text = f'url=https://user:password@example.com/repo.git token={token} Authorization: Bearer abc.def.ghi'
    redacted = redact_sensitive_text(text)

    assert "password" not in redacted
    assert token not in redacted
    assert "abc.def.ghi" not in redacted
    assert "[REDACTED]" in redacted


def test_safe_repo_url_removes_credentials_and_query_secrets():
    assert safe_repo_url("https://user:password@example.com/team/repo.git?access_token=secret") == (
        "https://example.com/team/repo.git"
    )


def test_logging_redacts_complete_url_query_strings():
    secrets = ("query-access-secret", "signed-payload-secret", "oauth-code-secret")
    text = (
        "https://github.com/team/repo.git?access_token=query-access-secret"
        "&signature=signed-payload-secret&code=oauth-code-secret"
    )

    redacted = redact_sensitive_text(text)

    assert all(secret not in redacted for secret in secrets)
    assert "?[REDACTED]" in redacted


@pytest.mark.parametrize(
    "secret",
    [
        "ghp_" + "a" * 36,
        "github_pat_" + "b" * 36,
        "glpat-" + "c" * 24,
        "xoxb-" + "d" * 24,
        "sk-proj-" + "e" * 32,
        "hf_" + "f" * 32,
        "npm_" + "g" * 32,
        "AKIA" + "H" * 16,
    ],
)
def test_logging_redacts_common_prefixed_credentials(secret):
    redacted = redact_sensitive_text(f"credential={secret}")

    assert secret not in redacted
    assert "[REDACTED]" in redacted


def test_logging_redacts_prefixed_sensitive_keys_in_nested_values():
    secrets = {
        "access_token": "nested-access-secret",
        "refresh_token": "nested-refresh-secret",
        "client_secret": "nested-client-secret",
    }
    event = {"request": {"headers": {"Authorization": "Basic basic-secret"}}, **secrets}

    redacted = _redact_processor(None, "info", event)

    assert all(secret not in str(redacted) for secret in secrets.values())
    assert "basic-secret" not in str(redacted)


def test_git_token_is_passed_through_environment_not_remote_url(monkeypatch, tmp_path):
    import prism.core.git_mirror as git_mirror

    monkeypatch.setattr(
        git_mirror,
        "get_settings",
        lambda: SimpleNamespace(github_token="ghp_test-token"),
    )
    mirror = GitMirror("repo", "https://github.com/team/repo.git", tmp_path / "mirror")
    env = mirror._git_env()
    assert env["GIT_CONFIG_VALUE_0"] == "AUTHORIZATION: bearer ghp_test-token"
    assert mirror.url == "https://github.com/team/repo.git"
    assert "ghp_test-token" not in mirror.url


def test_webhook_signature_fails_closed_without_explicit_development_override(monkeypatch):
    settings = SimpleNamespace(
        github_webhook_secret="",
        webhook_secret="change-me-to-a-random-secret",
        allow_insecure_webhooks=False,
    )
    monkeypatch.setattr(github, "get_settings", lambda: settings)

    assert github.verify_github_signature(b"{}", None) is False

    settings.allow_insecure_webhooks = True
    assert github.verify_github_signature(b"{}", None) is True


def test_webhook_signature_uses_constant_time_hmac(monkeypatch):
    secret = "a-real-webhook-secret"
    settings = SimpleNamespace(
        github_webhook_secret=secret,
        webhook_secret="",
        allow_insecure_webhooks=False,
    )
    monkeypatch.setattr(github, "get_settings", lambda: settings)
    body = b'{"ref":"refs/heads/feature"}'
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert github.verify_github_signature(body, signature) is True
    assert github.verify_github_signature(body, "sha256=" + "0" * 64) is False


def _addrinfo(*addresses: str):
    results = []
    for address in addresses:
        if ":" in address:
            results.append((10, 1, 6, "", (address, 0, 0, 0)))
        else:
            results.append((2, 1, 6, "", (address, 0)))
    return results


def _git_config(env: dict[str, str]) -> dict[str, list[str]]:
    config: dict[str, list[str]] = {}
    for index in range(int(env.get("GIT_CONFIG_COUNT", "0"))):
        config.setdefault(env[f"GIT_CONFIG_KEY_{index}"], []).append(
            env[f"GIT_CONFIG_VALUE_{index}"]
        )
    return config


def test_git_environment_discards_inherited_command_scope_config(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "not-an-integer")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "url.http://169.254.169.254/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/")
    monkeypatch.setenv("GIT_CONFIG_KEY_99", "core.sshCommand")
    monkeypatch.setenv("GIT_CONFIG_VALUE_99", "malicious-command")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'url.bad.insteadOf=https://github.com/'")
    monkeypatch.setenv("GIT_CONFIG", "url.bad.insteadOf=https://github.com/")
    monkeypatch.setattr(
        git_mirror_module,
        "get_settings",
        lambda: SimpleNamespace(github_token="ghp_trusted-test-token"),
    )
    mirror = GitMirror("repo", "https://github.com/team/repo.git", tmp_path / "mirror")

    env = mirror._git_env()

    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert "GIT_CONFIG_PARAMETERS" not in env
    assert "GIT_CONFIG" not in env
    assert "GIT_CONFIG_KEY_99" not in env
    assert "GIT_CONFIG_VALUE_99" not in env
    assert "malicious-command" not in env.values()
    assert "169.254.169.254" not in env.values()
    assert _git_config(env) == {
        "http.extraHeader": ["AUTHORIZATION: bearer ghp_trusted-test-token"]
    }


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.8",
        "192.168.1.8",
        "127.0.0.1",
        "169.254.169.254",
        "::1",
        "fe80::1",
        "fc00::1",
        "224.0.0.1",
    ],
)
def test_connection_rejects_hostname_resolving_to_non_public_address(monkeypatch, address):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo(address),
    )

    with pytest.raises(RepositoryConnectionError, match="non-public IP"):
        prepare_git_connection("https://repo.example/team/repo.git")


def test_connection_rejects_mixed_public_and_private_resolution(monkeypatch):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34", "127.0.0.1"),
    )

    with pytest.raises(RepositoryConnectionError, match="non-public IP"):
        prepare_git_connection("https://repo.example/team/repo.git")


def test_public_host_is_pinned_with_hostname_url_and_redirects_disabled(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34", "2606:4700:4700::1111"),
    )
    monkeypatch.setattr(git_mirror_module, "_git_supports_config", lambda *args: True)
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )
    for name in git_mirror_module._PROXY_ENV_VARS:
        monkeypatch.setenv(name, "http://proxy.invalid:8080")
    clone = Mock(return_value=object())
    monkeypatch.setattr(git_mirror_module.Repo, "clone_from", clone)
    mirror = GitMirror(
        "public-repo",
        "https://public.example:8443/team/repo.git",
        tmp_path / "mirror",
    )

    mirror._init_mirror()

    assert clone.call_args.args[0] == "https://public.example:8443/team/repo.git"
    env = clone.call_args.kwargs["env"]
    config = _git_config(env)
    assert config["http.followRedirects"] == ["false"]
    assert config["http.proxy"] == [""]
    assert config["http.curloptResolve"][-1] == (
        "public.example:8443:93.184.216.34,[2606:4700:4700::1111]"
    )
    assert all(name not in env for name in git_mirror_module._PROXY_ENV_VARS)


def test_dns_rebinding_between_validation_and_clone_is_blocked(monkeypatch, tmp_path):
    resolutions = iter([_addrinfo("93.184.216.34"), _addrinfo("127.0.0.1")])
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: next(resolutions),
    )
    clone = Mock()
    monkeypatch.setattr(git_mirror_module.Repo, "clone_from", clone)
    mirror = GitMirror(
        "rebinding-repo",
        "https://repo.example/team/repo.git",
        tmp_path / "mirror",
    )

    assert validate_repo_url(mirror.url).is_valid
    with pytest.raises(RepositoryConnectionError, match="non-public IP"):
        mirror._init_mirror()
    clone.assert_not_called()


def test_http_connection_fails_closed_without_native_address_pinning(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34"),
    )
    monkeypatch.setattr(git_mirror_module, "_git_supports_config", lambda *args: False)
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )
    clone = Mock()
    monkeypatch.setattr(git_mirror_module.Repo, "clone_from", clone)
    mirror = GitMirror(
        "old-git-repo",
        "https://repo.example/team/repo.git",
        tmp_path / "mirror",
    )

    with pytest.raises(RepositoryConnectionError, match="curloptResolve"):
        mirror._init_mirror()
    clone.assert_not_called()


def test_ssh_connection_pins_address_and_preserves_host_key_identity(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34", "2606:4700:4700::1111"),
    )
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -v")
    mirror = GitMirror(
        "ssh-repo",
        "git@public.example:team/repo.git",
        tmp_path / "mirror",
    )

    target, env = mirror._connection_env()

    assert target.url == mirror.url
    arguments = shlex.split(env["GIT_SSH_COMMAND"])
    assert "HostName=93.184.216.34" in arguments
    assert "HostKeyAlias=public.example" in arguments
    assert "ProxyCommand=none" in arguments
    assert "ProxyJump=none" in arguments
    assert "-v" in arguments


def test_native_git_connection_uses_validated_address_literal(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34", "2606:4700:4700::1111"),
    )
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )
    mirror = GitMirror(
        "git-repo",
        "git://public.example:9418/team/repo.git",
        tmp_path / "mirror",
    )

    target, env = mirror._connection_env()

    assert target.url == "git://93.184.216.34:9418/team/repo.git"
    assert _git_config(env)["core.gitProxy"] == [""]


def test_github_token_workflow_is_retained_with_address_pinning(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("140.82.112.3"),
    )
    monkeypatch.setattr(git_mirror_module, "_git_supports_config", lambda *args: True)
    monkeypatch.setattr(
        git_mirror_module,
        "get_settings",
        lambda: SimpleNamespace(github_token="ghp_fake-test-token"),
    )
    mirror = GitMirror(
        "github-repo",
        "https://github.com/team/repo.git",
        tmp_path / "mirror",
    )

    target, env = mirror._connection_env()

    assert target.url == mirror.url
    config = _git_config(env)
    assert config["http.extraHeader"] == ["AUTHORIZATION: bearer ghp_fake-test-token"]
    assert config["http.curloptResolve"][-1] == "github.com:443:140.82.112.3"
    assert "ghp_fake-test-token" not in mirror.url


@pytest.mark.asyncio
async def test_fetch_revalidates_dns_and_blocks_rebinding_before_git(monkeypatch, tmp_path):
    mirror_dir = tmp_path / "mirror"
    (mirror_dir / ".git").mkdir(parents=True)
    git_command = Mock()
    mirror = GitMirror(
        "fetch-rebinding-repo",
        "https://repo.example/team/repo.git",
        mirror_dir,
    )
    mirror._repo = SimpleNamespace(
        head=SimpleNamespace(is_detached=False),
        git=git_command,
    )
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("169.254.169.254"),
    )

    with pytest.raises(RepositoryConnectionError, match="non-public IP"):
        await mirror.fetch()
    git_command.fetch.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_passes_pinned_public_endpoint_to_git(monkeypatch, tmp_path):
    mirror_dir = tmp_path / "mirror"
    (mirror_dir / ".git").mkdir(parents=True)
    git_command = Mock()
    mirror = GitMirror(
        "fetch-public-repo",
        "https://public.example/team/repo.git",
        mirror_dir,
    )
    mirror._repo = SimpleNamespace(
        head=SimpleNamespace(is_detached=False, commit=SimpleNamespace(hexsha="a" * 40)),
        git=git_command,
    )
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("93.184.216.34"),
    )
    monkeypatch.setattr(git_mirror_module, "_git_supports_config", lambda *args: True)
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )

    assert await mirror.fetch() == "a" * 40

    args = git_command.fetch.call_args.args
    assert args == (
        "--prune",
        "--",
        mirror.url,
        "+refs/heads/*:refs/remotes/origin/*",
    )
    env = git_command.fetch.call_args.kwargs["env"]
    assert _git_config(env)["http.curloptResolve"][-1] == (
        "public.example:443:93.184.216.34"
    )


@pytest.mark.asyncio
async def test_default_branch_probe_revalidates_and_pins_a_separate_connection(
    monkeypatch, tmp_path
):
    resolutions = iter([
        _addrinfo("93.184.216.34"),
        _addrinfo("93.184.216.35"),
    ])
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: next(resolutions),
    )
    monkeypatch.setattr(git_mirror_module, "_git_supports_config", lambda *args: True)
    monkeypatch.setattr(
        git_mirror_module, "get_settings", lambda: SimpleNamespace(github_token="")
    )
    git_command = SimpleNamespace(
        fetch=Mock(),
        ls_remote=Mock(return_value=""),
    )
    mirror = GitMirror(
        "default-probe-repo",
        "https://public.example/team/repo.git",
        tmp_path / "mirror",
    )
    mirror._repo = SimpleNamespace(
        head=SimpleNamespace(is_detached=False, commit=SimpleNamespace(hexsha="a" * 40)),
        git=git_command,
    )

    assert await mirror.fetch() == "a" * 40
    assert await mirror.get_default_branch() is None

    assert git_command.ls_remote.call_args.args == (
        "--symref", "--", mirror.url, "HEAD"
    )
    probe_env = git_command.ls_remote.call_args.kwargs["env"]
    assert _git_config(probe_env)["http.curloptResolve"][-1] == (
        "public.example:443:93.184.216.35"
    )
    fetch_env = git_command.fetch.call_args.kwargs["env"]
    assert _git_config(fetch_env)["http.curloptResolve"][-1] == (
        "public.example:443:93.184.216.34"
    )


@pytest.mark.asyncio
async def test_default_branch_probe_fails_closed_on_dns_rebinding(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "prism.core.security.socket.getaddrinfo",
        lambda *args, **kwargs: _addrinfo("169.254.169.254"),
    )
    git_command = SimpleNamespace(ls_remote=Mock(return_value=""))
    mirror = GitMirror(
        "default-probe-rebinding-repo",
        "https://repo.example/team/repo.git",
        tmp_path / "mirror",
    )
    mirror._repo = SimpleNamespace(git=git_command)

    with pytest.raises(RepositoryConnectionError, match="non-public IP"):
        await mirror.get_default_branch()
    git_command.ls_remote.assert_not_called()
