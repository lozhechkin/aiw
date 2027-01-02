"""Extended subcommand dispatch (docs, PR, inbox, skills, release, eval) for AIWA CLI."""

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



def dispatch_ext_command(args):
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
    return None
