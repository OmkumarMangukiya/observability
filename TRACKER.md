# Tracker — last updated 2026-12-05

## Phase status
| Phase | Name | Status |
|---|---|---|
| 0 | Concepts | ✅ Done |
| 1 | Repo skeleton + CLAUDE.md | ✅ Done |
| 2 | Milestone 1 — one request fully visible | ✅ Done (M1.1–M1.11) |
| 3 | Expand and break things | ✅ Done (M3.1–M3.9) |
| 4 | Detection and localization by hand | ✅ Done (M4.1–M4.5) |
| 5 | Agent tools | ✅ Done (M5.1–M5.10) |
| 6 | Raw agent loop | ⬜ |
| 7 | Evals | ⬜ |
| Stretch | Kubernetes, PagerDuty, auto-remediation | ⬜ |

## In flight / Next
- **Next: Phase 6 — Raw agent loop** (split into per-session checkboxes first).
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

## Phase 5 — Agent tools (planned)

Spec: `docs/investigation/agent-requirements.md`. One checkbox = one fresh session, sized to stay under ~60k tokens. Tests first; no new dependencies (`httpx` + `structlog` are already pinned). Each tool returns its data plus a metadata envelope (`truncated`, total, notes) so truncation is stated, never silent.

- [x] **M5.1 — Tool foundation + `list_alerts`.** Build the `agent/tools/` base: shared result/envelope types, httpx clients for Prometheus/Loki/Tempo, central secret-redaction pass, and one structlog line per call (tool, args, duration, result size, truncated flag). Deliver `list_alerts()`: every active alert including pending, `job`/`instance` → service mapping, investigation window from `activeAt` − 10 min. Blocked by: none. Accept: captured-Prometheus-JSON tests prove all rows map, pending is not firing, window is derived; one log line per call; a secret-looking value comes back `[REDACTED]`.
- [x] **M5.2 — `check_up` + `get_memory`.** Availability ranking via `up` (per `job`/`instance`) and the silent memory track: `process_resident_memory_bytes` selected by `job` (never `service_name`), one range query with the relays included so flat-vs-staircase is localizable. Blocked by: M5.1. Accept: `up == 0` names the dead target; an empty `service_name` selector is not used; range shape and relay contrast are asserted from fixtures.
- [x] **M5.3 — `query_metrics`.** Instant and range PromQL returning `MetricTable`. Encode NaN = no samples (not zero/fast), absent series = never existed, and the ~50 series × 40 samples cap that **errors with narrowing advice** instead of silently trimming. Blocked by: M5.1. Accept: fixtures cover NaN/absent/top-bucket clipping; over-cap request raises a narrowing error; no row or column is dropped silently.
- [x] **M5.4 — `search_logs`.** Loki `query_range` with `start`/`end` **required**, `limit` default 100 / hard cap 1 000, honest `totalPostFilterLines` in the result, `| json` field filtering, and the event vocabulary (`request_completed`, `fault_injected`, `deploy`, `*_call_failed`). Blocked by: M5.1. Accept: missing bounds is rejected; caps report "N of M"; secret-looking log fields are redacted; a fixture line with `trace_id` round-trips.
- [x] **M5.5 — `find_traces`.** Tempo `/api/search` with TraceQL `resource.service.name` + `duration >`, optional `status = error`, and **always** bounded start/end. Tolerate index lag (`rootServiceName` placeholder, fresh traces missing) and stale traces in the window. Blocked by: M5.1. Accept: query built with dots (not `service_name`); status filter round-trips; unbounded call is impossible by signature.
- [x] **M5.6 — `get_trace`.** Tempo trace fetch with `Accept: application/json`, parse **OTLP batch JSON** (`batches` → `scopeSpans`, ns durations, resource attributes for service), compute self-time = duration − sum(children), keep negative self-time meaningful. Cap ~100 spans and 2 KB per attribute, stating what was dropped. Blocked by: M5.1. Accept: fixture trace yields correct per-span self-time including a negative parent; over-cap returns root + longest children plus a dropped-count note.
- [x] **M5.7 — `find_deploy_markers` + `probe_service` + `get_faults`.** Deploy honesty (`event="deploy"` only; empty = "not observable", never "no deploy"), direct probe returning `404`/`500`/`000` + elapsed (never `/healthz` or `/metrics`), and `GET /faults` switch listing. Blocked by: M5.1. Accept: empty marker result carries the honesty note; probe maps each status category; fault listing parses active switches.
- [x] **M5.8 — `read_code` + sandbox.** Line-ranged repo read resolved against the agent repo root; `..`, absolute paths, and outside-pointing symlinks are **errors**, not best-effort reads; secret redaction applies (`.env` redacted, `.env.example` allowed). Blocked by: M5.1. Accept: traversal/absolute/symlink fixtures all raise; valid range returns exactly those lines; fake secret in a file is redacted.
- [x] **M5.9 — Live check A: Prometheus + Loki tools.** Run `list_alerts`, `check_up`, `query_metrics`, `get_memory`, `search_logs`, `find_deploy_markers` against the running stack; capture a real alert board, a metric table, and a log search; record the evidence and any sharp edges found. Blocked by: M5.1–M5.4, M5.7. Accept: each tool returns real data from `docker compose` (no mocks), one structured log line per call, and the verification notes land in the repo. Evidence: `docs/investigation/live-checks/phase5-m59-prometheus-loki.md`; runner: `scripts/live_check_prom_loki.py`.
- [x] **M5.10 — Live check B: Tempo + service tools.** Run `find_traces`, `get_trace`, `probe_service`, `get_faults`, `read_code` against the running stack, including a drill trace with self-time math and a sandboxed code read; write the Phase 5 acceptance note. Blocked by: M5.5–M5.8. Accept: a real trace's guilty span is identified by self-time; probe categories observed live; escape attempt raises; acceptance note committed. Evidence: `docs/investigation/live-checks/phase5-m510-tempo-services.md`; runner: `scripts/live_check_tempo_services.py`.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
