"""Secret redaction utilities for logs and error messages."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-bridge-[A-Za-z0-9_-]{8,}"),
    re.compile(r"sk-or-v1-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"xai-[A-Za-z0-9_-]{12,}"),
    re.compile(r"nvapi-[A-Za-z0-9_-]{12,}"),
    re.compile(r"gsk_[A-Za-z0-9_-]{12,}"),
    re.compile(r"pplx-[A-Za-z0-9_-]{12,}"),
    re.compile(r"fw_[A-Za-z0-9_-]{12,}"),
    re.compile(r"csk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"tgp_v1_[A-Za-z0-9_-]{12,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)

_HEADER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r'("(?:x-api-key|authorization)"\s*:\s*)"[^"]+"', re.IGNORECASE),
        rf'\1"{REDACTED}"',
    ),
    (
        re.compile(r"(Authorization\s*:\s*Bearer\s+)[^\s\"']+", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(r"(x-api-key\s*:\s*)[^\s\"']+", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
    (
        re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{16,}", re.IGNORECASE),
        rf"\1{REDACTED}",
    ),
)

_ENV_ASSIGNMENT_PATTERN = re.compile(
    r"(?:^|(?<=[\s;|&]))"
    r"((?:export\s+)?[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASS|CREDENTIAL|AUTH)[A-Z0-9_]*\s*=\s*)"
    r'(?:"[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s"\'\r\n]+)',
    re.MULTILINE,
)


def redact_secrets(text: str | None) -> str:
    """Mask known API keys, auth headers, and sensitive .env assignments in text."""
    if not text:
        return ""

    result = text
    for pattern, replacement in _HEADER_PATTERNS:
        result = pattern.sub(replacement, result)
    for pattern in _TOKEN_PATTERNS:
        result = pattern.sub(REDACTED, result)
    result = _ENV_ASSIGNMENT_PATTERN.sub(rf"\1{REDACTED}", result)
    return result


def redact_obj(obj: Any) -> Any:
    """Recursively redact secrets inside nested dicts, lists, tuples, and strings."""
    if obj is None:
        return None
    if isinstance(obj, str):
        return redact_secrets(obj)
    if isinstance(obj, dict):
        return {
            (redact_secrets(k) if isinstance(k, str) else k): redact_obj(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact_obj(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(item) for item in obj)
    return obj
