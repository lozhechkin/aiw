# Phone-friendly project status cards and read-only index

AIWA can render a compact, mobile-readable status card for a single project (`status-card`) and a one-page read-only index for an explicitly chosen subset of projects (`status-index`).

## Single-project status card (`status-card`)

```bash
python3 aiworkspace.py status-card "$workspace" demo
python3 aiworkspace.py status-card "$workspace" demo --json
```

Design guarantees:
- **Selected project only:** renders only the named project (or active/sole project), without leaking data from unrelated projects.
- **Shareable links only:** extracts HTTP/HTTPS links from `10 Projects/<slug>/PROJECT.md` (plus the linked repository URL) and excludes machine-local filesystem paths (such as `$HOME`, Drive mount paths, or local Git checkout paths) from both Markdown and JSON outputs.
- **Explicit missing dates:** if `HANDOFF.md` has no valid `YYYY-MM-DD` date, the card explicitly reports `missing (no ISO date recorded)` instead of fabricating today's date.
- **Deterministic output:** identical project files always produce byte-for-byte identical output.

## Multi-project read-only index (`status-index`)

```bash
python3 aiworkspace.py status-index "$workspace" \
  --project alpha \
  --project beta \
  --observed-at 2026-12-09 \
  --stale-days 7
```

Staleness rule:
- The page displays **Observation date** (`--observed-at`, defaulting to today) separately from each project's **Last project update** (`HANDOFF.md` `- Date:`).
- **`missing`:** `HANDOFF.md` lacks a valid `YYYY-MM-DD` date or has no recorded verified result.
- **`stale`:** `(observedDate - lastProjectUpdate) > staleDays` (default `7` days).
- **`future-dated`:** `lastProjectUpdate > observedDate`.
- **`fresh`:** `0 <= (observedDate - lastProjectUpdate) <= staleDays` with a recorded verified result.

Card links default to relative `cards/<slug>.md` (or pass `--card-base-url https://...` without credentials). Only explicitly named `--project` slugs appear in the index.
