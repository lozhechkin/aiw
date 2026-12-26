"""Command-line parser and subcommand dispatch for AIWA CLI."""

from contextlib import contextmanager
import argparse
import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata

import aiwa_eval
import deploy
import integrations
import markdown_docs
import release_dist
import status_cards
import skills_bundle
import workspace_ops

import aiworkspace as _aw
from aiworkspace import (
    VERSION,
    archive_handoff,
    archive_project,
    check,
    checkout_path,
    clone_project,
    close_session,
    collect_repository_targets,
    configure_project_inbox,
    create_note,
    deploy_preview,
    deploy_promote,
    deploy_status,
    discover_drive_paths,
    doctor,
    format_demo_text,
    format_handoff_log_text,
    format_handoff_lookup_text,
    format_inbox_text,
    format_note_list_text,
    format_project_archives_text,
    format_start_text,
    format_status_text,
    format_summary_text,
    format_task_list_text,
    format_voice_lookup_text,
    handoff_log,
    init,
    list_notes,
    list_project_archives,
    new_project,
    owner_repo_slug,
    project_status_card,
    project_status_index,
    record_handoff,
    require_file,
    resolve_inbox_settings,
    restore_project,
    review_handoff,
    run_demo,
    scheduled_report,
    select_project,
    setup,
    start_session,
    task_add,
    task_list,
    task_update,
    upgrade_workspace,
    voice_handoff,
    voice_lookup,
    workspace_status,
    workspace_summary,
    write_idempotent_output,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=_aw.__doc__)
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

    cli = sub.add_parser("doctor", help="diagnose local setup without writing")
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

    cli = sub.add_parser("close", help="run verified aiwa-close: update TASKS.md, archive and write HANDOFF.md, and validate workspace")
    cli.add_argument("root", type=Path)
    cli.add_argument("slug", nargs="?", help="optional project slug (defaults to ACTIVE_PROJECT or sole project)")
    cli.add_argument("--result", required=True, help="last verified result (single line)")
    cli.add_argument("--evidence", required=True, help="file path, commit SHA, or check supporting the result")
    cli.add_argument("--next-action", required=True, help="concrete next action for the follow-up chat")
    cli.add_argument("--decision", default="None recorded.", help="decisions recorded for future work")
    cli.add_argument("--blocker", default="None.", help="open questions or blockers")
    cli.add_argument("--task", help="optional task name to update or add in TASKS.md")
    cli.add_argument("--task-status", help="status for --task (default: Done)")
    cli.add_argument("--task-owner", help="owner override for --task")
    cli.add_argument("--task-evidence", help="evidence override for --task (defaults to --evidence)")
    cli.add_argument("--task-next-action", help="next-action override for --task (defaults to --next-action)")
    cli.add_argument("--date", help="ISO date YYYY-MM-DD")
    cli.add_argument("--json", action="store_true")

    cli = sub.add_parser("upgrade", help="safely upgrade an existing workspace without overwriting user project files")
    cli.add_argument("root", type=Path)
    cli.add_argument("--dry-run", action="store_true", help="report planned upgrades without modifying any files")
    cli.add_argument("--claude-md", action="store_true", help="create CLAUDE.md if absent")
    cli.add_argument("--update-agents", action="store_true", help="back up existing AGENTS.md to 90 Archive and update to shipped template")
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
    cli.add_argument("--evidence", required=True, help="expected or recorded evidence of completion")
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

    args = parser.parse_args(argv)
    try:
        if args.command == "docs-read":
            if args.all_tabs and args.tab:
                raise ValueError("Pass either --tab or --all-tabs, not both.")
            if args.all_tabs:
                snapshot = integrations.document_tabs(args.document_id)
            else:
                snapshot = integrations.document_snapshot(args.document_id, tab_id=args.tab)
            print(json.dumps(snapshot, ensure_ascii=False))
            return 0
        if args.command == "docs-append":
            result = integrations.append_document(
                args.document_id, args.revision, sys.stdin.read(), tab_id=args.tab
            )
            print(json.dumps(result))
            return 0
        if args.command == "pr-status":
            if args.number < 1:
                raise ValueError("Use owner/repository and a positive PR number.")
            owner_repo_slug(args.repository)
            print(json.dumps(integrations.pull_request_report(args.repository, args.number), indent=2))
            return 0
        if args.command == "pr-queue":
            targets = collect_repository_targets(
                args.root.expanduser() if args.root else None, args.repo
            )
            queue = integrations.pull_request_queue(targets)
            print(json.dumps(queue, indent=2))
            return 0 if queue["complete"] else 1
        if args.command == "inbox-check":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            inbox = integrations.handoff_inbox(
                settings["repository"],
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
            )
            if args.pending_only:
                inbox = dict(
                    inbox,
                    handoffs=[item for item in inbox["handoffs"] if item["status"] != "completed"],
                )
            if args.json:
                print(json.dumps(inbox, indent=2, ensure_ascii=False))
            else:
                print(format_inbox_text(inbox))
            return 0
        if args.command == "inbox-lookup":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            lookup = integrations.handoff_lookup(
                settings["repository"],
                args.pr_number,
                args.head,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
            )
            if args.json:
                print(json.dumps(lookup, indent=2, ensure_ascii=False))
            else:
                print(format_handoff_lookup_text(lookup))
            return 0
        if args.command == "inbox-ack":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            ack = integrations.handoff_ack(
                settings["repository"],
                args.pr_number,
                args.head,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(ack, indent=2, ensure_ascii=False))
            elif ack["alreadyPresent"]:
                print(f"WP58 ACK already present on PR #{ack['number']}: {ack['comment']['url']}")
            elif ack["dryRun"]:
                print(f"WP58 ACK dry-run for PR #{ack['number']}: would post '{ack['receiptBody']}'")
            else:
                print(f"WP58 ACK posted and verified on PR #{ack['number']}: {ack['comment']['url']}")
            return 0
        if args.command == "inbox-result":
            if args.repo is not None and args.workspace is not None:
                raise ValueError("Pass either --repo or --workspace, not both.")
            settings = resolve_inbox_settings(
                repo=args.repo,
                workspace=args.workspace.expanduser() if args.workspace else None,
                project_slug_arg=args.project,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
            )
            res = integrations.handoff_result(
                settings["repository"],
                args.pr_number,
                args.head,
                args.result_sha,
                sender=settings["sender"],
                receiver=settings["receiver"],
                base_branch=settings["baseBranch"],
                receiver_login=settings["receiverLogin"],
                allow_without_ack=args.allow_without_ack,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            elif res["alreadyPresent"]:
                print(f"WP58 RESULT already present on PR #{res['number']}: {res['comment']['url']}")
            elif res["dryRun"]:
                print(f"WP58 RESULT dry-run for PR #{res['number']}: would post '{res['receiptBody']}'")
            else:
                print(f"WP58 RESULT posted and verified on PR #{res['number']}: {res['comment']['url']}")
            return 0
        if args.command == "skills-bundle":
            manifest = skills_bundle.build_skills_bundle(
                [p.expanduser() for p in args.skill_dirs],
                args.output.expanduser(),
                revision=args.revision,
            )
            if args.json:
                print(json.dumps(manifest, indent=2, ensure_ascii=False))
            else:
                print(f"Skills bundle built: {manifest['bundleDigest']} ({len(manifest['files'])} file(s))")
            return 0
        if args.command == "skills-install":
            result = skills_bundle.install_skills_bundle(
                args.bundle.expanduser(),
                args.target.expanduser(),
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(
                    f"Skills install dry-run: install={len(result['installed'])} "
                    f"update={len(result['updatedFiles'])} unchanged={len(result['unchanged'])} "
                    f"preserved={len(result['preserved'])}"
                )
            elif result["updated"]:
                print(f"Skills bundle installed ({len(result['writtenFiles'])} file(s) written).")
            else:
                print("Skills installation already up to date.")
            return 0
        if args.command == "skills-mirror":
            meta, markdown = skills_bundle.render_skills_mirror(args.bundle.expanduser())
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(meta, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
            return 0
        if args.command == "skills-verify":
            if args.bundle is None and args.installed is None:
                raise ValueError(
                    "Pass --bundle to verify a portable skills bundle, --installed to audit a local installation, "
                    "or both to cross-check an installation against a bundle."
                )
            if args.allow_modified and args.installed is None:
                raise ValueError("--allow-modified requires --installed.")
            if args.installed is not None:
                result = skills_bundle.verify_installed_skills(
                    args.installed.expanduser(),
                    bundle_dir=args.bundle.expanduser() if args.bundle is not None else None,
                    expected_digest=args.digest,
                    expected_revision=args.revision,
                    allow_modified=args.allow_modified,
                )
                if args.json:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                elif result["verified"]:
                    print(
                        f"Installed skills verified: {result['bundleDigest']} "
                        f"(revision={result['revision']}, clean={len(result['clean'])}, "
                        f"modified={len(result['modified'])})"
                    )
                else:
                    print(
                        f"Installed skills drift detected: {result['bundleDigest']} "
                        f"(revision={result['revision']}, clean={len(result['clean'])}, "
                        f"modified={len(result['modified'])}, missing={len(result['missing'])}, "
                        f"unmanaged={len(result['unmanagedFiles'])})"
                    )
                return 0 if result["verified"] else 1
            result = skills_bundle.verify_skills_bundle_report(
                args.bundle.expanduser(),
                expected_digest=args.digest,
                expected_revision=args.revision,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Skills bundle verified: {result['bundleDigest']} "
                    f"(revision={result['revision']}, skills={result['skillCount']}, "
                    f"files={result['fileCount']})"
                )
            return 0
        if args.command == "release-manifest":
            result = release_dist.build_release_manifest(
                args.dist_dir.expanduser(),
                signing_key=args.signing_key.expanduser() if args.signing_key else None,
                signer_identity=args.signer_identity,
                allowed_signers=args.allowed_signers.expanduser() if args.allowed_signers else None,
                namespace=args.namespace,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["signed"]:
                print(
                    f"Signed release manifest ready: {result['manifestSha256']} "
                    f"({result['artifactCount']} artifact(s), signer={result['signerIdentity']})"
                )
            else:
                print(f"Release manifest written: {result['manifestSha256']} ({result['artifactCount']} artifact(s))")
            return 0
        if args.command == "release-verify":
            result = release_dist.verify_release_dist(
                args.dist_dir.expanduser(),
                allowed_signers=args.allowed_signers.expanduser(),
                signer_identity=args.signer_identity,
                namespace=args.namespace,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Verified signed release ({result['artifactCount']} artifact(s), "
                    f"signer={result['signerIdentity']}): {result['manifestSha256']}"
                )
            return 0
        if args.command == "eval":
            eval_db = args.eval_db.expanduser()
            wf_db = args.workflows_db.expanduser()
            tco_reg = args.tco_registry.expanduser() if args.tco_registry else None
            if args.eval_action == "prod":
                prod = aiwa_eval.compute_prod_eval(workflows_db=wf_db, tco_registry=tco_reg)
                out = {
                    "ok": True,
                    "prod_eval": prod,
                    "subscription_recommendations": aiwa_eval.recommend_subscriptions(prod),
                }
            elif args.eval_action == "run":
                finops_snap = None
                if args.finops_json is not None:
                    fp = args.finops_json.expanduser()
                    require_file(fp)
                    finops_snap = json.loads(fp.read_text(encoding="utf-8"))
                provs = [p.strip() for p in args.providers.split(",") if p.strip()] if args.providers else None
                cats = [c.strip() for c in args.categories.split(",") if c.strip()] if args.categories else None
                harness = aiwa_eval.EvalHarness(
                    store=aiwa_eval.EvalStore(eval_db),
                    local_model=args.local_model,
                    step_timeout=args.step_timeout,
                )
                out = harness.run_suite(
                    suite_path=args.suite.expanduser(),
                    providers=provs,
                    categories=cats,
                    budget_mode=args.budget,
                    finops_snapshot=finops_snap,
                    dry_run=args.dry_run,
                )
            elif args.eval_action == "drift":
                alerts = aiwa_eval.EvalStore(eval_db).detect_drift(drop_threshold=args.drop_threshold)
                out = {"ok": True, "drop_threshold": args.drop_threshold, "drift_alerts": alerts}
            elif args.eval_action == "recommend-router":
                prod = aiwa_eval.compute_prod_eval(workflows_db=wf_db, tco_registry=tco_reg)
                active_scores = aiwa_eval.EvalStore(eval_db).latest_capability_scores()
                out = aiwa_eval.recommend_router_weights(prod, active_scores)
            else:
                out = aiwa_eval.build_eval_executive_report(
                    workflows_db=wf_db,
                    eval_db=eval_db,
                    tco_registry=tco_reg,
                )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        if args.command == "discover-drive":
            drives = discover_drive_paths(args.search_root.expanduser() if args.search_root else None)
            if args.json:
                print(json.dumps({"drives": drives}, indent=2))
            elif not drives:
                print("No local Google Drive for desktop folder detected.")
            else:
                for entry in drives:
                    if entry["accessible"]:
                        print(f"Drive path available: {entry['path']}")
                    else:
                        print(f"{entry['error']} Path: {entry['path']}", file=sys.stderr)
            return 0 if all(entry["accessible"] for entry in drives) else 1
        if args.command == "discover-sync":
            folders = workspace_ops.discover_sync_folders(
                search_root=args.search_root.expanduser() if args.search_root else None,
                providers=args.providers,
            )
            if args.json:
                print(json.dumps({"syncFolders": folders}, indent=2, ensure_ascii=False))
            elif not folders:
                print("No local synced folders detected.")
            else:
                for entry in folders:
                    if entry["accessible"]:
                        ws_note = f" (workspaces: {len(entry['workspaceCandidates'])})" if entry["workspaceCandidates"] else ""
                        print(f"[{entry['provider']}] available: {entry['path']}{ws_note}")
                    else:
                        print(f"[{entry['provider']}] {entry['error']} Path: {entry['path']}", file=sys.stderr)
            return 0 if all(entry["accessible"] for entry in folders) else 1
        if args.command == "preview-verify":
            preview_root = args.root.expanduser()
            result = workspace_ops.verify_project_preview(
                preview_root, args.project, workspace_ops.read_project_scope(args.scope.expanduser(), root=preview_root),
                args.build_dir.expanduser(),
            )
            print(json.dumps(result, indent=2) if args.json else f"Verified preview for {args.project}: {result['buildDigest']}")
            return 0
        if args.command == "doctor":
            if args.check_remote and not args.github and not (args.json or args.hints):
                raise ValueError("--check-remote requires --github.")
            if args.sync_providers and not args.sync_search_root and not (args.json or args.hints):
                raise ValueError("--sync-provider requires --sync-search-root.")
            report = doctor(
                args.root.expanduser() if args.root else None,
                args.workspace_parent.expanduser() if args.workspace_parent else None,
                require_git=args.require_git,
                discover_drive=args.discover_drive,
                drive_search_root=args.drive_search_root.expanduser() if args.drive_search_root else None,
                github=args.github,
                check_remote=args.check_remote,
                return_report=args.json,
                include_hints=args.hints,
                sync_search_root=args.sync_search_root.expanduser() if args.sync_search_root else None,
                sync_providers=args.sync_providers,
            )
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 0 if report["ok"] else 1
            return 0
        if args.command == "demo":
            result = run_demo(keep_dir=args.keep)
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else format_demo_text(result))
            return 0 if result["ok"] else 1
        root = args.root.expanduser()
        if args.command == "setup":
            setup(
                root,
                args.slug,
                args.github,
                args.checkout.expanduser() if args.checkout else None,
                claude_md=args.claude_md,
            )
            return 0
        if args.command == "init":
            init(root, claude_md=args.claude_md)
        elif args.command == "new":
            new_project(root, args.slug, args.github)
        elif args.command == "clone":
            clone_project(root, args.slug, args.destination.expanduser())
        elif args.command == "select":
            select_project(root, args.slug)
        elif args.command == "inbox-config":
            if args.show and (args.disable or args.dry_run):
                raise ValueError("Pass --show by itself without --disable or --dry-run.")
            result = configure_project_inbox(
                root,
                slug=args.slug,
                repo=args.repo,
                sender=args.sender,
                receiver=args.receiver,
                receiver_login=args.receiver_login,
                base_branch=args.base,
                dry_run=args.dry_run,
                disable=args.disable,
                show=args.show,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.show:
                if result["configured"]:
                    cfg = result["inbox"]
                    print(
                        f"Project inbox ({result['project']}): repo={cfg['repository']} "
                        f"sender={cfg['sender']} receiver={cfg['receiver']} "
                        f"receiverLogin={cfg['receiverLogin']} base={cfg['baseBranch']}"
                    )
                else:
                    print(f"Project inbox ({result['project']}): not configured (local-only)")
            elif args.dry_run:
                if not result["changes"]:
                    print(f"Project inbox ({result['project']}): no changes planned.")
                else:
                    print(f"Project inbox dry-run ({result['project']}):")
                    for change in result["changes"]:
                        print(f"- {change['field']}: {change['before']} -> {change['after']}")
            elif result["updated"]:
                state = "configured" if result["configured"] else "disabled"
                print(f"Project inbox {state}: {result['project']}")
            else:
                print(f"Project inbox unchanged: {result['project']}")
        elif args.command == "checkout-path":
            checkout_path(root, args.slug)
        elif args.command == "archive-handoff":
            archive_handoff(root, args.slug, args.date)
        elif args.command == "status":
            data = workspace_status(root)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_status_text(data))
            return 0 if data["checkOk"] else 1
        elif args.command == "summary":
            data = workspace_summary(root)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_summary_text(data))
        elif args.command == "milestones":
            rollup = workspace_ops.build_milestone_rollup(root, projects=args.projects, scope=workspace_ops.read_project_scope(args.scope.expanduser(), root=root), milestone_filter=args.milestone)
            print(json.dumps(rollup, indent=2, ensure_ascii=False) if args.json else workspace_ops.render_milestone_markdown(rollup), end="" if not args.json else "\n")
        elif args.command == "start":
            data = start_session(root, args.slug)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_start_text(data))
        elif args.command == "status-card":
            card, markdown = project_status_card(root, args.slug)
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(card, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "status-index":
            index_data, markdown = project_status_index(
                root,
                args.projects,
                observed_date=args.observed_at,
                stale_days=args.stale_days,
                card_base_url=args.card_base_url,
            )
            if args.output is not None:
                write_idempotent_output(args.output.expanduser(), markdown)
            if args.json:
                print(json.dumps(index_data, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "note":
            if args.stdin and args.body is not None:
                raise ValueError("Pass either --body or --stdin, not both.")
            if not args.stdin and args.body is None:
                raise ValueError("Provide note content with --body or --stdin.")
            note_body = sys.stdin.read() if args.stdin else args.body
            result = create_note(
                root,
                args.slug,
                args.title,
                note_body,
                project=args.project,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Inbox note created: {result['path']}")
            else:
                print(f"Inbox note already exists: {result['path']}")
        elif args.command == "note-list":
            data = list_notes(root, project=args.project, limit=args.limit)
            print(json.dumps(data, indent=2, ensure_ascii=False) if args.json else format_note_list_text(data))
        elif args.command == "handoff":
            result = record_handoff(
                root,
                args.slug,
                result=args.result,
                evidence=args.evidence,
                next_action=args.next_action,
                decision=args.decision,
                blocker=args.blocker,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Handoff recorded: {result['handoff']}")
            else:
                print(f"Handoff already current: {result['handoff']}")
        elif args.command == "handoff-log":
            result = handoff_log(
                root,
                args.slug,
                since=args.since,
                until=args.until,
                query=args.query,
                blockers_only=args.blockers_only,
                include_snapshots=args.include_snapshots,
                limit=args.limit,
                shareable=args.shareable,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(format_handoff_log_text(result))
        elif args.command == "close":
            result = close_session(
                root,
                args.slug,
                result=args.result,
                evidence=args.evidence,
                next_action=args.next_action,
                decision=args.decision,
                blocker=args.blocker,
                task=args.task,
                task_status=args.task_status,
                task_owner=args.task_owner,
                task_evidence=args.task_evidence,
                task_next_action=args.task_next_action,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Session closed ({result['project']}): {result['handoffFile']}")
            else:
                print(f"Session already closed ({result['project']}): {result['handoffFile']}")
        elif args.command == "upgrade":
            result = upgrade_workspace(
                root,
                dry_run=args.dry_run,
                claude_md=args.claude_md,
                update_agents=args.update_agents,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(f"Upgrade dry-run: {len(result['plannedActions'])} action(s) planned.")
            elif result["updated"]:
                print(f"Workspace upgraded ({len(result['appliedActions'])} action(s)).")
            else:
                print("Workspace already up to date.")
        elif args.command == "project-archive":
            result = archive_project(
                root,
                args.slug,
                date_str=args.date,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif args.dry_run:
                print(
                    f"Project archive dry-run ({result['project']}): "
                    f"{result['source']} -> {result['destination']} "
                    f"({result['fileCount']} file(s), clearActive={result['willClearActiveProject']}, "
                    f"removeCheckoutEntry={result['willRemoveCheckoutEntry']})"
                )
            else:
                print(f"Project archived ({result['project']}): {result['destination']}")
                if result["preservedCheckoutPath"]:
                    print(f"Local Git checkout preserved on disk: {result['preservedCheckoutPath']}")
        elif args.command == "project-restore":
            if args.list_snapshots:
                if args.snapshot is not None or args.select or args.checkout is not None or args.dry_run:
                    raise ValueError("Pass --list by itself (with optional --json).")
                listing = list_project_archives(root, args.slug)
                if args.json:
                    print(json.dumps(listing, indent=2, ensure_ascii=False))
                else:
                    print(format_project_archives_text(listing))
            else:
                result = restore_project(
                    root,
                    args.slug,
                    snapshot=args.snapshot,
                    select=args.select,
                    checkout=args.checkout.expanduser() if args.checkout else None,
                    dry_run=args.dry_run,
                )
                if args.json:
                    print(json.dumps(result, indent=2, ensure_ascii=False))
                elif args.dry_run:
                    print(
                        f"Project restore dry-run ({result['project']}): "
                        f"{result['source']} -> {result['destination']} "
                        f"({result['fileCount']} file(s), selectActive={result['willSelectActiveProject']}, "
                        f"registerCheckout={result['willRegisterCheckout']})"
                    )
                else:
                    print(f"Project restored ({result['project']}): {result['destination']}")
                    if result["checkoutPath"]:
                        print(f"Local Git checkout registered: {result['checkoutPath']}")
        elif args.command == "review-handoff":
            result = review_handoff(root, args.slug, args.number, args.repo, args.question)
            print(json.dumps(result, indent=2))
        elif args.command == "voice-handoff":
            result = voice_handoff(
                root,
                args.slug,
                args.session_id,
                args.decision,
                args.next_action,
                date_str=args.date,
                owner=args.owner,
                status=args.status,
                blocker=args.blocker,
                evidence=args.evidence,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Voice handoff recorded: {result['sessionId']} ({result['project']})")
            else:
                print(f"Voice handoff already recorded: {result['sessionId']} ({result['project']})")
        elif args.command == "voice-lookup":
            result = voice_lookup(
                root,
                args.session_id,
                slug=args.slug,
                projects=args.projects,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["found"]:
                print(format_voice_lookup_text(result))
            else:
                print(format_voice_lookup_text(result), file=sys.stderr)
            return 0 if result["found"] else 1
        elif args.command == "task-list":
            result = task_list(
                root,
                args.slug,
                statuses=args.statuses,
                open_only=args.open_only,
                owner=args.owner,
                query=args.query,
                shareable=args.shareable,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(format_task_list_text(result))
        elif args.command == "task-add":
            result = task_add(
                root,
                args.slug,
                task=args.task,
                owner=args.owner,
                evidence=args.evidence,
                next_action=args.next_action,
                status=args.status,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Task added: {result['item']['task']} ({result['project']})")
            else:
                print(f"Task already recorded: {result['item']['task']} ({result['project']})")
        elif args.command == "task-update":
            result = task_update(
                root,
                args.slug,
                task=args.task,
                status=args.status,
                owner=args.owner,
                evidence=args.evidence,
                next_action=args.next_action,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            elif result["updated"]:
                print(f"Task updated: {result['item']['task']} ({result['project']})")
            else:
                print(f"Task unchanged: {result['item']['task']} ({result['project']})")
        elif args.command == "report":
            report_data, markdown = scheduled_report(
                root,
                include_github=args.include_github,
                write_inbox=args.write_inbox,
                output_path=args.output.expanduser() if args.output else None,
                date_str=args.date,
                projects=args.projects,
                scope_path=args.scope.expanduser() if args.scope else None,
                milestone=args.milestone,
            )
            if args.json:
                print(json.dumps(report_data, indent=2, ensure_ascii=False))
            else:
                print(markdown, end="")
        elif args.command == "deploy-preview":
            result = deploy_preview(
                root,
                args.slug,
                args.source.expanduser(),
                preview_dir=args.preview_dir.expanduser() if args.preview_dir else None,
                preview_url=args.preview_url,
                verify_url=args.verify_url,
                commit_sha=args.commit,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Static preview verified: {result['buildDigest']} ({result['project']})")
        elif args.command == "deploy-promote":
            result = deploy_promote(
                root,
                args.slug,
                args.source.expanduser(),
                args.digest,
                prod_dir=args.prod_dir.expanduser() if args.prod_dir else None,
                prod_url=args.prod_url,
                verify_url=args.verify_url,
                commit_sha=args.commit,
                date_str=args.date,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"Static production promoted: {result['buildDigest']} ({result['project']})")
        elif args.command == "deploy-status":
            result = deploy_status(
                root,
                args.slug,
                source_dir=args.source.expanduser() if args.source else None,
                commit_sha=args.commit,
                check_local=args.check_local,
                shareable=args.shareable,
                require_promotion_ready=args.require_promotion_ready,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(deploy.format_deploy_status_text(result))
            return 0 if result["ok"] else 1
        else:
            check(root)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"AIWorkspace: {error}", file=sys.stderr)
        return 1
    return 0


