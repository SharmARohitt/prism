"""Git mirror management — persistent on-disk mirrors with incremental fetch.

The mirror is created once and reused for every subsequent commit/PR analysis.
We fetch missing objects into the existing mirror rather than cloning again.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar
from urllib.parse import urlsplit, urlunsplit

import git
from git import Repo
from git.objects import Commit as GitCommit
from git.objects import Tree as GitTree

from prism.config import get_settings
from prism.core.security import (
    GitConnectionTarget,
    RepositoryConnectionError,
    prepare_git_connection,
)
from prism.logging_config import get_logger

logger = get_logger("prism.git")

# File size limits to prevent OOM and resource exhaustion
MAX_BLOB_SIZE_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_PATCH_SIZE_CHARS = 500_000  # ~500KB for patch text

_T = TypeVar("_T")

_PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


def _base_git_env() -> dict[str, str]:
    """Build an environment containing no inherited command-scope Git config."""
    command_config = ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in ("GIT_CONFIG", "GIT_CONFIG_PARAMETERS")
        and not key.upper().startswith(command_config)
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


@dataclass
class ChangedFile:
    path: str
    status: str  # added, modified, deleted, renamed
    old_path: str | None = None
    additions: int = 0
    deletions: int = 0
    content_hash: str | None = None
    old_content_hash: str | None = None
    patch: str | None = None
    hunks: list[dict] = field(default_factory=list)


@dataclass
class DiffResult:
    base_sha: str
    head_sha: str
    changed_files: list[ChangedFile] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


@dataclass
class BranchRef:
    name: str
    head_sha: str
    committed_at: str | None = None
    commit_count: int = 0


@dataclass
class BranchDiscovery:
    branches: list[BranchRef] = field(default_factory=list)
    default_branch: str | None = None
    errors: list[str] = field(default_factory=list)


@dataclass
class PatchBundle:
    text: str
    omitted_files: list[str] = field(default_factory=list)
    truncated_files: list[str] = field(default_factory=list)
    total_chars: int = 0


@dataclass
class BranchComparison:
    base_branch: str
    head_branch: str
    base_sha: str
    head_sha: str
    merge_base_sha: str
    base_only_shas: list[str] = field(default_factory=list)
    head_only_shas: list[str] = field(default_factory=list)
    changed_files: list[ChangedFile] = field(default_factory=list)
    base_changed_files: list[ChangedFile] = field(default_factory=list)
    head_changed_files: list[ChangedFile] = field(default_factory=list)


@dataclass
class RepoStructure:
    commit_sha: str
    file_paths: list[str] = field(default_factory=list)
    languages: dict[str, int] = field(default_factory=dict)
    folders: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    build_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    doc_files: list[str] = field(default_factory=list)
    ci_files: list[str] = field(default_factory=list)
    config_files: list[str] = field(default_factory=list)
    manifest_files: list[str] = field(default_factory=list)
    skipped_ignored_files: int = 0
    skipped_large_or_binary_files: int = 0


@dataclass(frozen=True)
class SourceSnapshotSize:
    byte_count: int
    file_count: int


@dataclass(frozen=True)
class MirrorStorageSize:
    byte_count: int


# ── Language detection ────────────────────────────────────

LANG_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".c": "c", ".h": "c",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".cs": "csharp",
    ".swift": "swift",
    ".kt": "kotlin",
    ".scala": "scala",
    ".sh": "shell",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".yaml": "yaml", ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".md": "markdown",
}

BUILD_FILES = {
    "package.json", "tsconfig.json", "pyproject.toml", "setup.py", "setup.cfg",
    "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
    "Makefile", "CMakeLists.txt", "requirements.txt", "Gemfile",
}

ENTRY_POINT_NAMES = {
    "main.py", "app.py", "server.py", "wsgi.py", "asgi.py", "manage.py", "cli.py",
    "index.ts", "index.tsx", "index.js", "main.ts", "main.tsx", "main.js", "server.ts", "server.js",
    "main.go", "main.rs", "lib.rs", "program.cs", "startup.cs",
}

IGNORED_DIR_NAMES = {
    ".git", "node_modules", ".next", ".nuxt", "dist", "build", "target", "out",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".venv", "venv", "obj", "coverage", ".turbo", ".cache", ".parcel-cache",
}

CI_DIRS = {".github/workflows", ".gitlab/ci", ".circleci"}
CI_FILES = {"Jenkinsfile", ".travis.yml", "azure-pipelines.yml"}

TEST_PATTERNS = {"test_", "_test.", ".test.", ".spec.", "tests/", "/test/"}
DOC_PATTERNS = {"README", "CHANGELOG", "ARCHITECTURE", "CONTRIBUTING", "docs/"}
CONFIG_PATTERNS = {".env", "config", "docker-compose", "Dockerfile", ".dockerignore"}


def is_ignored_repo_path(file_path: str) -> bool:
    """Return True if a repository path sits inside a generated/dependency directory."""
    normalized = file_path.replace("\\", "/")
    parts = [p for p in normalized.split("/")[:-1] if p]
    if any(part in IGNORED_DIR_NAMES for part in parts):
        return True
    # Ignore C#/.NET build outputs (bin/Debug, bin/Release) while keeping custom bin/*.sh scripts.
    for idx in range(len(parts) - 1):
        if parts[idx] == "bin" and parts[idx + 1] in ("Debug", "Release"):
            return True
    return False


def detect_language(file_path: str) -> str | None:
    """Detect language from file extension."""
    ext = Path(file_path).suffix.lower()
    return LANG_EXTENSIONS.get(ext)


def compute_content_hash(content: str | bytes) -> str:
    """Compute SHA-256 content hash."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def safe_repo_url(url: str) -> str:
    """Remove credentials and query strings before a URL reaches logs or APIs."""
    from urllib.parse import urlsplit, urlunsplit

    if "://" not in url:
        return re.sub(r"^[^@/]+@", "", url)
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


@lru_cache(maxsize=16)
def _git_supports_config(key: str, executable: str = "git") -> bool:
    """Fail closed when this Git cannot honor our connection pinning."""
    try:
        result = subprocess.run(
            [executable, "help", "--config"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env={**_base_git_env(), "GIT_PAGER": "cat"},
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return key in result.stdout.splitlines()


def _append_git_config(env: dict[str, str], key: str, value: str) -> None:
    if any(char in key or char in value for char in ("\n", "\r", "\x00")):
        raise RepositoryConnectionError("Invalid Git connection configuration.")
    try:
        index = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError as exc:
        raise RepositoryConnectionError("Invalid GIT_CONFIG_COUNT.") from exc
    if index < 0:
        raise RepositoryConnectionError("Invalid GIT_CONFIG_COUNT.")
    env["GIT_CONFIG_COUNT"] = str(index + 1)
    env[f"GIT_CONFIG_KEY_{index}"] = key
    env[f"GIT_CONFIG_VALUE_{index}"] = value


def _curl_endpoint(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _pinned_git_url(target: GitConnectionTarget) -> str:
    """Native git:// has no SNI/Host header; connect to a validated literal."""
    parsed = urlsplit(target.url)
    address = target.addresses[0]
    host = f"[{address}]" if ":" in address else address
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _pinned_ssh_command(command: str, target: GitConnectionTarget) -> str:
    """Pin OpenSSH's socket address while checking keys as the original host."""
    try:
        arguments = shlex.split(command or "ssh")
    except ValueError as exc:
        raise RepositoryConnectionError("Invalid GIT_SSH_COMMAND.") from exc
    if not arguments:
        raise RepositoryConnectionError("GIT_SSH_COMMAND is empty.")
    # OpenSSH uses the first value obtained for each option. Put these before
    # user-supplied arguments so config/ProxyJump cannot reintroduce DNS.
    arguments[1:1] = [
        "-o", f"HostName={target.addresses[0]}",
        "-o", f"HostKeyAlias={target.hostname}",
        "-o", "ProxyCommand=none",
        "-o", "ProxyJump=none",
        "-o", "CanonicalizeHostname=no",
    ]
    return shlex.join(arguments)


def is_valid_ref_name(name: str) -> bool:
    if not name or name.startswith("-") or len(name) > 255:
        return False
    # Disallow control characters and DEL
    if any(ord(char) < 32 or char == "\x7f" for char in name):
        return False
    # Disallow newlines, null bytes, and git config injection chars
    if any(c in name for c in ['\n', '\r', '\0', '\\', ';', '`', '$', '(', ')', '&', '|']):
        return False
    # Disallow git internal paths
    if name in ['config', 'objects', 'refs', 'HEAD', 'hooks', 'info', '.git']:
        return False
    return not (
        ".." in name
        or "@{" in name
        or name.endswith(".")
        or name.endswith("/")
        or name.endswith(".lock")
        or "//" in name
    )


def _default_ref_from_ls_remote(output: str) -> str | None:
    """Return the single advertised HEAD target, without inferring a branch."""
    prefix = "refs/heads/"
    targets = []
    for line in output.splitlines():
        if not line.startswith("ref: ") or not line.endswith("\tHEAD"):
            continue
        target = line[len("ref: "):-len("\tHEAD")]
        if target.startswith(prefix) and is_valid_ref_name(target[len(prefix):]):
            targets.append(target)
    return targets[0] if len(targets) == 1 else None


def is_safe_file_path(repo_root: str, file_path: str) -> bool:
    """
    Validate file path against repository root using canonical resolution.
    
    Prevents path traversal attacks by:
    1. Resolving all symlinks to their real targets
    2. Normalizing path separators and relative components
    3. Verifying the final path is within repo boundaries
    
    This is the industry-standard approach and prevents:
    - Relative symlink escapes: /repo/symlink_to_parent/../../../etc/passwd
    - Unicode/encoding tricks: /repo/%2e%2e/secret.txt  
    - Double encoding: /repo/..%252f..%252fetc/passwd
    - Symlink chains: Multiple symlinks creating escape routes
    
    Args:
        repo_root: Canonical repository root directory
        file_path: Requested file path (relative or absolute)
        
    Returns:
        True if file_path is safely within repo_root, False otherwise
    """
    if not repo_root or not file_path:
        return False
    
    try:
        # Resolve to absolute canonical paths (follows all symlinks)
        repo_root_canonical = os.path.realpath(repo_root)
        file_path_absolute = os.path.realpath(os.path.join(repo_root, file_path))
        
        # Verify file is within repo boundaries
        # Use os.sep to ensure correct path separator for platform
        return file_path_absolute.startswith(repo_root_canonical + os.sep) or \
               file_path_absolute == repo_root_canonical
    except (OSError, ValueError):
        # Path resolution failed (permission denied, invalid characters, etc.)
        return False


def _parse_hunks(patch: str) -> list[dict]:
    hunks: list[dict] = []
    current: dict | None = None
    pattern = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    for line in patch.splitlines():
        match = pattern.match(line)
        if match:
            current = {
                "old_start": int(match.group(1)),
                "old_lines": int(match.group(2) or 1),
                "new_start": int(match.group(3)),
                "new_lines": int(match.group(4) or 1),
                "header": line,
            }
            hunks.append(current)
    return hunks


# Files whose diff says nothing an explanation can use, and which can dominate
# a commit's size. Matched against the lower-cased diff header.
PATCH_SKIP = (
    "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock",
    "cargo.lock", "go.sum", "uv.lock", ".lock", ".min.js", ".min.css",
    ".map\n", ".snap",
)


def _cut_lines(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    return text[: cut if cut > limit // 2 else limit]


def _patch_path(chunk: str) -> str:
    match = re.search(r"^(?:diff --git )?a/(.+?) b/(.+)$", chunk, re.MULTILINE)
    return match.group(2) if match else "unknown"


def _patch_priority(path: str) -> int:
    lower = path.lower()
    if re.search(r"(?:^|/)(?:tests?|__tests__|specs?)(?:/|$)", lower):
        return 1
    suffix = Path(path).suffix.lower()
    if suffix in {
        ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go",
        ".rs", ".java", ".kt", ".kts", ".cs", ".cpp", ".c", ".h", ".hpp",
        ".rb", ".php", ".swift", ".scala", ".sql",
    }:
        return 0
    if suffix in {".md", ".mdx", ".rst", ".txt"}:
        return 3
    return 2


def _trim_patch_bundle(
    raw: str,
    max_files: int,
    max_chars_per_file: int,
    max_chars: int,
) -> PatchBundle:
    """Keep useful hunks and report every skipped or truncated file."""
    if "diff --git " not in raw:
        return PatchBundle(text="")

    kept: list[str] = []
    omitted: list[str] = []
    truncated: list[str] = []
    chunks = raw.split("diff --git ")[1:]
    candidates: list[tuple[int, str, str]] = []
    for index, chunk in enumerate(chunks):
        path = _patch_path(chunk)
        lower = chunk.lower()
        if any(marker in lower for marker in PATCH_SKIP):
            omitted.append(path)
            continue
        if "binary files" in lower or "git binary patch" in lower:
            omitted.append(path)
            continue
        candidates.append((_patch_priority(path), index, chunk))

    candidates.sort(key=lambda item: (item[0], item[1]))
    selected = candidates[:max_files]
    omitted.extend(_patch_path(chunk) for _, _, chunk in candidates[max_files:])
    remaining_chars = max_chars
    remaining_files = len(selected)
    for _, _, chunk in selected:
        path = _patch_path(chunk)
        share = max(
            0,
            (remaining_chars - max(remaining_files - 1, 0)) // max(remaining_files, 1),
        )
        limit = min(max_chars_per_file, share)
        prefix = "diff --git "
        part = prefix + chunk
        if len(part) > limit:
            truncated.append(path)
            part = prefix + _cut_lines(chunk, max(0, limit - len(prefix)))
        kept.append(part)
        remaining_chars -= len(part)
        remaining_files -= 1

    text = "\n".join(kept).strip()
    total_chars = len(text)
    return PatchBundle(
        text=text,
        omitted_files=omitted,
        truncated_files=truncated,
        total_chars=total_chars,
    )


def _trim_patch(
    raw: str,
    max_files: int,
    max_chars_per_file: int,
    max_chars: int,
) -> str:
    return _trim_patch_bundle(raw, max_files, max_chars_per_file, max_chars).text


class GitMirror:
    """Manages a persistent Git mirror for a single repository."""

    _mirror_locks: dict[str, Any] = {}
    _mirror_locks_guard = threading.Lock()
    _async_locks: dict[str, asyncio.Lock] = {}

    def __init__(
        self,
        repo_id: str,
        url: str,
        mirror_dir: Path | str | None = None,
        *,
        allow_local: bool = False,
    ):
        self.repo_id = repo_id
        self.url = url
        self.allow_local = allow_local
        self.mirror_dir = Path(mirror_dir) if mirror_dir else (get_settings().git_mirror_path / repo_id)
        self._repo: Repo | None = None
        self._git_lock = self._lock_for_path(self.mirror_dir)

    @classmethod
    def _lock_for_path(cls, path: Path | str) -> threading.RLock:
        key = os.path.normcase(str(Path(path).resolve()))
        with cls._mirror_locks_guard:
            return cls._mirror_locks.setdefault(key, threading.RLock())

    @classmethod
    def _async_lock_for_path(cls, path: Path | str) -> asyncio.Lock:
        key = os.path.normcase(str(Path(path).resolve()))
        lock = cls._async_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            cls._async_locks[key] = lock
        return lock

    async def _run_blocking(self, operation: Callable[[], _T]) -> _T:
        """Run a complete Git operation off-loop and serialize cached Repo access."""
        def _run() -> _T:
            with self._git_lock:
                return operation()

        return await asyncio.to_thread(_run)

    def _git_env(self) -> dict[str, str]:
        # GIT_CONFIG_* can carry arbitrary -c options, including URL rewrites
        # and transport commands. Start from a clean command scope every time.
        env = _base_git_env()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = "true"
        env.setdefault("GIT_HTTP_LOW_SPEED_LIMIT", "1024")
        env.setdefault("GIT_HTTP_LOW_SPEED_TIME", "60")
        token = get_settings().github_token
        if (
            token
            and "\r" not in token
            and "\n" not in token
            and "\x00" not in token
            and self.url.lower().startswith("https://github.com/")
        ):
            _append_git_config(
                env, "http.extraHeader", f"AUTHORIZATION: bearer {token}"
            )
        return env

    def _connection_env(self) -> tuple[GitConnectionTarget, dict[str, str]]:
        """Validate and pin the endpoint for exactly one network operation."""
        if "://" not in self.url:
            try:
                local_path = Path(self.url)
                is_local_path = (
                    local_path.is_absolute()
                    or self.url.startswith(("/", "\\"))
                    or (":" not in self.url and local_path.exists())
                )
            except OSError:
                is_local_path = False
            if is_local_path:
                # Raw filesystem paths have long been used by internal local
                # repositories. They never perform network resolution; file://
                # URLs and private network hosts still require allow_local.
                target = GitConnectionTarget(self.url, "file", None, None)
                return target, self._git_env()

        target = prepare_git_connection(self.url, allow_local=self.allow_local)
        env = self._git_env()
        if target.scheme == "file":
            return target, env
        if target.scheme == "https" and target.hostname:
            from prism.integrations.bitbucket import git_authorization_header

            authorization = git_authorization_header(self.url)
            if authorization:
                _append_git_config(
                    env, "http.extraHeader", f"AUTHORIZATION: {authorization}"
                )

        # OpenSSH still reads its own config for identities and known-hosts
        # behavior; Git's system/global and inherited command scopes are off.
        if target.scheme in ("http", "https"):
            executable = os.environ.get(
                "GIT_PYTHON_GIT_EXECUTABLE", git.Git.GIT_PYTHON_GIT_EXECUTABLE
            )
            if not _git_supports_config("http.curloptResolve", executable):
                raise RepositoryConnectionError(
                    "This Git does not support http.curloptResolve; upgrade to "
                    "Git 2.34 or later to connect repositories securely."
                )
            for name in _PROXY_ENV_VARS:
                env.pop(name, None)
            _append_git_config(env, "http.followRedirects", "false")
            # A proxy could resolve the hostname itself, bypassing our pin.
            _append_git_config(env, "http.proxy", "")
            # Clear any repository-local resolution entries before adding only
            # the addresses validated for this invocation.
            _append_git_config(env, "http.curloptResolve", "")
            addresses = ",".join(_curl_endpoint(address) for address in target.addresses)
            _append_git_config(
                env,
                "http.curloptResolve",
                f"{_curl_endpoint(target.hostname)}:{target.port}:{addresses}",
            )
        elif target.scheme == "ssh":
            env["GIT_SSH_COMMAND"] = _pinned_ssh_command(
                env.get("GIT_SSH_COMMAND", "ssh"), target
            )
        elif target.scheme == "git":
            env.pop("GIT_PROXY_COMMAND", None)
            _append_git_config(env, "core.gitProxy", "")
            target = GitConnectionTarget(
                _pinned_git_url(target),
                target.scheme,
                target.hostname,
                target.port,
                target.addresses,
            )
        return target, env

    @staticmethod
    def _fetch_remote(
        repo: Repo,
        target: GitConnectionTarget,
        env: dict[str, str],
        *refspecs: str,
        options: tuple[str, ...] = (),
    ) -> None:
        # Passing the validated URL explicitly avoids trusting a stale or
        # modified origin URL in an existing on-disk mirror.
        repo.git.fetch(*options, "--", target.url, *refspecs, env=env)

    @property
    def mirror_path(self) -> Path:
        return self.mirror_dir

    @property
    def exists(self) -> bool:
        return self.mirror_dir.exists() and (self.mirror_dir / ".git").exists()

    def _get_repo(self) -> Repo:
        if self._repo is None:
            if not self.exists:
                self._init_mirror()
            else:
                self._validate_mirror()
            self._repo = Repo(str(self.mirror_dir))
        return self._repo

    def _validate_mirror(self) -> None:
        """Ensure mirror exists and is in a valid state before reusing."""
        try:
            git_dir = self.mirror_dir / ".git"
            if not git_dir.exists():
                raise ValueError("Mirror .git directory missing")
            
            head_file = git_dir / "HEAD"
            if not head_file.exists() or not head_file.read_text(errors='ignore').strip():
                raise ValueError("Mirror HEAD invalid or empty")
            
            logger.info("mirror_validated", repo_id=self.repo_id)
        except Exception as exc:
            logger.error("mirror_validation_failed", repo_id=self.repo_id, error=str(exc))
            self._remove_partial()
            raise

    def _init_mirror(self) -> None:
        """Clone every remote branch with full history into the persistent mirror.

        Hardened for hostile networks and broken states:
        - Retries once on transient failure after cleaning a partial clone.
        - A partially cloned directory is always removed before retrying so a
          corrupt ``.git`` never masquerades as a valid mirror.
        - Raises a clear error for empty repositories (no commits on any branch).
        """
        target, env = self._connection_env()
        self.mirror_dir.parent.mkdir(parents=True, exist_ok=True)
        logger.info(
            "cloning_repository",
            repo_id=self.repo_id,
            url=safe_repo_url(self.url),
            path=str(self.mirror_dir),
        )
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                self._remove_partial()
                self._repo = Repo.clone_from(
                    target.url,
                    str(self.mirror_dir),
                    multi_options=["--no-single-branch"],
                    no_checkout=True,
                    env=env,
                )
                # Empty repo guard: a clone of a repository with zero commits
                # succeeds but has no HEAD to read. Only check on a real Repo
                # instance (not a test mock or other object).
                if isinstance(self._repo, Repo):
                    if not self._repo.heads and not self._repo.references:
                        raise ValueError(
                            "Repository has no commits on any branch (empty repository)"
                        )
                return
            except Exception as exc:  # noqa: BLE001 — retry any clone failure
                last_error = exc
                error_type = type(exc).__name__
                logger.warning(
                    "clone_attempt_failed",
                    repo_id=self.repo_id,
                    attempt=attempt,
                    error_type=error_type,
                    error=str(exc)[:200],
                )
                self._repo = None
                if attempt == 1:
                    continue
                # Both attempts failed — leave no partial state behind and log specific error
                self._remove_partial()
                if isinstance(exc, PermissionError):
                    logger.error("clone_permission_denied", repo_id=self.repo_id, path=str(self.mirror_dir))
                elif isinstance(exc, OSError):
                    logger.error("clone_filesystem_error", repo_id=self.repo_id, error=str(exc))
        raise last_error  # type: ignore[misc]

    def _remove_partial(self) -> None:
        """Delete a partial or corrupt mirror directory so a retry starts clean."""
        import shutil
        try:
            if self.mirror_dir.exists():
                shutil.rmtree(self.mirror_dir, ignore_errors=True)
        except Exception:
            pass

    async def fetch(
        self,
        branches: list[str] | tuple[str, ...] | None = None,
    ) -> str:
        """Refresh remote heads, optionally restricting transfer to named branches."""
        import time as _time

        if branches is not None:
            for branch in branches:
                if not is_valid_ref_name(branch):
                    raise ValueError("Invalid Git branch name")
            refspecs = tuple(
                f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
                for branch in dict.fromkeys(branches)
            )
            if not refspecs:
                raise ValueError("At least one branch is required")
        else:
            refspecs = ("+refs/heads/*:refs/remotes/origin/*",)

        settings = get_settings()
        is_initial = self._repo is None and not self.exists
        timeout_seconds = (
            getattr(settings, "git_clone_timeout_seconds", 300)
            if is_initial
            else getattr(settings, "git_fetch_timeout_seconds", 120)
        )

        def _fetch() -> str:
            cloned = self._repo is None and not self.exists
            repo = self._get_repo()
            if cloned:
                return repo.head.commit.hexsha
            target, env = self._connection_env()
            options = ("--prune",)
            if repo.head.is_detached is False and (self.mirror_dir / ".git" / "shallow").exists():
                options = ("--unshallow",)
            try:
                self._fetch_remote(repo, target, env, *refspecs, options=options)
            except git.GitCommandError:
                if not (self.mirror_dir / ".git" / "shallow").exists():
                    raise
                self._fetch_remote(repo, target, env, options=("--unshallow",))
                self._fetch_remote(repo, target, env, *refspecs, options=("--prune",))
            return repo.head.commit.hexsha

        started = _time.monotonic()
        async with self._async_lock_for_path(self.mirror_dir):
            try:
                head_sha = await asyncio.wait_for(self._run_blocking(_fetch), timeout=timeout_seconds)
            except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
                if is_initial and not self.exists:
                    self._remove_partial()
                if isinstance(exc, asyncio.TimeoutError):
                    raise RuntimeError(
                        f"Git {'clone' if is_initial else 'fetch'} timed out after {timeout_seconds}s"
                    ) from exc
                raise
        logger.info(
            "fetched_repository",
            repo_id=self.repo_id,
            branches=list(branches) if branches is not None else None,
            duration_ms=round((_time.monotonic() - started) * 1000),
            initial_clone=is_initial,
        )
        return head_sha

    async def fetch_commits(self, base_sha: str, head_sha: str) -> None:
        """Fetch specific commits if missing (for PR processing)."""
        for sha in (base_sha, head_sha):
            if not re.fullmatch(r"[0-9a-fA-F]{40,64}", sha):
                raise ValueError("Invalid commit SHA")

        def _fetch() -> None:
            repo = self._get_repo()
            # Resolve once and pin both fetches; security failures are not optional
            # network errors and must reach the caller.
            target, env = self._connection_env()
            for sha in (base_sha, head_sha):
                try:
                    self._fetch_remote(repo, target, env, f"{sha}:{sha}")
                except git.GitCommandError:
                    pass

        await self._run_blocking(_fetch)

    @staticmethod
    def _resolve_ref(ref: str, *, branch: bool = True) -> str:
        if re.fullmatch(r"[0-9a-fA-F]{40,64}", ref) or ref.startswith("refs/") or ref.startswith("origin/"):
            return ref
        if not is_valid_ref_name(ref):
            raise ValueError("Invalid Git reference name")
        return f"refs/remotes/origin/{ref}" if branch else ref

    async def get_head_sha(self, branch: str | None = None) -> str:
        """Get the SHA of HEAD or a specific remote branch."""
        def _read() -> str:
            repo = self._get_repo()
            try:
                if branch:
                    return repo.commit(self._resolve_ref(branch)).hexsha
                return repo.head.commit.hexsha
            except ValueError as exc:
                # GitPython raises ValueError for an unborn HEAD — an empty
                # repository that was cloned before any commit landed.
                if "HEAD" in str(exc) or "reference" in str(exc).lower():
                    raise ValueError(
                        "Repository has no commits yet (unborn HEAD — empty repository)"
                    ) from exc
                raise

        return await self._run_blocking(_read)

    def _fallback_local_default_branch(self, repo: Repo) -> str | None:
        """Resolve default branch from local mirror refs when remote HEAD probe fails."""
        try:
            symbolic_ref = repo.git.symbolic_ref("refs/remotes/origin/HEAD")
            if not isinstance(symbolic_ref, str):
                symbolic_ref = ""
            sym = symbolic_ref.strip()
            if sym.startswith("refs/remotes/origin/"):
                candidate = sym[len("refs/remotes/origin/"):]
                try:
                    repo.commit(f"refs/remotes/origin/{candidate}")
                    return candidate
                except (git.BadName, git.GitCommandError, ValueError):
                    pass
        except (git.GitCommandError, AttributeError):
            pass

        available: list[str] = []
        for namespace in ("refs/remotes/origin", "refs/heads"):
            try:
                raw = repo.git.for_each_ref(namespace, format="%(refname)")
            except (git.GitCommandError, AttributeError):
                continue
            if not isinstance(raw, str):
                continue
            prefix = namespace + "/"
            for line in raw.splitlines():
                ref_name = line.strip()
                if not ref_name or ref_name == "refs/remotes/origin/HEAD":
                    continue
                if ref_name.startswith(prefix):
                    available.append(ref_name[len(prefix):])
            if available:
                break

        if not available:
            return None
        for preferred in ("main", "master", "develop", "trunk"):
            if preferred in available:
                return preferred
        return sorted(available)[0]

    def _read_default_branch(self, repo: Repo) -> str | None:
        # This is a separate network operation from fetch/clone and therefore
        # gets its own validation, DNS result, and transport pin.
        target, env = self._connection_env()
        try:
            output = repo.git.ls_remote(
                "--symref", "--", target.url, "HEAD", env=env
            )
        except git.GitCommandError:
            # Keep branch enumeration usable when only the HEAD probe fails.
            return self._fallback_local_default_branch(repo)

        remote_ref = _default_ref_from_ls_remote(output)
        if not remote_ref:
            return self._fallback_local_default_branch(repo)
        branch = remote_ref[len("refs/heads/"):]
        local_ref = f"refs/remotes/origin/{branch}"
        try:
            # A server can advertise a default branch that was not fetched.
            # Do not overwrite origin/HEAD with a dangling target.
            repo.commit(local_ref)
            repo.git.symbolic_ref("refs/remotes/origin/HEAD", local_ref)
        except (git.BadName, git.GitCommandError, ValueError):
            return self._fallback_local_default_branch(repo)
        return branch

    async def get_default_branch(self) -> str | None:
        """Refresh HEAD from the remote and publish it only when locally readable."""
        return await self._run_blocking(
            lambda: self._read_default_branch(self._get_repo())
        )

    async def discover_branches(
        self,
        known_counts: dict[str, tuple[str | None, int]] | None = None,
    ) -> BranchDiscovery:
        """Enumerate accessible remote refs and report branches that cannot be read."""
        def _read() -> BranchDiscovery:
            repo = self._get_repo()
            default_branch = self._read_default_branch(repo)

            # Collect ref specs safely from refs/remotes/origin (falling back to refs/heads).
            ref_entries: list[tuple[str, str]] = []
            for namespace in ("refs/remotes/origin", "refs/heads"):
                try:
                    raw_refs = repo.git.for_each_ref(
                        namespace,
                        format="%(refname)",
                    )
                except (git.GitCommandError, AttributeError):
                    continue
                if not isinstance(raw_refs, str):
                    continue
                prefix = namespace + "/"
                for line in raw_refs.splitlines():
                    full_ref = line.strip()
                    if not full_ref or full_ref == "refs/remotes/origin/HEAD":
                        continue
                    if full_ref.startswith(prefix):
                        short_name = full_ref[len(prefix):]
                        if short_name and short_name != "HEAD":
                            ref_entries.append((full_ref, short_name))
                if ref_entries:
                    break

            ref_entries.sort(key=lambda item: item[1])
            discovered_names = [name for _, name in ref_entries]
            if not default_branch and discovered_names:
                for preferred in ("main", "master", "develop", "trunk"):
                    if preferred in discovered_names:
                        default_branch = preferred
                        break
                if not default_branch:
                    default_branch = discovered_names[0]

            discovery = BranchDiscovery(default_branch=default_branch)
            if not ref_entries:
                return discovery

            for full_ref, name in ref_entries:
                try:
                    commit = repo.commit(full_ref)
                    full_sha = commit.hexsha
                    known = (known_counts or {}).get(name)
                    if known and known[0] == full_sha:
                        count = known[1]
                    else:
                        count = int(repo.git.rev_list("--count", full_ref))
                    discovery.branches.append(BranchRef(
                        name=name,
                        head_sha=full_sha,
                        committed_at=commit.committed_datetime.isoformat() if commit.committed_datetime else None,
                        commit_count=count,
                    ))
                except Exception as exc:
                    discovery.errors.append(f"{name}: {exc}")

            return discovery

        return await self._run_blocking(_read)

    async def get_branch_ref(self, branch: str) -> BranchRef:
        """Read one remote branch without enumerating every repository ref."""
        def _read() -> BranchRef:
            repo = self._get_repo()
            ref = self._resolve_ref(branch)
            commit = repo.commit(ref)
            return BranchRef(
                name=branch,
                head_sha=commit.hexsha,
                committed_at=commit.committed_datetime.isoformat() if commit.committed_datetime else None,
                commit_count=int(repo.git.rev_list("--count", ref)),
            )

        return await self._run_blocking(_read)

    async def get_parent_shas(self, sha: str) -> list[str]:
        def _read() -> list[str]:
            return [parent.hexsha for parent in self._get_repo().commit(sha).parents]

        return await self._run_blocking(_read)

    async def get_commit_info(self, sha: str) -> dict[str, Any]:
        """Get commit metadata: message, author, date, parents, stats."""
        def _read() -> dict[str, Any]:
            commit = self._get_repo().commit(sha)
            stats = commit.stats
            return {
                "sha": commit.hexsha,
                "message": commit.message,
                "author_name": commit.author.name or "",
                "author_email": commit.author.email,
                "committed_at": commit.committed_datetime.isoformat() if commit.committed_datetime else None,
                "parent_shas": [p.hexsha for p in commit.parents],
                "stats_additions": stats.total["insertions"],
                "stats_deletions": stats.total["deletions"],
                "files_changed": list(stats.files.keys()),
            }

        return await self._run_blocking(_read)

    async def get_recent_commits(self, branch: str | None = None, limit: int = 20) -> list[dict]:
        """Get recent commit history."""
        def _read() -> list[dict]:
            repo = self._get_repo()
            ref = self._resolve_ref(branch) if branch else "HEAD"
            commits = []
            for commit in repo.iter_commits(ref, max_count=limit):
                commits.append({
                    "sha": commit.hexsha,
                    "message": commit.message,
                    "author_name": commit.author.name or "",
                    "committed_at": commit.committed_datetime.isoformat() if commit.committed_datetime else None,
                    "files_changed": len(commit.stats.files),
                })
            return commits

        return await self._run_blocking(_read)

    def _raw_patch(self, repo: Repo, base_sha: str | None, head_sha: str) -> str:
        if base_sha:
            return repo.git.diff(
                f"{base_sha}..{head_sha}",
                "--unified=3",
                "--no-color",
                "--no-ext-diff",
                "--find-renames",
            )
        return repo.git.show(
            head_sha,
            "--format=",
            "--unified=3",
            "--no-color",
            "--no-ext-diff",
            "--find-renames",
        )

    def _patch_bundle(
        self,
        base_sha: str | None,
        head_sha: str,
        *,
        max_chars: int = 7000,
        max_files: int = 10,
        max_chars_per_file: int = 2200,
    ) -> PatchBundle:
        raw = self._raw_patch(self._get_repo(), base_sha, head_sha)
        return _trim_patch_bundle(raw, max_files, max_chars_per_file, max_chars)

    async def get_patch(
        self,
        base_sha: str | None,
        head_sha: str,
        *,
        max_chars: int = 7000,
        max_files: int = 10,
        max_chars_per_file: int = 2200,
    ) -> str:
        """Unified diff for one change, trimmed to what a model can read.

        Returns the actual hunks rather than whole file heads, so an explanation
        can name the functions, routes and data shapes that moved. Lockfiles,
        generated bundles and binary blobs are skipped, and both each file and
        the whole result are cut on line boundaries.
        """
        try:
            return await self._run_blocking(lambda: _trim_patch(
                self._raw_patch(self._get_repo(), base_sha, head_sha),
                max_files,
                max_chars_per_file,
                max_chars,
            ))
        except Exception as e:
            logger.debug("patch_unavailable", head=head_sha[:12], error=str(e))
            return ""

    async def get_patch_bundle(
        self,
        base_sha: str | None,
        head_sha: str,
        *,
        max_chars: int = 7000,
        max_files: int = 10,
        max_chars_per_file: int = 2200,
    ) -> PatchBundle:
        """Return bounded diff text plus an explicit omission manifest."""
        try:
            return await self._run_blocking(lambda: self._patch_bundle(
                base_sha,
                head_sha,
                max_chars=max_chars,
                max_files=max_files,
                max_chars_per_file=max_chars_per_file,
            ))
        except Exception as e:
            logger.debug("patch_unavailable", head=head_sha[:12], error=str(e))
            return PatchBundle(text="", omitted_files=["[diff unavailable]"])

    async def get_commit_patch(
        self, commit_sha: str, **limits: int
    ) -> PatchBundle:
        """Use the first parent for an exact commit diff, including merge commits."""
        def _read() -> PatchBundle:
            commit = self._get_repo().commit(commit_sha)
            base = commit.parents[0].hexsha if commit.parents else None
            return self._patch_bundle(base, commit.hexsha, **limits)

        return await self._run_blocking(_read)

    def _file_patch(
        self, repo: Repo, base_sha: str | None, head_sha: str, file_path: str
    ) -> str:
        if base_sha:
            return repo.git.diff(
                f"{base_sha}..{head_sha}", "--unified=3", "--no-color",
                "--no-ext-diff", "--find-renames", "--", file_path,
            )
        return repo.git.show(
            head_sha, "--format=", "--unified=3", "--no-color",
            "--no-ext-diff", "--find-renames", "--", file_path,
        )

    async def get_file_patch(
        self, base_sha: str | None, head_sha: str, file_path: str
    ) -> str | None:
        if not is_safe_file_path(str(self.mirror_dir), file_path):
            raise ValueError("Invalid repository file path")
        try:
            return await self._run_blocking(lambda: self._file_patch(
                self._get_repo(), base_sha, head_sha, file_path
            ))
        except git.GitCommandError:
            return None

    def _diff(self, repo: Repo, base_sha: str, head_sha: str) -> DiffResult:
        base_commit = repo.commit(base_sha)
        head_commit = repo.commit(head_sha)
        result = DiffResult(base_sha=base_sha, head_sha=head_sha)

        # Get the diff between the two trees
        diffs = base_commit.diff(head_commit, create_patch=False)
        total_add = 0
        total_del = 0

        for diff_item in diffs:
            change_type = diff_item.change_type  # A=added, M=modified, D=deleted, R=renamed
            file_path = diff_item.b_path or diff_item.a_path

            status_map = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "T": "modified"}
            status = status_map.get(change_type, "modified")

            additions = 0
            deletions = 0
            content_hash = None

            try:
                diff_stat = repo.git.diff("--numstat", f"{base_sha}..{head_sha}", "--", file_path)
                if diff_stat.strip():
                    parts = diff_stat.strip().split("\t")
                    if len(parts) >= 2:
                        additions = int(parts[0]) if parts[0] != "-" else 0
                        deletions = int(parts[1]) if parts[1] != "-" else 0
            except Exception:
                pass

            # Get content hash for the head version
            if status != "deleted":
                try:
                    blob = head_commit.tree[file_path]
                    if blob.size and blob.size > MAX_BLOB_SIZE_BYTES:
                        logger.warning("blob_too_large_in_diff", path=file_path, size=blob.size)
                    else:
                        content = blob.data_stream.read()
                        content_hash = compute_content_hash(content)
                except Exception as exc:
                    logger.debug("diff_blob_read_failed", path=file_path, error=str(exc)[:100])

            old_content_hash = None
            old_lookup_path = diff_item.a_path or file_path
            if status in ("modified", "deleted", "renamed"):
                try:
                    blob = base_commit.tree[old_lookup_path]
                    if blob.size and blob.size > MAX_BLOB_SIZE_BYTES:
                        logger.warning("blob_too_large_in_diff", path=old_lookup_path, size=blob.size)
                    else:
                        content = blob.data_stream.read()
                        old_content_hash = compute_content_hash(content)
                except Exception as exc:
                    logger.debug("diff_old_blob_read_failed", path=old_lookup_path, error=str(exc)[:100])

            result.changed_files.append(ChangedFile(
                path=file_path,
                status=status,
                old_path=diff_item.a_path if diff_item.a_path != diff_item.b_path else None,
                additions=additions,
                deletions=deletions,
                content_hash=content_hash,
                old_content_hash=old_content_hash,
            ))
            total_add += additions
            total_del += deletions

        result.stats = {
            "additions": total_add,
            "deletions": total_del,
            "files_changed": len(result.changed_files),
        }

        logger.info(
            "computed_diff",
            base=base_sha[:12],
            head=head_sha[:12],
            files_changed=len(result.changed_files),
        )
        return result

    async def get_diff(self, base_sha: str, head_sha: str) -> DiffResult:
        """Compare two commit trees and identify changed files."""
        return await self._run_blocking(
            lambda: self._diff(self._get_repo(), base_sha, head_sha)
        )

    async def get_commit_changes(self, commit_sha: str) -> dict[str, Any]:
        """Return the exact first-parent diff and per-file patches for a commit."""
        def _read() -> dict[str, Any]:
            repo = self._get_repo()
            commit = repo.commit(commit_sha)
            parents = [parent.hexsha for parent in commit.parents]
            base_sha = parents[0] if parents else None

            if base_sha:
                changed_files = self._diff(repo, base_sha, commit_sha).changed_files
            else:
                changed_files = []
                for path, stats in commit.stats.files.items():
                    blob = commit.tree[path]
                    changed_files.append(ChangedFile(
                        path=path,
                        status="added",
                        additions=stats["insertions"],
                        deletions=stats["deletions"],
                        content_hash=compute_content_hash(blob.data_stream.read()),
                    ))

            for changed in changed_files:
                if not is_safe_file_path(str(self.mirror_dir), changed.path):
                    raise ValueError("Invalid repository file path")
                try:
                    changed.patch = self._file_patch(
                        repo, base_sha, commit_sha, changed.path
                    )
                except git.GitCommandError:
                    changed.patch = None
                changed.hunks = _parse_hunks(changed.patch or "")

            return {
                "base_sha": base_sha,
                "head_sha": commit_sha,
                "parent_shas": parents,
                "is_merge": len(parents) > 1,
                "changed_files": changed_files,
                "comparison_note": (
                    "Merge commit compared with its first parent; other parents remain recorded."
                    if len(parents) > 1 else None
                ),
            }

        return await self._run_blocking(_read)

    async def compare_branches(self, base_branch: str, head_branch: str) -> BranchComparison:
        """Compare branch ancestry from their actual merge base."""
        def _read() -> BranchComparison:
            repo = self._get_repo()
            base_ref = self._resolve_ref(base_branch)
            head_ref = self._resolve_ref(head_branch)
            base_sha = repo.commit(base_ref).hexsha
            head_sha = repo.commit(head_ref).hexsha
            merge_base = repo.git.merge_base(base_ref, head_ref).strip()
            if not merge_base:
                raise ValueError("Branches do not share an ancestor")

            base_only = [commit.hexsha for commit in repo.iter_commits(f"{merge_base}..{base_ref}")]
            head_only = [commit.hexsha for commit in repo.iter_commits(f"{merge_base}..{head_ref}")]
            base_diff = self._diff(repo, merge_base, base_sha)
            head_diff = self._diff(repo, merge_base, head_sha)
            return BranchComparison(
                base_branch=base_branch,
                head_branch=head_branch,
                base_sha=base_sha,
                head_sha=head_sha,
                merge_base_sha=merge_base,
                base_only_shas=base_only,
                head_only_shas=head_only,
                base_changed_files=base_diff.changed_files,
                head_changed_files=head_diff.changed_files,
            )

        return await self._run_blocking(_read)

    async def get_file_content(self, file_path: str, commit_sha: str = "HEAD") -> str | None:
        """Get file content at a specific commit without touching the worktree."""
        if not is_safe_file_path(str(self.mirror_dir), file_path):
            return None

        def _read() -> str | None:
            try:
                commit = self._get_repo().commit(commit_sha)
                blob = commit.tree[file_path]
                # Guard against memory exhaustion on huge blobs (e.g. vendored
                # binaries, model weights, lockfiles in the millions of lines).
                # 5 MiB of text is more than any explanation needs.
                if blob.size and blob.size > MAX_BLOB_SIZE_BYTES:
                    return None
                return blob.data_stream.read().decode("utf-8", errors="replace")
            except Exception:
                return None

        return await self._run_blocking(_read)

    async def get_file_content_lines(self, file_path: str, start: int, end: int, commit_sha: str = "HEAD") -> list[str]:
        """Get specific line range of a file."""
        content = await self.get_file_content(file_path, commit_sha)
        if content is None:
            return []
        lines = content.split("\n")
        return lines[max(0, start - 1):end]

    async def get_file_hashes(
        self,
        commit_sha: str,
        file_paths: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, str]:
        """Compute content hashes for a snapshot or a bounded set of its files."""
        def _read() -> dict[str, str]:
            commit = self._get_repo().commit(commit_sha)
            blobs = commit.tree.traverse() if file_paths is None else (
                commit.tree[path] for path in file_paths
            )
            hashes: dict[str, str] = {}
            for blob in blobs:
                if blob.type != "blob":
                    continue
                # Apply blob size limit to prevent OOM
                if blob.size and blob.size > MAX_BLOB_SIZE_BYTES:
                    logger.warning("blob_too_large_in_hashing", path=str(blob.path), size=blob.size)
                    continue
                path = str(blob.path)
                if not is_safe_file_path(str(self.mirror_dir), path):
                    raise ValueError("Invalid repository file path")
                hashes[path] = compute_content_hash(blob.data_stream.read())
            return hashes

        return await self._run_blocking(_read)

    async def get_changed_paths(self, base_sha: str, head_sha: str) -> list[str]:
        """List exact tree changes (including both sides of renames) without reading unchanged blobs."""
        def _read() -> list[str]:
            output = self._get_repo().git.diff(
                "--name-only",
                "-z",
                "--no-renames",
                f"{base_sha}..{head_sha}",
            )
            return [path for path in output.split("\x00") if path]

        return await self._run_blocking(_read)

    async def get_tree_sha(self, commit_sha: str) -> str:
        """Return the canonical Git tree object SHA for a commit."""
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit_sha):
            raise ValueError("Invalid commit SHA")

        def _read() -> str:
            return self._get_repo().commit(commit_sha).tree.hexsha

        return await self._run_blocking(_read)

    async def get_tree_blob_shas(self, commit_sha: str) -> dict[str, str]:
        """Return a mapping of safe repository path -> Git blob SHA via git ls-tree."""
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit_sha):
            raise ValueError("Invalid commit SHA")

        def _read() -> dict[str, str]:
            repo = self._get_repo()
            commit = repo.commit(commit_sha)
            output = repo.git.ls_tree("-r", "-z", commit.hexsha)
            blobs: dict[str, str] = {}
            for record in output.split("\x00"):
                metadata, sep, path = record.partition("\t")
                if not sep or not path:
                    continue
                fields = metadata.split()
                if len(fields) != 3 or fields[1] != "blob":
                    continue
                if not is_safe_file_path(str(self.mirror_dir), path):
                    continue
                blobs[path] = fields[2]
            return blobs

        return await self._run_blocking(_read)

    async def measure_source_snapshot(self, commit_sha: str) -> SourceSnapshotSize:
        """Sum Git blob sizes at one commit without checking out its files."""
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit_sha):
            raise ValueError("Invalid commit SHA")

        def _read() -> SourceSnapshotSize:
            repo = self._get_repo()
            commit = repo.commit(commit_sha)
            output = repo.git.ls_tree("-r", "-l", "-z", commit.hexsha)
            byte_count = 0
            file_count = 0
            for record in output.split("\x00"):
                metadata, separator, _ = record.partition("\t")
                if not separator:
                    continue
                fields = metadata.split()
                if len(fields) != 4 or fields[1] != "blob" or fields[3] == "-":
                    continue
                byte_count += int(fields[3])
                file_count += 1
            return SourceSnapshotSize(byte_count=byte_count, file_count=file_count)

        return await self._run_blocking(_read)

    async def measure_mirror_storage(self) -> MirrorStorageSize:
        """Sum regular files in the persistent mirror without following links."""
        def _raise_walk_error(error: OSError) -> None:
            raise error

        def _read() -> MirrorStorageSize:
            if not self.mirror_dir.is_dir():
                raise FileNotFoundError(f"Git mirror does not exist: {self.mirror_dir}")
            byte_count = 0
            for root, directories, files in os.walk(
                self.mirror_dir,
                followlinks=False,
                onerror=_raise_walk_error,
            ):
                root_path = Path(root)
                directories[:] = [
                    name for name in directories
                    if not (root_path / name).is_symlink()
                ]
                for name in files:
                    try:
                        info = (root_path / name).lstat()
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        byte_count += info.st_size
            return MirrorStorageSize(byte_count=byte_count)

        return await self._run_blocking(_read)

    async def analyze_structure(self, commit_sha: str | None = None) -> RepoStructure:
        """Inspect repository structure: files, languages, folders, manifests, and entry points."""
        max_file_bytes = getattr(get_settings(), "max_index_file_bytes", 2 * 1024 * 1024)

        def _read() -> RepoStructure:
            repo = self._get_repo()
            sha = commit_sha or repo.head.commit.hexsha
            tree = repo.commit(sha).tree
            structure = RepoStructure(commit_sha=sha)
            folders_seen: set[str] = set()

            for blob in tree.traverse():
                if blob.type != "blob":
                    continue
                path = str(blob.path).replace("\\", "/")
                if is_ignored_repo_path(path):
                    structure.skipped_ignored_files += 1
                    continue

                blob_size = getattr(blob, "size", 0) or 0
                if isinstance(blob_size, int) and blob_size > max_file_bytes:
                    structure.skipped_large_or_binary_files += 1
                    continue

                lang = detect_language(path)
                if lang is None:
                    # Guard against binary assets masquerading without extension or unknown suffixes
                    try:
                        head = blob.data_stream.read(512)
                        if isinstance(head, (bytes, bytearray)) and b"\x00" in head:
                            structure.skipped_large_or_binary_files += 1
                            continue
                    except Exception:
                        pass

                structure.file_paths.append(path)
                if "/" in path:
                    top_folder = path.split("/", 1)[0]
                    folders_seen.add(top_folder)
                    parent_dir = str(Path(path).parent).replace("\\", "/")
                    if parent_dir != ".":
                        folders_seen.add(parent_dir)

                if lang:
                    structure.languages[lang] = structure.languages.get(lang, 0) + 1

                basename = Path(path).name
                if basename.lower() in ENTRY_POINT_NAMES:
                    structure.entry_points.append(path)
                if basename in BUILD_FILES:
                    structure.build_files.append(path)
                if any(path.startswith(ci_dir) or ci_dir in path for ci_dir in CI_DIRS) or basename in CI_FILES:
                    structure.ci_files.append(path)
                if any(p in path.lower() for p in TEST_PATTERNS):
                    structure.test_files.append(path)
                if any(p in path.upper() for p in DOC_PATTERNS) or path.endswith(".md"):
                    structure.doc_files.append(path)
                if any(p in path.lower() for p in CONFIG_PATTERNS) or basename.startswith("."):
                    structure.config_files.append(path)
                if basename in ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml"):
                    structure.manifest_files.append(path)

            structure.folders = sorted(folders_seen)
            logger.info(
                "analyzed_structure",
                commit=sha[:12],
                files=len(structure.file_paths),
                folders=len(structure.folders),
                skipped_ignored=structure.skipped_ignored_files,
                skipped_large_or_binary=structure.skipped_large_or_binary_files,
                languages=structure.languages,
            )
            return structure

        return await self._run_blocking(_read)

    async def get_reachable_shas(self, branch: str | None = None) -> list[str]:
        """Return current branch ancestry without loading diffs or commit stats."""
        def _read() -> list[str]:
            repo = self._get_repo()
            ref = self._resolve_ref(branch) if branch else "HEAD"
            return repo.git.rev_list(ref).splitlines()

        return await self._run_blocking(_read)

    async def contains_commit(self, branch: str, commit_sha: str) -> bool:
        """Return True when commit_sha is reachable from branch."""
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit_sha):
            raise ValueError("Invalid commit SHA")
        ref = self._resolve_ref(branch)

        def _check() -> bool:
            try:
                self._get_repo().git.merge_base("--is-ancestor", commit_sha, ref)
                return True
            except git.GitCommandError:
                return False

        return await self._run_blocking(_check)

    @staticmethod
    def _parse_batch_git_log(raw_output: str) -> list[dict]:
        """Parse output from ``git log --format=%x1e... --numstat`` in one pass."""
        commits: list[dict] = []
        for record in raw_output.split("\x1e"):
            if not record.strip():
                continue
            parts = record.split("\x1f", 6)
            if len(parts) < 6:
                continue
            sha = parts[0].strip()
            parent_line = parts[1].strip()
            author_name = parts[2].strip()
            author_email = parts[3].strip()
            committed_at = parts[4].strip() or None
            message = parts[5]
            numstat_raw = parts[6] if len(parts) > 6 else ""

            parent_shas = parent_line.split() if parent_line else []
            additions = 0
            deletions = 0
            files_changed: list[str] = []
            for stat_line in numstat_raw.splitlines():
                if not stat_line.strip():
                    continue
                stat_parts = stat_line.split("\t", 2)
                if len(stat_parts) != 3:
                    continue
                add_str, del_str, path = stat_parts
                if add_str.isdigit():
                    additions += int(add_str)
                if del_str.isdigit():
                    deletions += int(del_str)
                if path:
                    files_changed.append(path)

            commits.append({
                "sha": sha,
                "message": message,
                "author_name": author_name,
                "author_email": author_email,
                "committed_at": committed_at,
                "parent_shas": parent_shas,
                "is_merge": len(parent_shas) >= 2,
                "stats_additions": additions,
                "stats_deletions": deletions,
                "files_changed": files_changed,
            })
        return commits

    def _read_commit_history(
        self,
        repo: Repo,
        branch: str | None,
        limit: int | None,
        *,
        include_stats: bool,
        since_sha: str | None,
    ) -> list[dict]:
        if since_sha and not re.fullmatch(r"[0-9a-fA-F]{40,64}", since_sha):
            raise ValueError("Invalid previous commit SHA")
        ref = self._resolve_ref(branch) if branch else "HEAD"
        revision = f"{since_sha}..{ref}" if since_sha else ref

        # Fast path for real GitPython Repo: 1 git log call avoids spawning N subprocesses via commit.stats.
        if isinstance(repo, Repo):
            fmt = "%x1e%H%x1f%P%x1f%aN%x1f%aE%x1f%aI%x1f%B%x1f"
            base_args = ["--no-renames", f"--format={fmt}"]
            if limit is not None:
                base_args.extend(["-n", str(limit)])
            if include_stats:
                base_args.append("--numstat")
            try:
                raw = repo.git.log(revision, *base_args)
            except git.GitCommandError:
                if not since_sha:
                    raise
                raw = repo.git.log(ref, *base_args)
            return self._parse_batch_git_log(raw)

        try:
            git_commits = list(repo.iter_commits(revision, max_count=limit))
        except git.GitCommandError:
            if not since_sha:
                raise
            git_commits = list(repo.iter_commits(ref, max_count=limit))

        commits = []
        for commit in git_commits:
            stats = commit.stats if include_stats else None
            commits.append({
                "sha": commit.hexsha,
                "message": commit.message,
                "author_name": commit.author.name or "",
                "author_email": commit.author.email or "",
                "committed_at": commit.committed_datetime.isoformat() if commit.committed_datetime else None,
                "parent_shas": [p.hexsha for p in commit.parents],
                "is_merge": len(commit.parents) >= 2,
                "stats_additions": stats.total["insertions"] if stats else 0,
                "stats_deletions": stats.total["deletions"] if stats else 0,
                "files_changed": list(stats.files.keys()) if stats else [],
            })
        return commits

    async def get_commit_history(
        self,
        branch: str | None = None,
        limit: int | None = None,
        *,
        include_stats: bool = True,
        since_sha: str | None = None,
    ) -> list[dict]:
        """Get branch history, optionally limited to commits after a known head."""
        return await self._run_blocking(
            lambda: self._read_commit_history(
                self._get_repo(),
                branch,
                limit,
                include_stats=include_stats,
                since_sha=since_sha,
            )
        )

    async def get_branch_history_snapshot(
        self,
        branch: str | None = None,
        limit: int | None = None,
        *,
        include_stats: bool = True,
        since_sha: str | None = None,
    ) -> tuple[list[dict], list[str]]:
        """Read new history and reachable ancestry from one pinned Git state."""
        def _read() -> tuple[list[dict], list[str]]:
            repo = self._get_repo()
            history = self._read_commit_history(
                repo,
                branch,
                limit,
                include_stats=include_stats,
                since_sha=since_sha,
            )
            ref = self._resolve_ref(branch) if branch else "HEAD"
            return history, repo.git.rev_list(ref).splitlines()

        return await self._run_blocking(_read)

    def cleanup(self) -> None:
        """Remove the mirror directory."""
        if self._repo is not None:
            self._repo.close()
            self._repo = None
        if self.mirror_dir.exists():
            shutil.rmtree(self.mirror_dir, ignore_errors=True)
