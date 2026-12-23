# AIWA Portable Integration Hub (`modules/integration-hub`)

A single, zero-secret catalog (`integrations.yaml`), CLI diagnostics tool, `AGENTS.md` block syncer, and thin **read-only MCP stdio server** so every AI assistant on your machine (Claude Code, Codex, Antigravity, Cursor, Gemini CLI) discovers the same local connectors instead of claiming "no access".

## Why it exists

When you switch between AI clients, each assistant sees only its own built-in plugins and forgets the local CLIs you already installed (`gh`, `ollama`, mail/calendar bridges, etc.). The Integration Hub solves this with:

- **One declarative YAML catalog** (zero tokens, zero secrets — rejected fail-closed if credentials appear).
- **Deterministic `AGENTS.md` / `CLAUDE.md` sync** between `<!-- BEGIN AIWA-INTEGRATIONS -->` and `<!-- END AIWA-INTEGRATIONS -->` markers (dry-run by default).
- **Read-only MCP stdio server** (`hub_cli.py mcp`) exposing `integrations_status`, `integrations_catalog`, and `integrations_agents_preview` over JSON-RPC 2.0 (MCP `2024-11-05` / `2025-03-26`).

## Prerequisites

- Python 3.9+ standard library only (zero third-party packages).
- No cloud accounts or new OAuth tokens required.

## 60-second quick start

```bash
# 1. Validate the synthetic example catalog
python3 modules/integration-hub/hub_cli.py validate

# 2. Check which declared CLIs exist in your local PATH (offline, zero subprocesses)
python3 modules/integration-hub/hub_cli.py status

# 3. Optional: run read-only health_cmd probes for installed CLIs
python3 modules/integration-hub/hub_cli.py status --live

# 4. Preview the AGENTS.md integration table (dry-run)
python3 modules/integration-hub/hub_cli.py sync-agents
```

Copy `modules/integration-hub/integrations.example.yaml` to your own workspace (for example `config/integrations.yaml`) and pass `--registry /path/to/integrations.yaml`.

## Wire into any MCP-compatible assistant

Point Claude Code, Codex, Antigravity, or Cursor at the read-only stdio server:

```json
{
  "mcpServers": {
    "aiwa-hub": {
      "command": "python3",
      "args": [
        "/path/to/aiw/modules/integration-hub/hub_cli.py",
        "--registry",
        "/path/to/integrations.yaml",
        "mcp"
      ]
    }
  }
}
```

## Security boundaries

- **Zero secrets in YAML:** `load_registry()` refuses secret-like tokens (GitHub PATs, API keys, JWTs, PEM keys, `Bearer` tokens, inline passwords) and symlinked files (`O_NOFOLLOW` + `S_ISREG`).
- **Strictly read-only MCP:** No write/mutate tools exist; `additionalProperties: false` is enforced on every tool call.
- **Recursion guard:** `AIWA_HUB_MCP_DEPTH` blocks nested CLI recursion fail-closed.
- **Secret & OTP scrubbing:** All error strings pass through `scrub_text()`.

## Upgrade and clean removal

- **Upgrade:** Pull the latest `lozhechkin/aiw` release; your custom `integrations.yaml` lives outside the module directory.
- **Removal:** Remove the `aiwa-hub` entry from your MCP config and delete `modules/integration-hub/` if unused — AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working unchanged.
