"""Tests for the shared agent tool foundation (M5.1)."""

from dataclasses import dataclass

import httpx
import pytest
import structlog

from agent.tools.base import ToolError, ToolResult, to_jsonable
from agent.tools.http import JsonApiClient
from agent.tools.redaction import REDACTED, redact
from agent.tools.tool_logging import logged_tool


def test_to_jsonable_renders_datetimes_and_tuples() -> None:
    """The envelope converts to plain JSON types without losing values."""
    result = ToolResult(data=("a", "b"), total=2)

    assert to_jsonable(result) == {"data": ["a", "b"], "total": 2, "truncated": False, "notes": []}
    assert result.to_dict() == to_jsonable(result)


def test_redact_masks_secret_keys_recursively() -> None:
    """Secret-looking keys become [REDACTED] at any depth; other values survive."""
    value = {
        "api_key": "sk-live-123",
        "nested": {"db_password": "hunter2", "host": "db"},
        "items": [{"auth_token": "abc"}, {"name": "ok"}],
        "service": "payments",
    }

    assert redact(value) == {
        "api_key": REDACTED,
        "nested": {"db_password": REDACTED, "host": "db"},
        "items": [{"auth_token": REDACTED}, {"name": "ok"}],
        "service": "payments",
    }


def test_redact_preserves_dataclass_type() -> None:
    """Redacting a frozen dataclass returns the same type, not a dict."""

    @dataclass(frozen=True)
    class Payload:
        labels: dict[str, str]
        count: int

    redacted = redact(Payload(labels={"api_key": "secret", "service": "orders"}, count=1))

    assert isinstance(redacted, Payload)
    assert redacted.labels == {"api_key": REDACTED, "service": "orders"}
    assert redacted.count == 1


def _client(handler: httpx.MockTransport) -> JsonApiClient:
    return JsonApiClient("http://prometheus:9090", transport=handler)


def test_json_client_returns_object_payload() -> None:
    """A successful GET returns the decoded JSON object."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/alerts"
        return httpx.Response(200, json={"status": "success", "data": {}})

    assert _client(httpx.MockTransport(handler)).get_json("/api/v1/alerts") == {
        "status": "success",
        "data": {},
    }


def test_json_client_wraps_network_error_in_tool_error() -> None:
    """Connection failures become ToolError so the model gets a clean message."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(ToolError, match="failed"):
        _client(httpx.MockTransport(handler)).get_json("/api/v1/alerts")


def test_json_client_wraps_http_status_error_in_tool_error() -> None:
    """Non-2xx responses become ToolError, not a raw httpx exception."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    with pytest.raises(ToolError, match="failed"):
        _client(httpx.MockTransport(handler)).get_json("/api/v1/alerts")


def test_json_client_rejects_non_object_json() -> None:
    """A JSON array is not accepted where an object is promised."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    with pytest.raises(ToolError, match="expected object"):
        _client(httpx.MockTransport(handler)).get_json("/api/v1/alerts")


def test_logged_tool_emits_one_line_per_call() -> None:
    """A decorated tool logs exactly once, with its args, timing, and size."""

    @logged_tool("demo")
    def demo(value: int, *, hidden: str = "x") -> ToolResult[int]:
        return ToolResult(data=value, total=1)

    with structlog.testing.capture_logs() as logs:
        assert demo(7, hidden="y") == ToolResult(data=7, total=1)

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["tool"] == "demo"
    assert calls[0]["args"] == {"value": 7, "hidden": "y"}
    assert calls[0]["duration_ms"] >= 0
    assert calls[0]["result_size"] == 1
    assert calls[0]["truncated"] is False


def test_logged_tool_logs_once_then_reraises() -> None:
    """A failing tool still writes one log line, including the error."""

    @logged_tool("demo")
    def demo() -> ToolResult[int]:
        raise ToolError("prometheus is unreachable")

    with structlog.testing.capture_logs() as logs, pytest.raises(ToolError):
        demo()

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["error"] == "prometheus is unreachable"
    assert calls[0]["result_size"] == 0
