"""Unified static analysis adapter interface for Tree-sitter, SCIP, and CodeQL.

All adapters report real host tool availability and versions. When an optional
tool such as SCIP or CodeQL is not installed or configured, its adapter reports
``unavailable`` honestly rather than fabricating findings or symbol graphs.
"""

from __future__ import annotations

import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from prism.config import get_settings
from prism.core.indexer import CODE_LANGUAGES, is_parser_available
from prism.logging_config import get_logger

logger = get_logger("prism.integrations.static_analysis")


@dataclass(frozen=True)
class ToolAvailability:
    tool: str
    available: bool
    configured: bool
    status: str  # ready | unavailable | disabled
    version: str | None = None
    reason: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "available": self.available,
            "configured": self.configured,
            "status": self.status,
            "version": self.version,
            "reason": self.reason,
            "details": self.details,
        }


class StaticAnalysisAdapter(ABC):
    """Base contract for AST, cross-file symbol, and security analysis engines."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def check_availability(self) -> ToolAvailability: ...


def _probe_binary_version(cmd: list[str], timeout: float = 4.0) -> tuple[bool, str | None]:
    binary = shutil.which(cmd[0])
    if not binary:
        return False, None
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return proc.returncode == 0, out[0].strip()[:120] if out else None
    except (OSError, subprocess.SubprocessError):
        return True, None


class TreeSitterAdapter(StaticAnalysisAdapter):
    """Primary fast AST extractor backed by language-specific Tree-sitter grammars."""

    @property
    def name(self) -> str:
        return "tree-sitter"

    def check_availability(self) -> ToolAvailability:
        loaded = sorted(lang for lang in CODE_LANGUAGES if is_parser_available(lang))
        missing = sorted(lang for lang in CODE_LANGUAGES if not is_parser_available(lang))
        return ToolAvailability(
            tool=self.name,
            available=bool(loaded),
            configured=True,
            status="ready" if loaded else "unavailable",
            version="bundled",
            reason=None if not missing else f"Missing grammars for: {', '.join(missing)}",
            details={"supported_languages": loaded, "missing_languages": missing},
        )


class ScipAdapter(StaticAnalysisAdapter):
    """Optional SCIP cross-file precision symbol/reference indexer."""

    _INDEXERS = ("scip", "scip-python", "scip-typescript", "scip-dotnet", "scip-go", "rust-analyzer")

    @property
    def name(self) -> str:
        return "scip"

    def check_availability(self) -> ToolAvailability:
        settings = get_settings()
        if not settings.scip_enabled:
            return ToolAvailability(
                tool=self.name,
                available=False,
                configured=False,
                status="disabled",
                reason="SCIP indexing disabled in configuration",
            )
        found: dict[str, str | None] = {}
        for binary in self._INDEXERS:
            if shutil.which(binary):
                ok, version = _probe_binary_version([binary, "--version"])
                if ok or version is not None or shutil.which(binary):
                    found[binary] = version
        if not found:
            return ToolAvailability(
                tool=self.name,
                available=False,
                configured=True,
                status="unavailable",
                reason="No SCIP CLI or language indexer installed on PATH (Tree-sitter fallback remains active)",
                details={"checked_binaries": list(self._INDEXERS)},
            )
        first_tool = next(iter(found))
        return ToolAvailability(
            tool=self.name,
            available=True,
            configured=True,
            status="ready",
            version=found[first_tool],
            details={"installed_indexers": found},
        )


class CodeQLAdapter(StaticAnalysisAdapter):
    """Optional CodeQL deeper security query pack runner."""

    @property
    def name(self) -> str:
        return "codeql"

    def check_availability(self) -> ToolAvailability:
        settings = get_settings()
        if not settings.codeql_enabled:
            return ToolAvailability(
                tool=self.name,
                available=False,
                configured=False,
                status="disabled",
                reason="CodeQL analysis is optional and disabled by default",
            )
        ok, version = _probe_binary_version(["codeql", "--version"])
        if not shutil.which("codeql"):
            return ToolAvailability(
                tool=self.name,
                available=False,
                configured=True,
                status="unavailable",
                reason="codeql CLI not found on PATH",
            )
        return ToolAvailability(
            tool=self.name,
            available=bool(ok),
            configured=True,
            status="ready" if ok else "unavailable",
            version=version,
            reason=None if ok else "codeql CLI failed version check",
        )


def get_static_analysis_adapters() -> list[StaticAnalysisAdapter]:
    return [TreeSitterAdapter(), ScipAdapter(), CodeQLAdapter()]


def inspect_static_analysis_capabilities() -> list[dict[str, Any]]:
    return [adapter.check_availability().to_dict() for adapter in get_static_analysis_adapters()]
