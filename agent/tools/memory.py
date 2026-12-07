"""``get_memory`` — resident memory shape, subject vs relays (M5.2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, prometheus_client
from agent.tools.metrics import MAX_SAMPLES_PER_SERIES, MAX_SERIES
from agent.tools.prometheus_api import (
    ensure_success,
    labels_of,
    parse_timestamp,
    parse_value,
    result_rows,
)
from agent.tools.tool_logging import logged_tool

MEMORY_SELECTOR = 'process_resident_memory_bytes{job=~".+"}'
"""Select by ``job``: ``process_*`` metrics never carry ``service_name``.

The broad job match keeps every scrape target in the same range query, so
the subject and its relays are compared in one localizable picture. No
service names are hard-coded here.
"""


@dataclass(frozen=True)
class MemorySample:
    """One point in a resident-memory series."""

    timestamp: datetime
    rss_bytes: float | None

    @property
    def is_missing(self) -> bool:
        """True when Prometheus had no sample (``NaN``), never zero."""
        return self.rss_bytes is None


@dataclass(frozen=True)
class MemorySeries:
    """One scrape target's resident-memory range."""

    job: str
    instance: str
    samples: tuple[MemorySample, ...]

    @property
    def delta_bytes(self) -> float | None:
        """Change from first to last present sample; ``None`` under two samples."""
        present = [sample.rss_bytes for sample in self.samples if sample.rss_bytes is not None]
        if len(present) < 2:
            return None
        return present[-1] - present[0]


@dataclass(frozen=True)
class MemoryReport:
    """The requested service's memory plus every other job as relay contrast."""

    subject: tuple[MemorySeries, ...]
    relays: tuple[MemorySeries, ...]
    step: str


@logged_tool("get_memory")
def get_memory(
    service: str,
    start: datetime,
    end: datetime,
    step: str = "15s",
    *,
    client: JsonApiClient | None = None,
) -> ToolResult[MemoryReport]:
    """Return a resident-memory range with the relay contrast in one query.

    A leaking service staircases up while its relays stay flat; that
    contrast is the localization. ``process_*`` metrics carry ``job`` and
    ``instance``, never ``service_name``.

    The report is capped like ``query_metrics``: at most ``MAX_SERIES``
    series and ``MAX_SAMPLES_PER_SERIES`` samples per series. Over the cap
    the call errors with narrowing advice instead of trimming, because a
    trimmed staircase would misread as a plateau; ``truncated`` is
    therefore always False.

    Args:
        service: The ``job`` label of the service under suspicion.
        start: Window start.
        end: Window end.
        step: Prometheus range step (for example ``"15s"``).
        client: Prometheus client; defaults to PROMETHEUS_URL.

    Returns:
        A ``ToolResult`` whose ``data`` splits the requested job (``subject``)
        from every other job in the window (``relays``).

    Raises:
        ToolError: The window is invalid, the result exceeds the size cap,
            or Prometheus returned an unexpected shape.
    """
    if not service:
        raise ToolError("service must be a non-empty job name")
    if start >= end:
        raise ToolError("start must be before end")
    if not step:
        raise ToolError("step must be a non-empty Prometheus duration")

    client = client or prometheus_client()
    endpoint = "query_range=process_resident_memory_bytes"
    payload = client.get_json(
        "/api/v1/query_range",
        params={
            "query": MEMORY_SELECTOR,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "step": step,
        },
    )
    data = ensure_success(payload, endpoint)
    rows = result_rows(data, result_type="matrix", endpoint=endpoint)

    series = tuple(
        sorted(
            (_parse_series(row, endpoint) for row in rows),
            key=lambda item: (item.job, item.instance),
        )
    )
    _enforce_cap(series)

    subject = tuple(item for item in series if item.job == service)
    relays = tuple(item for item in series if item.job != service)

    notes: list[str] = []
    if not series:
        notes.append(
            "Prometheus returned no process_resident_memory_bytes series; "
            "memory is not observable (not zero, not flat)"
        )
    elif not subject:
        notes.append(
            f"no process_resident_memory_bytes series for job={service}; "
            "memory is not observable for it (not zero, not flat)"
        )

    missing = sum(1 for item in series for sample in item.samples if sample.is_missing)
    if missing:
        notes.append(f"{missing} sample(s) had no value (NaN); shown as null, not zero")

    return ToolResult(
        data=MemoryReport(subject=subject, relays=relays, step=step),
        total=len(series),
        notes=tuple(notes),
    )


def _enforce_cap(series: tuple[MemorySeries, ...]) -> None:
    """Reject an oversized report with narrowing advice instead of trimming it.

    Raises:
        ToolError: The result exceeds the series or per-series sample cap.
    """
    if len(series) > MAX_SERIES:
        raise ToolError(
            f"memory query returned {len(series)} series (cap {MAX_SERIES}); "
            "narrow the window or use a bigger step"
        )
    for item in series:
        if len(item.samples) > MAX_SAMPLES_PER_SERIES:
            raise ToolError(
                f"memory query returned {len(item.samples)} samples for job={item.job} "
                f"(cap {MAX_SAMPLES_PER_SERIES}); narrow the query: a bigger step "
                "or a shorter window"
            )


def _parse_series(row: dict[str, Any], endpoint: str) -> MemorySeries:
    """Parse one matrix row into a labelled series."""
    labels = labels_of(row, endpoint=endpoint)
    job = labels.get("job")
    instance = labels.get("instance")
    if not job or not instance:
        raise ToolError(f"Prometheus {endpoint} row is missing job/instance labels")

    values = row.get("values")
    if not isinstance(values, list):
        raise ToolError(f"Prometheus {endpoint} row for {job} has no 'values' list")

    samples = tuple(
        sorted(
            (_parse_sample(raw, job=job, endpoint=endpoint) for raw in values),
            key=lambda sample: sample.timestamp,
        )
    )
    return MemorySeries(job=job, instance=instance, samples=samples)


def _parse_sample(raw: Any, *, job: str, endpoint: str) -> MemorySample:
    """Parse one ``[timestamp, value]`` pair."""
    if not isinstance(raw, list) or len(raw) != 2:
        raise ToolError(f"Prometheus {endpoint} row for {job} has a malformed sample")

    return MemorySample(
        timestamp=parse_timestamp(raw[0], endpoint=endpoint),
        rss_bytes=parse_value(raw[1], endpoint=endpoint),
    )
