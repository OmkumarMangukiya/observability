"""``search_logs`` — one bounded Loki query with honest totals (M5.4).

Every service in this repo logs structured JSON through structlog, and this
tool assumes that contract. Lines that are valid JSON are parsed, their
secret-looking keys are redacted, and they are re-serialised; lines that are
not JSON are returned verbatim and cannot be key-redacted. Keep services on
JSON logging: plain-text lines are an unsupported edge case.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, loki_client
from agent.tools.redaction import redact
from agent.tools.tool_logging import logged_tool

DEFAULT_LIMIT = 100
"""Default number of lines to return."""

MAX_LIMIT = 1000
"""Hard cap on the ``limit`` parameter; more lines is a context outage."""

QUERY_RANGE_PATH = "/loki/api/v1/query_range"

_JSON_PARSER = re.compile(r"\|\s*json\b")


@dataclass(frozen=True)
class LogLine:
    """One log line with its stream labels and parsed fields.

    Attributes:
        timestamp: When the service wrote the line (UTC).
        labels: The Loki stream labels (for example ``service_name``).
        fields: Parsed JSON fields, already redacted; ``None`` for plain text.
        line: The line text; JSON lines are re-dumped after redaction.
    """

    timestamp: datetime
    labels: dict[str, str]
    fields: dict[str, Any] | None
    line: str


@dataclass(frozen=True)
class LogSearch:
    """A log search's lines plus the window and totals behind them.

    Attributes:
        logql: The LogQL expression that was run.
        start: Window start (UTC).
        end: Window end (UTC).
        limit: The requested line limit.
        lines: Returned lines in chronological order.
        total_lines: Loki's ``totalPostFilterLines``, or ``None`` when the
            server did not report it (the true match count is then unknown).
    """

    logql: str
    start: datetime
    end: datetime
    limit: int
    lines: tuple[LogLine, ...]
    total_lines: int | None


@logged_tool("search_logs")
def search_logs(
    logql: str,
    start: datetime,
    end: datetime,
    limit: int = DEFAULT_LIMIT,
    *,
    client: JsonApiClient | None = None,
) -> ToolResult[LogSearch]:
    """Search Loki over one explicit window.

    ``start`` and ``end`` are required, so a drill cannot silently bleed into
    the previous hour. Loki runs the query newest-first, which means the most
    recent ``limit`` lines win when more match. Add ``| json`` before
    filtering on fields such as ``event`` so the pipeline can read them.

    JSON lines are parsed and their secret-looking keys redacted; non-JSON
    lines are returned verbatim (services are expected to log JSON).

    Args:
        logql: A full LogQL query, for example
            ``{service_name="payments"} | json | event="fault_injected"``.
        start: Timezone-aware window start.
        end: Timezone-aware window end; must be after ``start``.
        limit: Maximum lines to return (1..``MAX_LIMIT``).
        client: Loki client; defaults to LOKI_URL.

    Returns:
        A ``ToolResult`` whose ``data`` is the search. ``truncated`` is True
        when Loki matched more lines than were returned, and the note states
        "N of M". ``total_lines`` is ``None`` when Loki reported no stats.

    Raises:
        ToolError: The window, limit, or expression is invalid, Loki returned
            an error or an unexpected shape, or a line is malformed.
    """
    if not logql.strip():
        raise ToolError("logql must be a non-empty LogQL expression")
    _validate_window(start, end)
    _validate_limit(limit)

    client = client or loki_client()
    payload = client.get_json(
        QUERY_RANGE_PATH,
        params={
            "query": logql,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": limit,
            "direction": "backward",
        },
    )
    data = _ensure_success(payload)
    lines = _parse_streams(data)
    total_lines = _total_lines(data)

    return ToolResult(
        data=LogSearch(
            logql=logql,
            start=start,
            end=end,
            limit=limit,
            lines=lines,
            total_lines=total_lines,
        ),
        total=len(lines),
        truncated=total_lines is not None and total_lines > len(lines),
        notes=_notes(logql, lines, total_lines),
    )


def _validate_window(start: datetime, end: datetime) -> None:
    """Reject a window that cannot bound a search.

    Raises:
        ToolError: A bound is naive, or the window is empty or inverted.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ToolError("start and end must be timezone-aware datetimes")
    if start >= end:
        raise ToolError("start must be before end")


def _validate_limit(limit: int) -> None:
    """Reject a limit outside 1..``MAX_LIMIT``.

    Raises:
        ToolError: The limit is non-positive or over the hard cap.
    """
    if limit < 1:
        raise ToolError("limit must be at least 1")
    if limit > MAX_LIMIT:
        raise ToolError(
            f"limit {limit} exceeds the hard cap {MAX_LIMIT}; narrow the query or lower the limit"
        )


def _ensure_success(payload: dict[str, Any]) -> dict[str, Any]:
    """Return Loki's data object or raise with Loki's own error text.

    Raises:
        ToolError: The envelope is an error or has no data object.
    """
    status = payload.get("status")
    if status == "error":
        raise ToolError(f"Loki returned an error: {payload.get('error', 'unknown error')}")
    if status != "success":
        raise ToolError(f"Loki returned status {status!r}, expected 'success'")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ToolError("Loki response has no 'data' object")
    return data


def _parse_streams(data: dict[str, Any]) -> tuple[LogLine, ...]:
    """Merge every stream's values into one chronological line list.

    Raises:
        ToolError: The result is not a streams list or a value is malformed.
    """
    result_type = data.get("resultType")
    if result_type != "streams":
        raise ToolError(f"Loki returned resultType {result_type!r}, expected 'streams'")

    streams = data.get("result")
    if not isinstance(streams, list):
        raise ToolError("Loki response has no 'result' list")

    lines: list[LogLine] = []
    for stream in streams:
        if not isinstance(stream, dict):
            raise ToolError("Loki stream is not an object")
        raw_labels = stream.get("stream") or {}
        if not isinstance(raw_labels, dict):
            raise ToolError("Loki stream labels are not an object")
        labels = {str(key): str(value) for key, value in raw_labels.items()}

        values = stream.get("values") or []
        if not isinstance(values, list):
            raise ToolError("Loki stream has no 'values' list")
        for value in values:
            if not isinstance(value, list) or len(value) != 2:
                raise ToolError("Loki value is not a [timestamp, line] pair")
            timestamp, text = value
            if not isinstance(timestamp, str) or not isinstance(text, str):
                raise ToolError("Loki value pair must hold two strings")
            lines.append(_log_line(timestamp, text, labels))

    lines.sort(key=lambda item: item.timestamp)
    return tuple(lines)


def _log_line(timestamp: str, text: str, labels: dict[str, str]) -> LogLine:
    """Parse and redact one line, keeping the text for non-JSON input."""
    parsed = _try_json_object(text)
    if parsed is None:
        return LogLine(
            timestamp=_ns_to_datetime(timestamp),
            labels=labels,
            fields=None,
            line=text,
        )

    fields = redact(parsed)
    return LogLine(
        timestamp=_ns_to_datetime(timestamp),
        labels=labels,
        fields=fields,
        line=json.dumps(fields, separators=(",", ":")),
    )


def _try_json_object(text: str) -> dict[str, Any] | None:
    """Return the line parsed as a JSON object, or ``None`` when it is not one."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _ns_to_datetime(raw: str) -> datetime:
    """Convert Loki's integer nanosecond timestamp to an aware UTC datetime.

    Raises:
        ToolError: The timestamp is not an integer nanosecond value.
    """
    try:
        nanoseconds = int(raw)
    except ValueError as exc:
        raise ToolError(f"Loki timestamp {raw!r} is not an integer") from exc

    seconds, remainder = divmod(nanoseconds, 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=UTC) + timedelta(microseconds=remainder // 1000)


def _total_lines(data: dict[str, Any]) -> int | None:
    """Read Loki's ``totalPostFilterLines``, or ``None`` when absent.

    Raises:
        ToolError: The reported total is not a number.
    """
    stats = data.get("stats")
    if not isinstance(stats, dict):
        return None
    summary = stats.get("summary")
    if not isinstance(summary, dict):
        return None

    raw = summary.get("totalPostFilterLines")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"Loki totalPostFilterLines {raw!r} is not a number") from exc


def _notes(logql: str, lines: tuple[LogLine, ...], total_lines: int | None) -> tuple[str, ...]:
    """State what the result cannot say: truncation, absence, and parser gaps."""
    notes: list[str] = []
    if not lines:
        notes.append(
            "no lines matched; Loki ingestion can lag seconds to minutes — "
            "re-query once before concluding the service logged nothing"
        )
    elif total_lines is None:
        notes.append("Loki reported no totalPostFilterLines; the true match count is unknown")
    elif total_lines > len(lines):
        notes.append(
            f"showing {len(lines)} of {total_lines} matching lines (Loki newest-first); "
            f"narrow the query or raise limit (cap {MAX_LIMIT})"
        )

    if not _JSON_PARSER.search(logql):
        notes.append(
            'no `| json` parser in logql; field filters such as event="..." '
            "need it after the stream selector"
        )

    return tuple(notes)
