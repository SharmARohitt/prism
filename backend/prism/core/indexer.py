"""Tree-sitter based code indexing engine.

Extracts symbols (functions, classes, methods), imports, calls, and references
from source files. Index entries are content-hash keyed for incremental reuse.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any

from prism.core.git_mirror import GitMirror, detect_language
from prism.logging_config import get_logger
from prism.models import RelationCertainty, RelationType, SymbolType

logger = get_logger("prism.indexer")

# ── Tree-sitter setup ─────────────────────────────────────

_TSLang: Any = None  # tree-sitter module
_TS_AVAILABLE = False

# Language package imports — individual packages for Python 3.13+ compatibility
_LANGUAGE_MODULES: dict[str, Any] = {}

try:
    import tree_sitter  # type: ignore # noqa: F401
    _TS_AVAILABLE = True

    # Try importing each language package
    _lang_imports = {
        "python": "tree_sitter_python",
        "javascript": "tree_sitter_javascript",
        "typescript": "tree_sitter_typescript",
        "java": "tree_sitter_java",
        "go": "tree_sitter_go",
        "rust": "tree_sitter_rust",
        "ruby": "tree_sitter_ruby",
        "c": "tree_sitter_c",
        "cpp": "tree_sitter_cpp",
        "csharp": "tree_sitter_c_sharp",
        "shell": "tree_sitter_bash",
    }

    for lang_name, module_name in _lang_imports.items():
        try:
            _LANGUAGE_MODULES[lang_name] = __import__(module_name)
        except ImportError:
            pass

except ImportError:
    logger.warning("tree_sitter_not_available", message="Tree-sitter package not found")

# Languages expected to yield AST symbols/relationships when parsed.
CODE_LANGUAGES = {
    "python",
    "javascript",
    "typescript",
    "java",
    "go",
    "rust",
    "ruby",
    "c",
    "cpp",
    "csharp",
    "php",
    "shell",
}


def is_parser_available(lang_name: str, file_path: str | None = None) -> bool:
    """Return True if a Tree-sitter parser is loaded for the given language."""
    return _get_parser_for_language(lang_name, file_path=file_path) is not None


def _get_parser_for_language(lang_name: str, file_path: str | None = None) -> Any | None:
    """Get a tree-sitter parser, selecting the TSX grammar for ``.tsx`` files."""
    if not _TS_AVAILABLE:
        return None
    lang_map = {
        "python": "python",
        "javascript": "javascript",
        "typescript": "typescript",
        "java": "java",
        "go": "go",
        "rust": "rust",
        "ruby": "ruby",
        "c": "c",
        "cpp": "cpp",
        "csharp": "csharp",
        "php": "php",
        "shell": "shell",
    }
    ts_name = lang_map.get(lang_name)
    if not ts_name:
        return None

    if lang_name == "typescript":
        try:
            from tree_sitter import Language, Parser
            if file_path and file_path.lower().endswith(".tsx"):
                from tree_sitter_typescript import language_tsx
                lang = Language(language_tsx())
            else:
                from tree_sitter_typescript import language_typescript
                lang = Language(language_typescript())
            parser = Parser()
            parser.language = lang
            return parser
        except Exception as e:
            logger.debug("parser_setup_failed", language=lang_name, file=file_path, error=str(e))
            return None

    module = _LANGUAGE_MODULES.get(ts_name)
    if module is None:
        return None

    try:
        # Each language package exposes a `language()` or `language_<lang>()` function
        from tree_sitter import Language, Parser
        
        # Try multiple naming patterns for language function
        lang_obj = None
        for func_name in [
            "language",
            f"language_{ts_name}",  # e.g. language_csharp, language_python
            "language_python",  # legacy fallback
        ]:
            if hasattr(module, func_name):
                try:
                    func = getattr(module, func_name)
                    lang_obj = Language(func())
                    break
                except Exception:
                    continue
        
        if lang_obj is None:
            logger.debug(
                "parser_no_language_function",
                language=lang_name,
                available_attrs=dir(module)[:10],  # Log first 10 attributes for debugging
            )
            return None
        
        parser = Parser()
        parser.language = lang_obj
        return parser
    except Exception as e:
        logger.debug("parser_setup_failed", language=lang_name, error=str(e))
        return None


# ── Node type queries ─────────────────────────────────────
# These map tree-sitter node types to PRISM symbol types.
# We use simple heuristics rather than per-language queries for resilience.

SYMBOL_NODE_TYPES = {
    "function_definition": SymbolType.FUNCTION,
    "function_declaration": SymbolType.FUNCTION,
    "method_definition": SymbolType.METHOD,
    "method_declaration": SymbolType.METHOD,
    "class_definition": SymbolType.CLASS,
    "class_declaration": SymbolType.CLASS,
    "struct_declaration": SymbolType.CLASS,
    "record_declaration": SymbolType.CLASS,
    "enum_declaration": SymbolType.CLASS,
    "interface_declaration": SymbolType.INTERFACE,
    "namespace_declaration": SymbolType.MODULE,
    "file_scoped_namespace_declaration": SymbolType.MODULE,
    "local_function_statement": SymbolType.FUNCTION,
    "delegate_declaration": SymbolType.FUNCTION,
    "constructor_declaration": SymbolType.METHOD,
    "decorator_definition": SymbolType.FUNCTION,
    "arrow_function": SymbolType.FUNCTION,
    "generator_function_declaration": SymbolType.FUNCTION,
    "export_statement": SymbolType.MODULE,
    "lexical_declaration": SymbolType.VARIABLE,
    "property_declaration": SymbolType.VARIABLE,
}

CONTAINER_NODE_TYPES = {
    "class_definition",
    "class_declaration",
    "struct_declaration",
    "record_declaration",
    "interface_declaration",
    "enum_declaration",
    "namespace_declaration",
    "file_scoped_namespace_declaration",
}

CLASS_CONTEXT_NODE_TYPES = {
    "class_definition",
    "class_declaration",
    "struct_declaration",
    "record_declaration",
    "interface_declaration",
}

IMPORT_NODE_TYPES = {
    "import_statement",
    "import_declaration",
    "import_from_statement",
    "use_statement",
    "using_directive",
    "package_declaration",
}

CALL_NODE_TYPES = {
    "call",
    "call_expression",
    "invocation",
    "invocation_expression",
}

# Security-sensitive keywords for risk detection
SECURITY_KEYWORDS = {
    "password", "passwd", "secret", "token", "apikey", "api_key",
    "auth", "authorize", "authentication", "permission", "rbac",
    "crypt", "hash", "salt", "cipher", "encrypt", "decrypt",
    "sql", "query", "execute", "raw_query",
    "file", "path", "open", "read", "write", "unlink",
    "shell", "exec", "system", "subprocess", "popen",
    "request", "http", "url", "fetch", "redirect",
    "cookie", "session", "jwt", "oauth",
    "privilege", "sudo", "admin", "root",
    "upload", "download", "serialize", "deserialize",
    "eval", "unsafe", "dangerous",
    "validate", "validation", "input", "sanitiz", "escape", "injection",
}


@dataclass
class IndexedSymbol:
    name: str
    qualified_name: str
    symbol_type: SymbolType
    start_line: int
    end_line: int
    signature: str | None
    content_hash: str
    docstring: str | None
    file_path: str
    parent_symbol: str | None = None


@dataclass
class IndexedRelationship:
    source_symbol: str | None
    target_symbol: str | None
    source_file_path: str
    target_file_path: str | None
    relation_type: RelationType
    certainty: RelationCertainty
    line_number: int
    evidence: str | None = None


@dataclass
class IndexedFile:
    path: str
    content_hash: str
    language: str | None
    line_count: int
    is_supported: bool
    is_test: bool
    symbols: list[IndexedSymbol] = field(default_factory=list)
    relationships: list[IndexedRelationship] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    parser_available: bool = True
    unsupported_reason: str | None = None


@dataclass
class IndexResult:
    files: list[IndexedFile] = field(default_factory=list)
    total_symbols: int = 0
    total_relationships: int = 0
    unsupported: list[str] = field(default_factory=list)
    unsupported_languages: dict[str, int] = field(default_factory=dict)
    code_files_processed: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ── Name extraction helpers ───────────────────────────────


def _extract_name(node: Any) -> str | None:
    """Extract a human-readable name from a tree-sitter node."""
    # Prefer named AST fields first (critical for C# typed methods/properties where
    # the return/property type may precede the member name as an identifier).
    for field_name in ("name", "function_name", "class_name"):
        try:
            child = node.child_by_field_name(field_name)
            if child and hasattr(child, "text"):
                return child.text.decode("utf-8", errors="replace")
        except Exception:
            pass
    # Fall back to direct identifier children
    for child in node.children:
        if hasattr(child, "type") and child.type in (
            "identifier",
            "property_identifier",
            "type_identifier",
            "qualified_name",
            "generic_name",
        ):
            if hasattr(child, "text"):
                return child.text.decode("utf-8", errors="replace")
    return None


def _get_text(node: Any, source_bytes: bytes) -> str:
    """Get text content of a node."""
    if hasattr(node, "text"):
        return node.text.decode("utf-8", errors="replace")
    start_byte = node.start_byte
    end_byte = node.end_byte
    return source_bytes[start_byte:end_byte].decode("utf-8", errors="replace")


def _extract_docstring(node: Any, source_bytes: bytes) -> str | None:
    """Extract docstring/comment immediately after a function/class."""
    for child in node.children:
        if hasattr(child, "type") and child.type in ("string", "string_literal", "expression_statement"):
            text = _get_text(child, source_bytes)
            if text.strip().startswith(('"', "'", '"""', "'''", "/*")):
                return text.strip().strip('"').strip("'").strip()
    return None


def _extract_calls(node: Any, source_bytes: bytes, file_path: str) -> list[IndexedRelationship]:
    """Extract function call relationships from a node's subtree."""
    relationships: list[IndexedRelationship] = []

    def _walk(n: Any):
        if hasattr(n, "type") and n.type in CALL_NODE_TYPES:
            func_name = _get_name_from_call(n, source_bytes) or _extract_name(n)
            if func_name:
                relationships.append(IndexedRelationship(
                    source_symbol=None,
                    target_symbol=func_name,
                    source_file_path=file_path,
                    target_file_path=None,
                    relation_type=RelationType.CALLS,
                    certainty=RelationCertainty.INFERRED,
                    line_number=n.start_point[0] + 1 if hasattr(n, "start_point") else None,
                    evidence=f"Call syntax at {file_path}:{n.start_point[0] + 1 if hasattr(n, 'start_point') else '?'}",
                ))
        if hasattr(n, "children"):
            for child in n.children:
                _walk(child)

    _walk(node)
    return relationships


def _get_name_from_call(node: Any, source_bytes: bytes) -> str | None:
    """Try to get function name from a call expression."""
    # Try function field
    for field_name in ("function", "callee"):
        try:
            child = node.child_by_field_name(field_name)
            if child and hasattr(child, "text"):
                return child.text.decode("utf-8", errors="replace")
        except Exception:
            pass
    # First identifier / member expression child
    for child in getattr(node, "children", []):
        if hasattr(child, "type") and child.type in (
            "identifier",
            "attribute",
            "member_expression",
            "member_access_expression",
            "generic_name",
            "qualified_name",
        ):
            return _get_text(child, source_bytes)
    return None


def _extract_imports(node: Any, source_bytes: bytes, file_path: str) -> list[IndexedRelationship]:
    """Extract import relationships."""
    relationships: list[IndexedRelationship] = []
    text = _get_text(node, source_bytes)

    # Conservative syntax-backed extraction of imported module/namespace names
    lines = text.split("\n")
    for i, line in enumerate(lines):
        line = line.strip()
        # Python: from X import Y / import X
        # JS/TS: import { X } from Y / import X from Y / const X = require(Y)
        # Go: import "X"
        # Java: import X.Y
        # C#: using X.Y; / using static X.Y; / using Alias = X.Y;
        target = None
        if line.startswith("from ") or line.startswith("import ") or line.startswith("require"):
            for sep in ("from ", "import ", "require("):
                if sep in line:
                    parts = line.split(sep)
                    if len(parts) > 1:
                        target = parts[-1].strip().strip("\"'();")
                        break
            if not target:
                target = line
        elif line.startswith("using "):
            cleaned = line[6:].rstrip(";").strip()
            if cleaned.startswith("static "):
                cleaned = cleaned[7:].strip()
            if "=" in cleaned:
                cleaned = cleaned.split("=", 1)[-1].strip()
            target = cleaned.strip("\"'") or None
        elif line.startswith("use "):
            target = line[4:].strip().strip(";\"'")

        if target:
            relationships.append(IndexedRelationship(
                source_symbol=None,
                target_symbol=target,
                source_file_path=file_path,
                target_file_path=None,
                relation_type=RelationType.IMPORTS,
                certainty=RelationCertainty.INFERRED,
                line_number=node.start_point[0] + i + 1 if hasattr(node, "start_point") else i + 1,
                evidence=f"Import syntax at {file_path}:{node.start_point[0] + i + 1 if hasattr(node, 'start_point') else i + 1}",
            ))

    return relationships


def _extract_base_relations(
    node: Any,
    source_bytes: bytes,
    file_path: str,
    symbol_name: str,
) -> list[IndexedRelationship]:
    """Extract inheritance/interface implementation relationships from a C#-style base_list."""
    relationships: list[IndexedRelationship] = []
    for child in getattr(node, "children", []):
        if getattr(child, "type", None) != "base_list":
            continue
        for item in getattr(child, "children", []):
            item_type = getattr(item, "type", None)
            if item_type in (
                "identifier",
                "qualified_name",
                "generic_name",
                "simple_base_type",
                "primary_constructor_base_type",
                "type_identifier",
            ):
                target = _get_text(item, source_bytes).strip()
                if "(" in target and item_type == "primary_constructor_base_type":
                    target = target.split("(", 1)[0].strip()
                if target:
                    line_no = item.start_point[0] + 1 if hasattr(item, "start_point") else 1
                    relationships.append(IndexedRelationship(
                        source_symbol=symbol_name,
                        target_symbol=target,
                        source_file_path=file_path,
                        target_file_path=None,
                        relation_type=RelationType.IMPLEMENTS,
                        certainty=RelationCertainty.INFERRED,
                        line_number=line_no,
                        evidence=f"Base/interface declaration at {file_path}:{line_no}",
                    ))
    return relationships


def _is_security_sensitive(name: str, signature: str | None = None) -> bool:
    """Check if a symbol name or signature suggests security sensitivity."""
    text = name.lower()
    if signature:
        text += " " + signature.lower()
    for keyword in SECURITY_KEYWORDS:
        if keyword in text:
            return True
    return False


# ── Indexing ──────────────────────────────────────────────


def _collect_syntax_error_locations(root: Any, limit: int = 8) -> list[str]:
    """Collect up to ``limit`` human-readable line:column locations of ERROR/MISSING AST nodes."""
    locations: list[str] = []
    stack = [root]
    while stack and len(locations) < limit:
        node = stack.pop()
        is_err = getattr(node, "is_error", False) or getattr(node, "type", None) == "ERROR"
        is_missing = getattr(node, "is_missing", False)
        if is_err or is_missing:
            pt = getattr(node, "start_point", (0, 0))
            kind = "MISSING" if is_missing else "ERROR"
            locations.append(f"{kind} at line {pt[0] + 1}:{pt[1] + 1}")
            if is_err:
                continue
        children = getattr(node, "children", None)
        if children:
            stack.extend(reversed(children))
    return locations


def _extract_bash_source_import(node: Any, source_bytes: bytes, file_path: str) -> list[IndexedRelationship]:
    """Extract ``source <script>`` or ``. <script>`` imports in shell scripts."""
    children = getattr(node, "children", []) or []
    cmd_name = None
    arg_text = None
    for child in children:
        ctype = getattr(child, "type", None)
        if ctype == "command_name" and cmd_name is None:
            cmd_name = _get_text(child, source_bytes).strip()
        elif cmd_name in ("source", ".") and ctype in ("word", "string", "raw_string", "concatenation"):
            arg_text = _get_text(child, source_bytes).strip().strip("\"'")
            break
    if cmd_name in ("source", ".") and arg_text:
        line_no = node.start_point[0] + 1 if hasattr(node, "start_point") else 1
        return [
            IndexedRelationship(
                source_symbol=None,
                target_symbol=arg_text,
                source_file_path=file_path,
                target_file_path=None,
                relation_type=RelationType.IMPORTS,
                certainty=RelationCertainty.INFERRED,
                line_number=line_no,
                evidence=f"Shell source at {file_path}:{line_no}",
            )
        ]
    return []


class CodeIndexer:
    """Indexes source files using Tree-sitter for symbol/relationship extraction."""

    async def index_file(
        self,
        file_path: str,
        content: str,
        mirror: GitMirror,
    ) -> IndexedFile:
        """Index a single file without blocking the event loop on AST traversal."""
        return await asyncio.to_thread(self._index_file, file_path, content)

    def _index_file(self, file_path: str, content: str) -> IndexedFile:
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        normalized = content.replace("\r\n", "\n")
        lines = normalized.split("\n")
        line_count = len(lines)
        lang = detect_language(file_path)
        is_test = any(p in file_path.lower() for p in ("test", "_test", ".test.", ".spec.", "tests/"))

        indexed = IndexedFile(
            path=file_path,
            content_hash=content_hash,
            language=lang,
            line_count=line_count,
            is_supported=lang is not None,
            is_test=is_test,
        )

        if lang is None:
            return indexed

        parser = _get_parser_for_language(lang, file_path=file_path)
        if parser is None:
            indexed.is_supported = False
            indexed.parser_available = False
            if lang in CODE_LANGUAGES:
                indexed.unsupported_reason = f"Tree-sitter parser for '{lang}' is not installed"
            return indexed

        try:
            source_bytes = normalized.encode("utf-8", errors="replace")
            tree = parser.parse(source_bytes)
            root = tree.root_node
            self._walk_tree(root, source_bytes, file_path, indexed)

            if getattr(root, "has_error", False):
                locations = _collect_syntax_error_locations(root)
                loc_summary = ", ".join(locations[:3]) if locations else "unknown location"
                top_children = getattr(root, "children", []) or []
                non_error_children = sum(
                    1
                    for c in top_children
                    if not (getattr(c, "is_error", False) or getattr(c, "type", None) == "ERROR")
                )
                has_recoverable_content = bool(indexed.symbols or indexed.relationships) or (
                    lang == "shell" and non_error_children > len(locations)
                )
                if has_recoverable_content:
                    indexed.warnings.append(
                        f"Tree-sitter recovered partial AST in {file_path} ({loc_summary})"
                    )
                    logger.debug(
                        "parse_partial_recovery",
                        file=file_path,
                        language=lang,
                        locations=locations,
                        symbols=len(indexed.symbols),
                    )
                else:
                    raise ValueError(
                        f"Tree-sitter reported syntax errors in the source ({loc_summary})"
                    )

        except Exception as e:
            # Preserve partial results even on exception. Only mark as unsupported
            # if we extracted nothing at all. This allows pipeline to continue when
            # a file has parse issues but we still got some symbols/relationships.
            if not indexed.symbols and not indexed.relationships:
                indexed.is_supported = False
            indexed.errors.append(f"{type(e).__name__}: {e}")
            logger.warning(
                "parse_error_partial_recovery",
                file=file_path,
                language=lang,
                error=str(e),
                symbols_recovered=len(indexed.symbols),
                relationships_recovered=len(indexed.relationships),
            )

        return indexed

    def _walk_tree(
        self,
        node: Any,
        source_bytes: bytes,
        file_path: str,
        indexed: IndexedFile,
        in_class: bool = False,
        scope_stack: tuple[str, ...] = (),
        enclosing_symbol: str | None = None,
    ) -> None:
        """Walk tree-sitter AST once and extract symbols, calls, imports, and inheritance."""
        node_type = getattr(node, "type", None)
        if node_type == "ERROR" or getattr(node, "is_error", False):
            return

        new_in_class = in_class
        if node_type in CLASS_CONTEXT_NODE_TYPES:
            new_in_class = True
        elif node_type in ("function_definition", "function_declaration") and not in_class:
            new_in_class = False

        next_scope = scope_stack
        next_enclosing_symbol = enclosing_symbol

        # Symbol detection
        if node_type in SYMBOL_NODE_TYPES:
            name = _extract_name(node)
            if name:
                start_line = node.start_point[0] + 1 if hasattr(node, "start_point") else 1
                end_line = node.end_point[0] + 1 if hasattr(node, "end_point") else start_line
                signature = self._extract_signature(node, source_bytes)
                docstring = _extract_docstring(node, source_bytes)
                content_text = _get_text(node, source_bytes)
                sym_hash = hashlib.sha256(content_text.encode("utf-8")).hexdigest()

                sym_type = SYMBOL_NODE_TYPES[node_type]
                if in_class and sym_type == SymbolType.FUNCTION:
                    sym_type = SymbolType.METHOD

                parent_symbol = scope_stack[-1] if scope_stack else None
                if scope_stack:
                    qualified_name = f"{file_path}:{'.'.join((*scope_stack, name))}"
                elif "." in name:
                    qualified_name = f"{file_path}:{name}"
                else:
                    qualified_name = f"{file_path}:{name}"

                sym = IndexedSymbol(
                    name=name,
                    qualified_name=qualified_name,
                    symbol_type=sym_type,
                    start_line=start_line,
                    end_line=end_line,
                    signature=signature,
                    content_hash=sym_hash,
                    docstring=docstring,
                    file_path=file_path,
                    parent_symbol=parent_symbol,
                )
                indexed.symbols.append(sym)

                if node_type in CLASS_CONTEXT_NODE_TYPES:
                    indexed.relationships.extend(
                        _extract_base_relations(node, source_bytes, file_path, name)
                    )

                next_enclosing_symbol = name
                if node_type in CONTAINER_NODE_TYPES:
                    next_scope = (*scope_stack, name)

        # Call detection attributed to the innermost enclosing symbol
        if node_type in CALL_NODE_TYPES:
            func_name = _get_name_from_call(node, source_bytes) or _extract_name(node)
            if func_name:
                line_no = node.start_point[0] + 1 if hasattr(node, "start_point") else None
                indexed.relationships.append(IndexedRelationship(
                    source_symbol=enclosing_symbol,
                    target_symbol=func_name,
                    source_file_path=file_path,
                    target_file_path=None,
                    relation_type=RelationType.CALLS,
                    certainty=RelationCertainty.INFERRED,
                    line_number=line_no,
                    evidence=f"Call syntax at {file_path}:{line_no if line_no is not None else '?'}",
                ))

        # Import detection (including Bash source / .)
        if node_type in IMPORT_NODE_TYPES:
            imports = _extract_imports(node, source_bytes, file_path)
            indexed.relationships.extend(imports)
        elif node_type == "command" and indexed.language == "shell":
            indexed.relationships.extend(
                _extract_bash_source_import(node, source_bytes, file_path)
            )

        # Recurse
        if hasattr(node, "children"):
            for child in node.children:
                self._walk_tree(
                    child,
                    source_bytes,
                    file_path,
                    indexed,
                    in_class=new_in_class,
                    scope_stack=next_scope,
                    enclosing_symbol=next_enclosing_symbol,
                )

    def _extract_signature(self, node: Any, source_bytes: bytes) -> str | None:
        """Extract a function/method signature (first line or declaration)."""
        text = _get_text(node, source_bytes)
        first_line = text.split("\n")[0].strip()
        if len(first_line) > 200:
            return first_line[:200] + "..."
        return first_line

    async def index_repository(
        self,
        mirror: GitMirror,
        commit_sha: str,
        file_paths: list[str] | None = None,
        reuse_hashes: dict[str, str] | None = None,
    ) -> IndexResult:
        """
        Index all supported files at a given commit using bounded memory-aware batches.
        """
        result = IndexResult()
        reuse_hashes = reuse_hashes or {}
        parse_warning_paths: list[str] = []

        if file_paths is None:
            structure = await mirror.analyze_structure(commit_sha)
            file_paths = [p for p in structure.file_paths if detect_language(p) is not None]

        supported_paths: list[str] = []
        for file_path in file_paths:
            lang = detect_language(file_path)
            if lang is None:
                result.unsupported.append(file_path)
            else:
                supported_paths.append(file_path)

        semaphore = asyncio.Semaphore(4)
        batch_size = 32

        async def _process_one(path: str) -> IndexedFile | None:
            lang = detect_language(path)
            content = await mirror.get_file_content(path, commit_sha)
            if content is None:
                result.warnings.append(f"Could not read {path}")
                return None
            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if reuse_hashes.get(path) == content_hash:
                logger.debug("reusing_index_entry", file=path)
                return None
            if lang in CODE_LANGUAGES:
                result.code_files_processed += 1
            async with semaphore:
                return await self.index_file(path, content, mirror)

        for idx in range(0, len(supported_paths), batch_size):
            batch = supported_paths[idx : idx + batch_size]
            indexed_batch = await asyncio.gather(*(_process_one(p) for p in batch))
            for indexed_file in indexed_batch:
                if indexed_file is None:
                    continue
                lang = indexed_file.language
                result.files.append(indexed_file)
                if indexed_file.warnings:
                    parse_warning_paths.append(indexed_file.path)

                if indexed_file.errors:
                    result.errors.extend(f"{indexed_file.path}: {error}" for error in indexed_file.errors)
                elif not indexed_file.is_supported:
                    result.unsupported.append(indexed_file.path)
                    if not indexed_file.parser_available and lang in CODE_LANGUAGES:
                        result.unsupported_languages[lang] = result.unsupported_languages.get(lang, 0) + 1

                result.total_symbols += len(indexed_file.symbols)
                result.total_relationships += len(indexed_file.relationships)

        if parse_warning_paths:
            examples = ", ".join(parse_warning_paths[:5])
            remaining = len(parse_warning_paths) - min(len(parse_warning_paths), 5)
            if remaining:
                examples += f", and {remaining} more"
            result.warnings.append(
                f"Tree-sitter recovered partial AST for {len(parse_warning_paths)} "
                f"file(s) with localized syntax warnings; examples: {examples}"
            )

        if result.unsupported_languages:
            missing_desc = ", ".join(
                f"{lang} ({count} files)" for lang, count in sorted(result.unsupported_languages.items())
            )
            result.errors.append(
                f"Parser unavailable for detected code languages: {missing_desc}"
            )

        logger.info(
            "indexed_repository",
            commit=commit_sha[:12],
            files=len(result.files),
            symbols=result.total_symbols,
            relationships=result.total_relationships,
            unsupported=len(result.unsupported),
            unsupported_languages=result.unsupported_languages,
            partial_recovery_files=len(parse_warning_paths),
            errors=len(result.errors),
        )
        return result

    def get_security_sensitive_symbols(self, symbols: list[IndexedSymbol]) -> list[IndexedSymbol]:
        """Filter symbols that are security-sensitive based on name/signature."""
        return [s for s in symbols if _is_security_sensitive(s.name, s.signature)]


# Singleton
indexer = CodeIndexer()
