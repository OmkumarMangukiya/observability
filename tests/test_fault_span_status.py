"""Tests for fault-injected span status (M4.6).

A fault that injects a 5xx ends on a server span with status ERROR, so
Tempo's `status = error` search can find the trace. The FastAPI
auto-instrumentation (pinned 0.66b2, old HTTP semconv) already sets this on
5xx responses — these tests pin that behavior, because a future semconv
upgrade would silently drop it. Verified live in the M4.6 re-run: the
TraceQL status search matched 13/13 drill error traces.
"""

from collections.abc import Iterator, Mapping
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.trace import StatusCode
from starlette.responses import JSONResponse, Response

from common.faults import FaultRequest, activate, clear_faults, init_faults, register_fault
from common.telemetry import init_observability

# The server span is captured while the fault handler runs, then checked after
# the request completes. asyncio.to_thread propagates the context, so the span
# seen inside the handler is the one the middleware flags.
CAPTURED: list[trace.Span] = []


@register_fault("test_capture_500")
def _capture_500(request: FaultRequest, params: Mapping[str, Any]) -> Response | None:
    """Inject a 500 and record the current span for later inspection."""
    CAPTURED.append(trace.get_current_span())
    return JSONResponse(status_code=500, content={"detail": "injected"})


@register_fault("test_capture_404")
def _capture_404(request: FaultRequest, params: Mapping[str, Any]) -> Response | None:
    """Inject a 404 and record the current span for later inspection."""
    CAPTURED.append(trace.get_current_span())
    return JSONResponse(status_code=404, content={"detail": "injected"})


@register_fault("test_capture_pass")
def _capture_pass(request: FaultRequest, params: Mapping[str, Any]) -> Response | None:
    """Let the request through and record the current span for later inspection."""
    CAPTURED.append(trace.get_current_span())
    return None


@pytest.fixture(autouse=True)
def _isolated_faults() -> Iterator[None]:
    """Start and end every test with no faults active and nothing captured."""
    clear_faults()
    CAPTURED.clear()
    yield
    clear_faults()
    CAPTURED.clear()


def _build_app() -> FastAPI:
    """Return a minimal app with faults mounted inside the tracing span."""
    application = FastAPI()
    init_faults(application)
    init_observability(application, "fault-span-status")

    @application.get("/ping")
    def ping() -> dict[str, str]:
        return {"status": "ok"}

    return application


def test_injected_500_marks_the_server_span_as_error() -> None:
    """A fault-injected 500 sets the active server span to status ERROR."""
    client = TestClient(_build_app())
    activate("test_capture_500")

    assert client.get("/ping").status_code == 500

    span = CAPTURED[0]
    assert span.get_span_context().is_valid
    assert span.status.status_code == StatusCode.ERROR


def test_injected_404_leaves_the_span_status_unset() -> None:
    """A fault-injected 4xx is not an error span; its status stays unset."""
    client = TestClient(_build_app())
    activate("test_capture_404")

    assert client.get("/ping").status_code == 404

    assert CAPTURED[0].status.status_code == StatusCode.UNSET


def test_pass_through_fault_leaves_the_span_status_unset() -> None:
    """A fault that only delays the request flags nothing on the span."""
    client = TestClient(_build_app())
    activate("test_capture_pass")

    assert client.get("/ping").status_code == 200

    assert CAPTURED[0].status.status_code == StatusCode.UNSET
