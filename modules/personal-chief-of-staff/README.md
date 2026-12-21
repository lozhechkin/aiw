# AIWA Module: Personal AI Chief of Staff

Zero-dependency Python 3.9+ stdlib personal productivity assistant combining **Personal GTD** (over standard AIWA `TASKS.md`), **Commitments Radar**, and **Pre-Meeting 1-Pagers** — with **draft-first external communications** and a **100% offline synthetic demo** (no mail or calendar OAuth required to try).

## Core Safety & Privacy Invariants

- **Draft-first by design:** Every reply or follow-up skeleton carries `draft_only: true` and `auto_send: false`. This module never sends emails or messages automatically.
- **Pluggable JSON adapters:** Mail/chat messages (`messages.example.json`) and calendar events (`calendar.example.json`) enter through clean, vendor-agnostic JSON files — bring your own export script for Gmail, Fastmail, IMAP, Apple Calendar, or Outlook.
- **Fail-closed wiki privacy:** Meeting briefs read only `public` and `personal` Markdown notes; `confidential`, `secret`, and unknown tiers are skipped automatically.
- **Hardened local storage:** Local GTD SQLite WAL database enforces `0600` permissions and rejects symlinks (`O_NOFOLLOW`).

## 30-Second Offline Demo

```bash
python3 modules/personal-chief-of-staff/chief_of_staff.py demo
python3 modules/personal-chief-of-staff/chief_of_staff.py demo --format json
```

## Real Local Workflow

```bash
# 1. Sync tasks from your AIWA workspace (`10 Projects/*/TASKS.md`) into local 0600 GTD DB
python3 modules/personal-chief-of-staff/chief_of_staff.py gtd-sync \
  --workspace ~/AIWorkspace \
  --db ~/.local/share/aiwa/gtd.db

# 2. Generate a 1-screen morning brief joining GTD, normalized messages & calendar JSON
python3 modules/personal-chief-of-staff/chief_of_staff.py morning-brief \
  --db ~/.local/share/aiwa/gtd.db \
  --workspace ~/AIWorkspace \
  --messages ~/.local/share/aiwa/messages.json \
  --calendar ~/.local/share/aiwa/calendar.json \
  --wiki-dir ~/aiwa-wiki \
  --format markdown
```

## Upgrade & Clean Removal

- **Upgrade:** `git pull` inside your `aiw` clone.
- **Remove:** Delete `~/.local/share/aiwa/gtd.db` if unused; AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) and your `TASKS.md` files remain completely untouched.

Return to the [AIWA README](../../README.md).
