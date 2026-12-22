# AIWA Module: Multi-Host Sync Recipes & Software Factory (`aiwa-build`)

This module packages two practical layers that sit cleanly on top of AIWA Core:

1. **[Multi-Host Sync Recipes](sync-recipes.md):** Ready-to-use configurations for syncing your workspace documents across desktop and mobile via **Google Drive for desktop**, **Syncthing**, **iCloud Drive**, or **Obsidian + Working Copy (iOS)** while keeping Git checkouts isolated outside synced folders.
2. **Portable Software Factory Skill ([`skills/aiwa-build/SKILL.md`](skills/aiwa-build/SKILL.md)):** An Agent Skills (`SKILL.md`) entry point that turns a raw project idea into a disciplined branch → PR → test → independent critic → preview-before-production delivery loop, backed by a lightweight [Project Constitution template](skills/aiwa-build/constitution.template.md).

## Prerequisites

- Python 3.9+ (for `aiworkspace.py skills-bundle` and `skills-verify`).
- Optional sync client of your choice (Google Drive for desktop, Syncthing, iCloud Drive, or Obsidian + Working Copy).

## Security boundaries

- Keep Git checkouts outside synced document folders to avoid index corruption and accidental conflict copies.
- Never place tokens, `.env` files, or private keys inside synced folders or portable skill bundles.

## Packaging the `aiwa-build` skill with AIWA Core

Verify, bundle, and install the skill into any local assistant skills folder using AIWA Core's checksum-verified pipeline:

```bash
python3 aiworkspace.py skills-bundle \
  --skill-dir modules/sync-and-factory/skills/aiwa-build \
  --output /tmp/aiwa-build-bundle \
  --revision v1.0.0 \
  --json

python3 aiworkspace.py skills-verify --bundle /tmp/aiwa-build-bundle --json
```

## Upgrade & clean removal

- **Upgrade:** `git pull` inside your `aiw` clone and re-run `skills-bundle` / `skills-verify` to refresh any installed copy of `aiwa-build`.
- **Remove:** Delete the installed `aiwa-build` folder from your assistant's skills directory; AIWA Core (`aiwa check`, `aiwa doctor`, `aiwa start`, `aiwa close`) continues working untouched.

Return to the [AIWA README](../../README.md).
