# Clean-install rehearsal and `v0.2.0` vs `main` command comparison

This document compares the latest tagged release (`v0.2.0`) against the current public `main` branch so a new user can tell which CLI commands and flags exist in each revision, and records a reproducible clean-directory `setup` + rerun + project-reopen rehearsal.

## 1. Compared revisions

| Reference | Commit SHA | `--version` output | Subcommands available |
| --- | --- | --- | --- |
| Release tag `v0.2.0` (tag object `491160bd532d41ad36a1395ac1871c9f2296837d`) | `99561a66a7221980fbc6d2384dfa26516e96c3df` | `0.2.0` | **9** (`init`, `new`, `check`, `clone`, `doctor`, `setup`, `docs-read`, `docs-append`, `pr-status`) |
| Public `main` branch (post-PR #12) | `5d3fbe5ddcd52f1f847482651ec5f5824188e150` | `0.2.0` | **17** (the 9 above plus `select`, `checkout-path`, `archive-handoff`, `discover-drive`, `pr-queue`, `summary`, `review-handoff`, `report`) |

> **Note on `--version`:** At the baseline recorded above (`5d3fbe5d...`), both `v0.2.0` and `main` printed `0.2.0`; subsequent release preparations updated `--version` to `0.4.0` and `0.5.0` (26 subcommands on `main`) prior to tagging. Use `git rev-parse HEAD` and `python3 aiworkspace.py --help` to confirm which command set your checkout provides.

## 2. Command and flag availability (`v0.2.0` vs `main`)

| Command | `v0.2.0` (`99561a66...`) | `main` (`5d3fbe5d...`) | Key differences on `main` |
| --- | --- | --- | --- |
| `init <root>` | Yes | Yes | Adds `--claude-md` (`CLAUDE.md` delegating to `AGENTS.md`) and readback verification |
| `new <root> <slug>` | Yes (`--github`) | Yes (`--github`) | Also writes versioned `10 Projects/<slug>/project.json` |
| `check <root>` | Yes | Yes | Also validates `CLAUDE.md`, `project.json` vs `REPOSITORY`, and `99 System/ACTIVE_PROJECT` |
| `clone <root> <slug> <dest>` | Yes | Yes | Also records machine-local checkout in `~/.config/aiwa/checkouts.json` (`$AIWORKSPACE_STATE_HOME`) |
| `doctor` | Yes (`--root`, `--workspace-parent`, `--require-git`) | Yes | Adds `--discover-drive`, `--drive-search-root`, `--github`, `--check-remote`, plus active-project, handoff, and checkout-registry checks |
| `setup <root> <slug>` | Yes (`--github`, `--checkout`) | Yes (`--github`, `--checkout`, `--claude-md`) | Writes/upgrades `project.json` and registers machine-local checkout path outside synced folders |
| `docs-read <doc_id>` | Yes (single text-only tab) | Yes (`--tab`, `--all-tabs`) | Extracts tables, TOC, inline elements, and multi-tab / nested child-tab documents |
| `docs-append <doc_id>` | Yes (`--revision`) | Yes (`--revision`, `--tab`) | Verifies rich-content structure is preserved on readback |
| `pr-status <owner/repo> <n>` | Yes | Yes | Classifies `gh` permission/not-found errors explicitly |
| `select <root> <slug>` | No | **Yes** | Sets default active project in `99 System/ACTIVE_PROJECT` |
| `checkout-path <root> <slug>` | No | **Yes** | Prints and Git-verifies the machine-local checkout path for `<slug>` |
| `archive-handoff <root> <slug>` | No | **Yes** | Copies verified `HANDOFF.md` into `90 Archive/<slug>/` (`--date`), skipping duplicates |
| `discover-drive` | No | **Yes** | Lists local Google Drive for desktop roots without writing (`--search-root`, `--json`) |
| `pr-queue [root]` | No | **Yes** | Read-only open PR and CI head queue across linked or `--repo` repositories |
| `summary <root>` | No | **Yes** | Cross-project task, handoff, and checkout summary (`--json`) |
| `review-handoff <root> <slug> <n>` | No | **Yes** | Archives prior meaningful `HANDOFF.md` and records verified PR review handoff (`--repo`, `--question`) |
| `report <root>` | No | **Yes** | Generates idempotent dated status reports (`--include-github`, `--write-inbox`, `--output`, `--date`, `--json`) |

## 3. Reproducible clean-install and `setup` rerun rehearsal

The script below uses temporary clean directories (`mktemp -d`) and an isolated `AIWORKSPACE_STATE_HOME` so it leaves host configuration untouched. Replace the local seeded `remote-pilot` URL mapping with a real disposable GitHub repository when running network acceptance.

```bash
tmp_run="$(mktemp -d)"
trap 'rm -rf "$tmp_run"' EXIT

# Clone both revisions into separate clean directories and verify SHAs
git clone --quiet --branch v0.2.0 https://github.com/lozhechkin/aiw.git "$tmp_run/aiw-v0.2.0"
git clone --quiet --branch main https://github.com/lozhechkin/aiw.git "$tmp_run/aiw-main"
git -C "$tmp_run/aiw-v0.2.0" rev-parse HEAD
git -C "$tmp_run/aiw-main" rev-parse HEAD

# Seed a disposable Git repository and isolated state directory
mkdir -p "$tmp_run/remote-pilot" "$tmp_run/drive-parent" "$tmp_run/projects" "$tmp_run/state"
git init --quiet "$tmp_run/remote-pilot"
printf '%s\n' '# Pilot' > "$tmp_run/remote-pilot/README.md"
git -C "$tmp_run/remote-pilot" add README.md
git -C "$tmp_run/remote-pilot" -c user.name="Rehearsal" -c user.email="rehearsal@example.invalid" \
  commit --quiet -m "Initial commit"

export AIWORKSPACE_STATE_HOME="$tmp_run/state"
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="url.file://$tmp_run/remote-pilot.insteadOf"
export GIT_CONFIG_VALUE_0="https://github.com/example/pilot"

workspace="$tmp_run/drive-parent/AIWorkspace"
checkout="$tmp_run/projects/demo"
repository="https://github.com/example/pilot"

# 1. Clean install (setup run 1) on main
cd "$tmp_run/aiw-main"
python3 aiworkspace.py doctor --workspace-parent "$(dirname "$workspace")" --require-git
python3 aiworkspace.py setup "$workspace" demo --github "$repository" --checkout "$checkout"
python3 aiworkspace.py check "$workspace"

# 2. Save a verified project result in HANDOFF.md
cat <<'EOF' > "$workspace/10 Projects/demo/HANDOFF.md"
# Latest handoff

- Date: 2026-12-09
- Last verified result: Clean-install rehearsal marker `CI-REHEARSAL-20261209-4A9E` saved before setup rerun.
- Evidence: Verified `project.json`, `REPOSITORY`, and local checkout via `checkout-path`.
- Decisions: Keep Git checkouts and local checkout registry outside synced folders.
- Open questions or blockers: Real Google Drive sync, OAuth, and second-device checks remain manual acceptance steps.
- Next action: Reopen `HANDOFF.md` after rerunning `setup` to confirm preservation.

Keep earlier handoffs as dated files when they are needed for history.
EOF

# 3. Rerun the exact same setup command (setup run 2)
python3 aiworkspace.py setup "$workspace" demo --github "$repository" --checkout "$checkout"
python3 aiworkspace.py checkout-path "$workspace" demo

# 4. Reopen the saved project result in a fresh reader process
python3 aiworkspace.py summary "$workspace" --json
```

### Observed outcomes (recorded local run)

- **Environment:** macOS, `Python 3.15.2`, `git version 2.52.0`, clean `mktemp -d` root and isolated `AIWORKSPACE_STATE_HOME`.
- **Recorded SHAs:**
  - `v0.2.0`: `99561a66a7221980fbc6d2384dfa26516e96c3df` (9 subcommands verified via `--help`).
  - `main`: `5d3fbe5ddcd52f1f847482651ec5f5824188e150` (17 subcommands verified via `--help`).
- **Clean install (`setup` run 1 on `main`):**
  - `doctor --workspace-parent ... --require-git` exited `0` (`Workspace parent available: .../drive-parent`, `Git available.`).
  - `setup` created `AIWorkspace`, created `10 Projects/demo` (`PROJECT.md`, `TASKS.md`, `HANDOFF.md`, `REPOSITORY`, `project.json`), cloned `https://github.com/example/pilot` into `.../projects/demo` outside the workspace, recorded `checkouts.json`, and printed `Workspace layout is valid (1 project(s)).`.
- **Rerun (`setup` run 2 on `main` after saving `CI-REHEARSAL-20261209-4A9E`):**
  - Exited `0`, printed `Existing checkout verified: .../projects/demo` and `Workspace layout is valid (1 project(s)).`, and `checkout-path` + `doctor --root` both verified the registered checkout.
- **Reopened project result (`summary --json` in a fresh process):**
  - Returned exact `Last verified result`: ``Clean-install rehearsal marker `CI-REHEARSAL-20261209-4A9E` saved before setup rerun.`` and exact `Next action`: ``Reopen `HANDOFF.md` after rerunning `setup` to confirm preservation.`` — confirming `setup` rerun preserved user edits.
- **`v0.2.0` (`99561a66a7221980fbc6d2384dfa26516e96c3df`) parity check:**
  - Ran `doctor`, `setup` (run 1), appended `Marker: V020-PRESERVED` to `10 Projects/demo/HANDOFF.md`, reran `setup` (run 2 -> `Existing checkout verified`), and reopened `HANDOFF.md` confirming `Marker: V020-PRESERVED` remained intact.

## 4. Checks that still require real Drive, account, or device acceptance

A local temporary-directory rehearsal proves CLI bootstrap, `setup` idempotency, checkout validation, and local file reopening, **not** cloud sync or external credentials. Follow [docs/EXTERNAL-ACCEPTANCE.md](EXTERNAL-ACCEPTANCE.md) on real accounts and hardware for:

| Area | Unverified in local temp-dir rehearsal | Real acceptance check required |
| --- | --- | --- |
| **Google Drive for desktop mount & sync** | Simulated with a plain temporary parent directory (`$tmp_run/drive-parent`) | Sign in to Google Drive for desktop, create the workspace under a real synced folder, and confirm `PROJECT.md` and `HANDOFF.md` propagate to Drive web or a second synced client (including offline-pinning behavior on streamed mounts) |
| **GitHub account & remote auth** | Simulated with local Git `url.<file>.insteadOf` rewrite | Authenticate `git` and `gh` against a real disposable GitHub repository, verify `doctor --github ... --check-remote`, push a branch, open a PR, and verify `pr-status` / `pr-queue` |
| **Google Docs OAuth (optional)** | Not exercised during clean bootstrap | Obtain a short-lived user OAuth token with `https://www.googleapis.com/auth/documents` on a disposable Google Doc and run `docs-read` + `docs-append` |
| **Second account / client / device continuation** | Reopened locally in a fresh subprocess on the same machine | Open a fresh chat on a second assistant client, account, or mobile/desktop device from the synced Drive files alone and confirm it reports the saved marker, SHA, and next action without chat history |
