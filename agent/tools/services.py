"""Service endpoints for direct probes and fault switches (M5.7)."""

from __future__ import annotations

from dataclasses import dataclass

from agent.tools.base import ToolError


@dataclass(frozen=True)
class ServiceEndpoint:
    """Where one service answers on the host.

    Attributes:
        base_url: Host-facing base URL (compose publishes these ports).
        probe_path: A real application route that returns 404 for a fake id and
            never touches ``/healthz`` or ``/metrics`` (both are fault-exempt).
    """

    base_url: str
    probe_path: str


SERVICE_ENDPOINTS: dict[str, ServiceEndpoint] = {
    "gateway": ServiceEndpoint("http://localhost:8000", "/orders/order-999"),
    "orders": ServiceEndpoint("http://localhost:8001", "/orders/order-999"),
    "payments": ServiceEndpoint("http://localhost:8002", "/payments/payment-999"),
}


def endpoint_for(service: str) -> ServiceEndpoint:
    """Return the endpoint for a known service.

    Raises:
        ToolError: The service is not in the registry.
    """
    endpoint = SERVICE_ENDPOINTS.get(service)
    if endpoint is None:
        known = ", ".join(sorted(SERVICE_ENDPOINTS))
        raise ToolError(f"unknown service {service!r}; known services: {known}")
    return endpoint
