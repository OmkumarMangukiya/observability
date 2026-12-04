"""Tests for query_metrics against captured Prometheus JSON (M5.3)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient
from agent.tools.metrics import MAX_SAMPLES_PER_SERIES, MAX_SERIES, query_metrics

FIXTURES = Path(__file__).parent / "fixtures"
VECTOR_FIXTURE = FIXTURES / "prometheus_metric_vector.json"
MATRIX_FIXTURE = FIXTURES / "prometheus_metric_matrix.json"
START = datetime(2026, 12, 2, 13, 4, 19, tzinfo=UTC)
END = START + timedelta(seconds=75)
STEP = "15s"
INSTANT_QUERY = "sum by (service_name) (rate(http_server_requests_total[5m]))"
RANGE_QUERY = (
    "histogram_quantile(0.99, "
    "sum(rate(http_server_request_duration_seconds_bucket[5m])) by (le, http_route))"
)
EMPTY_NOTE = (
    "no series matched; a missing series means it never existed since process "
    "start, not zero (disambiguate with check_up: up==0 = dead, up==1 = no errors)"
)


def _payload(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _static_client(payload: dict[str, Any]) -> JsonApiClient:
    """A client that returns ``payload`` for any request."""
    return JsonApiClient(
        "http://prometheus:9090",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )


def _request_client(payload: dict[str, Any], *, path: str, params: dict[str, str]) -> JsonApiClient:
    """A client that asserts the request shape before returning ``payload``."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == path
        assert dict(request.url.params) == params
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))


def _forbidden_client() -> JsonApiClient:
    """A client that fails the test if Prometheus is reached."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Prometheus must not be called for an invalid request")

    return JsonApiClient("http://prometheus:9090", transport=httpx.MockTransport(handler))


def _vector_payload(series_count: int) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"service_name": f"svc{i}"}, "value": [1796216659, "1"]}
                for i in range(series_count)
            ],
        },
    }


def _matrix_payload(series_count: int, sample_count: int) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"service_name": f"svc{i}"},
                    "values": [
                        [1796216659 + 15 * point, str(point)] for point in range(sample_count)
                    ],
                }
                for i in range(series_count)
            ],
        },
    }


def test_instant_query_returns_one_sample_per_series() -> None:
    """An instant query maps every vector row to a one-sample series."""
    client = _request_client(
        _payload(VECTOR_FIXTURE),
        path="/api/v1/query",
        params={"query": INSTANT_QUERY},
    )

    result = query_metrics(INSTANT_QUERY, client=client)

    table = result.data
    assert table.mode == "instant"
    assert table.query == INSTANT_QUERY
    assert table.step is None
    assert table.start is None
    assert table.end is None
    assert result.total == 3
    assert result.truncated is False
    assert [series.labels["service_name"] for series in table.series] == [
        "gateway",
        "orders",
        "payments",
    ]
    assert [series.samples[0].value for series in table.series] == [0.47, 0.47, 0.27]
    assert [series.samples[0].timestamp for series in table.series] == [START] * 3


def test_range_query_preserves_every_row_and_column() -> None:
    """Every fixture series and timestamp survives, in order, with its value."""
    client = _request_client(
        _payload(MATRIX_FIXTURE),
        path="/api/v1/query_range",
        params={
            "query": RANGE_QUERY,
            "start": START.isoformat(),
            "end": END.isoformat(),
            "step": STEP,
        },
    )

    result = query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)

    table = result.data
    assert table.mode == "range"
    assert table.step == STEP
    assert table.start == START
    assert table.end == END
    assert result.total == 2

    process, other = table.series
    assert process.labels == {
        "http_route": "/payments/process",
        "service_name": "payments",
    }
    assert [sample.value for sample in process.samples] == [8.0, 9.5, 10.0, 10.0, 10.0, 10.0]
    assert [sample.timestamp for sample in process.samples] == [
        START + timedelta(seconds=15 * point) for point in range(6)
    ]
    assert [sample.value for sample in other.samples] == [
        0.031,
        0.034,
        0.036,
        0.033,
        0.035,
        0.032,
    ]


def test_top_bucket_clipping_is_preserved() -> None:
    """A p99 clipped at the top bucket edge comes back as-is, not adjusted."""
    client = _request_client(
        _payload(MATRIX_FIXTURE),
        path="/api/v1/query_range",
        params={
            "query": RANGE_QUERY,
            "start": START.isoformat(),
            "end": END.isoformat(),
            "step": STEP,
        },
    )

    result = query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)

    assert result.data.series[0].samples[-1].value == 10.0


def test_nan_sample_is_none_not_zero() -> None:
    """A NaN point means no sample; it is never read as zero or as fast."""
    payload = _payload(MATRIX_FIXTURE)
    payload["data"]["result"][0]["values"][2][1] = "NaN"
    client = _request_client(
        payload,
        path="/api/v1/query_range",
        params={
            "query": RANGE_QUERY,
            "start": START.isoformat(),
            "end": END.isoformat(),
            "step": STEP,
        },
    )

    result = query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)

    assert result.data.series[0].samples[2].value is None
    assert result.notes == ("1 sample(s) had no value (NaN); shown as null, not zero",)


def test_empty_result_is_not_zero() -> None:
    """An empty vector is stated as a missing series, never as zero."""
    payload: dict[str, Any] = {
        "status": "success",
        "data": {"resultType": "vector", "result": []},
    }
    client = _request_client(
        payload,
        path="/api/v1/query",
        params={"query": INSTANT_QUERY},
    )

    result = query_metrics(INSTANT_QUERY, client=client)

    assert result.total == 0
    assert result.data.series == ()
    assert result.notes == (EMPTY_NOTE,)


def test_over_series_cap_errors_and_asks_to_narrow() -> None:
    """Over the series cap is an error, never a silent trim."""
    client = _static_client(_vector_payload(MAX_SERIES + 1))

    with pytest.raises(ToolError, match="narrow"):
        query_metrics(INSTANT_QUERY, client=client)


def test_over_sample_cap_errors_and_asks_to_narrow() -> None:
    """Over the per-series sample cap is an error, never a silent trim."""
    client = _static_client(_matrix_payload(1, MAX_SAMPLES_PER_SERIES + 1))

    with pytest.raises(ToolError, match="narrow"):
        query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)


def test_exactly_at_the_cap_succeeds() -> None:
    """The cap is inclusive: 50 series x 40 samples is allowed."""
    client = _static_client(_matrix_payload(MAX_SERIES, MAX_SAMPLES_PER_SERIES))

    result = query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)

    assert result.total == MAX_SERIES
    assert all(len(series.samples) == MAX_SAMPLES_PER_SERIES for series in result.data.series)


def test_empty_promql_is_rejected_before_any_request() -> None:
    """A blank expression is a caller mistake, not a Prometheus query."""
    with pytest.raises(ToolError, match="non-empty expression"):
        query_metrics("   ", client=_forbidden_client())


def test_only_one_bound_is_rejected_before_any_request() -> None:
    """A lone start or end would search an accidental window."""
    with pytest.raises(ToolError, match="together"):
        query_metrics(INSTANT_QUERY, start=START, client=_forbidden_client())

    with pytest.raises(ToolError, match="together"):
        query_metrics(INSTANT_QUERY, end=END, client=_forbidden_client())


def test_inverted_window_is_rejected_before_any_request() -> None:
    """An inverted window is rejected rather than sent to Prometheus."""
    with pytest.raises(ToolError, match="start must be before end"):
        query_metrics(INSTANT_QUERY, start=END, end=START, client=_forbidden_client())


def test_empty_step_is_rejected_before_any_request() -> None:
    """A range query needs a non-empty step."""
    with pytest.raises(ToolError, match="non-empty Prometheus duration"):
        query_metrics(RANGE_QUERY, start=START, end=END, step="", client=_forbidden_client())


def test_error_envelope_raises_tool_error() -> None:
    """A Prometheus error envelope is surfaced honestly."""
    payload = {"status": "error", "error": "bad_data"}

    with pytest.raises(ToolError, match="bad_data"):
        query_metrics(INSTANT_QUERY, client=_static_client(payload))


def test_unexpected_result_type_raises_tool_error() -> None:
    """An instant query must be answered with a vector, not a matrix."""
    with pytest.raises(ToolError, match="expected 'vector'"):
        query_metrics(INSTANT_QUERY, client=_static_client(_payload(MATRIX_FIXTURE)))


def test_one_log_line_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    client = _request_client(
        _payload(MATRIX_FIXTURE),
        path="/api/v1/query_range",
        params={
            "query": RANGE_QUERY,
            "start": START.isoformat(),
            "end": END.isoformat(),
            "step": STEP,
        },
    )

    with structlog.testing.capture_logs() as logs:
        query_metrics(RANGE_QUERY, start=START, end=END, step=STEP, client=client)

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "query_metrics"
    assert call["result_size"] == 2
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"] == {
        "promql": RANGE_QUERY,
        "start": START.isoformat(),
        "end": END.isoformat(),
        "step": STEP,
    }
