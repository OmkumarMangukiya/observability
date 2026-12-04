"""``check_up`` — names dead scrape targets before any ratio (M5.2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, prometheus_client
from agent.tools.prometheus_api import ensure_success, labels_of, parse_value, result_rows
from agent.tools.tool_logging import logged_tool


@dataclass(frozen=True)
class TargetState:
    """One scrape target's availability."""

    job: str
    instance: str
    up: bool

    @property
    def is_down(self) -> bool:
        """True when Prometheus cannot scrape the target (``up == 0``)."""
        return not self.up


@dataclass(frozen=True)
class AvailabilityReport:
    """Every scrape target, ranked with the dead ones first."""

    down: tuple[TargetState, ...]
    targets: tuple[TargetState, ...]


@logged_tool("check_up")
def check_up(*, client: JsonApiClient | None = None) -> ToolResult[AvailabilityReport]:
    """Return per-target availability from Prometheus's ``up`` metric.

    This runs before any ratio: a dead service vanishes from its own 5xx
    ratio, while its relays look worst. ``up`` is the one series that still
    names the dead target.

    Args:
        client: Prometheus client; defaults to PROMETHEUS_URL.

    Returns:
        A ``ToolResult`` whose ``data`` lists every target with down ones
        first, plus the explicit ``down`` subset.

    Raises:
        ToolError: Prometheus was unreachable or returned an unexpected shape.
    """
    client = client or prometheus_client()
    endpoint = "query=up"
    payload = client.get_json("/api/v1/query", params={"query": "up"})
    data = ensure_success(payload, endpoint)
    rows = result_rows(data, result_type="vector", endpoint=endpoint)

    targets = tuple(_parse_target(row, endpoint) for row in rows)
    ranked = tuple(sorted(targets, key=lambda target: (target.up, target.job, target.instance)))
    down = tuple(target for target in ranked if target.is_down)

    notes: list[str] = []
    if not ranked:
        notes.append("Prometheus returned no 'up' series; availability is unknown, not healthy")
    elif down:
        notes.extend(f"down: {target.job} ({target.instance})" for target in down)
    else:
        notes.append(f"all {len(ranked)} scrape targets are up")

    return ToolResult(
        data=AvailabilityReport(down=down, targets=ranked),
        total=len(ranked),
        notes=tuple(notes),
    )


def _parse_target(row: dict[str, Any], endpoint: str) -> TargetState:
    """Parse one vector row into a target, rejecting anything ambiguous."""
    labels = labels_of(row, endpoint=endpoint)
    job = labels.get("job")
    instance = labels.get("instance")
    if not job or not instance:
        raise ToolError(f"Prometheus {endpoint} row is missing job/instance labels")

    value = row.get("value")
    if not isinstance(value, list) or len(value) != 2:
        raise ToolError(f"Prometheus {endpoint} row has no [timestamp, value] pair")

    up = parse_value(value[1], endpoint=endpoint)
    if up not in (0.0, 1.0):
        raise ToolError(f"Prometheus {endpoint} value for {job} is not 0 or 1: {value[1]}")
    return TargetState(job=job, instance=instance, up=bool(up))
