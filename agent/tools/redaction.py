"""Secret redaction applied to every tool output (M5.1)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import fields, is_dataclass, replace
from typing import Any

REDACTED = "[REDACTED]"

_SECRET_KEY = re.compile(
    r"(token|key|password|passwd|secret|credential|authorization)",
    re.IGNORECASE,
)


def is_secret_key(name: str) -> bool:
    """Return True when ``name`` looks like it holds a secret.

    Shared by the mapping-key redactor and the line-level redactor in
    ``code_reader``, so both agree on what a secret key is.
    """
    return _SECRET_KEY.search(name) is not None


def redact(value: Any) -> Any:
    """Return a copy of ``value`` with secret-looking keys masked.

    Works on mappings, lists, tuples, and frozen dataclasses, so a tool's
    typed result can be redacted without losing its type.
    """
    if is_dataclass(value) and not isinstance(value, type):
        changes = {field.name: redact(getattr(value, field.name)) for field in fields(value)}
        return replace(value, **changes)
    if isinstance(value, Mapping):
        return {
            key: REDACTED if is_secret_key(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
