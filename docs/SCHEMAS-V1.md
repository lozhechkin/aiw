# Public v1 data formats and migration coverage

The [public roadmap](ROADMAP.md) targets stable v1 formats for project configuration, deployment evidence and the skills bundle manifest in release 1.0. This reference describes those formats and the migration coverage currently tested. The checkout registry and installer state below describe the local implementation. Release acceptance also requires the external checks in the roadmap.

## 1. Project configuration (`10 Projects/<slug>/project.json`)

- `schemaVersion`: `1` (`PROJECT_SCHEMA_VERSION`)
- `slug`: matches the enclosing project directory name
- `repository`: `null` or HTTPS GitHub URL (`https://github.com/<owner>/<repo>`) matching `REPOSITORY` when both exist
- `inbox` *(optional)*: per-project WP58 routing used by lookup and receipt commands (`repository`, `sender`, `receiver`, `receiverLogin`, `baseBranch`). Posting a receipt requires separate authorization.

## 2. Machine-local checkout registry (`checkouts.json`)

- Stored at `$AIWORKSPACE_STATE_HOME/checkouts.json` when `AIWORKSPACE_STATE_HOME` is set, or `<user-config-dir>/aiwa/checkouts.json` otherwise (`$XDG_CONFIG_HOME/aiwa/checkouts.json`, `~/.config/aiwa/checkouts.json`, or `%APPDATA%\aiwa\checkouts.json`; configure this directory outside the workspace root):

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
- Local installer state (`.aiwa-skills-state.json`):
  - `schemaVersion`: `1` (`STATE_SCHEMA_VERSION`)
  - Records `revision`, `bundleDigest`, and `installedFiles` (`"<rel-path>" -> "<sha256>"`) so upgrades update clean managed files while preserving locally modified or pre-existing unmanaged files.

## 5. Source-Schema Migration Coverage and Packaging Checks

| Source layout / state | Tested migration path | Verified preservation and validation |
| --- | --- | --- |
| **`0.1` / `0.2` workspace** (no `project.json`; local-only or `REPOSITORY`-linked projects) | `upgrade` (with `--dry-run` preview) and `setup` rerun | Backfills `project.json` v1 (`repository: null` or matching `REPOSITORY`), preserves `PROJECT.md`, `TASKS.md`, `HANDOFF.md`, `REPOSITORY`, `00 Inbox/*`, and `90 Archive/*` byte-for-byte, and passes `check` |
| **`0.4` workspace** (`project.json` v1 without `inbox`, `99 System/ACTIVE_PROJECT`, `checkouts.json` v1, `90 Archive/<slug>/HANDOFF-*.md`) | `upgrade --claude-md --update-agents` and `inbox-config` | Preserves `ACTIVE_PROJECT`, `checkouts.json`, archived handoffs, and user project files byte-for-byte; adds `inbox` routing without altering `slug` or `repository`; rejects unsupported `schemaVersion` in `checkouts.json` |
| **`0.5+` workspace** (`DEPLOY.json` v1 `preview` and `production` stages, voice-handoff task rows, custom CRLF/LF files, and `0.7` archived `90 Archive/<slug>/project-*` snapshots) | `upgrade --claude-md --update-agents` | Backs up prior `AGENTS.md` under `90 Archive/` before updating, preserves `DEPLOY.json`, archived project snapshots, and all user project/inbox/archive files byte-for-byte, and passes `check` |
| **`0.6+` skills install target** (`.aiwa-skills-state.json` v1) | `skills-install` and `skills-verify` across bundle revisions | Updates clean managed skill files atomically, preserves user-modified managed files byte-for-byte (`reason: "user-modified"`), updates `.aiwa-skills-state.json`, audits clean/modified/missing/unmanaged drift via `skills-verify --installed`, and rejects unsupported `schemaVersion` or duplicate JSON keys |

- Packaging checks in `tests/test_v1_schemas_and_packaging.py` always copy the declared Python modules and templates into a temporary installation layout and run the CLI outside the source tree. When `setuptools` wheel building (`bdist_wheel`) is available in the Python environment, an additional offline check builds a `.whl` archive in a temporary copy, verifies `RECORD` SHA-256 digests and `entry_points.txt`, extracts the wheel outside the source tree, and runs `aiworkspace:main` (otherwise skipping that optional check cleanly). For detached OpenSSH release signing and offline archive verification (`release-manifest` and `release-verify`), see [RELEASE-DISTRIBUTION.md](RELEASE-DISTRIBUTION.md). Installing via `pip` in a live environment remains a separate check.
