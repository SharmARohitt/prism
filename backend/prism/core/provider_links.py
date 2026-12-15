"""Provider links derived only from authoritative repository metadata."""

from __future__ import annotations

import re
from urllib.parse import quote, urlparse

from prism.models import RepoProvider, Repository


def commit_external_url(repo: Repository, sha: str) -> str | None:
    if not sha or not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
        return None

    full_name = (repo.full_name or "").strip().strip("/")
    if repo.provider == RepoProvider.GITHUB:
        if "/" not in full_name:
            return None
        owner, name = full_name.split("/", 1)
        if not owner or not name:
            return None
        return (
            f"https://github.com/{quote(owner, safe='')}/"
            f"{quote(name, safe='')}/commit/{sha}"
        )

    if repo.provider == RepoProvider.BITBUCKET:
        if "/" not in full_name:
            return None
        workspace, slug = full_name.split("/", 1)
        if not workspace or not slug:
            return None
        parsed = urlparse(repo.url)
        if parsed.scheme in {"http", "https"} and parsed.hostname == "bitbucket.org":
            return (
                f"https://bitbucket.org/{quote(workspace, safe='')}/"
                f"{quote(slug, safe='')}/commits/{sha}"
            )
        if parsed.scheme == "https" and parsed.hostname:
            origin = f"{parsed.scheme}://{parsed.netloc}"
            return (
                f"{origin}/projects/{quote(workspace, safe='')}/repos/"
                f"{quote(slug, safe='')}/commits/{sha}"
            )

    return None
