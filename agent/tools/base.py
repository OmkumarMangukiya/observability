"""Shared result types for the agent's read-only tools (M5.1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from typing import Any, Generic, TypeVar

from agent.tools.redaction import redact

T = TypeVar("T")


class ToolError(RuntimeError):
    """Raised when a tool cannot produce an honest result.

    Messages are written to be safe to show the model: no secrets, no stack
    traces, just what went wrong.
    """


@dataclass(frozen=True)
class ToolResult(Generic[T]):
    """A tool's data plus the metadata that keeps truncation honest.

    Attributes:
        data: The tool-specific payload.
        total: How many items the payload holds (or represents).
        truncated: True when the payload is a stated subset of the full result.
        notes: Human-readable caveats the model must read alongside the data.
    """

    data: T
    total: int
    truncated: bool = False
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe, redacted dict for the agent loop."""
        return redact(to_jsonable(self))


def to_jsonable(value: Any) -> Any:
    """Recursively convert dataclasses, datetimes, tuples, and mappings to JSON types."""
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    return value
