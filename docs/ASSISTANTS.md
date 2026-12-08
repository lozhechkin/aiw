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
