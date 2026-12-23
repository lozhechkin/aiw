# AIWA Module: Vault & Secrets Guard

Zero-dependency Python 3.9+ stdlib security hygiene toolkit (plus optional standard [`age`](https://age-encryption.org) binary for encrypted vault operations).

## Three Security Primitives

1. **Read-Only Host Secrets Auditor (`secrets-audit`):**
   - Flags `.env` and key files with permissions looser than `0600`.
   - Detects duplicate secret values across files using truncated 12-char SHA-256 fingerprints (`fp:...`) — **never prints or logs secret values**.
   - Checks Git repositories (`git ls-files`, read-only) for accidentally tracked `.env`, `.pem`, `.key`, or credential files.
2. **Sanitized Markdown Search Staging (`search-stage`):**
   - Builds a clean read-only Markdown mirror for local FTS, MCP, or RAG search tools.
   - Fails closed on `confidential`, `secret`, or unknown `sensitivity:` frontmatter.
   - Strips `access:` frontmatter blocks completely and redacts high-confidence inline tokens and private key blocks (`[REDACTED_SECRET]`, `[REDACTED_PRIVATE_KEY]`).
3. **Zero-Custom-Crypto `age` Vault (`vault`):**
   - Delegates all encryption/decryption strictly to the standard `age` binary (via stdin/memory pipes — no plaintext temp files).
   - Refuses to render `.env` inside any Git working tree or cloud-synced folder (Drive, iCloud, Dropbox, OneDrive).
   - Enforces `0600` permissions via `O_NOFOLLOW` and exports a strictly **secret-free** `vault-index.json` (with `expires_at`, `scopes`, `owner_hub`, `auth_mode`, and clean `https://` `renew_url` deep-links) so AI agents can run `vault check-expiry` and emit actionable renewal cards without ever seeing secret values.

## Solving the "Token Tax": Eliminate → Isolate → Audit

Modern AI coding makes writing an app take 5 minutes, while babysitting one-time API tokens, expired PATs, and `.env` sprawl across unfamiliar dashboards takes 45. AIWA solves this structurally in three layers:

1. **Eliminate static tokens where possible:** Prefer OIDC federation for CI/storage deploys (GitHub Actions → R2/AWS/GCP), OAuth CLIs (`gh auth`, `wrangler login`, `gcloud`) or GitHub Apps, and `$0` local Ollama + flat-rate CLI subscriptions over proliferating PAYG API keys.
2. **Isolate remaining tokens behind an Agent-Blind Hub:** Instead of copying deploy or messaging tokens into every project `.env`, place one isolated privileged broker service per domain (e.g., a local systemd Deploy Hub that reads a root-only `.env`, verifies green GitHub CI on the requested SHA, and deploys on behalf of an unprivileged agent). The AI agent never has read access to the token.
3. **Audit the unavoidable leftovers without exposing values:** Store unavoidable one-time keys once in `vault.age`, record `scopes`, `expires_at`, and the direct `renew_url` in `vault-index.json`, and run `vault check-expiry --warn-days 14` weekly so renewal takes 45 seconds instead of hunting through redesigned UIs.

## 30-Second Offline Demo (No `age` Binary Required)

```bash
python3 modules/vault-and-secrets-guard/vault_guard.py demo
```

## Real Local Usage

```bash
# 1. Read-only host secrets hygiene audit
python3 modules/vault-and-secrets-guard/vault_guard.py secrets-audit \
  --root ~/.config/aiwa \
  --git-repo ~/Projects/my-repo

# 2. Build a sanitized Markdown search mirror (fail-closed: public + personal only)
python3 modules/vault-and-secrets-guard/vault_guard.py search-stage \
  --source ~/aiwa-wiki \
  --target ~/.cache/aiwa-search-mirror \
  --max-sensitivity personal

# 3. Encrypt a structured vault JSON via `age` & export secret-free metadata index
# (First generate an age key outside Git: age-keygen -o ~/.config/age/keys.txt && chmod 600 ~/.config/age/keys.txt)
python3 modules/vault-and-secrets-guard/vault_guard.py vault encrypt \
  --input /tmp/my-vault.json \
  --vault ~/.config/aiwa/vault.age \
  --recipients ~/.config/age/recipients.txt \
  --index ~/AIWorkspace/99\ System/vault-index.json

# 4. Decrypt in memory and render a 0600 .env strictly outside Git and cloud sync
python3 modules/vault-and-secrets-guard/vault_guard.py vault render-env \
  --vault ~/.config/aiwa/vault.age \
  --identity ~/.config/age/keys.txt \
  --output ~/.config/aiwa/workstation.env \
  --target workstation

# 5. Read-only expiry check & renewal cards (zero secret values, safe for any AI agent)
python3 modules/vault-and-secrets-guard/vault_guard.py vault check-expiry \
  --index ~/AIWorkspace/99\ System/vault-index.json \
  --warn-days 14
```

## Upgrade & Clean Removal

- **Upgrade:** `git pull` inside your `aiw` clone.
- **Remove:** Delete your staged search mirror (`.cache/aiwa-search-mirror`) if unused; AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working untouched. Keep a backup of your `age` identity key (`~/.config/age/keys.txt`) before deleting any encrypted `vault.age`.

Return to the [AIWA README](../../README.md).
