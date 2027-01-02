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

try:
    import aiwa_eval
except ImportError:
    aiwa_eval = None
from . import deploy
from . import integrations
from . import markdown_docs
from . import release_dist
from . import status_cards
from . import skills_bundle
from . import workspace_ops

from . import aiworkspace as _aw
from .aiwa_cli_parser import build_parser
from .aiwa_cli_ext import dispatch_ext_command
from .aiworkspace import (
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
    parser = build_parser(_aw.__doc__)
    args = parser.parse_args(argv)
    try:
        ext_rc = dispatch_ext_command(args)
        if ext_rc is not None:
            return ext_rc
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
            if args.root and args.workspace_pos and args.root.expanduser() != args.workspace_pos.expanduser():
                raise ValueError("Pass either a positional workspace path or --root, not two different paths.")
            doc_root = args.root or args.workspace_pos
            if args.check_remote and not args.github and not (args.json or args.hints):
                raise ValueError("--check-remote requires --github.")
            if args.sync_providers and not args.sync_search_root and not (args.json or args.hints):
                raise ValueError("--sync-provider requires --sync-search-root.")
            report = doctor(
                doc_root.expanduser() if doc_root else None,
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
            result = run_demo(keep_dir=args.keep, scenario=args.scenario)
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else format_demo_text(result))
            return 0 if result["ok"] else 1
        if args.command == "adopt":
            result = _aw.adopt_repository(
                args.repo_path,
                workspace=args.workspace,
                slug=args.slug,
                dry_run=args.dry_run,
                goal=args.goal,
                constraints=args.constraints,
                replace_tasks=args.replace_tasks,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else _aw.format_adopt_text(result))
            return 0
        root = args.root.expanduser()
        if args.command == "setup":
            setup(
                root,
                args.slug,
                args.github,
                args.checkout.expanduser() if args.checkout else None,
                claude_md=args.claude_md,
                allow_in_git=args.allow_in_git,
                goal=args.goal,
                constraints=args.constraints,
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
        elif args.command == "checkout-rebind":
            result = _aw.rebind_project_checkout(
                root,
                args.slug,
                args.checkout,
                dry_run=args.dry_run,
                force=args.force,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else _aw.format_rebind_text(result))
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
                persist_decision=args.persist_decision,
                blocker=args.blocker,
                task=args.task,
                task_status=args.task_status,
                task_owner=args.task_owner,
                task_evidence=args.task_evidence,
                task_next_action=args.task_next_action,
                date_str=args.date,
                strict_evidence=args.strict_evidence,
                allow_external_evidence=args.allow_external_evidence,
                verify_cmd=args.verify_cmd,
                verify_timeout=args.verify_timeout,
                dry_run=args.dry_run,
            )
            if args.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                ev = result["evidenceCheck"]
                status_tag = f" [evidence: {ev['status']}]"
                cmd_ver = result.get("commandVerification")
                cmd_tag = ""
                if cmd_ver is not None:
                    cmd_tag = (
                        f" [cmd: exit={cmd_ver['exitCode']} sha256={cmd_ver['outputSha256'][:12]}]"
                        if cmd_ver.get("ran")
                        else " [cmd: skipped (dry-run)]"
                    )
                persist_tag = " [decision persisted to PROJECT.md]" if result.get("projectUpdated") else ""
                if result.get("dryRun"):
                    print(f"Close dry-run ({result['project']}): would_update_handoff={result['wouldUpdateHandoff']} would_update_task={result['wouldUpdateTask']}{status_tag}{cmd_tag}")
                elif result["updated"]:
                    print(f"Session closed ({result['project']}): {result['handoffFile']}{status_tag}{cmd_tag}{persist_tag}")
                else:
                    print(f"Session already closed ({result['project']}): {result['handoffFile']}{status_tag}{cmd_tag}")
                dec_clean = (args.decision or "").strip().lower()
                if (
                    not args.persist_decision
                    and not result.get("dryRun")
                    and dec_clean not in ("", "none", "none.", "none recorded", "none recorded.")
                ):
                    print(
                        "Tip: --decision was recorded in HANDOFF.md for the next session; "
                        "pass --persist-decision to also keep it permanently in PROJECT.md."
                    )
                if ev["status"] == "missing_path":
                    print(
                        f"Warning: --evidence path not found ({ev['checked']}); pass --strict-evidence to fail on missing paths.",
                        file=sys.stderr,
                    )
        elif args.command == "upgrade":
            result = upgrade_workspace(
                root,
                dry_run=args.dry_run,
                claude_md=args.claude_md,
                update_agents=args.update_agents,
                date_str=args.date,
                dedupe_tasks=args.dedupe_tasks,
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
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(error)}, indent=2, ensure_ascii=False))
        print(f"AIWorkspace: {error}", file=sys.stderr)
        return 1
    return 0


