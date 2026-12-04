"""Read-only observability tools for the agent (Phase 5)."""

from agent.tools.alerts import Alert, AlertBoard, list_alerts
from agent.tools.availability import AvailabilityReport, TargetState, check_up
from agent.tools.base import ToolError, ToolResult
from agent.tools.http import JsonApiClient, loki_client, prometheus_client, tempo_client
from agent.tools.logs import LogLine, LogSearch, search_logs
from agent.tools.memory import MemoryReport, MemorySample, MemorySeries, get_memory
from agent.tools.metrics import (
    MetricSample,
    MetricSeries,
    MetricTable,
    query_metrics,
)
from agent.tools.redaction import REDACTED, redact
from agent.tools.trace_detail import Trace, TraceSpan, get_trace
from agent.tools.traces import TraceRef, TraceSearch, find_traces

__all__ = [
    "REDACTED",
    "Alert",
    "AlertBoard",
    "AvailabilityReport",
    "JsonApiClient",
    "LogLine",
    "LogSearch",
    "MemoryReport",
    "MemorySample",
    "MemorySeries",
    "MetricSample",
    "MetricSeries",
    "MetricTable",
    "TargetState",
    "ToolError",
    "ToolResult",
    "Trace",
    "TraceRef",
    "TraceSearch",
    "TraceSpan",
    "check_up",
    "find_traces",
    "get_memory",
    "get_trace",
    "list_alerts",
    "loki_client",
    "prometheus_client",
    "query_metrics",
    "redact",
    "search_logs",
    "tempo_client",
]
