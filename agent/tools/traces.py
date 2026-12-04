"""``find_traces`` — one bounded TraceQL search against Tempo (M5.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, tempo_client
from agent.tools.tool_logging import logged_tool

DEFAULT_LIMIT = 20
"""Default number of traces to return (Tempo's own search default)."""

MAX_LIMIT = 100
"""Hard cap on the ``limit`` parameter; 100 trace ids is already a lot of context."""

SEARCH_PATH = "/api/search"

ROOT_NOT_RECEIVED = "<root span not yet received>"
"""Tempo's placeholder while a fresh trace's root span is not indexed yet."""

_SERVICE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class TraceRef:
    """One search hit: enough to decide whether to fetch the full trace.

    Attributes:
        trace_id: Tempo's trace id, safe to pass to ``get_trace``.
        root_service: Root span's service, or ``None`` when the root span has
            not reached the search index yet (ingestion lag).
        root_name: Root span's operation name, or ``None`` when unknown.
        start: When the root span started (UTC), or ``None`` when Tempo did
            not report it.
        duration_ms: Trace duration in milliseconds, as Tempo reported it.
        matched_spans: How many spans matched the query, or ``None`` when the
            response carried no span-set summary.
    """

    trace_id: str
    root_service: str | None
    root_name: str | None
    start: datetime | None
    duration_ms: int
    matched_spans: int | None


@dataclass(frozen=True)
class TraceSearch:
    """A search's traces plus the query and window that produced them.

    Attributes:
        query: The TraceQL expression that was run.
        service: The requested service name.
        min_duration_ms: The requested duration floor in milliseconds.
        status: The requested status filter, or ``None``.
        start: Window start (UTC).
        end: Window end (UTC).
        limit: The requested trace limit.
        traces: Returned traces in Tempo's order.
    """

    query: str
    service: str
    min_duration_ms: int
    status: str | None
    start: datetime
    end: datetime
    limit: int
    traces: tuple[TraceRef, ...]


@logged_tool("find_traces")
def find_traces(
    service: str,
    *,
    min_duration_ms: int,
    start: datetime,
    end: datetime,
    status: str | None = None,
    limit: int = DEFAULT_LIMIT,
    client: JsonApiClient | None = None,
) -> ToolResult[TraceSearch]:
    """Search Tempo for traces of one service over one explicit window.

    The query always filters on ``resource.service.name`` (dots — the trace
    attribute, unlike the ``service_name`` metric/log label) and
    ``duration > <min_duration_ms>ms``. ``status="error"`` adds
    ``status = error``; no other status value is accepted.

    ``start`` and ``end`` are required, so a search cannot silently fall back
    to Tempo's recent default window and miss older traces. Tempo expects
    Unix seconds, so the bounds are converted on the way out.

    Fresh traces can be missing from the search index for roughly 11 seconds,
    and their ``rootServiceName`` can be the placeholder
    ``"<root span not yet received>"``; both cases become explicit notes
    rather than silent gaps.

    Args:
        service: Plain service name, for example ``"payments"``.
        min_duration_ms: Only traces longer than this many milliseconds.
        start: Timezone-aware window start.
        end: Timezone-aware window end; must be after ``start``.
        status: ``None`` for any status, or ``"error"`` for failing traces.
        limit: Maximum traces to return (1..``MAX_LIMIT``).
        client: Tempo client; defaults to TEMPO_URL.

    Returns:
        A ``ToolResult`` whose ``data`` is the search. ``truncated`` is True
        when the result filled the limit, because Tempo reports no total match
        count and more matches may exist.

    Raises:
        ToolError: The service, duration, status, window, or limit is invalid,
            or Tempo returned an unexpected shape.
    """
    query = _traceql(service, min_duration_ms, status)
    _validate_window(start, end)
    _validate_limit(limit)

    client = client or tempo_client()
    payload = client.get_json(
        SEARCH_PATH,
        params={
            "q": query,
            "start": int(start.timestamp()),
            "end": int(end.timestamp()),
            "limit": limit,
        },
    )
    traces = _parse_traces(payload)
    search = TraceSearch(
        query=query,
        service=service,
        min_duration_ms=min_duration_ms,
        status=status,
        start=start,
        end=end,
        limit=limit,
        traces=traces,
    )

    return ToolResult(
        data=search,
        total=len(traces),
        truncated=len(traces) == limit,
        notes=_notes(search),
    )


def _traceql(service: str, min_duration_ms: int, status: str | None) -> str:
    """Build the one TraceQL query this tool is allowed to run.

    The service name is validated as a plain name, so it cannot break out of
    the string literal or extend the query.

    Raises:
        ToolError: The service, duration, or status is not acceptable.
    """
    if not _SERVICE_NAME.fullmatch(service):
        raise ToolError("service must be a plain name (letters, digits, _ . -)")
    if (
        isinstance(min_duration_ms, bool)
        or not isinstance(min_duration_ms, int)
        or min_duration_ms < 0
    ):
        raise ToolError("min_duration_ms must be a non-negative integer")
    if status is not None and status != "error":
        raise ToolError("status must be None or 'error'")

    clauses = [
        f'resource.service.name = "{service}"',
        f"duration > {min_duration_ms}ms",
    ]
    if status is not None:
        clauses.append(f"status = {status}")
    return "{ " + " && ".join(clauses) + " }"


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


def _parse_traces(payload: dict[str, Any]) -> tuple[TraceRef, ...]:
    """Parse Tempo's ``traces`` list, tolerating an omitted empty list.

    Raises:
        ToolError: The envelope has a malformed ``traces`` value or row.
    """
    raw_traces = payload.get("traces")
    if raw_traces is None:
        return ()
    if not isinstance(raw_traces, list):
        raise ToolError("Tempo search response has no 'traces' list")
    return tuple(_trace_ref(raw, index) for index, raw in enumerate(raw_traces))


def _trace_ref(raw: Any, index: int) -> TraceRef:
    """Parse one trace row into a ``TraceRef``.

    Raises:
        ToolError: The row is not an object or lacks a usable id or duration.
    """
    if not isinstance(raw, dict):
        raise ToolError(f"Tempo trace #{index} is not an object")

    trace_id = raw.get("traceID")
    if not isinstance(trace_id, str) or not trace_id:
        raise ToolError(f"Tempo trace #{index} has no traceID")

    duration = raw.get("durationMs")
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 0:
        raise ToolError(f"Tempo trace #{index} has no non-negative integer durationMs")

    return TraceRef(
        trace_id=trace_id,
        root_service=_optional_text(raw.get("rootServiceName"), index, "rootServiceName"),
        root_name=_optional_text(raw.get("rootTraceName"), index, "rootTraceName"),
        start=_start_time(raw.get("startTimeUnixNano"), index),
        duration_ms=duration,
        matched_spans=_matched_spans(raw, index),
    )


def _optional_text(value: Any, index: int, field: str) -> str | None:
    """Return a non-empty string, or ``None`` for Tempo's placeholder/empty value.

    Raises:
        ToolError: The value is neither a string nor null.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError(f"Tempo trace #{index} has non-string {field}")

    text = value.strip()
    if not text or text == ROOT_NOT_RECEIVED:
        return None
    return text


def _start_time(value: Any, index: int) -> datetime | None:
    """Convert Tempo's nanosecond string to an aware UTC datetime.

    Tempo 2.6 marshals uint64 as a string; an int is accepted too. A missing
    value stays ``None`` instead of guessing a time.

    Raises:
        ToolError: The value is present but not an integer nanosecond count.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ToolError(f"Tempo trace #{index} has an invalid startTimeUnixNano")

    try:
        nanoseconds = int(value)
    except ValueError as exc:
        raise ToolError(f"Tempo trace #{index} has an invalid startTimeUnixNano") from exc

    seconds, remainder = divmod(nanoseconds, 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=UTC) + timedelta(microseconds=remainder // 1000)


def _matched_spans(raw: dict[str, Any], index: int) -> int | None:
    """Sum Tempo's matched-span counts across ``spanSets`` or ``spanSet``.

    Tempo 2.6.1 emits the deprecated singular ``spanSet``; newer builds emit
    the repeated ``spanSets``. Both shapes are accepted.

    Raises:
        ToolError: A span-set field is present but malformed.
    """
    span_sets = raw.get("spanSets")
    if span_sets is not None:
        if not isinstance(span_sets, list):
            raise ToolError(f"Tempo trace #{index} has non-list spanSets")
        if span_sets:
            return sum(_span_set_matched(item, index) for item in span_sets)

    span_set = raw.get("spanSet")
    if span_set is not None:
        if not isinstance(span_set, dict):
            raise ToolError(f"Tempo trace #{index} has non-object spanSet")
        return _span_set_matched(span_set, index)

    return None


def _span_set_matched(span_set: Any, index: int) -> int:
    """Read one span set's ``matched`` count, defaulting to zero when omitted.

    Raises:
        ToolError: The span set or its matched count is malformed.
    """
    if not isinstance(span_set, dict):
        raise ToolError(f"Tempo trace #{index} has a malformed span set")

    matched = span_set.get("matched", 0)
    if isinstance(matched, bool) or not isinstance(matched, int) or matched < 0:
        raise ToolError(f"Tempo trace #{index} has a malformed span-set matched count")
    return matched


def _notes(search: TraceSearch) -> tuple[str, ...]:
    """State what the result cannot say: lag, unknown roots, stale rows, truncation."""
    notes: list[str] = []
    if not search.traces:
        notes.append(
            "no traces matched; Tempo's search index can lag ~11 s behind ingestion — "
            "re-query once, or take a trace_id from Loki (fault_injected / *_call_failed) "
            "and call get_trace"
        )
        return tuple(notes)

    missing_roots = sum(1 for trace in search.traces if trace.root_service is None)
    if missing_roots:
        notes.append(
            f"{missing_roots} trace(s) have no root span in the search index yet "
            "(ingestion lag); fetch them by trace_id with get_trace"
        )

    missing_starts = sum(1 for trace in search.traces if trace.start is None)
    if missing_starts:
        notes.append(
            f"{missing_starts} trace(s) carry no start time in the search response; "
            "correlate them by trace_id instead"
        )

    if any(trace.start is not None and trace.start < search.start for trace in search.traces):
        notes.append(
            "some traces started before the window (a later span matched); "
            "compare start times with the alert before treating them as current"
        )

    if len(search.traces) == search.limit:
        notes.append(
            f"returned the full limit of {search.limit} traces; Tempo reports no total "
            f"match count, so more may exist — narrow the window, raise min_duration_ms, "
            f"or raise limit (cap {MAX_LIMIT})"
        )

    return tuple(notes)
