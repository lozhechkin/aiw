# AIWA Modules & Public Roadmap Catalog

AIWA follows an **Arduino-style modular architecture**: start in 2 minutes with the zero-dependency Core CLI (`aiworkspace.py` / `aiwa`), and snap on optional modules only when you have a concrete problem to solve.

The machine-readable source of truth for all modules, starter presets, user scenarios, and horizons is [`catalog/modules.json`](../catalog/modules.json) (checked in CI by [`tests/test_modules_catalog.py`](../tests/test_modules_catalog.py)).

## Available Today (17 Components: Core + 16 DIY Modules)

| Module | Directory | What it solves | Runtime stack | Founder's workspace |
| --- | --- | --- | --- | --- |
| **AIWA Core** | [`aiworkspace.py`](../aiworkspace.py) | Portable Markdown + Git workspace, tasks, and cross-model `aiwa start` / `aiwa close` handoffs | Pure Python 3.9+ stdlib | Running daily |
| **Dynamic & Local LLM Router** | [`modules/llm-router/`](llm-router/README.md) | Declarative routing across `$0` local Ollama/vLLM nodes, APIs, and CLI lanes with privacy gates and a 92% quota fuse | Pure Python 3.9+ stdlib | Running (extended locally) |
| **FinOps & Pricing Registry** | [`modules/finops-registry/`](finops-registry/README.md) | Source-cited pricing/limit YAML validator and monthly/annual TCO rollup | Pure Python 3.9+ stdlib | Running |
| **AI Subscription Manager (Beta)** | [`modules/finops-registry/sub_manager.py`](finops-registry/README.md) | Local CLI log scanning (6 collectors), `0600` SQLite WAL telemetry, renewal alerts & Measured/Estimated/Unavailable ROI signals | Pure Python 3.9+ stdlib + SQLite | Running daily (15m timer) |
| **Second Brain Wiki** | [`modules/second-brain-wiki/`](second-brain-wiki/README.md) | Three-layer Markdown knowledge base (`raw/`, `atoms/`, `wiki/`), backlinks, linter, and privacy-filtered agent slices | Pure Python 3.9+ stdlib | Running |
| **Vault & Secrets Guard (Beta)** | [`modules/vault-and-secrets-guard/`](vault-and-secrets-guard/README.md) | Read-only host `.env`/Git secrets auditor, fail-closed sanitized search staging & zero-custom-crypto `age` vault | Pure Python 3.9+ stdlib (+ optional `age`) | Running |
| **Personal AI Chief of Staff (Beta)** | [`modules/personal-chief-of-staff/`](personal-chief-of-staff/README.md) | GTD over `TASKS.md`, bilingual Commitments Radar (draft-first) & Pre-Meeting 1-Pagers with offline demo | Pure Python 3.9+ stdlib + SQLite | Running daily/weekly |
| **Voice to Action (Beta)** | [`modules/voice-to-action/`](voice-to-action/README.md) | Immutable `0600` secret-scrubbed transcript ledger, A/B/C triage, read-only workspace fact-checker & idempotent digests | Pure Python 3.9+ stdlib (+ optional STT/LLM) | Running (extended locally) |
| **Telegram Inbox Worker** | [`modules/telegram-inbox-worker/`](telegram-inbox-worker/README.md) | Capture private Telegram text, optional Whisper voice notes, and tasks into `00 Inbox` with secret scrubbing | Cloudflare Workers Free | Running (extended) |
| **GitHub MCP Proxy** | [`modules/github-mcp-proxy/`](github-mcp-proxy/README.md) | Scoped OAuth 2.1 + PKCE branch/PR proxy blocking direct pushes to `main`, merges, and deletions | Cloudflare Workers Free | Running |
| **Sync Recipes & Software Factory** | [`modules/sync-and-factory/`](sync-and-factory/README.md) | Multi-device sync recipes (Drive, Syncthing, iCloud, Obsidian + Working Copy) + portable `aiwa-build` skill | Markdown + `SKILL.md` | Running |
| **Portable Integration Hub (Beta)** | [`modules/integration-hub/`](integration-hub/README.md) | Zero-secret connector catalog (`integrations.yaml`), CLI diagnostics, `AGENTS.md` syncer & read-only MCP stdio server | Pure Python 3.9+ stdlib | Running |
| **Dynamic Workflows (Beta)** | [`modules/dynamic-workflows/`](dynamic-workflows/README.md) | Multi-provider DAG orchestrator with Shadow Mode default, No-PAYG, `$0` local offload, parallel execution & cross-model critic | Pure Python 3.9+ stdlib + SQLite | Running (opt-in) |
| **Mobile Companion Bridge (Beta)** | [`modules/mobile-companion/`](mobile-companion/README.md) | Bring-Your-Own-Server Mobile Protocol v1 bridge with `aiwa://pair` `aiwa://pair` URI onboarding, Inbox capture, offline wiki & plugin manifests | Pure Python 3.9+ stdlib | Running |
| **Corporate Edition (Beta)** | [`modules/corp-edition/`](corp-edition/README.md) | Individual enterprise mode for internal Corporate LLM Gateways (corp/local/BYOK/ToS-gated personal), MCP class elevation, DLP & Security Sheet | Pure Python 3.9+ stdlib | New (Beta) |
| **Session Hub & Multi-Backend Chat (Beta)** | [`modules/session-hub/`](session-hub/README.md) | Portable SQLite WAL thread store, backend switcher (Codex, Claude, Gemini, OpenCode, Ollama, SSH), SQLite thread persistence & Markdown export control | Pure Python 3.9+ stdlib + SQLite | Running |
| **Portable GWS Bridge (Beta)** | [`modules/gws-bridge/`](gws-bridge/README.md) | Provider-independent 3-tier Google Gmail, Calendar & Drive (standalone OAuth) CLI bridge (`standalone-oauth` -> `gog-cli` -> IDE plugin) | Pure Python 3.9+ stdlib | Running |

## Companion Tooling

| Tool | Location | What it solves | Runtime stack | Status |
| --- | --- | --- | --- | --- |
| **AIWA Meta-Eval (`aiwa eval`)** | [`aiwa_eval/`](../aiwa_eval/) · [docs](../docs/EVAL.md) | Local-first multi-provider evaluation harness, rolling drift detection (`>= 10%`), and non-mutating router/subscription recommendations with confidential local-only isolation | Pure Python 3.9+ stdlib + SQLite | Available (Beta) |

## Coming Next & On the Horizon

See [`docs/ROADMAP-MODULES.md`](../docs/ROADMAP-MODULES.md), [Discussions #105](https://github.com/lozhechkin/aiw/discussions/105), and [`https://aiwa.build/modules/#roadmap`](https://aiwa.build/modules/#roadmap) for detailed extraction plans, community voting, and honest maturity statuses:

- **Coming next:** *All 4 modules from the first extraction wave (`AI Subscription Manager`, `Vault & Secrets Guard`, `Personal AI Chief of Staff`, `Voice to Action`) are now shipped as v1 Beta!* Vote on the next wave in [Discussions #105](https://github.com/lozhechkin/aiw/discussions/105).
- **On the horizon:** `Multi-Agent Orchestrator`, `Autonomous Product Owner`, and `Mission Control (Local Panel)` *(running in founder's workspace)*.

## Module Design Contract (Including Future Community Modules)

Every module under `modules/<name>/` follows six invariants:

1. **Zero personal data or secrets:** Include only synthetic examples (`*.example.yaml`, `*.example.json`, `wrangler.toml.example`). Real credentials, emails, tokens, and host-specific paths are blocked by CI (`gitleaks` + `tests/test_public_hygiene.py`).
2. **Self-contained documentation:** Each module ships its own `README.md` with prerequisites, security boundaries, quick start, upgrade, and clean removal steps.
3. **Offline tests:** Deterministic unit tests runnable without live cloud credentials.
4. **Core independence:** Failing to configure or remove any module must never break AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`).
5. **One reproducible user scenario:** Every public module must deliver at least one complete, verifiable user outcome.
6. **Strict workspace scope & example budget:** Modules and bundled examples must stay strictly on-topic for AI workspaces (no games, lifestyle widgets, or off-topic showcase apps; at most 1 interactive HTML/UI plugin example per module, enforced by `tests/test_public_hygiene.py` and documented in [`CONTRIBUTING.md`](../CONTRIBUTING.md)).

Return to the [main README](../README.md) or the [CLI reference](../docs/CLI-REFERENCE.md).
