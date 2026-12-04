"""Shared Prometheus response parsing for the agent's tools (M5.2)."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

from agent.tools.base import ToolError


def ensure_success(payload: dict[str, Any], endpoint: str) -> dict[str, Any]:
    """Return the ``data`` object from a success envelope.

    Args:
        payload: Decoded Prometheus JSON response.
        endpoint: Query description used in error messages.

    Returns:
        The response's ``data`` object.

    Raises:
        ToolError: The response is an error envelope or has no data object.
    """
    if payload.get("status") != "success":
        error = payload.get("error", "unknown error")
        raise ToolError(f"Prometheus rejected {endpoint}: {error}")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ToolError(f"Prometheus {endpoint} response has no 'data' object")
    return data


def result_rows(data: dict[str, Any], *, result_type: str, endpoint: str) -> list[dict[str, Any]]:
    """Return the typed result rows, rejecting an unexpected result type.

    Args:
        data: Prometheus response ``data`` object.
        result_type: Expected ``resultType`` (``vector`` or ``matrix``).
        endpoint: Query description used in error messages.

    Returns:
        The response's result rows as objects.

    Raises:
        ToolError: The result type or row shape is unexpected.
    """
    actual = data.get("resultType")
    if actual != result_type:
        raise ToolError(
            f"Prometheus {endpoint} returned resultType {actual!r}, expected {result_type!r}"
        )

    rows = data.get("result")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ToolError(f"Prometheus {endpoint} response has no 'result' list of objects")
    return rows


def labels_of(row: dict[str, Any], *, endpoint: str) -> dict[str, str]:
    """Return one row's metric labels as strings.

    Raises:
        ToolError: The row has no metric labels object.
    """
    metric = row.get("metric")
    if not isinstance(metric, dict):
        raise ToolError(f"Prometheus {endpoint} row has no 'metric' object")
    return {str(key): str(value) for key, value in metric.items()}


def parse_value(raw: Any, *, endpoint: str) -> float | None:
    """Parse a sample string, mapping ``NaN`` to ``None`` ("no sample").

    ``None`` is deliberately not zero: a gap in a series must never read as
    a real measurement.

    Raises:
        ToolError: The value is not a finite number.
    """
    if not isinstance(raw, str):
        raise ToolError(f"Prometheus {endpoint} sample value is not a string")
    if raw == "NaN":
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ToolError(f"Prometheus {endpoint} sample is not a number: {raw}") from exc
    if not math.isfinite(value):
        raise ToolError(f"Prometheus {endpoint} sample is not finite: {raw}")
    return value


def parse_timestamp(raw: Any, *, endpoint: str) -> datetime:
    """Parse Prometheus's seconds-since-epoch timestamp into UTC.

    Raises:
        ToolError: The timestamp is missing or not a finite number.
    """
    try:
        seconds = float(raw)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"Prometheus {endpoint} sample timestamp is not a number: {raw!r}") from exc
    if not math.isfinite(seconds):
        raise ToolError(f"Prometheus {endpoint} sample timestamp is not finite: {raw!r}")
    return datetime.fromtimestamp(seconds, UTC)
