"""``get_faults`` — list a service's active fault-framework switches (M5.7).

In a real incident an active switch is a config or test leak, which is itself
a finding. ``/faults`` is exempt from the fault middleware, so it answers even
while every application route is broken.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient
from agent.tools.services import endpoint_for
from agent.tools.tool_logging import logged_tool


@dataclass(frozen=True)
class FaultState:
    """One switch returned by ``GET /faults``."""

    fault: str
    enabled: bool
    params: dict[str, Any]


@dataclass(frozen=True)
class FaultReport:
    """Every active switch on one service."""

    service: str
    url: str
    faults: tuple[FaultState, ...]


@logged_tool("get_faults")
def get_faults(
    service: str,
    *,
    client: JsonApiClient | None = None,
) -> ToolResult[FaultReport]:
    """Return the fault switches currently active on a service.

    Args:
        service: A service in ``SERVICE_ENDPOINTS`` (gateway, orders, payments).
        client: HTTP client; defaults to the service's host base URL.

    Returns:
        A ``ToolResult`` whose ``data`` lists the active switches. An empty
        list carries a note saying no switches are active.

    Raises:
        ToolError: The service is unknown, the service could not be reached,
            or the response is not the expected list of switch objects.
    """
    endpoint = endpoint_for(service)
    client = client or JsonApiClient(endpoint.base_url)
    url = f"{client.base_url}/faults"

    payload = client.get_json_value("/faults")
    if not isinstance(payload, list):
        raise ToolError(f"GET {url} returned a JSON {type(payload).__name__}, expected list")

    faults = tuple(_parse_fault(row) for row in payload)
    if faults:
        names = ", ".join(fault.fault for fault in faults)
        notes = (f"{len(faults)} active fault switch(es): {names}",)
    else:
        notes = ("no fault-framework switches are active on this service",)

    return ToolResult(
        data=FaultReport(service=service, url=url, faults=faults),
        total=len(faults),
        notes=notes,
    )


def _parse_fault(raw: Any) -> FaultState:
    """Parse one switch row, rejecting anything ambiguous.

    Raises:
        ToolError: The row is not an object with a name, a boolean flag, and
            an object of params.
    """
    if not isinstance(raw, dict):
        raise ToolError("/faults row is not an object")

    name = raw.get("fault")
    if not isinstance(name, str) or not name:
        raise ToolError("/faults row has no fault name")

    enabled = raw.get("enabled")
    if not isinstance(enabled, bool):
        raise ToolError(f"fault {name} has no boolean enabled flag")

    params = raw.get("params", {})
    if not isinstance(params, dict):
        raise ToolError(f"fault {name} params are not an object")

    return FaultState(
        fault=name,
        enabled=enabled,
        params={str(key): value for key, value in params.items()},
    )
