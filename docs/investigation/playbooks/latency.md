# Latency drills — completed worksheets (M4.3)

Both worksheets are complete, with evidence observed live on 2026-12-02.
The pair exists to prove one rule: **the guilty service is the span whose
self-time dominates.** "Slow itself" vs "slow because of a dependency" is
decided in step 5 by comparing a span's duration with its children's —
`slow_endpoint` and `dependency_timeout` both make `GET /orders` slow at the
gateway, and only the span math tells them apart.

---

# Worksheet 1 — `slow_endpoint`

## Scenario

| Field | Value |
|---|---|
| Scenario id | `slow_endpoint` |
| Fault + params | `slow_endpoint`, `seconds=3` on payments |
| Date / time drill started | 2026-12-02 ~12:19 UTC (alert `activeAt` 2026-12-02T12:19:20Z) |
| Drill command run | `python3 -m faults.run run slow_endpoint --no-disable --wait-alert` |

## Setup commands

1. Stack was down (all containers `exited`, Docker engine running):
   `docker compose up -d` — existing containers restarted, no rebuild
   needed. Polled until all targets `up=1`, Loki and Tempo `/ready`.
2. `curl -s localhost:8002/faults` → `[]`; `curl -s localhost:8001/faults` →
   `[]`; `curl -s localhost:9090/api/v1/alerts` → `{"alerts":[]}` — clean
   slate, the M4.2 windows had long drained.
3. Drill command above. Runner output:

```
scenario: slow_endpoint (payments/slow_endpoint)
traffic:  4x GET http://localhost:8000/orders every 0.5s
fault on: http://localhost:8002/faults reports slow_endpoint
traffic done: {200: 4}
alert wait: polling http://localhost:9090 for HighLatencyP99 (up to 180s)
alert: HighLatencyP99 is firing
fault stays on: disable with `python -m faults.run disable slow_endpoint`
```

`traffic done: {200: 4}` — every request still **succeeds**, just slowly.

## Step 1 — Alert

`curl -s localhost:9090/api/v1/alerts` (trimmed to labels/state/value):

```json
{"labels": {"alertname": "HighLatencyP99", "service_name": "payments", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:19:20.083442921Z", "value": "4.973549356475584e+00"}
{"labels": {"alertname": "HighLatencyP99", "service_name": "gateway", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:19:25.083442921Z", "value": "7.475e+00"}
{"labels": {"alertname": "HighLatencyP99", "service_name": "orders", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:19:30.083442921Z", "value": "7.475e+00"}
```

| Field | Value |
|---|---|
| `alertname` + state | `HighLatencyP99`, firing — on **all three services at once** (like HighErrorRate in the error drills) |
| `service_name` label | payments p99 4.97 s, orders 7.475 s, gateway 7.475 s |
| Firing since | 2026-12-02T12:19:20Z (payments first; gateway/orders ~5–10 s later) |
| Webhook payload | three delivered lines, one per service, ~15 s after firing |

Webhook lines (`docker compose logs webhook-receiver | grep alert_received`,
trimmed — timestamps 12:20:35 / 12:20:40 / 12:20:45):

```json
{"status": "firing", "alerts": [{"status": "firing", "labels": {"alertname": "HighLatencyP99", "service_name": "payments"}, "startsAt": "2026-12-02T12:20:20.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "5d1f145c72499c75"}], "event": "alert_received", "timestamp": "2026-12-02T12:20:35.102970Z"}
{"status": "firing", "alerts": [{"status": "firing", "labels": {"alertname": "HighLatencyP99", "service_name": "gateway"}, "startsAt": "2026-12-02T12:20:25.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "d11e3bf32ac3cd78"}], "event": "alert_received", "timestamp": "2026-12-02T12:20:40.076867Z"}
{"status": "firing", "alerts": [{"status": "firing", "labels": {"alertname": "HighLatencyP99", "service_name": "orders"}, "startsAt": "2026-12-02T12:20:30.083Z", "endsAt": "0001-01-01T00:00:00Z", "fingerprint": "3af1705f75801c9b"}], "event": "alert_received", "timestamp": "2026-12-02T12:20:45.075678Z"}
```

The annotation carries the p99 value itself ("99th percentile latency is
4.973s on payments") — the delivered payload is self-describing for latency.
`startsAt` = `activeAt` + 1m (`for: 1m`); zero-time `endsAt` = "no end set
yet"; one notification per service this run, staggered ~5 s apart.

## Step 2 — Scope

| Query | Result pasted |
|---|---|
| 5xx ratio per service | **NO RESULT** — the ratio query returns zero series: there is not a single 5xx anywhere |
| Request rate per service | payments 0.047, orders 0.020, gateway 0.020 req/s |
| p99 per service | payments 4.968 s, orders 7.475 s, gateway 7.475 s |
| `up == 0` | not run — every target `up=1` at drill start and `ServiceDown` never fired |

5xx ratio per service (full drill window):

```
NO RESULT — zero 5xx everywhere
```

Request rate per service:

```
orders:   0.020 req/s
payments: 0.047 req/s
gateway:  0.020 req/s
```

p99 per service (`histogram_quantile(0.99, sum(rate(http_server_request_duration_seconds_bucket[5m])) by (le, service_name))`):

```
payments: 4.968s   ← real duration is ~3.1 s, see gotcha 2 on bucket quantization
gateway:  7.475s   ← real duration is ~6.2 s
orders:   7.475s
```

**One service or many? Partial or total? Still happening?** All three
services are slow (relay latency, the latency twin of the error drills' relay
errors), the failure is **not a failure** — zero 5xx, everything answers 200 —
and traffic flows throughout. The p99 ladder already hints at the chain:
payments sits at ~5 s while the two upstream services sit at ~7.5 s, because
one `GET /orders` waits on **two sequential** 3 s payments calls.

## Step 3 — Service

Same chain-reading rule as the error drills, one level up: the deepest
service with the dominant signal is the suspect — every upstream span's
slowness is relayed wait. payments p99 ≈ 5 s vs orders/gateway ≈ 7.5 s is
consistent with "payments is slow itself and upstream stacks two of those
waits per request". Confirmed in step 5 by span self-time before naming it.

## Step 4 — Route

Requests by route × status on payments:

```
/faults            -> 200: 0.003 req/s   (the runner's enable POST)
/payments/process   -> 200: 0.034 req/s
```

p99 by route on payments:

```
/faults:            p99 = 0.036s
/payments/process:   p99 = 4.975s
```

| Failing route(s) | none — nothing fails; the **slow** route is `/payments/process` alone |
|---|---|
| Healthy route(s) | every route healthy; `/payments/process` is *slow but still 200* |

**Partial.** And a sharp contrast with the error drills: the delay fault
sleeps and then **lets the request through**, so FastAPI still matches the
route — the real `http_route="/payments/process"` label survives in metrics
*and* in the `request_completed` log line. No `unmatched` wrinkle here. The
route-level p99 query pins the slowness to exactly one endpoint.

## Step 5 — Trace

The TraceQL **duration search** — the new query this drill exists to prove:

```bash
curl -sG localhost:3200/api/search --data-urlencode 'q={ resource.service.name = "payments" && duration > 2s }'
```

Observed (trimmed) — **the search works** (the `status = error` search that
returned empty in the error drills was later re-verified as working too —
M4.6; the empty result had been search-index lag):

```json
{"traces":[{"traceID":"5fa4a4921a6a4a27268ae8f88d060b87","rootServiceName":"gateway","rootTraceName":"GET /orders","durationMs":6282,"spanSet":{"spans":[{"spanID":"edbf2520ff224e14","durationNanos":"3175628448"},{"spanID":"38d2e704aff03780","durationNanos":"3096018592"}],"matched":2}}]}
```

Two payments spans, ~3.18 s and ~3.10 s, matched directly — no
Loki `fault_injected` fallback needed for latency hunting.

| Field | Value |
|---|---|
| `trace_id` picked | `5fa4a4921a6a4a27268ae8f88d060b87` (from the duration search itself; `83d2cb4b…` from a `fault_injected` line gives the same picture) |
| Guilty span (name, duration, status) | payments SERVER `POST /payments/process`, 3175.6 ms and 3096.0 ms, `http.status_code=200`, span status unset |
| Self-time vs children's | **payments self-time = its whole duration** (children ≈ 0.1 ms); every upstream span's self-time is 2–3 ms |

Whole-trace span math, root to leaf (durations from
`endTimeUnixNano − startTimeUnixNano` on `GET /api/traces/<id>` with
`Accept: application/json`):

```
service  span                        duration   children    self
gateway  SERVER GET /orders           6282.9 ms  6280.7 ms     2.2 ms
gateway  CLIENT GET →orders           6280.6 ms  6278.5 ms     2.1 ms
orders   SERVER GET /orders           6278.5 ms  6275.1 ms     3.4 ms
orders   CLIENT POST →payments  #1    3177.6 ms  3175.6 ms     2.0 ms
payments SERVER POST /payments/proc   3175.6 ms     0.1 ms  3175.5 ms  ← slow itself
orders   CLIENT POST →payments  #2    3097.4 ms  3096.0 ms     1.4 ms
payments SERVER POST /payments/proc   3096.0 ms     0.1 ms  3095.9 ms  ← slow itself
```

**The rule, verified:** every relay span spends ~99.9 % of its time waiting
on children (self ≈ 2–3 ms); the two payments spans have no children and
their duration *is* self-time. Payments is slow **itself** — and its spans
still end successfully (`http.status_code=200`), ~3.1 s each.

## Step 6 — Logs

Everything payments logged for trace `83d2cb4b89f52878a614414acd96741b`
(`{service_name="payments"} | json | trace_id="…"`):

```json
{"fault": "slow_endpoint", "path": "/payments/process", "delay_seconds": 3.0, "event": "fault_injected", "service": "payments", "trace_id": "83d2cb4b89f52878a614414acd96741b", "span_id": "22cfceb40b26f913", "level": "info", "timestamp": "2026-12-02T12:19:27.285064Z"}
{"fault": "slow_endpoint", "path": "/payments/process", "delay_seconds": 3.0, "event": "fault_injected", "service": "payments", "trace_id": "83d2cb4b89f52878a614414acd96741b", "span_id": "e90df9c5bab0e398", "level": "info", "timestamp": "2026-12-02T12:19:27.283473Z"}
{"method": "POST", "route": "/payments/process", "status_code": 200, "duration_ms": 3080.847, "event": "request_completed", "service": "payments", "trace_id": "83d2cb4b89f52878a614414acd96741b", "timestamp": "2026-12-02T12:19:30.365821Z"}
{"method": "POST", "route": "/payments/process", "status_code": 200, "duration_ms": 3142.288, "event": "request_completed", "service": "payments", "trace_id": "83d2cb4b89f52878a614414acd96741b", "timestamp": "2026-12-02T12:19:27.283473Z"}
```

Two orders in one `GET /orders` → two `fault_injected` + two
`request_completed` lines, all `200`, `duration_ms` ≈ 3081/3142, route label
intact. The orders side of the same story:

```json
{"method": "GET", "route": "/orders", "status_code": 200, "duration_ms": 6208.303, "event": "request_completed", "service": "orders", "trace_id": "8162a0150cf3682e9db3c5fa91779ac2", "timestamp": "2026-12-02T12:19:43.401954Z"}
```

And the negative result that matters: `{service_name="orders"} | json |
event="payments_call_failed"` over the drill window → **zero lines**.
Orders never gave up on payments — it just waited.

## Step 7 — Deploy

`{service_name="payments"} | json | event="deploy"` → `"result": []`.

No marker. **Not observable** — and irrelevant here: nothing about this
incident suggests a change; the fault line names the cause directly.

## Direct probe

```bash
curl -s -o /dev/null -w '%{http_code} in %{time_total}s' localhost:8002/payments/payment-999
# → 404 in 0.004s
```

404, and **fast** — the app's own logic is alive and untouched; the fault
only delays `POST /payments/process`. Latency faults break nothing; they
only make you wait.

## Conclusion

| Field | Value |
|---|---|
| Service | payments |
| Route | `POST /payments/process` (label intact in metrics, logs, and trace) |
| Cause category | fault — `slow_endpoint` with `seconds=3`, named verbatim in `fault_injected` lines |
| Confidence | high. One result would flip it: `payments_call_failed reason=timeout` in orders' logs plus 504s at the gateway → `dependency_timeout` |

## Look-alike discrimination

**Confused with:** `dependency_timeout` — both fire `HighLatencyP99` on all
three services, both slow `GET /orders` to ~6 s at the gateway, both keep
payments answering (this drill) or at least receiving.

**The signals that decided** (both drills now run; every cell observed):

| Signal | slow_endpoint (W1) | dependency_timeout (W2) |
|---|---|---|
| Gateway status codes | all 200 | all 504 |
| 5xx anywhere | zero | 504s on orders and gateway (ratio 1.0) |
| payments SERVER span | completes, ~3.1 s, `http.status_code=200` | never answers within the caller's patience; span ~30 s, records `http=400` |
| orders CLIENT span | ~3.1 s wait, then success | ~10 s wait, ends in client timeout; its **child outlives it** |
| orders' logs | no `payments_call_failed` | `payments_call_failed`, `reason="timeout"` |
| The one-line rule | slow span's self-time = its duration, and it **succeeds** | slow span's self-time = its duration, but the **caller gives up first** |

## Gotchas / gaps for M4.5

1. **TraceQL `duration` search works; the `status` search's "broken" record
   was closed in M4.6.** The error-side empty result was momentary
   search-index lag, not a defect — re-run matched 13/13 drill error
   traces (~11 s lag on fresh ones). Phase 5's trace tool searches Tempo
   directly for both latency (`duration > Xs`) and errors
   (`status = error`), keeping the Loki `fault_injected` → trace-id →
   fetch-by-id path only as the fresh-trace fallback. Pass
   `start`/`end` always: the unbounded search covers only a recent window
   (M4.6).
2. **p99 is bucket-quantized.** Real durations 3.1 s / 6.2 s showed as p99
   4.97 s / 7.475 s — `histogram_quantile` interpolates inside the 5 s and
   7.5 s bucket edges. Read p99 as "which bucket", never as an exact latency;
   the exact number lives in the trace and the `duration_ms` log field.
3. **Delay faults keep the route label.** The fault middleware sleeps and
   returns `None`, so the request continues through routing — no
   `unmatched` wrinkle. (Answering faults used to lose the label; M4.7
   fixed that too.) Metrics and logs both carry `/payments/process`.
4. **Webhook delivered one notification per service** (three lines, ~5 s
   apart, fingerprints stable per (alert, service)) — same "don't trust the
   payload for scope" lesson as the error drills, now for latency.
5. **Old container logs persist across restarts.** `docker compose logs
   webhook-receiver` still contained M4.2's `resolved` deliveries from 06:21;
   filter by timestamp or you'll paste evidence from the wrong drill.
6. **Loki lines can lag minutes behind the request.** A `request_completed`
   line for the drill trace was missing on first query and appeared later.
   Re-query before writing "the service logged nothing" — absence at time T
   is not absence at T+2 min.
7. **Span status semantics:** the HTTP code lives in the `http.status_code`
   *attribute* (old semconv spelling, not `http.response.status_code`);
   the span `status` field is unset on success and `STATUS_CODE_ERROR` on
   faults. Don't use span `status` to detect a *successful* span.

## Teardown

1. `python3 -m faults.run disable slow_endpoint`
2. `curl -s localhost:8002/faults` → `[]` — confirmed immediately after.
3. Alert drain: the 5-minute rate window keeps p99 above 2 s for ~5 minutes
   after the last slow request; `HighLatencyP99` resolved once the window
   drained (confirmed before the next drill started — see Worksheet 2 setup).

---

# Worksheet 2 — `dependency_timeout`

## Scenario

| Field | Value |
|---|---|
| Scenario id | `dependency_timeout` |
| Fault + params | `dependency_timeout`, `seconds=30` on payments |
| Date / time drill started | 2026-12-02 ~12:25:52 UTC (first `fault_injected` 12:25:53.868Z, alert `activeAt` 2026-12-02T12:26:20Z) |
| Drill command run | `python3 -m faults.run run dependency_timeout --no-disable --wait-alert` |

## Setup commands

1. Worksheet 1's fault disabled and its 5-minute window fully drained:
   `curl -s localhost:9090/api/v1/alerts` → `[]` at 12:25:41Z (~6 minutes
   idle between the two drills, same separation rule as the error pair).
2. `curl -s localhost:8002/faults` → `[]` — clean slate.
3. Drill command above. Runner output:

```
scenario: dependency_timeout (payments/dependency_timeout)
traffic:  2x GET http://localhost:8000/orders every 1s
fault on: http://localhost:8002/faults reports dependency_timeout
traffic done: {504: 2}
alert wait: polling http://localhost:9090 for HighLatencyP99 (up to 180s)
alert: HighLatencyP99 is firing
fault stays on: disable with `python -m faults.run disable dependency_timeout`
```

`traffic done: {504: 2}` — both gateway requests answer **504** after
~10 s. Nothing waits 30 s for payments.

## Step 1 — Alert

`curl -s localhost:9090/api/v1/alerts` — **five firing alerts**, and the
shape is the inversion that makes this drill interesting:

```json
{"labels": {"alertname": "HighLatencyP99", "service_name": "orders",   "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:26:20.083442921Z", "value": "1e+01"}
{"labels": {"alertname": "HighLatencyP99", "service_name": "gateway",  "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:26:20.083442921Z", "value": "1e+01"}
{"labels": {"alertname": "HighLatencyP99", "service_name": "payments", "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:26:35.083442921Z", "value": "1e+01"}
{"labels": {"alertname": "HighErrorRate",  "service_name": "orders",   "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:26:20.083442921Z", "value": "1e+00"}
{"labels": {"alertname": "HighErrorRate",  "service_name": "gateway",  "severity": "warning"}, "state": "firing", "activeAt": "2026-12-02T12:26:20.083442921Z", "value": "1e+00"}
```

| Field | Value |
|---|---|
| `alertname` + state | `HighLatencyP99` **and** `HighErrorRate` both firing — the timeout turns into 504s, so the error alert fires too |
| `service_name` label | orders + gateway: both alerts, p99 10 s, 5xx ratio **1.0**; payments: latency only, 15 s late (pending during the drill, fired 12:27:35) |
| Firing since | 2026-12-02T12:26:20Z (payments 12:26:35Z) |
| Webhook payload | four firing lines at 12:27:35, one per (alert, service) |

Webhook lines (`docker compose logs --since 8m webhook-receiver | grep
alert_received`, trimmed to labels + fingerprint + timestamp):

```json
{"status": "firing", "alerts": [{"labels": {"alertname": "HighLatencyP99", "service_name": "orders"},  "fingerprint": "3af1705f75801c9b"}], "event": "alert_received", "timestamp": "2026-12-02T12:27:35.050721Z"}
{"status": "firing", "alerts": [{"labels": {"alertname": "HighErrorRate",  "service_name": "orders"},  "fingerprint": "674bc148c7acd075"}], "event": "alert_received", "timestamp": "2026-12-02T12:27:35.051425Z"}
{"status": "firing", "alerts": [{"labels": {"alertname": "HighLatencyP99", "service_name": "gateway"}, "fingerprint": "d11e3bf32ac3cd78"}], "event": "alert_received", "timestamp": "2026-12-02T12:27:35.051962Z"}
{"status": "firing", "alerts": [{"labels": {"alertname": "HighErrorRate",  "service_name": "gateway"}, "fingerprint": "49f823fb1fcea636"}], "event": "alert_received", "timestamp": "2026-12-02T12:27:35.052427Z"}
```

The same log window also held Worksheet 1's **resolved** deliveries
(12:25:35, `HighLatencyP99` orders/payments, `status: "resolved"`, real
`endsAt` 12:25:25/12:25:30, same fingerprints as their firing lines) — the
first time a resolved payload was actually observed, and it landed between
the two drills, proving the ~6-minute separation works.

## Step 2 — Scope

| Query | Result pasted |
|---|---|
| 5xx ratio per service | orders **1.0**, gateway **1.0**, payments **absent** (no 5xx series exists) |
| Request rate per service | orders 0.011, payments 0.017, gateway 0.011 req/s |
| p99 per service | orders **10 s**, gateway **10 s**, payments **10 s** — all pinned at the top finite bucket edge |
| `up == 0` | not run — every target `up=1`; `ServiceDown` never fired |

5xx ratio per service (full drill window):

```
gateway:  1.0000
orders:   1.0000
payments: (no result — zero 5xx; payments' own status is 400, not 5xx)
```

Request rate per service:

```
orders:   0.011 req/s
payments: 0.017 req/s
gateway:  0.011 req/s
```

p99 per service:

```
orders:   p99=10s
gateway:  p99=10s
payments: p99=10s
```

Two p99 sharp edges observed here:
- **Saturation:** payments' real requests take ~30 s, which overflows the
  histogram's highest finite bucket (10 s) — p99 silently clips to 10.
  "p99 = top bucket edge" means "at least this slow", and only the trace /
  `duration_ms` log field holds the true number.
- **Empty window → NaN:** before the first timeout landed, orders/gateway
  p99 read `NaN` (no samples in the 5-minute window). NaN means "no data",
  not "fast" — don't mistake it for healthy.

**One service or many? Partial or total? Still happening?** Every upstream
request fails (total at orders and gateway), the guilty service shows no
errors at all, and traffic keeps flowing while the runner polls.

## Step 3 — Service

The chain reading runs **backwards** here compared to the error drills:
the loudest services (orders/gateway at ratio 1.0) are relays, and the
service with *no* error alert is the culprit. The direction comes from
orders' own logs — `payments_call_failed` with `dependency="payments"` names
the next hop — and from the 504 status (a timeout answer, produced by orders
itself, not by payments). Step 5 confirms with span math before naming it.

## Step 4 — Route

Requests by route × status:

```
orders:   /orders          -> 504: 0.021 req/s   ← every real request times out
payments: /payments/process -> 400: 0.021 req/s   ← payments' own view: client gone
```

| Failing route(s) | orders: `/orders` answers 504; payments: `/payments/process` records 400 |
|---|---|
| Healthy route(s) | none during the drill — upstream is total; payments' 400s are "success" from its own logic's view (it finished, the client was gone) |

**Total at the relay, invisible at the origin.** Route labels stay intact
(the fault sleeps then passes the request through). The 400 on payments is
the trap: read in isolation it looks like client mistakes, but paired with
`duration_ms ≈ 30000` it means "I answered into a dead connection".

## Step 5 — Trace

Duration search first — `{ resource.service.name = "payments" && duration > 2s }`:

```json
{"traces":[
  {"traceID":"b169a6e8304555e49974d909683929ec","rootServiceName":"<root span not yet received>","durationMs":29998},
  {"traceID":"72e7e91cdb71ad5035f2556a9130f4b6","rootServiceName":"<root span not yet received>","durationMs":29998},
  {"traceID":"4d7e96ca20f34fe3edd2cb92864173a9","rootServiceName":"<root span not yet received>","durationMs":29999},
  {"traceID":"c92496be5f10336ffd90dd15a5b595e6","rootServiceName":"gateway","durationMs":6262},
  ...
]}
```

The search works and matches this drill's hanging spans (~30 s each) — but
note two things: it **also returned Worksheet 1's traces** (no time window
on the search — see gotcha 6), and the fresh traces show
`"<root span not yet received>"` (search-index lag; the full trace is
already fetchable by id).

| Field | Value |
|---|---|
| `trace_id` picked | `4d7e96ca20f34fe3edd2cb92864173a9` (from the `fault_injected` line; the search results above agree) |
| Guilty span (name, duration, status) | payments SERVER `POST /payments/process`, **29 999.7 ms**, `http.status_code=400`, span status unset — no children, all self-time |
| Self-time vs children's | payments: self = 29 999.6 ms. orders CLIENT: duration 10 020.6 ms with a child of 29 999.7 ms → **self = −19 979 ms** — the child outlives the parent |

Whole-trace span math, root to leaf:

```
service  span                        duration    children     self
gateway  SERVER GET /orders          10026.7 ms  10024.7 ms     2.0 ms   http=504 ERROR
gateway  CLIENT GET →orders           10024.7 ms  10022.8 ms     1.9 ms   http=504 ERROR
orders   SERVER GET /orders           10022.8 ms  10020.7 ms     2.1 ms   http=504 ERROR
orders   CLIENT POST →payments       10020.6 ms  29999.7 ms −19979.0 ms   http=—   ERROR  ← gave up at 10 s
payments SERVER POST /payments/proc  29999.7 ms      0.1 ms  29999.6 ms   http=400 unset  ← hung the full 30 s
```

**The rule, verified, plus its timeout corollary:** the guilty span is still
the deepest one whose self-time dominates (payments, ~30 s of pure
self-time). But the *mechanism* differs from W1, and the trace shows it:
the orders CLIENT span ends at 10 s in `STATUS_CODE_ERROR` with no http code
(no response ever arrived), while its child keeps running to 30 s. **A child
span longer than its parent means the caller gave up before the dependency
finished.** In W1 every parent comfortably contained its children.

## Step 6 — Logs

Three lines, one timestamp story — hang starts, caller gives up, payments
finishes alone (`{service_name=…} | json | trace_id="4d7e96ca…"` plus
orders' failure event):

```json
{"fault": "dependency_timeout", "path": "/payments/process", "delay_seconds": 30.0, "event": "fault_injected", "service": "payments", "trace_id": "4d7e96ca20f34fe3edd2cb92864173a9", "timestamp": "2026-12-02T12:25:53.868322Z"}
{"dependency": "payments", "order_id": "order-1", "reason": "timeout", "timeout_seconds": 10.0, "error": "timed out", "event": "payments_call_failed", "service": "orders", "trace_id": "4d7e96ca20f34fe3edd2cb92864173a9", "level": "error", "timestamp": "2026-12-02T12:26:03.887614Z"}
{"method": "POST", "route": "/payments/process", "status_code": 400, "duration_ms": 30001.023, "event": "request_completed", "service": "payments", "trace_id": "4d7e96ca20f34fe3edd2cb92864173a9", "timestamp": "2026-12-02T12:26:23.867903Z"}
```

Read the deltas: fault starts 12:25:53.868 → orders gives up 12:26:03.887
(**+10.02 s**, its own `timeout_seconds=10.0`) → payments finishes 12:26:23.868
(**+30.00 s**, the injected hang) with a 400 into a dead connection. One
trace id, three clocks, the whole incident.

## Step 7 — Deploy

`{service_name="payments"} | json | event="deploy"` → `"result": []`.

No marker. Not observable — and the fault line already names the cause.

## Direct probe

```bash
curl -s -o /dev/null -w '%{http_code} in %{time_total}s' localhost:8002/payments/payment-999
# → 404 in 0.004s
```

404, fast — the fault only hangs `POST /payments/process`; every other
route answers instantly. The app is alive; one call path is stuck.

## Conclusion

| Field | Value |
|---|---|
| Service | payments |
| Route | `POST /payments/process` — hangs 30 s past orders' 10 s client timeout |
| Cause category | dependency timeout — `dependency_timeout` (`seconds=30`), named verbatim in `fault_injected`; orders logs `payments_call_failed reason=timeout` and answers 504; gateway relays it |
| Confidence | high. One result would flip it: payments spans completing in ~3 s with `http.status_code=200` and no `payments_call_failed` in orders' logs → `slow_endpoint` |

## Look-alike discrimination

**Confused with:** `slow_endpoint` — both fire `HighLatencyP99` on all three
services, both make `GET /orders` take multiple seconds at the gateway, both
keep the route labels intact, and in both the guilty span is the deepest
one with all-self-time duration. The table in Worksheet 1 holds the full
comparison; the three signals that decide, in the order you'd meet them:

1. **Status codes:** W1 ends in 200s everywhere; W2 ends in 504s at
   orders/gateway (and fires `HighErrorRate` too).
2. **The caller's log:** W2 has `payments_call_failed reason=timeout` on
   orders; W1 has nothing — orders just waited and won.
3. **The trace's parent/child math:** W2's orders CLIENT span (10 s) is
   **shorter than its own child** (30 s) — the caller gave up; W1's parents
   contain their children with room to spare.

## Gotchas / gaps for M4.5

1. **The guilty service can be the quiet one.** payments raised *no*
   `HighErrorRate` (its status was 400, not 5xx) and its latency alert
   arrived 15 s after the upstream ones. An agent that localizes by "worst
   alert" lands on orders — the relay. Localize by chain position plus
   `*_call_failed` direction, confirm by span self-time.
2. **p99 saturates at the top finite bucket (10 s)** when real latencies
   (30 s) exceed the histogram range. "p99 = 10" here meant 30. True
   durations live in the trace and in `duration_ms`.
3. **p99 = NaN for an empty window** — "no data", not "fast".
4. **Negative self-time is a signal, not a bug.** orders CLIENT self-time
   read −19 979 ms because its child (payments, 30 s) outlived it (10 s).
   A span whose child is longer than itself means the caller timed out and
   walked away. Phase 5's span math must handle it explicitly.
5. **A timeout fires both alerts.** The 10 s wait becomes a 504 upstream,
   so `HighErrorRate` and `HighLatencyP99` fire together on the relays.
   Don't read "error alert fired" as "this is an error incident".
6. **Tempo `/api/search` has no time window.** The duration search matched
   this drill's traces *and* Worksheet 1's ~3 s traces — stale traces
   pollute results. Pass start/end bounds or filter client-side by
   timestamp; otherwise "traces found: 12" is 9 old and 3 current.
7. **`"<root span not yet received>"`** appears on freshly-ingested traces
   (search-index lag) — the trace is still complete when fetched by id.
8. **Resolved webhook deliveries observed for real** (between the drills):
   `status: "resolved"`, true `endsAt` (12:25:25/30), fingerprints identical
   to the firing lines. The M4.2 prediction "a later resolved delivery
   carries the real endsAt" is now observed fact.
9. **`docker compose logs` outlives the drill** — use `--since` or a
   timestamp filter; this container still holds M4.2's deliveries.

## Teardown

1. `python3 -m faults.run disable dependency_timeout`
2. `curl -s localhost:8002/faults` → `[]` — confirmed immediately after.
3. Alert drain: the 5-minute rate window keeps p99/ratio elevated for ~5
   minutes after the last hanging request completes; the closing
   `GET /api/v1/alerts` (no firing alerts) was taken once the window
   drained — see the M4.3 session note in `queries.md` (Q15 pattern).

