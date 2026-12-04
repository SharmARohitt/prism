"""Deterministic unused & orphaned component analysis.

Layer over the existing Tree-sitter symbol index and relationship graph.
No LLM is involved: every finding is derived from recorded relationships
and file structure, with an explicit confidence class and a stated
limitation when the index cannot prove anything.

Rules of honesty (enforced throughout):
  - "No incoming references" is never reported as "definitely dead".
  - A component whose usage cannot be established (dynamic imports,
    framework registration, incomplete indexing, public API surface)
    is classified uncertain, not unused.
  - Git's last modified timestamp is "Last Modified", never "Last Used".
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

USAGE_ANALYZER_VERSION = "usage-reachability@4"

# ── Entry-point recognition ────────────────────────────────

ENTRY_FILE_BASENAMES = {
    "main.py", "main.ts", "main.tsx", "main.js", "main.jsx",
    "app.py", "app.ts", "server.py", "server.js", "server.ts",
    "cli.py", "cli.js", "cli.ts",
    "manage.py", "setup.py", "wsgi.py", "asgi.py", "conftest.py",
    "index.ts", "index.js", "index.tsx", "index.jsx", "index.mjs", "index.cjs",
    "_app.tsx", "_app.jsx", "layout.tsx", "layout.jsx", "layout.py",
    "next.config.js", "next.config.mjs", "next.config.ts",
    "vite.config.ts", "vite.config.js", "webpack.config.js", "webpack.config.ts",
    "electron.js", "electron-main.js", "__main__.py",
}

# Path prefixes that mark framework/runtime-generated entry surfaces.
ENTRY_PATH_PATTERNS = (
    re.compile(r"^(src/)?pages?/"),
    re.compile(r"^(src/)?app/"),
    re.compile(r"^(src/)?api/"),
    re.compile(r"^(src/)?routes?/"),
    re.compile(r"^(src/)?migrations?/"),
    re.compile(r"^(src/)?scripts?/"),
    re.compile(r"^(src/)?commands?/"),
    re.compile(r"management/commands/"),
    re.compile(r"^bin/"),
    re.compile(r"^(src/)?controllers?/"),
    re.compile(r"^(src/)?handlers?/"),
    re.compile(r"^(src/)?workers?/"),
    re.compile(r"^(src/)?jobs?/"),
    re.compile(r"^(src/)?cron/"),
    re.compile(r"^(src/)?hooks?/"),
)

# Symbols that runtime convention treats as invocation roots.
ENTRY_SYMBOL_NAMES = {
    "main", "__main__", "run", "start", "handler", "handle",
    "create_app", "app", "cli", "setup", "register", "bootstrap",
    "init", "configure", "load", "serve", "execute", "up",
}

# Config/manifest files: never code, never "unused".
CONFIG_SUFFIXES = (
    ".yml", ".yaml", ".json", ".toml", ".cfg", ".ini", ".env",
    ".lock", ".md", ".txt", ".rst", ".svg", ".png", ".jpg", ".ico",
    ".gitignore", ".editorconfig",
)

# Calls that prove the calling file loads code dynamically — anything in
# the same package could be pulled in at runtime.
DYNAMIC_IMPORT_CALLS = {
    "import_module", "__import__", "importlib", "require",
    "require.resolve", "require_context", "load", "load_module",
    "lazy", "import", "import_async", "dynamic_import",
}

# Packaging roots: if present, the matching top-level module is the
# package's public API and its contents are exports, not dead code.
PACKAGING_FILES = {"setup.py", "pyproject.toml", "package.json", "setup.cfg"}

# Distribution-name → import-name aliases (a subset; unknown names are
# checked with a normalised match as well).
DEPENDENCY_IMPORT_ALIASES = {
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
    "pyyaml": "yaml",
    "scikit-learn": "sklearn",
    "python-dateutil": "dateutil",
    "python-dotenv": "dotenv",
    "pydantic": "pydantic",
    "sqlalchemy": "sqlalchemy",
    "paho-mqtt": "paho",
    "opencv-python": "cv2",
    "python-jose": "jose",
    "redis": "redis",
    "pymysql": "pymysql",
    "psycopg2-binary": "psycopg2",
    "attrs": "attr",
}

# Tooling that legitimately appears in manifests without being imported
# by application source (test runners, linters, build tooling).
DEV_TOOL_PACKAGES = {
    "pytest", "black", "ruff", "flake8", "mypy", "isort",
    "pytest-asyncio", "pytest-cov", "pytest-mock", "coverage",
    "eslint", "prettier", "typescript", "vitest", "jest", "jsdom",
    "@types/node", "@types/react", "@types/react-dom", "@types/three",
    "@types/dagre", "tailwindcss", "tailwindcss-animate", "autoprefixer",
    "postcss", "webpack", "vite", "ts-node", "pip", "setuptools", "wheel",
    "uvicorn", "gunicorn", "celery", "uv", "hatch", "poetry",
    "@vitejs/plugin-react", "@testing-library/react", "@testing-library/jest-dom",
}

# Packages loaded implicitly by frameworks rather than imported directly
# (DB drivers chosen by connection URL, WSGI servers, build hooks). They
# are never unused just because no import mentions them.
IMPLICITLY_USED_PACKAGES = {
    "aiosqlite", "asyncpg", "psycopg2", "psycopg2-binary", "psycopg",
    "greenlet", "mysqlclient", "pymysql", "cryptography",
    "uvicorn[standard]", "uvicorn",
}


@dataclass
class UsageFile:
    path: str
    language: str | None
    is_supported: bool
    is_test: bool


@dataclass
class UsageSymbol:
    id: str
    file_path: str
    name: str
    symbol_type: str
    start_line: int
    end_line: int
    signature: str | None = None
    qualified_name: str | None = None


@dataclass
class UsageRelationship:
    source_symbol_id: str | None
    target_symbol_id: str | None
    source_symbol_name: str | None
    target_symbol_name: str | None
    source_file_path: str | None
    target_file_path: str | None
    relation_type: str
    certainty: str
    line_number: int | None = None
    evidence: str | None = None


@dataclass
class UsageFinding:
    component: str
    component_type: str       # file | module | function | method | class | interface | dependency
    name: str
    file_path: str | None
    category: str             # unused_file | orphaned_module | unused_symbol | test_only_symbol | unused_dependency | unreachable_component
    reason: str
    start_line: int | None = None
    end_line: int | None = None
    incoming_references: int = 0
    outgoing_relationships: int = 0
    reachable: bool = False
    evidence: list[str] = field(default_factory=list)
    confidence: str = "medium"   # high | medium | low
    limitations: list[str] = field(default_factory=list)
    node_id: str | None = None  # Architecture-graph node id when one exists

    def as_dict(self, commit_sha: str | None) -> dict:
        return {
            "component": self.component,
            "component_type": self.component_type,
            "name": self.name,
            "file_path": self.file_path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "category": self.category,
            "reason": self.reason,
            "incoming_references": self.incoming_references,
            "outgoing_relationships": self.outgoing_relationships,
            "reachable_from_entry": self.reachable,
            "commit_sha": commit_sha,
            "evidence": self.evidence,
            "analyzer": f"prism-{USAGE_ANALYZER_VERSION}",
            "confidence": self.confidence,
            "limitations": self.limitations,
            "node_id": self.node_id,
        }


def _normalize_import_target(raw: str) -> set[str]:
    """Reduce a recorded import tail to plausible module/package names.

    The indexer records the text after 'from '/'import ', which can be
    'fastapi import APIRouter' (Python) or 'X from "y"' (JS). Dependency
    matching needs the module names, so split those forms apart and also
    record the top-level package of dotted/relative paths.
    """
    out: set[str] = set()
    text = raw.strip().strip("'\"();")
    if not text:
        return out
    if " import " in text:  # from X.Y import Z
        text = text.split(" import ", 1)[0].strip()
    if " from " in text:     # import X from "y"
        head, _, tail = text.partition(" from ")
        tail = tail.strip().strip("'\"")
        if tail:
            out.add(tail)
            out.add(tail.split("/")[0])
        text = head.strip()
    for candidate in (text, text.split()[0] if text.split() else ""):
        candidate = candidate.strip("'\"(),;")
        if not candidate:
            continue
        out.add(candidate)
        out.add(candidate.split("/")[0])
        if "." in candidate:
            out.add(candidate.split(".")[0])
    return out


def _module_of(path: str) -> str:
    parts = path.rstrip("/").split("/")
    return "/".join(parts[:-1]) if len(parts) > 1 else "(project root)"


def _top_package_of(path: str) -> str:
    return path.split("/", 1)[0] if "/" in path else path


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1].lower()


def _is_config_path(path: str) -> bool:
    name = _basename(path)
    if name in PACKAGING_FILES or name.startswith("."):
        return True
    return any(name.endswith(suffix) for suffix in CONFIG_SUFFIXES)


def _is_entry_file(path: str) -> bool:
    name = _basename(path)
    if name in ENTRY_FILE_BASENAMES:
        return True
    return any(pattern.match(path) for pattern in ENTRY_PATH_PATTERNS)


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def _is_test_path(path: str) -> bool:
    name = _basename(path)
    return (
        "test" in name
        or ".test." in name
        or ".spec." in name
        or "/tests/" in f"/{path}"
        or "/__tests__/" in f"/{path}"
    )


def _has_decorator(signature: str | None) -> bool:
    return bool(signature) and signature.strip().startswith("@")


def analyze_usage(
    files: list[UsageFile],
    symbols: list[UsageSymbol],
    relationships: list[UsageRelationship],
    *,
    analyzer_current: bool = True,
    truncated: bool = False,
) -> dict:
    """Compute entry points, reachability and unused findings.

    Pure function over the already-indexed snapshot data. The caller
    loads rows once; this module never touches the database or a mirror.
    """
    path_set = {f.path for f in files}
    file_by_path = {f.path: f for f in files}
    symbol_by_id = {s.id: s for s in symbols}
    symbols_by_path: dict[str, list[UsageSymbol]] = defaultdict(list)
    for sym in symbols:
        symbols_by_path[sym.file_path].append(sym)

    # Resolve symbol ids to file paths so file-level edges survive
    # relationships that only recorded symbol ids.
    sym_path = {s.id: s.file_path for s in symbols}

    file_graph: dict[str, set[str]] = defaultdict(set)
    file_incoming: dict[str, int] = defaultdict(int)
    file_outgoing: dict[str, int] = defaultdict(int)
    sym_incoming: dict[str, list[UsageRelationship]] = defaultdict(list)
    import_targets: set[str] = set()
    dynamic_hosts: set[str] = set()

    for rel in relationships:
        src_path = rel.source_file_path or (
            sym_path.get(rel.source_symbol_id) if rel.source_symbol_id else None
        )
        tgt_path = rel.target_file_path or (
            sym_path.get(rel.target_symbol_id) if rel.target_symbol_id else None
        )
        if rel.relation_type == "imports" and rel.target_symbol_name:
            import_targets.add(rel.target_symbol_name)
            # Record the resolved local part too so "from x import y"
            # also marks y as a used import target.
            local = rel.target_symbol_name.rsplit(".", 1)[-1].strip("'\"()")
            if local:
                import_targets.add(local)
            # Normalize the import tail into module/package names so
            # dependency matching sees 'fastapi' in 'fastapi import APIRouter'.
            import_targets.update(_normalize_import_target(rel.target_symbol_name))
        if (
            rel.relation_type == "calls"
            and rel.target_symbol_name
            and rel.target_symbol_name.rsplit(".", 1)[-1] in DYNAMIC_IMPORT_CALLS
            and src_path
        ):
            dynamic_hosts.add(src_path)

        if src_path and tgt_path and src_path != tgt_path:
            if src_path in path_set and tgt_path in path_set:
                file_graph[src_path].add(tgt_path)
                file_outgoing[src_path] += 1
                file_incoming[tgt_path] += 1

        if rel.target_symbol_id and rel.target_symbol_id in symbol_by_id:
            sym_incoming[rel.target_symbol_id].append(rel)
        elif rel.target_symbol_name:
            # Fuzzy match on symbol name inside the same file or any file.
            target_local = rel.target_symbol_name.rsplit(".", 1)[-1]
            candidates = [
                s for s in symbols
                if s.name == target_local
                and (tgt_path is None or s.file_path == tgt_path or tgt_path not in path_set)
            ]
            if len(candidates) == 1:
                sym_incoming[candidates[0].id].append(rel)

    # ── Entry-point discovery ──────────────────────────────
    entry_points: list[dict] = []
    entry_paths: set[str] = set()

    for path in sorted(path_set):
        if _is_entry_file(path):
            entry_paths.add(path)
            entry_points.append({"path": path, "reason": "Recognized application entry or framework-convention file"})

    # Framework route surfaces: files under entry paths (e.g. app/api/x/route.ts)
    for path in sorted(path_set):
        if path in entry_paths:
            continue
        if any(pattern.match(path) for pattern in ENTRY_PATH_PATTERNS):
            entry_paths.add(path)
            entry_points.append({"path": path, "reason": "Framework convention path (routes, pages, commands or handlers)"})

    # A Python packaging root (setup.py / pyproject.toml) makes the top-level
    # package a public API: external code may import anything inside it.
    # A package.json does NOT widen the surface — JS entry points (index.*,
    # main field) are already recognized as entry files.
    has_python_packaging = any(
        _basename(path) in {"setup.py", "pyproject.toml", "setup.cfg"}
        for path in path_set
    )
    public_api_roots: set[str] = set()
    if has_python_packaging:
        for path in path_set:
            fe = file_by_path.get(path)
            if not fe or not fe.is_supported or _is_config_path(path) or fe.is_test:
                continue
            top = _top_package_of(path)
            if top and top != path:
                public_api_roots.add(top)

    # Symbols acting as runtime entry names make their files reachable roots
    # only when the file is otherwise part of the application (not a test).
    for sym in symbols:
        if sym.name in ENTRY_SYMBOL_NAMES and not _is_test_path(sym.file_path):
            if sym.file_path not in entry_paths:
                entry_paths.add(sym.file_path)
                entry_points.append({
                    "path": sym.file_path,
                    "reason": f"Defines '{sym.name}', a conventional runtime entry symbol",
                })

    # ── Reachability (BFS from entry files, following usage edges) ──
    reachable: set[str] = set()
    queue: deque[str] = deque(p for p in entry_paths if p in path_set)
    visited = set(queue)
    while queue:
        current = queue.popleft()
        reachable.add(current)
        for nxt in file_graph.get(current, ()):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)

    # Modules that host dynamic loading make their whole top-level package
    # uncertain, not provably used.
    dynamic_packages = {_top_package_of(p) for p in dynamic_hosts}

    # ── Incomplete index detection ─────────────────────────
    unsupported_files = [f.path for f in files if not f.is_supported]
    index_incomplete = (
        not analyzer_current
        or truncated
        or (len(unsupported_files) > max(10, int(0.2 * len(files))) if files else False)
    )
    has_entry_points = bool(entry_paths)

    findings: list[UsageFinding] = []

    # ── Category 1/6: files & unreachable components ────────
    for fe in sorted(files, key=lambda f: f.path):
        if not fe.is_supported or fe.is_test or _is_config_path(fe.path):
            continue
        if _basename(fe.path) == "__init__.py":
            # Package markers: required by the packaging system regardless
            # of whether anything imports the package. Never dead code.
            continue
        inc = file_incoming.get(fe.path, 0)
        is_reachable = fe.path in reachable
        if inc == 0 and not is_reachable:
            # Is it part of a dynamic-loaded package or a public API root?
            top = _top_package_of(fe.path)
            dynamic_area = top in dynamic_packages
            public_api = top in public_api_roots or _basename(fe.path) == "__init__.py"
            conf = "medium"
            if dynamic_area or public_api:
                conf = "medium"
                why = "possibly dynamically loaded or exported as public API"
            elif not has_entry_points or index_incomplete:
                conf = "low"
            else:
                conf = "high"
            category = "unreachable_component" if fe.path not in path_set else "unused_file"
            reason = (
                "No recorded import, call or reference from any indexed file, and the "
                "file is not reachable from any recognized entry point."
            )
            limitations = []
            if dynamic_area:
                limitations.append("This area hosts dynamic imports; runtime loading may use this file.")
            if public_api:
                limitations.append("This module is part of the package's public API surface.")
            if not has_entry_points:
                limitations.append("No entry points were recognized, so reachability cannot be fully established.")
            findings.append(UsageFinding(
                component=fe.path,
                component_type="file",
                name=_basename(fe.path),
                file_path=fe.path,
                category="unused_file",
                reason=reason,
                incoming_references=inc,
                outgoing_relationships=file_outgoing.get(fe.path, 0),
                reachable=is_reachable,
                evidence=["No incoming relationships recorded in this index snapshot."],
                confidence=conf,
                limitations=limitations,
                node_id=f"file:{fe.path}",
            ))

    # ── Category 2/6: orphaned modules ─────────────────────
    module_supported: dict[str, int] = defaultdict(int)
    module_reachable: dict[str, int] = defaultdict(int)
    for fe in files:
        if fe.is_supported and not _is_config_path(fe.path):
            module_supported[_module_of(fe.path)] += 1
            if fe.path in reachable:
                module_reachable[_module_of(fe.path)] += 1
    for module, total in sorted(module_supported.items()):
        if module_reachable.get(module, 0) == 0 and total > 0:
            # Skip the project root (files at top level are often scripts).
            if module == "(project root)":
                continue
            conf = "high" if has_entry_points and not index_incomplete else "low"
            findings.append(UsageFinding(
                component=module,
                component_type="module",
                name=module,
                file_path=None,
                category="orphaned_module",
                reason=(
                    "No file in this module is reachable from a recognized entry point, "
                    "and no module outside it links into it."
                ),
                incoming_references=0,
                outgoing_relationships=0,
                reachable=False,
                evidence=[
                    f"{total} supported file(s) in the module, 0 reachable.",
                ],
                confidence=conf,
                limitations=(
                    [] if conf == "high"
                    else ["Entry-point recognition or indexing is incomplete for this repository."]
                ),
            ))

    # ── Categories 3/4/6: unused functions, methods, classes ──
    test_only_counts: dict[str, int] = {}
    for sym in symbols:
        path = sym.file_path
        fe = file_by_path.get(path)
        if fe is None:
            continue
        if (
            not fe.is_supported
            or _is_test_path(path)
            or _is_config_path(path)
            or path not in reachable
        ):
            # File-level reachability already covers unreachable code; test
            # and config files are never judged symbol by symbol.
            continue
        if (
            _is_dunder(sym.name)
            or sym.symbol_type in ("import", "config", "test", "module")
            or _has_decorator(sym.signature)
        ):
            continue

        incoming = sym_incoming.get(sym.id, [])
        inc = len(incoming)
        out = sum(
            1 for rel in relationships
            if rel.source_symbol_id == sym.id
        )
        top = _top_package_of(path)
        dynamic_area = top in dynamic_packages
        public_api = top in public_api_roots

        if inc == 0:
            # Could be a framework-registered or dynamically resolved symbol.
            special_names = sym.name in ENTRY_SYMBOL_NAMES
            conf = "medium"
            limitations: list[str] = []
            if dynamic_area:
                limitations.append("Defined in an area that performs dynamic loading.")
            if public_api:
                limitations.append("Part of the package's public API; external consumers may import it.")
            if special_names:
                limitations.append("The name matches a conventional runtime entry symbol.")
                conf = "low"
            elif dynamic_area or public_api:
                conf = "medium"
            elif not has_entry_points or index_incomplete:
                conf = "low"
                limitations.append("Indexing or entry-point recognition is incomplete.")
            else:
                # Still medium: static call resolution is name-based, so
                # dynamic dispatch and reflection always remain possible.
                conf = "medium"
                limitations.append("Dynamic dispatch, reflection or framework registration may use this symbol without appearing in the static index.")
            type_map = {
                "function": "function",
                "method": "method",
                "class": "class",
                "interface": "interface",
                "variable": "variable",
            }
            component_type = type_map.get(sym.symbol_type, "function")
            findings.append(UsageFinding(
                component=f"{path}:{sym.name}",
                component_type=component_type,
                name=sym.name,
                file_path=path,
                start_line=sym.start_line,
                end_line=sym.end_line,
                category="unused_symbol",
                reason=(
                    f"No recorded call, reference or import targets this {component_type} "
                    "in the indexed snapshot."
                ),
                incoming_references=inc,
                outgoing_relationships=out,
                reachable=True,
                evidence=[
                    "0 incoming symbol-level relationships recorded.",
                ],
                confidence=conf,
                limitations=limitations,
            ))
        else:
            # Used — but check whether every reference comes from tests.
            test_sources = 0
            for rel in incoming:
                src_path = rel.source_file_path or (
                    sym_path.get(rel.source_symbol_id) if rel.source_symbol_id else None
                )
                if src_path and _is_test_path(src_path):
                    test_sources += 1
            if test_sources == inc and inc > 0:
                findings.append(UsageFinding(
                    component=f"{path}:{sym.name}",
                    component_type=(
                        "function" if sym.symbol_type in ("function", "variable")
                        else "method" if sym.symbol_type == "method"
                        else "class"
                    ),
                    name=sym.name,
                    file_path=path,
                    start_line=sym.start_line,
                    end_line=sym.end_line,
                    category="test_only_symbol",
                    reason=(
                        f"All {inc} recorded reference(s) to this symbol come from test "
                        "files; no production usage was detected in this snapshot."
                    ),
                    incoming_references=inc,
                    outgoing_relationships=out,
                    reachable=True,
                    evidence=[
                        f"{test_sources}/{inc} references originate in test files.",
                    ],
                    confidence="medium",
                    limitations=[
                        "Test coverage of a symbol does not prove production use, and "
                        "integration entry paths may exist outside the index.",
                    ],
                ))

    limitations = [
        "Static analysis only: dynamic dispatch, reflection, dependency injection and "
        "framework registration can use code without appearing in the index.",
        "No component here is proven dead. Every finding is a review lead, not an "
        "instruction to delete.",
    ]
    if not has_entry_points:
        limitations.insert(0, "No application entry points were recognized; reachability results are unreliable.")
    if index_incomplete:
        limitations.insert(0, "The index is stale or incomplete for this snapshot; findings are capped at low confidence where affected.")
    if truncated:
        limitations.insert(0, "The snapshot exceeded analysis limits; only a bounded subset of relationships was considered.")

    summary = {
        "files_scanned": len(files),
        "supported_files": sum(1 for f in files if f.is_supported),
        "symbols_indexed": len(symbols),
        "relationships_indexed": len(relationships),
        "entry_points_found": len(entry_points),
        "unused_files": sum(1 for f in findings if f.category == "unused_file"),
        "unused_symbols": sum(1 for f in findings if f.category == "unused_symbol"),
        "test_only_symbols": sum(1 for f in findings if f.category == "test_only_symbol"),
        "orphaned_modules": sum(1 for f in findings if f.category == "orphaned_module"),
        "high_confidence": sum(1 for f in findings if f.confidence == "high"),
        "findings_total": len(findings),
    }

    return {
        "entry_points": entry_points[:200],
        "summary": summary,
        "findings": findings,
        "import_targets": sorted(import_targets),
        "reachable_files": len(reachable),
        "analysis_status": "incomplete" if index_incomplete or not has_entry_points else "complete",
        "limitations": limitations,
    }


# ── Dependency manifest analysis ────────────────────────────


def parse_requirements(text: str) -> list[str]:
    """Extract distribution names from a requirements.txt body."""
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        name = re.split(r"[<>=!~;\[ ]", line, 1)[0].strip()
        if name:
            names.append(name)
    return names


def parse_package_json(text: str) -> tuple[list[str], list[str]]:
    """Return (runtime, dev) dependency names from package.json."""
    import json

    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return [], []
    runtime = [name for name in (data.get("dependencies") or {})]
    dev = [name for name in (data.get("devDependencies") or {})]
    return runtime, dev


def find_unused_dependencies(
    declared: list[str],
    import_targets: set[str],
    *,
    is_dev: bool = False,
) -> list[dict]:
    """Match declared package names against import targets.

    A declared package is 'unused' when neither its distribution name,
    its import alias, nor its scope-stripped name appears among import
    targets recorded by the index.
    """
    unused: list[dict] = []
    for name in declared:
        base = name.strip()
        if not base:
            continue
        unscoped = base.split("/", 1)[-1] if base.startswith("@") else base
        import_name = DEPENDENCY_IMPORT_ALIASES.get(base.lower(), base.lower())
        candidates = {
            base.lower(),
            base.lower().replace("-", "_"),
            unscoped.lower(),
            unscoped.lower().replace("-", "_"),
            import_name.lower(),
        }
        if candidates & {t.lower() for t in import_targets}:
            continue
        if base.lower() in DEV_TOOL_PACKAGES or unscoped.lower() in DEV_TOOL_PACKAGES:
            continue  # build/test tooling is used outside source imports
        base_stripped = base.rstrip("[standard]").rstrip("[asyncio]").lower()
        if (
            base_stripped in IMPLICITLY_USED_PACKAGES
            or base.lower() in IMPLICITLY_USED_PACKAGES
            or unscoped.lower() in IMPLICITLY_USED_PACKAGES
        ):
            continue  # framework-loaded drivers, WSGI adapters etc.
        unused.append({
            "name": base,
            "reason": (
                "No indexed import statement references this declared package "
                "(dist name, import alias or scope-stripped name)."
            ),
            "is_dev": is_dev,
            "confidence": "medium",
            "evidence": ["0 matching import targets in the indexed snapshot."],
            "limitations": [
                "Proxy/generated loaders, implicit framework loading and setup-only "
                "usage are not visible to the import index.",
            ],
        })
    return unused
