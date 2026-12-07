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
- **Next: Phase 5 follow-ups F2–F12, then Phase 6 — Raw agent loop** (split into per-session checkboxes first).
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

## Phase 5 follow-ups — code review 2026-12-05

Two-axis review of `6ded7ad...HEAD` (Standards: `CLAUDE.md`; Spec:
`agent-requirements.md` + this file). One checkbox = one small fix.
Correctness first, then standards cleanup, then spec/doc decisions.
F1–F3 reproduce as described (checked against source on 2026-12-05).

### Phase 5.1 — Correctness (do before Phase 6)

- [x] **F1 — `probe_service` conflates timeout with "container down".**
  - **Problem:** `except httpx.HTTPError` catches `ReadTimeout` too and returns
    status `000`, category `unreachable`, note "the container may be down or
    the port wrong".
  - **Why it matters:** the drills separate `dependency_timeout` (hung but up)
    from `ServiceDown` (gone) by exactly this signal. Today both read as
    "down", so the agent can take the wrong branch.
  - **Where:** `agent/tools/probes.py:85-97`; behaviour pinned by
    `tests/test_probe_service.py:70`.
  - **Expected fix:** catch `httpx.TimeoutException` first → status `000` but
    category `timeout` and a note naming the elapsed timeout ("no response
    within Ns; the service may be hung or slow, not necessarily down"); keep
    `unreachable` for connection errors. Cover both paths in the test. Write
    the new category into `agent-requirements.md` → `probe_service`.

- [x] **F2 — `read_code` redaction only fires for `.env` filenames.**
  - **Problem:** `_is_secret_env_file(resolved)` is the only trigger; the shared
    `redact()` masks mapping keys/dataclass field names, so `CodeLine.text` is
    never inspected.
  - **Why it matters:** the contract says *every* tool output redacts
    secret-looking keys. `read_code("docker-compose.yml")` returns
    `GF_SECURITY_ADMIN_PASSWORD: "..."` verbatim.
  - **Where:** `agent/tools/code_reader.py:139`;
    `agent/tools/redaction.py` (key-only matcher); test gap at
    `tests/test_read_code.py:131`.
  - **Expected fix:** add a line-level redactor for `KEY = value` / `KEY: value`
    where the key matches the secret regex, applied to every returned line (not
    just `.env`); keep the `.env` special case. Add a fixture test using a
    non-`.env` file.

- [ ] **F3 — `get_memory` has no output cap.**
  - **Problem:** returns every series/sample with `truncated` hardwired
    `False`; no `MAX_SERIES`/`MAX_SAMPLES`.
  - **Why it matters:** "truncation is stated in the output, never silent"; an
    unbounded `query_range` can return thousands of points and blow the
    context budget.
  - **Where:** `agent/tools/memory.py:143-146` (compare
    `agent/tools/metrics.py:194-211`).
  - **Expected fix:** cap series and samples like `query_metrics`. Over the cap,
    either raise a narrowing error (fewer jobs / bigger step / shorter window)
    or trim with `truncated=True` + note. Pick one, state it in the docstring,
    and test it.

- [ ] **F4 — `search_logs` does not enforce `| json` before field filters.**
  - **Problem:** the note is appended only after a successful query; a LogQL
    field filter with no parser is rejected by Loki, and the tool never adds
    the parser itself.
  - **Why it matters:** the contract says "Always `| json` before filtering
    fields"; without it, field filters silently never work.
  - **Where:** `agent/tools/logs.py:303-307`.
  - **Expected fix:** detect a field filter (`| key=...` / `| key!=...`) with no
    parser and either insert `| json` before it or fail fast with a clear
    message; test both.

### Phase 5.2 — Standards cleanup

- [ ] **F5 — `print()` in the live-check scripts.**
  - **Problem:** ~35 `print()` calls across the two harnesses.
  - **Why it matters:** `CLAUDE.md`: structlog, never `print()`.
  - **Where:** `scripts/live_check_prom_loki.py:58-65`,
    `scripts/live_check_tempo_services.py:69-195`.
  - **Expected fix:** one `_show()` helper emitting a structlog line (or a
    console renderer); no change to what the checks do.

- [ ] **F6 — Missing return annotation in a test helper.**
  - **Where:** `tests/test_get_memory.py:39`.
  - **Expected fix:** `-> ToolResult[MemoryReport]`.

- [ ] **F7 — Duplicated validation/time/sample helpers.**
  - **Problem:** `_validate_window` (`logs.py`, `traces.py`, `deploys.py`),
    `_validate_limit` (`logs.py`, `traces.py`), ns→datetime (`logs.py`,
    `traces.py`, `trace_detail.py`), the `[ts, value]` parser (`metrics.py`,
    `memory.py`, `availability.py`), the `_SERVICE_NAME` regex (`traces.py`,
    `deploys.py`), and `_show` (both scripts).
  - **Why it matters:** a fix in one copy drifts from the others.
  - **Expected fix:** shared `agent/tools/validation.py` (`validate_window`,
    `validate_limit`, `SERVICE_NAME`) and `agent/tools/timeutil.py`
    (`ns_to_datetime`); one shared sample parser. Keep existing call sites
    working (re-export).

- [ ] **F8 — `start`/`end` data clump.**
  - **Why it matters:** five tools accept the same pair and re-validate it.
  - **Expected fix:** frozen `TimeWindow(start, end)` with one validation;
    tools build it internally from the existing kwargs so signatures stay.

- [ ] **F9 — Stringly-typed vocabularies.**
  - **Where:** `ProbeResult.category` (`agent/tools/probes.py:42`),
    `TraceSearch.status` (`agent/tools/traces.py:70`).
  - **Expected fix:** `Literal[...]` aliases for the fixed sets so a typo fails
    type-checking.

- [ ] **F10 — `query_log_lines` docstring not Google-style.**
  - **Where:** `agent/tools/logs.py:81`.
  - **Expected fix:** add Args/Returns/Raises sections.

### Phase 5.3 — Spec alignment / decisions

- [ ] **F11 — Reconcile scope-creep additions with the spec.**
  - **Items:** `read_code` rejects backslashes (`code_reader.py:174`) and caps
    at 400 lines (`:20`); `probe_service` adds `server_error`/`client_error`/
    `other` + 5xx notes (`probes.py:117-140`); `find_traces` adds
    `limit`/`MAX_LIMIT` (`traces.py:85`); `find_deploy_markers` parses a `fault`
    field (`deploys.py:130-132`).
  - **Why it matters:** useful additions, but they are undocumented drift
    between the contract and the behaviour.
  - **Expected fix:** for each, either keep and write it into
    `agent-requirements.md`, or remove it. The keep path needs docs only.

- [ ] **F12 — Prose-substring assertions in tests.**
  - **Where:** e.g. `tests/test_find_traces.py:137`.
  - **Why it matters:** rule 9 forbids substring assertions for logic/queries/
    configs; these check human note text, so they sit at the edge.
  - **Expected fix:** where a note is contractual, assert the structured field
    behind it (`truncated`, counts, category); keep prose assertions only for
    user-facing wording.

Reviewed, no action:
- `search_logs` is a thin wrapper over `query_log_lines` (Middle Man), but it
  owns the `logged_tool` decorator, so it earns its place.

## Open questions / blockers
- None blocking the plan itself.

## Notes
- This is a simple markdown tracker — a single source of truth for *build state*.
- Keep it updated at step boundaries; update `docs/observability-agent-plan.md` when a decision changes.
- Security: `.claude/settings.local.json` appears to contain an OpenRouter key. It is gitignored and untouched here, but rotate it if that file has ever been shared or committed anywhere.
