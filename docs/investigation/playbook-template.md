# Playbook worksheet — `<scenario id>`

> Copy this file to `docs/investigation/playbooks/<topic>.md`, one worksheet
> per scenario. Fill it top-to-bottom **while the drill runs** — paste each
> result the moment you see it, before moving to the next step. Every claim
> gets a pasted result next to it; prose alone is not evidence. If a step is
> not observable in this stack, write "not observable" and move on — never
> invent a story.

## Scenario

| Field | Value |
|---|---|
| Scenario id | <!-- from `python -m faults.run list` --> |
| Fault + params | <!-- e.g. `random_500s`, `rate=0.3` --> |
| Date / time drill started | <!-- wall-clock time, not "10 minutes ago" --> |
| Drill command run | <!-- exact command including flags --> |

## Setup commands

<!-- Everything you ran to get here, verbatim, in order. A future session
     must be able to reproduce the drill from this list alone. -->

1.
2.

## Step 1 — Alert

<!-- Run: curl -s localhost:9090/api/v1/alerts -->

| Field | Value |
|---|---|
| `alertname` + state | <!-- e.g. HighErrorRate, firing --> |
| `service_name` label | |
| Firing since | <!-- the `activeAt` timestamp --> |
| Webhook payload | <!-- the `alert_received` line from webhook-receiver, if the alert was delivered --> |

## Step 2 — Scope

<!-- The four queries from README.md step 2. One row per query. -->

| Query | Result pasted |
|---|---|
| 5xx ratio per service | |
| Request rate per service | |
| p99 per service | |
| `up == 0` | |

One service or many? Partial or total? Still happening?

## Step 3 — Service

<!-- The chain reading of the step-2 ratio: the origin is the deepest
     misbehaving service; upstream failures are relay symptoms. -->

Suspect service + why (chain position, relay symptoms):

## Step 4 — Route

<!-- Run: sum by (http_route) (rate(http_server_requests_total{service_name="<suspect>", http_response_status_code=~"5.."}[5m])) -->

| Failing route(s) | |
|---|---|
| Healthy route(s) | |

Partial or total? Paste the ratio that shows it — this is one of the two
discriminators.

## Step 5 — Trace

<!-- TraceQL: { resource.service.name = "<suspect>" && status = error }
     (status compares to the NAMED value error, never a number). If the search
     returns no traces, take the trace_id from a fault_injected log line.
     then: curl -s -H 'Accept: application/json' localhost:3200/api/traces/<trace_id> -->

| Field | Value |
|---|---|
| `trace_id` picked | |
| Guilty span (name, duration, status) | |
| Self-time vs children's | <!-- latency drills: this decides "slow itself" vs "slow dependency" --> |

## Step 6 — Logs

<!-- {service_name="<suspect>"} | json | trace_id="<trace_id from step 5>"
     plus, if a drill is running: | json | event="fault_injected" -->

Pasted lines for that trace:

<!-- What did the lines say? fault_injected / stack trace / *_call_failed /
     nothing notable -->

## Step 7 — Deploy

<!-- {service_name="<suspect>"} | json | event="deploy" -->

Marker present? Timestamp vs first failing request:

<!-- If absent: write "not observable" — do not invent a deploy story. -->

## Direct probe

<!-- curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999
     (adjust host/port for other services) -->

Status code + what it means (404 → app logic alive; 500 → process broken):

## Conclusion

| Field | Value |
|---|---|
| Service | |
| Route | |
| Cause category | <!-- fault / bad deploy / dependency / resource / container down --> |
| Confidence | <!-- high/medium + the one pasted result that would change it --> |

## Look-alike discrimination

<!-- The paired drills exist exactly for this. Which scenario could this be
     confused with, and which single signal told them apart? -->

Confused with:

The signal that decided:

## Gotchas / gaps for M4.5

<!-- Anything the stack could not show: missing alert, missing panel, absent
     marker. These feed docs/investigation/agent-requirements.md (M4.5). -->

1.

## Teardown

<!-- The exact disable/restore commands you ran, with the confirmation you
     saw (GET /faults output or container status). Do this only after every
     row above holds pasted evidence. -->

1.
