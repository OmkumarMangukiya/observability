"""Shared httpx clients for Prometheus, Loki, and Tempo (M5.1)."""

from __future__ import annotations

import os
from typing import Any

import httpx

from agent.tools.base import ToolError

DEFAULT_TIMEOUT_SECONDS = 10.0


class JsonApiClient:
    """Minimal read-only JSON client around one base URL."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport)

    def get_json_value(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """GET ``path`` and return any decoded JSON value, wrapping failures in ToolError."""
        url = f"{self.base_url}{path}"
        try:
            response = self._client.get(path, params=params, headers=headers)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            raise ToolError(f"GET {url} failed: {type(exc).__name__}: {exc}") from exc
        except ValueError as exc:
            raise ToolError(f"GET {url} returned invalid JSON") from exc
        return payload

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """GET ``path`` and return its JSON object, wrapping failures in ToolError."""
        payload = self.get_json_value(path, params=params, headers=headers)
        if not isinstance(payload, dict):
            url = f"{self.base_url}{path}"
            raise ToolError(f"GET {url} returned a JSON {type(payload).__name__}, expected object")
        return payload

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()


def _client_from_env(variable: str, default: str) -> JsonApiClient:
    return JsonApiClient(os.getenv(variable, default))


def prometheus_client() -> JsonApiClient:
    """Client for Prometheus (PROMETHEUS_URL, default http://localhost:9090)."""
    return _client_from_env("PROMETHEUS_URL", "http://localhost:9090")


def loki_client() -> JsonApiClient:
    """Client for Loki (LOKI_URL, default http://localhost:3100)."""
    return _client_from_env("LOKI_URL", "http://localhost:3100")


def tempo_client() -> JsonApiClient:
    """Client for Tempo (TEMPO_URL, default http://localhost:3200)."""
    return _client_from_env("TEMPO_URL", "http://localhost:3200")
