"""``find_deploy_markers`` — deploy evidence that is honest about absence (M5.7).

Markers exist only for a process booted with ``FAULT_BAD_DEPLOY=true``. A
normal restart and every runtime fault write nothing, so an empty result means
"deploys are not observable in this stack", never "no deploy happened".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient
from agent.tools.logs import LogLine, query_log_lines
from agent.tools.tool_logging import logged_tool

DEPLOY_SEARCH_LIMIT = 100
"""Deploy markers are rare; 100 is plenty for one window."""

ABSENCE_NOTE = (
    "no deploy markers in this window; deploys are NOT observable in this stack "
    "(only a process booted with FAULT_BAD_DEPLOY=true writes one) — "
    "this does not mean no deploy happened"
)

_SERVICE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class DeployMarker:
    """One ``event="deploy"`` log line, parsed for correlation.

    Attributes:
        service: The service that wrote the marker.
        timestamp: When Loki received the marker (UTC).
        git_sha: The deployed revision, or ``None`` when the line omitted it.
        fault: The fault baked into that deploy, or ``None`` when absent.
    """

    service: str
    timestamp: datetime
    git_sha: str | None
    fault: str | None


@dataclass(frozen=True)
class DeploySearch:
    """A deploy-marker search plus the window and totals behind it."""

    service: str
    logql: str
    start: datetime
    end: datetime
    markers: tuple[DeployMarker, ...]
    total_lines: int | None


@logged_tool("find_deploy_markers")
def find_deploy_markers(
    service: str,
    since: datetime,
    *,
    now: datetime | None = None,
    client: JsonApiClient | None = None,
) -> ToolResult[DeploySearch]:
    """Find deploy markers for one service over ``[since, now]``.

    Args:
        service: The service name in the Loki label, for example ``payments``.
        since: Timezone-aware window start.
        now: Window end; defaults to the current UTC time.
        client: Loki client; defaults to LOKI_URL.

    Returns:
        A ``ToolResult`` whose ``data`` holds the markers. An empty result
        carries the explicit "not observable" note; truncation is reported as
        "N of M" by the shared log query.

    Raises:
        ToolError: The service name is unsafe, the window is invalid, or Loki
            returned an error or an unexpected shape.
    """
    _validate_service(service)
    end = now or datetime.now(UTC)
    _validate_window(since, end)

    logql = f'{{service_name="{service}"}} | json | event="deploy"'
    search = query_log_lines(
        logql,
        since,
        end,
        limit=DEPLOY_SEARCH_LIMIT,
        client=client,
    )
    markers = tuple(
        marker for line in search.data.lines if (marker := _marker(service, line)) is not None
    )

    notes = list(search.notes)
    if not markers:
        notes.insert(0, ABSENCE_NOTE)

    return ToolResult(
        data=DeploySearch(
            service=service,
            logql=logql,
            start=since,
            end=end,
            markers=markers,
            total_lines=search.data.total_lines,
        ),
        total=len(markers),
        truncated=search.truncated,
        notes=tuple(notes),
    )


def _marker(service: str, line: LogLine) -> DeployMarker | None:
    """Turn one JSON log line into a marker, or ``None`` when it is not one."""
    fields = line.fields
    if fields is None:
        return None

    return DeployMarker(
        service=str(fields.get("service") or service),
        timestamp=line.timestamp,
        git_sha=_optional_str(fields.get("git_sha")),
        fault=_optional_str(fields.get("fault")),
    )


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


def _validate_service(service: str) -> None:
    """Reject a name that could break out of the stream selector.

    Raises:
        ToolError: The service name is empty or contains unsafe characters.
    """
    if not _SERVICE_NAME.fullmatch(service):
        raise ToolError(
            f"invalid service name {service!r}; expected letters, digits, '_', '.', or '-'"
        )


def _validate_window(since: datetime, end: datetime) -> None:
    """Reject a window that cannot bound a search.

    Raises:
        ToolError: A bound is naive, or the window is empty or inverted.
    """
    if since.tzinfo is None or end.tzinfo is None:
        raise ToolError("since and now must be timezone-aware datetimes")
    if since >= end:
        raise ToolError("since must be before now")
