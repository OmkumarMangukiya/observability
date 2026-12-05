# Live check A — Prometheus + Loki tools (M5.9)

**Date:** 2026-12-05
**Repo state:** `7b33a77` (M5.8) + this note and `scripts/live_check_prom_loki.py`
**Stack:** `docker compose up -d` (services, Prometheus, Loki, Tempo, Grafana, Alertmanager, Alloy)

**Drill used for the evidence:** `random_500s` on payments (`rate=0.3`), run with
`python -m faults.run run random_500s --no-disable --wait-alert`, then turned off
after the captures. The fault was left on while every tool ran, so the alert and
log evidence is real and simultaneous.

**Acceptance:** all six tools returned data from the running stack (no mocks),
each call emitted exactly one `tool_call` structlog line (7 calls / 7 lines),
and this note is the verification record.

## What ran

| Tool | Call | Live result |
|---|---|---|
| `list_alerts` | no arguments | 3 firing `HighErrorRate` alerts (payments, orders, gateway) |
| `check_up` | no arguments | 3/3 targets up, none down |
| `query_metrics` | instant 5xx ratio by `service_name` | payments 0.333, orders 0.617, gateway 0.513 |
| `query_metrics` | range, payments 5xx by `http_route` | one series `POST /payments/process`, 4 samples |
| `get_memory` | `payments`, 10-minute range, 30s step | 1 subject series + 2 relay series, depth ~68–69 MiB |
| `search_logs` | payments, `event="fault_injected"`, limit 5 | 5 of 23 lines, `truncated=true` |
| `find_deploy_markers` | payments, 15-minute window | 0 markers + the "not observable" note |

## Evidence

### 1. Alert board — `list_alerts`

The board correctly reports firing state (not pending), maps
`service_name` to services, and derives the investigation window from the
earliest `activeAt` minus 10 minutes (`07:08:55` → window starts `06:58:55`).

```json
{
  "alerts": [
    {"alertname": "HighErrorRate", "state": "firing", "services": ["payments"],
     "labels": {"service_name": "payments", "severity": "warning"},
     "value": "3.333333333333333e-01",
     "active_at": "2026-12-05T07:08:55.083442+00:00"},
    {"alertname": "HighErrorRate", "state": "firing", "services": ["orders"],
     "labels": {"service_name": "orders", "severity": "warning"},
     "value": "6.172130647403589e-01"},
    {"alertname": "HighErrorRate", "state": "firing", "services": ["gateway"],
     "labels": {"service_name": "gateway", "severity": "warning"},
     "value": "5.128205128205128e-01"}
  ],
  "window_start": "2026-12-05T06:58:55.083442+00:00",
  "window_end": "2026-12-05T07:10:49.858569+00:00"
}
```

The three-service spread is the expected relay pattern: payments is the deepest
and has the lowest ratio; orders and gateway amplify it.

### 2. Availability — `check_up`

```json
{"down": [],
 "targets": [{"job": "gateway", "instance": "gateway:8000", "up": true},
             {"job": "orders", "instance": "orders:8001", "up": true},
             {"job": "payments", "instance": "payments:8002", "up": true}],
 "notes": ["all 3 scrape targets are up"]}
```

### 3. Metric table — `query_metrics` (instant)

```json
{"mode": "instant",
 "series": [
   {"labels": {"service_name": "orders"},   "samples": [{"value": 0.6172937508252828}]},
   {"labels": {"service_name": "gateway"},  "samples": [{"value": 0.5128205128205129}]},
   {"labels": {"service_name": "payments"}, "samples": [{"value": 0.3333333333333333}]}
 ]}
```

`query_metrics` (range, `sum by (http_route)` over payments 5xx):

```json
{"mode": "range", "step": "30s",
 "start": "2026-12-05T07:00:49.858569+00:00",
 "end":   "2026-12-05T07:10:49.858569+00:00",
 "series": [{"labels": {"http_route": "/payments/process"},
             "samples": [
               {"timestamp": "2026-12-05T07:09:19.858000+00:00", "value": 0.06484639385575423},
               {"timestamp": "2026-12-05T07:09:49.858000+00:00", "value": 0.06810029307383708},
               {"timestamp": "2026-12-05T07:10:19.858000+00:00", "value": 0.07249199203182655},
               {"timestamp": "2026-12-05T07:10:49.858000+00:00", "value": 0.07097229810243798}
             ]}]}
```

This confirms M4.7's route-label fix live: injected 5xx land on the real route
`/payments/process`, not `unmatched`.

### 4. Memory — `get_memory` (payments)

Three series returned: the payments subject plus gateway and orders as relays.
Samples (RSS bytes) straddle the 10-minute request but only start at `07:07:49`
(the stack had just booted):

```text
payments:8002  68,296,704 -> 69,345,280 -> 68,304,896   (flat, no staircase)
orders:8001    69,533,696 -> 70,975,488                 (flat)
gateway:8000   69,922,816 -> 71,102,464                 (flat)
```

The subject/relay split is real; no memory leak was in play, which is the
correct "flat" reading.

### 5. Log search — `search_logs`

`{service_name="payments"} | json | event="fault_injected"`, limit 5:

```json
{"limit": 5, "total_lines": 23, "truncated": true,
 "notes": ["showing 5 of 23 matching lines (Loki newest-first); narrow the query or raise limit (cap 1000)"],
 "lines": [
   {"fields": {"event": "fault_injected", "fault": "random_500s", "rate": 0.3,
               "path": "/payments/process", "service": "payments",
               "trace_id": "e18cc22fc7fbfc268873af46ebbc0391",
               "span_id": "470ed69f72651fd1"}}]}
```

Five real lines, JSON fields parsed, `trace_id` intact for the M5.10 trace
fetch, and truncation stated as "5 of 23" rather than silently trimmed.

### 6. Deploy markers — `find_deploy_markers`

`{service_name="payments"} | json | event="deploy"` over 15 minutes:

```json
{"markers": [], "total_lines": 0,
 "notes": [
   "no deploy markers in this window; deploys are NOT observable in this stack (only a process booted with FAULT_BAD_DEPLOY=true writes one) — this does not mean no deploy happened",
   "no lines matched; Loki ingestion can lag seconds to minutes — re-query once before concluding the service logged nothing"
 ]}
```

An empty result is honest: absence is stated as "not observable", never "no
deploy happened".

### 7. One `tool_call` line per call

7 calls produced 7 lines, for example:

```json
{"tool": "list_alerts", "args": {"now": "2026-12-05T07:10:49.858569+00:00"}, "duration_ms": 64.541, "result_size": 3, "truncated": false, "event": "tool_call", "timestamp": "2026-12-05T07:10:49.923139Z", "level": "info"}
{"tool": "search_logs", "args": {"logql": "...", "start": "...", "end": "...", "limit": 5}, "duration_ms": 39.149, "result_size": 5, "truncated": true, "event": "tool_call", "timestamp": "2026-12-05T07:10:50.008523Z", "level": "info"}
{"tool": "find_deploy_markers", "args": {"service": "payments", "since": "...", "now": "..."}, "duration_ms": 13.584, "result_size": 0, "truncated": false, "event": "tool_call", "timestamp": "2026-12-05T07:10:50.022701Z", "level": "info"}
```

## Sharp edges found

1. **A range table's `start` is the requested bound, not the data coverage.**
   The payments 5xx-by-route query asked for a 10-minute window but returned
   only 4 samples starting at `07:09:19`, because the `5xx`-filtered series did
   not exist before the first failed request. This is correct under M5.3's
   "absent series = never existed", but an agent that reads `start` as "data
   begins here" will misread the window. Read `samples[0].timestamp`.
2. **`get_memory` has the same partial-coverage shape and no note for it.**
   The requested 10-minute range returned samples starting `07:07:49` (stack
   boot); the tool notes missing/NaN values but does not say "data begins after
   the requested start". Consider a partial-coverage note in a later milestone.
3. **`check_up` all-up is not "healthy".** All 3 targets were up while 33–62%
   of requests were failing. Availability and error rate are independent
   signals; never stop at `up == 1`.
4. **`find_deploy_markers` empty adds two notes.** The second is the shared
   log-search ingestion-lag note, which is accurate but also fires for
   non-deploy searches; a future reader should not treat it as deploy-specific.
5. **Alert labels carry no `job`/`instance` for `HighErrorRate`.** Mapping came
   entirely from `service_name`; the `check_up` path is the one that carries
   `job`/`instance`. This matches the M4.4 finding and the M5.1 mapping order.
6. **The fault-injected log line is the most reliable trace-id source while the
   fault is fresh.** Loki showed `fault_injected` immediately, while Tempo's
   search index lags (~11 s). M5.10 should use these `trace_id` values.

## Reproduce

```bash
docker compose up -d
.venv/bin/python -m faults.run run random_500s --no-disable --wait-alert
PYTHONPATH=. .venv/bin/python scripts/live_check_prom_loki.py
.venv/bin/python -m faults.run disable random_500s
```
