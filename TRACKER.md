# Tracker — last updated 2026-12-02

## Phase status
| Phase | Name | Status |
|---|---|---|
| 0 | Concepts | ✅ Done |
| 1 | Repo skeleton + CLAUDE.md | ✅ Done |
| 2 | Milestone 1 — one request fully visible | ✅ Done (M1.1–M1.11) |
| 3 | Expand and break things | ✅ Done (M3.1–M3.9) |
| 4 | Detection and localization by hand | ✅ Done (M4.1–M4.5) |
| 5 | Agent tools | ⬜ |
| 6 | Raw agent loop | ⬜ |
| 7 | Evals | ⬜ |
| Stretch | Kubernetes, PagerDuty, auto-remediation | ⬜ |

## Phase 4 — Detection and localization by hand, split into small steps

Phase 4 builds no new features. You take each fault from Phase 3, investigate it manually (Grafana + the Prometheus/Loki/Tempo HTTP APIs, no helper code), and write down the queries and decision rules you used. That written record becomes the specification for the agent's tools in Phase 5. Each practice step pairs two faults that look similar but must be told apart — that discrimination is the skill the agent needs.

**Definition of done (whole phase):**
- [x] Every HTTP-toggle fault scenario runs end-to-end with `python -m faults.run run <scenario>` (bad_deploy additionally needs the env-var recreate — documented in its catalog entry)
- [x] Each fault scenario has a completed worksheet with observed evidence (the query and its result), not just "done"
- [x] `ServiceDown` drilled manually (`docker compose stop payments`) and documented
- [x] Every query in `docs/investigation/queries.md` was executed against the live stack
- [x] `docs/investigation/agent-requirements.md` maps every scenario to a decision rule and a tool contract
- [x] `pytest -q` passes; `ruff check .` clean (119 passed, 2026-12-02)

**Out of scope (do not build in Phase 4):** agent tools (Phase 5), the agent loop (Phase 6), evals (Phase 7), new services or faults, auto-remediation, Kubernetes, PagerDuty.

**Step index:**
| Step | Scope | Status |
|---|---|---|
| M4.1 | Drill runner + scenario catalog | ✅ |
| M4.2 | Investigation method + error drills (`random_500s`, `bad_deploy`) | ✅ |
| M4.3 | Latency drills (`slow_endpoint`, `dependency_timeout`) | ✅ |
| M4.4 | Silent and availability drills (`memory_leak`, `ServiceDown`) | ✅ |
| M4.5 | Agent contract, gaps, results | ✅ |

### M4.1 — Drill runner + scenario catalog ✅
- **Build:** `faults/__init__.py`, `faults/catalog.json` (one entry per drill: id, service, fault, params, traffic to drive, expected symptom), `faults/run.py` CLI with `list`, `enable`, `disable`, `run`. `run` enables a fault, drives traffic, optionally waits for the alert, then disables — or keeps it on with `--no-disable` so you can investigate in Grafana. Use JSON, not YAML: stdlib only, and PyYAML is dev-only.
- **Scope guard:** the runner is scenario control and traffic only. It does not query metrics, logs or traces — investigation stays manual, which is the point of the phase.
- **Tests:** `tests/test_fault_catalog.py` — catalog is valid; every entry names a fault actually registered by the target service; enable/disable reach `/faults` and are idempotent. Add `"."` to pytest `pythonpath` in `pyproject.toml` so tests can import `faults`.
- **Done when:** `python -m faults.run list` shows every scenario; enable/disable verified against the live service's `GET /faults`; tests pass; `ruff check .` clean.

### M4.2 — Investigation method + error drills ✅

**Goal:** write down how a human finds this class of fault, then prove it with two live drills whose evidence is pasted into the worksheets. This section becomes the specification the Phase 5 tools must satisfy.

**Deliverables:**
- `docs/investigation/README.md` — the fixed order: alert → scope → service → route → trace → logs → deploy.
- `docs/investigation/queries.md` — concrete PromQL/LogQL/TraceQL, each with what it tells you, the command that runs it, and the result observed during the drills.
- `docs/investigation/playbook-template.md` — blank worksheet.
- `docs/investigation/playbooks/errors.md` — completed worksheets for `random_500s` (`rate=0.3`) and `bad_deploy`.

**The lesson:** partial errors on one route (`http_route="/payments/process"`) vs every request failing; and the `deploy` log marker in Loki that correlates the bad deploy. The two discriminators to prove:
- **Partial vs total:** random_500s leaves 2xx responses and `GET /payments/payment-999` still returns 404; bad_deploy has zero 2xx and that probe returns 500.
- **The marker:** `{service_name="payments"} | json | event="deploy"` exists only for bad_deploy.

**Problem found while planning — settled in M4.2.4 (compose fix applied, fallback not needed).** `bad_deploy` logs its `deploy` marker only at process boot (`services/payments/faults.py`, via the lifespan), but the runner enables faults at runtime through `POST /faults`. So `python -m faults.run run bad_deploy` never writes the marker, and the catalog's claim that Loki holds it was false. Applied fix:
1. `docker-compose.yml` — added `FAULT_BAD_DEPLOY: ${FAULT_BAD_DEPLOY:-false}` to the payments environment (guarded by `tests/test_infra_configs.py::test_payments_receives_bad_deploy_fault_env`).
2. The drill runs as a real deploy: `FAULT_BAD_DEPLOY=true docker compose up -d payments`, which recreates the container and logs the marker at boot.
3. `faults/catalog.json`'s `bad_deploy.expected_symptom` now describes that sequence.

**Done when:** both worksheets hold real observed evidence (the query *and* its result), every query in `queries.md` was executed against the live stack, and re-running either drill using only the doc reproduces the same conclusion.

**Session checklist** — one box per session; tick it here before stopping. Read this file plus only the files named in the box.

- [x] **M4.2.1 — Method doc (no Docker needed).** Write `docs/investigation/README.md`: the seven-step order, and for each step the question it answers, where to look, and what to do next. Add the two discriminators above, stop conditions, and a note that this file is the Phase 5 spec. *Done when:* the order matches this tracker and the doc is readable without opening the repo.
- [x] **M4.2.2 — Worksheet template (no Docker needed).** Write `docs/investigation/playbook-template.md` with sections: scenario, setup commands, alert, scope, service, route, trace, logs, deploy, conclusion/confidence, gotchas, look-alike discrimination. *Done when:* a future session can fill it top-to-bottom without inventing fields.
- [x] **M4.2.3 — Stack + `random_500s` drill.** *(done 2026-12-02 — worksheet filled with live evidence in `docs/investigation/playbooks/errors.md`; new gaps for M4.2.5: Tempo `/api/search` returns empty, injected 500s carry `http_route="unmatched"`, Alertmanager delivers one group representative.)* Start Docker Desktop, `docker compose up -d --build`, wait until targets are `up`. Run `python -m faults.run run random_500s --no-disable --wait-alert`. Capture for the worksheet: firing `ALERTS` and the webhook payload, 5xx ratio per service and per route, request rate, one real trace ID with its spans, the failing log lines, and `curl -o /dev/null -w '%{http_code}' localhost:8002/payments/payment-999` (expect 404). Disable the fault. Paste real output into `playbooks/errors.md`. *Done when:* the worksheet's conclusion is supported by pasted evidence, not prose.
- [x] **M4.2.4 — `bad_deploy` decision + drill.** *(done 2026-12-02 — compose fix applied and drilled live; worksheet filled in `docs/investigation/playbooks/errors.md`; marker observed at 06:15:59Z, ~50 s before the first failing request; new gaps for M4.2.5: Tempo returns OTLP batch JSON, Alertmanager delivery shape varies per run.)* Apply the recommended compose fix (or the fallback), start payments as a bad deploy, drive traffic with `python -m faults.run run bad_deploy --no-disable`, and capture the same evidence plus `{service_name="payments"} | json | event="deploy"` and the direct probe (expect 500). Restore with `docker compose up -d payments`. Fill the second worksheet. If the compose fix is used, add the config test in `tests/test_infra_configs.py` and update the catalog wording. *Done when:* the marker is shown with its timestamp next to the first failing request.
- [x] **M4.2.5 — Consolidate + verify.** *(done 2026-12-02 — `queries.md` written from both worksheets: 15 executed queries, each with its command and observed result; new sharp edge found while consolidating: webhook-receiver logs are not in Loki, delivered payloads are read via `docker compose logs webhook-receiver`; `pytest -q` 119 passed, `ruff check .` and `ruff format --check` clean.)* Move every executed query into `queries.md` with its run command and observed result. Run `pytest -q`, `ruff check .`, and `ruff format --check` on touched files. Tick M4.2, its step-index row, and the Done list; set Next to M4.3. *Done when:* the phase DoD items for this step are all true.

**Sequencing note:** M4.2.3 and M4.2.4 must be separated by ~6 minutes idle. The alert uses a 5-minute rate window, so a back-to-back drill would inherit the previous firing alert and make the evidence ambiguous.

**Session hygiene (for the 80k budget):**
- One session = one checkbox. Do not read the whole repo; read this file and the files the box names.
- Paste evidence into `playbooks/errors.md` as you go, so later sessions never re-run a drill.
- Before stopping: tick the box, and if you stop mid-box add a one-line "where I stopped" note. Never leave an unverified claim in a doc.

### M4.3 — Latency drills ✅
- **Build:** `docs/investigation/playbooks/latency.md` and worksheets for `slow_endpoint` (fixed 3 s delay) and `dependency_timeout`. Extend `queries.md` with per-service p99 and a TraceQL duration search.
- **The lesson:** the guilty service is the span whose self-time dominates. For `slow_endpoint`, payments is slow itself; for `dependency_timeout`, orders waits 10 s on payments, logs `payments_call_failed`, and gateway answers 504. Tell "slow itself" apart from "slow dependency" by comparing a span's duration with its children's.
- **Verified:** the written rule correctly classifies both scenarios, backed by traces actually pulled during the drills.

*(done 2026-12-02 — both worksheets filled with live evidence in `playbooks/latency.md`; `queries.md` extended with Q16–Q19 (p99 per service, p99 by route, TraceQL duration search, `payments_call_failed`); README gained the latency discriminator table plus updated step-5 queries and sharp edges. New sharp edges for M4.5: the TraceQL `duration` search works while `status` search still returns empty (latency has a direct Tempo path, errors need the Loki fallback); `/api/search` takes no time window so old drills' traces pollute; p99 clips to the 10 s bucket ceiling when real latency is 30 s and reads NaN on an empty window; a caller timeout shows up as a child span outliving its parent (negative self-time); payments' hung requests record 400 — not 5xx — so no error alert ever names the guilty service; resolved webhook deliveries observed for real between the drills, fingerprints stable per (alert, service).)*

### M4.4 — Silent and availability drills ✅
*(done 2026-12-02 — both worksheets filled with live evidence; `queries.md` extended with Q20–Q22; README gained the availability five-signal discriminator table. Sharp edges for M4.5, summed from both drills: no memory alert and no memory panel, `process_*` metrics carry `job`/`instance` not `service_name`, the 5xx-ratio division drops a service with no 5xx series — a dead service vanishes from its own ratio, so `up` must run first in step 2; `ServiceDown` carries `job`/`instance`, so a `service_name`-only alert reader misses it; availability drills fire the whole warning board on the relays; stopped container = DNS name gone (Errno -2); trace signature = no payments span at all; direct probe reads `000`; teardown ≠ recovery for the leak (RSS plateau persists).)*
- **Build:** `docs/investigation/playbooks/resources.md`, `docs/investigation/playbooks/availability.md`, and one worksheet each.
- **The lesson:** `memory_leak` raises no alert — find it from `process_resident_memory_bytes{service_name="payments"}` climbing. `ServiceDown` is a manual `docker compose stop payments`, then `up == 0` and 502s at the gateway.
- **Verified:** both faults found and localized; the gaps (no memory alert, no memory panel) recorded for M4.5.

**Session checklist** — one box per session; tick it here before stopping. Read this file plus only the files named in the box. M4.3 overflowed a single context window (two live drills plus doc edits in one session); M4.4 is three small sessions instead. No prep boxes needed — the method doc and worksheet template already exist from M4.2.

- [x] **M4.4.1 — `memory_leak` drill → `playbooks/resources.md` (live stack).** *(done 2026-12-02 — worksheet filled with live evidence in `playbooks/resources.md`; Q20 (memory range query) appended to `queries.md`. New sharp edges for M4.5: `process_*` metrics carry `job`/`instance`, not `service_name` — the planned query returned empty; the 5xx-ratio division drops services with no 5xx series since restart (absence = zero); the leak traffic itself pushed p99 to 3.37 s, leaving `HighLatencyP99` pending ~5 min (never firing); the runner is sequential, so "every 0.05 s" is really ~0.35 s per request; two payments calls per order = ~2 MiB per `GET /orders`; post-disable RSS stays at the plateau — teardown ≠ recovery.)* Read only: this M4.4 section, `docs/investigation/README.md` (step 2 + sharp edges), `docs/investigation/playbook-template.md`, `faults/catalog.json` (the `memory_leak` entry). Copy the template to `docs/investigation/playbooks/resources.md`, then run `python -m faults.run run memory_leak --no-disable` (no `--wait-alert` — this scenario raises no alert; the runner skips the wait anyway). Fill the worksheet live: the memory climb (`process_resident_memory_bytes{service_name="payments"}` before vs after the 50 requests, as one range query spanning the drill; orders/gateway stay flat — that contrast is the localization), the `curl -s localhost:9090/api/v1/alerts` result showing nothing firing (that absence is the evidence), one trace/log row showing traffic flowed all-200, and the `fault_injected` lines naming the fault. Append the memory query to `queries.md` as the next free Q number with its real output. Teardown: `python -m faults.run disable memory_leak`, paste `GET /faults` confirming it's off. Gaps for M4.5: no memory alert, no memory panel (confirm the panel is missing in the Grafana dashboard). *Done when:* every row holds pasted evidence or "not observable", the query is in `queries.md`, teardown confirmed, box ticked (add a one-line where-I-stopped note if partial).

- [x] **M4.4.2 — `ServiceDown` drill → `playbooks/availability.md` (live stack; ≥6 min after any firing alert).** *(done 2026-12-02 — worksheet filled with live evidence; Q21 (`up`) and Q22 (relay 502s / dead service absent from its own ratio) appended to `queries.md`. New sharp edges for M4.5: `ServiceDown` carries `job`/`instance` labels, no `service_name` — an alert reader filtering by `service_name` sees only the relay warnings and misses the one critical naming payments; the dead service vanishes from its own error ratio (division drops it), so orders/gateway look "worst" — `up` must run first in step 2; the ~4 s connection-failure wait is real latency, so `HighLatencyP99` fired on both relays (p99 = 4.975 s) — availability drills fire the entire warning board while the dead service gets nothing; Docker's embedded DNS drops the name with the container (orders logged `reason="error", error="[Errno -2] Name or service not known"` — not timeout, not refused); trace signature = no payments span at all vs `dependency_timeout`'s hung-but-present span; direct probe reads `000` (no HTTP status exists); resolved webhook `endsAt` equals the first `up==1` scrape, fingerprint stable; relay `HighErrorRate` kept firing after payments returned, as the sequencing note predicted.)* Read only: this M4.4 section, `docs/investigation/README.md` (the three alerts, step 2's `up == 0` branch, sharp edges), `playbook-template.md`, the last section of `queries.md` (format only). `ServiceDown` has no catalog entry — it is manual: `docker compose stop payments`, then drive ~10 `GET /orders` at the gateway with curl and record the 502s. Copy the template to `docs/investigation/playbooks/availability.md` and fill it live: `up == 0` (Q5's query), the ServiceDown alert firing (critical — wait the rule's 30 s plus a scrape, then paste), the webhook payload line, gateway and orders status codes, and whether `HighErrorRate` also fires on orders (relay symptom — paste whatever you see). Teardown: `docker compose up -d payments`, then paste `up == 1` and the alert resolving. Append the `up` and 502 queries to `queries.md` with real outputs. *Done when:* worksheet complete, payments confirmed back up (pasted), queries appended, gaps noted, box ticked.

- [x] **M4.4.3 — availability discriminators + wrap-up (no Docker).** *(done 2026-12-02 — availability pair's five-signal table added to README (alert fired, `up`, payments memory series, gateway `GET /orders`, how you discover it), citing both playbooks and Q20–Q22; scope paragraph marked proven; the drills confirmed the existing sharp edges (no memory alert/panel, manual RSS check) rather than contradicting them, so that bullet is unchanged; M4.4 ticked end to end, Next → M4.5.)* Read only: this M4.4 section, `playbooks/resources.md`, `playbooks/availability.md`, `docs/investigation/README.md` (the two existing discriminator tables as the format). Add the availability pair's table to that README — signal vs `memory_leak` vs `ServiceDown`: alert fired (none / ServiceDown critical), `up` (1 / 0), the payments memory series (climbing / gone with the scrape), gateway `GET /orders` (200 / 502), how you discover it (manual memory check / the alert). Update the scope paragraph ("proven" + date) and the sharp-edges memory bullet if the drills contradicted it. Then tick M4.4 in the step index and the Done list, and move the Next pointer to M4.5. *Done when:* the table cites both playbooks, no doc claims a result the worksheets don't show, and TRACKER.md is consistent end to end.

**Sequencing note:** M4.4.1 first, on a clean alert state — its whole point is that nothing fires. M4.4.2 leaves `HighErrorRate` on orders firing for ~5 min after payments returns (the 502s stay in the 5-minute window), so keep the drills ≥6 min apart or in separate sessions, and never capture memory evidence while that alert lingers.

**Session hygiene:** one session = one box. Read only the files the box names — not the whole repo, not old playbooks, not all of `queries.md`. Paste evidence into the worksheet as you go. Before stopping: tick the box, and if you stop mid-box add a one-line "where I stopped" note. Never leave an unverified claim in a doc.

### M4.5 — Agent contract, gaps, results ✅
*(done 2026-12-02 — `docs/investigation/agent-requirements.md` written from the six worksheets + `queries.md` Q1–Q22: how the agent is woken (Prometheus `/api/v1/alerts`, never the delivered payload), the seven-step order with the three drill-forced additions (`check_up` first, the silent memory track, programmatic trace-id extraction), per-scenario decision rules with their flip conditions, 11 refined tool contracts (get_alert→list_alerts, find_traces loses its broken `status` param, list_recent_deploys→find_deploy_markers, +check_up/get_memory/probe_service/get_faults), the results table (lookups-to-conclusion per scenario), the gap list (memory alert/panel, deploy history, alert payload fields, Tempo status search, route-label loss, Loki lag), and the report contract with the "what would flip it" pattern. `docs/observability-agent-plan.md` section 8 gained a pointer noting the refined contracts win where the two disagree. `pytest -q` 119 passed; `ruff check .` clean. Phase 4 DoD all ticked.)*
- **Build:** `docs/investigation/agent-requirements.md` — for each scenario: symptom, first discriminating query, decision rule, tool needed. Refine the section-8 tool signatures, write the investigation order and stop conditions, and add a results table (scenario, detection source, time-to-localize, gotchas) plus a gap list (memory alert/panel, deploy history, alert payload fields). Update `docs/observability-agent-plan.md` if a decision changes.
- **Done when:** Phase 5 tools could be implemented from that doc alone, without redoing the drills.

## Working rules for these steps
- One step per change set; tests first within each step.
- Verify a step before starting the next (`pytest`, `ruff check`; Docker from M1.7 on; `scripts/smoke.sh` once it exists).
- `ruff format` only new/touched files; do not churn `agent/loop.py`.
- Use only the pinned dependency lists; ask before adding anything else.
- No commits unless explicitly asked.
- Tick the step and its index row when it lands.

## Done
- [x] Brainstorm + decisions (plan 2)
- [x] Phase 1: repo skeleton + CLAUDE.md + initial folder layout
- [x] Phase 0: observability concepts
- [x] Phase 2: Milestone 1 — one request fully visible (M1.1–M1.11)
- [x] Phase 3: Expand and break things (M3.1–M3.9)
- [x] M4.1: Drill runner + scenario catalog
- [x] M4.2: Investigation method + error drills (method doc, worksheet template, both worksheets with live evidence, `queries.md`)
- [x] M4.3: Latency drills (`playbooks/latency.md`, both worksheets with live evidence, p99 + TraceQL duration queries in `queries.md`, README latency discriminators)
- [x] M4.4: Silent and availability drills (`playbooks/resources.md` + `playbooks/availability.md`, both worksheets with live evidence, `up`/memory/502 queries in `queries.md`, README availability discriminators)
- [x] M4.5: Agent contract, gaps, results (`docs/investigation/agent-requirements.md` — per-scenario decision rules, refined tool contracts, results table, gap list; plan section 8 pointer added)

## In flight / Next
- [x] **M3.1 — Payments service**
- [x] **M3.2 — Wire payments into gateway + compose**
- [x] **M3.3 — Fault-injection framework**
- [x] **M3.4 — Fault: slow endpoint**
- [x] **M3.5 — Fault: random 500s**
- [x] **M3.6 — Fault: dependency timeout**
- [x] **M3.7 — Fault: bad deploy / memory leak**
- [x] **M3.8 — Alert rules + Alertmanager**
- [x] **M3.9 — Smoke, docs, acceptance**
- [x] **M4.1 — Drill runner + scenario catalog**
- [x] **M4.2 — Investigation method + error drills**
- [x] **M4.3 — Latency drills**
- [x] **M4.4 — Silent and availability drills**
- [x] **M4.5 — Agent contract, gaps, results**
- **Next:** Phase 5 — agent tools. Implement the tool contracts in `docs/investigation/agent-requirements.md` (it is the spec; no drill re-runs needed). Break Phase 5 into small steps in this tracker before coding, one checkbox per session.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
