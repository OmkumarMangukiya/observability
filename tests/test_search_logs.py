"""Tests for search_logs against a captured Loki query_range response (M5.4)."""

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
from agent.tools.logs import MAX_LIMIT, search_logs
from agent.tools.redaction import REDACTED

FIXTURES = Path(__file__).parent / "fixtures"
RANGE_FIXTURE = FIXTURES / "loki_query_range.json"

START = datetime(2026, 12, 2, 5, 9, 0, tzinfo=UTC)
END = START + timedelta(minutes=20)
LOGQL = '{service_name="payments"} | json | event="fault_injected"'
TRACE_ID = "8c6f440f1b6a17241a1a1e5496668641"


def _payload(path: Path = RANGE_FIXTURE) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _static_client(payload: dict[str, Any]) -> JsonApiClient:
    """A client that returns ``payload`` for any request."""
    return JsonApiClient(
        "http://loki:3100",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
    )


def _request_client(payload: dict[str, Any], *, params: dict[str, str]) -> JsonApiClient:
    """A client that asserts the request shape before returning ``payload``."""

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


def test_request_carries_bounds_and_limit() -> None:
    """The request always sends the window, the limit, and newest-first order."""
    client = _request_client(
        _payload(),
        params={
            "query": LOGQL,
            "start": START.isoformat(),
            "end": END.isoformat(),
            "limit": "100",
            "direction": "backward",
        },
    )

    result = search_logs(LOGQL, START, END, client=client)

    assert result.data.logql == LOGQL
    assert result.data.start == START
    assert result.data.end == END
    assert result.data.limit == 100
    assert result.total == 4


def test_parses_streams_in_chronological_order() -> None:
    """Lines from every stream are merged and sorted by timestamp."""
    lines = search_logs(LOGQL, START, END, client=_static_client(_payload())).data.lines

    timestamps = [line.timestamp for line in lines]
    assert timestamps == sorted(timestamps)
    assert len(lines) == 4
    assert lines[0].labels == {"service_name": "gateway"}
    assert lines[0].timestamp == datetime(2026, 12, 2, 5, 9, 28, 846500, tzinfo=UTC)
    assert lines[-1].labels == {"service_name": "gateway"}
    assert lines[-1].timestamp == datetime(2026, 12, 2, 5, 9, 28, 849000, tzinfo=UTC)


def test_trace_id_round_trips() -> None:
    """A fixture line's trace_id survives into the structured fields and text."""
    lines = search_logs(LOGQL, START, END, client=_static_client(_payload())).data.lines

    fault_line = next(
        line for line in lines if line.fields and line.fields["event"] == "fault_injected"
    )
    assert fault_line.fields["trace_id"] == TRACE_ID
    assert json.loads(fault_line.line)["trace_id"] == TRACE_ID


def test_plain_text_line_has_no_fields() -> None:
    """A non-JSON line is kept verbatim instead of being guessed at."""
    lines = search_logs(LOGQL, START, END, client=_static_client(_payload())).data.lines

    plain = next(line for line in lines if line.line == "not json at all")
    assert plain.fields is None


def test_secret_field_is_redacted_in_fields_and_line() -> None:
    """A secret inside a JSON log line never reaches the model."""
    lines = search_logs(LOGQL, START, END, client=_static_client(_payload())).data.lines

    completed = next(
        line for line in lines if line.fields and line.fields["event"] == "request_completed"
    )
    assert completed.fields["api_key"] == REDACTED
    assert REDACTED in completed.line
    assert "sk-live-should-not-leak" not in completed.line


def test_cap_reports_n_of_m() -> None:
    """When Loki matched more than the limit, the note states both numbers."""
    payload = _payload()
    payload["data"]["stats"]["summary"]["totalPostFilterLines"] = "8000"

    result = search_logs(LOGQL, START, END, client=_static_client(payload))

    assert result.truncated is True
    assert result.total == 4
    assert result.data.total_lines == 8000
    assert "4 of 8000" in " ".join(result.notes)


def test_missing_stats_says_total_is_unknown() -> None:
    """Without Loki stats, the tool admits the true match count is unknown."""
    payload = _payload()
    del payload["data"]["stats"]

    result = search_logs(LOGQL, START, END, client=_static_client(payload))

    assert result.truncated is False
    assert result.data.total_lines is None
    assert any("totalPostFilterLines" in note for note in result.notes)


def test_empty_result_explains_ingestion_lag() -> None:
    """Zero lines is stated as zero, with the re-query advice."""
    payload = {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [],
            "stats": {"summary": {"totalPostFilterLines": "0"}},
        },
    }

    result = search_logs(LOGQL, START, END, client=_static_client(payload))

    assert result.total == 0
    assert result.truncated is False
    assert any("ingestion" in note for note in result.notes)


def test_missing_json_parser_is_noted() -> None:
    """Filtering on JSON fields without ``| json`` earns a warning note."""
    result = search_logs('{service_name="payments"}', START, END, client=_static_client(_payload()))

    assert any("| json" in note for note in result.notes)


def test_field_filter_without_parser_is_rejected() -> None:
    """Filtering a JSON field with no parser fails fast and shows the fix."""
    logql = '{service_name="payments"} | event="fault_injected"'

    with pytest.raises(ToolError, match=r"\| json") as excinfo:
        search_logs(logql, START, END, client=_forbidden_client())

    message = str(excinfo.value)
    assert 'event="fault_injected"' in message
    assert '{service_name="payments"} | json | event="fault_injected"' in message


def test_not_equal_field_filter_without_parser_is_rejected() -> None:
    """The ``!=`` form needs a parser just as much as ``=``."""
    logql = '{service_name="payments"} | status_code!=500'

    with pytest.raises(ToolError, match=r"\| json"):
        search_logs(logql, START, END, client=_forbidden_client())


def test_field_filter_after_json_parser_is_allowed() -> None:
    """A filter after ``| json`` is valid and reaches Loki unchanged."""
    logql = '{service_name="payments"} | json | status_code=500'

    result = search_logs(logql, START, END, client=_static_client(_payload()))

    assert result.data.logql == logql


def test_field_filter_after_logfmt_parser_is_allowed() -> None:
    """``| logfmt`` extracts fields too, so it satisfies the contract."""
    logql = '{service_name="payments"} | logfmt | status_code=500'

    result = search_logs(logql, START, END, client=_static_client(_payload()))

    assert result.data.logql == logql
    assert not any("no parser" in note for note in result.notes)


def test_json_parser_with_field_expression_counts_as_parser() -> None:
    """``| json event="event"`` is still a parser stage."""
    logql = '{service_name="payments"} | json event="event" | event="fault_injected"'

    result = search_logs(logql, START, END, client=_static_client(_payload()))

    assert result.data.logql == logql


def test_line_filter_without_parser_is_allowed() -> None:
    """A substring filter needs no parser; only field filters do."""
    result = search_logs(
        '{service_name="payments"} |= "error"', START, END, client=_static_client(_payload())
    )

    assert result.total == 4


def test_pipe_inside_line_filter_string_does_not_hide_field_filter() -> None:
    """A quoted ``|`` is data, so the field filter after it is still caught."""
    logql = '{service_name="payments"} |= "a|b" | event="fault_injected"'

    with pytest.raises(ToolError, match=r"\| json"):
        search_logs(logql, START, END, client=_forbidden_client())


def test_parser_name_inside_quoted_text_does_not_count() -> None:
    """The word ``json`` in a regex string is not a parser stage."""
    logql = '{service_name="payments"} |~ "json|event" | event="fault_injected"'

    with pytest.raises(ToolError, match=r"\| json"):
        search_logs(logql, START, END, client=_forbidden_client())


def test_limit_above_hard_cap_is_rejected() -> None:
    """Over the cap the call errors with narrowing advice instead of trimming."""
    with pytest.raises(ToolError, match="cap"):
        search_logs(LOGQL, START, END, limit=MAX_LIMIT + 1, client=_forbidden_client())


@pytest.mark.parametrize("limit", [0, -1])
def test_limit_below_one_is_rejected(limit: int) -> None:
    """A non-positive limit cannot return evidence."""
    with pytest.raises(ToolError, match="at least 1"):
        search_logs(LOGQL, START, END, limit=limit, client=_forbidden_client())


def test_inverted_window_is_rejected() -> None:
    """start must come before end."""
    with pytest.raises(ToolError, match="start must be before end"):
        search_logs(LOGQL, END, START, client=_forbidden_client())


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
        search_logs(LOGQL, start, end, client=_forbidden_client())


def test_missing_bounds_are_rejected_by_signature() -> None:
    """start and end have no defaults, so an unbounded call is impossible."""
    with pytest.raises(TypeError):
        search_logs(LOGQL)  # type: ignore[call-arg]


def test_loki_error_envelope_raises() -> None:
    """A Loki error envelope is surfaced honestly, not parsed as empty."""
    payload = {"status": "error", "error": "parse error at line 1"}

    with pytest.raises(ToolError, match="parse error"):
        search_logs(LOGQL, START, END, client=_static_client(payload))


def test_unexpected_result_type_raises() -> None:
    """query_range must answer with streams, not a metric matrix."""
    payload = _payload()
    payload["data"]["resultType"] = "matrix"

    with pytest.raises(ToolError, match="streams"):
        search_logs(LOGQL, START, END, client=_static_client(payload))


def test_malformed_value_pair_raises() -> None:
    """A value that is not a [timestamp, line] pair is a hard error."""
    payload = _payload()
    payload["data"]["result"][0]["values"][0] = ["only-one-element"]

    with pytest.raises(ToolError, match="pair"):
        search_logs(LOGQL, START, END, client=_static_client(payload))


def test_one_log_line_per_call() -> None:
    """One call emits exactly one tool_call line with the required fields."""
    with structlog.testing.capture_logs() as logs:
        search_logs(LOGQL, START, END, limit=100, client=_static_client(_payload()))

    calls = [entry for entry in logs if entry["event"] == "tool_call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["tool"] == "search_logs"
    assert call["result_size"] == 4
    assert call["truncated"] is False
    assert "client" not in call["args"]
    assert call["args"] == {
        "logql": LOGQL,
        "start": START.isoformat(),
        "end": END.isoformat(),
        "limit": 100,
    }


def test_result_is_redacted_as_a_whole() -> None:
    """The JSON-safe result never carries the fixture's secret."""
    result = search_logs(LOGQL, START, END, client=_static_client(_payload()))

    assert "sk-live-should-not-leak" not in json.dumps(result.to_dict())


def test_payload_is_not_mutated_in_place() -> None:
    """Parsing copies the payload instead of rewriting the caller's object."""
    payload = _payload()
    original = copy.deepcopy(payload)

    search_logs(LOGQL, START, END, client=_static_client(payload))

    assert payload == original
