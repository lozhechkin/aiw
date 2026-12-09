# Frozen v1 Schemas and Migration Guarantees

This document freezes the **v1** JSON schemas used by `aiworkspace.py` (`aiwa`) and defines backward-compatibility guarantees when upgrading workspaces created with `0.5+`.

Breaking changes (removing or renaming required keys, or changing the meaning of an existing value) require incrementing `schemaVersion` and providing an explicit migration path. Additive optional fields are allowed within `schemaVersion: 1`. Readers strictly reject unknown or unsupported `schemaVersion` values rather than silently corrupting state.

## 1. Project configuration (`10 Projects/<slug>/project.json`)

- `schemaVersion`: `1` (`PROJECT_SCHEMA_VERSION`)
- `repository`: `null` or HTTPS GitHub URL (`https://github.com/<owner>/<repo>`) matching `REPOSITORY` when both exist
- `inbox` *(optional)*: per-project WP58 read-only inbox settings (`repository`, `sender`, `receiver`, `receiverLogin`, `baseBranch`)

## 2. Machine-local checkout registry (`checkouts.json`)

Stored outside the synced workspace (under `AIWORKSPACE_STATE_HOME` or platform user config directory; never inside the workspace root):

- `schemaVersion`: `1` (`CHECKOUTS_SCHEMA_VERSION`)
- `checkouts`: sorted map `"<resolved-workspace-root>::<slug>" -> "<resolved-local-checkout-path>"`

## 3. Static-site deployment evidence (`10 Projects/<slug>/DEPLOY.json`)

See [STATIC-DEPLOY.md](STATIC-DEPLOY.md).

- `schemaVersion`: `1` (`DEPLOY_SCHEMA_VERSION`)
- `preview` / `production`: verified build stage records (`buildDigest`, `fileCount`, `totalBytes`, `verifiedAt`, optional `targetDir`, `url`, `urlVerified`, `commitSha`)
- `pendingHandoff`: `null` or stage name awaiting handoff recovery

## 4. Portable skills bundle and install state (`manifest.json` and install state)

See [SKILLS-BUNDLE.md](SKILLS-BUNDLE.md).

- Bundle `manifest.json`:
  - `schemaVersion`: `1` (`BUNDLE_SCHEMA_VERSION`)
  - `bundleDigest`: deterministic SHA-256 of bundle identity and per-file digests
  - `files`: sorted list of packaged file records (`path`, `sha256`, `size`)
- Local installer state:
  - `schemaVersion`: `1` (`STATE_SCHEMA_VERSION`)
  - Tracks managed file digests so upgrades update clean managed files while preserving locally modified user files.

## 5. `0.5+` Workspace Upgrade and Byte-Preservation Guarantees

- Running `aiwa upgrade <root>` (or `upgrade --claude-md --update-agents`) preserves all user project files (`PROJECT.md`, `TASKS.md`, `HANDOFF.md`, `00 Inbox/*`, `90 Archive/*`) byte-for-byte, including original CRLF/LF line endings.
- Updating `AGENTS.md` always backs up the prior file under `90 Archive/` before writing the new template.
- Every `pyproject.toml` wheel module and `aiwa_templates` file is validated by `tests/test_v1_schemas_and_packaging.py` in an isolated package staging layout outside the source tree.
