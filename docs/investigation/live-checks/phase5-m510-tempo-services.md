# Live check B — Tempo + service tools, and Phase 5 acceptance (M5.10)

**Date:** 2026-12-05
**Repo state:** `c60fa69` (M5.9) + this note and `scripts/live_check_tempo_services.py`
**Stack:** `docker compose up -d` (services, Prometheus, Loki, Tempo, Grafana, Alertmanager, Alloy)

**Drills used for the evidence** (all run from the repo root):

1. `python -m faults.run run slow_endpoint --no-disable` — payments delays
   `POST /payments/process` by 3 s, all requests still 200.
2. `python -m faults.run run random_500s --no-disable` — 30% of payments
   `/payments/process` calls return 500.
3. `python -m faults.run enable bad_deploy` — runtime switch (no boot marker):
   every payments application route answers 500.
4. `docker compose stop payments` — nothing listens on `:8002`, so the probe
   reads `000`.

Faults were turned off (and payments restarted) after each capture; the stack
ended clean.

**Acceptance:** `find_traces`, `get_trace`, `probe_service`, `get_faults`, and
`read_code` all returned real data from the running stack (no mocks) — including
a drill trace whose guilty span is named **by self-time**, all three probe
categories (`404`, `500`, `000`), an active-switch listing, and three sandbox
escape attempts that raised. Every call emitted exactly one `tool_call`
structlog line.

## What ran

| Tool | Call | Live result |
|---|---|---|
| `find_traces` | payments, `duration > 1000ms`, 10-min window | 4 slow traces, 6.1–6.3 s each |
| `get_trace` | longest slow trace `60470c84…` | 17 spans; payments server span self-time 3 151.938 ms |
| `find_traces` | payments, `status="error"`, same window | 10 error traces (limit hit), 6–180 ms |
| `get_trace` | error trace `ac966c55…` | 11 spans; gateway 502 → orders 502 → payments 500 |
| `get_faults` | payments while `slow_endpoint` on | 1 active switch with `seconds=3` |
| `probe_service` | all three services, healthy | `404` / `app_alive` for each |
| `probe_service` | payments under `bad_deploy` | `500` / `process_broken` |
| `probe_service` | payments stopped | `000` / `unreachable`, `Connection refused` |
| `read_code` | `agent/tools/trace_detail.py` lines 1–20 | 20 lines of the real file (558 total) |
| `read_code` | 3 escape attempts | all raised `ToolError` |

## Evidence

### 1. `find_traces` — slow drill traces

Query built with the dotted attribute (never `service_name`):

```text
{ resource.service.name = "payments" && duration > 1000ms }
window=2026-12-05T07:15:20..07:25:20  limit=20  total=4  truncated=false
```

```text
e11f2e6a49d3a93ae92aca9e668e57e0   6209ms root=gateway/GET /orders start=07:24:57.885
60470c8469278f73b654867972c6abf0   6251ms root=gateway/GET /orders start=07:24:51.131
2e72cc1e7d18302e921d40b286d896c7   6148ms root=gateway/GET /orders start=07:24:44.481
5d7a227aaba0a55deabe482e2142ab4c   6232ms root=gateway/GET /orders start=07:24:37.746
```

All four started after the drill began, so none is stale. Each trace is ~6.2 s
because one `GET /orders` makes **two** payments calls, each delayed 3 s.

### 2. `get_trace` — the guilty span is decided by self-time

`get_trace("60470c8469278f73b654867972c6abf0")`: 17 spans, `truncated=false`
(cap is 100), 3 152 ms payments span. Span table (depth, duration, self-time):

```text
depth service    duration_ms self_time_ms  http name
    0 gateway       6251.430        1.892   200 GET /orders
    1 gateway       6249.493        0.803   200 GET
    2 orders        6248.690        2.959   200 GET /orders
    3 orders        3153.021        0.994   200 POST
    4 payments      3152.027     3151.938   200 POST /payments/process
    5 payments         0.039        0.039       POST /payments/process http receive
    5 payments         0.038        0.038   200 POST /payments/process http send
    5 payments         0.012        0.012       POST /payments/process http send
    3 orders        3092.647        0.718   200 POST
    4 payments      3091.929     3091.840   200 POST /payments/process
    5 payments         0.028        0.028       POST /payments/process http receive
    5 payments         0.044        0.044   200 POST /payments/process http send
    5 payments         0.017        0.017       POST /payments/process http send
    3 orders           0.048        0.048   200 GET /orders http send
    3 orders           0.016        0.016       GET /orders http send
    1 gateway          0.031        0.031   200 GET /orders http send
    1 gateway          0.014        0.014       GET /orders http send

guilty span by self-time: service=payments name='POST /payments/process'
                          duration_ms=3152.027 self_time_ms=3151.938 http=200
```

The readings that matter:

- payments' server span spends **3 151.938 ms of its own** — 99.99% of its
  duration, because it has no children.
- The orders client span above it is 3 153 ms long, but its self-time is only
  0.994 ms — it is waiting on the child, so it is a relay, not the cause.
- The same pattern repeats for the second payments call (3 091.840 ms self).
- The gateway span is 6.25 s but 1.892 ms of its own — the whole delay comes
  from below it.

This is exactly the `slow_endpoint` decision rule: guilty self-time ≈ whole
duration → slow itself; relay self-time ≈ 1–3 ms → not the cause.

### 3. `find_traces(status="error")` — error search works live

```text
{ resource.service.name = "payments" && duration > 0ms && status = error }
total=10 truncated=true limit=10
note: returned the full limit of 10 traces; Tempo reports no total match
      count, so more may exist — narrow the window, raise min_duration_ms,
      or raise limit (cap 100)
```

The 10 hits are 6–180 ms `GET /orders` traces rooted at the gateway. Fetching
`ac966c55c86a556c1d6f69d8aac0ad23` shows the failure chain:

```text
    0 gateway          7.559        1.906   502 GET /orders
    2 orders           4.524        2.329   502 GET /orders
    3 orders           2.146        1.004   500 POST
    4 payments         1.142        1.097   500 POST /payments/process
spans carrying a 5xx http status: 8
```

The deepest span (payments) carries the original 500; the relays carry the 502
that resulted from it. No self-time anomaly here — the fault answers fast, so
the way to read this trace is the `http.status_code` column.

### 4. `probe_service` — all three categories observed live

| State | payments result | Category | Note |
|---|---|---|---|
| healthy | `404`, 9.7 ms | `app_alive` | app logic answered, container up |
| `bad_deploy` on | `500`, 8.5 ms | `process_broken` | process answered but is broken |
| container stopped | `0` (`000`), 6.4 ms, `ConnectError: [Errno 111] Connection refused` | `unreachable` | nothing listening |
| restarted | `404`, 9.7 ms | `app_alive` | recovered |

Gateway and orders stayed `404` during the payments-only fault, so the probe is
per-service and does not leak state. The probe hit
`/payments/payment-999`, never `/healthz` or `/metrics` — those are
fault-exempt and would have lied under `bad_deploy`.

### 5. `get_faults` — active switch listing

While `slow_endpoint` was on, payments returned:

```json
{"service": "payments", "url": "http://localhost:8002/faults",
 "faults": [{"fault": "slow_endpoint", "enabled": true, "params": {"seconds": 3}}],
 "notes": ["1 active fault switch(es): slow_endpoint"]}
```

Gateway and orders returned `total=0` with the "no fault-framework switches are
active" note. After the drills, every service listed zero switches again. The
`/faults` route answered even while `slow_endpoint` delayed application traffic,
as the framework promises.

### 6. `read_code` — real range, sandbox holds

`read_code("agent/tools/trace_detail.py", 1, 20)` returned lines 1–20 of the
real 558-line module (`truncated=false`, `redacted=false`), including the
docstring that defines self-time.

Three escape attempts all raised, and each still logged a `tool_call` line with
`result_size=0`:

```text
read_code('../../../etc/passwd') -> ToolError: path traversal ('..') is not allowed
read_code('/etc/passwd')         -> ToolError: absolute paths are not allowed; use a repo-relative path
read_code('agent\\loop.py')      -> ToolError: use forward slashes; backslash paths are not allowed
```

### 7. One `tool_call` line per call

Representative lines from this run:

```json
{"tool": "find_traces", "args": {"service": "payments", "min_duration_ms": 1000, "start": "...", "end": "...", "limit": 20}, "duration_ms": 144.067, "result_size": 4, "truncated": false, "event": "tool_call"}
{"tool": "get_trace", "args": {"trace_id": "60470c8469278f73b654867972c6abf0"}, "duration_ms": 20.79, "result_size": 17, "truncated": false, "event": "tool_call"}
{"tool": "probe_service", "args": {"service": "payments"}, "duration_ms": 8.662, "result_size": 1, "truncated": false, "event": "tool_call"}
{"tool": "read_code", "args": {"path": "../../../etc/passwd"}, "duration_ms": 0.06, "result_size": 0, "truncated": false, "error": "path traversal ('..') is not allowed", "event": "tool_call"}
```

Failed calls log too, which matters for Phase 7's "lookups to conclusion"
metric: a rejected escape attempt is a call, and it must not disappear.

## Sharp edges found

1. **`truncated` means "filled the limit", not "more exist".** The error search
   returned exactly 10 hits with `limit=10`, so `find_traces` set
   `truncated=true` and added the "more may exist" note. Tempo reports no total,
   so the tool cannot tell 10-of-10 from 10-of-50. That is the honest choice,
   but the agent should not read it as proof of extra traces.
2. **A trace's root is not the queried service.** `find_traces("payments")`
   matched traces rooted at `gateway/GET /orders`, because the filter matches
   *any* span's resource. Root service is where the request entered, not the
   suspect. The suspect comes from self-time or status, not from the root name.
3. **One `GET /orders` makes two payments calls.** The orders span is 6.25 s and
   has two ~3.1 s children in sequence — a single caller can hide two slow
   calls. A total-duration read would blame orders; self-time splits it.
4. **`000` conflates "refused" and "timed out".** A stopped container gives
   `000` in ~6 ms with `Connection refused`. A hung service would also give
   `000`, but only after the probe's 5 s timeout. Both are `unreachable` with
   status `0`; read `elapsed_ms` and `error` to tell them apart, and follow up
   with `get_faults` (a `dependency_timeout` switch would still answer).
5. **Runtime `bad_deploy` gives the probe category but no deploy marker.**
   `POST /faults` produced the 500 and `process_broken`, but the marker exists
   only when the process boots with `FAULT_BAD_DEPLOY=true` (M4.2). A probe-500
   plus an empty marker list is still "broken", just not "deploy-correlated".
6. **The error search window can be full of fast traces.** The errors were
   6–180 ms, so `min_duration_ms=0` is the right floor; a duration floor tuned
   for latency drills silently excludes error traces.

## Phase 5 acceptance

Phase 5 delivered 11 read-only tools in `agent/tools/`, each returning typed
data plus a `ToolResult` envelope (`total`, `truncated`, `notes`), passing a
central redaction pass, and logging one `tool_call` line per call.

| Milestone | Tool(s) | Contract evidence |
|---|---|---|
| M5.1 | foundation, `list_alerts` | `tests/test_tool_base.py`, `tests/test_list_alerts.py`, live A §1, §7 |
| M5.2 | `check_up`, `get_memory` | `tests/test_check_up.py`, `tests/test_get_memory.py`, live A §2, §4 |
| M5.3 | `query_metrics` | `tests/test_query_metrics.py`, live A §3 |
| M5.4 | `search_logs` | `tests/test_search_logs.py`, live A §5 |
| M5.5 | `find_traces` | `tests/test_find_traces.py`, live B §1, §3 |
| M5.6 | `get_trace` | `tests/test_get_trace.py`, live B §2 |
| M5.7 | `find_deploy_markers`, `probe_service`, `get_faults` | `tests/test_find_deploy_markers.py`, `tests/test_probe_service.py`, `tests/test_get_faults.py`, live A §6, live B §4–§5 |
| M5.8 | `read_code` | `tests/test_read_code.py`, live B §6 |
| M5.9 | live check A | `phase5-m59-prometheus-loki.md` |
| M5.10 | live check B + acceptance | this note |

Acceptance criteria, all met:

- every tool returns its typed payload with an explicit truncation/absence
  story (no silent trimming);
- no third-party dependencies were added (`httpx` and `structlog` were already
  pinned);
- the whole suite is green: **313 passed** in 14.67 s, `ruff check .` clean;
- every live tool call (including rejected sandbox escapes) emitted exactly one
  `tool_call` structured line;
- the three probe categories, the self-time signature, the active-switch
  listing, and the sandbox escapes were all observed against `docker compose`,
  not fixtures.

Phase 6 can now build the raw agent loop on these tools; Phase 7 can score
"lookups to conclusion" directly from the `tool_call` log.

## Reproduce

```bash
docker compose up -d

# slow-trace / self-time evidence
.venv/bin/python -m faults.run run slow_endpoint --no-disable
sleep 12
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py trace faults
.venv/bin/python -m faults.run disable slow_endpoint

# error-search evidence
.venv/bin/python -m faults.run run random_500s --no-disable
sleep 14
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py errors
.venv/bin/python -m faults.run disable random_500s

# probe categories
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py probe   # 404
.venv/bin/python -m faults.run enable bad_deploy
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py probe   # 500
.venv/bin/python -m faults.run disable bad_deploy
docker compose stop payments
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py probe   # 000
docker compose start payments

# sandbox
PYTHONPATH=. .venv/bin/python scripts/live_check_tempo_services.py code
```
