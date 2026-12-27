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
from aiwa_cli_parser import build_parser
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
    parser = build_parser(_aw.__doc__)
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


