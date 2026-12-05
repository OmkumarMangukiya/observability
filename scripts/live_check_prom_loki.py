"""Live check A (M5.9): call the Prometheus + Loki tools against the running stack.

Run from the repo root with the stack up:

    PYTHONPATH=. .venv/bin/python scripts/live_check_prom_loki.py

Each tool emits exactly one ``tool_call`` structlog line; the JSON payloads are
printed between them so the evidence can be pasted into the M5.9 note. This is
a verification harness, not production code.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from agent.tools import (
    check_up,
    find_deploy_markers,
    get_memory,
    list_alerts,
    query_metrics,
    search_logs,
)
from agent.tools.base import ToolResult

FIVE_XX_RATIO = """
sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m]))
/
sum by (service_name) (rate(http_server_requests_total[5m]))
"""

PAYMENTS_FIVE_XX_BY_ROUTE = """
sum by (http_route) (
  rate(http_server_requests_total{service_name="payments", http_response_status_code=~"5.."}[5m])
)
"""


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


def main() -> int:
    _configure_logging()
    now = datetime.now(UTC)
    window_start = now - timedelta(minutes=15)
    metric_start = now - timedelta(minutes=10)

    _show("list_alerts", list_alerts(now=now))
    _show("check_up", check_up())
    _show("query_metrics (instant 5xx ratio)", query_metrics(FIVE_XX_RATIO))
    _show(
        "query_metrics (range payments 5xx by route)",
        query_metrics(
            PAYMENTS_FIVE_XX_BY_ROUTE,
            start=metric_start,
            end=now,
            step="30s",
        ),
    )
    _show("get_memory (payments)", get_memory("payments", metric_start, now, step="30s"))
    _show(
        "search_logs (payments fault_injected)",
        search_logs(
            '{service_name="payments"} | json | event="fault_injected"',
            window_start,
            now,
            limit=5,
        ),
    )
    _show(
        "find_deploy_markers (payments)",
        find_deploy_markers("payments", window_start, now=now),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
