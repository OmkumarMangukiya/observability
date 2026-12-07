"""Tests for probe_service against mocked HTTP responses (M5.7)."""

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.probes import probe_service


def _transport(status: int) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    return httpx.MockTransport(handler)


def _failing_transport(exc: Exception) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return httpx.MockTransport(handler)


def test_404_means_the_app_logic_is_alive() -> None:
    """A not-found answer proves the process and routing still work."""
    result = probe_service("payments", transport=_transport(404))

    assert result.data.status_code == 404
    assert result.data.category == "app_alive"
    assert result.data.url == "http://localhost:8002/payments/payment-999"
    assert result.data.elapsed_ms >= 0


def test_500_means_the_process_is_broken() -> None:
    """A 500 on an application route is the bad-deploy signal."""
    result = probe_service("payments", transport=_transport(500))

    assert result.data.status_code == 500
    assert result.data.category == "process_broken"


@pytest.mark.parametrize(
    ("status", "category"),
    [(200, "healthy"), (400, "client_error"), (502, "server_error")],
)
def test_every_status_maps_to_a_category(status: int, category: str) -> None:
    """Non-probe statuses still get an honest coarse category."""
    result = probe_service("payments", transport=_transport(status))

    assert result.data.status_code == status
    assert result.data.category == category


def test_connection_failure_reports_000_without_raising() -> None:
    """An unreachable service is data, not a tool failure."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = probe_service("payments", transport=httpx.MockTransport(handler))

    assert result.data.status_code == 0
    assert result.data.category == "unreachable"
    assert result.data.error is not None
    assert "ConnectError" in result.data.error
    assert result.total == 1


@pytest.mark.parametrize("exc_type", [httpx.ReadTimeout, httpx.ConnectTimeout])
def test_timeout_is_distinct_from_connection_failure(
    exc_type: type[httpx.TimeoutException],
) -> None:
    """A hung service answered nothing in time, but it is not necessarily down."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type("timed out", request=request)

    result = probe_service("payments", timeout=2.5, transport=httpx.MockTransport(handler))

    assert result.data.status_code == 0
    assert result.data.category == "timeout"
    assert "2.5" in result.notes[0]
    assert result.data.error is not None


@pytest.mark.parametrize(
    ("service", "path", "port"),
    [
        ("gateway", "/orders/order-999", 8000),
        ("orders", "/orders/order-999", 8001),
        ("payments", "/payments/payment-999", 8002),
    ],
)
def test_probe_uses_a_real_application_route(service: str, path: str, port: int) -> None:
    """Never /healthz or /metrics: both are exempt from faults and prove nothing."""
    seen: dict[str, str | int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["port"] = request.url.port
        return httpx.Response(404)

    probe_service(service, transport=httpx.MockTransport(handler))

    assert seen["path"] == path
    assert seen["path"] not in {"/healthz", "/metrics"}
    assert seen["port"] == port


def test_unknown_service_is_rejected_before_any_request() -> None:
    """Only the services in the registry can be probed."""
    with pytest.raises(ToolError, match="unknown service"):
        probe_service("database")


def test_non_positive_timeout_is_rejected() -> None:
    """A zero timeout would fail every probe for the wrong reason."""
    with pytest.raises(ToolError, match="timeout"):
        probe_service("payments", timeout=0)


def test_one_tool_call_log_per_call_skips_plumbing() -> None:
    """One call logs once, without the test transport in the arguments."""
    with structlog.testing.capture_logs() as logs:
        probe_service("payments", transport=_transport(404))

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["tool"] == "probe_service"
    assert calls[0]["args"] == {"service": "payments"}
