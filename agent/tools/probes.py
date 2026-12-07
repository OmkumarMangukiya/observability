"""``probe_service`` — is the application itself answering? (M5.7).

The probe deliberately hits a real application route, never ``/healthz`` or
``/metrics``: both are exempt from the fault framework, so they prove the
container is up but say nothing about whether the app works.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from agent.tools.base import ToolError, ToolResult
from agent.tools.services import endpoint_for
from agent.tools.tool_logging import logged_tool

DEFAULT_TIMEOUT_SECONDS = 5.0
"""A probe must answer quickly; a hung dependency is not a healthy service."""


@dataclass(frozen=True)
class ProbeResult:
    """One direct request's outcome.

    Attributes:
        service: The probed service name.
        url: The exact URL that was requested.
        status_code: The HTTP status, or 0 when no response existed (curl's
            ``000``).
        category: Coarse meaning of the status: ``healthy``, ``app_alive``,
            ``process_broken``, ``server_error``, ``client_error``,
            ``timeout``, or ``unreachable``.
        elapsed_ms: Wall-clock time for the request attempt, in milliseconds.
        error: The transport error when the request could not complete.
    """

    service: str
    url: str
    status_code: int
    category: str
    elapsed_ms: float
    error: str | None = None


@logged_tool("probe_service")
def probe_service(
    service: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> ToolResult[ProbeResult]:
    """Send one GET to a real application route and report what came back.

    A transport failure is data, not an exception: the probe exists to report
    a dead service, so it returns status ``0`` (``000``) plus a category.

    Args:
        service: A service in ``SERVICE_ENDPOINTS`` (gateway, orders, payments).
        timeout: Request timeout in seconds; must be positive.
        transport: Optional httpx transport for tests.

    Returns:
        A ``ToolResult`` whose ``data`` holds the status, category, and elapsed
        time, with a note explaining what the status category means.

    Raises:
        ToolError: The service is unknown or the timeout is not positive.
    """
    if timeout <= 0:
        raise ToolError("timeout must be positive")

    endpoint = endpoint_for(service)
    url = f"{endpoint.base_url}{endpoint.probe_path}"
    started = time.perf_counter()

    try:
        with httpx.Client(
            base_url=endpoint.base_url,
            timeout=timeout,
            transport=transport,
        ) as client:
            response = client.get(endpoint.probe_path)
    except httpx.TimeoutException as exc:
        return ToolResult(
            data=ProbeResult(
                service=service,
                url=url,
                status_code=0,
                category="timeout",
                elapsed_ms=_elapsed_ms(started),
                error=f"{type(exc).__name__}: {exc}",
            ),
            total=1,
            notes=(
                f"no response within {timeout:g}s: the service may be hung or "
                "slow, not necessarily down",
            ),
        )
    except httpx.HTTPError as exc:
        return ToolResult(
            data=ProbeResult(
                service=service,
                url=url,
                status_code=0,
                category="unreachable",
                elapsed_ms=_elapsed_ms(started),
                error=f"{type(exc).__name__}: {exc}",
            ),
            total=1,
            notes=("no HTTP response (curl's 000): the container may be down or the port wrong",),
        )

    status = response.status_code
    elapsed_ms = _elapsed_ms(started)
    category = _category(status)
    note = _note(status, category)

    return ToolResult(
        data=ProbeResult(
            service=service,
            url=url,
            status_code=status,
            category=category,
            elapsed_ms=elapsed_ms,
        ),
        total=1,
        notes=(note,) if note else (),
    )


def _category(status: int) -> str:
    """Map a status code to its coarse meaning."""
    if 200 <= status < 300:
        return "healthy"
    if status == 404:
        return "app_alive"
    if status == 500:
        return "process_broken"
    if 500 <= status < 600:
        return "server_error"
    if 400 <= status < 500:
        return "client_error"
    return "other"


def _note(status: int, category: str) -> str | None:
    """Explain the decisive categories; leave ordinary codes alone."""
    if category == "app_alive":
        return "404 on an application route: the app logic answered, so the container is up"
    if category == "process_broken":
        return "500 on an application route: the process answered but is broken (bad-deploy signal)"
    if category == "server_error":
        return f"{status} on an application route: a server-side failure (proxy or dependency)"
    return None


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
