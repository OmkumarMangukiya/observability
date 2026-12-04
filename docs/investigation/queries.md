# Queries — every lookup executed during the M4.2 and M4.3 drills

This is the executed companion to `README.md`. The README gives the method's
*shape*; this file holds the queries that actually ran against the live stack
on 2026-12-02 during the `random_500s` and `bad_deploy` drills (M4.2) and the
`slow_endpoint` and `dependency_timeout` drills (M4.3), each with the
exact command and the result observed at the time. Nothing here is
hypothetical — if a query is listed, it ran. Phase 5 tools must reproduce
these lookups and cope with the results shown, including the failures
(Tempo search coming back empty is a real observed result, not a typo).

Queries that have **not** run yet are not listed. The p99 and TraceQL
duration queries ran with the M4.3 latency drills (Q16–Q19 below); the
memory and `up == 0` checks remain for M4.4. Don't add a query here before
you've pasted its result.

Notation: **W1** = the `random_500s` worksheet, **W2** = the `bad_deploy`
worksheet, both in `playbooks/errors.md`; **L1** = `slow_endpoint`, **L2** =
`dependency_timeout`, both in `playbooks/latency.md`. Timestamps are UTC, as
logged.

## Quick index

| # | Step | Query | One-line observed result |
|---|---|---|---|
| Q1 | 1 Alert | `GET /api/v1/alerts` | `HighErrorRate` firing on all three services in both drills |
| Q2 | 1 Alert | `docker compose logs webhook-receiver` | delivered payloads: 1 line (W1) vs 3 lines (W2) — shape varies |
| Q3 | 2 Scope | 5xx ratio per service | W1 payments 0.27 orders/gateway ~0.47; W2 orders/gateway 1.0 |
| Q4 | 2 Scope | request rate per service | traffic still flowing in both drills |
| Q5 | 2 Scope | `up` | all targets `1` |
| Q6 | 4 Route | 5xx by route × status | direct route split (fixed in M4.7): one route with mixed 200/500 → partial |
| Q7 | 4 Route | 2xx by route | W2: zero 2xx on `/payments/process` → total |
| Q8 | 4 Route | 5xx by route on the suspect | W2: all 5xx under `unmatched` (pre-M4.7); the 5xx now sit on the real routes |
| Q9 | 5 Trace | TraceQL error search | **works** (M4.6 re-run): 13/13 drill error traces matched; W1's empty result was index lag, not a defect |
| Q10 | 5 Trace | `GET /api/traces/<id>` | full span chains; payments span deepest and guilty |
| Q11 | 6 Logs | Loki by `trace_id` | `fault_injected` + `request_completed` for that request |
| Q12 | 6 Logs | Loki by `event="fault_injected"` | names the fault verbatim (`rate=0.3` vs no rate) |
| Q13 | 7 Deploy | Loki `event="deploy"` | W1 empty; W2 marker ~50 s before first failure |
| Q14 | probe | `GET /payments/payment-999` | 404 (W1, app alive) vs 500 (W2, process broken) |
| Q15 | control | `GET /faults` | `[]` when clean; names the active fault when on |
| Q16 | 2 Scope | p99 per service | L1: 4.97/7.475/7.475 ladder; L2: all three pinned at 10 (bucket ceiling); empty window → NaN |
| Q17 | 4 Route | p99 by route on the suspect | L1: only `/payments/process` slow (4.975 vs 0.036 elsewhere) |
| Q18 | 5 Trace | TraceQL duration search | **works** — matched 3.1 s (L1) and ~30 s (L2) payments spans; no time window on results |
| Q19 | 6 Logs | Loki `payments_call_failed` | L2: `reason=timeout`, +10.02 s after the hang; L1: zero lines |

## Step 1 — Alert

### Q1 — firing alerts in Prometheus

**Tells you:** which alert fired, on which service(s), since when, and the
current ratio value — the entry point for every investigation.

```bash
curl -s localhost:9090/api/v1/alerts
```

Observed in **W1** (trimmed to labels / state / value; same `activeAt` on all
three):

```json
{"labels": {"alertname": "HighErrorRate", "service_name": "payments"}, "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "2.6785714285714285e-01"}
{"labels": {"alertname": "HighErrorRate", "service_name": "orders"},   "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "4.722222222222222e-01"}
{"labels": {"alertname": "HighErrorRate", "service_name": "gateway"},  "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "4.6875e-01"}
```

Observed in **W2**: same three alerts firing, `activeAt` 2026-12-02T06:16:50Z.

Lesson from both drills: one payments fault fires the alert on **all three
services at once** — the API returns an array, and the agent must read all of
it, not just the first row.

### Q2 — what Alertmanager actually delivered

**Tells you:** the payload a notification channel would receive — grouping,
`fingerprint`, `startsAt`/`endsAt`. The webhook-receiver logs every delivery
as one `alert_received` line.

```bash
docker compose logs webhook-receiver | grep alert_received
```

Observed in **W1** — one delivered line, naming **payments** only, ~14 s
after firing:

```json
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service_name": "payments"}, "startsAt": "2026-12-02T05:10:30.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "e5d7f581bdc45e27"}], "event": "alert_received", "timestamp": "2026-12-02T05:10:45.094093Z"}
```

Observed in **W2** — three delivered lines in the same second (06:18:04),
one per service, fingerprints `e5d7f581bdc45e27` (payments),
`674bc148c7acd075` (orders), `49f823fb1fcea636` (gateway).

Two facts to carry into Phase 5:
- `startsAt` = Prometheus `activeAt` + the rule's `for: 1m`; `endsAt` of
  `0001-01-01T00:00:00Z` means "no end set yet" (still firing). A later
  `resolved` delivery carries the real `endsAt`.
- The delivery shape **varies between runs** (one group representative in
  W1, one notification per service in W2), and the same (alert, service)
  pair keeps the same `fingerprint` across drills. The agent cannot assume
  which services a delivered payload names — ask Prometheus (Q1) for scope.

**Sharp edge:** the webhook-receiver's logs are **not in Loki** — Loki's
`service_name` label only holds `gateway`, `orders`, `payments`. The only
sources for delivered payloads are `docker compose logs webhook-receiver`
(used here) and Alertmanager's own `GET /api/v2/alerts` (not yet exercised
in a drill).

## Step 2 — Scope

Prometheus instant queries all use the same command shape — `curl -sG
localhost:9090/api/v1/query --data-urlencode 'query=<expr>'` — so only the
expression is shown below.

### Q3 — 5xx ratio per service

**Tells you:** how bad it is per service, and (read as a chain) in which
direction the failure flows. This is the alert rule's own expression split
by service.

```promql
sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m]))
/
sum by (service_name) (rate(http_server_requests_total[5m]))
```

Observed in **W1** (value arrays trimmed to the ratio):

```json
{"metric": {"service_name": "orders"},   "value": "0.47222222222222227"}
{"metric": {"service_name": "gateway"},  "value": "0.46875000000000006"}
{"metric": {"service_name": "payments"}, "value": "0.26785714285714285"}
```

Observed in **W2**:

```
orders = 1.0    gateway = 1.0    payments = 0.769
```

The trap these two results expose: the **highest** ratio is not the culprit.
In W1 the origin (payments, 0.27) shows the **lowest** ratio; orders and
gateway fail more because one `GET /orders` fans out to payments calls, so
`1 − 0.7² ≈ 0.51` of them fail. In W2, upstream ratios at exactly 1.0 mean
nothing upstream succeeds — the fault is on their shared dependency. Rule:
the origin is the **deepest** misbehaving service, not the loudest one.

### Q4 — request rate per service

**Tells you:** whether traffic is still flowing — an ongoing incident vs a
blip that already ended.

```promql
sum by (service_name) (rate(http_server_requests_total[5m]))
```

Observed in **W1**:

```json
{"metric": {"service_name": "payments"}, "value": "0.19225436645697513"}
{"metric": {"service_name": "orders"},    "value": "0.12170177884390723"}
{"metric": {"service_name": "gateway"},   "value": "0.10995462617332127"}
```

Observed in **W2**:

```
payments 0.044    orders 0.034    gateway 0.034
```

Both drills: nonzero everywhere → still happening while the fault was on.

### Q5 — is anything dead?

**Tells you:** whether a scrape target is down (the `ServiceDown` path).
Run as a plain instant query at drill start.

```bash
curl -s 'localhost:9090/api/v1/query?query=up'
```

Observed in **W1**: every target `up=1`; `ServiceDown` never fired in either
drill. (The `up == 0` *alert-shaped* variant gets exercised in M4.4's
`ServiceDown` drill.)

**Not run in these drills, on purpose:** the p99 latency query — an
error-rate alert gives no reason to suspect latency. It ran with the M4.3
latency drills and is Q16 below. Listing unexecuted queries here would
break the file's one rule.

## Step 4 — Route

### Q6 — requests by route × status on the suspect

**Tells you:** which routes are failing and which are healthy — the
partial-vs-total discriminator, with one wrinkle (see result).

```bash
curl -sG localhost:9090/api/v1/query --data-urlencode 'query=sum by (http_route, http_response_status_code) (rate(http_server_requests_total{service_name="payments"}[5m]))'
```

Observed in **W1**:

```json
{"metric": {"http_route": "/faults",           "http_response_status_code": "200"}, "value": "0"}
{"metric": {"http_route": "/payments/process",  "http_response_status_code": "200"}, "value": "0.1380935796839747"}
{"metric": {"http_route": "unmatched",         "http_response_status_code": "500"}, "value": "0.05052204134779562"}
```

The wrinkle W1 hit: fault-injected 500s showed up under
`http_route="unmatched"`, not under the real route — the fault middleware
answered before FastAPI matched a route, so the route label was never set.
**Closed in M4.7**: the middleware now resolves the route before answering.
Re-run 2026-12-04:

```json
{"metric": {"http_route": "/faults",           "http_response_status_code": "200"}, "value": "0.003390025865897357"}
{"metric": {"http_route": "/payments/process",  "http_response_status_code": "200"}, "value": "0.11526087944051014"}
{"metric": {"http_route": "/payments/process",  "http_response_status_code": "500"}, "value": "0.054366909352748224"}
```

The 5xx sit on the real route next to the 200s → **partial** failure, read
as a direct route split (one route with mixed 200/500 = partial, every route
5xx-only = total).

Re-run in the **L2** (`dependency_timeout`) drill: route labels stay intact —
`orders: /orders → 504`, `payments: /payments/process → 400` (the client was
already gone when payments finally answered, ~30 s late). Delay-style faults
sleep and then pass the request through, so the `unmatched` loss never
happens for them; it only occurs when the fault itself answers
(`random_500s`, `bad_deploy`).

### Q7 — 2xx by route (total-failure check)

**Tells you:** whether *any* real route still succeeds. Run when Q6 makes
you suspect a total failure.

```promql
sum by (http_route) (rate(http_server_requests_total{service_name="payments",http_response_status_code=~"2.."}[5m]))
```

Observed in **W2**:

```
/faults            0.01   ← control path, exempt from faults by design
/payments/process  0.0    ← zero real-route 2xx
```

No 2xx on any real route → **total** failure. (`/faults`, `/healthz`,
`/metrics` are exempt, so they keep answering — a container-up probe says
nothing about app health.)

### Q8 — 5xx by route on the suspect

**Tells you:** where the 5xx mass sits (same label wrinkle as Q6).

```promql
sum by (http_route) (rate(http_server_requests_total{service_name="payments", http_response_status_code=~"5.."}[5m]))
```

Observed in **W2**: `unmatched 0.034` — all the 5xx, the pre-M4.7 label
loss. Since M4.7 the 5xx split across the real routes, which makes the
total-failure read direct: every application route 5xx-only, zero 2xx.

## Step 5 — Trace

### Q9 — search Tempo for failing spans

**Tells you:** failing traces of the suspect service. Re-verified
2026-12-04 (M4.6): **the search works** — the W1 "known-broken" record
was a misdiagnosis, closed below.

```bash
curl -sG localhost:3200/api/search --data-urlencode 'q={ resource.service.name = "payments" && status = error }'
```

Observed in **W1** (the original gap record):

```json
{"traces": [], "metrics": {"inspectedBytes": "2596947", "completedJobs": 1, "totalJobs": 1}}
```

Observed in the **M4.6 re-run** — the same query, same stack, same
`tempo-data` volume:

- Matched **13/13** traces of the fresh `random_500s` drill (30 requests,
  13 injected failures).
- A newly injected failure became searchable **11 s** after the request —
  the search index lags by tens of seconds, which is the likeliest
  explanation for W1's empty result (queried too soon, never re-run).
- Fetching the W1 trace `8c6f440f…` by id shows its spans always carried
  `status: STATUS_CODE_ERROR` — the FastAPI auto-instrumentation sets it
  on 5xx, injected or not. The spans were never the problem; pinned by
  `tests/test_fault_span_status.py`.
- One new sharp edge: **without `start`/`end` the search covers only a
  recent window** — the unbounded query matched nothing from two days
  prior, while the same query bounded to that day returned 20. Without
  bounds you silently *miss* older traces; the W1/L1-era "no time window"
  reading only ever saw stale traces that fell inside the default window.

The Loki → trace-id → fetch-by-id path (Q12 + Q10) stays as the fallback
for traces younger than the ~11 s index lag.

Two TraceQL facts proven along the way:
- The service attribute is `resource.service.name` — dots, unlike the
  `service_name` label in metrics/logs.
- `status` is a **named intrinsic**: it compares only to `ok`/`error`/
  `unset`. `status = 2` is a hard query error ("binary operations must
  operate on the same type").

Until the search gap is fixed (M4.5), the working path is: get a
`trace_id` from Loki's `fault_injected` lines (Q12), then fetch by id.

### Q10 — fetch one whole trace by id

**Tells you:** the real request, end to end — which span is guilty, and
what the route *actually* was.

```bash
curl -s -H 'Accept: application/json' localhost:3200/api/traces/<trace_id>
```

The `Accept: application/json` header is required — without it Tempo
returns protobuf. The response is **OTLP batch JSON**
(`{"batches": [{resource, scopeSpans}]}`), not Jaeger's `{"data": [...]}`
shape; a parser written for the Jaeger shape finds nothing. Durations are
`endTimeUnixNano − startTimeUnixNano` (nanoseconds); the service name sits
in each batch's resource attributes.

Observed in **W1**, trace `8c6f440f1b6a17241a1a1e5496668641` (taken from a
`fault_injected` line) — every span in the chain errored; the guilty one is
the **deepest**:

```
gateway  SERVER  GET /orders                                   → 502
gateway  CLIENT  GET http://orders:8001/orders                 → 502
orders   SERVER  GET /orders                                   → 502
orders   CLIENT  POST http://payments:8002/payments/process     → 500
payments SERVER  POST /payments/process                        → 500   ← guilty, ~0.7 ms
```

Note two things: the payments span keeps the **real** `http.route`
(`/payments/process`) — in W1 only the span had it (metrics said
`unmatched`; M4.7 fixed the metrics/log labels), and the second order's
payments call is absent — the first failure aborted the request, which is
the W1 amplification seen inside one trace.

Observed in **W2**, trace `6cc8ea73e7f8cf72cfdc624d3b73c463`: same shape,
four spans, payments SERVER `POST /payments/process` again deepest and
guilty (1.7 ms, http 500).

## Step 6 — Logs

All Loki queries share one command shape — note the explicit `start`/`end`;
without them Loki searches roughly the last hour:

```bash
curl -sG localhost:3100/loki/api/v1/query_range \
  --data-urlencode 'query=<logql>' \
  --data-urlencode 'start=2026-12-02T06:10:00Z' \
  --data-urlencode 'end=2026-12-02T06:20:00Z' \
  --data-urlencode 'limit=5'
```

### Q11 — everything one service logged for one failing request

**Tells you:** the request's full story in the service's own words.

```logql
{service_name="payments"} | json | trace_id="8c6f440f1b6a17241a1a1e5496668641"
```

Observed in **W1** (two lines — the fault, then the completion record):

```json
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "trace_id": "8c6f440f1b6a17241a1a1e5496668641", "span_id": "30258397a1f56cf", "timestamp": "2026-12-02T05:09:28.847563Z"}
{"method": "POST", "route": "unmatched", "status_code": 500, "duration_ms": 0.693, "event": "request_completed", "trace_id": "8c6f440f1b6a17241a1a1e5496668641", "timestamp": "2026-12-02T05:09:28.848184Z"}
```

The `route="unmatched"` on the second line is the W1 record — since M4.7 the
same line carries the real route (re-run 2026-12-04:
`{"method": "POST", "route": "/payments/process", "status_code": 500, ...}`).
Correlating by `trace_id` still joins the two lines either way.

### Q12 — all fault injections on the service

**Tells you:** which fault is on, its params, and how often it fired —
this is where drill trace IDs come from.

```logql
{service_name="payments"} | json | event="fault_injected"
```

Observed in **W1** (2 of 5 returned lines; the window held 72 injections
total per Loki's `totalPostFilterLines`):

```json
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "trace_id": "2364d4a19808766bc4a82f7e55510f0c", "timestamp": "2026-12-02T05:09:31.034103Z"}
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "trace_id": "e94ec916638c492a1176d7656bd11a21", "timestamp": "2026-12-02T05:09:31.318394Z"}
```

Observed in **W2** — same event, different signature: `fault=bad_deploy`
on every request and **no `rate` field**:

```json
{"fault": "bad_deploy", "path": "/payments/process", "event": "fault_injected", "trace_id": "6cc8ea73e7f8cf72cfdc624d3b73c463", "span_id": "eb69ca9a0cb5f391", "timestamp": "2026-12-02T06:16:49.498688Z"}
```

The `fault=` field names the cause verbatim; the presence/absence of `rate`
separates probabilistic faults from deterministic ones.

Gotcha from W1: extract trace IDs **with a command**, never by eye —
Prometheus scrape traces outnumber real ones ~100:1, and one hand-copied ID
was truncated (31 of 32 hex chars) and silently found nothing.

## Step 7 — Deploy

### Q13 — the deploy marker

**Tells you:** whether a deploy happened just before onset — the
`bad_deploy` discriminator. One line, `event="deploy"`, written at process
boot when payments starts with `FAULT_BAD_DEPLOY=true`.

```logql
{service_name="payments"} | json | event="deploy"
```

Observed in **W1**: `"result": []` — no marker. Absence is the finding:
**a deploy is not observable here**, and no deploy story may be invented.

Observed in **W2** (same command, window set around the drill):

```json
{"service": "payments", "git_sha": "badc0de", "fault": "bad_deploy", "event": "deploy", "timestamp": "2026-12-02T06:15:59.650642Z"}
```

Marker at **06:15:59.650**, first failing request (`fault_injected`) at
**06:16:49.499** — the deploy precedes onset by ~50 s. Marker present +
onset shortly after + same service = "a bad deploy started this", with the
`git_sha` to name it.

## Direct probe

### Q14 — partial vs total, in one request

**Tells you:** whether the app's own logic is alive. `GET
/payments/payment-999` asks for an order id that cannot exist — a healthy
app answers 404 (correct semantics), a broken process answers 500.

```bash
curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999
```

Observed: **W1 → 404** (app logic alive; partial fault). **W2 → 500**
(process up — `/healthz` still answers — but every real request fails;
broken app). After W2's teardown (`docker compose up -d payments` without
the env var) → **404** again, confirming the restore.

Never substitute `/healthz` or `/metrics` for this probe — both are exempt
from faults, so they only prove the container is up, not that the app
works.

## Q15 — Control checks (setup / teardown)

Not investigation steps, but every drill opens and closes with them:

```bash
curl -s localhost:8002/faults          # active faults: [] = clean slate
curl -s localhost:9090/api/v1/alerts  # closing check: no firing alerts
                                      # = 5-minute window drained,
                                      # stop condition "recovered" holds
```

Observed across both drills: `GET /faults` returned `[]` before each
drill, `[{"fault":"bad_deploy","enabled":true,"params":{}}]` after the W2
deploy (the env var, not a POST, activated it), and `[]` after each
teardown. The closing alerts query returned no firing alerts after both
teardowns.

**M4.3 session note** (the latency drills followed the same pattern):
`GET /faults` returned `[]` before each drill, reported the named fault
(`slow_endpoint`, then `dependency_timeout`) while each was on, and `[]`
after each teardown. The closing alerts check after L2 was taken once the
window drained — at **12:36:02Z** it returned
`{"status":"success","data":{"alerts":[]}}`: no firing or pending alerts,
matching the drain estimate (~12:32:35Z). Stop condition "recovered" holds
for the whole phase-4 drill set so far.

## The M4.3 latency drills — Q16–Q19

Executed 2026-12-02 during the `slow_endpoint` (L1) and `dependency_timeout`
(L2) drills; worksheets with the full span tables in `playbooks/latency.md`.
The pair proves the phase's one rule — the guilty service is the span whose
self-time dominates — and adds the two latency lookups the method needed.

### Q16 — p99 per service

**Tells you:** which services are slow and (read as a ladder) where the
time stacks. This is the `HighLatencyP99` rule's own expression, split by
service.

```promql
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds_bucket[5m])) by (le, service_name))
```

Observed in **L1** (values are bucket-interpolated, not exact):

```
payments: 4.968s   ← real duration ~3.1 s
gateway:  7.475s    ← real duration ~6.2 s
orders:   7.475s
```

The ladder shape — payments lowest, both upstreams equal and higher —
already points at payments: one `GET /orders` stacks **two sequential**
3 s payments calls, so upstream accumulates what the origin spends.

Observed in **L2**:

```
orders: p99=10s   gateway: p99=10s   payments: p99=10s
```

All three pinned at exactly 10 — the histogram's highest finite bucket edge.
payments' real samples are ~30 s and overflow the bucket; p99 silently
clips to 10. And before the first timeout landed, orders/gateway read
`NaN` — an empty 5-minute window renders as NaN, not 0.

Three facts for Phase 5: p99 is quantized to bucket edges (exact numbers
live in traces and `duration_ms`); p99 = the top bucket edge means "at
least this slow, could be far worse"; p99 = NaN means "no data in the
window", never "fast".

### Q17 — p99 by route on the suspect

**Tells you:** which endpoint is slow — the latency version of the Q6 route
split, runnable as soon as step 2/3 names a suspect.

```promql
histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds_bucket{service_name="payments"}[5m])) by (le, http_route))
```

Observed in **L1**:

```
/faults:            p99 = 0.036s
/payments/process:  p99 = 4.975s
```

One route slow, everything else instant — combined with L1's route×status
result (200s still flowing on `/payments/process` at 0.034 req/s), the
picture is "one endpoint delayed, nothing broken".

### Q18 — TraceQL duration search (works — the status search's sibling that returns results)

**Tells you:** slow traces of a service, straight from Tempo — no Loki
`fault_injected` detour needed. The counterpart of Q9, with `duration`
instead of `status`.

```bash
curl -sG localhost:3200/api/search --data-urlencode 'q={ resource.service.name = "payments" && duration > 2s }'
```

Observed in **L1** — matched spans with per-span durations:

```json
{"traces":[{"traceID":"5fa4a4921a6a4a27268ae8f88d060b87","rootServiceName":"gateway","rootTraceName":"GET /orders","durationMs":6282,"spanSet":{"spans":[{"spanID":"edbf2520ff224e14","durationNanos":"3175628448"},{"spanID":"38d2e704aff03780","durationNanos":"3096018592"}],"matched":2}}]}
```

Observed in **L2** — the drill's ~30 s hanging spans matched
(`durationMs: 29998/29999`), with two caveats recorded live: the search
**also returned L1's traces** (L1 fell inside `/api/search`'s recent
default window — see Q9's M4.6 re-run for what that window hides; pass
bounds or filter by timestamp), and freshly-ingested traces showed
`"rootServiceName": "<root span not yet received>"` (search index lag;
the trace is already complete when fetched by id, Q10's path).

For Phase 5: latency hunting has a direct Tempo path (`duration > Xs`);
error hunting now does too (`status = error`, verified in Q9's M4.6
re-run — keep the Loki → trace-id → fetch-by-id path only for traces
younger than the ~11 s index lag). Always pass `start`/`end`: without
bounds the search silently misses everything outside its recent default
window.

### Q19 — the caller gave up: `payments_call_failed`

**Tells you:** which dependency orders lost patience with, why, and after
how long — the log event that separates "slow dependency" from "slow
itself" before any trace is pulled.

```logql
{service_name="orders"} | json | event="payments_call_failed"
```

Observed in **L2** (same trace id as payments' `fault_injected`,
`4d7e96ca20f34fe3edd2cb92864173a9`):

```json
{"dependency": "payments", "order_id": "order-1", "reason": "timeout", "timeout_seconds": 10.0, "error": "timed out", "event": "payments_call_failed", "service": "orders", "trace_id": "4d7e96ca20f34fe3edd2cb92864173a9", "level": "error", "timestamp": "2026-12-02T12:26:03.887614Z"}
```

The deltas on one trace id tell the whole story: payments' hang starts
12:25:53.868 → orders gives up 12:26:03.887 (**+10.02 s**, its own
`timeout_seconds=10.0`) → payments finishes alone 12:26:23.868 (**+30.00 s**,
`status_code=400, duration_ms=30001` — it answered into a dead connection).
The `dependency=` field names the next hop to investigate.

Observed in **L1**: the same query returns **zero lines** — orders never
gave up, it just waited and got its 200s. That presence-vs-absence is the
fastest log-level separator between the two latency scenarios.

## Resource checks (M4.4 — the silent fault)

### Q20 — resident memory per service, one range query (the `memory_leak` signal)

**Tells you:** which service is hoarding memory — the only observable a
`memory_leak` produces. Run it as **one range query spanning the suspect
window** and read the two ends: a leaking service staircases up, its
relays stay flat, and that contrast is the localization. Observed in the
M4.4.1 `memory_leak` drill (2026-12-02, `playbooks/resources.md`).

```bash
curl -s -G localhost:9090/api/v1/query \
  --data-urlencode 'query=process_resident_memory_bytes{job=~"gateway|orders|payments"}[5m]'
```

**Sharp edge:** `process_*` metrics carry the scrape labels `job` and
`instance` — **not** `service_name`. The "obvious"
`{service_name="payments"}` selector returns `{"result":[]}` silently
(verified at the drill's 13:04:00Z baseline). This is the one metric
family in the stack you must select by `job`.

Observed (5 s samples; burst 13:04:23–13:04:41, 100 × 1 MiB injections):

```
payments  67,883,008 B  flat through 13:04:19
          69,849,088 @13:04:24 → 101,982,208 @13:04:29
          → 131,866,624 @13:04:34 → 167,518,208 @13:04:39
          → 173,809,664 @13:04:44 (plateau)   Δ ≈ +101 MiB
orders    71,061,504 → 71,553,024             Δ +0.5 MiB
gateway   70,508,544 → 70,897,664             Δ +0.4 MiB
```

No alert fired at any point — the drill's one nuance is that the leak
traffic itself pushed p99 to 3.37 s and left `HighLatencyP99` *pending*
for ~5 min (never firing; `for: 1m` vs an ~18 s burst). Full evidence in
`playbooks/resources.md`. For Phase 5: nothing in the alerting layer
will ever point here — the memory lookup has to happen unprompted, and
it must select by `job`.

## Availability checks (M4.4 — the container-down fault)

### Q21 — `up`: the one query that names the dead service

**Tells you:** which scrape target is gone. `ServiceDown` is a scrape alert,
so this is both the alert's own expression and the fastest localization —
a stopped container has no metrics, no logs, no traces; `up` is the only
series that still speaks its name. Observed in the M4.4.2 `ServiceDown`
drill (2026-12-02, `playbooks/availability.md`).

```bash
curl -s 'localhost:9090/api/v1/query?query=up'
```

Observed at drill time (payments stopped 16:09:10Z; this scrape 16:10:10Z):

```
payments {"instance":"payments:8002","job":"payments"}  0
orders   {"instance":"orders:8001","job":"orders"}      1
gateway  {"instance":"gateway:8000","job":"gateway"}     1
```

**Sharp edge:** `up` carries `job`/`instance`, never `service_name` — the
same labeling as Q20's `process_*` family, and the `ServiceDown` alert
inherits it. Every other alert in the stack names its service via
`service_name`; an agent step that filters alerts by `service_name` will
see only the *relay* warnings (gateway/orders) and miss the one critical
alert that names payments. Baseline before the drill: all three `1`.

**Timing, verified:** `activeAt` 16:09:15Z (first failed scrape) → firing
16:09:45Z (`for: 30s`) → webhook firing delivered 16:10:00Z → restore →
first `up == 1` scrape 16:12:51Z → resolved webhook 16:13:00Z with
`endsAt 16:12:50Z`, fingerprint stable (`88cf78d7fdf10783`) across both
deliveries.

### Q22 — the relay 502s, and the dead service's absence from its own ratio

**Tells you:** what the chain looks like from above when the deepest
service is gone. Run the step-2 5xx ratio and the rate by service ×
status: the dead service has **no series at all** (the ratio's division
silently drops it), while its two upstream relays run at 100% errors.
Observed in the M4.4.2 drill, driven by 10 × `GET /orders` at the gateway
(10 × **502**, each ~4 s — the failure wait is real latency, so
`HighLatencyP99` fired on both relays too, p99 = 4.975 s).

```bash
# 5xx ratio per service (the HighErrorRate expression)
curl -sG localhost:9090/api/v1/query --data-urlencode \
  'query=sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m])) / sum by (service_name) (rate(http_server_requests_total[5m]))'

# 502 rate by service — the relay signature
curl -sG localhost:9090/api/v1/query --data-urlencode \
  'query=sum by (service_name, http_response_status_code) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m]))'
```

Observed (16:11:46Z, payments still down):

```
ratio:  gateway 1    orders 1    (payments: no series)
502s:    gateway 0.032/s   orders 0.033/s   (payments: no series)
rates:   gateway 0.0308/s  orders 0.0312/s
```

**Why absence is the finding:** `random_500s`/`bad_deploy` show payments
series with 100%-of-routes erroring — *present but sick*. `ServiceDown`
shows an empty result set for the suspect — *gone*. An agent ranking
services by error ratio alone picks orders or gateway here (both look
"worst"); `up` must run first, exactly as step 2 orders it. Full evidence
in `playbooks/availability.md`.

## Reproducing the drills

The full setup and teardown command sequences, with runner output, are in
the worksheets (`playbooks/errors.md`, `playbooks/latency.md`). Short
version:

```bash
# W1 — runtime fault, runner does everything:
python -m faults.run run random_500s --no-disable --wait-alert
python -m faults.run disable random_500s        # after evidence is pasted

# W2 — a real deploy, so the boot marker exists:
FAULT_BAD_DEPLOY=true docker compose up -d payments   # the deploy
python -m faults.run run bad_deploy --no-disable     # traffic only
docker compose up -d payments                         # restore (no env var)

# L1 / L2 — runtime faults, runner does everything:
python -m faults.run run slow_endpoint --no-disable --wait-alert
python -m faults.run disable slow_endpoint
python -m faults.run run dependency_timeout --no-disable --wait-alert
python -m faults.run disable dependency_timeout
```

Keep ~6 minutes of idle between drills — the 5-minute rate window makes
back-to-back evidence ambiguous (verified again in M4.3: L1's resolved
webhook deliveries landed at 12:25:35, L2's first hang started 12:25:53).
