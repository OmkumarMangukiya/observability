"""Tests for list_alerts against captured Prometheus JSON (M5.1)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.alerts import list_alerts
from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient
from agent.tools.redaction import REDACTED

FIXTURE = Path(__file__).parent / "fixtures" / "prometheus_alerts.json"
NOW = datetime(2026, 12, 2, 5, 20, tzinfo=UTC)


def _payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _client(payload: dict[str, Any]) -> JsonApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/alerts"
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))


def test_returns_every_row_with_state_and_service() -> None:
    """All rows are returned, with states verbatim and a service mapping each."""
    result = list_alerts(client=_client(_payload()), now=NOW)

    assert result.total == 3
    assert result.truncated is False
    assert [alert.alertname for alert in result.data.alerts] == [
        "HighErrorRate",
        "HighLatencyP99",
        "ServiceDown",
    ]
    assert [alert.state for alert in result.data.alerts] == ["firing", "pending", "firing"]
    assert all(alert.services for alert in result.data.alerts)


def test_service_down_maps_job_to_service() -> None:
    """A scrape alert with no service_name still names the dead service."""
    result = list_alerts(client=_client(_payload()), now=NOW)
    down = next(alert for alert in result.data.alerts if alert.alertname == "ServiceDown")

    assert "service_name" not in down.labels
    assert down.services == ("payments",)


def test_pending_is_not_firing() -> None:
    """state stays verbatim, and pending never reads as firing."""
    result = list_alerts(client=_client(_payload()), now=NOW)
    pending = next(alert for alert in result.data.alerts if alert.state == "pending")

    assert pending.is_firing is False
    assert all(alert.is_firing for alert in result.data.alerts if alert.state == "firing")


def test_window_is_earliest_active_at_minus_ten_minutes() -> None:
    """The window starts 10 minutes before the earliest alert became active."""
    board = list_alerts(client=_client(_payload()), now=NOW).data

    assert board.window_start == datetime(2026, 12, 2, 4, 59, 30, 83442, tzinfo=UTC)
    assert board.window_end == NOW


def test_secret_looking_label_is_redacted() -> None:
    """A secret key in the payload never reaches the model."""
    payload = _payload()
    payload["data"]["alerts"][0]["labels"]["api_key"] = "sk-live-should-not-leak"

    result = list_alerts(client=_client(payload), now=NOW)

    assert result.data.alerts[0].labels["api_key"] == REDACTED
    assert "sk-live-should-not-leak" not in json.dumps(result.to_dict())


def test_one_log_line_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        list_alerts(client=_client(_payload()), now=NOW)

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "list_alerts"
    assert call["result_size"] == 3
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"]["now"] == NOW.isoformat()


def test_empty_board_has_no_window_and_explains() -> None:
    """No alerts means no derived window, stated in the notes."""
    payload = {"status": "success", "data": {"alerts": []}}

    result = list_alerts(client=_client(payload), now=NOW)

    assert result.total == 0
    assert result.data.alerts == ()
    assert result.data.window_start is None
    assert result.data.window_end == NOW
    assert result.notes


def test_prometheus_error_status_raises_tool_error() -> None:
    """A Prometheus error envelope is surfaced honestly, not parsed as empty."""
    payload = {"status": "error", "error": "bad_data"}

    with pytest.raises(ToolError, match="bad_data"):
        list_alerts(client=_client(payload), now=NOW)
