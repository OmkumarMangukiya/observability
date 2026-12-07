# Agent requirements — the Phase 5 contract

This is the spec the agent's tools (Phase 5) must satisfy, written from the
M4.2–M4.4 drills. Every decision rule below was proven live on 2026-12-02;
the evidence sits in the four playbooks
(`playbooks/errors.md`, `latency.md`, `resources.md`, `availability.md`)
and the executed queries (`queries.md`, Q1–Q22). A tool builder needs this
file plus those citations — **never a re-run of the drills.**

The method (the seven-step order, stop conditions) lives in `README.md`.
This file adds what the *agent* needs on top of it: how it gets woken, a
decision rule per scenario, one contract per tool with its sharp edges baked
in, the guardrails, a results table, and the gaps.

**Honesty rule, inherited:** nothing here claims a result the worksheets
don't show. Where the drills exposed a broken lookup (Tempo `status`
search — re-verified and closed in M4.6) or a missing signal (memory
alert), it is written as a gap and the contract works around it.

## How the agent is woken

The entry point is **Prometheus `GET /api/v1/alerts`**, not the webhook
delivery. Three reasons, all observed:

1. **The delivered payload under-reports scope.** Alertmanager grouped three
   firing alerts into one delivered line naming payments in one run, and
   delivered one notification per service in another (Q2, W1 vs W2). The
   agent cannot learn "which services are affected" from a payload.
2. **`ServiceDown` carries no `service_name` label** — only
   `job="payments"`, `instance="payments:8002"` (availability.md step 1). An
   alert reader that filters by `service_name` sees only the relay
   warnings and misses the one critical alert naming the dead service.
3. **Webhook-receiver logs are not in Loki** (Q2 sharp edge) — delivered
   payloads are only readable via `docker compose logs webhook-receiver`,
   which is not an agent tool. That's fine: Prometheus holds the same
   state plus `activeAt` and the live value.

From the alert list the agent sets its window: **`activeAt` − 10 minutes →
now** (the 5-minute rate window means trouble starts before the alert can
say so).

One alert-shape fact to encode, not assume: one payments fault fires the
alert on **all three services at once** (Q1, W1/W2/L1) — the API returns an
array and all of it must be read. And `state: "pending"` is not firing: the
`memory_leak` drill held `HighLatencyP99` pending for ~5 minutes without
ever firing (resources.md step 1).

## The investigation order (agent-shaped)

The human order in `README.md` transfers as-is, with three agent-specific
additions the drills forced:

| Step | Question | Agent lookups (in order) |
|---|---|---|
| 1 Alert | What fired, on what, since when? | `list_alerts()` — read **all** rows, map `job`/`instance` → service |
| 2 Scope | One or many? Partial or total? Ongoing? | `check_up()` **first**, then 5xx ratio, request rate, p99 per service (`query_metrics`) |
| 3 Service | Origin, not relay? | chain-read the step-2 results; confirm direction with `*_call_failed` in logs |
| 4 Route | Which endpoint? | route×status split (errors) or p99 by route (latency) on the suspect |
| 5 Trace | Which span is guilty? | `find_traces` by duration or by `status = error`; Loki trace-id fallback while the search index catches up (~11 s); then span self-time math |
| 6 Logs | What did it say? | `search_logs` by `trace_id`, then by event (`fault_injected`, `*_call_failed`) |
| 7 Deploy | Did something change? | `find_deploy_markers()` — absence means *not observable*, never "no deploy" |

The three additions:

1. **`check_up()` runs first in step 2.** The 5xx ratio's division silently
   drops a service with no series — a dead service vanishes from its own
   ratio and its relays look "worst" (Q22). Rank services by `up` before
   believing any ratio.
2. **The silent track exists.** No alert, or a latency alert with no error
   and no dependency story behind it → check `get_memory()` unprompted
   (resources.md: a sustained leak surfaces as latency first, and nothing
   in the alerting layer will ever point at it).
3. **Extract trace ids with code, never by eye.** Prometheus scrape traces
   outnumber real request traces ~100:1; a hand-copied id lost one hex
   char and silently found nothing (Q12 gotcha).

**Stop conditions** (from `README.md`, unchanged, restated so this file
stands alone): stop when (1) *recovered* — alert resolved and the signal
back under threshold for a full 5-minute window, with one closing query
pasted; (2) *concluded* — service, route, and cause category each backed by
one query result; (3) *contradiction* — two steps disagree; record it, say
which evidence is stronger and why; (4) *stalled* — seven steps or ~15
minutes with no narrowing: write "inconclusive" plus the gap list; (5) *not
an incident* — only 4xx with no 5xx anywhere.

## Per-scenario decision rules

Six scenarios, drilled and proven. "Lookups" counts the tool calls from
alert to a named (service, route, cause) conclusion — the metric Phase 7
should score, since the drills were human-paced and per-step wall clock
was not instrumented.

| Scenario | Woken by | First discriminating lookup | Lookups | Tools used, in order |
|---|---|---|---|---|
| `random_500s` (rate 0.3) | `HighErrorRate` on 2–3 services | 5xx ratio per service, chain-read (Q3) | ~7 | `list_alerts`, `query_metrics` ×3, `probe_service`, `search_logs`, (`get_trace`) |
| `bad_deploy` | `HighErrorRate`, upstream ratios at 1.0 | 2xx by route on the suspect: zero real-route 2xx (Q7) | ~5 | `list_alerts`, `query_metrics` ×2, `probe_service`, `find_deploy_markers`, (`get_trace`) |
| `slow_endpoint` (3 s) | `HighLatencyP99` on 2–3 services, zero 5xx | p99 ladder per service (Q16) | ~7 | `list_alerts`, `query_metrics` ×3, `find_traces`, `get_trace`, `search_logs` |
| `dependency_timeout` (30 s) | `HighLatencyP99` **and** `HighErrorRate` on the relays | `payments_call_failed` in orders' logs (Q19) | ~4 | `list_alerts`, `search_logs`, `get_trace`, `query_metrics` |
| `memory_leak` (1 MiB/req) | **nothing** (gap) — or a latency alert with no story | memory range query by `job` (Q20) | ~3 | `list_alerts` (empty), `query_metrics` (range), `search_logs` |
| `ServiceDown` (manual stop) | `ServiceDown` critical (`job`/`instance` labels) + relay warnings | `up` (Q21) | ~2 + confirmations | `list_alerts`, `check_up`, then `query_metrics`/`search_logs`/`probe_service` |

### `random_500s` — partial route-level errors

- **Symptom:** `HighErrorRate` firing on payments + both relays; the
  delivered payload names an arbitrary one of them. 200s and 502s mixed at
  the gateway.
- **Decision rule:** a **direct route split** (Q6, re-verified 2026-12-04:
  `/payments/process` carries both 200s at 0.115 req/s and 500s at 0.054
  req/s — injected 5xx keep the real route label since M4.7) + direct probe
  **404** (Q14) + no deploy marker
  (Q13) → partial, route-level fault on the deepest misbehaving service.
  `fault_injected` lines then name it verbatim with `rate=0.3` (Q12).
- **Never do:** rank by highest ratio — the origin (payments, 0.27) showed
  the *lowest* ratio; relays amplified to ~0.47 (two payments calls per
  `GET /orders`, Q3).
- **Would flip it:** probe 500 + zero real-route 2xx → `bad_deploy`.

### `bad_deploy` — total failure with a marker

- **Symptom:** same alert board as `random_500s`, but upstream ratios sit
  at exactly 1.0 and every gateway request is a 502.
- **Decision rule:** **zero 2xx on every real route** (Q7; only exempt
  control paths like `/faults` keep answering) + probe **500** (Q14) +
  deploy **marker present**, ~50 s before the first failure, with
  `git_sha` (Q13: 06:15:59.650 marker vs 06:16:49.498 onset) → a bad
  deploy of that service.
- **Would flip it:** probe 404 + 2xx flowing → `random_500s`.

### `slow_endpoint` — slow itself

- **Symptom:** `HighLatencyP99` on all three services; **zero 5xx
  anywhere** (the ratio query returns no series at all, L1 step 2);
  everything answers 200, late.
- **Decision rule:** the guilty span's **self-time equals its whole
  duration** (payments ~3.1 s, no children) while every relay span's
  self-time is ~2–3 ms (L1 step 5 span table) + **no**
  `payments_call_failed` in orders' logs (Q19 negative) + spans end
  `http.status_code=200` → slow itself, on the route the p99-by-route
  query names (Q17: `/payments/process` 4.975 s vs 0.036 s elsewhere).
- **Would flip it:** `payments_call_failed reason="timeout"` + 504s at the
  gateway → `dependency_timeout`.

### `dependency_timeout` — the caller gave up

- **Symptom:** **both** alerts fire on the relays (the 10 s timeout turns
  into 504s, so `HighErrorRate` fires too); payments itself raises no
  error alert at all — its late answer is a **400**, not 5xx (L2 step 4).
- **Decision rule:** `payments_call_failed` with `reason="timeout"` and
  `dependency="payments"` (Q19) names the guilty next hop, and the trace
  confirms with span math: the orders CLIENT span (10 s) is **shorter than
  its own child** (payments, ~30 s) — negative self-time (−19 979 ms)
  *is* the signature of a caller that walked away (L2 step 5).
- **Never do:** localize by "worst alert" — the loudest services (orders,
  gateway, ratio 1.0) are relays and the quiet one is the culprit.
- **Would flip it:** no `*_call_failed` lines and payments spans completing
  in ~3 s with 200s → `slow_endpoint`.

### `memory_leak` — the silent one

- **Symptom:** **nothing fires** (no rule watches memory — gap below).
  The only signal: one service's resident memory staircases up in
  lockstep with traffic while its relays stay flat. A sustained leak may
  surface first as a latency alert (the burst pushed p99 to 3.37 s and
  left `HighLatencyP99` *pending* ~5 min, resources.md step 1).
- **Decision rule:** memory range query **by `job` label** (Q20:
  `process_resident_memory_bytes{job=~"gateway|orders|payments"}`) shows
  payments +101 MiB in ~20 s while orders/gateway moved <0.5 MiB → leak on
  payments; the contrast *is* the localization. Flat → staircase → plateau
  is the shape; the plateau **persists after the fault is off** (teardown
  ≠ recovery — only a restart reclaims it).
- **Never do:** select by `service_name` — `process_*` metrics carry
  `job`/`instance` only; the "obvious" query returns empty silently (Q20
  sharp edge).
- **Would flip it:** relays climbing in lockstep → shared pressure, not one
  service's leak; `up == 0` → `ServiceDown`.

### `ServiceDown` — the container is gone

- **Symptom:** `ServiceDown` **critical** firing with `job`/`instance`
  labels and **no `service_name`** (availability.md step 1), plus the
  whole warning board (`HighErrorRate` + `HighLatencyP99`) on the relays
  — the latency alert is real (each failed request waits ~4 s), not noise.
- **Decision rule:** `up == 0` names the dead target (Q21) → container
  down. Confirmations, each observed: no series for the suspect in any
  application metric (Q22 — absence, not zeros); orders logs
  `payments_call_failed reason="error"` with `[Errno -2] Name or service
  not known` (stopped container = DNS name gone); the trace **ends at the
  orders CLIENT span — no payments resource exists at all** (vs
  `dependency_timeout`'s present-but-hung span); direct probe reads
  **000** (no HTTP status exists).
- **Never do:** conclude "container fine" from a fresh `up == 1` — the
  alert needs ~30 s plus a scrape cadence to flip (availability.md gotcha
  4). And don't read payload arrival order as causality order (critical
  groups deliver separately from warnings).

## Tool contracts

Refinements of the plan's section 8 sketch. Signatures are contracts
(behavior + return shape), not implementations; Python 3.11 typing per repo
convention. Ports: Prometheus `:9090`, Loki `:3100`, Tempo `:3200`,
gateway `:8000`, orders `:8001`, payments `:8002`.

### `list_alerts() -> list[Alert]`

Prometheus `GET /api/v1/alerts`. Returns **every** active alert (firing
and pending): all labels — including `job`/`instance` when `service_name`
is absent — plus `state`, `activeAt`, `value`.

- Replaces the plan's `get_alert(alert_id)`: **no alert id exists** —
  Prometheus returns the whole board; the grouping key is
  (alertname + labels). One fault fires on all three services at once, so
  the agent reads all rows (Q1).
- Must map `job`/`instance` → service for scrape alerts, or it will miss
  the only alert that names a dead service (availability.md gotcha 1).
- Derive the investigation window from `activeAt` − 10 min.
- Expose `state` verbatim; "pending" must not be treated as firing.

### `check_up() -> list[TargetState]`

Prometheus `query=up`. Returns per-target `job`, `instance`, `up`. Runs
**first** in scope, before any ratio: a dead service vanishes from its own
ratio (the division drops it) and its relays look worst (Q22). This is the
one query that names a dead service (Q21).

### `query_metrics(promql: str, *, start: datetime | None = None, end: datetime | None = None, step: str = "15s") -> MetricTable`

Prometheus `/api/v1/query` (instant, no window) or `/api/v1/query_range`
(start/end given). The five expressions the drills verified, which the
agent composes per the order above:

```promql
# 5xx ratio per service — chain-read: origin = deepest misbehaving, not loudest
sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m]))
/
sum by (service_name) (rate(http_server_requests_total[5m]))

# request rate per service — is traffic flowing?
sum by (service_name) (rate(http_server_requests_total[5m]))

# p99 per service / by route — read as bucket, never as exact latency
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds_bucket[5m])) by (le, service_name))
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds_bucket{service_name="<suspect>"}[5m])) by (le, http_route))

# route × status on the suspect — partial-vs-total via "are 2xx still flowing?"
sum by (http_route, http_response_status_code) (rate(http_server_requests_total{service_name="<suspect>"}[5m]))
```

Contract points, all observed:

- **NaN means "no samples in the window"**, never "fast" or "zero" (Q16,
  L2).
- **A missing series means the numerator never existed since process
  start** — a healthy-since-restart service *and* a dead one both vanish
  from a ratio. Disambiguate with `check_up()`: absent + `up==0` = dead;
  absent + `up==1` = no errors (Q3/Q22, resources.md gotcha 4).
- **p99 is bucket-quantized:** interpolated between bucket edges (3 s
  reads ~5), clipped to the top finite edge when real latency overflows
  (30 s reads exactly 10), NaN when empty. Exact durations live in traces
  and the `duration_ms` log field (Q16).
- **Route labels are trustworthy on faulted requests (fixed in M4.7):** the
  fault middleware resolves the route before answering, so injected 5xx carry
  the real `http_route` (Q6 re-run, 2026-12-04); only a path no route ever
  matches still reads `unmatched`. Partial-vs-total is a direct route split:
  one route with mixed 200/500 = partial, every route 5xx-only = total
  (Q6/Q7).

### `search_logs(logql: str, start: datetime, end: datetime, limit: int = 100) -> list[LogLine]`

Loki `GET /loki/api/v1/query_range`. `start`/`end` are **required
parameters** — without them Loki searches roughly the last hour and drills
bleed into each other (Q11's command shape). Always `| json` before
filtering fields. A field filter (`| key=...` / `| key!=...`) written before
any parser is rejected with the corrected query in the error, never run as a
query that silently matches nothing.

The event vocabulary the agent keys on: `request_completed` (route,
status, `duration_ms`), `fault_injected` (names the fault + params +
`trace_id`), `deploy` (`git_sha`), `payments_call_failed` /
`orders_call_failed` (`dependency=`, `reason=`, `timeout_seconds`,
`error`).

- **Ingestion lag is real:** a `request_completed` line was missing on
  first query and appeared minutes later (latency.md gotcha 6). Empty
  result at time T warrants one re-query before the agent writes "the
  service logged nothing".
- Key on `event` and `reason` fields, never on OS error strings (the
  `[Errno -2]` text is Docker-DNS-specific, availability.md gotcha 6).
- Returns line counts too (Loki's `totalPostFilterLines`) — the drills
  used them as evidence of volume.
- **JSON only, by contract:** every service logs structlog JSON. Plain-text
  lines are returned verbatim and cannot be key-redacted, so a future
  service must keep JSON logging if filters and redaction are to work.

### `find_traces(service: str, *, min_duration_ms: int, status: str | None = None, start: datetime, end: datetime) -> list[TraceRef]`

Tempo `GET /api/search` with
`q={ resource.service.name = "<service>" && duration > <X>s }`, plus
`&& status = error` when `status="error"` is passed.

- **`status = error` works** (M4.6 re-run: 13/13 drill error traces
  matched; a fresh one appeared 11 s after the request). The earlier
  "known-broken" record was search-index lag, not a defect — error spans
  always carried error status, set by the FastAPI auto-instrumentation
  and pinned by `tests/test_fault_span_status.py`. Error-trace ids from
  Loki lines (`fault_injected`, `*_call_failed`) followed by
  `get_trace` stays as the fallback for traces younger than that
  ~11 s index lag.
- **Always pass start/end.** Without bounds the search covers only a
  recent window — older traces are silently missed (M4.6: unbounded
  matched nothing from two days prior; bounded matched 20). Within the
  window, stale traces still pollute results (Q18, L2: "12 found" was
  9 stale + 3 current).
- The service attribute is `resource.service.name` — **dots**, unlike the
  `service_name` metric/log label (Q9).
- Tolerate `rootServiceName: "<root span not yet received>"` on fresh
  traces — index lag; the trace is complete via `get_trace` (Q18).

### `get_trace(trace_id: str) -> Trace`

Tempo `GET /api/traces/<id>` **with `Accept: application/json`** — without
the header Tempo returns protobuf (Q10).

- Parses **OTLP batch JSON** `{"batches": [{resource, scopeSpans}]}` —
  *not* Jaeger's `{"data": [...]}` shape; a Jaeger-shaped parser finds
  nothing (Q10, W2 gotcha 2).
- Span duration = `endTimeUnixNano − startTimeUnixNano` (nanoseconds);
  service name sits in each batch's resource attributes.
- The tool computes **self-time = duration − sum(children)** per span.
  **Negative self-time is valid and meaningful**: a child longer than
  its parent means the caller timed out and walked away (L2 step 5).
- The HTTP code lives in the `http.status_code` attribute (old semconv
  spelling); span `status` is unset on success — never use span status
  to detect a *successful* span (latency.md gotcha 7).

### `find_deploy_markers(service: str, since: datetime) -> list[DeployMarker]`

LogQL `{service_name="<service>"} | json | event="deploy"` over
`[since, now]`. Replaces the plan's `list_recent_deploys(since)`.

- **Honesty rule:** markers exist *only* for a process booted with
  `FAULT_BAD_DEPLOY=true` (Q13, W2). A normal restart, a `docker compose
  stop`, and every runtime fault write nothing. So an empty result means
  **"deploys are not observable in this stack"** — the report must say
  that, never "no deploy happened" (Q13, W1; availability.md step 7).
- When a marker exists, correlate by timestamp: marker ~50 s before the
  first failing request + same service = "a bad deploy of `<git_sha>`
  started this" (Q13, W2).

### `get_memory(service: str, start: datetime, end: datetime, step: str = "15s") -> list[MemorySample]`

Prometheus range query
`process_resident_memory_bytes{job="<service>"}`.

- **Selects by `job`, never `service_name`** — `process_*` metrics carry
  the scrape labels `job`/`instance`; the `service_name` selector returns
  `{"result":[]}` silently (Q20 sharp edge).
- Run as **one range query spanning the window** and read the shape:
  flat → staircase → plateau, with the relays queried in the same call
  (`job=~"gateway|orders|payments"`) — the one-vs-flat contrast is the
  localization (Q20).
- **Capped like `query_metrics`:** at most 50 series and 40 samples per
  series. Over the cap the call raises with narrowing advice (shorter
  window or bigger step) instead of trimming, because a trimmed
  staircase would misread as a plateau.

### `probe_service(service: str) -> ProbeResult`

Direct HTTP GET to the service's probe route with a timeout —
payments: `GET localhost:8002/payments/payment-999`. Returns status code
(or `000` = no HTTP response) + elapsed.

- The status code is a category: **404** = app logic alive (partial
  fault), **500** = process broken (bad deploy) (Q14, availability.md).
- **000** happens two ways, and the category separates them:
  - `timeout` — no response inside the probe timeout (5 s default): the
    service is hung or slow, **not necessarily down**.
  - `unreachable` — the connection itself failed (e.g. refused): nobody
    home (container down).
- **Never probe `/healthz` or `/metrics`** — both are exempt from faults,
  so they only prove the container is up, not that the app works (Q14).

### `get_faults(service: str) -> list[FaultState]`

`GET http://localhost:<port>/faults` on the service. Names any active
fault-framework switch (drills) — in a real incident an active switch
means a config or test leak, which is itself a finding. `/faults` is never
faulted, so this call always works.

### `read_code(path: str, start_line: int = 1, end_line: int | None = None) -> str`

Unchanged from the plan's section 8. **Not exercised by any Phase 4
drill** — cause categories all came from logs and traces. Phase 5
implements it as a plain file read; the drills impose no contract on it
beyond existence — but the sandbox in the next section does apply to it.

## Guardrails & sandbox

Unlike the sections above, none of this was exercised by a drill — these
are forward contracts for Phase 5 (the tools) and Phase 6 (the loop),
written from the plan's guardrails note. Contracts, not implementations:
each says *what must be guaranteed*, leaving the how to the builder.

### Output truncation — every tool caps what it returns

The model's context is a budget; a tool that returns 10 000 lines is a
self-inflicted outage. One rule above all: **truncation is stated in the
output, never silent** — a silently trimmed table becomes false evidence,
because the model will cite the trimmed numbers as if they were complete.

- **`search_logs`:** `limit` stays a parameter (default 100, hard cap
  1 000). The return shape keeps Loki's `totalPostFilterLines`, so the
  model sees "100 of 8 000" and narrows the query instead of believing it
  got everything.
- **`query_metrics`:** the `MetricTable` carries a size cap — roughly
  50 series × 40 samples (a 10-minute window at the default `step="15s"`)
  is the ceiling. Over the cap, the tool returns an error telling the
  model to narrow (fewer label splits, bigger step, shorter window) —
  never a silent trim of rows or columns.
- **`get_trace`:** cap at ~100 spans (drill traces held single-digit
  span counts, so this is pure safety headroom) and truncate any single
  span attribute
  longer than ~2 KB. Over the cap, return the root span plus the longest
  children and say what was dropped.

### `read_code` sandbox

- The path is resolved against the agent's repo root (the project
  directory, a Linux/WSL path per repo convention). A resolved path that
  escapes it — `..`, an absolute path, a symlink pointing out — is an
  **error**, not a best-effort read.
- Every tool in this file is read-only (the plan's "read-only tools"
  line). `read_code` is the only tool that touches the filesystem, so
  it's where the rule bites; the HTTP tools are read-only by construction.

### Secret redaction

Every tool output passes a redaction pass **before it reaches the model**:
values whose key looks like a secret (`*TOKEN*`, `*KEY*`, `*PASSWORD*`,
`*SECRET*`, `.env` values) become `[REDACTED]`. `search_logs` is the likely
leak path — apps log their config — and a `read_code` of `.env` must come
back redacted (`*.env.example` is fine; it holds placeholders only).
This is a tool-layer pass, not a prompt-layer hope.

### Log every tool call

One structured log line per call, same structlog JSON shape as the
services: tool name, arguments, duration, result size, truncated flag.
Two uses: debugging a wrong conclusion after the fact, and Phase 7
scoring — the "lookups to conclusion" metric in the results table below
is literally this log, counted.

### Step and token budget

The Phase 6 loop gets a hard budget per investigation:

- **~20 tool calls.** The drills concluded in 2–7 (results table below);
  20 is generous headroom, and the stop conditions cut it off first in
  any sane run.
- **A token ceiling for the whole conversation**, dominated by the
  truncated tool outputs above — that's why the caps exist.

Hitting either budget is a stop condition with the same rank as
"stalled" (above): stop, write "inconclusive", list the gaps. Never
keep going past it.

## Results table

Localization cost measured as tool lookups from alert to a named
(service, route, cause) conclusion, counted from the worksheets.
Wall-clock anchors that do exist: every alert fires within ~1–2 min of
onset (`for: 1m` + 5-minute rate window), and steps 1–4 are four HTTP
calls — seconds for an agent. Phase 7 should score lookups + tokens.

| Scenario | Detection source | Lookups to conclusion | Dominant gotcha |
|---|---|---|---|
| `random_500s` | `HighErrorRate` on 3 services | ~7 | origin has the **lowest** ratio; 2xx-flow check, not route labels |
| `bad_deploy` | `HighErrorRate`, upstream at 1.0 | ~5 | probe 500 + marker together; marker only exists for boot-time env enables |
| `slow_endpoint` | `HighLatencyP99`, zero 5xx | ~7 | p99 quantized (3 s reads ~5); self-time math decides |
| `dependency_timeout` | both alerts on relays, payments quiet | ~4 | guilty service logs **400**, no error alert names it; child outlives parent |
| `memory_leak` | **nothing** — manual/gap | ~3 | `process_*` has no `service_name` label; select by `job` |
| `ServiceDown` | `ServiceDown` critical (`job`/`instance`) | ~2 + confirms | no `service_name` label; dead service absent from its own ratio |

Every scenario resolved to (service, route, cause) with high confidence,
each backed by pasted evidence — the discriminators never had to guess.

## Gaps

Stack-level things the agent **cannot** fix by being clever. Each names
what Phase 5/6 must do about it.

1. **No memory alert, no memory panel.** Nothing in
   `infra/prometheus/alert-rules.yml` watches
   `process_resident_memory_bytes`, and the only Grafana dashboard
   (`milestone-1.json`) contains no memory metric (resources.md gotchas
   1–2). Consequence: a leak is found only by an unprompted
   `get_memory` — the loop must run it when a latency alert has no
   error/dependency story, or a memory rule/panel must be added first.
2. **Deploy history is one synthetic marker.** Only a boot with
   `FAULT_BAD_DEPLOY=true` logs `event="deploy"`; normal deploys and
   stops write nothing. `find_deploy_markers` is the honest contract
   (absence = not observable); real deploy correlation needs deploy
   events from a real pipeline — stretch scope.
3. **Alert payload fields mislead.** `ServiceDown` has no
   `service_name` (only `job`/`instance`); delivery shape varies between
   runs (one group representative vs one per service, Q2); `startsAt` =
   `activeAt` + `for`-duration; zero-time `endsAt` = "no end yet"
   (resolved deliveries carry the real `endsAt`, observed L1→L2 gap);
   fingerprints are stable per (alert, service) — usable for
   deduplication, not for scope. Consequence: scope comes from
   `list_alerts`, never from a delivered payload.
4. **Tempo `status` search — closed in M4.6.** The "broken" record was a
   misdiagnosis: error spans always carried error status (FastAPI
   auto-instrumentation; pinned by `tests/test_fault_span_status.py`),
   and the re-run matched 13/13 drill traces with ~11 s of index lag on
   fresh ones (Q9). `find_traces` has its `status` parameter back; the
   Loki → trace id → fetch-by-id path stays as the fresh-trace fallback.
   New sharp edge found instead: unbounded `/api/search` covers only a
   recent window — without `start`/`end`, older traces are silently
   missed, not merely polluted by stale ones.
5. **Route attribution for answering faults — closed in M4.7.** The fault
   middleware now resolves the route before answering, so injected 5xx carry
   the real `http_route` in metrics and the real `route` in logs (re-run
   2026-12-04: 500s at 0.054 req/s under `/payments/process` next to 200s at
   0.115 req/s on the same route); only truly unmatched paths read
   `unmatched`. Route conclusions can cite metrics directly again, and the
   partial-vs-total test is a direct route split. Pinned by
   `tests/test_fault_route_label.py`.
6. **Loki ingestion lags minutes** (latency.md gotcha 6). Consequence:
   one re-query before claiming log absence.

Sharp edges that are *contract requirements*, not gaps (each baked into
its tool above): NaN/absence semantics in ratios and p99, bucket
quantization, negative self-time, OTLP JSON + nanoseconds + the
`Accept` header, scrape-trace pollution of id extraction, `000` probes,
`/healthz` exemption, the `job`-label rule for `process_*` and `up`.

## The report contract

Per scenario, every worksheet concluded with: service, route, cause
category, confidence — **plus the one result that would flip the
conclusion**. Phase 6's report format keeps that shape (from the plan's
section 8): summary, affected service, endpoint, function/span, evidence
list (each item = source + exact query + observed result), suspected
cause, confidence + what would flip it, recommended actions. An evidence
item without its query is prose, not evidence.
