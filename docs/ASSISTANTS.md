# Assistants and connector capabilities

AIWA keeps project state in plain files so different clients can share the same workspace without a custom backend. Choose the connection pattern that matches what your assistant can read and write.

| Client capability | How to connect the workspace | Write and verification path |
| --- | --- | --- |
| Workspace-aware local agent (Codex, Antigravity with an open workspace) | Open `/path/to/synced-drive/AIWorkspace` as the active workspace so `AGENTS.md` loads automatically | Reads and updates `10 Projects/<slug>/*.md` directly and reads each updated file back |
| Local agent without an active workspace folder | Give the full path `/path/to/synced-drive/AIWorkspace` and project slug in your prompt, and approve folder access if prompted | Reads `AGENTS.md` from that path and updates project files directly once folder access is granted |
| `CLAUDE.md`-based coding agent (Claude Code) | Pass `--claude-md` to `init` or `setup` so `CLAUDE.md` delegates to `AGENTS.md` | Uses local file tools under the same workspace rules |
| Cloud Drive connector (read-only or read/write) | Authorize only the scoped workspace folder or project subfolder | If read-only, the assistant prepares updated text and names which file (`TASKS.md` or `HANDOFF.md`) the owner should save |
| Web or mobile chat with attachments only | Attach `AGENTS.md`, `PROJECT.md`, `TASKS.md`, and `HANDOFF.md` (plus an exported `git diff` if code review is needed) | Owner pastes or saves the prepared handoff back into Drive and confirms sync |
| Spoken or mobile voice session (`AIWA close` / «Айва, закрыть») | Name the project slug and a durable voice session ID; follow [voice-to-text handoff](VOICE-HANDOFF.md) | Run `voice-handoff` (and reopen later via `voice-lookup --id <id>`, or check for an existing matching ID before writing `TASKS.md` and `HANDOFF.md`, or prepare blocks for manual Drive save) |

## Multiple projects in one workspace

When `10 Projects` contains more than one project, either name the project slug in chat or set a workspace default:

```bash
python3 aiworkspace.py select "$workspace" demo
```

`select` writes the slug to `99 System/ACTIVE_PROJECT` and verifies it on readback. If no project is named and `99 System/ACTIVE_PROJECT` is absent, `AGENTS.md` instructs the assistant to list the available project slugs and ask before opening unrelated folders.

## Machine-local Git checkouts

`10 Projects/<slug>/REPOSITORY` (and `project.json`) stores the remote GitHub HTTPS URL so the workspace stays portable across computers. When you run `clone` or `setup --checkout`, AIWA also records the checkout path for this machine outside the synced folder (`~/.config/aiwa/checkouts.json` on POSIX, `%APPDATA%\aiwa\checkouts.json` on Windows, or `$AIWORKSPACE_STATE_HOME/checkouts.json`).

To look up and verify the local clone for a project on the current machine:

```bash
python3 aiworkspace.py checkout-path "$workspace" demo
```

## Session CLI helpers (`start`, `note`, `handoff`)

When an assistant or owner has shell access, the CLI provides deterministic, readback-verified counterparts to `aiwa-start`, `aiwa-note`, and `aiwa-handoff`:

```bash
# Read active (or sole) project brief, open tasks, and latest handoff without writing
python3 aiworkspace.py start "$workspace"

# Create a dated note in 00 Inbox without overwriting conflicting notes
python3 aiworkspace.py note "$workspace" meeting-notes --title "Design alignment" --body "Agreed on scope." --project demo

# Archive the prior meaningful HANDOFF.md and record a verified work handoff
python3 aiworkspace.py handoff "$workspace" demo \
  --result "Completed test coverage for session commands." \
  --evidence "python3 -m unittest discover -s tests" \
  --next-action "Open PR for coordinator review."
```

## Rotating handoffs

Before starting a new milestone, archive the current verified `HANDOFF.md` into `90 Archive/<slug>/`:

```bash
python3 aiworkspace.py archive-handoff "$workspace" demo
```

The command refuses to archive an empty template handoff, avoids duplicate copies when re-run on unchanged content, and reads the archived file back. Running `review-handoff` also preserves an existing meaningful `HANDOFF.md` in `90 Archive/<slug>/` before recording the pull request review handoff, skips creating an extra archive when the same review handoff is already current, and leaves the original `HANDOFF.md` intact if archiving fails.

To inspect or filter a project's current and rotated handoff history (including optional `--include-snapshots` across archived project snapshots and `--shareable` redaction of machine-local references) without modifying the workspace:

```bash
python3 aiworkspace.py handoff-log "$workspace" demo --limit 5
python3 aiworkspace.py handoff-log "$workspace" demo --since 2026-12-01 --blockers-only --shareable --json
```

## Archiving and restoring projects

When a project is complete or paused, archive its entire directory into `90 Archive/<slug>/project-YYYY-MM-DD` while keeping `check` green and preserving any machine-local Git checkout on disk:

```bash
python3 aiworkspace.py project-archive "$workspace" demo --dry-run
python3 aiworkspace.py project-archive "$workspace" demo
```

To inspect archived project snapshots or restore one back into `10 Projects/<slug>/` without overwriting active work (optionally re-selecting `ACTIVE_PROJECT` and re-registering its local Git checkout):

```bash
python3 aiworkspace.py project-restore "$workspace" demo --list
python3 aiworkspace.py project-restore "$workspace" demo --dry-run --select --checkout "$checkout"
python3 aiworkspace.py project-restore "$workspace" demo --select --checkout "$checkout"
```

## Pick up a handoff from another assistant

An owner can use a project's existing GitHub pull requests to pass work between clients. Record the approved repository and base branch, sender and receiver GitHub logins, receiver name, permitted operations and a link to this procedure in the selected project's PROJECT.md. Existing installations preserve local instructions. Once configured, the receiver checks at project start and between tasks.

1. **Send.** Prefix the PR title with `[handoff to RECEIVER] `. Record the receiver, requested outcome and acceptance check in the head commit message or a file in its tree. The title and PR body can be edited without changing the commit. Use them only for discovery and pointers. The PR URL and full head SHA identify this delivery. Use material suitable for the repository's visibility.
2. **Discover.** Read the configured repository's PRs, including merged and closed ones. Match the exact prefix, sender login, head and base repositories, base branch and receiver in the pinned request. Read the current head again before accepting. A request can only use the operations already approved for this project.
3. **Acknowledge.** Read all pages of comments on the same PR. Count only whole one-line receipts from the approved receiver login for that exact head. If a verified RESULT already exists, return it. Reuse an existing matching ACK. Otherwise post `WP58 ACK <full-head-sha>` and read it back. Use one designated receiver at a time. If an ACK already exists without a result, check the project handoff and any prior action before resuming. After an uncertain write, read back before retrying.
4. **Return a result.** Verify the result commit in the same repository as the handoff PR, then check for an existing matching RESULT. Reuse it if verified. Otherwise post and read back `WP58 RESULT <full-head-sha> <full-result-commit-sha>`. The sender verifies the commit and the acceptance check independently. A verified result ends the delivery. If the head changes, review the new request and check whether the previous action already satisfies it before acting again. When clients share a GitHub login, client-specific attribution needs evidence from the receiving client.

For discovery, you can store a project's read-only inbox settings once in `10 Projects/<slug>/project.json` (other projects stay local-only) and preview changes with `--dry-run`:

```bash
python3 aiworkspace.py inbox-config "$workspace" demo --sender LOGIN --receiver antigravity --base BRANCH
python3 aiworkspace.py inbox-config "$workspace" demo --receiver codex --dry-run
python3 aiworkspace.py inbox-check --workspace "$workspace" --project demo --json
python3 aiworkspace.py inbox-lookup --workspace "$workspace" --project demo --pr 34 --head FULL_HEAD_SHA --json
```

Or pass explicit flags without saved configuration:

```bash
python3 aiworkspace.py inbox-check --repo OWNER/REPO --sender LOGIN --receiver antigravity --base BRANCH --json
python3 aiworkspace.py inbox-lookup --repo OWNER/REPO --pr 34 --head FULL_HEAD_SHA --sender LOGIN --receiver antigravity --base BRANCH --json
```

A RESULT counts as completed only when the commit API in the selected repository returns the exact result SHA. An inaccessible or missing commit leaves the delivery visible under `--pending-only`; the receipt and reason appear in `unverifiedResultComments`.

Or run the equivalent read-only `gh api` lookup directly. Replace OWNER/REPO, LOGIN, BRANCH and the receiver prefix with the approved settings. It returns references to inspect, even if a PR has already merged. A GitHub connector can perform the same lookup.

```bash
gh api --paginate 'repos/OWNER/REPO/pulls?state=all&per_page=100' \
  --jq '.[] | select(.user.login == "LOGIN" and .base.ref == "BRANCH"
    and .base.repo.full_name == "OWNER/REPO" and .head.repo.full_name == "OWNER/REPO"
    and (.title | startswith("[handoff to antigravity] "))) | [.html_url, .head.sha] | @tsv'
```

A request survives a sleeping computer. A stopped desktop session needs a supported trigger or a later start to pick it up.
