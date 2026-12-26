# AIWA Corporate Edition — One-Page Security Sheet (for InfoSec / IT Review)

> **Purpose:** Concise architectural and security brief for deploying an individual AIWA workspace inside a managed corporate workstation and internal network.

## 1. Software Supply Chain & Runtime Footprint

| Property | Value |
| --- | --- |
| **License** | MIT Open Source (`lozhechkin/aiw`) |
| **Runtime** | Pure Python 3.9+ standard library (`corp_edition.py` + `aiworkspace.py`) |
| **Third-party packages (`pip` / `npm`)** | **Zero** required for Core and Corporate Edition |
| **Telemetry / Phone-home / Auto-update** | **None** — zero outbound connections unless explicitly invoked against your configured Corporate LLM Gateway |
| **Background daemons / External tunnels** | **Disabled** (`allow_external_tunnels: false`, `local_bind_host: 127.0.0.1` enforced by `doctor`) |
| **Root / Admin privileges** | **Not required** — runs strictly in user space on a local folder |

## 2. Data Residency & Storage Boundaries

- **Plaintext Git + Markdown only:** All workspace memory (`PROJECT.md`, `TASKS.md`, `handoffs/`, `AGENTS.md`) lives in a local folder or your organization's internal Git server (GitHub Enterprise / GitLab Self-Managed / Bitbucket Data Center).
- **No consumer cloud sync:** `init` and `doctor` reject paths inside consumer cloud-sync folders (`iCloud`, `Google Drive`, `Dropbox`, `OneDrive`, `Syncthing`).
- **No literal credentials in config:** `corp-policy.json` accepts only environment variable names (`api_key_env`), never literal keys. `doctor` fails closed if any literal `api_key` or secret pattern appears anywhere in policy JSON.

## 3. Corporate LLM Gateway & Provider License / ToS Controls

AIWA Corporate Edition is built for organizations that operate an **internal Corporate LLM Gateway** (OpenAI-compatible endpoint behind corporate SSO/VPN/proxy) where employees can access:

1. **`corp-managed`:** Organization-licensed models (e.g., enterprise zero-data-retention Bedrock / Vertex / Azure OpenAI / internal hosted models). Approved for `corp-confidential`, `corp-internal`, and `public`.
2. **`local-device`:** On-device loopback inference (`127.0.0.1` Ollama / MLX / vLLM). Zero network egress. Approved for `corp-confidential`, `corp-internal`, and `public`.
3. **`byok-api`:** Individual Bring-Your-Own-Key API routes registered in the Corporate LLM Gateway (subject to corporate gateway DLP/audit logging and zero-retention API terms). Default policy restricts to `corp-internal` and `public` (configurable per company rules).
4. **`personal-sub`:** Individual personal AI subscriptions routed through the Corporate LLM Gateway **only where provider Terms of Service permit**.
   - **Fail-closed ToS guard:** `tos_allows_corp_use` defaults to `false`.
   - `doctor` rejects any `personal-sub` route that lists `corp-internal` or `corp-confidential` while `tos_allows_corp_use: false`.
   - `route` refuses to select a `personal-sub` route for non-`public` data unless `tos_allows_corp_use: true` is explicitly set after legal/InfoSec verification.

## 4. Data-Classification Firewall & MCP Isolation

- **Fail-closed routing:** If no compliant route matches the effective data class (`corp-confidential` > `corp-internal` > `public`), `route` exits non-zero (`2`, `no_compliant_route_fail_closed`) instead of falling back to an external or personal model.
- **Automatic MCP class elevation:** Invoking `route --require-mcp <server_id>` raises the effective data class to `max(requested_class, mcp.data_class)`. A `public` prompt that pulls context from `corp-tracker` (`corp-confidential`) is automatically forced onto a `corp-managed` or `local-device` route.
- **Read-only MCP default:** `corp-mcp.json` defaults every internal MCP server (`corp-git`, `corp-tracker`, `corp-wiki`) to `mode: "read-only"`. Any `scoped-write` entry triggers an explicit warning in `doctor` requiring a human confirmation gate.

## 5. Corporate Network, TLS & Pre-Flight DLP

- **TLS & Proxy:** Honors standard corporate environment variables (`SSL_CERT_FILE` for internal root CA bundles and `HTTPS_PROXY` / `NO_PROXY`). All non-loopback gateways require `https://` and forbid embedded URL credentials.
- **Pre-flight DLP & Secret Scanner:** `corp_edition.py scan` checks text/prompts/files for 9 built-in secret classes (GitHub PATs, `sk-` API keys, Google/AWS/Slack keys, PEM private keys, JWTs, `age` keys, Bearer tokens) plus custom regexes in `dlp.blocked_patterns` — reporting findings without echoing raw secret values.
- **Loopback Policy Proxy (`corp_proxy.py`):** Optional local OpenAI-compatible HTTP proxy strictly bound to `127.0.0.1`/`localhost`/`::1` (refuses non-loopback bind and non-compliant policy at startup). Enforces DLP scanning (HTTP `400`), fail-closed Data-Classification/MCP/ToS routing (HTTP `403`), env-only gateway token injection (never forwards client keys; HTTP `503` if unset), and `0600` metadata-only JSONL audit logs with zero prompt persistence.

## 6. Hybrid Workstation Coexistence Controls

When an individual uses both a personal AIWA contour and Corporate Edition on the same machine, `corp_edition.py hybrid-check` enforces hard contour separation:

- **Disjoint filesystem roots:** Corporate and personal directories cannot overlap or nest; corporate folders cannot reside in consumer cloud-sync paths.
- **Isolated CLI agent homes & env:** `corp-shell.env.example` scrubs personal env vars (`TELEGRAM_*`, `GMAIL_*`, `GDRIVE_*`, `PERSONAL_*_API_KEY`) and pins separate `CLAUDE_CONFIG_DIR` / `CODEX_HOME` / `AIWS_ROOT` so global personal plugins cannot leak into corporate sessions.
- **Zero personal MCP bleed:** `hybrid-check` fails closed if any consumer connector (`gmail`, `gdrive`, `outlook`, `telegram`, `icloud`, etc.) is listed in `corp-mcp.json` or project `.mcp.json`.
- **Git identity isolation:** `.gitconfig-corp.example` uses `git includeIf` with a dedicated corporate SSH key and email; `hybrid-check` rejects consumer email domains in corporate Git configs.

## 7. Clean Removal

Delete the local workspace directory and `modules/corp-edition/`. No OS services, kernel extensions, browser plugins, or registry keys are installed.

---

Back to [Corporate Edition README](README.md).
