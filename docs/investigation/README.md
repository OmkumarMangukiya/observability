# Incident Investigation Guide — the fixed order

This is the method a human follows when an alert fires: a fixed order of seven
steps, each answering one question, each narrowing the suspect set. It is
written to be usable without opening the repo — every URL, port, metric name,
log label, and drill command you need is on this page.

**This file is the Phase 5 spec.** When the agent tools get built, they must
satisfy exactly this order, these lookups, and these decision rules. Anything
an agent cannot do here is a gap to record for `agent-requirements.md` (M4.5).

**Scope of this version:** the method below covers every fault class in the
catalog, but the proven discriminators are the M4.2 error pair
(`random_500s` vs `bad_deploy`) and the M4.3 latency pair (`slow_endpoint`
vs `dependency_timeout`, proven 2026-12-02 — see
`playbooks/latency.md`). The availability pair (`memory_leak` vs
`ServiceDown`) is proven too (2026-12-02 — see
`playbooks/resources.md` and `playbooks/availability.md`).

**One honesty rule:** the queries here are starting points in their intended
shape, not verified evidence. The executed form of every query, with its real
observed result, is pasted into `queries.md` and the playbooks as the drills
run. Until a drill ran, nothing here claims a result.

## The stack at a glance

Three services chained left to right, then the observability backends:

```
gateway :8000  →  orders :8001  →  payments :8002
```

| Thing | Where | What you use it for |
|---|---|---|
| Gateway | `http://localhost:8000` | entry point; proxies `/orders` to orders |
| Orders | `http://localhost:8001` | calls payments once per order |
| Payments | `http://localhost:8002` | deepest service; most faults live here |
| Prometheus | `http://localhost:9090` | metrics + alert state (`/api/v1/alerts`) |
| Alertmanager | `http://localhost:9093` | grouping, delivery state (`/api/v2/alerts`) |
| Loki | `http://localhost:3100` | logs, searched with LogQL |
| Tempo | `http://localhost:3200` | traces, searched with TraceQL |
| Grafana | `http://localhost:3000` | visual alternative for any of the above |
| webhook-receiver | `http://localhost:9000` | logs every alert Alertmanager delivers |

**The three alerts** (all defined in `infra/prometheus/alert-rules.yml`):

| Alert | Fires when | Window |
|---|---|---|
| `HighErrorRate` | 5xx ratio > 5% on a service | 5-minute rate, `for: 1m` |
| `HighLatencyP99` | p99 request duration > 2 s | 5-minute rate, `for: 1m` |
| `ServiceDown` | `up == 0` (scrape failing) | 30 s, severity critical |

Because the rate windows are 5 minutes, two drills back to back poison each
other's evidence — the second inherits the first's firing alert. Separate
drills by **~6 minutes idle**.

**Drill commands** (the runner only turns faults on/off and drives traffic —
investigation is manual on purpose):

```bash
python -m faults.run list                          # every scenario in the catalog
python -m faults.run run random_500s --no-disable --wait-alert
python -m faults.run disable random_500s           # turn it back off
```

`--no-disable` leaves the fault on so you can investigate in Grafana; turn it
off only after the worksheet is filled.

## The names you query by

- **Metrics (PromQL):** counter `http_server_requests_total`, histogram
  `http_server_request_duration_seconds_bucket`, gauge
  `process_resident_memory_bytes`. Labels that matter:
  `service_name`, `http_route`, `http_response_status_code`, `http.request.method`.
- **Logs (LogQL):** Loki label `{service_name="..."}` selects a service; then
  `| json` parses the JSON body so you can filter fields. Useful fields:
  `event`, `trace_id`, `span_id`, `git_sha`. Useful events:
  `request_completed` (one per request), `fault_injected` (the fault itself),
  `deploy` (the deploy marker), `orders_call_failed`, `payments_call_failed`.
- **Traces (TraceQL):** in Tempo the service attribute is
  `resource.service.name` — **dots, not `service_name`**. This is the classic
  trip-up; the metrics and logs label and the trace attribute are spelled
  differently.

## The seven steps, fixed order

| # | Step | Question it answers |
|---|---|---|
| 1 | Alert | What fired, when, on which service? |
| 2 | Scope | One service or many? Partial or total? Still happening? |
| 3 | Service | Which service is the origin, not a relay? |
| 4 | Route | Which endpoint on that service? |
| 5 | Trace | Which real request failed, and which span? |
| 6 | Logs | What did the service log about that request? |
| 7 | Deploy | Did something change just before onset? |

The order runs cheap-and-wide to expensive-and-narrow: steps 1–4 are aggregate
metrics (seconds), step 5 fetches single requests (targeted), steps 6–7 read
individual log lines. Each step either narrows the suspect set or changes what
the next step should look at. Don't skip ahead to logs before you know the
service — you'll drown in log lines from the wrong one.

### Step 1 — Alert

- **Question:** what fired, when did it start firing, and which service is
  named in the labels?
- **Where:** Prometheus `GET /api/v1/alerts` (look for `"state": "firing"`),
  or Alertmanager `GET /api/v2/alerts`, or the webhook-receiver's
  `alert_received` log line for the delivered payload. In Grafana: Alerting →
  Alert rules.
- **Starting query:**
  ```bash
  curl -s localhost:9090/api/v1/alerts
  ```
- **Next:** write down `alertname`, the `service_name` label, and the firing
  timestamp — they become the worksheet's alert row. Set the investigation
  window to **alert start − 10 minutes → now**; the extra cushion exists
  because the 5-minute rate window means the trouble started before the alert
  could say so. Then go to step 2.

### Step 2 — Scope

- **Question:** is this one service or several? Is every request failing or
  only some? Is it ongoing or already over?
- **Where:** Prometheus, four quick queries — 5xx ratio per service, request
  rate per service, p99 latency per service, and `up` per service.
- **Starting queries** (shape; verified forms land in `queries.md`):
  ```promql
  # 5xx ratio per service — the alert's own expression, split by service
  sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m]))
  /
  sum by (service_name) (rate(http_server_requests_total[5m]))

  # request rate per service — is traffic still flowing?
  sum by (service_name) (rate(http_server_requests_total[5m]))

  # p99 per service — is latency also moved?
  histogram_quantile(0.99,
    sum by (le, service_name) (rate(http_server_request_duration_seconds_bucket[5m])))

  # is anything dead?
  up == 0
  ```
- **Next:** the service with the worst signal at the **deepest chain position**
  is the suspect (a failing payments surfaces as errors on orders and gateway
  too — relay symptoms). Branch:
  - `up == 0` → availability track (M4.4): container is down, skip to gateway
    502s and restart investigation.
  - only memory climbing, no error/latency alert → silent track (M4.4):
    `process_resident_memory_bytes` for the suspect.
  - otherwise continue to step 3.

### Step 3 — Service

- **Question:** which service *originated* the failures? (Step 2's ratio may
  implicate several — gateway, orders, and payments can all show 5xx.)
- **Where:** compare the 5xx ratio across the chain. The origin is the deepest
  service that is misbehaving; everything upstream of it is failing *because*
  of it. If the upstream services' error messages name the suspect
  (`payments_call_failed` in orders' logs, `orders_call_failed` in gateway's),
  that confirms the direction of the failure.
- **Starting query:** the step-2 5xx ratio, read as a chain:
  payments bad → orders bad → gateway bad means payments; only gateway bad
  means gateway.
- **Next:** confirm in step 5 with a trace before you name it in the
  conclusion — aggregate metrics alone can misattribute. Then step 4.

### Step 4 — Route

- **Question:** which endpoint on the suspect service is failing?
- **Where:** Prometheus, split the suspect's 5xx rate by the `http_route` label.
- **Starting query:**
  ```promql
  sum by (http_route) (
    rate(http_server_requests_total{service_name="payments", http_response_status_code=~"5.."}[5m])
  )
  ```
- **Next:** one route failing while others stay healthy → partial failure
  (route-specific bug or a fault). **Every** application route failing →
  total failure (the whole process is broken — think bad deploy). That
  partial-vs-total call is one of the two discriminators below. Then step 5.

### Step 5 — Trace

- **Question:** what did an actual failing request look like, and which span
  is the guilty one?
- **Where:** Tempo — search for failing traces of the suspect, then pull one
  whole trace by ID. In Grafana: Explore → Tempo.
- **Starting queries** (verified 2026-12-02 during the `random_500s` drill;
  the `status` search re-verified 2026-12-04 in M4.6 — see
  `playbooks/errors.md`):
  ```text
  # TraceQL search for failing payments spans — works (M4.6 re-run:
  # 13/13 drill error traces; ~11 s of search-index lag on fresh ones).
  # `status` is a NAMED intrinsic: compare to `error`, never to a number.
  { resource.service.name = "payments" && status = error }

  # latency variant (verified in the M4.3 drills, see playbooks/latency.md):
  { resource.service.name = "payments" && duration > 2s }

  # fetch one whole trace by id (the Accept header is required,
  # otherwise Tempo returns protobuf instead of JSON)
  curl -s -H 'Accept: application/json' localhost:3200/api/traces/<trace_id>
  ```
  **Verified caveat:** always pass `start`/`end` to the search — without
  bounds it covers only a recent window, so older traces are silently
  missed (M4.6). For error traces younger than the ~11 s index lag, take
  the `trace_id` from the Loki `event="fault_injected"` line (step 6's
  query shape), then fetch it by id as above.
- **Next:** read the trace top-down. The guilty span is the deepest one with
  an error status, or — for latency cases — the span whose **self-time**
  (its duration minus its children's) dominates. "Slow itself" vs "slow
  because of a dependency" is decided right here: compare the span's duration
  with its children's. This is the discriminator M4.3 proved with
  `slow_endpoint` and `dependency_timeout` (see "The two latency
  discriminators" below). Note the `trace_id` — step 6 needs it — then
  step 6.

### Step 6 — Logs

- **Question:** what did the service log about that exact request?
- **Where:** Loki, filtered to the suspect service, then to the trace ID from
  step 5.
- **Starting queries:**
  ```logql
  # everything the service logged for one failing request
  {service_name="payments"} | json | trace_id="<trace_id>"

  # or by event, if you want all failures on the service
  {service_name="payments"} | json | event="fault_injected"
  ```
- **Next:** what the lines say points the last step:
  - `fault_injected` → a fault is enabled; the `fault=` field names it. If a
    drill is running this is expected; in a real incident it's a config or
    test leak.
  - a stack trace → read the code at that file/line.
  - `payments_call_failed` / `orders_call_failed` → a dependency problem;
    follow the `dependency=` field one hop deeper.
  - nothing notable → step 7 decides.

### Step 7 — Deploy

- **Question:** did something change just before the trouble started?
- **Where:** Loki, the deploy marker — one log line, `event="deploy"`,
  written when a service boots with `bad_deploy` enabled. Compare its
  timestamp against the first failing request from step 5/6.
- **Starting query:**
  ```logql
  {service_name="payments"} | json | event="deploy"
  ```
- **Next:** a marker minutes before onset, with the alert's service matching
  the marker's service → "a bad deploy of `<git_sha>` started this." No
  marker → a deploy is **not observable** in this stack; say so in the
  conclusion and record the gap for M4.5. Never invent a deploy story.

## The two error discriminators (M4.2's lesson)

`random_500s` and `bad_deploy` both fire `HighErrorRate` on payments and both
make gateway's `GET /orders` fail. They are told apart in two moves:

| Signal | `random_500s` (rate = 0.3) | `bad_deploy` |
|---|---|---|
| payments 5xx by route | only `POST /payments/process` calls fail, ~30% of them — the same route shows both 200s and 500s (route labels on faulted requests are correct since M4.7) | every application request fails, ~100% |
| successful 2xx still flowing | yes, ~70% of process calls (observed 0.138 req/s of 200s) | none |
| direct probe `GET /payments/payment-999` | **404** (unknown id — the app logic is alive) | **500** (the process itself is broken) |
| gateway `GET /orders` | mix of 200 and 502 | all 502 |
| deploy marker (`event="deploy"` in Loki) | **absent** | **present**, `git_sha=badc0de` |

1. **Partial vs total** (steps 4 and the probe): one route failing with the
   rest healthy is a route-level fault; every route failing with the health
   probe still returning its *normal* semantics gone is the whole process.
2. **The marker** (step 7): the deploy marker correlates the failure with a
   change. It exists only for `bad_deploy`.

**Probe command** for the partial-vs-total check:
```bash
curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999
# 404 → app logic alive (partial fault)   500 → process broken (bad deploy)
```

## The two latency discriminators (M4.3's lesson)

`slow_endpoint` and `dependency_timeout` both fire `HighLatencyP99` on all
three services and both make `GET /orders` take seconds at the gateway. In
**both** the guilty span is the deepest one whose self-time equals its whole
duration (payments, no children). What differs is whether that span ever
answers inside the caller's patience — and three signals expose it:

| Signal | `slow_endpoint` (3 s delay) | `dependency_timeout` (30 s hang) |
|---|---|---|
| Status codes end-to-end | all 200 (`traffic done: {200: 4}`) | 504s at orders and gateway — `HighErrorRate` fires too |
| Orders' logs | no `payments_call_failed` | `payments_call_failed`, `reason="timeout"` — the `dependency=` field names the next hop |
| Span math | parents contain their children (payments span 3.1 s inside orders' 6.3 s) | the orders CLIENT span (10 s) is **shorter than its own child** (payments, 30 s) — the caller gave up; negative "self-time" is the signature |
| payments' own view | 200, `duration_ms ≈ 3100` | **400**, `duration_ms ≈ 30001` — answered into a dead connection; no 5xx, so no error alert ever names payments |

1. **Self-time vs child-time** (step 5): the guilty service is the span
   whose self-time dominates; relays show self-times of ~2 ms. A child
   longer than its parent means the caller timed out and walked away.
2. **Patience** (steps 4 and 6): a dependency that answers late-but-in-time
   is `slow_endpoint`; one that answers after the caller's own timeout is
   `dependency_timeout`, and the caller's `*_call_failed` line says so
   first.

Full evidence: `playbooks/latency.md`; executed queries Q16–Q19 in
`queries.md`.

## The two silent/availability discriminators (M4.4's lesson)

`memory_leak` and `ServiceDown` both leave the error metrics naming only
the relays — or nobody at all. Five signals separate them:

| Signal | `memory_leak` (1 MiB retained per request) | `ServiceDown` (container stopped) |
|---|---|---|
| Alert fired | **none** — no rule watches memory; the burst only pushed `HighLatencyP99` to *pending* | `ServiceDown` **critical** (`job`/`instance` labels, no `service_name`) + relay `HighErrorRate`/`HighLatencyP99` warnings |
| `up` (payments) | **1** — scrape fine on every sample | **0** |
| payments memory series (`process_resident_memory_bytes{job="payments"}`) | **climbing** — +101 MiB in ~20 s, plateau after | **gone** — dead process, no series to read |
| gateway `GET /orders` | **200** (all 50 drill requests) | **502** × 10, each ~4 s |
| How you discover it | **manual memory check** — nothing fires; a sustained leak may surface as a latency alert first | **the alert** — then `up == 0` names the service |

Two rules fall out: a service with `up == 1` and all-200 traffic can still
be dying inside (check RSS unprompted), and a `service_name`-filtered alert
reader misses the one alert that names a dead service (`ServiceDown`
carries only `job`/`instance`). Full evidence:
`playbooks/resources.md`, `playbooks/availability.md`; executed queries
Q20–Q22 in `queries.md`.

## Stop conditions

Stop investigating when any of these is true:

1. **Recovered:** the alert resolved and the 5xx ratio (or p99) has been back
   under the threshold for a full 5-minute window. Capture one closing query
   result as evidence, then write the conclusion.
2. **Concluded:** you can name service, route, and cause category, and each
   is backed by one pasted query result — not prose. Stop; more digging adds
   nothing.
3. **Contradiction:** two steps disagree (metrics say orders, trace says
   payments). Do not average them and do not pick a favorite — record the
   contradiction as a gap for M4.5 and say which evidence is stronger and
   why.
4. **Stalled:** seven steps or ~15 minutes of digging with no narrowing.
   Write "inconclusive", list what you could not observe, and stop. The gap
   list is the deliverable then.
5. **Not an incident:** only 4xx responses (e.g. a 404 for an unknown order
   id) with no 5xx. That is expected traffic, not a fault. Stop.

And one rule for drills: with `--no-disable` the fault stays on until you
have filled the worksheet — turn it off **after** the evidence is pasted, or
the 5-minute window drains before you captured it.

## Known sharp edges (read before a drill)

- **Tempo attribute naming:** `resource.service.name` in TraceQL, but
  `service_name` as a metric label and Loki label. Same concept, three
  spellings. Also: TraceQL `status` compares only to the named values
  `ok`/`error`/`unset` — `status = 2` is a hard query error.
- **Route labels on faulted requests — fixed in M4.7.** The fault middleware
  used to answer before FastAPI matched a route, so injected 5xx landed under
  `http_route="unmatched"` in Prometheus and `route="unmatched"` in the
  `request_completed` log line. The middleware now resolves the route before
  answering: re-verified 2026-12-04 in the `random_500s` drill — injected 500s
  carry `http_route="/payments/process"` (0.054 req/s) next to 200s on the same
  route (0.115 req/s), the log line keeps the real route, and only a path no
  route ever matches still reads `unmatched` (pinned by
  `tests/test_fault_route_label.py`). Partial-vs-total is now a direct route
  split: one route with mixed 200/500 = partial, every route 5xx-only =
  total.
- **Tempo search: pass time bounds, expect brief index lag.** The
  `status = error` search **works** (re-verified 2026-12-04, M4.6: 13/13
  drill error traces matched; the earlier "returns empty" record was
  search-index lag on freshly ingested traces, and the spans always
  carried error status). The same lag means a trace is searchable ~11 s
  after its request — if a just-fired fault's trace is missing, re-query
  or fall back to Loki's `fault_injected` line for the trace id. The
  search endpoint covers **only a recent window** by default — older
  traces are silently missed without `start`/`end` bounds.
- **p99 is bucket-quantized and window-sensitive:** `histogram_quantile`
  interpolates inside bucket edges (a real 3 s shows as ~5, a real 6 s as
  ~7.5), clips to the top finite bucket edge when true latency overflows it
  (a real 30 s showed as exactly 10), and returns **NaN** when the window
  holds no samples ("no data", not "fast"). Exact durations live in traces
  and the `duration_ms` log field, never in p99.
- **Alertmanager delivers one representative per group:** three firing alerts
  arrived as a single-alert payload naming orders in one run and payments in
  another — the agent cannot assume which service the payload names.
- **Rate windows:** every alert and ratio query uses 5-minute windows, so
  evidence stays ambiguous for ~5 minutes after a fault turns off, and two
  drills need ~6 minutes of separation.
- **The deploy marker only exists at boot:** it is written when the payments
  process starts with `bad_deploy` already enabled (env-var style). A runtime
  `POST /faults` cannot write it, so `python -m faults.run run bad_deploy`
  alone produces no marker — how M4.2.4 handles this (recreate the container
  with the env var, or record it as a gap) is an open decision in the
  tracker.
- **No memory alert and no memory panel:** a memory leak raises nothing;
  finding it is a manual `process_resident_memory_bytes` check (M4.4).
- **`/healthz` and `/metrics` are never faulted,** so a probe there says
  "container up", not "app healthy" — use an application route for the
  partial-vs-total probe.
