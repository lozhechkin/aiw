# AIWA Module: Multi-Host Sync Recipes & Software Factory (`aiwa-build`)

This module packages two practical layers that sit cleanly on top of AIWA Core:

1. **[Multi-Host Sync Recipes](sync-recipes.md):** Ready-to-use configurations for syncing your workspace documents across desktop and mobile via **Google Drive for desktop**, **Syncthing**, **iCloud Drive**, or **Obsidian + Working Copy (iOS)** while keeping Git checkouts isolated outside synced folders.
2. **Portable Software Factory Skill ([`skills/aiwa-build/SKILL.md`](skills/aiwa-build/SKILL.md)):** An Agent Skills (`SKILL.md`) entry point that turns a raw project idea into a disciplined branch → PR → test → independent critic → preview-before-production delivery loop, backed by a lightweight [Project Constitution template](skills/aiwa-build/constitution.template.md).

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

Return to the [AIWA README](../../README.md).
