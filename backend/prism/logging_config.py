"""Structured logging configuration with secret redaction."""

from __future__ import annotations

import logging
import re
from typing import Any

import structlog

from prism.config import get_settings

_REDACTED = "[REDACTED]"
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:token|secret|password|passwd|api[_-]?key|authorization|credential|private[_-]?key)"
)
_KEY_VALUE_RE = re.compile(
    r"(?i)(\b(?:[a-z0-9]+[_-])*(?:token|secret|password|passwd|api[_-]?key|"
    r"authorization|credential|private[_-]?key)\b"
    r"\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/@]+:[^\s/@]+@")
_URL_QUERY_RE = re.compile(
    r"(?i)(\b[a-z][a-z0-9+.-]*://[^\s?#]*)\?[^\s#]*"
)
_KNOWN_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"github_pat_[A-Za-z0-9_]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|"
    r"glpat-[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
    r"sk-(?:proj-|ant-|admin-|live-|test-)?[A-Za-z0-9_-]{8,}|"
    r"hf_[A-Za-z0-9]{8,}|npm_[A-Za-z0-9]{8,}|pypi-[A-Za-z0-9_-]{8,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{20,}"
    r")(?![A-Za-z0-9_])"
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(?:Bearer|Basic|Token)\s+[A-Za-z0-9\-._~+/]+=*")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)


def redact_sensitive_text(value: str) -> str:
    value = _PRIVATE_KEY_RE.sub(_REDACTED, value)
    value = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", value)
    # Query values are opaque credentials often (access_token, signature, code),
    # so remove the entire query rather than relying on a key-name allowlist.
    value = _URL_QUERY_RE.sub(r"\1?[REDACTED]", value)
    value = _AUTH_SCHEME_RE.sub(_REDACTED, value)
    value = _KEY_VALUE_RE.sub(r"\1[REDACTED]", value)
    return _KNOWN_TOKEN_RE.sub(_REDACTED, value)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        return {
            key: _REDACTED
            if _SENSITIVE_KEY_RE.search(str(key)) and item not in (None, "", _REDACTED)
            else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)
    return value


def _redact_processor(_logger, _method_name, event_dict):
    """Structlog processor that redacts secrets from keys and nested values."""
    return _redact_value(event_dict)


def setup_logging() -> None:
    settings = get_settings()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        level=level,
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_processor,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "prism") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
