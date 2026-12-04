"""Tests for get_trace against a captured Tempo OTLP trace (M5.6)."""

import base64
import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient
from agent.tools.trace_detail import MAX_ATTRIBUTE_CHARS, MAX_SPANS, get_trace

FIXTURES = Path(__file__).parent / "fixtures"
TRACE_FIXTURE = FIXTURES / "tempo_trace_otlp.json"

TRACE_ID = "da68eed31d9406a97723201ab9e30fd7"
ROOT_SPAN = "a6ccac3b9963c098"
ORDERS_CLIENT_SPAN = "10676d35b618399c"
ORDERS_SERVER_SPAN = "e63e8908fa748838"
PAYMENTS_SERVER_SPAN = "9bdce1d2221b46d9"
PAYMENTS_LEAF_SPAN = "e2f3229688aed98d"


def _payload() -> dict[str, Any]:
    return json.loads(TRACE_FIXTURE.read_text(encoding="utf-8"))


def _static_client(payload: dict[str, Any]) -> JsonApiClient:
    """A client that returns ``payload`` for any request."""
    return JsonApiClient(
        "http://tempo:3200",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )


def _request_client(payload: dict[str, Any]) -> JsonApiClient:
    """A client that asserts the trace path and JSON accept header first."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/api/traces/{TRACE_ID}"
        assert request.headers["accept"] == "application/json"
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://tempo:3200", transport=httpx.MockTransport(handler))


def _forbidden_client() -> JsonApiClient:
    """A client that fails the test if Tempo is reached."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Tempo must not be called for an invalid request")

    return JsonApiClient("http://tempo:3200", transport=httpx.MockTransport(handler))


def _by_id(result: Any) -> dict[str, Any]:
    return {span.span_id: span for span in result.data.spans}


def _first_span(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["batches"][0]["scopeSpans"][0]["spans"][0]


def test_request_path_and_accept_header() -> None:
    """The tool fetches /api/traces/<id> and asks for JSON, not protobuf."""
    result = get_trace(TRACE_ID, client=_request_client(_payload()))

    assert result.data.trace_id == TRACE_ID
    assert result.total == 12
    assert result.truncated is False


def test_service_and_ids_come_from_otlp_batches() -> None:
    """Span ids are decoded from base64 and each batch's service is attached."""
    root = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))[ROOT_SPAN]

    assert root.service == "gateway"
    assert root.parent_span_id is None
    assert root.name == "GET /orders"
    assert root.http_status_code == 504


def test_parent_self_time_subtracts_direct_children() -> None:
    """The root's duration minus its three children is its own work."""
    root = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))[ROOT_SPAN]

    assert root.duration_ms == pytest.approx(10029.830, abs=0.001)
    assert root.self_time_ms == pytest.approx(2.212, abs=0.001)


def test_leaf_self_time_equals_duration() -> None:
    """A span with no children spends all of its time itself."""
    leaf = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))[PAYMENTS_LEAF_SPAN]

    assert leaf.duration_ms == pytest.approx(0.012, abs=0.001)
    assert leaf.self_time_ms == pytest.approx(leaf.duration_ms, abs=0.0001)


def test_payments_self_time_dominates() -> None:
    """The hung payments server span is almost all self-time."""
    payments = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))[PAYMENTS_SERVER_SPAN]

    assert payments.duration_ms == pytest.approx(30001.857, abs=0.001)
    assert payments.self_time_ms == pytest.approx(30001.782, abs=0.001)


def test_child_longer_than_parent_is_negative_self_time_with_note() -> None:
    """A caller that gave up keeps a negative self-time, and it is explained."""
    result = get_trace(TRACE_ID, client=_static_client(_payload()))
    orders_client = _by_id(result)[ORDERS_CLIENT_SPAN]

    assert orders_client.duration_ms == pytest.approx(10022.487, abs=0.001)
    assert orders_client.self_time_ms == pytest.approx(-19979.370, abs=0.001)
    assert any("negative self-time" in note for note in result.notes)


def test_http_status_code_is_read_from_attributes() -> None:
    """The old semconv attribute becomes an int; spans without it stay None."""
    spans = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))

    assert spans[ORDERS_SERVER_SPAN].http_status_code == 504
    assert spans[PAYMENTS_SERVER_SPAN].http_status_code == 400
    assert spans[PAYMENTS_LEAF_SPAN].http_status_code is None


def test_spans_are_sorted_by_start_time() -> None:
    """The span table reads like a waterfall."""
    spans = get_trace(TRACE_ID, client=_static_client(_payload())).data.spans

    starts = [span.start for span in spans]
    assert starts == sorted(starts)


def test_depth_follows_parent_links() -> None:
    """Depth is 0 at the root and grows down the call tree."""
    spans = _by_id(get_trace(TRACE_ID, client=_static_client(_payload())))

    assert spans[ROOT_SPAN].depth == 0
    assert spans[ORDERS_SERVER_SPAN].depth == 2
    assert spans[ORDERS_CLIENT_SPAN].depth == 3
    assert spans[PAYMENTS_SERVER_SPAN].depth == 4
    assert spans[PAYMENTS_LEAF_SPAN].depth == 5


def test_empty_batches_is_an_honest_empty_trace() -> None:
    """An unknown or not-yet-ingested id is zero spans plus a caveat, not an error."""
    result = get_trace(TRACE_ID, client=_static_client({"batches": []}))

    assert result.total == 0
    assert result.data.spans == ()
    assert result.truncated is False
    assert any("no spans" in note for note in result.notes)


def test_oversized_attribute_is_truncated_and_noted() -> None:
    """A >2 KB attribute is cut, named, and flagged in the envelope."""
    payload = _payload()
    span = _first_span(payload)
    span["attributes"].append({"key": "blob", "value": {"stringValue": "x" * 5000}})

    result = get_trace(TRACE_ID, client=_static_client(payload))
    root = _by_id(result)[ROOT_SPAN]

    assert root.truncated_attributes == ("blob",)
    assert len(root.attributes["blob"]) == MAX_ATTRIBUTE_CHARS + len("…[truncated]")
    assert root.attributes["blob"].endswith("…[truncated]")
    assert result.truncated is True
    assert any("truncated" in note for note in result.notes)


def test_over_span_cap_keeps_root_and_longest_with_dropped_count() -> None:
    """Past the cap, the root and longest spans survive; the rest are counted."""
    payload = _payload()
    batch = payload["batches"][0]
    first_span = _first_span(payload)
    root_raw_id = first_span["spanId"]

    # Clone the longest span under the root until the trace is well over the cap.
    for index in range(MAX_SPANS + 40):
        clone = copy.deepcopy(first_span)
        clone["spanId"] = base64.b64encode(index.to_bytes(8, "big")).decode()
        clone["parentSpanId"] = root_raw_id
        batch["scopeSpans"][0]["spans"].append(clone)

    result = get_trace(TRACE_ID, client=_static_client(payload))
    kept = {span.span_id for span in result.data.spans}

    assert result.total == 12 + MAX_SPANS + 40
    assert len(result.data.spans) == MAX_SPANS
    assert ROOT_SPAN in kept
    assert result.truncated is True
    assert any("dropped" in note for note in result.notes)


def test_orphan_span_is_kept_with_partial_trace_note() -> None:
    """A parent missing from the fetched trace is stated, not silently re-rooted."""
    payload = _payload()
    payments = next(
        span
        for batch in payload["batches"]
        for scope in batch["scopeSpans"]
        for span in scope["spans"]
        if span["spanId"] == base64.b64encode(bytes.fromhex(PAYMENTS_SERVER_SPAN)).decode()
    )
    payments["parentSpanId"] = base64.b64encode(b"missing0").decode()

    result = get_trace(TRACE_ID, client=_static_client(payload))

    assert PAYMENTS_SERVER_SPAN in _by_id(result)
    assert any("missing from the trace" in note for note in result.notes)


@pytest.mark.parametrize(
    "trace_id",
    ["abc", "z" * 32, "../" + "a" * 29, "a" * 31, "a" * 33, "a" * 31 + "/"],
)
def test_invalid_trace_id_is_rejected_before_http(trace_id: str) -> None:
    """A non-hex or wrong-length id cannot be a path segment."""
    with pytest.raises(ToolError, match="32 hex"):
        get_trace(trace_id, client=_forbidden_client())


def test_trace_id_is_lowercased() -> None:
    """Uppercase hex is accepted and normalized for the URL."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/api/traces/{TRACE_ID}"
        return httpx.Response(200, json=_payload())

    client = JsonApiClient("http://tempo:3200", transport=httpx.MockTransport(handler))

    assert get_trace(TRACE_ID.upper(), client=client).data.trace_id == TRACE_ID


@pytest.mark.parametrize("payload", [{}, {"data": [{"traceID": "x"}]}])
def test_non_otlp_payload_is_rejected(payload: dict[str, Any]) -> None:
    """A Jaeger-shaped or empty response is a hard error, not an empty trace."""
    with pytest.raises(ToolError, match="batches"):
        get_trace(TRACE_ID, client=_static_client(payload))


@pytest.mark.parametrize("field", ["spanId", "startTimeUnixNano", "endTimeUnixNano"])
def test_span_missing_a_required_field_is_rejected(field: str) -> None:
    """A span without identity or times cannot produce honest math."""
    payload = _payload()
    del _first_span(payload)[field]

    with pytest.raises(ToolError, match=field):
        get_trace(TRACE_ID, client=_static_client(payload))


def test_inverted_span_times_are_rejected() -> None:
    """A span that ends before it starts is malformed."""
    payload = _payload()
    span = _first_span(payload)
    span["startTimeUnixNano"], span["endTimeUnixNano"] = (
        span["endTimeUnixNano"],
        span["startTimeUnixNano"],
    )

    with pytest.raises(ToolError, match="ends before it starts"):
        get_trace(TRACE_ID, client=_static_client(payload))


def test_one_tool_call_log_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        get_trace(TRACE_ID, client=_static_client(_payload()))

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "get_trace"
    assert call["result_size"] == 12
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"] == {"trace_id": TRACE_ID}


def test_payload_is_not_mutated_in_place() -> None:
    """Parsing reads the payload without rewriting the caller's object."""
    payload = _payload()
    original = copy.deepcopy(payload)

    get_trace(TRACE_ID, client=_static_client(payload))

    assert payload == original
