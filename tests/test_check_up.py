"""Tests for check_up against captured Prometheus JSON (M5.2)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.availability import check_up
from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient

FIXTURE = Path(__file__).parent / "fixtures" / "prometheus_up.json"


def _payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _client(payload: dict[str, Any]) -> JsonApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/query"
        assert request.url.params["query"] == "up"
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))


def test_up_zero_names_the_dead_target() -> None:
    """up == 0 is the only query that names a dead service."""
    result = check_up(client=_client(_payload()))

    assert result.total == 3
    assert [(target.job, target.instance) for target in result.data.down] == [
        ("payments", "payments:8002")
    ]
    assert all(target.is_down for target in result.data.down)


def test_down_targets_rank_first() -> None:
    """Down targets lead the ranking, then the healthy targets by job."""
    result = check_up(client=_client(_payload()))

    assert [target.job for target in result.data.targets] == ["payments", "gateway", "orders"]
    assert [target.up for target in result.data.targets] == [False, True, True]


def test_all_up_has_no_down_and_says_so() -> None:
    """A fully healthy scrape has no down targets and an explicit note."""
    payload = _payload()
    for row in payload["data"]["result"]:
        row["value"][1] = "1"

    result = check_up(client=_client(payload))

    assert result.data.down == ()
    assert result.notes == ("all 3 scrape targets are up",)


def test_empty_result_is_unknown_not_healthy() -> None:
    """No up series means availability is unknown, never implicitly healthy."""
    payload = {"status": "success", "data": {"resultType": "vector", "result": []}}

    result = check_up(client=_client(payload))

    assert result.total == 0
    assert result.data.down == ()
    assert result.notes == (
        "Prometheus returned no 'up' series; availability is unknown, not healthy",
    )


def test_non_binary_up_value_raises() -> None:
    """A value that is not 0 or 1 is rejected instead of guessed."""
    payload = _payload()
    payload["data"]["result"][2]["value"][1] = "2"

    with pytest.raises(ToolError, match="not 0 or 1"):
        check_up(client=_client(payload))


def test_error_envelope_raises_tool_error() -> None:
    """A Prometheus error envelope is surfaced honestly."""
    payload = {"status": "error", "error": "bad_data"}

    with pytest.raises(ToolError, match="bad_data"):
        check_up(client=_client(payload))


def test_one_log_line_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        check_up(client=_client(_payload()))

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "check_up"
    assert call["result_size"] == 3
    assert call["truncated"] is False
    assert "client" not in call["args"]
