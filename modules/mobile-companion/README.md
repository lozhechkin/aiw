# AIWA Mobile Companion (`modules/mobile-companion`)

Zero-dependency Python 3.9+ stdlib server implementing **AIWA Mobile Protocol v1** for the **Bring Your Own Server** iOS companion app (`AIWA Mobile`).

## What it does
- **Zero central backend (`$0` hosting, `Data Not Collected`):** Runs directly on your Mac, Linux host, or VPS (`127.0.0.1:8788`), exposed via Tailscale, Cloudflare Tunnel, or LAN.
- **Dynamic capabilities (`/api/mobile/v1/capabilities`):** The mobile app adapts its tabs automatically based on what your workspace enables (`today`, `voice`, `capture`, `decisions`, optional `wiki`, optional `plugins`).
- **5-second QR / URI onboarding (`pair`):** Generates a 32-byte `0600` bearer token and prints an `aiwa://pair?url=https://...&token=...` URI.
- **Idempotent Inbox Capture (`/api/mobile/v1/capture`):** Deduplicates by `client_id` and rejects secret patterns before writing to `00 Inbox/`.
- **Offline Markdown Wiki Snapshot (`/api/mobile/v1/wiki/snapshot`):** Builds a compact offline snapshot with `sha256` etag while stripping `access:` metadata fields and skipping symlinks/hidden files.
- **Offline HTML5 Workspace Plugins (`/api/mobile/v1/plugins`):** Lists verified static HTML5/JS/CSS extension bundles (`manifest.json` + `sha256`) for offline `WKWebView` caching.

## Quickstart

### 1. Reproducible offline demo (no network socket)
```bash
python3 modules/mobile-companion/mobile_server.py demo
```

### 2. Generate pairing URI (`aiwa://pair`)
```bash
python3 modules/mobile-companion/mobile_server.py pair --url https://aiwa-mobile.example.com
```
Open the generated `aiwa://pair?...` link (or scan it as a QR code) in the AIWA Mobile app.

### 3. Run the local server
```bash
python3 modules/mobile-companion/mobile_server.py serve \
  --workspace ~/AIWorkspace \
  --wiki-dir ~/AIWorkspace/wiki \
  --port 8788
```

## Upgrade & Removal
- **Upgrade:** `git pull` on `lozhechkin/aiw` and restart the server process.
- **Remove:** stop the server and remove `modules/mobile-companion` + `~/.config/aiwa/mobile-token`. Core `aiwa` CLI commands remain completely unaffected.
