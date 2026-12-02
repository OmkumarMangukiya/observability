# Queries — every lookup executed during the M4.2 drills

This is the executed companion to `README.md`. The README gives the method's
*shape*; this file holds the queries that actually ran against the live stack
on 2026-12-02 during the `random_500s` and `bad_deploy` drills, each with the
exact command and the result observed at the time. Nothing here is
hypothetical — if a query is listed, it ran. Phase 5 tools must reproduce
these lookups and cope with the results shown, including the failures
(Tempo search coming back empty is a real observed result, not a typo).

Queries that have **not** run yet are not listed. The p99 latency query and
the TraceQL duration search get executed and appended by M4.3; the memory and
`up == 0` checks by M4.4. Don't add a query here before you've pasted its
result.

Notation: **W1** = the `random_500s` worksheet, **W2** = the `bad_deploy`
worksheet, both in `playbooks/errors.md`. Timestamps are UTC, as logged.

## Quick index

| # | Step | Query | One-line observed result |
|---|---|---|---|
| Q1 | 1 Alert | `GET /api/v1/alerts` | `HighErrorRate` firing on all three services in both drills |
| Q2 | 1 Alert | `docker compose logs webhook-receiver` | delivered payloads: 1 line (W1) vs 3 lines (W2) — shape varies |
| Q3 | 2 Scope | 5xx ratio per service | W1 payments 0.27 orders/gateway ~0.47; W2 orders/gateway 1.0 |
| Q4 | 2 Scope | request rate per service | traffic still flowing in both drills |
| Q5 | 2 Scope | `up` | all targets `1` |
| Q6 | 4 Route | 5xx by route × status | W1: real-route 2xx flowing + `unmatched` 5xx → partial |
| Q7 | 4 Route | 2xx by route | W2: zero 2xx on `/payments/process` → total |
| Q8 | 4 Route | 5xx by route on the suspect | W2: all 5xx under `unmatched`, same label loss |
| Q9 | 5 Trace | TraceQL error search | executes, returns `"traces": []` — gap for M4.5 |
| Q10 | 5 Trace | `GET /api/traces/<id>` | full span chains; payments span deepest and guilty |
| Q11 | 6 Logs | Loki by `trace_id` | `fault_injected` + `request_completed` for that request |
| Q12 | 6 Logs | Loki by `event="fault_injected"` | names the fault verbatim (`rate=0.3` vs no rate) |
| Q13 | 7 Deploy | Loki `event="deploy"` | W1 empty; W2 marker ~50 s before first failure |
| Q14 | probe | `GET /payments/payment-999` | 404 (W1, app alive) vs 500 (W2, process broken) |
| Q15 | control | `GET /faults` | `[]` when clean; names the active fault when on |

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
error-rate alert gives no reason to suspect latency. M4.3 executes and adds
it. Listing unexecuted queries here would break the file's one rule.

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

The wrinkle: fault-injected 500s show up under `http_route="unmatched"`,
not under the real route — the fault middleware answers before FastAPI
matches a route, so the route label is never set. The signal that survives
is **"are 2xx still flowing on real routes?"** Here `/payments/process`
still serves 200s at 0.138 req/s → **partial** failure.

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

Observed in **W2**: `unmatched 0.034` — all the 5xx, same `unmatched` label
loss as W1. Route attribution goes through traces (Q10), never through this
label for injected faults.

## Step 5 — Trace

### Q9 — search Tempo for failing spans (known-broken)

**Tells you:** (intended) failing traces of the suspect service. Actual
behavior on this stack: the query is valid and executes, but returns no
traces even while error spans exist. Recorded as a gap for M4.5.

```bash
curl -sG localhost:3200/api/search --data-urlencode 'q={ resource.service.name = "payments" && status = error }'
```

Observed in **W1**:

```json
{"traces": [], "metrics": {"inspectedBytes": "2596947", "completedJobs": 1, "totalJobs": 1}}
```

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
(`/payments/process`) even though metrics called it `unmatched`, and the
second order's payments call is absent — the first failure aborted the
request, which is the W1 amplification seen inside one trace.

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

Same `unmatched` wrinkle as the metrics (`route` field here), same fix:
correlate by `trace_id`, attribute route via the trace.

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

## Reproducing the drills

The full setup and teardown command sequences, with runner output, are in
the worksheets (`playbooks/errors.md`). Short version:

```bash
# W1 — runtime fault, runner does everything:
python -m faults.run run random_500s --no-disable --wait-alert
python -m faults.run disable random_500s        # after evidence is pasted

# W2 — a real deploy, so the boot marker exists:
FAULT_BAD_DEPLOY=true docker compose up -d payments   # the deploy
python -m faults.run run bad_deploy --no-disable     # traffic only
docker compose up -d payments                         # restore (no env var)
```

Keep ~6 minutes of idle between drills — the 5-minute rate window makes
back-to-back evidence ambiguous.
