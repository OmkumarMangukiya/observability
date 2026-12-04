# Tracker — last updated 2026-12-04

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
- **Next (before Phase 5 — stack and spec hardening):**
- [x] **M4.6 — Tempo `status` search: mark faulted spans as errors.** Done — premise disproven, gap closed. The pinned FastAPI auto-instrumentation already sets `STATUS_CODE_ERROR` on injected 5xx (true in both the fresh drill trace and the Dec-2 W1 trace), so no fault-middleware fix was needed. Live re-run of `random_500s`: the `status = error` search matched 13/13 error traces; a fresh failure became searchable 11 s after the request — Q9's empty result was search-index lag, not a defect. `find_traces` got its `status` parameter back; sharp edges rewritten in `README.md`, `queries.md`, and both playbooks. New sharp edge: unbounded `/api/search` covers only a recent window — without `start`/`end`, older traces are silently missed. Pinned by `tests/test_fault_span_status.py`.
- [x] **M4.7 — Faulted responses keep the real route label.** Done — the fault middleware now resolves the route (Starlette-style FULL→PARTIAL match against the app's own route list) and stamps `scope["route"]` before answering, so injected 5xx carry the real `http_route` in Prometheus and the real `route` in the `request_completed` log line; a path no route ever matches still reads `unmatched`. Live re-run of `random_500s` (2026-12-04): 500s at 0.054 req/s under `/payments/process` next to 200s at 0.115 req/s on the same route, log line and trace span both keep the route. Docs updated: `README.md` sharp edge + discriminator table, `agent-requirements.md` gap 5 + `random_500s` decision rule + metrics gotcha (partial-vs-total is now a direct route split), `playbooks/errors.md` W1/W2 gotchas, `queries.md` Q6/Q8/Q10/Q11, `playbooks/latency.md` gotcha 3. Pinned by `tests/test_fault_route_label.py`.
- [x] **M4.8 — Guardrails and sandbox in the agent spec.** Done — new "Guardrails & sandbox" section in `docs/investigation/agent-requirements.md` (between the tool contracts and the results table), contracts only, and clearly marked as forward Phase 5/6 contracts since no drill exercised them. Covers: per-tool output truncation with the one governing rule — truncation is stated in the output, never silent (a trimmed table becomes false evidence): `search_logs` keeps `totalPostFilterLines` for honest "100 of 8 000" reads, `MetricTable` capped ~50 series × 40 samples with an error telling the model to narrow, `get_trace` capped ~100 spans + 2 KB per span attribute; `read_code` sandboxed to the repo root (escape = error, not best-effort; every tool read-only); secret redaction as a tool-layer pass before output reaches the model (`search_logs` and a `.env` read are the leak paths); one structlog line per tool call — doubles as the Phase 7 "lookups" score source; Phase 6 budget ~20 tool calls + a token ceiling, hitting either = stop condition "inconclusive", same rank as stalled. Intro list of the doc and the `read_code` contract got one-line pointers so the file's own index stays accurate.
- [x] **M4.9 — Agent model comes from env.** Done — `agent/loop.py` picks the model as constructor arg → `ANTHROPIC_MODEL` (blank/whitespace ignored) → `DEFAULT_MODEL` (`claude-opus-5-5`), so the stale `claude-3-5-sonnet-20241022` default is gone. The `print()` placeholder is now a structlog event (`agent_loop_initialized` with the chosen model, plus the `__main__` skeleton line), and `.env.example` documents `ANTHROPIC_MODEL`. Pinned by `tests/test_agent_config.py`.
- **Then:** Phase 5 — agent tools. Implement the tool contracts in `docs/investigation/agent-requirements.md` (it is the spec; no drill re-runs needed). Break Phase 5 into small steps in this tracker before coding, one checkbox per session.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
