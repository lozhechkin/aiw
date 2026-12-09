# Portable skills bundle, local installer, and Markdown mirror (DEV-15..DEV-17)

AIWA provides a deterministic, checksum-verified format for distributing `SKILL.md` directories and their auxiliary resources across assistants without requiring a cloud provider.

## 1. Build a portable bundle (`skills-bundle`, DEV-15)

```bash
python3 aiworkspace.py skills-bundle \
  --skill-dir /path/to/skills/demo-skill \
  --output /path/to/out/skills-bundle \
  --revision "$(git rev-parse HEAD)" \
  --json
```

Guarantees:
- Each `--skill-dir` must be a real directory containing a regular `SKILL.md`; symlinks, VCS folders (`.git`), `.env*`, and key files (`*.pem`, `*.key`) are rejected.
- `manifest.json` maps every included file to its relative POSIX path, byte count, and SHA-256, plus an overall `bundleDigest`.
- Two builds from the same inputs and `--revision` produce identical `bundleDigest` values.

## 2. Install or update locally with change preview (`skills-install`, DEV-16)

```bash
# Preview changes without writing
python3 aiworkspace.py skills-install /path/to/out/skills-bundle /path/to/local-skills --dry-run --json

# Apply install or update
python3 aiworkspace.py skills-install /path/to/out/skills-bundle /path/to/local-skills --json
```

Guarantees:
- **Checksum verification first:** every file in the bundle and the overall `bundleDigest` are verified before touching the target directory; any mismatch aborts with zero changes.
- **Idempotent repeats:** repeating an install writes nothing (`updated: false`, `writtenFiles: []`).
- **User-edit preservation:** installed hashes are tracked in `.aiwa-skills-state.json`. If a user modifies an installed file locally, subsequent updates preserve that file untouched and report it under `preserved`.

## 3. Generate a single-file Markdown mirror (`skills-mirror`, DEV-17)

```bash
python3 aiworkspace.py skills-mirror /path/to/out/skills-bundle --output /path/to/mirror/SKILLS-MIRROR.md
```

The mirror verifies bundle checksums first, lists the exact `revision`, `bundleDigest`, and every skill and resource SHA-256, and renders every UTF-8 file inside safely escaped code fences so document-reading assistants can retrieve and verify any phrase offline. Same inputs always produce byte-for-byte identical output. No live Drive upload is performed by this command.
