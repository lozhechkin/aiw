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
- **Atomic writes and rollback:** updates lock the target directory, verify source file digests before replacing each managed file atomically, and restore prior file bytes if any step fails before `.aiwa-skills-state.json` is committed.

## 3. Verify bundles and audit installed drift (`skills-verify`)

```bash
# Verify a portable skills bundle offline (with optional --revision / --digest pins)
python3 aiworkspace.py skills-verify --bundle /path/to/out/skills-bundle --json

# Audit a local installation for modified, missing, or unmanaged files
python3 aiworkspace.py skills-verify --installed /path/to/local-skills --json

# Cross-check a local installation against a bundle while permitting intentional local edits
python3 aiworkspace.py skills-verify \
  --installed /path/to/local-skills \
  --bundle /path/to/out/skills-bundle \
  --allow-modified \
  --json
```

`skills-verify` is strictly read-only, omits machine-local directory paths from its JSON output, rejects symlinks, duplicate JSON keys, case-colliding relative paths, and unlisted entries, and exits `1` whenever any integrity mismatch or unapproved drift is found.

## 4. Generate a single-file Markdown mirror (`skills-mirror`, DEV-17)

```bash
python3 aiworkspace.py skills-mirror /path/to/out/skills-bundle --output /path/to/mirror/SKILLS-MIRROR.md
```

The mirror verifies bundle checksums first, lists the exact `revision`, `bundleDigest`, and every skill and resource SHA-256, and renders every UTF-8 file inside safely escaped code fences so document-reading assistants can retrieve and verify any phrase offline. Same inputs always produce byte-for-byte identical output. No live Drive upload is performed by this command.

## 5. Update a versioned multi-document mirror offline (`skills_mirror.py`)

When a reader follows a stable index document backed by immutable content-addressed parts (`part-<sha256>`), `skills_mirror.py` updates and verifies the mirror using document revision guards (`required_revision`) without overwriting concurrent index edits or leaving partial versions visible:

```bash
# Publish or update a verified bundle into an offline document fixture
python3 skills_mirror.py publish /path/to/out/skills-bundle /path/to/mirror-fixture --json

# Independently read and verify the active complete version from the index
python3 skills_mirror.py read /path/to/mirror-fixture --json

# Inspect stored document revisions and cumulative adapter write counts
python3 skills_mirror.py status /path/to/mirror-fixture --json
```

See [the reproducible synthetic mirror update and recovery exercise](SKILLS-MIRROR-UPDATE-EVIDENCE.md) for full commands, write-count proofs, interruption/conflict recovery checks, and how the offline document adapter differs from live Google Drive or Google Docs deployment.
