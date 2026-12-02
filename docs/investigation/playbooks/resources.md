# Playbook worksheet — `memory_leak`

> The silent-fault drill: no alert fires, no request fails, nothing looks
> broken in the error metrics. The only signal is payments' resident
> memory staircasing up while its relays stay flat — and the only reason
> it was found at all is that someone went looking. Every claim below has
> a pasted result next to it, captured while the drill ran
> (2026-12-02, 13:04–13:11 UTC).

## Scenario

| Field | Value |
|---|---|
| Scenario id | `memory_leak` (from `python -m faults.run list`) |
| Fault + params | `payments/memory_leak`, `bytes_per_request=1048576` (1 MiB retained per request) |
| Date / time drill started | 2026-12-02T13:04:00Z (baseline capture; fault on + traffic ≈ 13:04:23–13:04:41) |
| Drill command run | `python -m faults.run run memory_leak --no-disable` (no `--wait-alert` — this scenario has no expected alert) |

## Setup commands

1. Stack already up from the previous session: `docker compose ps` → all services `Up 43 minutes` (processes restarted ~12:21Z).
2. Clean alert state confirmed before touching anything: `curl -s localhost:9090/api/v1/alerts` → `{"status":"success","data":{"alerts":[]}}`
3. Fault state clean: `curl -s localhost:8002/faults` → `[]`
4. Baseline memory, all three services:

   ```bash
   curl -s -G localhost:9090/api/v1/query \
     --data-urlencode 'query=process_resident_memory_bytes'
   ```

   ```json
   {"status":"success","data":{"resultType":"vector","result":[{"metric":{"__name__":"process_resident_memory_bytes","instance":"orders:8001","job":"orders"},"value":[1796216654.226,"71061504"]},{"metric":{"__name__":"process_resident_memory_bytes","instance":"gateway:8000","job":"gateway"},"value":[1796216654.226,"70639616"]},{"metric":{"__name__":"process_resident_memory_bytes","instance":"payments:8002","job":"payments"},"value":[1796216654.226,"67883008"]}]}}
   ```

   Baseline: payments 67,883,008 B (64.7 MiB), orders 71,061,504 B
   (67.8 MiB), gateway 70,639,616 B (67.4 MiB).

5. The drill itself:

   ```
   $ python -m faults.run run memory_leak --no-disable
   scenario: memory_leak (payments/memory_leak)
   traffic:  50x GET http://localhost:8000/orders every 0.05s
   fault on: http://localhost:8002/faults reports memory_leak
   traffic done: {200: 50}
   fault stays on: disable with `python -m faults.run disable memory_leak`
   ```

   All 50 requests returned 200. The fault answers nothing, it just
   retains: `services/payments/faults.py` does
   `_leaked_memory.append(b"x" * size)` on every non-infra request, and
   nothing ever frees that list.

**Timing note:** "every 0.05s" is the sleep *between* requests, and the
runner drives traffic sequentially — each `GET /orders` also waits for
its own ~0.3 s response (two payments calls). The burst therefore ran
≈13:04:23→13:04:41 (~18 s), not 50×0.05 = 2.5 s. The 20-second span of
the memory climb below matches that, not the naive arithmetic.

## Step 1 — Alert

**Nothing fired — and that absence is the finding.** No rule in
`infra/prometheus/alert-rules.yml` watches memory, so a leak is silent by
design. But don't rubber-stamp it — run the check and read it:

```bash
curl -s localhost:9090/api/v1/alerts
```

| Field | Value |
|---|---|
| `alertname` + state | none firing — `{"alerts":[]}` (re-checked 13:10:19Z, after the rate window drained) |
| `service_name` label | n/a |
| Firing since | n/a |
| Webhook payload | none delivered |

**The honest nuance:** for ~5 minutes after the burst, `HighLatencyP99`
sat at **pending** — the leak traffic itself inflated latency:

```json
{"status":"success","data":{"alerts":[{"labels":{"alertname":"HighLatencyP99","service_name":"payments","severity":"warning"},"annotations":{"description":"99th percentile latency is 3.3723404255319247s on payments.","summary":"p99 latency above 2s on payments"},"state":"pending","activeAt":"2026-12-02T13:04:30.083442921Z","value":"3.3723404255319247e+00"},{"labels":{"alertname":"HighLatencyP99","service_name":"gateway","severity":"warning"},"annotations":{"description":"99th percentile latency is 5.8381342787502915s on gateway.","summary":"p99 latency above 2s on gateway"},"state":"pending","activeAt":"2026-12-02T13:04:30.083442921Z","value":"5.8381342787502915e+00"}]}}
```

It never reached firing because the rule needs `for: 1m` and the burst
lasted ~18 s. Lesson that generalizes: a *sustained* leak can surface as
a latency alert first (heap growth slows everything) — when a latency
alert has no error and no dependency story behind it, go check RSS.

## Step 2 — Scope

The four scope queries (run ~13:09Z, while the burst was still inside the
5-minute window), plus the one query this scenario is actually about.

| Query | Result pasted |
|---|---|
| 5xx ratio per service | `{"result":[{"metric":{"service_name":"gateway"},"value":[1796216962.484,"0"]},{"metric":{"service_name":"orders"},"value":[1796216962.484,"0"]}]}` — gateway 0, orders 0, **payments absent**. The PromQL division drops a service whose 5xx numerator is empty: payments restarted ~12:21Z and has served no 5xx since (its only non-2xx were the M4.3 400s), so the series doesn't exist in this process. Absence = zero errors. Gateway/orders show an explicit 0 because their 504 series from the 12:26 L2 drill still exists, flat. |
| Request rate per service | payments `0.3356`, orders `0.1695`, gateway `0.1695` req/s — exactly 2:1. Two payments calls per `GET /orders`: 100 calls ÷ ~300 s window. |
| p99 per service | during the burst: payments 3.37 s, gateway 5.84 s (the pending alert's own values above); at 13:10Z, window drained: `NaN` on all three — no samples, not "fast" (the known p99 sharp edge) |
| `up == 0` | `{"status":"success","data":{"resultType":"vector","result":[]}}` — everything up |
| **resident memory — the signal** | the range query below |

### The memory climb — one range query, the whole story

```bash
curl -s -G localhost:9090/api/v1/query \
  --data-urlencode 'query=process_resident_memory_bytes{job=~"gateway|orders|payments"}[5m]'
```

**Sharp edge first:** `process_*` metrics carry the scrape labels `job`
and `instance` — **not** `service_name`. The planned query
`process_resident_memory_bytes{service_name="payments"}` returns
`{"result":[]}` silently (verified at 13:04:00Z, baseline). Select by
`job`.

Read as before → after (samples every 5 s; scrape interval is 5 s):

| Service | Before (flat through 13:04:19) | After (plateau from 13:04:44) | Δ |
|---|---|---|---|
| payments | 67,883,008 B (64.7 MiB) | 173,809,664 B (165.6 MiB) | **+105,926,656 B ≈ +101 MiB** |
| orders | 71,061,504 B | 71,553,024 B | +0.5 MiB |
| gateway | 70,508,544 B | 70,897,664 B | +0.4 MiB |

payments' actual climb, from the range query's result:

```
13:04:19  67,883,008   ← last flat sample
13:04:24  69,849,088
13:04:29  101,982,208
13:04:34  131,866,624
13:04:39  167,518,208
13:04:44  173,809,664   ← plateau, flat for the rest of the range
```

One service or many? **One** — payments moved ~101 MiB while its relays
moved under half a MiB each; that contrast *is* the localization.
Partial or total? Not applicable — no request failed anywhere. Still
happening? No — traffic stopped at 13:04:41 and the series plateaued;
the leaked bytes stay resident (nothing frees them short of a restart).

## Step 3 — Service

Suspect: **payments.** The memory series moved only there — +101 MiB vs
<0.5 MiB on orders and gateway. The relays are innocent by contrast:
they carried the same 50 requests (the request-rate row above) and
their RSS didn't move. Chain position agrees — payments is the deepest
service this traffic touches.

## Step 4 — Route

No failing route — every request returned 200. The leak is not
route-specific either: the fault retains on every non-infra request, so
all routes leak; the drill's traffic only ever hits
`POST /payments/process`:

```json
{"method": "POST", "route": "/payments/process", "status_code": 200, "duration_ms": 184.868, "event": "request_completed", "service": "payments", "trace_id": "e9ae194ec664580008a87a8e4d21f3f9", "span_id": "2a5c1f064582bf74", "level": "info", "timestamp": "2026-12-02T13:04:40.692491Z"}
{"method": "POST", "route": "/payments/process", "status_code": 200, "duration_ms": 94.816, "event": "request_completed", "service": "payments", "trace_id": "e9ae194ec664580008a87a8e4d21f3f9", "span_id": "5a93f82bb5b928f2", "level": "info", "timestamp": "2026-12-02T13:04:40.788929Z"}
```

Side observation: those payments calls took ~95–185 ms during the burst;
a healthy payments call is single-digit milliseconds. The 1 MiB
allocation itself is trivial — the *growing heap* is what slows the calls
(consistent with GC pressure; mechanism not verified in this drill). It
only mattered here as the step-1 p99 blip.

## Step 5 — Trace

Nothing failed, so there is no guilty span to hunt. The step-4 log rows
stand in as the trace evidence: one trace id
(`e9ae194ec664580008a87a8e4d21f3f9`) covers one `GET /orders`, both
payments spans 200, and their span_ids match the two `fault_injected`
lines in step 6 — each injection pairs with its own completed request.
A Tempo search was not run: with zero errors and nothing fired, a trace
would add nothing this worksheet doesn't already hold.

## Step 6 — Logs

```logql
{service_name="payments"} | json | event="fault_injected"
```

The query's own stats counted `totalPostFilterLines: 100` — two per
`GET /orders`, hence the catalog's "~2 MiB per order". Two of them:

```json
{"fault": "memory_leak", "path": "/payments/process", "bytes": 1048576, "event": "fault_injected", "service": "payments", "trace_id": "e9ae194ec664580008a87a8e4d21f3f9", "span_id": "2a5c1f064582bf74", "level": "info", "timestamp": "2026-12-02T13:04:40.508729Z"}
{"fault": "memory_leak", "path": "/payments/process", "bytes": 1048576, "event": "fault_injected", "service": "payments", "trace_id": "e9ae194ec664580008a87a8e4d21f3f9", "span_id": "5a93f82bb5b928f2", "level": "info", "timestamp": "2026-12-02T13:04:40.695795Z"}
```

What the lines say: `fault_injected` with `fault="memory_leak"`,
`bytes=1048576` — the fault names itself. In a drill that's expected.
In a *real* leak there is no such line — which is exactly what makes a
real one silent; then the memory series is the only witness.

## Step 7 — Deploy

```logql
{service_name="payments"} | json | event="deploy"
```

`{"result":[]}`, `totalPostFilterLines: 0` — **marker absent.** Payments
restarted ~12:21Z without the bad-deploy env, and nothing deployed
since. Correctly so: this is a runtime fault, not a deploy. No deploy
story.

## Direct probe

```bash
curl -s -o /dev/null -w '%{http_code}\n' localhost:8002/payments/payment-999
# → 404
```

404 — the app's own logic is alive and answering with correct semantics.
A resource fault inside a healthy process, not a broken one.

## Conclusion

| Field | Value |
|---|---|
| Service | payments |
| Route | n/a — the fault retains on every non-infra request; observed on `POST /payments/process` |
| Cause category | resource — memory retained per request (`memory_leak`, 1 MiB × 100 calls) |
| Confidence | high — the range query shows +101 MiB on payments alone with relays flat, 100 `fault_injected` lines name the fault, and the plateau persists after disable. The one paste that would change it: orders' or gateway's RSS climbing in lockstep (would mean shared pressure, not one service's leak). |

## Look-alike discrimination

Confused with: **`ServiceDown`** (the availability pair —
`playbooks/availability.md`, drilled in M4.4.2) and with **"no incident
at all."**

The signals that decide:

- vs `ServiceDown`: here `up == 1` on every scrape, all traffic is 200,
  and the probe answers 404 with app logic intact. A stopped service
  fails its scrape — whether its RSS series vanishes with it is M4.4.2's
  drill to verify, not this worksheet's claim.
- vs no incident: the *shape* of the memory series — flat before,
  climbing in lockstep with traffic, plateau after — plus (in a drill)
  the `fault_injected` line. A healthy service's RSS wobbles a few MiB;
  it does not staircase up 101 MiB in 20 s.

No confusion with the error pair is possible: `random_500s` and
`bad_deploy` fire `HighErrorRate`; this fires nothing.

## Gotchas / gaps for M4.5

1. **No memory alert.** Nothing in `alert-rules.yml` watches
   `process_resident_memory_bytes`; the scenario's silence is by design.
   A real leak is only found by someone — or some tool — that looks at
   RSS unprompted. Phase 5 needs a memory rule/panel or an explicit
   "check resources" step in the loop.
2. **No memory panel.** The only dashboard,
   `infra/grafana/dashboards/milestone-1.json`, contains no memory metric
   at all (grep for `process_resident|memory` over `infra/grafana/` →
   no matches). Grafana cannot show this drill.
3. **`process_*` metrics have no `service_name` label** — they carry
   `job`/`instance` from the scrape config. The "obvious" query
   `{service_name="payments"}` returns empty silently. Select by `job`.
4. **The 5xx-ratio division hides healthy services.** A service with no
   5xx series since its process started disappears from the ratio result
   instead of showing 0 (payments in this drill). Absence means zero —
   read it that way, and know why the others show an explicit 0
   (stale-but-present series from an older drill).
5. **The runner's cadence is sequential.** "every 0.05s" is the sleep
   between requests; each request also waits ~0.3 s for its response, so
   a "2.5 s" burst really spans ~18 s. Time your expectations against
   response + sleep.
6. **Two payments calls per order.** The catalog's "~2 MiB per
   `GET /orders`" is 2 × 1 MiB: each order triggers two
   `POST /payments/process` calls (confirmed three ways: the 2:1 request
   rate, 100 `fault_injected` lines for 50 orders, two lines per trace
   id).
7. **A leak casts a latency shadow.** During the burst payments calls ran
   ~95–185 ms and p99 hit 3.37 s — enough for `HighLatencyP99` to sit
   *pending* for ~5 min. A sustained leak could fire the latency alert
   first.
8. **Teardown ≠ recovery.** Post-disable, payments RSS was 175,734,784 B
   (~167.6 MiB) — the leak is never freed; only a restart reclaims it.

## Teardown

1. `python -m faults.run disable memory_leak`

   ```
   http://localhost:8002/faults: no active faults
   ```

2. `curl -s localhost:8002/faults` → `[]` — fault off, confirmed.

3. Post-disable memory (the plateau persists, by design — see gotcha 8):

   ```json
   {"metric":{"__name__":"process_resident_memory_bytes","instance":"payments:8002","job":"payments"},"value":[1796217085.670,"175734784"]}
   ```

   (orders 71,364,608 and gateway 70,680,576 in the same response —
   still flat.)
