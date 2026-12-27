# AIWA Vendor-Independent Google Workspace Bridge (Beta)

Read-only, zero-dependency bridge for **Gmail**, **Google Calendar**, and **Google Drive** metadata that works identically from any agent runtime (`Claude Code`, `Codex CLI`, `OpenCode`, `Gemini CLI`, or `systemd` schedules) without tying your workspace to a single IDE's plugin ecosystem.

## Quick Start
```bash
# 1. Check current independence status
python3 modules/gws-bridge/gws_bridge.py status

# 2. Generate read-only OAuth2 consent URL for your own Google Cloud Desktop OAuth client
python3 modules/gws-bridge/gws_bridge.py auth-url --client-id "<YOUR_CLIENT_ID>"

# 3. Store client_id + client_secret + refresh_token atomically with 0600 perms (outside Git/Drive)
python3 modules/gws-bridge/gws_bridge.py import-token --from-stdin
```

## Security Invariants
- Refuses symlinks (`O_NOFOLLOW`), non-`0600` files, and storing credentials inside Git repositories or Google Drive folders.
- Strict HTTPS host allowlist (`oauth2.googleapis.com`, `gmail.googleapis.com`, `www.googleapis.com`, `docs.googleapis.com`) with HTTP redirects disabled.
- Redacts OTP verification codes from returned message snippets.
- Removing `modules/gws-bridge/` never affects AIWA Core.
