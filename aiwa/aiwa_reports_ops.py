"""Review-handoff and scheduled report operations for AIWA CLI."""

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
    HANDOFF_KEYS,
    PROJECT_FILES,
    SLUG,
    VOICE_SESSION_ID,
    _collect_handoff_archives,
    _collect_project_archive_snapshots,
    _escape_markdown_table_cell,
    _has_meaningful_handoff,
    _insert_task_table_row,
    _parse_handoff_text,
    _validate_single_line_text,
    _validate_workspace,
    _validate_workspace_layout,
    _verify_archive_subtree,
    _write_handoff_archive,
    iter_project_dirs,
    owner_repo_slug,
    parse_handoff,
    parse_tasks,
    project_repository,
    project_slug,
    repository_url,
    require_directory,
    require_file,
    template,
    validate_iso_date,
    workspace_summary,
    write_idempotent_output,
    write_verified_text,
)


def review_handoff(root, slug, number, repository=None, question=None):
    project_slug(slug)
    if number < 1:
        raise ValueError("Use a positive pull request number.")
    clean_question = _validate_single_line_text(question, "--question", required=False) if question is not None else ""
    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    if repository is not None:
        owner_repo = owner_repo_slug(repository)
    else:
        url = repository_url(project)
        owner_repo = url[len("https://github.com/"):]
    report = integrations.pull_request_report(owner_repo, number)
    pr_url = report.get("url") or f"https://github.com/{owner_repo}/pull/{number}"
    head = report["headRefOid"]
    state = report.get("state", "UNKNOWN")
    draft_label = "draft" if report.get("isDraft") else "ready"
    open_items = []
    if report["checksReported"]:
        parts = []
        for label in report.get("failingChecks", ()):
            parts.append(label)
            open_items.append(f"CI blocker: {label}.")
        for label in report.get("pendingChecks", ()):
            parts.append(label)
            open_items.append(f"CI pending: {label}.")
        for label in report.get("passingChecks", ()):
            parts.append(label)
        check_summary = ", ".join(parts) if parts else "checks reported"
    else:
        check_summary = "no CI checks reported (unverified)"
    if clean_question:
        open_items.append(clean_question)
    if not report["checksReported"]:
        open_items.append("Unverified: no CI checks reported on this PR head.")
    blockers_text = " ".join(open_items) if open_items else "None."
    today = datetime.date.today().isoformat()
    content = (
        "# Latest handoff\n\n"
        f"- Date: {today}\n"
        f"- Last verified result: PR #{number} ({pr_url}) at head `{head}` ({state}, {draft_label}).\n"
        f"- Evidence: Verified via `pr-status {owner_repo} {number}`; CI checks: {check_summary}.\n"
        f"- Decisions: Recorded review handoff for `{owner_repo}` PR #{number}.\n"
        f"- Open questions or blockers: {blockers_text}\n"
        f"- Next action: Review PR #{number} at commit `{head}`.\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    handoff_file = project / "HANDOFF.md"
    require_file(handoff_file)
    existing_content = handoff_file.read_text(encoding="utf-8")
    existing_fields = _parse_handoff_text(existing_content)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_review = existing_content == content
    if prior_valid_date is not None:
        same_review = existing_content == content.replace(
            f"- Date: {today}\n", f"- Date: {prior_valid_date}\n", 1
        )
    archived_path = None
    if not same_review:
        has_meaningful_handoff = (
            bool(existing_fields["Last verified result"])
            or any(existing_fields[k] for k in HANDOFF_KEYS if k != "Date")
            or existing_content.strip() != template("HANDOFF.md").strip()
        )
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(
                root, slug, existing_content, existing_fields
            )
        write_verified_text(handoff_file, content, overwrite=True)
    return {
        "handoff": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "repository": owner_repo,
        "number": number,
        "headRefOid": head,
        "checksReported": report["checksReported"],
        "checksState": report.get("checksState", "no_checks"),
    }


def render_report_markdown(report_data):
    lines = [
        f"# Workspace status report ({report_data['date']})",
        "",
        "## Verified",
    ]
    for item in report_data["verified"]:
        lines.append(f"- {item}")
    lines.extend(["", "## Unverified or blocked"])
    if report_data["unverified"]:
        for item in report_data["unverified"]:
            lines.append(f"- {item}")
    else:
        lines.append("- None.")
    lines.extend(["", "## Projects"])
    for proj in report_data["projects"]:
        counts = proj["taskCounts"]
        last = (proj["handoff"]["Last verified result"] or "pending").splitlines()[0]
        next_step = (proj["handoff"]["Next action"] or "none").splitlines()[0]
        lines.append(
            f"- `{proj['slug']}`: open={counts['open']}, in_progress={counts['in_progress']}, "
            f"in_review={counts['in_review']}, done={counts['done']} | "
            f"last: {last} | next: {next_step}"
        )
    rollup = report_data.get("milestoneRollup")
    if rollup is not None:
        lines.extend([
            "",
            "## Milestones and dependencies",
            "",
            "| Milestone | Status | Projects | Blocked | Open tasks | Done tasks |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for item in rollup["milestones"]:
            lines.append(
                f"| `{item['milestone']}` | {item['status']} | {item['projectCount']} | "
                f"{item['blockedProjects']} | {item['openTasks']} | {item['doneTasks']} |"
            )
        for item in rollup["milestones"]:
            for proj in item["projects"]:
                notes = []
                if proj["dependsOn"]:
                    notes.append("depends on " + ", ".join(f"`{dep}`" for dep in proj["dependsOn"]))
                if proj["blockedBy"]:
                    notes.append("blocked by " + ", ".join(f"`{dep}`" for dep in proj["blockedBy"]))
                if proj["missingDependencies"]:
                    notes.append("missing " + ", ".join(f"`{dep}`" for dep in proj["missingDependencies"]))
                if proj["inCycle"]:
                    notes.append("in dependency cycle")
                if notes:
                    lines.append(
                        f"- `{proj['slug']}` (`{item['milestone']}`, {proj['state']}): {'; '.join(notes)}"
                    )
        for cyc in rollup["dependencyCycles"]:
            lines.append(f"- Cycle: `{' -> '.join(cyc)}`")
    if report_data["pullRequestQueue"] is not None:
        lines.extend(["", "## Pull request queue"])
        for entry in report_data["pullRequestQueue"]["repositories"]:
            repo = entry["repository"]
            if not entry["ok"]:
                lines.append(f"- `{repo}`: ERROR — {entry['error']}")
            elif not entry["pullRequests"]:
                lines.append(f"- `{repo}`: 0 open pull requests")
            else:
                for pr in entry["pullRequests"]:
                    checks_state = pr.get("checksState") or (
                        "passing" if pr.get("checksReported") else "no_checks"
                    )
                    if checks_state == "failing":
                        details = ", ".join(pr.get("failingChecks") or ("FAILURE",))
                        checks = f"CI failing — blocker: {details}"
                    elif checks_state == "pending":
                        details = ", ".join(pr.get("pendingChecks") or ("PENDING",))
                        checks = f"CI pending: {details}"
                    elif checks_state == "passing":
                        details = ", ".join(pr.get("passingChecks") or ("SUCCESS",))
                        checks = f"CI passing: {details}"
                    else:
                        checks = "no CI checks reported"
                    lines.append(f"- `{repo}` #{pr['number']} (`{pr['headRefOid']}`): {pr.get('title', '').strip()} ({checks})")
    return "\n".join(lines) + "\n"


def scheduled_report(
    root,
    include_github=False,
    write_inbox=False,
    output_path=None,
    date_str=None,
    *,
    projects=None,
    scope_path=None,
    milestone=None,
):
    if (projects is not None) != (scope_path is not None):
        raise ValueError("Pass --project and --scope together when scoping a report.")
    if milestone is not None and scope_path is None:
        raise ValueError("--milestone requires --project and --scope.")
    report_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    milestone_rollup = None
    selected_slugs = None
    scope = None
    if scope_path is not None:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        scope = workspace_ops.read_project_scope(scope_path, root=root)
        milestone_rollup = workspace_ops.build_milestone_rollup(
            root,
            projects=projects,
            scope=scope,
            milestone_filter=milestone,
        )
        for authorized_slug in dict.fromkeys(projects):
            proj_dir = root / "10 Projects" / authorized_slug
            for name in PROJECT_FILES:
                require_file(proj_dir / name)
            project_repository(proj_dir)
            deploy.read_deploy_record(proj_dir)
        selected_slugs = {
            proj["slug"]
            for m in milestone_rollup["milestones"]
            for proj in m["projects"]
        }
    is_scoped = milestone_rollup is not None
    summary = workspace_summary(root, selected_slugs=selected_slugs)
    if is_scoped:
        for proj in summary["projects"]:
            slug = proj["slug"]
            proj["handoff"] = {
                key: status_cards.shareable_text(val) for key, val in proj["handoff"].items()
            }
            proj["openTasks"] = [
                {key: status_cards.shareable_text(val) for key, val in item.items()}
                for item in proj["openTasks"]
            ]
            deploy_info = proj.get("deploy")
            if deploy_info and deploy_info.get("configured"):
                approved_preview = (
                    scope[slug].get("previewUrl")
                    if isinstance(scope.get(slug), dict)
                    else None
                )
                for stage_name in ("preview", "production"):
                    stage = deploy_info.get(stage_name)
                    if stage is None:
                        continue
                    stage["targetDir"] = None
                    stage["hasUrl"] = bool(stage.get("url"))
                    if not (stage_name == "preview" and approved_preview and stage.get("url") == approved_preview):
                        stage["url"] = None
        verified = [f"Scoped workspace report verified ({summary['projectCount']} project(s))."]
    else:
        verified = [f"Workspace layout valid ({summary['projectCount']} project(s))."]
    unverified = []
    if milestone_rollup is not None:
        for cyc in milestone_rollup["dependencyCycles"]:
            unverified.append(f"Blocker: dependency cycle detected (`{' -> '.join(cyc)}`).")
        for entry in milestone_rollup["missingDependencies"]:
            unverified.append(
                f"Project `{entry['project']}` depends on a project `{entry['missingDependency']}`."
            )
        for m in milestone_rollup["milestones"]:
            for proj_rollup in m["projects"]:
                if proj_rollup["blockedBy"]:
                    deps_fmt = ", ".join(f"`{dep}`" for dep in proj_rollup["blockedBy"])
                    unverified.append(
                        f"Project `{proj_rollup['slug']}` is blocked by incomplete upstream dependency ({deps_fmt})."
                    )
        if not milestone_rollup["dependencyCycles"] and not milestone_rollup["missingDependencies"]:
            verified.append(
                f"Cross-project dependency graph verified ({len(milestone_rollup['milestones'])} milestone(s), "
                "0 cycles, 0 missing dependencies)."
            )
    linked_repos = {}
    for proj in summary["projects"]:
        slug = proj["slug"]
        if proj["handoff"]["Last verified result"]:
            first_line = proj["handoff"]["Last verified result"].splitlines()[0]
            verified.append(f"Project `{slug}` handoff recorded: {first_line}")
        else:
            unverified.append(f"Project `{slug}` has no verified result recorded in HANDOFF.md.")
        if proj["repository"]:
            repo = proj["repository"][len("https://github.com/"):]
            linked_repos.setdefault(repo, []).append(slug)
            if proj["checkout"]["status"] == "verified":
                verified.append(f"Project `{slug}` local Git checkout verified.")
            elif proj["checkout"]["status"] == "not_checked":
                unverified.append(f"Project `{slug}` local checkout was not inspected.")
            elif proj["checkout"]["status"] == "invalid":
                unverified.append(f"Project `{slug}` recorded Git checkout failed verification.")
            else:
                unverified.append(f"Project `{slug}` has no machine-local Git checkout registered.")
        deploy_info = proj.get("deploy")
        if deploy_info and deploy_info.get("configured"):
            if deploy_info.get("pendingHandoff"):
                unverified.append(
                    f"Project `{slug}` has an interrupted {deploy_info['pendingHandoff']} deploy handoff pending recovery."
                )
            for stage_name in ("preview", "production"):
                stage = deploy_info.get(stage_name)
                if stage is None:
                    continue
                short = stage["buildDigest"][:12]
                if stage["localStatus"] == "verified":
                    verified.append(f"Project `{slug}` local {stage_name} deploy verified (`{short}`).")
                elif stage["localStatus"] == "not_checked":
                    unverified.append(f"Project `{slug}` local {stage_name} deployment was not inspected.")
                elif stage["localStatus"] in ("drifted", "invalid"):
                    unverified.append(
                        f"Project `{slug}` local {stage_name} deploy target failed verification ({stage['localStatus']})."
                    )
                has_stage_url = bool(stage.get("hasUrl") if is_scoped else stage.get("url"))
                if has_stage_url:
                    url_label = f"{stage['url']}, `{short}`" if stage.get("url") else f"`{short}`"
                    if stage["urlVerified"]:
                        verified.append(f"Project `{slug}` {stage_name} URL verification recorded on {stage['date']} ({url_label}); not fetched by this report.")
                    else:
                        msg_url = f" ({stage['url']})" if stage.get("url") else ""
                        unverified.append(f"Project `{slug}` {stage_name} URL{msg_url} was not fetched/verified.")
                stage.pop("hasUrl", None)
            preview = deploy_info.get("preview")
            prod = deploy_info.get("production")
            if preview is not None and prod is None:
                unverified.append(
                    f"Project `{slug}` preview `{preview['buildDigest'][:12]}` is recorded but not yet promoted to production."
                )
            elif preview is not None and prod is not None:
                if deploy_info.get("inSync"):
                    verified.append(f"Project `{slug}` preview and production digests match (`{prod['buildDigest'][:12]}`).")
                elif deploy_info["recordedDigestsMatch"]:
                    unverified.append(
                        f"Project `{slug}` has matching recorded digests but current preview-production parity "
                        "could not be verified."
                    )
                else:
                    unverified.append(
                        f"Project `{slug}` preview `{preview['buildDigest'][:12]}` differs from production "
                        f"`{prod['buildDigest'][:12]}` (promotion pending)."
                    )
    queue_data = None
    if linked_repos:
        if include_github:
            queue_data = integrations.pull_request_queue(linked_repos)
            for entry in queue_data["repositories"]:
                repo = entry["repository"]
                if not entry["ok"]:
                    unverified.append(f"GitHub queue for `{repo}` failed: {entry['error']}")
                else:
                    verified.append(
                        f"GitHub queue for `{repo}` read ({len(entry['pullRequests'])} open PR(s))."
                    )
                    for pr in entry["pullRequests"]:
                        if is_scoped:
                            pr["title"] = status_cards.shareable_text(pr.get("title", ""))
                            # Raw check-run metadata can include machine-specific paths and URLs.
                            pr.pop("statusCheckRollup", None)
                            for field in ("failingChecks", "pendingChecks", "passingChecks"):
                                if field in pr:
                                    pr[field] = [status_cards.shareable_text(label) for label in pr[field]]
                        pr_ref = f"`{repo}` PR #{pr['number']} (`{pr['headRefOid']}`)"
                        checks_state = pr.get("checksState") or (
                            "passing" if pr.get("checksReported") else "no_checks"
                        )
                        if checks_state == "failing":
                            details = ", ".join(pr.get("failingChecks") or ("FAILURE",))
                            unverified.append(
                                f"Blocker: {pr_ref} has failing CI checks ({details})."
                            )
                        elif checks_state == "pending":
                            details = ", ".join(pr.get("pendingChecks") or ("PENDING",))
                            unverified.append(
                                f"{pr_ref} has pending CI checks ({details})."
                            )
                        elif checks_state == "passing":
                            details = ", ".join(pr.get("passingChecks") or ("SUCCESS",))
                            verified.append(
                                f"{pr_ref} passed CI checks ({details})."
                            )
                        else:
                            unverified.append(
                                f"{pr_ref} has no CI checks reported."
                            )
        else:
            unverified.append("Remote GitHub PR status was not queried (pass --include-github to opt in).")
    report_data = {
        "date": report_date,
        "workspace": None if is_scoped else summary["workspace"],
        "activeProject": summary["activeProject"],
        "projectCount": summary["projectCount"],
        "taskTotals": summary["taskTotals"],
        "verified": verified,
        "unverified": unverified,
        "projects": summary["projects"],
        "milestoneRollup": milestone_rollup,
        "pullRequestQueue": queue_data,
        "writtenFiles": [],
    }
    markdown = render_report_markdown(report_data)
    targets = []
    if write_inbox:
        inbox_target = root / "00 Inbox" / f"status-report-{report_date}.md"
        targets.append((inbox_target, f"00 Inbox/status-report-{report_date}.md" if is_scoped else str(inbox_target)))
    if output_path is not None:
        targets.append((output_path, output_path.name if is_scoped else str(output_path)))
    for target, reported_path in targets:
        if is_scoped:
            workspace_ops._check_path_ancestors(target)
        updated = write_idempotent_output(target, markdown)
        report_data["writtenFiles"].append({"path": reported_path, "updated": updated})
    return report_data, markdown
