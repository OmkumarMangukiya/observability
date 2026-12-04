"""Tests for find_traces against a captured Tempo search response (M5.5)."""

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from agent.tools.base import ToolError
from agent.tools.http import JsonApiClient
from agent.tools.traces import MAX_LIMIT, find_traces

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_FIXTURE = FIXTURES / "tempo_search.json"

START = datetime(2026, 12, 2, 5, 9, 0, tzinfo=UTC)
END = START + timedelta(minutes=20)
QUERY = '{ resource.service.name = "payments" && duration > 3000ms }'
ERROR_QUERY = '{ resource.service.name = "payments" && duration > 3000ms && status = error }'


def _payload() -> dict[str, Any]:
    return json.loads(SEARCH_FIXTURE.read_text(encoding="utf-8"))


def _static_client(payload: dict[str, Any]) -> JsonApiClient:
    """A client that returns ``payload`` for any request."""
    return JsonApiClient(
        "http://tempo:3200",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )


def _request_client(payload: dict[str, Any], *, params: dict[str, str]) -> JsonApiClient:
    """A client that asserts the request shape before returning ``payload``."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/search"
        assert dict(request.url.params) == params
        return httpx.Response(200, json=payload)

    return JsonApiClient("http://tempo:3200", transport=httpx.MockTransport(handler))


def _forbidden_client() -> JsonApiClient:
    """A client that fails the test if Tempo is reached."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Tempo must not be called for an invalid request")

    return JsonApiClient("http://tempo:3200", transport=httpx.MockTransport(handler))


def test_request_carries_traceql_window_and_limit() -> None:
    """The request uses dotted resource attributes, Unix seconds, and a limit."""
    client = _request_client(
        _payload(),
        params={
            "q": QUERY,
            "start": str(int(START.timestamp())),
            "end": str(int(END.timestamp())),
            "limit": "20",
        },
    )

    result = find_traces("payments", min_duration_ms=3000, start=START, end=END, client=client)

    assert result.data.query == QUERY
    assert result.data.service == "payments"
    assert result.data.min_duration_ms == 3000
    assert result.data.status is None
    assert result.data.start == START
    assert result.data.end == END
    assert result.data.limit == 20
    assert result.total == 3


def test_status_filter_round_trips() -> None:
    """status="error" becomes a TraceQL clause and is echoed in the result."""
    client = _request_client(
        _payload(),
        params={
            "q": ERROR_QUERY,
            "start": str(int(START.timestamp())),
            "end": str(int(END.timestamp())),
            "limit": "20",
        },
    )

    result = find_traces(
        "payments", min_duration_ms=3000, status="error", start=START, end=END, client=client
    )

    assert result.data.query == ERROR_QUERY
    assert result.data.status == "error"


def test_unbounded_call_is_impossible_by_signature() -> None:
    """start and end have no defaults, so an unbounded search cannot be built."""
    with pytest.raises(TypeError):
        find_traces("payments", min_duration_ms=3000)  # type: ignore[call-arg]


def test_parses_trace_refs() -> None:
    """Each row yields its id, root metadata, start time, duration, and match count."""
    traces = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(_payload())
    ).data.traces

    assert [trace.trace_id for trace in traces] == [
        "5fa4a4921a6a4a27268ae8f88d060b87",
        "b169a6e8304555e49974d909683929ec",
        "4d7e96ca20f34fe3edd2cb92864173a9",
    ]

    first = traces[0]
    assert first.root_service == "gateway"
    assert first.root_name == "GET /orders"
    assert first.start == datetime(2026, 12, 2, 5, 10, 0, tzinfo=UTC)
    assert first.duration_ms == 6282
    assert first.matched_spans == 2


def test_root_placeholder_is_unknown_with_index_lag_note() -> None:
    """A fresh trace's placeholder root becomes None and is explained."""
    result = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(_payload())
    )

    placeholder = result.data.traces[1]
    assert placeholder.root_service is None
    assert placeholder.root_name is None
    assert any("root span" in note for note in result.notes)


def test_plural_span_sets_shape_is_accepted() -> None:
    """Newer Tempo builds report spanSets as a list; the matched counts still sum."""
    payload = _payload()
    first = payload["traces"][0]
    first["spanSets"] = [first.pop("spanSet"), {"matched": 1}]

    traces = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
    ).data.traces

    assert traces[0].matched_spans == 3


def test_empty_result_explains_index_lag_and_loki_fallback() -> None:
    """Zero traces is stated as zero, with the re-query and trace-id fallback advice."""
    payload = {"traces": [], "metrics": {"inspectedBytes": "0"}}

    result = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
    )

    assert result.total == 0
    assert result.truncated is False
    notes = " ".join(result.notes)
    assert "index" in notes
    assert "get_trace" in notes


def test_missing_traces_key_is_treated_as_empty() -> None:
    """An omitted traces list means no matches, not a parse failure."""
    result = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client({})
    )

    assert result.total == 0
    assert result.truncated is False


def test_limit_reached_flags_possible_truncation() -> None:
    """A full page is flagged because Tempo reports no total match count."""
    result = find_traces(
        "payments",
        min_duration_ms=3000,
        start=START,
        end=END,
        limit=3,
        client=_static_client(_payload()),
    )

    assert result.truncated is True
    assert result.total == 3
    assert any("more may exist" in note for note in result.notes)


def test_start_before_window_is_noted() -> None:
    """A trace rooted before the window (a later span matched) is called out as stale."""
    payload = _payload()
    payload["traces"][0]["startTimeUnixNano"] = "1796188080000000000"

    result = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
    )

    assert result.data.traces[0].start == START - timedelta(minutes=1)
    assert any("before the window" in note for note in result.notes)


def test_missing_start_time_is_tolerated_with_note() -> None:
    """A response without start times still parses, and says the time is unknown."""
    payload = _payload()
    del payload["traces"][0]["startTimeUnixNano"]

    result = find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
    )

    assert result.data.traces[0].start is None
    assert any("start time" in note for note in result.notes)


def test_limit_above_hard_cap_is_rejected() -> None:
    """Over the cap the call errors with narrowing advice instead of trimming."""
    with pytest.raises(ToolError, match="cap"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            limit=MAX_LIMIT + 1,
            client=_forbidden_client(),
        )


@pytest.mark.parametrize("limit", [0, -1])
def test_limit_below_one_is_rejected(limit: int) -> None:
    """A non-positive limit cannot return evidence."""
    with pytest.raises(ToolError, match="at least 1"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            limit=limit,
            client=_forbidden_client(),
        )


def test_inverted_window_is_rejected() -> None:
    """start must come before end."""
    with pytest.raises(ToolError, match="start must be before end"):
        find_traces(
            "payments", min_duration_ms=3000, start=END, end=START, client=_forbidden_client()
        )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (datetime(2026, 12, 2, 5, 9, 0), END),
        (START, datetime(2026, 12, 2, 5, 29, 0)),
    ],
)
def test_naive_bounds_are_rejected(start: datetime, end: datetime) -> None:
    """A datetime without a timezone cannot define an honest window."""
    with pytest.raises(ToolError, match="timezone-aware"):
        find_traces(
            "payments", min_duration_ms=3000, start=start, end=end, client=_forbidden_client()
        )


def test_status_other_than_error_is_rejected() -> None:
    """Only the observed status filter is allowed, so no other value reaches Tempo."""
    with pytest.raises(ToolError, match="status"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            status="ok",
            start=START,
            end=END,
            client=_forbidden_client(),
        )


@pytest.mark.parametrize("service", ['payments" }', "payments && status = error", ""])
def test_unsafe_service_is_rejected(service: str) -> None:
    """A service name must be plain so it cannot break or extend the TraceQL query."""
    with pytest.raises(ToolError, match="plain name"):
        find_traces(service, min_duration_ms=3000, start=START, end=END, client=_forbidden_client())


@pytest.mark.parametrize("min_duration_ms", [-1, 1.5, True])
def test_invalid_min_duration_is_rejected(min_duration_ms: Any) -> None:
    """The duration filter must be a non-negative integer number of milliseconds."""
    with pytest.raises(ToolError, match="non-negative integer"):
        find_traces(
            "payments",
            min_duration_ms=min_duration_ms,
            start=START,
            end=END,
            client=_forbidden_client(),
        )


def test_traces_not_a_list_raises() -> None:
    """A malformed envelope is a hard error, not an empty result."""
    with pytest.raises(ToolError, match="traces"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            client=_static_client({"traces": "nope"}),
        )


def test_missing_trace_id_raises() -> None:
    """Every returned trace must be identifiable."""
    with pytest.raises(ToolError, match="traceID"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            client=_static_client({"traces": [{"durationMs": 1}]}),
        )


def test_bad_duration_raises() -> None:
    """durationMs must be a non-negative integer."""
    payload = _payload()
    payload["traces"][0]["durationMs"] = "6282"

    with pytest.raises(ToolError, match="durationMs"):
        find_traces(
            "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
        )


def test_bad_start_time_raises() -> None:
    """An unparseable startTimeUnixNano is a hard error."""
    payload = _payload()
    payload["traces"][0]["startTimeUnixNano"] = "soon"

    with pytest.raises(ToolError, match="startTimeUnixNano"):
        find_traces(
            "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
        )


def test_non_object_trace_raises() -> None:
    """A trace row that is not an object cannot be parsed."""
    with pytest.raises(ToolError, match="not an object"):
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            client=_static_client({"traces": [5]}),
        )


def test_one_tool_call_log_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        find_traces(
            "payments",
            min_duration_ms=3000,
            start=START,
            end=END,
            client=_static_client(_payload()),
        )

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "find_traces"
    assert call["result_size"] == 3
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"] == {
        "service": "payments",
        "min_duration_ms": 3000,
        "start": START.isoformat(),
        "end": END.isoformat(),
    }


def test_payload_is_not_mutated_in_place() -> None:
    """Parsing reads the payload without rewriting the caller's object."""
    payload = _payload()
    original = copy.deepcopy(payload)

    find_traces(
        "payments", min_duration_ms=3000, start=START, end=END, client=_static_client(payload)
    )

    assert payload == original
