"""``get_trace`` — fetch and flatten one Tempo trace (M5.6).

Tempo answers ``GET /api/traces/<id>`` with **OTLP batch JSON** when asked
for JSON: ``{"batches": [{resource, scopeSpans}]}``. Span and trace ids are
base64 in that shape, so they are decoded to hex to match the ids that
``find_traces`` and Loki show.

The useful number in a trace is **self-time**: duration minus the direct
children. A negative self-time is kept on purpose — it means a child
outlived its parent, so the caller timed out and walked away.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, tempo_client
from agent.tools.tool_logging import logged_tool

MAX_SPANS = 100
"""Hard cap on returned spans; drill traces held single-digit counts."""

MAX_ATTRIBUTE_CHARS = 2048
"""Longest attribute value kept, in characters."""

TRUNCATION_MARKER = "…[truncated]"

TRACE_PATH = "/api/traces/"

_TRACE_ID = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX_ID = re.compile(r"^[0-9a-fA-F]+$")

_HTTP_STATUS_KEYS = ("http.status_code", "http.response.status_code")
"""Old and new semconv spellings; this stack exports the old one."""


@dataclass(frozen=True)
class TraceSpan:
    """One span with its tree position and the time it spent itself.

    Attributes:
        span_id: Span id as hex (decoded from OTLP's base64).
        parent_span_id: Parent span id as hex, or ``None`` for a root.
        name: Operation name, for example ``"POST /payments/process"``.
        service: The batch's ``service.name``, or ``None`` when absent.
        start: Span start (UTC).
        end: Span end (UTC).
        duration_ms: Wall-clock duration in milliseconds.
        self_time_ms: ``duration_ms`` minus direct children; never clamped,
            so it can be negative when a child outlived the parent.
        http_status_code: ``http.status_code`` from the attributes, if set.
        depth: Distance from a root span (0); orphaned spans are depth 0.
        attributes: Decoded span attributes, oversized values truncated.
        truncated_attributes: Names of attributes whose values were cut.
    """

    span_id: str
    parent_span_id: str | None
    name: str
    service: str | None
    start: datetime
    end: datetime
    duration_ms: float
    self_time_ms: float
    http_status_code: int | None
    depth: int
    attributes: dict[str, Any]
    truncated_attributes: tuple[str, ...]


@dataclass(frozen=True)
class Trace:
    """One trace's spans plus the totals that keep the cap honest.

    Attributes:
        trace_id: The requested trace id, normalized to lowercase hex.
        spans: Returned spans in waterfall order (start time, then duration).
        span_count: How many spans the trace held before the cap.
        root_span_id: The earliest root span, or ``None`` for an empty trace.
    """

    trace_id: str
    spans: tuple[TraceSpan, ...]
    span_count: int
    root_span_id: str | None


@dataclass
class _ParsedSpan:
    """A span before self-time and depth are known (internal)."""

    span_id: str
    parent_span_id: str | None
    name: str
    service: str | None
    start_ns: int
    end_ns: int
    http_status_code: int | None
    attributes: dict[str, Any]
    truncated_attributes: tuple[str, ...]
    self_ns: int = 0
    depth: int = 0


@logged_tool("get_trace")
def get_trace(trace_id: str, *, client: JsonApiClient | None = None) -> ToolResult[Trace]:
    """Fetch one trace from Tempo and compute per-span self-time.

    Tempo is asked for JSON explicitly (``Accept: application/json``);
    without that header it answers with protobuf.

    Args:
        trace_id: 32 hex characters, for example from ``find_traces`` or a
            Loki ``trace_id`` field.
        client: Tempo client; defaults to TEMPO_URL.

    Returns:
        A ``ToolResult`` whose ``data`` is the trace. ``total`` is the real
        span count, and ``truncated`` is True when spans or attribute values
        were capped. Notes explain dropped spans, negative self-time, orphaned
        spans, and an empty result.

    Raises:
        ToolError: The id is invalid, Tempo failed, the payload is not OTLP
            batch JSON, or a span is malformed.
    """
    normalized = _validate_trace_id(trace_id)

    client = client or tempo_client()
    payload = client.get_json(
        f"{TRACE_PATH}{normalized}",
        headers={"Accept": "application/json"},
    )
    parsed = _parse_batches(payload)
    _add_self_times(parsed)
    _add_depths(parsed)

    kept, dropped = _select(parsed)
    spans = tuple(_freeze(span) for span in kept)
    root = _root_span(parsed)
    orphaned = _count_orphans(parsed)

    trace = Trace(
        trace_id=normalized,
        spans=spans,
        span_count=len(parsed),
        root_span_id=root.span_id if root is not None else None,
    )

    return ToolResult(
        data=trace,
        total=len(parsed),
        truncated=dropped > 0 or any(span.truncated_attributes for span in spans),
        notes=_notes(trace, dropped, orphaned),
    )


def _validate_trace_id(trace_id: str) -> str:
    """Normalize a trace id to lowercase hex, rejecting anything path-unsafe.

    Raises:
        ToolError: The id is not exactly 32 hex characters.
    """
    if not isinstance(trace_id, str) or not _TRACE_ID.fullmatch(trace_id):
        raise ToolError("trace_id must be exactly 32 hex characters")
    return trace_id.lower()


def _parse_batches(payload: dict[str, Any]) -> list[_ParsedSpan]:
    """Flatten every batch/scope/span into one list.

    Raises:
        ToolError: The envelope is not OTLP batch JSON, or a span is malformed.
    """
    batches = payload.get("batches")
    if batches is None:
        if "data" in payload:
            raise ToolError(
                "Tempo returned Jaeger JSON; get_trace expects OTLP batch JSON "
                "with a 'batches' list (send Accept: application/json)"
            )
        raise ToolError("Tempo response has no 'batches' list; expected OTLP batch JSON")
    if not isinstance(batches, list):
        raise ToolError("Tempo response 'batches' is not a list")

    parsed: list[_ParsedSpan] = []
    for batch_index, batch in enumerate(batches):
        if not isinstance(batch, dict):
            raise ToolError(f"Tempo batch #{batch_index} is not an object")

        resource = batch.get("resource") or {}
        if not isinstance(resource, dict):
            raise ToolError(f"Tempo batch #{batch_index} has a non-object resource")
        service = _service_name(resource.get("attributes"), batch_index)

        scope_spans = batch.get("scopeSpans")
        if scope_spans is None:
            # Tempo 1.x called it instrumentationLibrarySpans.
            scope_spans = batch.get("instrumentationLibrarySpans") or []
        if not isinstance(scope_spans, list):
            raise ToolError(f"Tempo batch #{batch_index} has non-list scopeSpans")

        for scope in scope_spans:
            if not isinstance(scope, dict):
                raise ToolError(f"Tempo batch #{batch_index} has a non-object scope")
            spans = scope.get("spans") or []
            if not isinstance(spans, list):
                raise ToolError(f"Tempo batch #{batch_index} has non-list spans")
            parsed.extend(_parse_span(raw, service, index) for index, raw in enumerate(spans))

    _reject_duplicate_ids(parsed)
    return parsed


def _service_name(attributes: Any, batch_index: int) -> str | None:
    """Read ``service.name`` from one batch's resource attributes.

    Raises:
        ToolError: The attribute list or a value is malformed.
    """
    if attributes is None:
        return None
    decoded = _decode_attributes(attributes, f"batch #{batch_index} resource")
    service = decoded.get("service.name")
    return service if isinstance(service, str) else None


def _parse_span(raw: Any, service: str | None, index: int) -> _ParsedSpan:
    """Parse one OTLP span into the internal shape.

    Raises:
        ToolError: A required field is missing, an id is malformed, or the
            span's times do not make sense.
    """
    if not isinstance(raw, dict):
        raise ToolError(f"Tempo span #{index} is not an object")

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ToolError(f"Tempo span #{index} has no name")

    start_ns = _nanoseconds(raw, "startTimeUnixNano", index)
    end_ns = _nanoseconds(raw, "endTimeUnixNano", index)
    if end_ns < start_ns:
        raise ToolError(f"Tempo span #{index} ends before it starts")

    parent = raw.get("parentSpanId")
    parent_span_id = (
        _decode_id(parent, expected_bytes=8, field="parentSpanId", index=index) if parent else None
    )

    attributes = _decode_attributes(raw.get("attributes"), f"span #{index}")
    return _ParsedSpan(
        span_id=_decode_id(raw.get("spanId"), expected_bytes=8, field="spanId", index=index),
        parent_span_id=parent_span_id,
        name=name,
        service=service,
        start_ns=start_ns,
        end_ns=end_ns,
        http_status_code=_http_status(attributes),
        attributes=attributes,
        truncated_attributes=_truncate_attributes(attributes),
    )


def _decode_id(value: Any, *, expected_bytes: int, field: str, index: int) -> str:
    """Decode an OTLP base64 id to hex, tolerating an already-hex value.

    Raises:
        ToolError: The id is absent, not base64/hex, or the wrong length.
    """
    if not isinstance(value, str) or not value:
        raise ToolError(f"Tempo span #{index} has no {field}")

    if _HEX_ID.fullmatch(value) and len(value) == expected_bytes * 2:
        return value.lower()

    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolError(f"Tempo span #{index} has an invalid {field}") from exc
    if len(decoded) != expected_bytes:
        raise ToolError(f"Tempo span #{index} has an invalid {field}")
    return decoded.hex()


def _nanoseconds(raw: dict[str, Any], field: str, index: int) -> int:
    """Read a nanosecond timestamp that Tempo may marshal as a string.

    Raises:
        ToolError: The field is missing, non-numeric, or a boolean.
    """
    value = raw.get(field)
    if value is None or value == "":
        raise ToolError(f"Tempo span #{index} has no {field}")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ToolError(f"Tempo span #{index} has an invalid {field}")
    try:
        return int(value)
    except ValueError as exc:
        raise ToolError(f"Tempo span #{index} has an invalid {field}") from exc


def _decode_attributes(items: Any, owner: str) -> dict[str, Any]:
    """Decode an OTLP attribute list into a plain dict.

    Raises:
        ToolError: The list or an attribute value is malformed.
    """
    if items is None:
        return {}
    if not isinstance(items, list):
        raise ToolError(f"Tempo {owner} attributes are not a list")

    decoded: dict[str, Any] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise ToolError(f"Tempo {owner} has a malformed attribute")
        decoded[item["key"]] = _attribute_value(item.get("value"), owner, item["key"])
    return decoded


def _attribute_value(value: Any, owner: str, key: str) -> Any:
    """Decode one OTLP ``AnyValue``.

    Raises:
        ToolError: The value is not a recognized ``AnyValue`` shape.
    """
    if not isinstance(value, dict):
        raise ToolError(f"Tempo {owner} attribute {key!r} has no value object")
    if "stringValue" in value:
        return value["stringValue"]
    if "boolValue" in value:
        return value["boolValue"]
    if "intValue" in value:
        try:
            return int(value["intValue"])
        except (TypeError, ValueError) as exc:
            raise ToolError(f"Tempo {owner} attribute {key!r} has an invalid intValue") from exc
    if "doubleValue" in value:
        try:
            return float(value["doubleValue"])
        except (TypeError, ValueError) as exc:
            raise ToolError(f"Tempo {owner} attribute {key!r} has an invalid doubleValue") from exc
    if "bytesValue" in value:
        return value["bytesValue"]
    if "arrayValue" in value:
        array = value["arrayValue"] or {}
        if not isinstance(array, dict) or not isinstance(array.get("values", []), list):
            raise ToolError(f"Tempo {owner} attribute {key!r} has a malformed arrayValue")
        return [_attribute_value(item, owner, key) for item in array.get("values", [])]
    if "kvlistValue" in value:
        entries = value["kvlistValue"] or {}
        if not isinstance(entries, dict) or not isinstance(entries.get("values", []), list):
            raise ToolError(f"Tempo {owner} attribute {key!r} has a malformed kvlistValue")
        return _decode_attributes(entries.get("values", []), owner)
    return None


def _http_status(attributes: dict[str, Any]) -> int | None:
    """Return the HTTP status code attribute as an int, or ``None``."""
    for key in _HTTP_STATUS_KEYS:
        if key not in attributes:
            continue
        value = attributes[key]
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
        return None
    return None


def _truncate_attributes(attributes: dict[str, Any]) -> tuple[str, ...]:
    """Cut oversized attribute values in place, returning the cut keys."""
    truncated: list[str] = []
    for key, value in attributes.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if len(text) > MAX_ATTRIBUTE_CHARS:
            attributes[key] = text[:MAX_ATTRIBUTE_CHARS] + TRUNCATION_MARKER
            truncated.append(key)
    return tuple(truncated)


def _reject_duplicate_ids(spans: list[_ParsedSpan]) -> None:
    """A trace cannot have two spans with the same id.

    Raises:
        ToolError: Two spans share an id.
    """
    seen: set[str] = set()
    for span in spans:
        if span.span_id in seen:
            raise ToolError(f"Tempo trace has a duplicate span id {span.span_id}")
        seen.add(span.span_id)


def _add_self_times(spans: list[_ParsedSpan]) -> None:
    """Subtract each span's direct children from its duration, in place.

    Negative values are intentional: they mean a child outlived its parent.
    """
    by_id = {span.span_id: span for span in spans}
    child_ns: dict[str, int] = defaultdict(int)
    for span in spans:
        if span.parent_span_id in by_id:
            child_ns[span.parent_span_id] += span.end_ns - span.start_ns
    for span in spans:
        span.self_ns = (span.end_ns - span.start_ns) - child_ns[span.span_id]


def _add_depths(spans: list[_ParsedSpan]) -> None:
    """Set each span's distance from a root, in place.

    Raises:
        ToolError: The parent links contain a cycle.
    """
    by_id = {span.span_id: span for span in spans}
    cache: dict[str, int] = {}

    def depth(span_id: str, visiting: set[str]) -> int:
        if span_id in cache:
            return cache[span_id]
        if span_id in visiting:
            raise ToolError("Tempo trace has a parent cycle")
        parent = by_id[span_id].parent_span_id
        if parent is None or parent not in by_id:
            value = 0
        else:
            value = depth(parent, visiting | {span_id}) + 1
        cache[span_id] = value
        return value

    for span in spans:
        span.depth = depth(span.span_id, set())


def _root_span(spans: list[_ParsedSpan]) -> _ParsedSpan | None:
    """Return the earliest span whose parent is absent (a true or orphaned root)."""
    ids = _ids(spans)
    roots = [
        span for span in spans if span.parent_span_id is None or span.parent_span_id not in ids
    ]
    if not roots:
        return None
    return min(roots, key=lambda span: span.start_ns)


def _ids(spans: list[_ParsedSpan]) -> set[str]:
    return {span.span_id for span in spans}


def _select(spans: list[_ParsedSpan]) -> tuple[list[_ParsedSpan], int]:
    """Keep the root and the longest spans, returning the kept list and drop count."""
    if len(spans) <= MAX_SPANS:
        return _waterfall(spans), 0

    root = _root_span(spans)
    kept_ids = {root.span_id} if root is not None else set()
    rest = sorted(
        (span for span in spans if span.span_id not in kept_ids),
        key=lambda span: span.end_ns - span.start_ns,
        reverse=True,
    )
    kept_ids.update(span.span_id for span in rest[: MAX_SPANS - len(kept_ids)])
    kept = [span for span in spans if span.span_id in kept_ids]
    return _waterfall(kept), len(spans) - len(kept)


def _waterfall(spans: list[_ParsedSpan]) -> list[_ParsedSpan]:
    """Order spans by start time, longest first on a tie."""
    return sorted(spans, key=lambda span: (span.start_ns, -(span.end_ns - span.start_ns)))


def _freeze(span: _ParsedSpan) -> TraceSpan:
    """Convert an internal span into the public frozen shape."""
    duration_ns = span.end_ns - span.start_ns
    return TraceSpan(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        name=span.name,
        service=span.service,
        start=_to_datetime(span.start_ns),
        end=_to_datetime(span.end_ns),
        duration_ms=round(duration_ns / 1_000_000, 3),
        self_time_ms=round(span.self_ns / 1_000_000, 3),
        http_status_code=span.http_status_code,
        depth=span.depth,
        attributes=span.attributes,
        truncated_attributes=span.truncated_attributes,
    )


def _to_datetime(nanoseconds: int) -> datetime:
    """Convert a nanosecond timestamp to an aware UTC datetime."""
    seconds, remainder = divmod(nanoseconds, 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=UTC) + timedelta(microseconds=remainder // 1000)


def _count_orphans(spans: list[_ParsedSpan]) -> int:
    """Count spans whose parent id is not in the fetched trace."""
    present = _ids(spans)
    total = 0
    for span in spans:
        if span.parent_span_id is not None and span.parent_span_id not in present:
            total += 1
    return total


def _notes(trace: Trace, dropped: int, orphaned: int) -> tuple[str, ...]:
    """State what the result cannot say: emptiness, drops, cuts, negatives, orphans."""
    notes: list[str] = []

    if not trace.spans:
        notes.append(
            "Tempo returned no spans for this trace id — it may not be ingested yet "
            "or may be past retention; re-check the id with find_traces or a Loki trace_id"
        )
        return tuple(notes)

    if dropped:
        notes.append(
            f"trace has {trace.span_count} spans (cap {MAX_SPANS}); kept the root and the "
            f"longest {len(trace.spans) - 1}, dropped {dropped} — not shown, so do not "
            "assume their absence"
        )

    truncated = sum(len(span.truncated_attributes) for span in trace.spans)
    if truncated:
        notes.append(
            f"{truncated} attribute value(s) longer than {MAX_ATTRIBUTE_CHARS} chars were "
            f"truncated and end with {TRUNCATION_MARKER}"
        )

    negative = [span for span in trace.spans if span.self_time_ms < 0]
    if negative:
        notes.append(
            f"{len(negative)} span(s) have negative self-time: a child outlived its parent, "
            "meaning the caller timed out and walked away — this is a signal, not a bug"
        )

    if orphaned:
        notes.append(
            f"{orphaned} span(s) reference a parent missing from the trace "
            "(partial trace or a dropped span); they are shown at depth 0"
        )

    return tuple(notes)
