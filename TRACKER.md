# Tracker — last updated 2026-12-04

## Phase status
| Phase | Name | Status |
|---|---|---|
| 0 | Concepts | ✅ Done |
| 1 | Repo skeleton + CLAUDE.md | ✅ Done |
| 2 | Milestone 1 — one request fully visible | ✅ Done (M1.1–M1.11) |
| 3 | Expand and break things | ✅ Done (M3.1–M3.9) |
| 4 | Detection and localization by hand | ✅ Done (M4.1–M4.5) |
| 5 | Agent tools | 🔄 Planned (M5.1–M5.10) |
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

## Phase 5 — Agent tools (planned)

Spec: `docs/investigation/agent-requirements.md`. One checkbox = one fresh session, sized to stay under ~60k tokens. Tests first; no new dependencies (`httpx` + `structlog` are already pinned). Each tool returns its data plus a metadata envelope (`truncated`, total, notes) so truncation is stated, never silent.

- [ ] **M5.1 — Tool foundation + `list_alerts`.** Build the `agent/tools/` base: shared result/envelope types, httpx clients for Prometheus/Loki/Tempo, central secret-redaction pass, and one structlog line per call (tool, args, duration, result size, truncated flag). Deliver `list_alerts()`: every active alert including pending, `job`/`instance` → service mapping, investigation window from `activeAt` − 10 min. Blocked by: none. Accept: captured-Prometheus-JSON tests prove all rows map, pending is not firing, window is derived; one log line per call; a secret-looking value comes back `[REDACTED]`.
- [ ] **M5.2 — `check_up` + `get_memory`.** Availability ranking via `up` (per `job`/`instance`) and the silent memory track: `process_resident_memory_bytes` selected by `job` (never `service_name`), one range query with the relays included so flat-vs-staircase is localizable. Blocked by: M5.1. Accept: `up == 0` names the dead target; an empty `service_name` selector is not used; range shape and relay contrast are asserted from fixtures.
- [ ] **M5.3 — `query_metrics`.** Instant and range PromQL returning `MetricTable`. Encode NaN = no samples (not zero/fast), absent series = never existed, and the ~50 series × 40 samples cap that **errors with narrowing advice** instead of silently trimming. Blocked by: M5.1. Accept: fixtures cover NaN/absent/top-bucket clipping; over-cap request raises a narrowing error; no row or column is dropped silently.
- [ ] **M5.4 — `search_logs`.** Loki `query_range` with `start`/`end` **required**, `limit` default 100 / hard cap 1 000, honest `totalPostFilterLines` in the result, `| json` field filtering, and the event vocabulary (`request_completed`, `fault_injected`, `deploy`, `*_call_failed`). Blocked by: M5.1. Accept: missing bounds is rejected; caps report "N of M"; secret-looking log fields are redacted; a fixture line with `trace_id` round-trips.
- [ ] **M5.5 — `find_traces`.** Tempo `/api/search` with TraceQL `resource.service.name` + `duration >`, optional `status = error`, and **always** bounded start/end. Tolerate index lag (`rootServiceName` placeholder, fresh traces missing) and stale traces in the window. Blocked by: M5.1. Accept: query built with dots (not `service_name`); status filter round-trips; unbounded call is impossible by signature.
- [ ] **M5.6 — `get_trace`.** Tempo trace fetch with `Accept: application/json`, parse **OTLP batch JSON** (`batches` → `scopeSpans`, ns durations, resource attributes for service), compute self-time = duration − sum(children), keep negative self-time meaningful. Cap ~100 spans and 2 KB per attribute, stating what was dropped. Blocked by: M5.1. Accept: fixture trace yields correct per-span self-time including a negative parent; over-cap returns root + longest children plus a dropped-count note.
- [ ] **M5.7 — `find_deploy_markers` + `probe_service` + `get_faults`.** Deploy honesty (`event="deploy"` only; empty = "not observable", never "no deploy"), direct probe returning `404`/`500`/`000` + elapsed (never `/healthz` or `/metrics`), and `GET /faults` switch listing. Blocked by: M5.1. Accept: empty marker result carries the honesty note; probe maps each status category; fault listing parses active switches.
- [ ] **M5.8 — `read_code` + sandbox.** Line-ranged repo read resolved against the agent repo root; `..`, absolute paths, and outside-pointing symlinks are **errors**, not best-effort reads; secret redaction applies (`.env` redacted, `.env.example` allowed). Blocked by: M5.1. Accept: traversal/absolute/symlink fixtures all raise; valid range returns exactly those lines; fake secret in a file is redacted.
- [ ] **M5.9 — Live check A: Prometheus + Loki tools.** Run `list_alerts`, `check_up`, `query_metrics`, `get_memory`, `search_logs`, `find_deploy_markers` against the running stack; capture a real alert board, a metric table, and a log search; record the evidence and any sharp edges found. Blocked by: M5.1–M5.4, M5.7. Accept: each tool returns real data from `docker compose` (no mocks), one structured log line per call, and the verification notes land in the repo.
- [ ] **M5.10 — Live check B: Tempo + service tools.** Run `find_traces`, `get_trace`, `probe_service`, `get_faults`, `read_code` against the running stack, including a drill trace with self-time math and a sandboxed code read; write the Phase 5 acceptance note. Blocked by: M5.5–M5.8. Accept: a real trace's guilty span is identified by self-time; probe categories observed live; escape attempt raises; acceptance note committed.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
