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
- [ ] **M4.7 — Faulted responses keep the real route label.** The fault middleware answers before FastAPI matches a route, so injected 5xx land under `http_route="unmatched"` in Prometheus and `route="unmatched"` in the `request_completed` log line (gap 5). Resolve the route in the fault middleware (or inject after routing) so metrics and logs carry the real route. Tests first, re-run `random_500s`, then update every doc that leans on the sharp edge: `docs/investigation/README.md`, `agent-requirements.md` gap 5 + the `random_500s` decision rule (the partial-vs-total test becomes a direct route split), `playbooks/errors.md`.
- [ ] **M4.8 — Guardrails and sandbox in the agent spec.** Add a "Guardrails & sandbox" section to `docs/investigation/agent-requirements.md`: per-tool output truncation (`search_logs` limit, `MetricTable` size cap, `get_trace` span cap), `read_code` sandboxed to the repo root (no paths outside it), secret redaction before tool output reaches the model, log every tool call, and the step/token budget for the Phase 6 loop. Keep it simple — contracts, not implementations.
- [ ] **M4.9 — Agent model comes from env.** `agent/loop.py` hardcodes the stale `claude-3-5-sonnet-20241022` default. Read the model from an `ANTHROPIC_MODEL` env var (with a current model as fallback default), replace the `print()` placeholder with structlog logging, and add `ANTHROPIC_MODEL=` to `.env.example`.
- **Then:** Phase 5 — agent tools. Implement the tool contracts in `docs/investigation/agent-requirements.md` (it is the spec; no drill re-runs needed). Break Phase 5 into small steps in this tracker before coding, one checkbox per session.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
