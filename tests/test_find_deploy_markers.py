"""Tests for find_deploy_markers against captured Loki JSON (M5.7)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.deploys import ABSENCE_NOTE, find_deploy_markers
from agent.tools.http import JsonApiClient

FIXTURES = Path(__file__).parent / "fixtures"
EVENTS_FIXTURE = FIXTURES / "loki_deploy_events.json"
EMPTY_FIXTURE = FIXTURES / "loki_deploy_empty.json"

SERVICE = "payments"
LOGQL = '{service_name="payments"} | json | event="deploy"'
SINCE = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 2, 6, 30, tzinfo=UTC)
MARKER_TIME = datetime(2026, 12, 2, 6, 16, 20, tzinfo=UTC)


def _payload(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _static_client(payload: dict[str, Any]) -> JsonApiClient:
    return JsonApiClient(
        "http://loki:3100",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )


def _request_client(payload: dict[str, Any], *, params: dict[str, str]) -> JsonApiClient:
    """A client that asserts the Loki request shape before answering."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/loki/api/v1/query_range"
        assert dict(request.url.params) == params
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://loki:3100", transport=httpx.MockTransport(handler))


def _forbidden_client() -> JsonApiClient:
    """A client that fails the test if Loki is reached."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Loki must not be called for an invalid request")

    return JsonApiClient("http://loki:3100", transport=httpx.MockTransport(handler))


def test_request_is_bounded_and_filters_the_deploy_event() -> None:
    """The query always carries the window, the cap, and newest-first order."""
    client = _request_client(
        _payload(EVENTS_FIXTURE),
        params={
            "query": LOGQL,
            "start": SINCE.isoformat(),
            "end": NOW.isoformat(),
            "limit": "100",
            "direction": "backward",
        },
    )

    result = find_deploy_markers(SERVICE, SINCE, now=NOW, client=client)

    assert result.data.service == SERVICE
    assert result.data.logql == LOGQL
    assert result.data.start == SINCE
    assert result.data.end == NOW
    assert result.total == 1


def test_marker_carries_sha_timestamp_and_fault() -> None:
    """A deploy line becomes a typed marker without losing its evidence."""
    result = find_deploy_markers(
        SERVICE, SINCE, now=NOW, client=_static_client(_payload(EVENTS_FIXTURE))
    )

    marker = result.data.markers[0]
    assert marker.service == "payments"
    assert marker.timestamp == MARKER_TIME
    assert marker.git_sha == "badc0de"
    assert marker.fault == "bad_deploy"


def test_empty_result_states_that_deploys_are_not_observable() -> None:
    """Absence is a stack gap, never a claim that no deploy happened."""
    result = find_deploy_markers(
        SERVICE, SINCE, now=NOW, client=_static_client(_payload(EMPTY_FIXTURE))
    )

    assert result.data.markers == ()
    assert result.total == 0
    assert result.notes[0] == ABSENCE_NOTE


def test_cap_reports_how_many_markers_were_dropped() -> None:
    """A truncated result says "N of M" instead of silently trimming."""
    payload = _payload(EVENTS_FIXTURE)
    values = payload["data"]["result"][0]["values"]
    values.append(["1796192181000000000", values[0][1]])
    payload["data"]["stats"]["summary"]["totalPostFilterLines"] = 5

    result = find_deploy_markers(SERVICE, SINCE, now=NOW, client=_static_client(payload))

    assert result.total == 2
    assert result.truncated is True
    assert any("2 of 5" in note for note in result.notes)


def test_marker_without_a_sha_is_kept() -> None:
    """A deploy line missing git_sha still marks that something deployed."""
    payload = _payload(EVENTS_FIXTURE)
    line = json.loads(payload["data"]["result"][0]["values"][0][1])
    line.pop("git_sha")
    payload["data"]["result"][0]["values"][0][1] = json.dumps(line)

    marker = find_deploy_markers(
        SERVICE, SINCE, now=NOW, client=_static_client(payload)
    ).data.markers[0]

    assert marker.git_sha is None
    assert marker.fault == "bad_deploy"


@pytest.mark.parametrize("service", ["", 'payments"}', "pay ments"])
def test_invalid_service_never_reaches_loki(service: str) -> None:
    """A service name that could break the stream selector is rejected."""
    with pytest.raises(ToolError, match="service"):
        find_deploy_markers(service, SINCE, now=NOW, client=_forbidden_client())


def test_naive_since_is_rejected() -> None:
    """An unbounded-by-timezone window is not a window."""
    with pytest.raises(ToolError, match="timezone-aware"):
        find_deploy_markers(
            SERVICE, datetime(2026, 12, 2, 6, 0), now=NOW, client=_forbidden_client()
        )


def test_empty_window_is_rejected() -> None:
    """since must be strictly before the query end."""
    with pytest.raises(ToolError, match="before"):
        find_deploy_markers(SERVICE, NOW, now=NOW, client=_forbidden_client())


def test_one_tool_call_log_per_call() -> None:
    """One call emits exactly one tool_call line, not one per nested query."""
    with structlog.testing.capture_logs() as logs:
        find_deploy_markers(
            SERVICE, SINCE, now=NOW, client=_static_client(_payload(EVENTS_FIXTURE))
        )

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["tool"] == "find_deploy_markers"
    assert calls[0]["truncated"] is False
