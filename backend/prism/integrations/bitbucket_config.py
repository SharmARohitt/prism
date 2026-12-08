"""Helpers for resolving deployment-configured Bitbucket connections."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from prism.config import BitbucketDataCenterInstance, Settings, get_settings

_SCP_URL_RE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>.+)$")


def match_data_center_instance(
    url: str,
    settings: Settings | None = None,
) -> BitbucketDataCenterInstance | None:
    """Match only an exact configured HTTPS origin and base-path boundary."""
    settings = settings or get_settings()
    parsed = urlsplit(url)
    scp_match = _SCP_URL_RE.fullmatch(url) if "://" not in url else None
    if scp_match:
        url_scheme = "ssh"
        url_host = scp_match.group("host").casefold().rstrip(".")
        url_port = 22
        url_path = "/" + scp_match.group("path").strip("/")
    else:
        if parsed.scheme.lower() not in ("https", "ssh") or not parsed.hostname:
            return None
        url_scheme = parsed.scheme.lower()
        url_host = parsed.hostname.casefold().rstrip(".")
        url_port = parsed.port or (443 if url_scheme == "https" else 22)
        url_path = parsed.path.rstrip("/")

    matches: list[tuple[int, BitbucketDataCenterInstance]] = []
    for instance in settings.bitbucket_data_center_instances:
        base = urlsplit(instance.base_url)
        expected_port = (
            instance.ssh_port or 22
            if url_scheme == "ssh"
            else base.port or 443
        )
        if (
            base.hostname
            and base.hostname.casefold().rstrip(".") == url_host
            and expected_port == url_port
        ):
            base_path = base.path.rstrip("/")
            if (
                url_scheme == "ssh"
                or not base_path
                or url_path == base_path
                or url_path.startswith(base_path + "/")
            ):
                matches.append((len(base_path), instance))

    if not matches:
        return None
    longest = max(length for length, _ in matches)
    best = [instance for length, instance in matches if length == longest]
    if len(best) != 1:
        raise ValueError("Repository URL matches multiple Bitbucket Data Center instances.")
    return best[0]


def bitbucket_repository_coordinates(
    url: str,
    instance: BitbucketDataCenterInstance | None = None,
) -> tuple[str, str] | None:
    """Extract the project/workspace and repository slug from supported URLs."""
    parsed = urlsplit(url)
    path = parsed.path
    scp_match = _SCP_URL_RE.fullmatch(url) if "://" not in url else None
    if scp_match:
        path = "/" + scp_match.group("path").strip("/")
    if instance is not None:
        base_path = urlsplit(instance.base_url).path.rstrip("/")
        if base_path and parsed.scheme.lower() != "ssh" and not scp_match:
            if path.rstrip("/") == base_path:
                return None
            if not path.startswith(base_path + "/"):
                return None
            path = path[len(base_path):]

    parts = [unquote(part) for part in path.split("/") if part]
    if len(parts) >= 4 and parts[0].casefold() == "projects" and parts[2].casefold() == "repos":
        project, repository = parts[1], parts[3]
    else:
        if parts and parts[0].casefold() == "scm":
            parts = parts[1:]
        elif parts and parts[0].casefold() == "repos":
            parts = parts[1:]
        if len(parts) < 2:
            return None
        project, repository = parts[0], parts[1]

    if repository.endswith(".git"):
        repository = repository[:-4]
    if not project or not repository or any(
        char in project + repository for char in "\r\n\x00"
    ):
        return None
    return project, repository


def configured_private_host(url: str, settings: Settings | None = None) -> bool:
    """Whether a URL's origin is explicitly trusted for private-network access."""
    instance = match_data_center_instance(url, settings)
    return instance is not None
