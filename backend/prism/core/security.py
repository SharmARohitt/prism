"""Security utilities: URL validation, SSRF protection, secret handling."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlparse


# Internal / metadata-service IP ranges to block (SSRF protection)
_BLOCKED_HOSTS = {
    "169.254.169.254",  # AWS metadata
    "metadata.google.internal",  # GCP metadata
    "metadata.azure.com",  # Azure metadata
    "0.0.0.0",
    "localhost",
    "127.0.0.1",
    "::1",
}
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)

# Allowed Git URL schemes
_ALLOWED_SCHEMES = {"https", "http", "git", "ssh", "file"}

# GitHub/GitLab URL patterns for provider detection
_GITHUB_RE = re.compile(r"(?:github\.com)[:/](.+?)/(.+?)(?:\.git)?/?$", re.IGNORECASE)
_GITLAB_RE = re.compile(r"(?:gitlab\.com)[:/](.+?)/(.+?)(?:\.git)?/?$", re.IGNORECASE)
_BITBUCKET_RE = re.compile(r"(?:bitbucket\.org)[:/](.+?)/(.+?)(?:\.git)?/?$", re.IGNORECASE)


@dataclass
class RepoUrlValidation:
    is_valid: bool
    provider: str
    full_name: str
    error: str | None = None


@dataclass(frozen=True)
class GitConnectionTarget:
    """A repository endpoint resolved and checked for one Git invocation."""

    url: str
    scheme: str
    hostname: str | None
    port: int | None
    addresses: tuple[str, ...] = ()


class RepositoryConnectionError(ValueError):
    """Raised when a repository cannot be contacted without an SSRF risk."""


def _is_ip_blocked(ip_str: str, *, allow_private: bool = False) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
        # Check the embedded address too, so IPv4-mapped loopback/private
        # destinations cannot inherit the mapped address's classification.
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or getattr(ip, "is_site_local", False)
        ):
            return True
        if allow_private and any(
            ip.version == network.version and ip in network
            for network in _PRIVATE_NETWORKS
        ):
            return False
        return not ip.is_global or ip.is_private
    except ValueError:
        # Resolution results are untrusted: malformed addresses fail closed.
        return True


def _resolve_host(hostname: str, port: int | None = None) -> list[str]:
    """Resolve every IPv4 and IPv6 stream address for a repository host."""
    try:
        addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    # Prefer IPv4 when a transport can pin only one address. Every address is
    # still validated before this preference is applied.
    return sorted(
        {address[4][0] for address in addresses},
        key=lambda address: (":" in address, address),
    )


def _provider_for_host(host: str) -> str:
    host = host.lower().rstrip(".")
    if host == "github.com":
        return "github"
    if host == "gitlab.com":
        return "gitlab"
    if host == "bitbucket.org":
        return "bitbucket"
    return "other"


def _static_blocked_host_reason(host: str) -> str | None:
    normalized = host.lower().rstrip(".")
    if normalized in _BLOCKED_HOSTS or normalized.endswith(".localhost"):
        return f"Blocked: host '{host}' is an internal/metadata endpoint (SSRF protection)."
    return None


def _blocked_host_reason(host: str, *, allow_private: bool = False) -> str | None:
    reason = _static_blocked_host_reason(host)
    if reason:
        return reason
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        if _is_ip_blocked(str(literal), allow_private=allow_private):
            return f"Blocked: host '{host}' resolves to a non-public IP (SSRF protection)."
        return None
    resolved = _resolve_host(host)
    if not resolved:
        return f"Blocked: host '{host}' could not be resolved for SSRF validation."
    for address in resolved:
        if _is_ip_blocked(address, allow_private=allow_private):
            return f"Blocked: host '{host}' resolves to a non-public IP (SSRF protection)."
    return None


def _validate_repo_url(
    url: str,
    allow_local: bool,
    *,
    resolve_host: bool,
    allow_private: bool = False,
) -> RepoUrlValidation:
    """
    Validate a Git repository URL with SSRF protection.

    Args:
        url: The repository URL to validate.
        allow_local: If True, allow localhost / file:// URLs (for testing).

    Returns:
        RepoUrlValidation with validity, provider, and full name.
    """
    if not url or not url.strip():
        return RepoUrlValidation(False, "unknown", "", "URL is empty")
    if any(ord(char) < 32 or char == "\x7f" for char in url):
        return RepoUrlValidation(False, "unknown", "", "URL contains invalid control characters.")

    # Handle SSH-style URLs: git@github.com:owner/repo.git
    ssh_match = re.match(r"^(?:[\w.-]+)@([\w.-]+):(.+?)(?:\.git)?/?$", url)
    if ssh_match and "://" not in url:
        host = ssh_match.group(1)
        path = ssh_match.group(2)

        # Extract full_name from path
        path_parts = [p for p in path.split("/") if p]
        if len(path_parts) >= 2:
            full_name = f"{path_parts[0]}/{path_parts[1]}"
        else:
            full_name = path

        provider = _provider_for_host(host)
        if not allow_local:
            reason = (
                _blocked_host_reason(host, allow_private=allow_private)
                if resolve_host
                else _static_blocked_host_reason(host)
            )
            if reason:
                return RepoUrlValidation(False, provider, full_name, reason)

        return RepoUrlValidation(True, provider, full_name)

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()

    if scheme not in _ALLOWED_SCHEMES:
        return RepoUrlValidation(
            False, "unknown", "",
            f"URL scheme '{scheme}' not allowed. Use https, git, ssh, or file."
        )

    provider = "other"
    full_name = ""

    if scheme in ("http", "https", "git", "ssh"):
        try:
            host = parsed.hostname or ""
            port = parsed.port
        except ValueError:
            return RepoUrlValidation(False, "unknown", "", "URL has an invalid host or port.")
        if port is not None and not 1 <= port <= 65535:
            return RepoUrlValidation(False, "unknown", "", "URL has an invalid port.")
        if parsed.username is not None or parsed.password is not None:
            return RepoUrlValidation(
                False,
                "other",
                "",
                "Do not embed credentials in repository URLs. Configure GITHUB_TOKEN or use SSH instead.",
            )
        if not host:
            return RepoUrlValidation(False, "unknown", "", "URL has no host.")
        path = parsed.path.strip("/")
        path_parts = [p for p in path.split("/") if p and p != "repos"]
        if len(path_parts) >= 2:
            full_name = f"{path_parts[0]}/{path_parts[1].removesuffix('.git')}"
        provider = _provider_for_host(host)

        if not allow_local:
            reason = (
                _blocked_host_reason(host, allow_private=allow_private)
                if resolve_host
                else _static_blocked_host_reason(host)
            )
            if reason:
                return RepoUrlValidation(False, provider, full_name, reason)
    elif scheme == "file":
        if not allow_local:
            return RepoUrlValidation(
                False,
                "local",
                parsed.path.strip("/").replace("\\", "/"),
                "Local file URLs are disabled unless allow_local is explicitly enabled.",
            )
        provider = "local"
        full_name = parsed.path.strip("/").replace("\\", "/")

    if not full_name:
        # Fall back to host/path
        full_name = parsed.path.strip("/") or url

    return RepoUrlValidation(True, provider, full_name)


def validate_repo_url(url: str, allow_local: bool = False) -> RepoUrlValidation:
    """
    Validate a Git repository URL with SSRF protection.

    Args:
        url: The repository URL to validate.
        allow_local: If True, allow localhost / file:// URLs (for testing).

    Returns:
        RepoUrlValidation with validity, provider, and full name.
    """
    instance = None
    try:
        from prism.integrations.bitbucket_config import (
            bitbucket_repository_coordinates,
            match_data_center_instance,
        )

        instance = match_data_center_instance(url)
    except ValueError as exc:
        return RepoUrlValidation(False, "bitbucket", "", str(exc))

    result = _validate_repo_url(
        url,
        allow_local,
        resolve_host=True,
        allow_private=instance is not None,
    )
    if result.is_valid and result.provider == "bitbucket" and "://" in url:
        scheme = urlparse(url).scheme.lower()
        if scheme not in ("https", "ssh"):
            return RepoUrlValidation(
                False,
                "bitbucket",
                result.full_name,
                "Bitbucket repository connections must use HTTPS or SSH.",
            )
    if result.is_valid and instance is not None:
        coordinates = bitbucket_repository_coordinates(url, instance)
        if not coordinates:
            return RepoUrlValidation(
                False,
                "bitbucket",
                "",
                "Bitbucket Data Center URL must identify a project and repository.",
            )
        result.provider = "bitbucket"
        result.full_name = "/".join(coordinates)
    return result


def prepare_git_connection(
    url: str,
    *,
    allow_local: bool = False,
) -> GitConnectionTarget:
    """Resolve and validate a remote immediately before one Git invocation.

    The returned addresses must be pinned by the transport. Callers must not
    perform another hostname lookup after this function returns.
    """
    try:
        from prism.integrations.bitbucket_config import match_data_center_instance

        trusted_dc = match_data_center_instance(url) is not None
    except ValueError as exc:
        raise RepositoryConnectionError(str(exc)) from exc

    validation = _validate_repo_url(
        url,
        allow_local,
        resolve_host=False,
        allow_private=trusted_dc,
    )
    if not validation.is_valid:
        raise RepositoryConnectionError(validation.error or "Invalid repository URL")

    ssh_match = re.match(r"^(?:[\w.-]+)@([\w.-]+):(.+?)(?:\.git)?/?$", url)
    if ssh_match and "://" not in url:
        scheme = "ssh"
        host = ssh_match.group(1)
        port = 22
    else:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        if scheme == "file":
            return GitConnectionTarget(url, scheme, None, None)
        host = parsed.hostname or ""
        default_port = {"https": 443, "http": 80, "git": 9418, "ssh": 22}[scheme]
        port = parsed.port or default_port

    if not allow_local:
        reason = _static_blocked_host_reason(host)
        if reason:
            raise RepositoryConnectionError(reason)

    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        addresses = _resolve_host(host, port)
    else:
        addresses = [str(literal)]

    if not addresses:
        raise RepositoryConnectionError(
            f"Blocked: host '{host}' could not be resolved for SSRF validation."
        )
    if not allow_local:
        for address in addresses:
            if _is_ip_blocked(address, allow_private=trusted_dc):
                raise RepositoryConnectionError(
                    f"Blocked: host '{host}' resolves to a non-public IP (SSRF protection)."
                )

    return GitConnectionTarget(url, scheme, host, port, tuple(addresses))


def detect_provider(url: str) -> str:
    """Quick provider detection without full validation."""
    if _GITHUB_RE.search(url):
        return "github"
    if _GITLAB_RE.search(url):
        return "gitlab"
    if _BITBUCKET_RE.search(url):
        return "bitbucket"
    if url.startswith("file://") or url.startswith("/"):
        return "local"
    return "other"


def redact_secret(value: str | None) -> str:
    """Redact a secret value for logging, keeping only a prefix."""
    if not value:
        return "[none]"
    if len(value) <= 8:
        return "[REDACTED]"
    return value[:4] + "...[REDACTED]"
