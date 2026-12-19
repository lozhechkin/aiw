# AIWA Module: Telegram Inbox Worker

A zero-runtime-dependency Cloudflare Worker (Workers Free) that captures text messages, optional voice notes (transcribed via Cloudflare Workers AI Whisper), and forwarded `/task` items from your private Telegram chat straight into Markdown files in Google Drive (`00 Inbox/telegram`).

## Security & reliability guarantees

- **Single-owner gate:** Only messages from your configured `OWNER_CHAT_ID` in a private chat are processed; webhook requests must match both a secret URL path (`WEBHOOK_PATH`) and `X-Telegram-Bot-Api-Secret-Token` (constant-time compare).
- **KV idempotency:** Telegram `update_id` values are recorded in Cloudflare KV before writing so webhook retries never create duplicate files.
- **Built-in secret scrubber:** Recognizable tokens (`ghp_`, `github_pat_`, `sk-`, `AIza`, `AKIA`, Slack/Telegram tokens, PEM private keys) are rejected before leaving the Worker.
- **Minimal Google scope (`drive.file`):** The Worker can only access folders/files it created itself, never your full Google Drive.
- **Zero content logs:** `[observability] enabled = false`; `workers_dev = false`; `preview_urls = false`.

## Quick start (Node 22+ and Wrangler)

```bash
cd modules/telegram-inbox-worker
npm ci --ignore-scripts
npm test
```

To deploy to your own Cloudflare account:
1. Create a Telegram bot via `@BotFather` and note your personal `chat_id` (e.g. via `@userinfobot`).
2. Create a Google Cloud OAuth Desktop client with scope `https://www.googleapis.com/auth/drive.file`.
3. Copy `wrangler.toml.example` to `wrangler.toml` (never commit `wrangler.toml`), bind a KV namespace `STATE`, and set `OWNER_CHAT_ID`, `INBOX_FOLDER_ID`, and `TZ`.
4. Store secrets with `npx wrangler secret put` (`TELEGRAM_BOT_TOKEN`, `WEBHOOK_SECRET_TOKEN`, `WEBHOOK_PATH`, `EXPECTED_WEBHOOK_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`).
5. Deploy with `npx wrangler deploy` and register your Telegram webhook. Set `VOICE_ENABLED = "true"` only after verifying text delivery.

Return to the [AIWA README](../../README.md).
