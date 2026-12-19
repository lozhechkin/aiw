# AIWA Modules (DIY / Lego Architecture)

AIWA Core (`aiworkspace.py` / `aiwa`) is intentionally minimal and zero-dependency. Optional capabilities live under `modules/` as independent, opt-in building blocks that you can adopt individually without pulling in infrastructure you do not need.

## Module Catalog (All 6 Core DIY Modules)

| Module | Directory | What it solves | Runtime stack | Status |
| --- | --- | --- | --- | --- |
| **Dynamic & Local LLM Router** | [`modules/llm-router/`](llm-router/README.md) | Multi-provider routing across `$0` local Ollama nodes, prepaid subscriptions, and CLI lanes with sensitivity gates and quota fuses | Pure Python 3.9+ stdlib | Available |
| **FinOps & Pricing Registry** | [`modules/finops-registry/`](finops-registry/README.md) | Auditable, source-cited pricing/limit registry validator and monthly/annual TCO rollup | Pure Python 3.9+ stdlib | Available |
| **Second Brain Wiki** | [`modules/second-brain-wiki/`](second-brain-wiki/README.md) | Markdown knowledge base (`raw/`, `atoms/`, `wiki/`), backlink index builder, linter, and sensitivity-filtered agent context slice | Pure Python 3.9+ stdlib | Available |
| **Telegram Inbox Worker** | [`modules/telegram-inbox-worker/`](telegram-inbox-worker/README.md) | Capture text and voice notes from Telegram into `00 Inbox` with KV idempotency and secret scrubbing | Cloudflare Workers Free (zero runtime deps) | Available |
| **GitHub MCP Proxy** | [`modules/github-mcp-proxy/`](github-mcp-proxy/README.md) | Scoped OAuth 2.1 + PKCE branch/PR MCP proxy for assistants that need guarded GitHub access | Cloudflare Workers Free | Available |
| **Sync Recipes & Software Factory** | [`modules/sync-and-factory/`](sync-and-factory/README.md) | Multi-host sync guides (Drive, Syncthing, iCloud, Obsidian + Working Copy) and portable intake/constitution skill (`aiwa-build`) | Markdown + `SKILL.md` | Available |

## Module Design Contract

Every module under `modules/<name>/` follows four invariants:

1. **Zero personal data or secrets:** Include only synthetic examples (`*.example.yaml`, `*.example.json`, `wrangler.toml.example`). Real credentials, emails, tokens, and host-specific paths are strictly forbidden and blocked by CI (`gitleaks` + `tests/test_public_hygiene.py`).
2. **Self-contained documentation:** Each module ships its own `README.md` with prerequisites, security boundaries, quick start, and clean removal steps.
3. **Offline tests:** Each module provides deterministic, offline unit tests runnable without live cloud credentials.
4. **Core independence:** Failing to configure or deploy any module must never break AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`).

Return to the [main README](../README.md) or the [CLI reference](../docs/CLI-REFERENCE.md).
