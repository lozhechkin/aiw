# End-to-end onboarding from a blank computer profile (DEV-18)

This single path takes a new user from a clean computer profile to a verified workspace, a linked Git checkout, a saved handoff, a safe repeat setup, and a reopened project result in a second process. It reuses the existing bootstrap (`README.md`), diagnostics (`doctor`, `discover-drive`), checkout tracking (`checkout-path`), assistant/inbox rules (`docs/ASSISTANTS.md`), and real-account checks (`docs/EXTERNAL-ACCEPTANCE.md`).

## Sign-in and trust boundaries

Each boundary below requires an explicit human action on a real machine; local temporary-directory rehearsals simulate only the local filesystem and Git steps:

1. **Google Drive for desktop (or another local sync folder) sign-in:** Sign in to Google Drive for desktop (or configure Syncthing, Dropbox, OneDrive, or iCloud Drive; see [multi-host sync discovery](MULTI-HOST-SYNC.md)) and select a synced parent folder. Do **not** clone Git repositories inside that folder.
2. **Git / GitHub authentication:** Authenticate `git` (credential helper or `gh auth login && gh auth setup-git`) with an account permitted to access the target repository.
3. **Optional Google Docs OAuth:** Only needed if using `docs-read` / `docs-append`; requires a short-lived user OAuth token kept outside the workspace (`docs/INTEGRATIONS.md`).
4. **Optional project inbox setup:** Configure read-only WP58 handoff settings only when two clients coordinate via GitHub PRs (`docs/ASSISTANTS.md`).
5. **Second client or device sign-in:** Continuing in another chat, browser, or mobile app requires signing in on that client and granting scoped access to the synced workspace folder (`docs/EXTERNAL-ACCEPTANCE.md`).

## Copyable onboarding commands (local temp-profile rehearsal)

Replace the temporary directories and synthetic Git transport override with your real synced Drive parent folder and real GitHub repository URL during live acceptance:

```bash
tmp_profile="$(mktemp -d)"
trap 'rm -rf "$tmp_profile"' EXIT

# Isolate user profile state on a blank configuration
export HOME="$tmp_profile/home"
export XDG_CONFIG_HOME="$tmp_profile/xdg"
export AIWORKSPACE_STATE_HOME="$tmp_profile/state"
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$AIWORKSPACE_STATE_HOME" \
  "$tmp_profile/drive-parent" "$tmp_profile/projects"

# Synthetic remote repository (replace with your real GitHub repository URL in live use)
remote_repo="$tmp_profile/remote-pilot"
git init --quiet "$remote_repo"
printf '# Pilot\n' > "$remote_repo/README.md"
git -C "$remote_repo" add README.md
git -C "$remote_repo" -c user.name="Onboarding" -c user.email="onboarding@example.invalid" \
  commit --quiet -m "Initial commit"
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="url.file://$remote_repo.insteadOf"
export GIT_CONFIG_VALUE_0="https://github.com/example/pilot"

workspace="$tmp_profile/drive-parent/AIWorkspace"
checkout="$tmp_profile/projects/demo"
repo_url="https://github.com/example/pilot"

# 1. Pre-flight diagnostics (read-only)
python3 aiworkspace.py doctor --workspace-parent "$tmp_profile/drive-parent" --require-git --discover-drive --drive-search-root "$tmp_profile/drive-parent"

# 2. Initialize workspace, create project, link GitHub repo, and clone outside Drive
python3 aiworkspace.py setup "$workspace" demo --github "$repo_url" --checkout "$checkout"
python3 aiworkspace.py check "$workspace"
python3 aiworkspace.py checkout-path "$workspace" demo

# 3. Record a verified handoff in process 1
python3 aiworkspace.py handoff "$workspace" demo \
  --result "Blank-profile onboarding marker ONBOARD-20261209-OK verified." \
  --evidence "doctor, setup, check, and checkout-path passed" \
  --next-action "Reopen this handoff in a fresh process after rerunning setup." \
  --date 2026-12-09

# 4. Repeat setup (must preserve handoff and reuse checkout)
python3 aiworkspace.py setup "$workspace" demo --github "$repo_url" --checkout "$checkout"

# 5. Reopen the saved project result in a fresh second process
python3 aiworkspace.py start "$workspace" demo --json
```

## Simulated vs. real account/device evidence

| Step | Verified in local blank-profile test (`tests/test_rehearsals_batch2.py`) | Requires live owner acceptance (`docs/EXTERNAL-ACCEPTANCE.md`) |
| --- | --- | --- |
| Blank `HOME` / `XDG_CONFIG_HOME` / `AIWORKSPACE_STATE_HOME` bootstrap | **Verified** | Real OS user profile on target workstation |
| `doctor` + `setup` + repeat `setup` preservation + `checkout-path` | **Verified** | Real Google Drive for desktop mount & cloud sync |
| Save `HANDOFF.md` and reopen via `start --json` in fresh subprocess | **Verified** | Real second model/client or second signed-in device |
| Git clone via synthetic `insteadOf` remote | **Simulated** | Real GitHub credentials, `doctor --github --check-remote`, live PR |
| Optional inbox / native Docs OAuth | **Not exercised live** | Real `gh auth status` / Docs OAuth token |
