# AIWA Module: GitHub MCP Branch-PR Proxy

A Cloudflare Worker (Workers Free) that gives MCP-capable AI clients (Gemini, Antigravity, or custom MCP clients) strictly scoped, OAuth 2.1 + PKCE access to approved GitHub repositories — allowing branch creation, file commits on feature branches, pull request creation, and comments while **blocking direct pushes to `main`, deletions, merges, and protective-path edits**.

## Security model

- **OAuth 2.1 + PKCE (S256):** Clients authenticate via OAuth against your custom domain (`/authorize`, `/token`, `/mcp`); the Worker holds your fine-grained `GITHUB_MCP_PAT` strictly in Cloudflare Workers Secrets and never exposes it to clients.
- **Explicit repository allowlist:** Controlled by `ALLOWED_GITHUB_OWNER` and `ALLOWED_REPOSITORIES` in your private `wrangler.jsonc` (gitignored; copy from `wrangler.example.jsonc`).
- **Branch-only writes & atomic head checks:** Writes are confined to feature branches with atomic branch-head verification so concurrent commits cannot race or overwrite directories.
- **Zero content logging:** `observability.enabled = false`, `workers_dev = false`, `preview_urls = false`.

## Quick start (Node 22.12+ and Wrangler)

```bash
cd modules/github-mcp-proxy
npm ci --ignore-scripts
npm run typecheck
npm test
```

To deploy to your own Cloudflare account:
1. Copy `wrangler.example.jsonc` to `wrangler.jsonc` (never commit `wrangler.jsonc`).
2. Create a KV namespace (`OAUTH_KV`) and fill in your `account_id`, custom domain route, `ALLOWED_GITHUB_OWNER`, and `ALLOWED_REPOSITORIES`.
3. Upload your fine-grained GitHub PAT (`Contents: Read & Write`, `Pull requests: Read & Write` on selected repos only) via `npx wrangler secret put GITHUB_MCP_PAT`.
4. Deploy with `npx wrangler deploy`, then connect your MCP client to `https://<your-custom-domain>/mcp`.

Return to the [AIWA README](../../README.md).
