"""Argument parser construction for AIWA CLI."""

import argparse
from pathlib import Path

try:
    import aiwa_eval
except ImportError:
    aiwa_eval = None
from . import release_dist
from . import status_cards
from . import workspace_ops
from .aiworkspace import VERSION


CORE_COMMANDS_EPILOG = """Core daily commands (start here — 5 commands cover 90% of daily work):
  demo     Run a 10-second offline walkthrough (zero setup, auto-cleans)
  setup    Initialize a workspace and create or reuse a project
  status   Show a concise read-only workspace overview (--json supported)
  start    Load verified project brief, tasks, and latest handoff
  close    Record a verified handoff checkpoint and run layout checks

Run `aiwa <command> --help` for flags, or see docs/CLI-REFERENCE.md for all commands."""


def build_parser(description=None):
    parser = argparse.ArgumentParser(
        description=description,
        epilog=CORE_COMMANDS_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("init", "initialize a new or empty folder"),
        ("new", "create a project without replacing any existing files"),
        ("check", "check the workspace layout without writing"),
        ("clone", "clone the linked GitHub repository outside the workspace"),
        ("select", "record the default active project in 99 System/ACTIVE_PROJECT"),
        ("checkout-path", "print and verify the machine-local Git checkout path for a project"),
        ("archive-handoff", "copy a verified project HANDOFF.md into 90 Archive/<slug>/"),
    ):
        cli = sub.add_parser(command, help=help_text)
        cli.add_argument("root", type=Path)
        if command == "init":
            cli.add_argument("--claude-md", action="store_true", help="also write CLAUDE.md delegating to AGENTS.md")
        if command in ("new", "clone", "select", "checkout-path", "archive-handoff"):
            cli.add_argument("slug")
        if command == "new":
            cli.add_argument("--github", help="link an HTTPS GitHub repository")
        if command == "clone":
            cli.add_argument("destination", type=Path)
        if command == "archive-handoff":
            cli.add_argument("--date", help="ISO date YYYY-MM-DD for the archive filename")

    cli = sub.add_parser("checkout-rebind", help="safely rebind a moved Git checkout to an existing project while preserving tasks & history")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="project slug inside 10 Projects")
    cli.add_argument("checkout", type=Path, help="new local Git checkout directory outside the workspace")
    cli.add_argument("--dry-run", action="store_true", help="preview rebind compatibility without writing")
    cli.add_argument("--force", action="store_true", help="override unrelated Git history guard (explicit opt-in)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("doctor", help="diagnose local setup without writing")
    cli.add_argument("workspace_pos", nargs="?", type=Path, help="optional positional workspace path (equivalent to --root)")
    cli.add_argument("--root", type=Path)
    cli.add_argument("--workspace-parent", type=Path)
    cli.add_argument("--require-git", action="store_true")
    cli.add_argument("--discover-drive", action="store_true")
    cli.add_argument("--drive-search-root", type=Path)
    cli.add_argument("--sync-search-root", type=Path, help="explicit directory to inspect for synced folders across providers")
    cli.add_argument("--sync-provider", dest="sync_providers", action="append", choices=workspace_ops.KNOWN_SYNC_PROVIDERS, help="filter sync discovery in doctor by provider (repeatable)")
    cli.add_argument("--github", help="validate a GitHub HTTPS repository URL")
    cli.add_argument("--check-remote", action="store_true", help="verify read access to --github via git ls-remote")
    cli.add_argument("--hints", action="store_true", help="print read-only repair hints for reported issues")
    cli.add_argument("--json", action="store_true", help="print structured JSON diagnostics and hints")

    cli = sub.add_parser("discover-drive", help="discover local Google Drive for desktop paths without writing")
    cli.add_argument("--search-root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("discover-sync", help="discover local synced folders across cloud/sync providers without writing")
    cli.add_argument("--search-root", type=Path, required=True, help="explicit directory to inspect for sync folders")
    cli.add_argument("--provider", dest="providers", action="append", choices=workspace_ops.KNOWN_SYNC_PROVIDERS, help="filter by sync provider (repeatable)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("milestones", help="summarize cross-project milestones, blockers, and dependencies without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", required=True, action="append", help="selected project slug (repeatable)")
    cli.add_argument("--scope", required=True, type=Path, help="verified local project classification mapping")
    cli.add_argument("--milestone", help="optional milestone name filter")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("preview-verify", help="verify a static-site preview URL against expected markers or SHA-256 without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", required=True, help="project with a verified preview record")
    cli.add_argument("--scope", required=True, type=Path, help="verified local project classification mapping")
    cli.add_argument("--build-dir", required=True, type=Path, help="expected public build directory")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("setup", help="initialize a workspace and create or reuse one project")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--github")
    cli.add_argument("--checkout", type=Path, help="clone or verify the Git checkout outside the workspace")
    cli.add_argument("--claude-md", action="store_true", help="also ensure CLAUDE.md exists in the workspace root")
    cli.add_argument("--allow-in-git", action="store_true", help="explicitly allow initializing a new workspace inside an existing Git repository")
    cli.add_argument("--goal", help="optional initial Goal text to write into PROJECT.md instead of the template placeholder")
    cli.add_argument("--constraint", dest="constraints", action="append", help="optional durable decision/constraint to add under Decisions and constraints in PROJECT.md (repeatable)")

    cli = sub.add_parser("docs-read", help="read a Google Doc and its current revision")
    cli.add_argument("document_id")
    cli.add_argument("--tab", help="target tab ID when reading a multi-tab document")
    cli.add_argument("--all-tabs", action="store_true", help="read all tabs and child tabs")

    cli = sub.add_parser("docs-append", help="append stdin to a Google Doc with a revision guard")
    cli.add_argument("document_id")
    cli.add_argument("--revision", required=True)
    cli.add_argument("--tab", help="target tab ID when appending to a multi-tab document")

    cli = sub.add_parser("pr-status", help="report a GitHub PR head and its CI checks")
    cli.add_argument("repository", help="owner/repository")
    cli.add_argument("number", type=int)

    cli = sub.add_parser("pr-queue", help="report open PR heads across linked or specified GitHub repositories")
    cli.add_argument("root", nargs="?", type=Path, help="optional workspace root to scan linked repositories")
    cli.add_argument("--repo", action="append", default=[], help="explicit owner/repository target (repeatable)")

    cli = sub.add_parser("inbox-check", help="read-only discovery of inter-assistant handoff PRs and ACK/RESULT receipts")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name in '[handoff to RECEIVER] ' (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--pending-only", action="store_true", help="only include handoffs without a verified RESULT receipt")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-lookup", help="read-only lookup of one inter-assistant handoff PR at an exact request head SHA")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-ack", help="idempotently post and readback-verify an ACK receipt for an exact PR head")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--dry-run", action="store_true", help="validate PR head, trust rules, and login without posting")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-result", help="idempotently post and readback-verify a RESULT receipt for an exact PR head")
    cli.add_argument("--pr", dest="pr_number", type=int, required=True, help="pull request number")
    cli.add_argument("--head", required=True, help="exact 40-char request head SHA")
    cli.add_argument("--result-sha", required=True, help="exact 40-char verified result commit SHA in the repository")
    cli.add_argument("--repo", help="GitHub owner/repository (optional when configured in --workspace project.json)")
    cli.add_argument("--workspace", type=Path, help="workspace root to resolve repository and saved inbox settings")
    cli.add_argument("--project", help="project slug inside --workspace (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--sender", help="approved sender GitHub login (optional when saved in project.json)")
    cli.add_argument("--receiver", help="designated receiver name (optional when saved in project.json)")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts")
    cli.add_argument("--base", help="approved base branch (default: saved config or main)")
    cli.add_argument("--allow-without-ack", action="store_true", help="allow posting a RESULT receipt even if no ACK exists")
    cli.add_argument("--dry-run", action="store_true", help="validate PR head, result commit, and login without posting")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("inbox-config", help="configure, preview, or inspect read-only project inbox settings in project.json")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--repo", help="GitHub owner/repository (defaults to project's linked repository)")
    cli.add_argument("--sender", help="approved sender GitHub login")
    cli.add_argument("--receiver", help="designated receiver name in '[handoff to RECEIVER] '")
    cli.add_argument("--receiver-login", help="approved receiver GitHub login for receipts (defaults to --sender)")
    cli.add_argument("--base", help="approved base branch (default: main)")
    cli.add_argument("--dry-run", action="store_true", help="preview configuration changes without writing")
    cli.add_argument("--disable", action="store_true", help="remove saved inbox settings so the project stays local-only")
    cli.add_argument("--show", action="store_true", help="print saved inbox settings without writing")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("demo", help="run a zero-setup 10-second offline walkthrough of the core handoff loop")
    cli.add_argument("--scenario", choices=("core", "billing"), default="core", help="demo scenario: 'core' (default) or 'billing' (real Git repo + 3 unittest tests)")
    cli.add_argument("--keep", type=Path, help="optional new directory path to keep the generated demo workspace")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status", help="print a concise read-only workspace status overview")
    cli.add_argument("root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("summary", help="summarize tasks, handoffs, and checkouts across projects")
    cli.add_argument("root", type=Path)
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("start", help="read the selected or active project's brief, tasks, and latest handoff without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status-card", help="render a phone-friendly shareable status card for one project without local paths")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--output", type=Path, help="optional output path for the rendered Markdown card")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("status-index", help="render a read-only one-page index of explicitly selected project status cards")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", action="append", required=True, help="explicit project slug to include (repeatable)")
    cli.add_argument("--observed-at", help="observation ISO date YYYY-MM-DD (defaults to today)")
    cli.add_argument("--stale-days", type=int, default=status_cards.DEFAULT_STALE_DAYS, help="days after which a project update is marked stale (default: 7)")
    cli.add_argument("--card-base-url", help="optional HTTPS base URL prefix for card links (default: relative cards/)")
    cli.add_argument("--output", type=Path, help="optional output path for the rendered Markdown index")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("note", help="create a readback-verified dated note in 00 Inbox without overwriting")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="note slug for 00 Inbox/<date>-<slug>.md")
    cli.add_argument("--title", required=True, help="single-line note heading")
    cli.add_argument("--body", help="note body text (mutually exclusive with --stdin)")
    cli.add_argument("--stdin", action="store_true", help="read note body from stdin")
    cli.add_argument("--project", help="optional linked project slug in 10 Projects")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("note-list", help="list dated Markdown notes in 00 Inbox without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", help="optional project slug filter")
    cli.add_argument("--limit", type=int, help="maximum number of newest notes to return")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("handoff", help="archive prior meaningful HANDOFF.md and record a verified work handoff")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--result", required=True, help="last verified result (single line)")
    cli.add_argument("--evidence", required=True, help="file path, commit SHA, or check supporting the result")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--decision", default="None recorded.", help="decisions recorded for future work")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser(
        "handoff-log",
        help="inspect and filter a project's latest and archived handoffs without writing",
    )
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--since", help="inclusive start ISO date YYYY-MM-DD")
    cli.add_argument("--until", help="inclusive end ISO date YYYY-MM-DD")
    cli.add_argument("--query", help="case-insensitive substring filter across result, evidence, decisions, blocker, and next action")
    cli.add_argument("--blockers-only", action="store_true", help="only include handoffs with an active question or blocker")
    cli.add_argument("--include-snapshots", action="store_true", help="also include HANDOFF.md from archived project snapshots in 90 Archive/<slug>/")
    cli.add_argument("--limit", type=int, help="maximum number of newest matching handoffs to return")
    cli.add_argument("--shareable", action="store_true", help="omit machine-local filesystem references and credentialed URLs")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("adopt", help="non-destructively adopt an existing repo into an external workspace")
    cli.add_argument("repo_path", type=Path, help="path to existing code repository (kept untouched)")
    cli.add_argument("--workspace", type=Path, help="external workspace root (default: ~/AIWorkspace)")
    cli.add_argument("--slug", help="optional project slug (derived from folder name by default)")
    cli.add_argument("--goal", help="optional Goal override for PROJECT.md")
    cli.add_argument("--constraint", dest="constraints", action="append", help="optional durable constraint to record in PROJECT.md (repeatable)")
    cli.add_argument("--dry-run", action="store_true", help="preview detected goal, rules, and TODO tasks without writing anything")
    cli.add_argument("--replace-tasks", action="store_true", help="explicitly replace existing TASKS.md rows from TODO.md (backs up prior TASKS.md into 90 Archive first)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("close", help="run verified aiwa-close: update TASKS.md, archive and write HANDOFF.md, and validate workspace")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--result", required=True, help="last verified result (single line)")
    cli.add_argument("--evidence", required=True, help="file path, commit SHA, or check supporting the result")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--decision", default="None recorded.", help="decisions recorded for future work")
    cli.add_argument("--persist-decision", action="store_true", help="also append --decision into PROJECT.md under Decisions and constraints so future sessions recall it")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--task", help="optional task name to update or add in TASKS.md")
    cli.add_argument("--task-status", help="status for --task (default: Done)")
    cli.add_argument("--task-owner", help="owner override for --task")
    cli.add_argument("--task-evidence", help="evidence override for --task (defaults to --evidence)")
    cli.add_argument("--task-next-action", help="next-action override for --task (defaults to --next-action)")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--strict-evidence", action="store_true", help="fail if --evidence does not resolve to an existing file, directory, or git commit (or if --verify-cmd exits non-zero)")
    cli.add_argument("--allow-external-evidence", action="store_true", help="with --strict-evidence, also allow external URLs or PR #N references")
    cli.add_argument("--verify-cmd", help="optional verification command to execute (runs in linked checkout or workspace root); records exit code, SHA-256 output digest, and HEAD SHA")
    cli.add_argument("--verify-timeout", type=int, default=60, help="timeout in seconds for --verify-cmd (default: 60)")
    cli.add_argument("--dry-run", action="store_true", help="preview planned TASKS.md / HANDOFF.md updates and evidenceCheck without writing")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("upgrade", help="safely upgrade an existing workspace without overwriting user project files")
    cli.add_argument("root", type=Path)
    cli.add_argument("--dry-run", action="store_true", help="report planned upgrades without modifying any files")
    cli.add_argument("--claude-md", action="store_true", help="create CLAUDE.md if absent")
    cli.add_argument("--update-agents", action="store_true", help="back up existing AGENTS.md to 90 Archive and update to shipped template")
    cli.add_argument("--dedupe-tasks", action="store_true", help="deduplicate identical task titles in TASKS.md keeping the highest-progress row (backed up in 90 Archive)")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD for AGENTS.md backup filename")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("project-archive", help="safely archive a project into 90 Archive and clean active/checkout pointers")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="explicit project slug in 10 Projects to archive")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD for the archive directory name")
    cli.add_argument("--dry-run", action="store_true", help="preview the archive plan without modifying any files")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("project-restore", help="list verified archived project snapshots or restore one into 10 Projects")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", help="project slug in 90 Archive/<slug> to inspect or restore")
    cli.add_argument("--snapshot", help="archived snapshot directory name (project-YYYY-MM-DD or project-YYYY-MM-DD-N)")
    cli.add_argument("--list", dest="list_snapshots", action="store_true", help="list verified archived snapshots without modifying files")
    cli.add_argument("--select", action="store_true", help="also set 99 System/ACTIVE_PROJECT to the restored project")
    cli.add_argument("--checkout", type=Path, help="optional local Git checkout outside the workspace to verify and re-register")
    cli.add_argument("--dry-run", action="store_true", help="preview the restore plan without modifying any files")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("review-handoff", help="record verified GitHub PR evidence into a project's HANDOFF.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("number", type=int)
    cli.add_argument("--repo", help="override owner/repository")
    cli.add_argument("--question", help="open review question to include in HANDOFF.md")

    cli = sub.add_parser("voice-handoff", help="idempotently record a voice-to-text handoff into TASKS.md and HANDOFF.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--id", dest="session_id", required=True, help="durable voice session ID (for example VH-YYYYMMDD-<hex>)")
    cli.add_argument("--decision", required=True, help="recorded spoken decision in plain text")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--owner", default="AIWA / Owner", help="task owner label")
    cli.add_argument("--status", default="Done", help="task status in TASKS.md")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--evidence", help="override evidence string")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser(
        "voice-lookup",
        help="look up a verified voice handoff by durable ID across active projects and 90 Archive",
    )
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug to scope lookup")
    cli.add_argument("--id", dest="session_id", required=True, help="durable voice session ID (for example VH-YYYYMMDD-<hex>)")
    cli.add_argument("--project", dest="projects", action="append", help="restrict lookup to selected project slug (repeatable)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-list", help="list and filter tasks in a project's TASKS.md without writing")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--status", dest="statuses", action="append", help="filter by status bucket: open, in_progress, in_review, done, or other (repeatable)")
    cli.add_argument("--open-only", action="store_true", help="exclude done tasks (mutually exclusive with --status)")
    cli.add_argument("--owner", help="case-insensitive substring filter on task owner")
    cli.add_argument("--query", help="case-insensitive substring filter across task, evidence, and next action")
    cli.add_argument("--shareable", action="store_true", help="omit local filesystem references and credentialed URLs")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-add", help="idempotently add a task row to a project's TASKS.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--task", required=True, help="task description (single line)")
    cli.add_argument("--owner", required=True, help="task owner")
    cli.add_argument("--evidence", default=None, help="expected or recorded evidence of completion (optional for non-Done tasks; defaults to 'Pending')")
    cli.add_argument("--next-action", required=True, help="blocker or next action")
    cli.add_argument("--status", default="Open", help="task status (default: Open)")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("task-update", help="update an existing task row in a project's TASKS.md")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--task", required=True, help="exact existing task description to update")
    cli.add_argument("--status", help="updated task status")
    cli.add_argument("--owner", help="updated task owner")
    cli.add_argument("--evidence", help="updated evidence of completion")
    cli.add_argument("--next-action", help="updated blocker or next action")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("report", help="generate an idempotent cross-project verification report")
    cli.add_argument("root", type=Path)
    cli.add_argument("--project", dest="projects", action="append", help="selected project slug when scoping report and milestone rollups (repeatable)")
    cli.add_argument("--scope", type=Path, help="verified local project classification mapping for scoped reporting and milestone rollups")
    cli.add_argument("--milestone", help="optional milestone name filter (requires --project and --scope)")
    cli.add_argument("--include-github", action="store_true", help="opt in to read-only GitHub PR queue checks")
    cli.add_argument("--write-inbox", action="store_true", help="write or update 00 Inbox/status-report-<date>.md")
    cli.add_argument("--output", type=Path, help="write or update a report file at this path")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-preview", help="verify and stage a static site preview build and record proof in DEPLOY.json")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--source", type=Path, required=True, help="built static site directory outside the synced workspace")
    cli.add_argument("--preview-dir", type=Path, help="optional local preview output directory outside the workspace")
    cli.add_argument("--preview-url", help="optional HTTPS preview URL without credentials")
    cli.add_argument("--verify-url", action="store_true", help="fetch and SHA-256 verify every manifest file at --preview-url")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA for traceability")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-promote", help="promote a static site build to production only after matching preview proof")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug")
    cli.add_argument("--source", type=Path, required=True, help="built static site directory matching the verified preview")
    cli.add_argument("--digest", required=True, help="expected 64-char SHA-256 build digest from deploy-preview")
    cli.add_argument("--prod-dir", type=Path, help="optional local production directory outside the workspace")
    cli.add_argument("--prod-url", help="optional HTTPS production URL without credentials")
    cli.add_argument("--verify-url", action="store_true", help="fetch and SHA-256 verify every manifest file at --prod-url")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA to cross-check against preview")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("deploy-status", help="inspect recorded static-site deployment state and optional promotion readiness")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", default=None, help="project slug (defaults to active or sole project)")
    cli.add_argument("--source", type=Path, help="optional built static site directory outside the workspace for promotion preflight")
    cli.add_argument("--commit", help="optional 40-char Git commit SHA to cross-check with --source")
    cli.add_argument("--check-local", action="store_true", help="validate and hash recorded local preview/production target directories")
    cli.add_argument("--shareable", action="store_true", help="omit machine-local paths and recorded URLs from output")
    cli.add_argument("--require-promotion-ready", action="store_true", help="exit with status 1 unless --source passes promotion preflight")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-bundle", help="build a deterministic portable skills bundle with SHA-256 manifest")
    cli.add_argument("--skill-dir", dest="skill_dirs", action="append", type=Path, required=True, help="skill directory containing SKILL.md (repeatable)")
    cli.add_argument("--output", type=Path, required=True, help="destination directory for the portable bundle")
    cli.add_argument("--revision", default="unversioned", help="source revision label recorded in manifest.json")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-install", help="install or update a verified portable skills bundle locally with preview and conflict preservation")
    cli.add_argument("bundle", type=Path, help="portable skills bundle directory")
    cli.add_argument("target", type=Path, help="local installation directory")
    cli.add_argument("--dry-run", action="store_true", help="preview planned changes without writing")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-mirror", help="generate a deterministic single-file Markdown mirror of a verified skills bundle")
    cli.add_argument("bundle", type=Path, help="portable skills bundle directory")
    cli.add_argument("--output", type=Path, help="optional output path for the Markdown mirror")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("skills-verify", help="verify a portable skills bundle or audit drift in an installed skills directory")
    cli.add_argument("--bundle", type=Path, help="portable skills bundle directory to verify or compare against")
    cli.add_argument("--installed", type=Path, help="local installed skills directory containing .aiwa-skills-state.json")
    cli.add_argument("--digest", help="expected 64-character lowercase SHA-256 bundleDigest")
    cli.add_argument("--revision", help="expected revision label")
    cli.add_argument("--allow-modified", action="store_true", help="treat user-modified managed files as passing when auditing --installed")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("release-manifest", help="write a deterministic SHA256SUMS manifest and optional OpenSSH signature for release archives")
    cli.add_argument("dist_dir", type=Path, help="directory containing release archives (.whl, .tar.gz, .tgz, .zip)")
    cli.add_argument("--signing-key", type=Path, help="optional OpenSSH private key path outside dist_dir for detached signing")
    cli.add_argument("--signer-identity", help="explicit principal identity required with --signing-key")
    cli.add_argument("--allowed-signers", type=Path, help="optional OpenSSH allowed_signers file outside dist_dir to verify the signature immediately")
    cli.add_argument("--namespace", default=release_dist.DEFAULT_NAMESPACE, help=f"OpenSSH signature namespace (default: {release_dist.DEFAULT_NAMESPACE})")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("release-verify", help="verify release archives against SHA256SUMS and an OpenSSH detached signature")
    cli.add_argument("dist_dir", type=Path, help="directory containing release archives, SHA256SUMS, and SHA256SUMS.ssig")
    cli.add_argument("--allowed-signers", type=Path, required=True, help="OpenSSH allowed_signers file outside dist_dir")
    cli.add_argument("--signer-identity", required=True, help="explicit principal identity expected to sign SHA256SUMS")
    cli.add_argument("--namespace", default=release_dist.DEFAULT_NAMESPACE, help=f"OpenSSH signature namespace (default: {release_dist.DEFAULT_NAMESPACE})")
    cli.add_argument("--json", action="store_true")

    if aiwa_eval is not None:
        cli = sub.add_parser("eval", help="run local-first multi-provider Meta-Eval (passive prod-eval, Golden Suite, drift, ROI)")
        cli.add_argument("eval_action", choices=["prod", "run", "drift", "recommend-router", "report"], help="Meta-Eval action")
        cli.add_argument("--eval-db", type=Path, default=aiwa_eval.DEFAULT_EVAL_DB, help="path to 0600 SQLite eval database")
        cli.add_argument("--workflows-db", type=Path, default=aiwa_eval.DEFAULT_WORKFLOWS_DB, help="optional workflows.db path for passive prod-eval")
        cli.add_argument("--tco-registry", type=Path, default=None, help="optional YAML subscription registry for ROI recommendations")
        cli.add_argument("--suite", type=Path, default=aiwa_eval.DEFAULT_STARTER_SUITE, help="Golden Suite JSON path")
        cli.add_argument("--providers", default="", help="comma-separated providers (default: auto-detect installed CLIs)")
        cli.add_argument("--categories", default="", help="comma-separated case categories to run")
        cli.add_argument("--budget", default="surplus-only", choices=["surplus-only", "local-only", "all"], help="FinOps budget mode (default: surplus-only)")
        cli.add_argument("--finops-json", type=Path, default=None, help="optional FinOps snapshot JSON file for surplus-only filtering")
        cli.add_argument("--local-model", default="qwen3:14b", help="local Ollama model name (default: qwen3:14b)")
        cli.add_argument("--step-timeout", type=int, default=120, help="per-case execution timeout in seconds")
        cli.add_argument("--drop-threshold", type=float, default=0.10, help="drift score drop threshold (default: 0.10)")
        cli.add_argument("--dry-run", action="store_true", help="dry-run Golden Suite without calling provider CLIs")
        cli.add_argument("--json", action="store_true", help="print JSON output (always JSON for machine readability)")

    return parser
