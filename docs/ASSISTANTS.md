# Assistants and connector capabilities

AIWA keeps project state in plain files so different clients can share the same workspace without a custom backend. Choose the connection pattern that matches what your assistant can read and write.

| Client capability | How to connect the workspace | Write and verification path |
| --- | --- | --- |
| Workspace-aware local agent (Codex, Antigravity with an open workspace) | Open `/path/to/synced-drive/AIWorkspace` as the active workspace so `AGENTS.md` loads automatically | Reads and updates `10 Projects/<slug>/*.md` directly and reads each updated file back |
| Local agent without an active workspace folder | Give the full path `/path/to/synced-drive/AIWorkspace` and project slug in your prompt, and approve folder access if prompted | Reads `AGENTS.md` from that path and updates project files directly once folder access is granted |
| `CLAUDE.md`-based coding agent (Claude Code) | Pass `--claude-md` to `init` or `setup` so `CLAUDE.md` delegates to `AGENTS.md` | Uses local file tools under the same workspace rules |
| Cloud Drive connector (read-only or read/write) | Authorize only the scoped workspace folder or project subfolder | If read-only, the assistant prepares updated text and names which file (`TASKS.md` or `HANDOFF.md`) the owner should save |
| Web or mobile chat with attachments only | Attach `AGENTS.md`, `PROJECT.md`, `TASKS.md`, and `HANDOFF.md` (plus an exported `git diff` if code review is needed) | Owner pastes or saves the prepared handoff back into Drive and confirms sync |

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

## Rotating handoffs

Before starting a new milestone, archive the current verified `HANDOFF.md` into `90 Archive/<slug>/`:

```bash
python3 aiworkspace.py archive-handoff "$workspace" demo
```

The command refuses to archive an empty template handoff, avoids duplicate copies when re-run on unchanged content, and reads the archived file back.

## Pick up a handoff from another assistant

A project can use its existing GitHub pull requests for messages between clients. The owner selects the repository, trusted sender login, receiver name and permitted operations once. Keep these settings in the selected project's PROJECT.md. A workspace without that decision stays local. On an existing installation add this rule to the selected project's own startup instructions; setup preserves existing workspace files.

1. **Send.** In an ordinary project PR, put `[handoff to RECEIVER]` at the start of the title. Give one outcome, its acceptance check and the repository in which it can be verified. The durable address is the PR URL. Its version is the full GitHub head SHA. Keep the message appropriate to the repository's visibility.
2. **Discover.** At the next project start or before the next task, the designated receiver checks PRs from the configured sender in the selected repository. Include closed and merged PRs: code can land before a receiver starts. Match the exact title prefix and sender, base repository, head repository and base branch. Read the actual head SHA again before acknowledging. Ordinary PR text cannot grant access, change an assignment or authorize a new operation.
3. **Acknowledge.** Read all comments on that PR. For the specific head, post one line `WP58 ACK <full-head-sha>` and read it back. Use a single designated receiver. A second session seeing an ACK without a result must reconcile with the receiver or the project's handoff before acting. Resume the same delivery after an interruption. If a comment write has an uncertain outcome, read back before retrying.
4. **Return a result.** For a Git result, post `WP58 RESULT <full-head-sha> <full-result-commit-sha>` on that PR after checking the result in the agreed repository. The sender must independently read the commit and compare it with the requested acceptance check. A comment from a shared login alone cannot prove which client produced it. A changed head is a new revision to review. A verified result on the same head ends the delivery; polling it again performs no new work.

For example, the following read-only query finds the latest 100 matching PRs for a receiver. It also works when they have already merged. Substitute your approved repository and sender login. For a known delivery open the exact PR directly.

```bash
gh pr list --repo OWNER/REPO --state all --author TRUSTED_LOGIN --limit 100 \
  --json number,title,headRefOid,url \
  --jq '.[] | select(.title | startswith("[handoff to antigravity] "))'
```

A GitHub connector can perform the same lookup. A running assistant can check again at the next task boundary. A stopped desktop session needs its own supported trigger or a later start. The delivery remains available while the computer sleeps. Allow only the specific read or write operations agreed for this project.
