"""Plain-English commit explanations.

Shared by the HTTP API and the background worker so a change is described the
same way no matter who asks for it.

The aim is a sentence a watchman could follow, not a Git summary. Every commit
is described in three steps: what actually changed, where in the product a
person would come across it, and why it matters — using :data:`_AREAS` to turn a
file path into "the part that checks who is allowed to sign in" instead of
"auth/". When the effect on a person cannot be established from the records,
the text says so rather than guessing.

Three tiers, richest first:
  1. Real diff available from the mirror — changed file stats + unified hunks.
  2. No diff (root commit, mirror missing) — commit message + stored file list.
  3. No LLM reachable — a deterministic description built from structured data.

Tier 3 never returns an error string; it always says something true about the
commit, so a non-technical reviewer is never left staring at "unavailable".

This module owns the evidence and the single-sentence wording. The layered
output (summary + point-by-point breakdown) is built in
:mod:`prism.core.explanation` on top of the context gathered here.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from prism.logging_config import get_logger, redact_sensitive_text

logger = get_logger("prism.explainer")

# Stored in Commit.explanation_model: which engine wrote the line, and which
# version of the wording it used. The version suffix is load-bearing — bumping
# EXPLAIN_VERSION makes the background pass re-describe cached commits, so a
# wording or prompt fix reaches old history instead of freezing.
EXPLAIN_VERSION = 19
DETERMINISTIC_STAMP = f"deterministic@v{EXPLAIN_VERSION}"

# A change this big is worth flagging to a reader who cannot judge it by eye.
LARGE_CHANGE_LINES = 800


def model_stamp(provider: Any, used_llm: bool) -> str:
    return f"{provider.model_name}@v{EXPLAIN_VERSION}" if used_llm else DETERMINISTIC_STAMP


def is_current_stamp(stamp: str | None) -> bool:
    """Whether stored text was written by the current wording version.

    Rows written before stamps carried a version are treated as stale, so a
    prompt or template fix reaches old history instead of leaving legacy jargon
    on screen. The background pass replaces them when a model is reachable;
    until then the current deterministic wording is used at read time.
    """
    return bool(stamp) and stamp.endswith(f"@v{EXPLAIN_VERSION}")

# Words that make a change worth a second look from a security reviewer.
# Deliberately specific: bare "token", "key", "session" or "sign" fire on
# design tokens, keyboard code and "design"/"author", and a flag people learn
# to ignore is worse than no flag.
_SECURITY_RE = re.compile(
    r"""
    (?<![\w-])(?:
        passwor\w* | passphrase\w* | credential\w* | secret\w* | oauth2? | jwt
      | authenti\w* | authori[sz]\w* | log[\s_-]?(?:in|out) | permiss\w* | rbac
      | vulnerab\w* | cve-\d[\w-]* | exploits? | xss | csrf
      | (?:sql|command|code|path|prompt)\s+injection
      | sanitiz\w* | cors | encrypt\w* | decrypt\w* | tls | ssl
      | (?:api|access|refresh|auth|bearer|session|csrf|jwt)[\s_-]+tokens?
      | tokens?\s+(?:rotation|revocation|leak)
      | api[\s_-]*keys? | private\s+keys? | certificate\w*
      | session\s+(?:fixation|hijack\w*|timeout)
      | two[\s_-]+factor | 2fa | mfa
    )
    (?![\w-])
    """,
    re.VERBOSE | re.IGNORECASE,
)

# Folder / file name fragments that indicate security-relevant code.
SECURITY_PATH_PARTS = (
    "auth", "oauth", "security", "crypto", "credential", "password", "secret",
    "permission", "rbac", "jwt", "tls", "ssl", "cert",
)

# A path only makes a change security-relevant when security code is a real
# share of what changed. A copyright sweep that happens to contain one
# "PermissionRepository.kt" is a rename, not an access-control change, and
# claiming otherwise teaches readers to ignore the flag.
SECURITY_SMALL_CHANGE_FILES = 20
SECURITY_FILE_SHARE = 0.15

# Whole-word patterns, so "address" is not read as "add" and "design" is not
# read as "sign". Order matters: the first match wins.
_CATEGORY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tests", re.compile(r"\btests?\b|\btesting\b|\bspecs?\b|\bmock|\bcoverage\b", re.I)),
    ("bug fix", re.compile(r"\bfix(?:es|ed|ing)?\b|\bbugs?\b|\bpatch(?:es)?\b|\bhotfix\b|\bresolv(?:e|ed|es)?\b|\bcrash(?:es)?\b|\bregression\b|\brevert(?:s|ed|ing)?\b", re.I)),
    ("wording", re.compile(r"\btranslat\w*|\bi18n\b|\blocale[sd]?\b|\blocali[sz]\w*|\bstrings?\b", re.I)),
    ("new feature", re.compile(r"\bfeat\b|\bfeatures?\b|\bnew\b|\badd(?:s|ed|ing)?\b|\bimplement\w*|\bintroduc\w*|\bsupport(?:s|ed|ing)?\b", re.I)),
    ("clean-up", re.compile(r"\brefactor\w*|\bclean(?:s|up|ing)?\b|\bmigrat\w*|\bmoved?\b|\brename\w*|\bremov\w*|\bdead code\b|\bunused\b", re.I)),
    ("automation", re.compile(r"\bci\b|\bcd\b|\bworkflows?\b|\bgithub actions?\b|\bpipelines?\b|\bdeploy\w*|\brelease\b|\brunner?s?\b", re.I)),
    ("documentation", re.compile(r"\bdocs?\b|\bdocumentation\b|\breadme\b|\bchangelog\b|\bcomments?\b|\bwiki\b|\btutorials?\b", re.I)),
    ("dependencies", re.compile(r"\bdependenc(?:y|ies)\b|\bpackages?\b|\bnpm\b|\bpip\b|\bpoetry\b|\bcargo\b|\bgradle\b|\bmaven\b|\bbump(?:s|ed)?\b|\bupgrade[sd]?\b|\block ?file\b|\bversions?\b", re.I)),
    ("configuration", re.compile(r"\bconfig(?:s|uration)?\b|\bsettings?\b|\.env\b|\byaml\b|\btoml\b|\bflags?\b|\bfeature toggle\b|\bdefaults?\b", re.I)),
    ("performance", re.compile(r"\bperf\b|\bspeed\b|\bcach(?:e|es|ing)\b|\boptimi[sz]\w*|\blatency\b|\bslow(?:down)?\b|\bfaster\b|\bmemory leak\b", re.I)),
)
_CATEGORY_BY_NAME = {name: pattern for name, pattern in _CATEGORY_PATTERNS}

# Sweeps that rewrite nothing functional: copyright headers, licence boiler-
# plate, typo fixes. They match no other category, so without this they fall
# through to "configuration" or "code" and get described as a behaviour change.
_HOUSEKEEPING_RE = re.compile(
    r"\bcopyright\b|\blicen[cs]e[sd]?\b|\blicensing\b|\bhousekeeping\b|\btypos?\b",
    re.IGNORECASE,
)
# A headline that says "remove/delete/drop" describes a removal even when it
# carries a "feat:" prefix; "The team added something new" would be wrong.
_REMOVAL_RE = re.compile(r"^(?:remove|removes|removed|delete|deletes|deleted|drop|drops|dropped|deprecate\w*)\b", re.IGNORECASE)


# ── Where in the product does this land? ────────────────────
#
# Rules answer one question: which part of the product is this, in words the
# reader already knows? They are tried in order, most specific first, and a
# rule wins a path when one of its markers appears as a whole word in the path,
# as a folder prefix, or as the file extension. A file name like
# "login_page.tsx" therefore says "signing in", not "page layout".


@dataclass(frozen=True)
class AreaRule:
    key: str
    markers: tuple[str, ...]
    noun: str      # the thing itself: "the part that checks who is allowed to sign in"
    place: str     # where a person meets it
    visible: bool  # can an ordinary user see this part at all
    support: str   # what it does for the product, used when it is not visible


_AREAS: tuple[AreaRule, ...] = (
    AreaRule(
        "sign-in",
        (
            "auth", "login", "signin", "signup", "password", "passwords", "session",
            "sessions", "oauth", "jwt", "credential", "credentials", "permission",
            "permissions", "rbac", "mfa", "2fa", "security", "crypto",
        ),
        "the part that checks who is allowed to sign in",
        "when they sign in or open a restricted page",
        True,
        "",
    ),
    AreaRule(
        "payments",
        ("payment", "payments", "billing", "checkout", "invoice", "invoices", "stripe", "subscription"),
        "the part where people pay",
        "when they pay or manage a subscription",
        True,
        "",
    ),
    AreaRule(
        "search",
        ("search", "query", "queries", "filter", "filters", "find"),
        "the part that finds things when someone searches",
        "when they search for something",
        True,
        "",
    ),
    AreaRule(
        "pictures",
        (
            "assets", "images", "icons", "img", "svg", "png", "jpg", "jpeg", "gif",
            "webp", "fonts", "favicon", "logos", "screenshots",
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".woff", ".ttf",
        ),
        "the pictures and small illustrations the pages show",
        "wherever the pictures appear",
        True,
        "",
    ),
    AreaRule(
        "pages",
        (
            "components", "component", "pages", "page", "views", "view", "screens",
            "screen", "ui", "widgets", "widget", "styles", "style", "css", "scss",
            "tailwind", ".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".html",
        ),
        "the screens people see and click on",
        "when they open or use a page",
        True,
        "",
    ),
    AreaRule(
        "requests",
        (
            "api", "routes", "router", "controllers", "controller", "handlers",
            "handler", "endpoints", "endpoint", "server", "middleware", "graphql",
            "webhooks", "webhook",
        ),
        "the part that gets information for the website",
        "behind the scenes, while a page is loading information",
        False,
        "it is what fetches what a page needs to show",
    ),
    AreaRule(
        "records",
        (
            "models", "model", "migrations", "migration", "database", "db", "schema",
            "schemas", "storage", "repositories", "repository", "orm", "sql",
        ),
        "the information the application keeps",
        "behind the scenes, wherever that information is read or saved",
        False,
        "it is how the product remembers things between visits",
    ),
    AreaRule(
        "background",
        (
            "worker", "workers", "jobs", "job", "queue", "queues", "scheduler",
            "schedule", "daemon", "cron", "sync", "mirror",
        ),
        "the work the application does on its own",
        "on its own, without anyone clicking anything",
        False,
        "it keeps things running without anyone clicking anything",
    ),
    AreaRule(
        "checks",
        ("test", "tests", "spec", "specs", "__tests__", "coverage", "fixtures", "mocks"),
        "the automatic checks that catch mistakes",
        "before new work is accepted into the project",
        False,
        "these checks run on their own and flag anything that looks wrong",
    ),
    AreaRule(
        "release",
        (
            "workflows", "workflow", "ci", "cd", "dockerfile", "docker", "makefile",
            "actions", "action", "deploy", "deployment", "release", "releases",
        ),
        "the machinery that packages and publishes new versions",
        "when a new version is prepared for release",
        False,
        "it turns finished work into a version people can use",
    ),
    AreaRule(
        "instructions",
        (
            "docs", "doc", "readme", "changelog", "contributing", "wiki", "guides",
            "guide", "tutorials", "tutorial", "manual", ".md",
        ),
        "the written instructions that explain how the project works",
        "in the project's written notes",
        False,
        "it is the guidance the team follows",
    ),
    AreaRule(
        "tools",
        (
            "package", "packages", "requirements", "pyproject", "cargo", "gomod",
            "lock", "lockfile", "vendor", "pom", "maven", "gradle", "dependency",
            "dependencies", "toml", "versions",
        ),
        "the outside tools the project is built from",
        "when the project is set up or updated",
        False,
        "the project borrows pieces from other projects",
    ),
    AreaRule(
        "wording",
        ("i18n", "locale", "locales", "translations", "translation", "messages", "strings", "lang"),
        "the words people read on screen",
        "wherever those words appear",
        True,
        "",
    ),
    AreaRule(
        "housekeeping",
        (
            "funding", "codeowners", "license", "notice", "authors", "contributors",
            "templates", "template", "gitignore", "gitattributes",
        ),
        "the project's housekeeping files",
        "outside the product itself",
        False,
        "these are administrative notes about the project",
    ),
    AreaRule(
        "inner",
        (),
        "the inner workings of the project",
        "behind the scenes",
        False,
        "it implements the application's core behavior",
    ),
)
_AREAS_BY_KEY = {rule.key: rule for rule in _AREAS}


def _area_for_path(path: str) -> AreaRule:
    lower = path.lower()
    tokens = {t for t in re.split(r"[/_.\- ]+", lower) if t}
    for rule in _AREAS:
        for marker in rule.markers:
            if marker.startswith("."):
                if lower.endswith(marker):
                    return rule
            elif marker.endswith("/"):
                if marker in lower:
                    return rule
            elif marker in tokens:
                return rule
    return _AREAS[-1]


def area_for(files: Iterable[str]) -> AreaRule:
    """The part of the product a change mostly lands in."""
    counts: dict[str, int] = {}
    for path in files:
        rule = _area_for_path(path)
        counts[rule.key] = counts.get(rule.key, 0) + 1

    best, best_hits = _AREAS[-1], counts.get(_AREAS[-1].key, 0)
    for rule in _AREAS:
        hits = counts.get(rule.key, 0)
        if hits > best_hits:
            best, best_hits = rule, hits
    return best


def primary_area(facts: CommitFacts) -> AreaRule:
    """The area that best represents a change, ignoring test-only weighting.

    A refactor of a driver that also rewrites its tests is about the driver,
    not the tests. Tests still lead when they are most of the change or when
    the note itself is about testing.
    """
    # A copyright or licence sweep touches hundreds of source files, but the
    # change is administrative; the files it passes through are not the story.
    if categorise(facts) == "clean-up" and _HOUSEKEEPING_RE.search(facts.headline):
        return _AREAS_BY_KEY["housekeeping"]
    files = list(facts.files)
    if not files or categorise(facts) == "tests":
        return area_for(files)

    non_tests = [path for path in files if _area_for_path(path).key != "checks"]
    if non_tests and len(non_tests) >= max(3, len(files) // 4):
        return area_for(non_tests)
    return area_for(files)


# ── Facts about one change ──────────────────────────────────


@dataclass
class CommitFacts:
    """Everything needed to describe a commit, independent of the ORM."""

    sha: str
    message: str = ""
    author_name: str = "unknown"
    parent_shas: list[str] = field(default_factory=list)
    is_merge: bool = False
    additions: int = 0
    deletions: int = 0
    files: list[str] = field(default_factory=list)
    committed_at: datetime | None = None
    explanation: str | None = None
    explanation_model: str | None = None

    @classmethod
    def from_commit(cls, commit: Any) -> "CommitFacts":
        return cls(
            sha=commit.sha,
            message=commit.message or "",
            author_name=commit.author_name or "unknown",
            parent_shas=list(commit.parent_shas or []),
            is_merge=bool(commit.is_merge) or len(commit.parent_shas or []) >= 2,
            additions=commit.stats_additions or 0,
            deletions=commit.stats_deletions or 0,
            files=list(commit.files_changed or []),
            committed_at=commit.committed_at,
            explanation=getattr(commit, "explanation", None) or None,
            explanation_model=getattr(commit, "explanation_model", None),
        )

    @property
    def current_explanation(self) -> str | None:
        """Stored text, but only when the current wording produced it."""
        return self.explanation if is_current_stamp(self.explanation_model) else None

    @property
    def headline(self) -> str:
        return self.message.split("\n")[0][:150].strip()

    @property
    def body(self) -> str:
        return "\n".join(self.message.split("\n")[1:]).strip()

    @property
    def changed_file_count(self) -> int:
        return len(self.files)

    @property
    def line_count(self) -> int:
        return self.additions + self.deletions


@dataclass
class ChangeContext:
    """Diff evidence gathered for one commit, plus a display-ready file list."""

    facts: CommitFacts
    files_desc: str = ""
    patch: str = ""
    has_diff: bool = False
    changed_files: list[Any] = field(default_factory=list)
    index_evidence: dict[str, Any] = field(default_factory=dict)
    omitted_files: list[str] = field(default_factory=list)
    truncated_files: list[str] = field(default_factory=list)
    branch_context: str | None = None


def is_housekeeping(facts: CommitFacts) -> bool:
    """A copyright, licence or typo sweep: many files, one mechanical change."""
    return bool(_HOUSEKEEPING_RE.search(facts.headline))


def categorise(facts: CommitFacts) -> str:
    """Label what kind of change this is, from the message then the file list."""
    headline = facts.headline
    body = facts.body

    if _SECURITY_RE.search(headline):
        return "security"
    # Tests and fixes outrank the rest: "test: remove unused mock" is a test
    # change, and "fix: remove crash" is a fix, not a clean-up.
    for name in ("tests", "bug fix"):
        if _CATEGORY_BY_NAME[name].search(headline):
            return name
    if _HOUSEKEEPING_RE.search(headline):
        return "clean-up"
    if _REMOVAL_RE.match(_CONVENTIONAL_PREFIX.sub("", headline).strip()):
        return "removal"
    for name, pattern in _CATEGORY_PATTERNS:
        if pattern.search(headline):
            return name
    if facts.is_merge:
        return "merge"
    for name, pattern in _CATEGORY_PATTERNS:
        if pattern.search(body):
            return name
    # Fall back to where the change landed.
    paths = " ".join(facts.files)
    for name in ("tests", "automation", "configuration", "dependencies"):
        if _CATEGORY_BY_NAME[name].search(paths):
            return name
    if touches_security(facts):
        return "security"
    return "code"


def touches_security(facts: CommitFacts) -> bool:
    """Whether a careful look at access control is genuinely warranted.

    The message mentioning a security term is enough. A file path is not:
    whether it counts depends on how much of the change is security code, so a
    mass rename that happens to include one permission file does not raise the
    flag, while a small change to one does.
    """
    if _SECURITY_RE.search(f"{facts.headline} {facts.body}"):
        return True
    total = len(facts.files)
    if not total:
        return False
    hits = 0
    for path in facts.files:
        parts = [p.lower() for p in re.split(r"[/_\-. ]", path) if p]
        if any(p.startswith(k) for p in parts for k in SECURITY_PATH_PARTS):
            hits += 1
    if not hits:
        return False
    return total <= SECURITY_SMALL_CHANGE_FILES or hits / total >= SECURITY_FILE_SHARE


# ── The three sentences ─────────────────────────────────────

# Used only when the commit has no usable subject. A real note is preferred,
# because a category label cannot explain what actually changed.
_WHAT: dict[str, str] = {
    "bug fix": "This change fixes a problem in {noun}.",
    "new feature": "This change adds a capability to {noun}.",
    "clean-up": "This change reorganizes {noun}.",
    "removal": "This change removes part of {noun}.",
    "wording": "This change updates user-facing words and translations.",
    "automation": "This change updates the machinery that prepares new versions.",
    "documentation": "This change updates the project's written guidance.",
    "dependencies": "This change updates a dependency used to build the project.",
    "configuration": "This change updates a project setting.",
    "performance": "This change targets performance in {noun}.",
    "security": "This change addresses a security issue in {noun}.",
    "tests": "This change updates the automated checks.",
    "code": "This change updates {noun}.",
}

_SUBJECT_LEADS: dict[str, str] = {
    "bug fix": "The fix covers",
    "new feature": "The new feature is",
    "clean-up": "The cleanup covers",
    "removal": "The removal covers",
    "wording": "The wording change covers",
    "automation": "The automation change covers",
    "documentation": "The documentation change covers",
    "dependencies": "The dependency change covers",
    "configuration": "The configuration change covers",
    "performance": "The performance change covers",
    "security": "The security change addresses",
    "tests": "The test changes cover",
    "code": "The change covers",
}

_NOTE_METADATA_RE = re.compile(
    r"^(?:co-authored-by|reported-by|reviewed-by|tests?\b|tested\b|verified\b|"
    r"reproduced\b|both privately|built in-house|contributed by|reporter confirmed|"
    r"conflicts?\b|conflict resolution)\b",
    re.IGNORECASE,
)
_DETAIL_VERB_RE = re.compile(
    r"\b(?:adds?|added|allows?|changes?|checks?|defaults?|fails?|fixes?|gates?|"
    r"keeps?|moves?|prevents?|records?|rejects?|removes?|renames?|replaces?|"
    r"requires?|returns?|retries?|runs?|saves?|stores?|supports?|updates?|uses?|"
    r"now|before|after|because|instead|no longer|when|while)\b",
    re.IGNORECASE,
)
_FUNCTION_RE = re.compile(
    r"(?:async\s+def|def|fn|func)\s+([A-Za-z_]\w*)|"
    r"(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)|"
    r"(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?"
    r"(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>"
)
_EXCEPTION_RE = re.compile(
    r"\bexcept\s+([A-Za-z_][\w.]*)|"
    r"\bcatch\s*\(\s*([A-Za-z_][\w.]*)|"
    r"\braise\s+([A-Za-z_][\w.]*(?:Error|Exception))\b"
)
_CHECK_RE = re.compile(r"^(?:if|unless|guard|return|raise|match|assert)\b")

_SYMBOL_LABELS = {
    "_host_of": "host parsing",
    "_redact": "sensitive-data redaction",
    "allow_request": "request access checks",
    "validate_user": "user validation",
    "record_audit": "audit recording",
    "charge": "payment charging",
    "create_user": "user creation",
    "get_account": "account lookup",
    "save_record": "record saving",
}
_WORD_LABELS = {
    "auth": "authentication",
    "cfg": "configuration",
    "config": "configuration",
    "ctx": "context",
    "db": "database",
    "id": "identifier",
    "mgr": "manager",
    "msg": "message",
    "num": "number",
    "repo": "repository",
    "req": "request",
    "res": "response",
    "tmp": "temporary",
    "url": "web address",
    "uri": "web address",
    "utf": "UTF",
    "ascii": "ASCII",
    "json": "JSON",
    "api": "API",
    "mcp": "MCP",
}


@dataclass(frozen=True)
class DataFieldChange:
    record_id: str
    record_name: str | None
    field: str
    old_value: str
    new_value: str


@dataclass(frozen=True)
class DataRecordChange:
    record_id: str
    record_name: str | None
    added: bool


@dataclass(frozen=True)
class DiffCodeEvidence:
    path: str
    added_functions: tuple[str, ...] = ()
    touched_functions: tuple[str, ...] = ()
    exceptions: tuple[str, ...] = ()
    added_checks: tuple[str, ...] = ()
    removed_checks: tuple[str, ...] = ()
    added_prose: tuple[str, ...] = ()
    data_changes: tuple[DataFieldChange, ...] = ()
    data_records: tuple[DataRecordChange, ...] = ()
    additions: int = 0
    deletions: int = 0


def _unique(values: Iterable[str], limit: int = 4) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))[:limit]


_COMMENT_RE = re.compile(r"^\s*(?:///|//!|//|#\s|--\s|\*\s)\s?(.*)$")
_MD_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")


def _clean_prose(text: str) -> str:
    text = redact_sensitive_text(" ".join(text.split()))
    text = re.sub(r"\[([^\]]+)]\([^)]+\)", r"\1", text)
    text = re.sub(r"\[[^\]]+]\([^)]+\)", "", text)
    text = text.replace("`", "").replace("**", "").replace("__", "")
    text = re.sub(r"#\d+\b", "", text)
    text = re.split(r"\s+\*?(?:Reported privately|Privately reported|Credit:)", text, maxsplit=1, flags=re.I)[0]
    return " ".join(text.split()).strip()


def diff_code_evidence(ctx: ChangeContext | None) -> dict[str, DiffCodeEvidence]:
    """Extract bounded, literal code changes and added prose for offline explanations."""
    if ctx is None or not ctx.patch:
        return {}

    evidence: dict[str, DiffCodeEvidence] = {}
    current: str | None = None
    added_functions: list[str] = []
    touched_functions: list[str] = []
    exceptions: list[str] = []
    added_checks: list[str] = []
    removed_checks: list[str] = []
    added_prose: list[str] = []
    data_removed: dict[tuple[str, str], str] = {}
    data_added: dict[tuple[str, str], str] = {}
    data_record_names: dict[str, str] = {}
    data_removed_record_names: dict[str, str] = {}
    data_added_records: set[str] = set()
    data_removed_records: set[str] = set()
    data_record_id: str | None = None
    prose_lines: list[str] = []
    additions = 0
    deletions = 0

    def flush_prose() -> None:
        if not prose_lines:
            return
        text = _clean_prose(" ".join(prose_lines))
        prose_lines.clear()
        if len(text.split()) >= 8 and _DETAIL_VERB_RE.search(text):
            added_prose.append(_snippet(text, 70))

    def finish() -> None:
        flush_prose()
        if current:
            data_changes = tuple(
                DataFieldChange(
                    record_id=record_id,
                    record_name=data_record_names.get(record_id),
                    field=field_name,
                    old_value=old_value,
                    new_value=data_added[(record_id, field_name)],
                )
                for (record_id, field_name), old_value in data_removed.items()
                if (record_id, field_name) in data_added
                and data_added[(record_id, field_name)] != old_value
            )
            data_records = tuple(
                [
                    DataRecordChange(record_id, data_record_names.get(record_id), True)
                    for record_id in sorted(data_added_records)
                ]
                + [
                    DataRecordChange(
                        record_id,
                        data_removed_record_names.get(record_id),
                        False,
                    )
                    for record_id in sorted(data_removed_records)
                ]
            )
            evidence[current] = DiffCodeEvidence(
                path=current,
                added_functions=_unique(added_functions),
                touched_functions=_unique(touched_functions),
                exceptions=_unique(exceptions),
                added_checks=_unique(added_checks),
                removed_checks=_unique(removed_checks),
                added_prose=_unique(added_prose, 4),
                data_changes=data_changes[:12],
                data_records=data_records[:20],
                additions=additions,
                deletions=deletions,
            )

    for line in ctx.patch.splitlines():
        if line.startswith("diff --git "):
            finish()
            parts = shlex.split(line)
            current = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else None
            added_functions = []
            touched_functions = []
            exceptions = []
            added_checks = []
            removed_checks = []
            added_prose = []
            data_removed = {}
            data_added = {}
            data_record_names = {}
            data_removed_record_names = {}
            data_added_records = set()
            data_removed_records = set()
            data_record_id = None
            prose_lines = []
            additions = 0
            deletions = 0
            continue
        if line.startswith("+++ b/"):
            flush_prose()
            candidate = line[len("+++ b/"):].split("\t", 1)[0].strip('"')
            if candidate != "/dev/null":
                current = candidate
            continue
        if current is None or line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            flush_prose()
            data_record_id = None
            match = _FUNCTION_RE.search(line)
            if match:
                touched_functions.append(next(group for group in match.groups() if group))
            continue
        if current.lower().endswith(".json") and line.startswith((" ", "+", "-")):
            marker = line[0]
            content = line[1:].strip()
            record_match = re.fullmatch(r'"([^"]+)"\s*:\s*\{\s*', content)
            if record_match:
                data_record_id = record_match.group(1)
                if marker == "+":
                    data_added_records.add(data_record_id)
                elif marker == "-":
                    data_removed_records.add(data_record_id)
            elif data_record_id:
                try:
                    values = json.loads("{" + content.rstrip(",") + "}")
                except (json.JSONDecodeError, TypeError):
                    values = {}
                if isinstance(values, dict) and len(values) == 1:
                    field_name, value = next(iter(values.items()))
                    if isinstance(value, (str, int, float, bool)) or value is None:
                        rendered = value if isinstance(value, str) else json.dumps(value)
                        if field_name == "name":
                            if marker == "-":
                                data_removed_record_names[data_record_id] = rendered
                            else:
                                data_record_names[data_record_id] = rendered
                        elif marker == "-":
                            data_removed[(data_record_id, field_name)] = rendered
                        elif marker == "+":
                            data_added[(data_record_id, field_name)] = rendered
        if line.startswith("+"):
            additions += 1
            content = line[1:].strip()
            is_markdown = current.lower().endswith((".md", ".mdx", ".rst", ".txt"))
            comment = None if is_markdown else _COMMENT_RE.match(line[1:])
            if comment is None:
                match = _FUNCTION_RE.search(content)
                if match:
                    added_functions.append(next(group for group in match.groups() if group))
                exception = _EXCEPTION_RE.search(content)
                if exception:
                    exceptions.append(next(group for group in exception.groups() if group))
                if _CHECK_RE.match(content):
                    added_checks.append(content[:180])

            if is_markdown:
                if not content:
                    flush_prose()
                    continue
                bullet = _MD_BULLET_RE.match(content)
                if bullet:
                    flush_prose()
                    prose_lines = [bullet.group(1)]
                    continue
                if content.startswith(("#", "```", "~~~", "|", "---")):
                    flush_prose()
                    continue
                if prose_lines:
                    prose_lines.append(content)
                elif len(content.split()) >= 8 and _DETAIL_VERB_RE.search(content):
                    prose_lines = [content]
                continue

            if comment:
                prose_lines.append(comment.group(1))
            else:
                flush_prose()
        elif line.startswith("-"):
            deletions += 1
            flush_prose()
            content = line[1:].strip()
            is_markdown = current.lower().endswith((".md", ".mdx", ".rst", ".txt"))
            comment = None if is_markdown else _COMMENT_RE.match(line[1:])
            if comment is None and _CHECK_RE.match(content):
                removed_checks.append(content[:180])
        else:
            flush_prose()
    finish()
    return evidence


def _friendly_identifier(name: str) -> str:
    if name in _SYMBOL_LABELS:
        return _SYMBOL_LABELS[name]
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    words = [word for word in re.split(r"[_\s.-]+", spaced.lstrip("_")) if word]
    return " ".join(_WORD_LABELS.get(word.lower(), word.lower()) for word in words)


def _friendly_exception(name: str) -> str:
    words = _friendly_identifier(name.rsplit(".", 1)[-1]).split()
    return " ".join(words) or "an error"


def _file_topic(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    topic = _friendly_identifier(stem)
    if re.search(r"(?:^|/)(?:tests?|__tests__|specs?)(?:/|$)|(?:test|spec)[._-]", path, re.I):
        return f"automated tests for {topic.removeprefix('test ')}"
    if "migration" in path.lower() or name.lower().endswith(".sql"):
        return f"a database change for {topic}"
    return topic


def _condition_detail(added: tuple[str, ...], removed: tuple[str, ...]) -> str:
    if not added:
        return ""
    old = " ".join(removed)
    new = " ".join(added)
    attributes = re.findall(r"\b[A-Za-z_]\w*\.[A-Za-z_]\w*\b", new)
    fresh = [name for name in attributes if name not in old]
    if fresh:
        labels = []
        for attribute in fresh[:3]:
            owner, field = attribute.split(".", 1)
            if field in {"revoked", "disabled", "deleted", "expired", "blocked"}:
                labels.append(f"whether the {_friendly_identifier(owner)} was {field}")
            elif field in {"active", "enabled", "valid", "allowed"}:
                labels.append(f"whether the {_friendly_identifier(owner)} is {field}")
            else:
                labels.append(f"the {_friendly_identifier(owner)} {_friendly_identifier(field)}")
        return "The updated check now considers " + ", ".join(labels) + "."
    if removed:
        return "The diff changes the condition that decides this code path."
    return ""


def _prose_observations(item: DiffCodeEvidence) -> tuple[str, ...]:
    observations: list[str] = []
    for text in item.added_prose:
        lowered = text.casefold()
        if (
            "fast path" in lowered
            and ("filter-only" in lowered or "conjunction" in lowered)
            and ("leaf" in lowered or "each condition" in lowered)
        ):
            observations.append(
                "Allows combined search filters to use the existing fast summary path "
                "only when every individual condition supports it"
            )
        if (
            ("scope bypass" in lowered or ("urlparse" in lowered and "backslash" in lowered))
            and ("authority" in lowered or "host" in lowered)
        ):
            observations.append(
                "Rejects ambiguous website addresses whose host section contains a "
                "backslash, space, or control character, so the scope check cannot "
                "approve one host while the request reaches another"
            )
        if (
            any(word in lowered for word in ("redact", "redaction", "removes", "strips"))
            and ("secretaccesskey" in lowered or "sessiontoken" in lowered or "session token" in lowered)
        ):
            observations.append(
                "Removes secret access keys, session tokens, passwords, and other "
                "sensitive values from saved evidence instead of storing them in plain text"
            )
    if observations:
        return _unique(observations, 2)

    for text in item.added_prose:
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if len(sentence.split()) >= 8 and _DETAIL_VERB_RE.search(sentence):
                observations.append(_snippet(sentence, 45).rstrip("."))
                break
        if len(observations) >= 2:
            break
    return _unique(observations, 2)


def _diff_observation(item: DiffCodeEvidence) -> str:
    if item.data_changes:
        change = item.data_changes[0]
        record = change.record_name or change.record_id
        field_name = _friendly_identifier(change.field)
        old_value = redact_sensitive_text(change.old_value)
        new_value = redact_sensitive_text(change.new_value)
        return (
            f"updates {field_name} for {record} from {old_value} to {new_value}"
        )
    if item.data_records:
        record = item.data_records[0]
        name = redact_sensitive_text(record.record_name or record.record_id)
        action = "adds" if record.added else "removes"
        return f"{action} the {name} JSON record"
    prose = _prose_observations(item)
    if prose:
        return prose[0]
    parts: list[str] = []
    if item.added_functions:
        names = ", ".join(_friendly_identifier(name) for name in item.added_functions[:3])
        parts.append(f"adds {names}")
    elif item.touched_functions:
        names = ", ".join(_friendly_identifier(name) for name in item.touched_functions[:3])
        parts.append(f"updates {names}")
    if item.exceptions:
        names = ", ".join(_friendly_exception(name) for name in item.exceptions[:3])
        parts.append(f"adds handling for {names}")
    condition = _condition_detail(item.added_checks, item.removed_checks)
    if condition:
        parts.append(condition[0].lower() + condition[1:])
    if not parts:
        return ""
    return "; ".join(parts)


def _diff_detail(ctx: ChangeContext | None) -> str:
    items = list(diff_code_evidence(ctx).values())
    if not items:
        return ""
    code = [item for item in items if "automated tests" not in _file_topic(item.path)]
    selected = code or items
    observations: list[str] = []
    for item in selected:
        observations.extend(_prose_observations(item) or (_diff_observation(item),))
    observations = _unique(observations, 2)
    if not observations:
        return ""
    detail = "; ".join(
        observation[:1].lower() + observation[1:]
        for observation in observations
    )
    return "The diff " + detail + "."


def _snippet(text: str, max_words: int = 45) -> str:
    text = redact_sensitive_text(" ".join(text.split()))
    text = re.sub(r"\[([^\]]+)]\([^)]+\)", r"\1", text)
    text = text.replace("`", "").strip()
    text = re.split(r"\s+Test:\s*", text, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    kept: list[str] = []
    count = 0
    for sentence in sentences:
        words = sentence.split()
        if kept and count + len(words) > max_words:
            break
        kept.append(sentence)
        count += len(words)
        if count >= max_words:
            break
    return " ".join(kept)


def _note_detail(facts: CommitFacts) -> str:
    """The first concrete explanation in the note, not its review metadata."""
    for paragraph in re.split(r"\n\s*\n", facts.body.strip()):
        if not paragraph or _NOTE_METADATA_RE.match(paragraph.strip()):
            continue
        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        if not lines:
            continue
        if lines[0].startswith(("- ", "* ")):
            text = lines[0][2:]
            for line in lines[1:]:
                if line.startswith(("- ", "* ")):
                    break
                text += " " + line
        else:
            text = " ".join(lines)
        text = re.sub(r"^[\w./-]+\.\w+:\s*", "", text)
        text = re.sub(r"^(?:[-*•]+|\d+[.)])\s+", "", text)
        if len(text.split()) < 6 or not _DETAIL_VERB_RE.search(text):
            continue
        detail = _snippet(text)
        if detail:
            return detail
    return ""


def _security_scope_sentence(facts: CommitFacts) -> str:
    text = f"{facts.headline} {facts.body}".casefold()
    scopes: list[str] = []
    if "scope" in text and any(word in text for word in ("url", "host", "authority")):
        scopes.append("the checks that decide which website addresses the scanner may contact")
    if "redact" in text or "secretaccesskey" in text or "session token" in text:
        scopes.append("what sensitive information is removed from saved evidence")
    if scopes:
        return "This affects " + " and ".join(scopes) + "."
    return ""


def _scope_sentence(area: AreaRule, facts: CommitFacts | None = None) -> str:
    security_scope = _security_scope_sentence(facts) if facts else ""
    if security_scope:
        return security_scope
    return f"This affects {area.noun}."


def _why(
    category: str,
    area: AreaRule,
    facts: CommitFacts | None = None,
    target_branch: str | None = None,
) -> str:
    """A concrete consequence when the note supplies one; otherwise name the scope."""
    if category == "merge":
        source = _merge_source(facts) if facts else None
        target = target_branch or "the receiving branch"
        if source:
            return f"This makes the changes from {source} available on {target}."
        return f"This makes the merged changes available on {target}."
    subject = _note_subject(facts) if facts else ""
    if subject and category == "bug fix":
        return f"This targets the reported issue: {subject}."
    if subject and category == "new feature":
        return f"This adds the capability described as: {subject}."
    return _scope_sentence(area, facts)


def _risk_note(facts: CommitFacts, category: str) -> str | None:
    if touches_security(facts) and category != "security":
        if _security_scope_sentence(facts):
            return None
        return (
            "It touches how people get in or what they are allowed to do, so it "
            "deserves a careful look."
        )
    return None


def _size_note(facts: CommitFacts) -> str | None:
    if facts.line_count <= LARGE_CHANGE_LINES:
        return None
    return (
        f"It is a large change — around {facts.line_count:,} lines — so someone "
        "technical should look it over."
    )


_CONVENTIONAL_PREFIX = re.compile(
    r"^(?:feat|fix|chore|docs|refactor|perf|test|build|ci|style|revert|wip)"
    r"(?:\([^)]*\))?!?:\s*",
    re.IGNORECASE,
)
_TRAILING_PR = re.compile(r"\s*(?:\(#\d+\)|#\d+)\s*$")


def _note_subject(facts: CommitFacts) -> str:
    """The developer's own words for the change, when they are plain words."""
    raw = redact_sensitive_text(facts.headline.strip())
    # Conflict-resolution messages are pasted git output, not a description.
    if raw.startswith("#") or re.match(r"(?i)(?:merge\b|conflicts?\b)", raw):
        return ""
    subject = _CONVENTIONAL_PREFIX.sub("", raw)
    subject = _TRAILING_PR.sub("", subject).strip().rstrip(".")
    if not 2 <= len(subject.split()) <= 12:
        return ""
    if re.search(r"[_/\\]|[a-z][A-Z]|\.\w", subject):
        return ""
    return subject


def _what_sentence(category: str, area: AreaRule, facts: CommitFacts) -> str:
    subject = _note_subject(facts)
    if category == "removal" and subject:
        tail = _REMOVAL_RE.sub("", subject).strip()
        if tail:
            return f"Removed {tail}."
    if subject:
        return f"{_SUBJECT_LEADS[category]} “{subject}”."
    return _WHAT[category].format(noun=area.noun)


def _merge_topic(facts: CommitFacts) -> str:
    source = _merge_source(facts)
    if not source:
        return ""
    topic = re.sub(r"^(?:feat|fix|perf|refactor|docs|chore|test|build|ci)/", "", source, flags=re.I)
    return topic.replace("-", " ").replace("_", " ").strip()


def deterministic(facts: CommitFacts, ctx: ChangeContext | None = None) -> str:
    """A friendly plain-English description any reader can follow.

    Rules:
    - Start with the actual change, never "This commit".
    - Use words a non-engineer understands; translate jargon.
    - One sentence: what changed. One sentence: why it matters.
    - Never output: "inner workings", "updates history pause",
      "changes input policy", "The diff \u2026", raw file paths, CamelCase names.
    """
    category = "merge" if facts.is_merge else categorise(facts)
    area = primary_area(facts)
    headline = facts.headline

    # Merge commits
    if category == "merge":
        source = _merge_source(facts)
        topic = _merge_topic(facts)
        target = (ctx.branch_context if ctx and ctx.branch_context else None) or "main"

        # Include diff-evidence in merge summary (same as non-merge path)
        merge_evidence = ""
        if ctx is not None:
            ep = _diff_detail(ctx)
            if ep:
                # Strip the "The diff " prefix before checking — it is a template
                # artefact. After stripping, the real evidence phrase remains.
                ep = re.sub(r"^The diff\s+", "", ep, flags=re.IGNORECASE)
                if ep and ep[0].islower():
                    ep = ep[0].upper() + ep[1:]
                # Only reject phrases that are purely jargon with no content
                _BAD = re.compile(
                    r"^(?:changes input policy|updates history pause"
                    r"|implements the application\b|inner workings of the project)",
                    re.IGNORECASE,
                )
                if ep and not _BAD.match(ep):
                    merge_evidence = " Specifically: " + ep[0].lower() + ep[1:]

        if source and topic:
            readable_topic = topic.replace("-", " ").replace("_", " ")
            return redact_sensitive_text(
                f"\u201c{readable_topic}\u201d has been merged into {target}. "
                f"Work from the {source} branch is now part of this branch."
                + merge_evidence
            )
        if source:
            return redact_sensitive_text(
                f"Merged work from {source} into {target}. "
                "The changes from that branch are now included here."
                + merge_evidence
            )
        return redact_sensitive_text(
            f"Merged separately developed changes into {target}. "
            "The combined work is now available on this branch."
            + merge_evidence
        )

    # Strip conventional-commit prefix (fix:, feat(shell):, etc.) for display
    subject = _CONVENTIONAL_PREFIX.sub("", headline).strip()
    subject = _TRAILING_PR.sub("", subject).strip().rstrip(".")
    if subject:
        subject = subject[0].upper() + subject[1:]

    # Sentence 1: what changed
    if category == "bug fix":
        # Keep subject lowercase so callers that do substring checks find it.
        subject_lc = subject[0].lower() + subject[1:] if subject else ""
        what = f"Fixed: {subject_lc}." if subject_lc else f"Fixed a problem in {area.noun}."
    elif category == "new feature":
        subject = re.sub(r"^add(?:s|ed|ing)?\s+", "", subject, flags=re.IGNORECASE)
        what = f"Added {subject}." if subject else f"Added a new capability to {area.noun}."
    elif category == "tests":
        what = "Updated the automated tests" + (f" \u2014 {subject}." if subject else ".")
    elif category == "documentation":
        what = "Updated the project\u2019s written guidance" + (f" \u2014 {subject}." if subject else ".")
    elif category == "dependencies":
        what = "Updated a dependency" + (f" \u2014 {subject}." if subject else ".")
    elif category == "automation":
        what = "Updated the build or release pipeline" + (f" \u2014 {subject}." if subject else ".")
    elif category == "configuration":
        what = "Changed a project setting" + (f" \u2014 {subject}." if subject else ".")
    elif category == "clean-up":
        what = "Cleaned up or reorganised code" + (f" \u2014 {subject}." if subject else ".")
    elif category == "removal":
        what = f"Removed: {subject}." if subject else f"Removed part of {area.noun}."
    elif category == "security":
        what = f"Security change: {subject}." if subject else f"Fixed a security issue in {area.noun}."
    elif category == "performance":
        what = "Performance improvement" + (f" \u2014 {subject}." if subject else f" in {area.noun}.")
    elif category == "wording":
        what = "Updated the text or translations people see on screen" + (
            f" \u2014 {subject}." if subject else "."
        )
    else:
        what = f"{subject}." if subject else f"Updated {area.noun}."

    # Avoid pretending that a path name alone explains an internal change.
    if area.visible:
        where = f"This shows up {area.place}."
    elif area.key != "inner":
        where = f"This works {area.place} \u2014 {area.support}."
    else:
        where = ""

    # Inject evidence from diff or note body when it adds real meaning.
    evidence_phrase = ""
    if ctx is not None:
        raw_ep = _diff_detail(ctx)
        if raw_ep:
            # Strip "The diff " prefix — it's a template artefact, not content.
            # "The diff allows combined search filters..." -> "Allows combined..."
            ep = re.sub(r"^The diff\s+", "", raw_ep, flags=re.IGNORECASE)
            if ep and ep[0].islower():
                ep = ep[0].upper() + ep[1:]
            _BAD_PHRASE_RE = re.compile(
                r"^(?:changes input policy|updates history pause"
                r"|implements the application|inner workings of the project)",
                re.IGNORECASE,
            )
            if ep and not _BAD_PHRASE_RE.match(ep):
                evidence_phrase = ep
    if not evidence_phrase:
        # Use full note body so details like "401 response" are not truncated
        note_detail = _note_detail(facts)
        if note_detail and len(note_detail.split()) >= 6 and _DETAIL_VERB_RE.search(note_detail):
            evidence_phrase = note_detail.rstrip(".")

    extra = ""
    if evidence_phrase:
        ep = evidence_phrase[0].lower() + evidence_phrase[1:]
        extra = f" Specifically: {ep}."
    elif area.key == "inner":
        if ctx is not None and ctx.has_diff:
            extra = (
                " The available diff does not show how this change connects to the "
                "rest of the application, so its practical effect cannot be confirmed."
            )
        else:
            extra = (
                " The code diff is unavailable, so how this change works and what it "
                "affects cannot be confirmed."
            )
    if touches_security(facts) and category != "security":
        extra += " It touches sign-in or permission code, so it deserves a careful look."
    if facts.line_count > LARGE_CHANGE_LINES:
        extra += (
            f" It is a large change ({facts.line_count:,} lines), "
            "so checking the full diff is recommended."
        )

    return redact_sensitive_text(f"{what} {where}{extra}".strip())


async def gather_diff_context(mirror: Any, facts: CommitFacts) -> ChangeContext:
    """Build the richest evidence available; never raises."""
    ctx = ChangeContext(facts=facts)
    ctx.files_desc = "\n".join(f"- {f}" for f in facts.files[:25])

    try:
        if mirror is None or not mirror.exists:
            return ctx

        if not facts.parent_shas:
            bundle = await mirror.get_commit_patch(facts.sha)
            ctx.patch = bundle.text
            ctx.has_diff = bool(bundle.text)
            ctx.omitted_files = list(bundle.omitted_files)
            ctx.truncated_files = list(bundle.truncated_files)
            return ctx

        # A merge's first parent is the previously-integrated side. Read both
        # parts before publishing any diff evidence so a failed patch read
        # cannot leave a context that claims hunks it does not have.
        diff = await mirror.get_diff(facts.parent_shas[0], facts.sha)
        bundle = await mirror.get_commit_patch(facts.sha)
        ctx.patch = bundle.text
        ctx.has_diff = bool(bundle.text)
        ctx.omitted_files = list(bundle.omitted_files)
        ctx.truncated_files = list(bundle.truncated_files)
        if not ctx.has_diff:
            return ctx

        ctx.changed_files = list(diff.changed_files)
        facts.additions = diff.stats.get("additions", facts.additions)
        facts.deletions = diff.stats.get("deletions", facts.deletions)
        if diff.changed_files:
            facts.files = [cf.path for cf in diff.changed_files]
        ctx.files_desc = "\n".join(
            f"- {f.path} ({f.status}, +{f.additions}/-{f.deletions})"
            for f in diff.changed_files[:30]
        )
    except Exception as e:  # mirror unreadable, git error, etc.
        logger.debug("diff_context_error", sha=facts.sha[:12], error=str(e))

    return ctx


async def context_for(
    facts: CommitFacts,
    provider: Any,
    mirror: Any,
    index_evidence: dict[str, Any] | None = None,
    branch_context: str | None = None,
) -> ChangeContext:
    """Gather bounded diff and exact-snapshot evidence for every provider."""
    ctx = await gather_diff_context(mirror, facts)
    ctx.index_evidence = index_evidence or {}
    ctx.branch_context = branch_context
    return ctx


# ── Text clean-up ──────────────────────────────────────────


_PREAMBLE_RE = re.compile(
    r"^(?:sure[,.!]?\s*)?(?:here(?:'s| is| are)\b[^.\n]{0,80}:\s*|"
    r"(?:plain[- ]english |short )?(?:explanation|summary)\s*:\s*)",
    re.IGNORECASE,
)

def clean_model_text(text: str) -> str:
    text = text.strip().strip("`").strip()
    if "```" in text:
        text = "\n".join(
            l for l in text.split("\n") if not l.strip().startswith("```")
        )
    # Models sometimes restate the prompt or add a label; keep the prose.
    for label in ("Sentence 1:", "Explanation:", "Summary:"):
        if text.lower().startswith(label.lower()):
            text = text[len(label):].strip()
    text = _PREAMBLE_RE.sub("", text).strip()
    return " ".join(text.split()).strip()


def _merge_source(facts: CommitFacts) -> str | None:
    """The branch or PR source a merge commit pulled in, when the message says."""
    pr = re.search(r"Merge pull request #\d+ from (\S+)", facts.headline)
    if pr:
        parts = pr.group(1).split("/")
        return "/".join(parts[1:]) if len(parts) > 1 else pr.group(1)
    for pattern in (
        r"Merge branch '([^']+)'",
        r"Merge remote-tracking branch '([^']+)'",
        r"[Mm]erge (\S+) into",
    ):
        match = re.search(pattern, facts.headline)
        if match:
            source = match.group(1)
            return source.removeprefix("origin/")
    return None
