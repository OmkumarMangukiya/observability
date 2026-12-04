"""``list_alerts`` — the agent's entry point into Prometheus alerts (M5.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, prometheus_client
from agent.tools.tool_logging import logged_tool

INVESTIGATION_LEAD = timedelta(minutes=10)
"""Trouble starts before the 5-minute rate window can report it."""


@dataclass(frozen=True)
class Alert:
    """One active alert, with its labels preserved verbatim."""

    alertname: str
    labels: dict[str, str]
    annotations: dict[str, str]
    state: str
    active_at: datetime
    value: str
    services: tuple[str, ...]

    @property
    def is_firing(self) -> bool:
        """True only for ``state == "firing"``; pending is not firing."""
        return self.state == "firing"


@dataclass(frozen=True)
class AlertBoard:
    """Every active alert plus the investigation window derived from it."""

    alerts: tuple[Alert, ...]
    window_start: datetime | None
    window_end: datetime


@logged_tool("list_alerts")
def list_alerts(
    *,
    client: JsonApiClient | None = None,
    now: datetime | None = None,
) -> ToolResult[AlertBoard]:
    """Return every active alert (firing and pending) from Prometheus.

    Args:
        client: Prometheus client; defaults to PROMETHEUS_URL.
        now: Window end; defaults to the current UTC time.

    Returns:
        A ``ToolResult`` whose ``data`` holds all alerts and the window
        ``earliest activeAt - 10 minutes -> now``.

    Raises:
        ToolError: Prometheus was unreachable or returned an unexpected shape.
    """
    client = client or prometheus_client()
    window_end = now or datetime.now(UTC)

    payload = client.get_json("/api/v1/alerts")
    if payload.get("status") != "success":
        error = payload.get("error", "unknown error")
        raise ToolError(f"Prometheus rejected the alert query: {error}")

    data = payload.get("data")
    raw_alerts = data.get("alerts") if isinstance(data, dict) else None
    if not isinstance(raw_alerts, list):
        raise ToolError("Prometheus alert response has no 'data.alerts' list")

    alerts = tuple(_parse_alert(raw) for raw in raw_alerts)
    notes: list[str] = []
    window_start = _window_start(alerts)

    pending = sum(1 for alert in alerts if alert.state == "pending")
    if pending:
        notes.append(f"{pending} alert(s) are pending, not firing")
    if window_start is None:
        notes.append("no active alerts, so no investigation window could be derived")

    unmapped = [alert.alertname for alert in alerts if not alert.services]
    if unmapped:
        notes.append(f"could not map job/instance to a service for: {', '.join(unmapped)}")

    return ToolResult(
        data=AlertBoard(alerts=alerts, window_start=window_start, window_end=window_end),
        total=len(alerts),
        notes=tuple(notes),
    )


def _parse_alert(raw: Any) -> Alert:
    """Parse one Prometheus alert row, rejecting anything that would guess."""
    if not isinstance(raw, dict):
        raise ToolError("Prometheus alert row is not an object")

    labels = _string_map(raw.get("labels"))
    alertname = labels.get("alertname")
    if not alertname:
        raise ToolError("Prometheus alert row has no alertname label")

    state = raw.get("state")
    if not isinstance(state, str) or not state:
        raise ToolError(f"alert {alertname} has no state")

    return Alert(
        alertname=alertname,
        labels=labels,
        annotations=_string_map(raw.get("annotations")),
        state=state,
        active_at=_parse_timestamp(raw.get("activeAt"), alertname),
        value=str(raw.get("value", "")),
        services=_service_names(labels),
    )


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _parse_timestamp(value: Any, alertname: str) -> datetime:
    """Parse Prometheus's ISO timestamp; nanosecond digits are truncated safely."""
    if not isinstance(value, str):
        raise ToolError(f"alert {alertname} has no activeAt timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(f"alert {alertname} has an invalid activeAt: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _service_names(labels: dict[str, str]) -> tuple[str, ...]:
    """Map scrape labels to a service: service_name, then job, then instance host."""
    named = labels.get("service_name")
    if named:
        return (named,)
    job = labels.get("job")
    if job:
        return (job,)
    instance = labels.get("instance")
    if instance:
        return (instance.split(":", 1)[0],)
    return ()


def _window_start(alerts: tuple[Alert, ...]) -> datetime | None:
    if not alerts:
        return None
    return min(alert.active_at for alert in alerts) - INVESTIGATION_LEAD
