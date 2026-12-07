"""Tests for get_memory against captured Prometheus JSON (M5.2)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient
from agent.tools.memory import get_memory
from agent.tools.metrics import MAX_SAMPLES_PER_SERIES, MAX_SERIES

FIXTURE = Path(__file__).parent / "fixtures" / "prometheus_memory_range.json"
START = datetime(2026, 12, 2, 13, 4, 19, tzinfo=UTC)
END = datetime(2026, 12, 2, 13, 4, 49, tzinfo=UTC)
STEP = "5s"
QUERY = 'process_resident_memory_bytes{job=~".+"}'


def _payload() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _client(payload: dict[str, Any]) -> JsonApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/query_range"
        assert request.url.params["query"] == QUERY
        assert request.url.params["start"] == START.isoformat()
        assert request.url.params["end"] == END.isoformat()
        assert request.url.params["step"] == STEP
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))


def _call(payload: dict[str, Any], service: str = "payments"):
    return get_memory(service, START, END, STEP, client=_client(payload))


def test_subject_staircases_while_relays_stay_flat() -> None:
    """The leaking job moves; the other jobs in the same query do not."""
    report = _call(_payload()).data

    assert [series.job for series in report.subject] == ["payments"]
    assert report.subject[0].delta_bytes == 173809664 - 67883008
    assert [series.job for series in report.relays] == ["gateway", "orders"]
    assert report.relays[0].delta_bytes == 70897664 - 70508544
    assert report.relays[1].delta_bytes == 71553024 - 71061504


def test_range_shape_is_preserved() -> None:
    """Every fixture sample survives, in order, with its timestamp."""
    subject = _call(_payload()).data.subject[0]

    assert [sample.rss_bytes for sample in subject.samples] == [
        67883008,
        69849088,
        101982208,
        131866624,
        167518208,
        173809664,
    ]
    assert subject.samples[0].timestamp == START
    assert subject.samples[-1].timestamp == datetime(2026, 12, 2, 13, 4, 44, tzinfo=UTC)


def test_nan_sample_is_none_not_zero() -> None:
    """A NaN point means no sample; it is never read as zero memory."""
    payload = _payload()
    payload["data"]["result"][2]["values"][0][1] = "NaN"

    result = _call(payload)

    assert result.data.subject[0].samples[0].rss_bytes is None
    assert result.notes == ("1 sample(s) had no value (NaN); shown as null, not zero",)


def test_missing_subject_is_not_observable() -> None:
    """No series for the requested job is stated, never read as flat or zero."""
    payload = _payload()
    payload["data"]["result"] = [
        row for row in payload["data"]["result"] if row["metric"]["job"] != "payments"
    ]

    result = _call(payload)

    assert result.data.subject == ()
    assert result.notes == (
        "no process_resident_memory_bytes series for job=payments; "
        "memory is not observable for it (not zero, not flat)",
    )


def test_empty_matrix_is_not_observable() -> None:
    """An empty matrix is an observability gap, stated as such."""
    payload = {"status": "success", "data": {"resultType": "matrix", "result": []}}

    result = _call(payload)

    assert result.total == 0
    assert result.notes == (
        "Prometheus returned no process_resident_memory_bytes series; "
        "memory is not observable (not zero, not flat)",
    )


def test_start_must_precede_end() -> None:
    """An inverted window is rejected before any request is made."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Prometheus must not be called for an invalid window")

    client = JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))

    with pytest.raises(ToolError, match="start must be before end"):
        get_memory("payments", END, START, STEP, client=client)


def test_series_over_cap_raises_narrowing_error() -> None:
    """Too many series errors with advice; it never trims the relay picture."""
    payload = _payload()
    payload["data"]["result"] = [
        {
            "metric": {"job": f"job-{index}", "instance": "target:8000"},
            "values": [payload["data"]["result"][0]["values"][0]],
        }
        for index in range(MAX_SERIES + 1)
    ]

    with pytest.raises(ToolError, match=f"cap {MAX_SERIES}"):
        _call(payload)


def test_samples_over_cap_raises_narrowing_error() -> None:
    """One series with too many points errors instead of dropping samples."""
    payload = _payload()
    row = payload["data"]["result"][0]
    first = row["values"][0]
    row["values"] = [[first[0] + offset, first[1]] for offset in range(MAX_SAMPLES_PER_SERIES + 1)]

    with pytest.raises(ToolError, match=f"cap {MAX_SAMPLES_PER_SERIES}"):
        _call(payload)


def test_error_envelope_raises_tool_error() -> None:
    """A Prometheus error envelope is surfaced honestly."""
    payload = {"status": "error", "error": "bad_data"}

    with pytest.raises(ToolError, match="bad_data"):
        _call(payload)


def test_one_log_line_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        _call(_payload())

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "get_memory"
    assert call["result_size"] == 3
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"] == {
        "service": "payments",
        "start": START.isoformat(),
        "end": END.isoformat(),
        "step": STEP,
    }
