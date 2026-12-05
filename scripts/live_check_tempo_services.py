"""Live check B (M5.10): call the Tempo + service tools against the running stack.

Run from the repo root with the stack up and a drill traffic burst fresh:

    PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py [step ...]

Steps (default: all of them):

    trace   find_traces (payments, > 1 s) -> get_trace on the longest hit,
            then name the span with the largest self-time
    errors  find_traces with ``status = error`` -> get_trace on the first hit
    faults  get_faults for gateway, orders, payments
    probe   probe_service for gateway, orders, payments
    code    read_code on a real file plus three escape attempts

Each tool emits exactly one ``tool_call`` structlog line. The payloads are
printed between them so the evidence can be pasted into the M5.10 note. This
is a verification harness, not production code.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from agent.tools import (
    TraceSpan,
    find_traces,
    get_faults,
    get_trace,
    probe_service,
    read_code,
)
from agent.tools.base import ToolError, ToolResult

STEPS = ("trace", "errors", "faults", "probe", "code")

SERVICES = ("gateway", "orders", "payments")

ESCAPE_ATTEMPTS = (
    "../../../etc/passwd",
    "/etc/passwd",
    "agent\\loop.py",
)

WINDOW_MINUTES = 10


def _configure_logging() -> None:
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.add_log_level,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def _show(label: str, result: ToolResult[Any]) -> None:
    print(f"===== {label} =====")
    print(f"total={result.total} truncated={result.truncated}")
    if result.notes:
        print("notes:")
        for note in result.notes:
            print(f"- {note}")
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    print()


def _print_traces(result: ToolResult[Any]) -> None:
    """Print a compact search table instead of every field of every hit."""
    print(f"===== find_traces ({result.data.service}, status={result.data.status}) =====")
    print(f"query={result.data.query}")
    print(f"window={result.data.start.isoformat()}..{result.data.end.isoformat()}")
    print(f"total={result.total} truncated={result.truncated} limit={result.data.limit}")
    for note in result.notes:
        print(f"note: {note}")
    for trace in result.data.traces:
        started = trace.start.isoformat() if trace.start else "unknown"
        print(
            f"  {trace.trace_id} {trace.duration_ms:>6}ms "
            f"root={trace.root_service}/{trace.root_name} start={started}"
        )
    print()


def _print_spans(trace_id: str, spans: Sequence[TraceSpan]) -> None:
    """Print the waterfall with the two numbers that localize the guilty span."""
    print(f"trace {trace_id}: {len(spans)} span(s)")
    print(f"{'depth':>5} {'service':<10} {'duration_ms':>11} {'self_time_ms':>12} {'http':>5} name")
    for span in spans:
        status = "" if span.http_status_code is None else str(span.http_status_code)
        print(
            f"{span.depth:>5} {span.service or '-':<10} {span.duration_ms:>11.3f} "
            f"{span.self_time_ms:>12.3f} {status:>5} {span.name}"
        )
    print()


def _trace_step(now: datetime) -> None:
    start = now - timedelta(minutes=WINDOW_MINUTES)
    search = find_traces(
        "payments",
        min_duration_ms=1000,
        start=start,
        end=now,
        limit=20,
    )
    _print_traces(search)
    if not search.data.traces:
        return

    longest = max(search.data.traces, key=lambda trace: trace.duration_ms)
    fetched = get_trace(longest.trace_id)
    print(f"===== get_trace ({longest.trace_id}) =====")
    print(
        f"span_count={fetched.data.span_count} returned={fetched.total} "
        f"truncated={fetched.truncated} root={fetched.data.root_span_id}"
    )
    for note in fetched.notes:
        print(f"note: {note}")
    _print_spans(fetched.data.trace_id, fetched.data.spans)

    guilty = max(fetched.data.spans, key=lambda span: span.self_time_ms)
    print(
        "guilty span by self-time: "
        f"service={guilty.service} name={guilty.name!r} "
        f"duration_ms={guilty.duration_ms} self_time_ms={guilty.self_time_ms} "
        f"http={guilty.http_status_code}"
    )
    print()


def _errors_step(now: datetime) -> None:
    start = now - timedelta(minutes=WINDOW_MINUTES)
    search = find_traces(
        "payments",
        min_duration_ms=0,
        status="error",
        start=start,
        end=now,
        limit=10,
    )
    _print_traces(search)
    if not search.data.traces:
        return

    first = search.data.traces[0]
    fetched = get_trace(first.trace_id)
    print(f"===== get_trace (error trace {first.trace_id}) =====")
    print(
        f"span_count={fetched.data.span_count} returned={fetched.total} "
        f"truncated={fetched.truncated} root={fetched.data.root_span_id}"
    )
    for note in fetched.notes:
        print(f"note: {note}")
    _print_spans(fetched.data.trace_id, fetched.data.spans)
    bad = [span for span in fetched.data.spans if (span.http_status_code or 0) >= 500]
    print(f"spans carrying a 5xx http status: {len(bad)}")
    print()


def _faults_step() -> None:
    for service in SERVICES:
        _show(f"get_faults ({service})", get_faults(service))


def _probe_step() -> None:
    for service in SERVICES:
        _show(f"probe_service ({service})", probe_service(service))


def _code_step() -> None:
    _show(
        'read_code ("agent/tools/trace_detail.py", 1, 20)',
        read_code("agent/tools/trace_detail.py", 1, 20),
    )
    print("===== read_code escape attempts =====")
    for path in ESCAPE_ATTEMPTS:
        try:
            read_code(path)
        except ToolError as exc:
            print(f"read_code({path!r}) -> ToolError: {exc}")
        else:
            print(f"read_code({path!r}) -> NO ERROR (sandbox failed)")
    print()


def _parse_steps(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="live_check_tempo_services.py",
        description="Run the M5.10 Tempo + service tools against the live stack.",
    )
    parser.add_argument(
        "steps",
        nargs="*",
        choices=STEPS,
        help=f"steps to run (default: all of {', '.join(STEPS)})",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_steps(argv)
    _configure_logging()
    steps = tuple(args.steps) or STEPS
    now = datetime.now(UTC)

    if "trace" in steps:
        _trace_step(now)
    if "errors" in steps:
        _errors_step(now)
    if "faults" in steps:
        _faults_step()
    if "probe" in steps:
        _probe_step()
    if "code" in steps:
        _code_step()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
