# Error drills — completed worksheets (M4.2)

Both worksheets are complete, with evidence observed live on 2026-12-02.
The `bad_deploy` marker decision was settled in M4.2.4: the fault is enabled
by recreating the payments container with `FAULT_BAD_DEPLOY=true`, so the
marker logs at boot like a real deploy (see Worksheet 2 setup).

---

# Worksheet 1 — `random_500s`

## Scenario

| Field | Value |
|---|---|
| Scenario id | `random_500s` |
| Fault + params | `random_500s`, `rate=0.3` on payments |
| Date / time drill started | 2026-12-02 ~05:09 UTC (alert `activeAt` 2026-12-02T05:09:30Z) |
| Drill command run | `python3 -m faults.run run random_500s --no-disable --wait-alert` |

## Setup commands

1. Docker Desktop running, then `docker compose up -d --build`
2. `curl -s 'localhost:9090/api/v1/query?query=up'` — every target `up=1`
3. `curl -s localhost:8002/faults` → `[]` (clean slate)
4. Drill command above. Runner output:

```
fault on: http://localhost:8002/faults reports random_500s
traffic done: {200: 10, 502: 20}
alert: HighErrorRate is firing
fault stays on: disable with `python -m faults.run disable random_500s`
```

## Step 1 — Alert

`curl -s localhost:9090/api/v1/alerts` (trimmed to labels/state/value):

```json
{"labels": {"alertname": "HighErrorRate", "service_name": "payments", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "2.6785714285714285e-01"}
{"labels": {"alertname": "HighErrorRate", "service_name": "orders", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "4.722222222222222e-01"}
{"labels": {"alertname": "HighErrorRate", "service_name": "gateway", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T05:09:30.083442921Z", "value": "4.6875e-01"}
```

| Field | Value |
|---|---|
| `alertname` + state | `HighErrorRate`, firing — on **all three services at once** |
| `service_name` label | payments 0.268, orders 0.472, gateway 0.469 |
| Firing since | 2026-12-02T05:09:30Z |
| Webhook payload | delivered line (below) — one alert only, naming **payments** this run; the previous run (2026-12-01) delivered the **orders** alert instead. Alertmanager sends one representative per group. |

```json
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service_name": "payments", "severity": "warning"}, "startsAt": "2026-12-02T05:10:30.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "e5d7f581bdc45e27"}], "event": "alert_received", "service": "webhook-receiver", "trace_id": null, "span_id": null, "level": "info", "timestamp": "2026-12-02T05:10:45.094093Z"}
```

`startsAt` = `activeAt` + 1m (the rule's `for: 1m`); `endsAt` is the zero-time
value, meaning "no end set yet".

## Step 2 — Scope

| Query | Result pasted |
|---|---|
| 5xx ratio per service | see JSON below |
| Request rate per service | see JSON below |
| p99 per service | not run — this is an error-rate alert; latency was not suspected |
| `up == 0` | not run — `up=1` for all targets at drill start and `ServiceDown` never fired |

5xx ratio per service:

```json
{"metric": {"service_name": "orders"},    "value": [1796188347.934, "0.47222222222222227"]}
{"metric": {"service_name": "gateway"},   "value": [1796188347.934, "0.46875000000000006"]}
{"metric": {"service_name": "payments"},  "value": [1796188347.934, "0.26785714285714285"]}
```

Request rate per service:

```json
{"metric": {"service_name": "payments"},  "value": [1796188378.714, "0.19225436645697513"]}
{"metric": {"service_name": "orders"},    "value": [1796188378.714, "0.12170177884390723"]}
{"metric": {"service_name": "gateway"},   "value": [1796188378.714, "0.10995462617332127"]}
```

**One service or many? Partial or total? Still happening?** Many services show
5xx (relay symptoms), the failure is **partial** (200s and 502s mixed in the
runner output), and traffic is still flowing — ongoing.

## Step 3 — Service

payments is the origin: it is the **deepest** service in the chain and its own
failure ratio (0.268) matches the injected rate (0.3). orders and gateway fail
at ~0.47 as relays — their ratio is *amplified*, not independent: one
`GET /orders` makes a payments call per order (2 in the store), so
`1 − 0.7² ≈ 0.51` of gateway/orders requests fail when 30% of payments calls
do. Never assume "highest ratio = origin".

## Step 4 — Route

```bash
curl -sG localhost:9090/api/v1/query --data-urlencode 'query=sum by (http_route, http_response_status_code) (rate(http_server_requests_total{service_name="payments"}[5m]))'
```

```json
{"metric": {"http_route": "/faults", "http_response_status_code": "200"},            "value": [1796188409.984, "0"]}
{"metric": {"http_route": "/payments/process", "http_response_status_code": "200"},   "value": [1796188409.984, "0.1380935796839747"]}
{"metric": {"http_route": "unmatched", "http_response_status_code": "500"},           "value": [1796188409.984, "0.05052204134779562"]}
```

| Failing route(s) | `/payments/process` — the W1 run above predates M4.7; injected 500s keep the real route since (re-run 2026-12-04: 500s at 0.054 req/s on that route) |
|---|---|
| Healthy route(s) | `/payments/process` (200s flowing — 0.115 req/s in the 2026-12-04 re-run), `/faults` |

**Partial.** Before M4.7 the fault middleware answered before FastAPI matched
a route, so faulted requests landed under `"unmatched"` in metrics *and* in
the `request_completed` log line (the block above is the original W1 record).
M4.7 fixed this: the middleware resolves the route before answering, and the
2026-12-04 re-run shows the same route carrying both 200s and 500s — a
**direct route split**. One route with mixed 200/500 = partial; every route
5xx-only = total.

## Step 5 — Trace

TraceQL search (corrected form — `status` is a named intrinsic, `= error`, not
`= 2`):

```bash
curl -sG localhost:3200/api/search --data-urlencode 'q={ resource.service.name = "payments" && status = error }'
```

```json
{"traces": [], "metrics": {"inspectedBytes": "2596947", "completedJobs": 1, "totalJobs": 1}}
```

The query **executed but returned zero traces** during the W1 drill —
recorded as a gap for M4.5, and **re-verified as working in M4.6**
(2026-12-04): the identical query matched 13/13 fresh drill error traces,
and a newly injected failure became searchable ~11 s after the request.
The spans always carried `STATUS_CODE_ERROR` (the guilty-span row below
showed it at W1 time), so the empty result was search-index lag on
freshly ingested traces, not a stack defect. The Loki path below still
wins for the first ~11 s of a fault's life, and the search needs
`start`/`end` bounds or it silently misses traces outside its recent
default window (M4.6).

| Field | Value |
|---|---|
| `trace_id` picked | `8c6f440f1b6a17241a1a1e5496668641` (from a `fault_injected` log line) |
| Guilty span (name, duration, status) | payments SERVER span `POST /payments/process`, ~0.7 ms, `http.status_code=500`, `STATUS_CODE_ERROR` — the deepest error span |
| Self-time vs children's | n/a (error drill, not latency) |

Span chain of the same trace, root to leaf, all `STATUS_CODE_ERROR`:

```
gateway  SERVER  GET /orders                        → 502
gateway  CLIENT  GET http://orders:8001/orders      → 502
orders   SERVER  GET /orders                        → 502
orders   CLIENT  POST http://payments:8002/payments/process → 500
payments SERVER  POST /payments/process              → 500   ← guilty, deepest
```

Only one payments call appears in this trace: the first order's call failed and
the second was never attempted — the amplification from step 3, seen in a
single request.

## Step 6 — Logs

By trace id — `{service_name="payments"} | json | trace_id="8c6f440f1b6a17241a1a1e5496668641"`:

```json
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "service": "payments", "trace_id": "8c6f440f1b6a17241a1a1e5496668641", "span_id": "30258397a1f56acf", "level": "info", "timestamp": "2026-12-02T05:09:28.847563Z"}
{"method": "POST", "route": "unmatched", "status_code": 500, "duration_ms": 0.693, "event": "request_completed", "service": "payments", "trace_id": "8c6f440f1b6a17241a1a1e5496668641", "span_id": "30258397a1f56acf", "level": "info", "timestamp": "2026-12-02T05:09:28.848184Z"}
```

The `route="unmatched"` on the second line is the W1 record, before M4.7
fixed the label. The 2026-12-04 re-run writes the same completion line with
`route="/payments/process"`
(`{"method": "POST", "route": "/payments/process", "status_code": 500, "duration_ms": 1.016, "event": "request_completed", "trace_id": "11fd8455f258a23f11ca45dad08f9691", "timestamp": "2026-12-04T06:02:40.729754Z"}`).

By event — `{service_name="payments"} | json | event="fault_injected"` (2 of 5
returned lines; the window held 72 fault injections total per Loki's
`totalPostFilterLines`):

```json
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "trace_id": "2364d4a19808766bc4a82f7e55510f0c", "timestamp": "2026-12-02T05:09:31.034103Z"}
{"fault": "random_500s", "path": "/payments/process", "rate": 0.3, "event": "fault_injected", "trace_id": "e94ec916638c492a1176d7656bd11a21", "timestamp": "2026-12-02T05:09:31.318394Z"}
```

The lines name the fault itself: `fault=random_500s`, `rate=0.3`.

## Step 7 — Deploy

`{service_name="payments"} | json | event="deploy"` → `"result": []`.

No marker. **Not observable** — no deploy story; the probe and the 2xx flow
decide the partial-vs-total question.

## Direct probe

```bash
curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999
# → 404
```

404 → the app's own logic is alive and answering normally (unknown id, correct
semantic). Partial fault, not a broken process.

## Conclusion

| Field | Value |
|---|---|
| Service | payments |
| Route | `POST /payments/process` (in the trace span; metrics/log labels said `unmatched` in W1 — fixed in M4.7, see gotcha 1) |
| Cause category | fault — `random_500s` at rate 0.3, named verbatim in the `fault_injected` lines |
| Confidence | high. One result would flip it: the probe answering **500** together with **zero** app-route 2xx → `bad_deploy` |

## Look-alike discrimination

**Confused with:** `bad_deploy` — both fire `HighErrorRate` on all three
services and both fail `GET /orders` at the gateway.

**The signals that decided:** 2xx still flowing on `/payments/process`
(0.138 req/s observed), the probe returning 404 (not 500), and no deploy
marker in Loki. All three point to a partial route-level fault.

## Gotchas / gaps for M4.5

1. **Injected 500s lose the route label — closed in M4.7.** The fault
   middleware now resolves the route before answering, so faulted requests
   carry the real route in Prometheus metrics *and* in the
   `request_completed` log line (re-run 2026-12-04: 500s at 0.054 req/s under
   `http_route="/payments/process"`, 200s at 0.115 req/s on the same route;
   the log line's `route` field matches). Only a path no route ever matches
   still reads `unmatched` — pinned by `tests/test_fault_route_label.py`.
   Route conclusions can cite metrics directly; partial-vs-total is a direct
   route split.
2. **Upstream ratios are amplified, not origin ratios.** 30% at payments
   becomes ~51% at orders/gateway (two payments calls per `GET /orders`). A
   naive "highest error ratio is the culprit" rule mislocalizes.
3. **Tempo `/api/search` status gap — closed in M4.6.** The W1 zero-trace
   result was momentary search-index lag, not a defect: the re-run matched
   13/13 drill error traces, and W1's own spans already carried
   `STATUS_CODE_ERROR`. Keep the Loki `fault_injected` → `trace_id` →
   `GET /api/traces/<id>` path for traces younger than ~11 s, and pass
   `start`/`end` — without bounds the search covers only a recent window.
4. **TraceQL `status` is a named intrinsic.** `status = 2` is a hard error
   ("binary operations must operate on the same type"); the working form is
   `status = error`.
5. **`GET /api/traces/<id>` needs `Accept: application/json`**, otherwise
   Tempo returns protobuf.
6. **Alertmanager delivers one representative alert per group** (orders in one
   run, payments in another) with `fingerprint`, zero-time `endsAt`, and
   `startsAt = activeAt + for-duration`. The agent cannot assume which service
   the delivered payload names.
7. **Scrape traces drown real ones.** Prometheus `/metrics` scrapes every 15 s
   outnumbered request traces ~100:1; two hand-picked trace IDs were scrapes,
   and one hand-copied ID was truncated (31 of 32 hex chars). Extract IDs with
   a command, never by eye.

## Teardown

1. `python3 -m faults.run disable random_500s` (run during the session)
2. `curl -s localhost:8002/faults` → `[]` — confirmed after evidence capture
3. `curl -s localhost:9090/api/v1/alerts` → no firing alerts — the 5-minute
   window drained, stop condition 1 (**recovered**) holds.

---

# Worksheet 2 — `bad_deploy`

## Scenario

| Field | Value |
|---|---|
| Scenario id | `bad_deploy` |
| Fault + params | `bad_deploy`, no params, on payments |
| Date / time drill started | 2026-12-02 ~06:16 UTC (marker logged 06:15:59Z, alert `activeAt` 2026-12-02T06:16:50Z) |
| Drill command run | `FAULT_BAD_DEPLOY=true docker compose up -d payments` (the deploy), then `python -m faults.run run bad_deploy --no-disable` (traffic only) |

## Setup commands

1. Stack up and healthy: `docker compose ps` all `Up`; `curl -s localhost:8002/faults` → `[]`; `curl -s localhost:9090/api/v1/alerts` → `[]` (previous drill's 5-minute window fully drained).
2. The deploy itself — recreate payments with the fault baked into its
   environment (this is what makes the marker log; the runner's runtime
   `POST /faults` enable never does, because the marker only fires at boot):

   ```bash
   FAULT_BAD_DEPLOY=true docker compose up -d payments
   # Container observability-payments-1 Recreated / Started
   ```

3. `curl -s localhost:8002/faults` → `[{"fault":"bad_deploy","enabled":true,"params":{}}]` — the env var, not a POST, activated it.
4. Traffic: runner output:

   ```
   scenario: bad_deploy (payments/bad_deploy)
   traffic:  10x GET http://localhost:8000/orders every 0.2s
   fault on: http://localhost:8002/faults reports bad_deploy
   traffic done: {502: 10}
   fault stays on: disable with `python -m faults.run disable bad_deploy`
   ```

   All 10 gateway requests 502 — **total** failure, no 200s mixed in.

## Step 1 — Alert

`curl -s localhost:9090/api/v1/alerts` → `HighErrorRate` firing on **all
three services**, `activeAt` 2026-12-02T06:16:50Z on each. Webhook delivered
~14 s after firing, **one notification per service this time** (three
`alert_received` lines at 06:18:04, one alert each):

```json
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service_name": "payments", "severity": "warning"}, "startsAt": "2026-12-02T06:17:50.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "e5d7f581bdc45e27"}], "event": "alert_received", "timestamp": "2026-12-02T06:18:04.961296Z"}
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service_name": "orders", "severity": "warning"}, "startsAt": "2026-12-02T06:17:50.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "674bc148c7acd075"}], "event": "alert_received", "timestamp": "2026-12-02T06:18:04.953572Z"}
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "service_name": "gateway", "severity": "warning"}, "startsAt": "2026-12-02T06:17:50.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "49f823fb1fcea636"}], "event": "alert_received", "timestamp": "2026-12-02T06:18:04.960465Z"}
```

`startsAt` = `activeAt` + 1m (`for: 1m`); zero-time `endsAt` = "no end set
yet"; the payments `fingerprint` is the same `e5d7f581bdc45e27` as in the
`random_500s` drill — fingerprints are stable per (alert, service).

## Step 2 — Scope

5xx ratio per service
(`sum by (service_name) (rate(http_server_requests_total{http_response_status_code=~"5.."}[5m])) / sum by (service_name) (rate(http_server_requests_total[5m]))`):

```
orders   = 1.0
gateway  = 1.0
payments = 0.769
```

Request rate per service (`sum by (service_name) (rate(http_server_requests_total[5m]))`):

```
payments 0.044   orders 0.034   gateway 0.034
```

**One service or many? Partial or total? Still happening?** Many services
(relay symptoms again), but the failure is **total** — every real request
fails. orders and gateway sit at exactly 1.0; payments is diluted only by
exempt control paths (`/faults`, `/metrics`, `/healthz` still answer).

## Step 3 — Service

payments is the origin — same reasoning as Worksheet 1 (deepest service; the
amplification direction runs payments → orders → gateway). The extra signal
this time: upstream ratios at **1.0** mean nothing upstream succeeds, so the
fault must be on the shared dependency.

## Step 4 — Route

2xx by route on payments (`sum by (http_route) (rate(http_server_requests_total{service_name="payments",http_response_status_code=~"2.."}[5m]))`):

```
/faults            0.01   ← control path, exempt by design
/payments/process  0.0   ← zero real-route 2xx
```

5xx by route on payments:

```
unmatched  0.034   ← W2 record, before M4.7; the 5xx would now sit under each real route
```

**Total.** No 2xx on any real route. Combined with the probe result below,
the app itself is answering 500s, not failing to route.

## Step 5 — Trace

`trace_id` from a Loki `fault_injected` line, then
`curl -s -H 'Accept: application/json' localhost:3200/api/traces/<id>`:

| Field | Value |
|---|---|
| `trace_id` picked | `6cc8ea73e7f8cf72cfdc624d3b73c463` (from the `fault_injected` line) |
| Guilty span | payments SERVER `POST /payments/process`, 1.7 ms, `http=500`, `STATUS_CODE_ERROR` |

Span chain of the same trace, all `STATUS_CODE_ERROR`:

```
gateway  GET /orders                        → 502   8.9 ms
orders   GET /orders                        → 502   4.8 ms
orders   CLIENT POST /payments/process      → 500
payments SERVER POST /payments/process      → 500   1.7 ms   ← guilty, deepest
```

Note: the Tempo endpoint returns **OTLP batch JSON** (`{"batches":[...]}`),
not the Jaeger-style `{"data":[...]}` shape — a parser written for Worksheet
1's assumptions would find no spans.

## Step 6 — Logs

The failing line, by event —
`{service_name="payments"} | json | event="fault_injected"`:

```json
{"fault": "bad_deploy", "path": "/payments/process", "event": "fault_injected", "service": "payments", "trace_id": "6cc8ea73e7f8cf72cfdc624d3b73c463", "span_id": "eb69ca9a0cb5f391", "level": "info", "timestamp": "2026-12-02T06:16:49.498688Z"}
```

The lines name the fault: `fault=bad_deploy` on **every** request, no `rate`
field (vs `rate=0.3` for `random_500s`).

## Step 7 — Deploy

The marker query — `{service_name="payments"} | json | event="deploy"`:

```json
{"service": "payments", "git_sha": "badc0de", "fault": "bad_deploy", "event": "deploy", "trace_id": null, "span_id": null, "level": "info", "timestamp": "2026-12-02T06:15:59.650642Z"}
```

**Marker present**: a deploy at **06:15:59.650**, ~50 s before the first
failing request (06:16:49.498). This is the correlation an agent needs:
errors started right after a deploy of this exact service.

## Direct probe

```bash
curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999
# → 500
```

500 → the app fails requests it should answer fine (unknown id should be
404). The process is up (healthz/metrics/faults still work) but every real
request 500s — a broken app, not a broken route.

## Conclusion

| Field | Value |
|---|---|
| Service | payments |
| Route | every route — total failure (`POST /payments/process` seen in the trace) |
| Cause category | bad deploy — `event="deploy"` marker at 06:15:59Z with `git_sha=badc0de`, ~50 s before first failure; every real request 500s |
| Confidence | high. Marker + zero real-route 2xx + probe 500 all agree, and the marker is unique to this scenario. |

## Look-alike discrimination

**Confused with:** `random_500s` — both fire `HighErrorRate` on all three
services and both put 5xx on payments.

**The signals that decided:**

| Signal | random_500s (W1) | bad_deploy (W2) |
|---|---|---|
| Real-route 2xx | flowing (0.138 req/s) | **zero** |
| Probe `/payments/payment-999` | 404 | **500** |
| Deploy marker in Loki | absent | **present, ~50 s before first failure** |
| Failure shape | ~30% of process calls | 100% of every call |

Three independent signals separate them; any one alone would be enough to
flip the conclusion.

## Gotchas / gaps for M4.5

1. **The marker only exists because the deploy was real.** A runtime
   `POST /faults` enable never logs it (the lifespan already ran). In
   production this is correct — markers come from actual deploys — but the
   drill must use `FAULT_BAD_DEPLOY=true docker compose up -d payments`, and
   the agent should treat "marker present" as evidence of a deploy, not as a
   fault switch.
2. **Tempo `GET /api/traces/<id>` returns OTLP batch JSON**
   (`{"batches":[{resource, scopeSpans}]}`), not the Jaeger `{"data":[...]}`
   shape. Span durations live at `endTimeUnixNano - startTimeUnixNano`
   (nanoseconds); service names sit in each batch's resource attributes.
3. **Alertmanager delivery shape varies between runs** — one representative
   in the W1 run, one notification per service (three lines, same second) in
   this run. Fingerprints are stable across runs. The agent must handle
   "which services are affected" itself; the payload may under-report.
4. **The `http_route="unmatched"` label loss W1 saw is closed in M4.7** —
   the fault middleware resolves the route before answering, so injected 500s
   now carry each real route in metrics/logs. For `bad_deploy` that means the
   5xx split across every application route, with zero 2xx anywhere: the
   total-failure read gets *more* direct.
5. **Evidence timing:** with `for: 1m`, firing happens ~1 min after the bad
   deploy starts serving, and the webhook lands seconds after that. A drill
   that stops traffic early still fires — the 5-minute rate window holds the
   failures — but `group_interval` can batch delivery.

## Teardown

1. `docker compose up -d payments` (no env var → defaults to `false`) —
   container recreated clean; a runtime disable would NOT survive a restart
   while the env var says `true`.
2. `curl -s localhost:8002/faults` → `[]` — confirmed.
3. `curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999` → `404` — the good deploy answers correctly again.
