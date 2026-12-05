"""Tests for get_faults against the fault framework's /faults response (M5.7)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.fault_switches import get_faults
from agent.tools.http import JsonApiClient
from agent.tools.redaction import REDACTED

FIXTURE = Path(__file__).parent / "fixtures" / "service_faults.json"


def _payload() -> Any:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _client(payload: Any) -> JsonApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/faults"
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://payments:8002", transport=httpx.MockTransport(handler))


def _error_client(status: int) -> JsonApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="unavailable")

    return JsonApiClient("http://payments:8002", transport=httpx.MockTransport(handler))


def test_active_switch_is_parsed() -> None:
    """An active fault row becomes a typed switch on the right service."""
    result = get_faults("payments", client=_client(_payload()))

    assert result.total == 1
    assert result.data.service == "payments"
    assert result.data.url == "http://payments:8002/faults"
    assert result.data.faults[0].fault == "bad_deploy"
    assert result.data.faults[0].enabled is True
    assert result.data.faults[0].params == {}


def test_no_active_switches_is_stated_explicitly() -> None:
    """An empty list is a clean bill of health, not missing evidence."""
    result = get_faults("payments", client=_client([]))

    assert result.data.faults == ()
    assert result.notes == ("no fault-framework switches are active on this service",)


@pytest.mark.parametrize(
    "payload",
    [
        {"fault": "bad_deploy"},
        [{"fault": "bad_deploy"}],
        [{"enabled": True}],
        [{"fault": "bad_deploy", "enabled": "yes"}],
        [{"fault": "bad_deploy", "enabled": True, "params": []}],
    ],
)
def test_unexpected_shape_raises_instead_of_guessing(payload: Any) -> None:
    """Malformed switch rows are errors, never silently skipped."""
    with pytest.raises(ToolError):
        get_faults("payments", client=_client(payload))


def test_http_failure_becomes_a_tool_error() -> None:
    """A non-2xx /faults response is a clean ToolError."""
    with pytest.raises(ToolError, match="failed"):
        get_faults("payments", client=_error_client(500))


def test_secret_params_are_redacted_in_the_serialized_result() -> None:
    """Switch params reach the model through the redaction envelope."""
    payload = [{"fault": "leaky", "enabled": True, "params": {"api_key": "sk-live", "rate": 0.3}}]

    serialized = get_faults("payments", client=_client(payload)).to_dict()

    assert serialized["data"]["faults"][0]["params"]["api_key"] == REDACTED
    assert serialized["data"]["faults"][0]["params"]["rate"] == 0.3


def test_unknown_service_is_rejected_before_any_request() -> None:
    """Only services in the registry have a /faults endpoint we know."""
    with pytest.raises(ToolError, match="unknown service"):
        get_faults("database")


def test_one_tool_call_log_per_call() -> None:
    """One call emits exactly one tool_call line."""
    with structlog.testing.capture_logs() as logs:
        get_faults("payments", client=_client(_payload()))

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["tool"] == "get_faults"
