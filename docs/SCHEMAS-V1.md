# Public v1 data formats and migration coverage

The [public roadmap](ROADMAP.md) targets stable v1 formats for project configuration, deployment evidence and the skills bundle manifest in release 1.0. This reference describes those formats and the migration coverage currently tested. The checkout registry and installer state below describe the local implementation. Release acceptance also requires the external checks in the roadmap.

## 1. Project configuration (`10 Projects/<slug>/project.json`)

- `schemaVersion`: `1` (`PROJECT_SCHEMA_VERSION`)
- `slug`: matches the enclosing project directory name
- `repository`: `null` or HTTPS GitHub URL (`https://github.com/<owner>/<repo>`) matching `REPOSITORY` when both exist
- `inbox` *(optional)*: per-project WP58 routing used by lookup and receipt commands (`repository`, `sender`, `receiver`, `receiverLogin`, `baseBranch`). Posting a receipt requires separate authorization.

## 2. Machine-local checkout registry (`checkouts.json`)

Stored outside the synced workspace (under `AIWORKSPACE_STATE_HOME` or platform user config directory; configure this directory outside the workspace root):

- `schemaVersion`: `1` (`CHECKOUTS_SCHEMA_VERSION`)
- `checkouts`: sorted map `"<resolved-workspace-root>::<slug>" -> "<resolved-local-checkout-path>"`

## 3. Static-site deployment evidence (`10 Projects/<slug>/DEPLOY.json`)

See [STATIC-DEPLOY.md](STATIC-DEPLOY.md).

- `schemaVersion`: `1` (`DEPLOY_SCHEMA_VERSION`)
- `slug` matches the project directory. Each of `preview` and `production` can be null. A recorded stage has `verified: true`, `date`, `buildDigest`, `fileCount`, `totalBytes`, and boolean `localVerified` and `urlVerified`. At least one must be true, with a corresponding `targetDir` or `url`. An optional `commitSha` identifies a source revision. A production stage cites its verified `previewDigest`.
- When handoff recovery is pending, `pendingHandoff` is an object with `stage` (`preview` or `production`) and `previousHandoffDigest`. Normal completed writes omit it.

## 4. Portable skills bundle and install state (`manifest.json` and install state)

See [SKILLS-BUNDLE.md](SKILLS-BUNDLE.md).

- Bundle `manifest.json`:
  - `schemaVersion`: `1` (`BUNDLE_SCHEMA_VERSION`)
  - `bundleDigest`: SHA-256 over file paths in sorted order and each file’s byte count and SHA-256
  - `revision` identifies the source revision. `skills` lists each skill’s `name`, `entry` and file paths.
  - `files` maps relative paths to records with `sha256` and `bytes`.
- Local installer state:
  - `schemaVersion`: `1` (`STATE_SCHEMA_VERSION`)
  - Tracks managed file digests so upgrades update clean managed files while preserving locally modified user files.

## 5. `0.5+` Workspace Upgrade and Byte-Preservation Guarantees

- Running `aiwa upgrade <root>` (or `upgrade --claude-md --update-agents`) preserves all user project files (`PROJECT.md`, `TASKS.md`, `HANDOFF.md`, `00 Inbox/*`, `90 Archive/*`) byte-for-byte, including original CRLF/LF line endings.
- Updating `AGENTS.md` always backs up the prior file under `90 Archive/` before writing the new template.
- The packaging rehearsal copies the declared Python modules and templates into a temporary installation layout and runs the CLI outside the source tree. Building and installing a distribution wheel is a separate check.
