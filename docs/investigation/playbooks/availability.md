# Playbook worksheet — `ServiceDown` (availability)

> Filled live during the M4.4.2 drill, 2026-12-02. Every claim below sits
> next to the output it came from; nothing is reconstructed from memory.
> Unlike the other scenarios this one is **manual** — `ServiceDown` has no
> catalog entry because it is not an in-process fault, it is the container
> being gone.

## Scenario

| Field | Value |
|---|---|
| Scenario id | `ServiceDown` (manual — no `faults/catalog.json` entry, not a fault-framework fault) |
| Fault + params | `docker compose stop payments` — the container is stopped, nothing is injected |
| Date / time drill started | 2026-12-02 ~16:09:10Z (payments `Stopped`); baseline query at 16:09:04Z |
| Drill command run | `docker compose stop payments`, then 10 × `curl -o /dev/null -w '%{http_code}' localhost:8000/orders` |

## Setup commands

1. Baseline `up` (clean stack, no alerts — `curl -s localhost:9090/api/v1/alerts` → `{"alerts":[]}`):
   ```json
   {"status":"success","data":{"resultType":"vector","result":[
     {"metric":{"__name__":"up","instance":"orders:8001","job":"orders"},"value":[1796227744.996,"1"]},
     {"metric":{"__name__":"up","instance":"gateway:8000","job":"gateway"},"value":[1796227744.996,"1"]},
     {"metric":{"__name__":"up","instance":"payments:8002","job":"payments"},"value":[1796227744.996,"1"]}]}}
   ```
2. `docker compose stop payments` → `Container observability-payments-1 Stopped`
3. Drive traffic: `for i in 1 2 3 4 5 6 7 8 9 10; do curl -o /dev/null -w '%{http_code}\n' localhost:8000/orders; done`

## Step 1 — Alert

`curl -s localhost:9090/api/v1/alerts` — **five** alerts active at once, but only one names payments:

| Field | Value |
|---|---|
| `alertname` + state | `ServiceDown`, **firing**, severity **critical** |
| `service_name` label | **none** — the alert carries `instance="payments:8002"`, `job="payments"`. `ServiceDown` is a scrape alert; its labels are the target's, so a `service_name`-only reader finds nothing |
| Firing since | `activeAt 2026-12-02T16:09:15Z` (first failed scrape); `firing` from 16:09:45Z (`for: 30s` elapsed); `value: "0e+00"` |

```json
{"labels":{"alertname":"ServiceDown","instance":"payments:8002","job":"payments","severity":"critical"},
 "annotations":{"description":"Prometheus cannot scrape payments:8002 for 30s.","summary":"payments is down"},
 "state":"firing","activeAt":"2026-12-02T16:09:15.083442921Z","value":"0e+00"}
```

**Relay symptoms firing at the same time** (none of them names payments —
payments has no metrics left to evaluate an expression on):

| Alert | State | Labels | Value |
|---|---|---|---|
| `HighErrorRate` | firing | `service_name=gateway` | `1e+00` (100%) |
| `HighErrorRate` | firing | `service_name=orders` | `1e+00` (100%) |
| `HighLatencyP99` | firing | `service_name=gateway` | `4.975` |
| `HighLatencyP99` | firing | `service_name=orders` | `4.975` |

The latency alert firing is **not** noise: each failed request really does
take ~4 s (orders' httpx call to payments waits out a connection failure),
so p99 ≈ 4.975 s on both relays. Availability drills fire the whole board
except on the dead service itself.

**Webhook payload** — `ServiceDown` arrived as its own single-alert delivery
(critical severity groups separately; the four warning relays came in
separate later payloads):

```json
{"status": "firing", "receiver": "webhook", "alerts": [{"status": "firing",
 "labels": {"alertname": "ServiceDown", "instance": "payments:8002", "job": "payments", "severity": "critical"},
 "annotations": {"description": "Prometheus cannot scrape payments:8002 for 30s.", "summary": "payments is down"},
 "startsAt": "2026-12-02T16:09:45.083Z", "fingerprint": "88cf78d7fdf10783"}],
 "event": "alert_received", "service": "webhook-receiver", "timestamp": "2026-12-02T16:10:00.080418Z"}
```

## Step 2 — Scope

| Query | Result pasted |
|---|---|
| 5xx ratio per service | `gateway 1`, `orders 1` — **no payments series at all** (its series stopped existing when the process did; the division drops it, absence = dead) |
| Request rate per service | `gateway 0.0308`, `orders 0.0312` req/s — traffic flowing (my 10 curls), payments absent |
| p99 per service | `gateway 4.975`, `orders 4.975` — payments absent |
| `up == 0` | `payments 0` with `instance="payments:8002", job="payments"`; orders and gateway stay `1` |

```json
# up — the one query that names the dead service
{"metric":{"__name__":"up","instance":"payments:8002","job":"payments"},"value":[1796227810.344,"0"]}

# 5xx ratio — payments has no series to appear in
[{"metric":{"service_name":"gateway"},"value":[1796227906.173,"1"]},
 {"metric":{"service_name":"orders"},"value":[1796227906.173,"1"]}]

# request rate by service × status — only the relays carry 502s
[{"metric":{"http_response_status_code":"502","service_name":"gateway"},"value":[...,"0.032"]},
 {"metric":{"http_response_status_code":"502","service_name":"orders"},"value":[...,"0.033"]}]
```

**One service or many? Partial or total? Still happening?** The
*application-metric* view says two services (orders and gateway, both at
100% errors). The `up` view says one. Total, not partial — every request
fails, and the failing thing emits no data at all. Still happening at
capture time (payments still stopped).

## Step 3 — Service

Suspect service + why: **payments** — the deepest chain position, and the
only one `up == 0` names. The chain reading of the error ratio alone would
mislead: gateway and orders look worst *because payments is gone*, and
payments cannot even appear in its own ratio (no series). The direction is
confirmed by orders' logs — `payments_call_failed` names the dependency.
A `service_name` reading of step 1's alerts points at orders/gateway; the
scrape labels (`job`, `instance`) are what actually name payments. **This
label mismatch is the drill's sharpest edge.**

## Step 4 — Route

Route-splitting does not apply the usual way: payments has **no** request
series to split (dead process = no `/metrics`, no counters). On the relays
every route that touches payments fails:

```json
# rate by service × status — the only 5xx series anywhere, all of it relay
[{"http_response_status_code":"502","service_name":"gateway", "value":"0.032"},
 {"http_response_status_code":"502","service_name":"orders", "value":"0.033"}]
```

Gateway `GET /orders` direct evidence — 10 of 10 requests during the drill:

```text
502 × 10   (each request ~4 s end-to-end)
```

Partial or total: **total** — and "total" here means *the series are gone*,
not "every route errors". An empty result set for the suspect is itself the
finding; `random_500s`/`bad_deploy` show 100%-of-routes-but-series-present,
`ServiceDown` shows no series at all.

## Step 5 — Trace

TraceQL search was skipped (a dead service has no new spans to search);
the trace ID came from a Loki `payments_call_failed` line, then
`curl -s -H 'Accept: application/json' localhost:3200/api/traces/<id>`.

| Field | Value |
|---|---|
| `trace_id` picked | `5033fe4367c90d31797b2f379f63bef2` (from the 16:09:59Z `payments_call_failed`) |
| Guilty span (name, duration, status) | orders' `POST` **client** span to payments — `STATUS_CODE_ERROR`, **no `http.status_code` attribute at all** (the request never got an answer), ~3.85 s (16:09:55.413 → 16:09:59.261) |
| Self-time vs children's | n/a (error case, not latency): the deciding fact is structural — **no payments resource appears anywhere in the trace** |

Span inventory of that trace (every span, service by service):

```text
gateway | GET                       | CLIENT  | 502 | ERROR
gateway | GET /orders http send     | INTERNAL| 502 | ERROR
gateway | GET /orders http send     | INTERNAL|     |
gateway | GET /orders               | SERVER  | 502 | ERROR
orders  | GET /orders http send     | INTERNAL| 502 | ERROR
orders  | GET /orders http send     | INTERNAL|     |
orders  | GET /orders               | SERVER  | 502 | ERROR
orders  | POST                      | CLIENT  |     | ERROR   ← call to payments, never answered
```

Two services, one dead hop: the chain *ends* at the orders→payments client
span with no payments resource after it. Compare `dependency_timeout`,
where the payments span exists but outlives its parent — here there is no
payments span to outlive anything. That present-but-hung vs absent
distinction is the trace-level separator between the two "payments never
answers" scenarios.

## Step 6 — Logs

Loki, orders, the failing dependency — three of the ten, one per request:

```json
{"dependency": "payments", "order_id": "order-1", "reason": "error",
 "error": "[Errno -2] Name or service not known", "event": "payments_call_failed",
 "service": "orders", "trace_id": "5033fe4367c90d31797b2f379f63bef2",
 "level": "error", "timestamp": "2026-12-02T16:09:59.260175Z"}
{"...same shape..., "trace_id": "e299346becea1e1ca1077e14f6900d61", "timestamp": "2026-12-02T16:09:55.399899Z"}
{"...same shape..., "trace_id": "0ab9b02b3a6fcab0365439b869f6ee81", "timestamp": "2026-12-02T16:09:51.542759Z"}
```

What the lines say: `payments_call_failed`, `reason="error"`, and the
OS-level detail — `[Errno -2] Name or service not known`. A stopped
container vanishes from Docker's embedded DNS, so orders' failure is
**name resolution**, not connection-refused and not timeout. Three
different reasons in the wild: `timeout` = hung dependency (M4.3's L2),
`error` + Errno -2 = container gone (this drill), `error` + refused =
process dead but name resolvable.

`event="fault_injected"` — **not applicable**: nothing was injected; this
scenario is outside the fault framework entirely. In a real incident the
absence of `fault_injected` lines is expected and correct here.

## Step 7 — Deploy

`{service_name="payments"} | json | event="deploy"` → `{"resultType":"streams","result":[]}`

Marker present? **No — not observable.** No deploy marker correlates with
onset, and none should: nothing was deployed, the container was stopped.
Per the honesty rule, no deploy story is told. (Also note the marker is a
*boot* marker — a `docker compose stop` writes nothing, and the later
`docker compose up` restore writes a marker only if `FAULT_BAD_DEPLOY`
is set, which it is not.)

## Direct probe

`curl -o /dev/null -w '%{http_code}' --max-time 5 localhost:8002/payments/payment-999` → **`000`** (curl could not connect at all — no HTTP status exists).

Reading: `000`/connection-refused is its own category — 404 means "app
alive, id unknown" (`random_500s`), 500 means "process broken" (`bad_deploy`),
**000 means "nobody home"**. It distinguishes this from both error drills
in one probe, *if* you can reach the service's port at all (in a real
multi-host incident you would probe the container's own port, not the
compose-published one).

## Conclusion

| Field | Value |
|---|---|
| Service | payments (`up == 0`, `instance="payments:8002"`) |
| Route | none — the whole process is gone; there are no per-route signals |
| Cause category | **container down** (availability), caused here by `docker compose stop payments` |
| Confidence | **high** — the single result that would change it: a live application probe returning any HTTP status (000 → some other story, e.g. network partition rather than a stopped container) |

## Look-alike discrimination

Confused with: `memory_leak` (the other M4.4 availability-pair member —
also "payments unwell, alerts don't name it") and `dependency_timeout`
(orders also fails per-request waiting on payments).

The signal that decided:
- vs `memory_leak`: **`up`** — 1 (leaking, scrape fine) vs 0 (dead), and
  `HighErrorRate`/`HighLatencyP99` firing on the relays vs *no* alerts at
  all. Also the payments memory series: climbing (leak) vs **gone**
  (down).
- vs `dependency_timeout`: the orders log line's `reason` — `timeout`
  (hung, span exists, 30 s late answer into a dead connection) vs
  `error` + Errno -2 (name gone, **no payments span ever**), and the
  direct probe: payments answers 400 late (hung) vs 000 (down).

## Gotchas / gaps for M4.5

1. **`ServiceDown` carries no `service_name` label** — only `job`/`instance`. Any Phase 5 agent step that filters alerts by `service_name` will not see the only alert that names the guilty service. Gap: the agent must map `job`/`instance` → service for scrape alerts.
2. **A dead service disappears from its own error ratio** — `HighErrorRate`'s expression silently drops it (no series), so the alert board shows the *relays* as the sick ones. The agent cannot rank services by error ratio alone; `up` must run first in step 2.
3. **Availability drills fire the latency alert too** (~4 s per failed request → `HighLatencyP99` on relays). An alert-count or alert-type heuristic will misclassify this as a latency incident; the discriminator is `up == 0` + a `service_name`-less critical alert.
4. **`up` needs ~30 s + scrape cadence to fire** — `activeAt` 16:09:15Z, firing 16:09:45Z, webhook delivered 16:10:00Z. The agent should not conclude "container fine" from a fresh `up == 1` query seconds after a stop.
5. **The webhook groups critical separately** — `ServiceDown` arrived alone; the four relay warnings arrived in their own payloads up to 50 s later. Do not read payload arrival order as causality order.
6. **DNS vanishes with the container** (Errno -2, not connection-refused) — the error string depends on Docker's embedded DNS and would differ outside compose. Recorded so the Phase 5 log parser keys on `reason`/`event`, not the errno text.

## Teardown

1. `docker compose up -d payments` (after every row above held pasted evidence)
2. Recovery evidence (pasted below, captured ~40 s after restart):
   - `up` back to 1 for payments
   - `ServiceDown` resolving/resolved in `/api/v1/alerts`
3. Residual: `HighErrorRate` on orders and gateway keeps firing for the
   rest of its 5-minute rate window after payments returns (the 502s are
   still in the window) — expected, documented in the tracker's sequencing
   note; no action needed, no memory evidence captured while it lingers.

**Teardown evidence (pasted after restore):**

`docker compose up -d payments` → `Container observability-payments-1 Started`
(~16:12:15Z). First `up == 1` scrape at 16:12:51Z:

```json
{"metric":{"__name__":"up","instance":"payments:8002","job":"payments"},"value":[1796227971.299,"1"]}
```

`ServiceDown` resolved — gone from Prometheus `/api/v1/alerts` (only the
four relay warnings remained, `firing`, until their 5-minute windows
drain), and delivered as a resolved webhook payload at 16:13:00Z:

```json
{"status": "resolved", "receiver": "webhook", "alerts": [{"status": "resolved",
 "labels": {"alertname": "ServiceDown", "instance": "payments:8002", "job": "payments", "severity": "critical"},
 "startsAt": "2026-12-02T16:09:45.083Z", "endsAt": "2026-12-02T16:12:50.083Z",
 "fingerprint": "88cf78d7fdf10783"}],
 "event": "alert_received", "timestamp": "2026-12-02T16:13:00.067393Z"}
```

`endsAt 16:12:50` equals the first `up == 1` scrape minus eval cadence —
the alert's whole life is bracketed by the two `up` flips, fingerprint
stable across firing and resolved (same alert, not a re-grouped one).
Alertmanager `/api/v2/alerts` shows the four relay alerts `active` while
payments itself is gone from that list too — one more confirmation that
`ServiceDown` tracks the container and nothing else does.
