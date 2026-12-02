# Tracker — last updated 2026-12-02

## Phase status
| Phase | Name | Status |
|---|---|---|
| 0 | Concepts | ✅ Done |
| 1 | Repo skeleton + CLAUDE.md | ✅ Done |
| 2 | Milestone 1 — one request fully visible | ✅ Done (M1.1–M1.11) |
| 3 | Expand and break things | ✅ Done (M3.1–M3.9) |
| 4 | Detection and localization by hand | 🔶 In progress (M4.1–M4.3 done) |
| 5 | Agent tools | ⬜ |
| 6 | Raw agent loop | ⬜ |
| 7 | Evals | ⬜ |
| Stretch | Kubernetes, PagerDuty, auto-remediation | ⬜ |

## Phase 4 — Detection and localization by hand, split into small steps

Phase 4 builds no new features. You take each fault from Phase 3, investigate it manually (Grafana + the Prometheus/Loki/Tempo HTTP APIs, no helper code), and write down the queries and decision rules you used. That written record becomes the specification for the agent's tools in Phase 5. Each practice step pairs two faults that look similar but must be told apart — that discrimination is the skill the agent needs.

**Definition of done (whole phase):**
- [ ] Every HTTP-toggle fault scenario runs end-to-end with `python -m faults.run run <scenario>`
- [ ] Each fault scenario has a completed worksheet with observed evidence (the query and its result), not just "done"
- [ ] `ServiceDown` drilled manually (`docker compose stop payments`) and documented
- [ ] Every query in `docs/investigation/queries.md` was executed against the live stack
- [ ] `docs/investigation/agent-requirements.md` maps every scenario to a decision rule and a tool contract
- [ ] `pytest -q` passes; `ruff check .` clean

**Out of scope (do not build in Phase 4):** agent tools (Phase 5), the agent loop (Phase 6), evals (Phase 7), new services or faults, auto-remediation, Kubernetes, PagerDuty.

**Step index:**
| Step | Scope | Status |
|---|---|---|
| M4.1 | Drill runner + scenario catalog | ✅ |
| M4.2 | Investigation method + error drills (`random_500s`, `bad_deploy`) | ✅ |
| M4.3 | Latency drills (`slow_endpoint`, `dependency_timeout`) | ✅ |
| M4.4 | Silent and availability drills (`memory_leak`, `ServiceDown`) | ⬜ |
| M4.5 | Agent contract, gap list, results table | ⬜ |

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

### M4.4 — Silent and availability drills ⬜
- **Build:** `docs/investigation/playbooks/resources.md`, `docs/investigation/playbooks/availability.md`, and one worksheet each.
- **The lesson:** `memory_leak` raises no alert — find it from `process_resident_memory_bytes{service_name="payments"}` climbing. `ServiceDown` is a manual `docker compose stop payments`, then `up == 0` and 502s at the gateway.
- **Verified:** both faults found and localized; the gaps (no memory alert, no memory panel) recorded for M4.5.

### M4.5 — Agent contract, gaps, results ⬜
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
- [ ] **M4.4 — Silent and availability drills**
- [ ] **M4.5 — Agent contract, gaps, results**
- **Next:** M4.4 — silent and availability drills. Write `docs/investigation/playbooks/resources.md` and `availability.md` with one worksheet each: `memory_leak` (no alert — find it from `process_resident_memory_bytes{service_name="payments"}` climbing) and `ServiceDown` (manual `docker compose stop payments`, then `up == 0` and 502s at the gateway). Record the gaps (no memory alert, no memory panel) for M4.5.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
