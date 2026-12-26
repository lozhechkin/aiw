"""Voice handoff lookup/recording, review-handoff, and scheduled report operations for AIWA CLI."""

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


def _handoff_matches_voice_id(fields, session_id):
    result = fields.get("Last verified result", "")
    for prefix in (
        f"Recorded voice session handoff `{session_id}`",
        f"Voice handoff `{session_id}`",
    ):
        if result in (prefix, f"{prefix}.", f"{prefix}:") or result.startswith(
            (f"{prefix} ", f"{prefix}: ", f"{prefix}. ")
        ):
            return True
    return False


def _scan_slug_voice_archive(root, slug, session_id):
    archive_dir = root / "90 Archive" / slug
    if not archive_dir.exists() and not archive_dir.is_symlink():
        return [], [], False
    _verify_archive_subtree(archive_dir)
    archived_projects = []
    for _, _, entry in _collect_project_archive_snapshots(root, slug, verified=True):
        for name in PROJECT_FILES:
            require_file(entry / name)
        project_repository(entry, expected_slug=slug)
        deploy.read_deploy_record(entry, expected_slug=slug)
        archived_projects.append(entry)

    standalone_handoffs = []
    handoff_candidates = _collect_handoff_archives(root, slug, verified=True)
    has_handoff_archive = bool(handoff_candidates)
    for _, _, entry in handoff_candidates:
        fields = _parse_handoff_text(entry.read_text(encoding="utf-8"))
        if _handoff_matches_voice_id(fields, session_id):
            standalone_handoffs.append((entry, fields))
    if len(standalone_handoffs) > 1:
        base_fields = standalone_handoffs[0][1]
        for _, other_fields in standalone_handoffs[1:]:
            for key in HANDOFF_KEYS:
                if key != "Date" and other_fields[key] != base_fields[key]:
                    raise ValueError(
                        f"Conflicting archived handoffs exist for voice session ID: {session_id}"
                    )
    return archived_projects, standalone_handoffs, bool(archived_projects or has_handoff_archive)


def _lookup_project_voice_handoff(root, slug, session_id, *, validate_active=False):
    project_slug(slug)
    active_dir = root / "10 Projects" / slug
    has_active = active_dir.exists() or active_dir.is_symlink()
    if has_active:
        require_directory(active_dir)
        for name in PROJECT_FILES:
            require_file(active_dir / name)
        if validate_active:
            project_repository(active_dir)
            deploy.read_deploy_record(active_dir)

    archived_projects, standalone_handoffs, has_archive = _scan_slug_voice_archive(
        root, slug, session_id
    )
    if not has_active and not has_archive:
        return None, False

    snapshots = []
    if has_active:
        snapshots.append((False, active_dir))
    for proj_dir in archived_projects:
        snapshots.append((True, proj_dir))

    task_prefix = f"Voice handoff `{session_id}`:"
    snap_records = []
    for is_archived_proj, snap_dir in snapshots:
        items, _ = parse_tasks(snap_dir / "TASKS.md")
        matching_items = [item for item in items if item["task"].startswith(task_prefix)]
        if len(matching_items) > 1:
            raise ValueError(f"Duplicate task rows exist for voice session ID: {session_id}")
        h_fields = parse_handoff(snap_dir / "HANDOFF.md")
        snap_handoff = h_fields if _handoff_matches_voice_id(h_fields, session_id) else None
        snap_records.append(
            (is_archived_proj, snap_dir, matching_items[0] if matching_items else None, snap_handoff)
        )

    task_snaps = [rec for rec in snap_records if rec[2] is not None]
    handoff_snaps = [rec for rec in snap_records if rec[3] is not None]
    if len(task_snaps) > 1:
        raise ValueError(f"Duplicate voice session records exist in project {slug}: {session_id}")
    if len(handoff_snaps) > 1:
        raise ValueError(f"Duplicate voice session handoffs exist in project {slug}: {session_id}")
    if not task_snaps:
        if handoff_snaps or standalone_handoffs:
            raise ValueError(
                f"Incomplete voice handoff record for {session_id} in project {slug}: missing task row."
            )
        return None, True

    is_archived_proj, snap_dir, task_item, snap_handoff = task_snaps[0]
    if handoff_snaps and handoff_snaps[0][1] != snap_dir:
        raise ValueError(
            f"Mismatched voice session snapshot records in project {slug}: {session_id}"
        )
    if snap_handoff is not None:
        handoff_path = snap_dir / "HANDOFF.md"
        handoff_fields = snap_handoff
        location = "archived_project" if is_archived_proj else "active"
        archived_handoff_path = standalone_handoffs[-1][0] if standalone_handoffs else (
            handoff_path if is_archived_proj else None
        )
        for _, st_fields in standalone_handoffs:
            for key in HANDOFF_KEYS:
                if key != "Date" and st_fields[key] != handoff_fields[key]:
                    raise ValueError(
                        f"Conflicting archived handoff exists for voice session ID: {session_id}"
                    )
    else:
        if not standalone_handoffs:
            raise ValueError(
                f"Incomplete voice handoff record for {session_id} in project {slug}: missing handoff record."
            )
        handoff_path, handoff_fields = standalone_handoffs[-1]
        archived_handoff_path = handoff_path
        location = "archived_project" if is_archived_proj else "archived_handoff"

    task_decision = task_item["task"][len(task_prefix):].strip()
    if not task_decision or task_decision != handoff_fields["Decisions"]:
        raise ValueError(
            f"Conflicting decision between TASKS.md and handoff for voice session ID {session_id} in project {slug}."
        )

    return (
        {
            "sessionId": session_id,
            "found": True,
            "project": slug,
            "location": location,
            "archived": location != "active",
            "projectArchived": is_archived_proj,
            "date": handoff_fields["Date"] or None,
            "status": task_item["status"],
            "owner": task_item["owner"],
            "decision": handoff_fields["Decisions"],
            "nextAction": task_item["nextAction"],
            "handoffNextAction": handoff_fields["Next action"],
            "blocker": handoff_fields["Open questions or blockers"],
            "evidence": handoff_fields["Evidence"],
            "result": handoff_fields["Last verified result"],
            "tasksFile": (snap_dir / "TASKS.md").relative_to(root).as_posix(),
            "handoffFile": handoff_path.relative_to(root).as_posix(),
            "archivedHandoff": (
                archived_handoff_path.relative_to(root).as_posix()
                if archived_handoff_path is not None
                else None
            ),
        },
        True,
    )


def voice_lookup(root, session_id, slug=None, projects=None):
    root = Path(root)
    if not isinstance(session_id, str) or not VOICE_SESSION_ID.fullmatch(session_id):
        raise ValueError(
            "Use a durable voice session ID (3-80 ASCII letters, digits, '.', '_', ':', or '-')."
        )
    scoped = slug is not None or projects is not None
    if scoped:
        _validate_workspace_layout(root)
        raw_slugs = []
        if slug is not None:
            raw_slugs.append(slug)
        if projects is not None:
            raw_slugs.extend(projects)
        selected_slugs = []
        seen = set()
        for raw in raw_slugs:
            validated = project_slug(raw)
            if validated not in seen:
                seen.add(validated)
                selected_slugs.append(validated)
        if not selected_slugs:
            raise ValueError("Specify at least one project slug with --project.")
        validate_active = True
    else:
        _validate_workspace(root)
        slug_set = {proj.name for proj in iter_project_dirs(root)}
        archive_root = root / "90 Archive"
        for entry in sorted(archive_root.iterdir()):
            if entry.is_symlink():
                raise ValueError(f"Archive path cannot use a symlink: {entry}")
            if entry.is_dir():
                require_directory(entry)
                if SLUG.fullmatch(entry.name):
                    slug_set.add(entry.name)
            else:
                require_file(entry)
        selected_slugs = sorted(slug_set)
        validate_active = False

    matches = []
    for candidate_slug in selected_slugs:
        record, exists = _lookup_project_voice_handoff(
            root, candidate_slug, session_id, validate_active=validate_active
        )
        if scoped and not exists:
            raise ValueError(f"Project does not exist in active projects or archive: {candidate_slug}")
        if record is not None:
            matches.append(record)

    if len(matches) > 1:
        found_projects = ", ".join(item["project"] for item in matches)
        raise ValueError(
            f"Ambiguous voice session ID {session_id}: found records in multiple projects ({found_projects}); pass --project <slug>."
        )
    if len(matches) == 1:
        return matches[0]
    return {
        "sessionId": session_id,
        "found": False,
        "project": None,
        "location": None,
        "archived": False,
        "projectArchived": False,
        "date": None,
        "status": None,
        "owner": None,
        "decision": None,
        "nextAction": None,
        "handoffNextAction": None,
        "blocker": None,
        "evidence": None,
        "result": None,
        "tasksFile": None,
        "handoffFile": None,
        "archivedHandoff": None,
    }


def format_voice_lookup_text(data):
    if not data["found"]:
        return f"Voice handoff not found: {data['sessionId']}"
    lines = [
        f"Voice handoff {data['sessionId']} ({data['project']}, {data['location']}):",
        f"- Date: {data['date'] or 'unknown'}",
        f"- Status: {data['status']}",
        f"- Owner: {data['owner']}",
        f"- Decision: {data['decision']}",
        f"- Next action: {data['nextAction']}",
    ]
    if data["handoffNextAction"] != data["nextAction"]:
        lines.append(f"- Recorded next action: {data['handoffNextAction']}")
    lines.extend(
        [
            f"- Blocker: {data['blocker']}",
            f"- Tasks file: {data['tasksFile']}",
            f"- Handoff file: {data['handoffFile']}",
        ]
    )
    return "\n".join(lines)


def voice_handoff(
    root,
    slug,
    session_id,
    decision,
    next_action,
    date_str=None,
    owner="AIWA / Owner",
    status="Done",
    blocker="None.",
    evidence=None,
):
    project_slug(slug)
    if not isinstance(session_id, str) or not VOICE_SESSION_ID.fullmatch(session_id):
        raise ValueError(
            "Use a durable voice session ID (3-80 ASCII letters, digits, '.', '_', ':', or '-')."
        )
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_owner = _validate_single_line_text(owner, "--owner")
    clean_status = _validate_single_line_text(status, "--status")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    clean_evidence = (
        _validate_single_line_text(evidence, "--evidence")
        if evidence is not None
        else f"ID `{session_id}` verified in `TASKS.md` and `HANDOFF.md`"
    )
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    _validate_workspace(root)
    project = root / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    tasks_file = project / "TASKS.md"
    handoff_file = project / "HANDOFF.md"
    require_file(tasks_file)
    require_file(handoff_file)

    expected_task = f"Voice handoff `{session_id}`: {clean_decision}"
    expected_item = {
        "task": expected_task,
        "owner": clean_owner,
        "evidence": clean_evidence,
        "status": clean_status,
        "nextAction": clean_next_action,
    }
    row_line = (
        f"| {_escape_markdown_table_cell(expected_task)} "
        f"| {_escape_markdown_table_cell(clean_owner)} "
        f"| {_escape_markdown_table_cell(clean_evidence)} "
        f"| {_escape_markdown_table_cell(clean_status)} "
        f"| {_escape_markdown_table_cell(clean_next_action)} |"
    )
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: Recorded voice session handoff `{session_id}`.\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )

    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_tasks_text = handle.read()
    existing_items, _ = markdown_docs.parse_tasks_text(existing_tasks_text)
    id_token = f"`{session_id}`"
    task_prefix = f"Voice handoff {id_token}:"
    matching_items = [item for item in existing_items if item["task"].startswith(task_prefix)]
    if len(matching_items) > 1:
        raise ValueError(f"Duplicate task rows already exist for voice session ID: {session_id}")
    if len(matching_items) == 1 and matching_items[0] != expected_item:
        raise ValueError(f"Conflicting task row already exists for voice session ID: {session_id}")

    with handoff_file.open(encoding="utf-8", newline="") as handle:
        raw_existing_handoff = handle.read()
    existing_handoff_text = raw_existing_handoff.replace("\r\n", "\n").replace("\r", "\n")
    existing_fields = _parse_handoff_text(existing_handoff_text)
    expected_fields = _parse_handoff_text(handoff_content)
    expected_result = expected_fields["Last verified result"]
    current_matches = existing_fields["Last verified result"] == expected_result

    archived_projects, standalone_handoffs, _ = _scan_slug_voice_archive(root, slug, session_id)
    archived_proj_matches = []
    for proj_dir in archived_projects:
        proj_items, _ = parse_tasks(proj_dir / "TASKS.md")
        proj_matching = [item for item in proj_items if item["task"].startswith(task_prefix)]
        if len(proj_matching) > 1:
            raise ValueError(f"Duplicate task rows already exist for voice session ID: {session_id}")
        proj_h_fields = parse_handoff(proj_dir / "HANDOFF.md")
        proj_h_match = proj_h_fields if _handoff_matches_voice_id(proj_h_fields, session_id) else None
        if proj_matching or proj_h_match is not None:
            archived_proj_matches.append((proj_dir, proj_matching, proj_h_match))

    if archived_proj_matches:
        if len(archived_proj_matches) > 1 or matching_items or current_matches:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        proj_dir, proj_matching, proj_h_match = archived_proj_matches[0]
        if len(proj_matching) != 1 or proj_matching[0] != expected_item:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        candidate_handoffs = []
        if proj_h_match is not None:
            candidate_handoffs.append((proj_dir / "HANDOFF.md", proj_h_match))
        candidate_handoffs.extend(standalone_handoffs)
        if not candidate_handoffs:
            raise ValueError(
                f"Conflicting archived project record already exists for voice session ID: {session_id}"
            )
        arch_h_path, arch_h_fields = candidate_handoffs[0]
        for _, cand_fields in candidate_handoffs:
            for key in HANDOFF_KEYS:
                if key == "Date" and date_str is None:
                    continue
                if cand_fields[key] != expected_fields[key]:
                    raise ValueError(
                        f"Conflicting archived project record already exists for voice session ID: {session_id}"
                    )
        return {
            "sessionId": session_id,
            "project": slug,
            "date": arch_h_fields["Date"],
            "updated": False,
            "tasksUpdated": False,
            "handoffUpdated": False,
            "archivedHandoff": str(standalone_handoffs[-1][0] if standalone_handoffs else arch_h_path),
            "tasksFile": str(proj_dir / "TASKS.md"),
            "handoffFile": str(arch_h_path),
        }

    archived_path = None
    recorded_fields = existing_fields if current_matches else None
    if current_matches:
        for _, archived_fields in standalone_handoffs:
            for key in HANDOFF_KEYS:
                if key == "Date" and date_str is None:
                    continue
                if archived_fields[key] != expected_fields[key]:
                    raise ValueError(f"Conflicting archived handoff already exists for voice session ID: {session_id}")
    if not current_matches and standalone_handoffs:
        archived_path, recorded_fields = standalone_handoffs[-1]
    if recorded_fields is not None:
        for key in HANDOFF_KEYS:
            if key == "Date" and date_str is None:
                continue
            if recorded_fields[key] != expected_fields[key]:
                source = "archived handoff" if archived_path else "handoff"
                raise ValueError(f"Conflicting {source} already exists for voice session ID: {session_id}")

    # Validate TASKS.md insert target before archiving or mutating either file.
    updated_tasks_text = None
    if not matching_items:
        updated_tasks_text = _insert_task_table_row(existing_tasks_text, row_line)

    if recorded_fields is None:
        has_meaningful_handoff = _has_meaningful_handoff(existing_handoff_text, existing_fields)
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(
                root, slug, raw_existing_handoff, existing_fields, newline=""
            )

    tasks_updated = False
    if updated_tasks_text is not None:
        write_verified_text(tasks_file, updated_tasks_text, overwrite=True, newline="")
        tasks_updated = True

    handoff_updated = False
    if recorded_fields is None:
        write_verified_text(handoff_file, handoff_content, overwrite=True)
        handoff_updated = True

    return {
        "sessionId": session_id,
        "project": slug,
        "date": recorded_fields["Date"] if recorded_fields else chosen_date,
        "updated": tasks_updated or handoff_updated,
        "tasksUpdated": tasks_updated,
        "handoffUpdated": handoff_updated,
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "tasksFile": str(tasks_file),
        "handoffFile": str(handoff_file),
    }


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


