"""``query_metrics`` — instant and range PromQL as an honest table (M5.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, prometheus_client
from agent.tools.prometheus_api import (
    ensure_success,
    labels_of,
    parse_timestamp,
    parse_value,
    result_rows,
)
from agent.tools.tool_logging import logged_tool

MAX_SERIES = 50
"""Cap on series in one table: ~50 series x 40 samples is the context budget."""

MAX_SAMPLES_PER_SERIES = 40
"""Cap on samples in one series: a 10-minute window at the default 15s step."""


@dataclass(frozen=True)
class MetricSample:
    """One point in a metric series."""

    timestamp: datetime
    value: float | None

    @property
    def is_missing(self) -> bool:
        """True when Prometheus had no sample (``NaN``), never zero."""
        return self.value is None


@dataclass(frozen=True)
class MetricSeries:
    """One labelled PromQL result series."""

    labels: dict[str, str]
    samples: tuple[MetricSample, ...]


@dataclass(frozen=True)
class MetricTable:
    """A query's series plus the window they cover."""

    query: str
    mode: Literal["instant", "range"]
    series: tuple[MetricSeries, ...]
    step: str | None = None
    start: datetime | None = None
    end: datetime | None = None


@logged_tool("query_metrics")
def query_metrics(
    promql: str,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    step: str = "15s",
    client: JsonApiClient | None = None,
) -> ToolResult[MetricTable]:
    """Run one PromQL expression as an instant or range query.

    NaN samples become ``None`` ("no sample"), never zero or "fast". An
    empty result is stated as a missing series, never as zero. Over the
    size cap the call errors with narrowing advice instead of trimming,
    so ``truncated`` is always False.

    Args:
        promql: The PromQL expression to evaluate.
        start: Range window start; omit together with ``end`` for instant.
        end: Range window end; omit together with ``start`` for instant.
        step: Prometheus range step (for example ``"15s"``).
        client: Prometheus client; defaults to PROMETHEUS_URL.

    Returns:
        A ``ToolResult`` whose ``data`` is the metric table.

    Raises:
        ToolError: The request is invalid, over the cap, or Prometheus
            returned an unexpected shape.
    """
    if not promql.strip():
        raise ToolError("promql must be a non-empty expression")

    window = _window(start, end)
    client = client or prometheus_client()

    if window is None:
        endpoint = "query"
        payload = client.get_json("/api/v1/query", params={"query": promql})
        data = ensure_success(payload, endpoint)
        rows = result_rows(data, result_type="vector", endpoint=endpoint)
        series = tuple(_parse_vector_row(row, endpoint) for row in rows)
        table = MetricTable(query=promql, mode="instant", series=series)
    else:
        if not step:
            raise ToolError("step must be a non-empty Prometheus duration")
        window_start, window_end = window
        endpoint = "query_range"
        payload = client.get_json(
            "/api/v1/query_range",
            params={
                "query": promql,
                "start": window_start.isoformat(),
                "end": window_end.isoformat(),
                "step": step,
            },
        )
        data = ensure_success(payload, endpoint)
        rows = result_rows(data, result_type="matrix", endpoint=endpoint)
        series = tuple(_parse_matrix_row(row, endpoint) for row in rows)
        table = MetricTable(
            query=promql,
            mode="range",
            series=series,
            step=step,
            start=window_start,
            end=window_end,
        )

    _enforce_cap(series)

    return ToolResult(
        data=table,
        total=len(series),
        notes=_notes(series),
    )


def _window(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime] | None:
    """Return the range window, or ``None`` for an instant query.

    Raises:
        ToolError: Only one bound was given, or the window is inverted.
    """
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise ToolError("start and end must be given together (range) or both omitted (instant)")
    if start >= end:
        raise ToolError("start must be before end")
    return start, end


def _parse_vector_row(row: dict[str, Any], endpoint: str) -> MetricSeries:
    """Parse one instant vector row into a one-sample series."""
    labels = labels_of(row, endpoint=endpoint)
    value = row.get("value")
    if not isinstance(value, list) or len(value) != 2:
        raise ToolError(f"Prometheus {endpoint} row has no [timestamp, value] pair")

    sample = MetricSample(
        timestamp=parse_timestamp(value[0], endpoint=endpoint),
        value=parse_value(value[1], endpoint=endpoint),
    )
    return MetricSeries(labels=labels, samples=(sample,))


def _parse_matrix_row(row: dict[str, Any], endpoint: str) -> MetricSeries:
    """Parse one range matrix row into a time-ordered series."""
    labels = labels_of(row, endpoint=endpoint)
    values = row.get("values")
    if not isinstance(values, list):
        raise ToolError(f"Prometheus {endpoint} row has no 'values' list")

    samples = tuple(
        sorted(
            (_parse_sample(raw, endpoint) for raw in values),
            key=lambda sample: sample.timestamp,
        )
    )
    return MetricSeries(labels=labels, samples=samples)


def _parse_sample(raw: Any, endpoint: str) -> MetricSample:
    """Parse one ``[timestamp, value]`` pair."""
    if not isinstance(raw, list) or len(raw) != 2:
        raise ToolError(f"Prometheus {endpoint} row has a malformed sample")

    return MetricSample(
        timestamp=parse_timestamp(raw[0], endpoint=endpoint),
        value=parse_value(raw[1], endpoint=endpoint),
    )


def _enforce_cap(series: tuple[MetricSeries, ...]) -> None:
    """Reject an oversized table with narrowing advice instead of trimming it.

    Raises:
        ToolError: The table exceeds the series or per-series sample cap.
    """
    if len(series) > MAX_SERIES:
        raise ToolError(
            f"query returned {len(series)} series (cap {MAX_SERIES}); narrow the query: "
            "fewer label splits, a bigger step, or a shorter window"
        )
    for item in series:
        if len(item.samples) > MAX_SAMPLES_PER_SERIES:
            raise ToolError(
                f"query returned {len(item.samples)} samples for one series "
                f"(cap {MAX_SAMPLES_PER_SERIES}); narrow the query: a bigger step "
                "or a shorter window"
            )


def _notes(series: tuple[MetricSeries, ...]) -> tuple[str, ...]:
    """Explain what the table cannot say, especially gaps and absence."""
    if not series:
        return (
            "no series matched; a missing series means it never existed since process "
            "start, not zero (disambiguate with check_up: up==0 = dead, up==1 = no errors)",
        )

    missing = sum(1 for item in series for sample in item.samples if sample.is_missing)
    if missing:
        return (f"{missing} sample(s) had no value (NaN); shown as null, not zero",)
    return ()
