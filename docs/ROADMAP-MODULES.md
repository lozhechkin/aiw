# AIWA Module Extraction Roadmap & Technical Backlog

This document is the public engineering backlog for extracting portable, provider-agnostic modules from the founder's personal AI Workspace into `lozhechkin/aiw`.

The machine-readable source of truth for all module statuses, dependencies, and horizons is [`catalog/modules.json`](../catalog/modules.json) (validated in CI by `tests/test_modules_catalog.py`).

> **Honesty policy:** We never publish calendar release dates or present planned modules as shipped. Every module below explicitly separates **Available today**, **Coming next**, and **On the horizon**, along with whether a private counterpart is independently verified as *Running in the founder's workspace*.

---

## Extraction Principles (All Public Modules)

Every extracted module must satisfy all 10 public invariants before merging:

1. Provider-agnostic where possible (no vendor lock-in or hardcoded model lists).
2. Zero personal data, secrets, emails, private hostnames, or founder-infrastructure assumptions.
3. Synthetic example fixtures (`*.example.yaml`, `*.example.json`) shipped alongside the module.
4. Deterministic offline unit tests runnable without live cloud credentials.
5. Explicit dependencies and cost disclosure (zero uncontrolled PAYG).
6. Compliance with provider subscription Terms of Service (no undocumented credential scraping in core).
7. AIWA Core (`aiworkspace.py` / `aiwa`) remains zero-dependency Python 3.9+ stdlib and fully functional without any module.
8. Documented installation, upgrade, and clean removal steps.
9. Clear separation of **measured data**, **estimated equivalents**, and **unavailable metrics**.
10. At least one complete, end-to-end user scenario with a reproducible, verifiable result.

---

## Coming Next (Priority Extraction Wave)

### 1. AI Subscription Manager (Priority #1 — SHIPPED v1 Beta)

**Status:** **Available today (Beta)** in [`modules/finops-registry/sub_manager.py`](../modules/finops-registry/sub_manager.py) (reproducible offline demo: `python3 modules/finops-registry/sub_manager.py demo`).
**Vote on what comes next:** [GitHub Discussions #105](https://github.com/lozhechkin/aiw/discussions/105).
**Founder runtime status:** Running in the founder's workspace (15-minute SQLite WAL telemetry collector + TCO/ROI engine).

#### Scope of v1 (First Useful Release)
- **Declarative subscription registry (`subscriptions.yaml`):** Tracks LLM subscriptions, cloud VMs, domains, and tools with billing cycle (`monthly`, `annual`, `one-time`, `pay-as-you-go`), currency, renewal date, optional `lower_tier`, and optional `budget_cap`. Never fabricates FX rates (multi-currency totals stay separated unless the user supplies explicit `--fx-rates`).
- **Consolidated verified pricing table (`rates.yaml`):** Single clean English schema (`effective_from`, `valid_until`, `input_per_1m`, `output_per_1m`, `cache_read_per_1m`, `cache_write_per_1m`, source URL). Unknown models stay explicitly `unpriced` — never guessed.
- **Read-only local usage log scanners (`scan`):** Incremental, metadata/token-only scanners (zero prompt text retained) for:
  - Codex CLI (`~/.codex/sessions/**/rollout-*.jsonl`)
  - Claude Code / `ccusage` JSON exports
  - OpenCode local SQLite (`opencode.db`, read-only URI)
  - Kimi Code (`wire.jsonl`)
  - Local `$0` Ollama / self-hosted logs (computes *avoided cost* against an explicit baseline cloud model)
- **Portable local storage:** SQLite WAL database (`0600` permissions, `O_NOFOLLOW` symlink guard) storing `provider_usage_daily`, `model_usage_daily`, `quota_samples`, and `budget_daily`.
- **Pluggable quota input contract (`quota-snapshot.schema.json`):** Accepts normalized JSON quota snapshots from official APIs or community plugins — **zero undocumented cookie/OAuth scraping in core**.
- **Privacy-bounded billing receipt importer (`import-receipts`):** Reads normalized email receipt JSON filtered by strict vendor-domain allowlist, retaining only vendor/tier/amount/currency/renewal date (zero email body retention).
- **Decision & ROI report (`report --format markdown|json`):**
  - Strictly labels **Measured** (actual local token logs / receipts), **Estimated** (API-equivalent cost at verified rates — explicitly *not* presented as guaranteed savings), and **Unavailable** (missing live quota windows).
  - Renewal alerts (`overdue`, `critical_7d`, `warn_14d`, `upcoming`) and deterministic recommendations (`renew`, `watch`, `downgrade`, `cancel`, `verify`, `keep`).

#### End-to-End User Scenario
A developer paying for 3 AI subscriptions runs `scan` on local CLI session logs + `report` on `subscriptions.yaml`. Within 60 seconds they see actual 30-day token usage per provider, cache hit ratio, upcoming 14-day renewals, local Ollama avoided cost, and one concrete underused subscription flagged for `downgrade` or `cancel`.

#### Acceptance Criteria
- Pure Python 3.10+ stdlib only (zero third-party deps).
- 100% offline reproducible rehearsal with synthetic logs (`codex`, `ccusage`, `ollama`) and synthetic `subscriptions.yaml`.
- Explicit unit tests verifying: no fabricated FX, no unverified prices, `0600` DB permissions, symlink rejection, and strict measured-vs-estimated labeling.

#### Dependencies, Effort & Risks
- **Dependencies:** `aiwa-core`, `finops-registry` (Python 3.10+ stdlib + built-in `sqlite3`).
- **Effort:** Medium (~3–5 focused PRs: 1. unified `pricing.py` + `subscriptions.yaml`; 2. `sqlite` telemetry store + plugin `collectors/`; 3. `report` ROI + renewal alerts; 4. `import-receipts` + docs/tests).
- **Risks:** Pricing staleness (mitigated by mandatory `verified_at` / `valid_until` dates); vendor ToS fragility on live quotas (mitigated by keeping live probes out of core via `quota-snapshot.schema.json`); local CLI log format changes (mitigated by versioned collector tests).

#### Release Plan
1. PR 1: Unified English `pricing.py` + `subscriptions.yaml` schema + offline fixtures.
2. PR 2: SQLite WAL store + modular local log collectors (`codex`, `ccusage`, `opencode`, `kimi`, `ollama`).
3. PR 3: `report` (Markdown + JSON) with measured/estimated/unavailable badges + renewal alerts + `query` time-series CLI.
4. PR 4: Synthetic quickstart rehearsal + website catalog status flip to `available`.

---

### 2. Personal AI Chief of Staff *(SHIPPED v1 Beta)*

**Status:** **Available today (Beta)** in [`modules/personal-chief-of-staff/chief_of_staff.py`](../modules/personal-chief-of-staff/chief_of_staff.py) (reproducible offline demo: `python3 modules/personal-chief-of-staff/chief_of_staff.py demo`).
**Founder runtime status:** Running in the founder's workspace (daily morning GTD brief, daily Commitments Radar refresh, weekly executive digest, pre-meeting brief).

- **First useful v1 scope:**
  - `gtd`: Local SQLite WAL inbox/buckets (`inbox`, `focus`, `next`, `waiting`, `someday`, `done`, `dropped`) synced with standard `aiw` `TASKS.md` (replacing private internal task parsers).
  - `radar`: Pure stdlib commitment detector over normalized message JSON (`needs_reply`, `owner_promise`, `waiting_on_other`, automated mail filter) + **draft-first** reply skeletons (never auto-sends).
  - `meeting-brief`: Pre-meeting 1-pager joining Calendar JSON, `TASKS.md`/GTD items, Radar commitments, and optional Second Brain Wiki notes with fail-closed secret stripping.
  - **Offline synthetic demo:** Full morning brief + meeting brief runnable on bundled synthetic fixtures with zero mail/calendar OAuth setup.
- **Acceptance criteria:** Runs offline on synthetic Calendar + Mail JSON; all external replies are draft-only; bilingual EN/RU heuristic profiles cleanly configurable.
- **Dependencies:** `aiwa-core` (Python 3.10+ stdlib + `sqlite3`); optional user-supplied mail/calendar JSON adapters.
- **Effort:** Medium–Large (4–6 PRs).
- **Risks:** Language-specific regex heuristics; user expectations for turnkey Gmail/Calendar OAuth (mitigate with clean JSON schema + adapter recipes).

---

### 3. Voice to Action *(SHIPPED v1 Beta)*

**Status:** **Available today (Beta)** in [`modules/voice-to-action/voice_to_action.py`](../modules/voice-to-action/voice_to_action.py) (reproducible offline demo: `python3 modules/voice-to-action/voice_to_action.py demo`).
**Founder runtime status:** Running in the founder's workspace (private Voice-to-PO pipeline). Builds on existing public `aiwa voice-handoff` and `aiwa voice-lookup`.

- **First useful v1 scope:**
  - Append-only `raw-transcript.jsonl` + `session.json` ledger (`0600`, SHA-256, secret-scrubbed) accepting raw transcripts or audio via a configurable local STT hook (e.g., Whisper CLI).
  - Structured extraction of decisions, tasks, and open questions split into Autonomy A (autonomous), B (owner fork), and C (owner action).
  - Bounded read-only fact-checker against local workspace files/Git repos (`verified | mismatch | unverified | conflict`) prior to writing `TASKS.md` / `HANDOFF.md`.
  - Closed-loop follow-up digest summarizing completed items, pending owner forks, and fact-check flags.
- **Acceptance criteria:** Deterministic offline mode using synthetic transcripts works with zero external STT/LLM deps; pluggable STT/LLM hooks documented and tested via mock executables.
- **Dependencies:** `aiwa-core` (Python 3.10+ stdlib); optional local Whisper CLI / LLM command.
- **Effort:** Medium (3–4 PRs).
- **Risks:** Local STT setup friction across OSes; hallucinated task assignments if fact-check step is bypassed.

---

### 4. Vault & Secrets Guard *(SHIPPED v1 Beta)*

**Status:** **Available today (Beta)** in [`modules/vault-and-secrets-guard/vault_guard.py`](../modules/vault-and-secrets-guard/vault_guard.py) (reproducible offline demo: `python3 modules/vault-and-secrets-guard/vault_guard.py demo`).
**Founder runtime status:** Running in the founder's workspace (`age` vault, host secrets auditor, sanitized Markdown search staging).

- **First useful v1 scope:**
  - `secrets-audit`: Strictly read-only scanner checking `.env`/key file permissions (`<= 0600`), duplicate secrets across files via truncated SHA-256 fingerprints (never prints secret values), and accidentally Git-tracked secret files.
  - `vault`: Zero-custom-crypto `age`-encrypted vault (`vault.age`) rendering machine `.env` files outside Git/sync roots while exporting a secret-free metadata index (`vault-index.json`) for agent rotation audits.
  - `search-stage`: Sanitized Markdown mirror builder stripping `access:` frontmatter, `secret`-tagged pages, and regex secret patterns before feeding local FTS/MCP/RAG indexes.
- **Acceptance criteria:** 100% generic (zero private default paths); `secrets-audit` and `search-stage` are pure Python stdlib; `vault` requires only the standard `age` binary.
- **Dependencies:** `aiwa-core` (optional `age` / `age-keygen`).
- **Effort:** Small–Medium (2–3 PRs — highest value-to-effort ratio after AI Subscription Manager).
- **Risks:** Key loss warning for `age` identity files; must maintain strict zero-secret-in-stdout invariants.

---

## On the Horizon

### 5. Multi-Agent Orchestrator
- **v1 scope:** Local-first isolated Git worktree worker runner with pluggable CLI harness adapters (Codex, Claude, Gemini, OpenCode, Ollama), structured terminal status ledger (`OSC 7501`), secret-scrubbed logs, and quota fuse integration.
- **Dependencies:** `aiwa-core`, `llm-router`.
- **Effort:** Large (5–7 PRs). **Risks:** Upstream CLI flag churn; autonomous code execution safety (must default to `dry-run`).

### 6. Autonomous Product Owner
- **v1 scope:** Portable `po-contract.yaml` schema, durable project-owned PO memory (surviving provider swaps), periodic scouting template, hypothesis/backlog maintenance, and A/B/C owner decision forks.
- **Dependencies:** `aiwa-core`, `multi-agent-orchestrator`.
- **Effort:** Medium–Large (3–5 PRs). **Risks:** Unbounded autonomous scope creep without strict A/B/C charters.

### 7. Mission Control (Local Panel)
- **v1 scope:** Lightweight localhost-only (`127.0.0.1`) Python stdlib HTTP server + vanilla JS/CSS dashboard rendering enabled modules (projects, tasks, subscriptions, telemetry charts, worker runs) with zero cloud VM requirements.
- **Dependencies:** `aiwa-core`, `ai-subscription-manager`.
- **Effort:** Large (5–6 PRs). **Risks:** Users accidentally exposing localhost panels publicly without auth (must bind `127.0.0.1` strictly and refuse `0.0.0.0` without explicit auth middleware).

### 8. Dynamic Workflow Engine *(Shipped as Public Beta — `modules/dynamic-workflows/`)*
- **Status:** Shipped as v1 Public Beta in [`modules/dynamic-workflows/`](../modules/dynamic-workflows/README.md) (also running in opt-in mode in the founder's workspace).
- **Shipped scope:** Multi-provider DAG orchestrator with Shadow Mode default, No-PAYG enforcement, `$0` local Ollama offload, confidential local-only fail-closed gates, parallel `ThreadPoolExecutor` execution, automatic failover, and cross-model independent critic verification.
- **Dependencies:** `aiwa-core`, `llm-router`.
- **Next step:** Gather community feedback on custom CLI `step_runner` adapters and multi-provider benchmarks.
