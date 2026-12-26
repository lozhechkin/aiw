# AIWA Corporate Edition (Individual Enterprise Mode) — Beta

Run an **individual** AIWA workspace inside a corporate network — connected to your **internal Corporate LLM Gateway**, local on-device models, and internal corporate MCP servers — with fail-closed Data-Classification routing, provider License/ToS guards, pre-flight DLP scanning, and zero third-party dependencies.

> **InfoSec / IT Reviewer?** Start with the 1-page [SECURITY-SHEET.md](SECURITY-SHEET.md).

## Why This Module Exists

Many engineers already have an **internal Corporate LLM Gateway** (plus internal Git, Jira/Linear, Confluence, and optional local Ollama/MLX) and sometimes can also plug in personal API keys or subscriptions through that gateway where provider terms allow. What is missing is a portable, auditable personal AI workspace that:

- Keeps `corp-confidential` code and tickets strictly inside corporate-managed or loopback models (fail-closed — never silently falls back to a personal model).
- Enforces **provider License / ToS compliance** on `personal-sub` routes (`tos_allows_corp_use: false` by default).
- Automatically elevates the data class when a prompt touches a corporate MCP server (e.g., `corp-tracker` elevates `public` → `corp-confidential`).
- Respects corporate `SSL_CERT_FILE` (internal CA bundle) and `HTTPS_PROXY`, bans external tunnels, and blocks consumer cloud-sync folders.

## Four Supported Model Tiers

All remote tiers can route through your single internal **Corporate LLM Gateway** (`via_corp_gateway: true`):

| Tier | Typical Backing | Default Allowed Data Classes | Notes |
| --- | --- | --- | --- |
| `corp-managed` | Company-paid frontier models on internal gateway | `corp-confidential`, `corp-internal`, `public` | Highest priority for confidential work |
| `local-device` | Loopback Ollama / MLX / vLLM (`127.0.0.1`) | `corp-confidential`, `corp-internal`, `public` | Zero network egress |
| `byok-api` | Your own zero-retention API key via corp gateway | `corp-internal`, `public` | Uses env-var token (`api_key_env`), never literal keys |
| `personal-sub` | Your personal AI subscription alias via corp gateway | `public` only by default | Hard-blocked for corporate data unless `tos_allows_corp_use: true` |

## Prerequisites

- Python 3.9+ (standard library only — zero `pip install`).
- Optional: your internal Corporate LLM Gateway URL & token in an environment variable (e.g., `CORP_LLM_GATEWAY_TOKEN`).
- Optional: corporate proxy/CA env vars (`HTTPS_PROXY`, `SSL_CERT_FILE`) if required by your corporate network.

## Quick Start (2 Minutes)

### 1. Run the offline zero-network rehearsal

```bash
python3 modules/corp-edition/corp_edition.py demo --json
```

This creates a temporary workspace, runs `doctor`, verifies `corp-confidential` routing, tests MCP class elevation (`public` + `corp-tracker` → `corp-confidential`), proves `personal-sub` fails closed when ToS disallows corporate use, and runs the DLP scanner.

### 2. Scaffold your individual corporate workspace

Dry-run first (default — writes nothing):

```bash
python3 modules/corp-edition/corp_edition.py init ~/work/aiwa-corp
```

Apply when ready (refuses consumer cloud-sync folders like OneDrive/Google Drive/iCloud; never overwrites existing files):

```bash
python3 modules/corp-edition/corp_edition.py init ~/work/aiwa-corp --apply
```

This creates:
- `AGENTS.md` — `corp-strict` behavioral boundaries for any AI coding assistant.
- `corp-policy.json` — model gateway routes, network rules, and custom DLP patterns (see [corp-policy.example.json](corp-policy.example.json)).
- `corp-mcp.json` — read-only corporate MCP catalog with per-server data classes (see [corp-mcp.example.json](corp-mcp.example.json)).

### 3. Edit your gateway URL & run compliance `doctor`

Replace `https://llm-gateway.corp.example/v1` and model aliases in `~/work/aiwa-corp/corp-policy.json` with your real internal gateway URL and aliases, keeping credentials strictly in environment variables (`api_key_env`):

```bash
export CORP_LLM_GATEWAY_TOKEN="..."
export SSL_CERT_FILE="/path/to/corp-root-ca.pem"   # if your corp proxy inspects TLS
export HTTPS_PROXY="http://proxy.corp.example:8080" # if required

python3 modules/corp-edition/corp_edition.py doctor ~/work/aiwa-corp --json
```

### 4. Ask the router which gateway alias is compliant for a task

```bash
# Confidential coding task -> selects corp-managed (or local-device)
python3 modules/corp-edition/corp_edition.py route ~/work/aiwa-corp/corp-policy.json \
  --class corp-confidential --task coding --json

# Public prompt that touches internal Jira MCP -> auto-elevates to corp-confidential
python3 modules/corp-edition/corp_edition.py route ~/work/aiwa-corp/corp-policy.json \
  --class public --task analysis \
  --mcp-catalog ~/work/aiwa-corp/corp-mcp.json \
  --require-mcp corp-tracker --json
```

Exit code is `0` when a compliant route is selected, or `2` (`no_compliant_route_fail_closed`) when policy blocks the request.

### 5. Pre-flight DLP & secret scan

```bash
python3 modules/corp-edition/corp_edition.py scan draft.md \
  --policy ~/work/aiwa-corp/corp-policy.json --json
```

Exit code is `0` if clean, `2` if any built-in secret pattern or custom corporate DLP regex matches (raw secrets are never echoed in `redacted_preview`).

### 6. Run the loopback OpenAI-compatible DLP & Policy Proxy (`corp_proxy.py`)

Point any OpenAI-compatible coding CLI or IDE (`Codex`, `Cursor`, `OpenCode`, custom scripts) at `http://127.0.0.1:18432/v1` so every prompt automatically passes pre-flight DLP scanning, Data-Classification / MCP elevation, and Provider ToS guards before reaching your Corporate LLM Gateway:

```bash
# Safe local dry-run test first (no upstream calls):
python3 modules/corp-edition/corp_proxy.py ~/work/aiwa-corp/corp-policy.json \
  --mcp-catalog ~/work/aiwa-corp/corp-mcp.json \
  --audit-log ~/work/aiwa-corp/.aiwa-proxy-audit.jsonl \
  --dry-run-proxy

# Live mode (honors SSL_CERT_FILE, HTTPS_PROXY, and policy api_key_env):
python3 modules/corp-edition/corp_proxy.py ~/work/aiwa-corp/corp-policy.json \
  --mcp-catalog ~/work/aiwa-corp/corp-mcp.json \
  --audit-log ~/work/aiwa-corp/.aiwa-proxy-audit.jsonl

# In your corporate agent shell (OpenAI-compatible: Codex / Cursor / OpenCode):
export OPENAI_BASE_URL="http://127.0.0.1:18432/v1"
export OPENAI_API_KEY="local-proxy-placeholder"  # proxy injects real CORP_LLM_GATEWAY_TOKEN from env

# Or for Anthropic-compatible clients (Claude Code via POST /v1/messages + SSE):
export ANTHROPIC_BASE_URL="http://127.0.0.1:18432"
export ANTHROPIC_API_KEY="local-proxy-placeholder"
```

- **Endpoints & streaming:** supports `POST /v1/chat/completions`, `POST /v1/responses`, and `POST /v1/messages` (Anthropic) with incremental SSE streaming (`stream: true`), plus `GET /healthz` and `GET /v1/models`.
- **Loopback-only:** refuses to bind to any non-loopback interface (`0.0.0.0` is blocked at startup).
- **Default fail-closed:** requests without `X-AIWA-Data-Class` default to `corp-confidential`; optional headers `X-AIWA-Task` and `X-AIWA-MCP` (comma-separated MCP IDs) control task matching and automatic class elevation.
- **Zero prompt logging:** `--audit-log` writes `0600` metadata-only JSONL (`ts`, `decision`, `http_status`, `effective_class`, `route_id`, `dlp_findings`) — never prompt text or tokens.

## Hybrid Coexistence (Personal + Corporate AIWA on One Machine)

Personal AIWA and Corporate AIWA can safely coexist on a hybrid workstation **only as two strictly isolated contours** sharing just the public MIT code and methodology (and optionally stateless `127.0.0.1` local Ollama).

Scaffold with `--hybrid` to generate isolation templates (`.gitconfig-corp.example`, `corp-shell.env.example`, and project-scoped `.mcp.json`):

```bash
python3 modules/corp-edition/corp_edition.py init ~/work/aiwa-corp --hybrid --apply
```

Then audit isolation before starting a corporate session:

```bash
source ~/work/aiwa-corp/corp-shell.env
python3 modules/corp-edition/corp_edition.py hybrid-check ~/work/aiwa-corp \
  --personal-dir ~/personal/aiwa --json
```

`hybrid-check` fails closed if:
1. Corporate and personal workspace directories overlap or nest, or `corp_dir` is inside a consumer cloud-sync folder.
2. `AIWS_ROOT`, `AIWS_PROFILE`, `CLAUDE_CONFIG_DIR`, or `CODEX_HOME` point into the personal directory (and warns when agent config dirs are unset so global personal plugins/MCPs cannot leak into corporate sessions).
3. Personal connector env vars (`TELEGRAM_BOT_TOKEN`, `GMAIL_*`, `GDRIVE_*`, `AIWA_PERSONAL_*`, `PERSONAL_*_API_KEY`) are present in the corporate shell.
4. Any consumer/personal MCP server (`gmail`, `gdrive`, `gdocs`, `gcalendar`, `outlook`, `telegram`, `icloud`) appears in `corp-mcp.json` or `.mcp.json`.
5. A consumer email domain appears in `.gitconfig-corp` or `.git/config` inside the corporate workspace.

## Security Boundaries

- **Fail-closed:** Unknown data classes, unknown MCP servers, invalid/non-HTTPS remote gateways, non-loopback `local-device` URLs, and ToS-blocked `personal-sub` routes are rejected rather than silently downgraded.
- **No external tunnels:** `doctor` fails if `allow_external_tunnels` is `true` or `local_bind_host` is not loopback (`127.0.0.1` / `localhost` / `::1`).
- **No literal secrets:** `doctor` fails if any route contains a literal `api_key` or secret-like token.
- **Read-only MCP default:** `corp-mcp.example.json` configures `corp-git`, `corp-tracker`, and `corp-wiki` as `read-only`.

## Upgrade & Clean Removal

- **Upgrade:** Pull the latest `lozhechkin/aiw` and re-run `corp_edition.py doctor <workspace>` to validate your existing `corp-policy.json` and `corp-mcp.json` against any new checks.
- **Removal:** Delete `modules/corp-edition/` and your local `~/work/aiwa-corp` directory. AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working unchanged.

---

See also: [SECURITY-SHEET.md](SECURITY-SHEET.md) · [corp-policy.example.json](corp-policy.example.json) · [corp-mcp.example.json](corp-mcp.example.json) · [All AIWA Modules](../README.md)
