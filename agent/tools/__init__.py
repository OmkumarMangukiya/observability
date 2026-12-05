"""Read-only observability tools for the agent (Phase 5)."""

from agent.tools.alerts import Alert, AlertBoard, list_alerts
from agent.tools.availability import AvailabilityReport, TargetState, check_up
from agent.tools.base import ToolError, ToolResult
from agent.tools.code_reader import CodeLine, CodeRead, read_code
from agent.tools.deploys import DeployMarker, DeploySearch, find_deploy_markers
from agent.tools.fault_switches import FaultReport, FaultState, get_faults
from agent.tools.http import JsonApiClient, loki_client, prometheus_client, tempo_client
from agent.tools.logs import LogLine, LogSearch, search_logs
from agent.tools.memory import MemoryReport, MemorySample, MemorySeries, get_memory
from agent.tools.metrics import (
    MetricSample,
    MetricSeries,
    MetricTable,
    query_metrics,
)
from agent.tools.probes import ProbeResult, probe_service
from agent.tools.redaction import REDACTED, redact
from agent.tools.services import SERVICE_ENDPOINTS, ServiceEndpoint, endpoint_for
from agent.tools.trace_detail import Trace, TraceSpan, get_trace
from agent.tools.traces import TraceRef, TraceSearch, find_traces

__all__ = [
    "REDACTED",
    "SERVICE_ENDPOINTS",
    "Alert",
    "AlertBoard",
    "AvailabilityReport",
    "CodeLine",
    "CodeRead",
    "DeployMarker",
    "DeploySearch",
    "FaultReport",
    "FaultState",
    "JsonApiClient",
    "LogLine",
    "LogSearch",
    "MemoryReport",
    "MemorySample",
    "MemorySeries",
    "MetricSample",
    "MetricSeries",
    "MetricTable",
    "ProbeResult",
    "ServiceEndpoint",
    "TargetState",
    "ToolError",
    "ToolResult",
    "Trace",
    "TraceRef",
    "TraceSearch",
    "TraceSpan",
    "check_up",
    "endpoint_for",
    "find_deploy_markers",
    "find_traces",
    "get_faults",
    "get_memory",
    "get_trace",
    "list_alerts",
    "loki_client",
    "probe_service",
    "prometheus_client",
    "query_metrics",
    "read_code",
    "redact",
    "search_logs",
    "tempo_client",
]
