"""Session handoff, handoff-log, task CLI, close, and upgrade operations for AIWA CLI."""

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
    _check_archive_dir_ready,
    _check_no_symlink_ancestors,
    _collect_handoff_archives,
    _collect_project_archive_snapshots,
    _format_task_row,
    _insert_task_table_row,
    _inspect_project_snapshot,
    _is_placeholder_task_row,
    _iter_task_rows_with_lines,
    _parse_handoff_text,
    _select_target_project,
    _validate_single_line_text,
    _validate_workspace,
    _validate_workspace_layout,
    _verify_archive_subtree,
    _write_handoff_archive,
    format_project_config,
    iter_project_dirs,
    parse_tasks,
    project_repository,
    project_slug,
    require_directory,
    require_file,
    resolve_target_project,
    template,
    validate_iso_date,
    write_verified_text,
)


def record_handoff(
    root,
    slug,
    result,
    evidence,
    next_action,
    decision="None recorded.",
    blocker="None.",
    date_str=None,
):
    clean_result = _validate_single_line_text(result, "--result")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    target_slug = resolve_target_project(root, slug)
    handoff_file = root / "10 Projects" / target_slug / "HANDOFF.md"
    require_file(handoff_file)
    archive_dir = root / "90 Archive" / target_slug
    if archive_dir.is_symlink() or (archive_dir.exists() and not archive_dir.is_dir()):
        raise ValueError(f"Expected a real directory: {archive_dir}")

    content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: {clean_result}\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    existing_content = handoff_file.read_text(encoding="utf-8")
    existing_fields = _parse_handoff_text(existing_content)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_handoff = existing_content == content
    if date_str is None and prior_valid_date is not None:
        same_handoff = existing_content == content.replace(
            f"- Date: {chosen_date}\n", f"- Date: {prior_valid_date}\n", 1
        )
    if same_handoff:
        return {
            "project": target_slug,
            "date": prior_valid_date if (date_str is None and prior_valid_date is not None) else chosen_date,
            "handoff": str(handoff_file),
            "archivedHandoff": None,
            "updated": False,
        }

    archived_path = None
    has_meaningful_handoff = _has_meaningful_handoff(existing_content, existing_fields)
    if has_meaningful_handoff:
        archived_path, _ = _write_handoff_archive(root, target_slug, existing_content, existing_fields)
    write_verified_text(handoff_file, content, overwrite=True)
    return {
        "project": target_slug,
        "date": chosen_date,
        "handoff": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
        "updated": True,
    }


def _has_meaningful_handoff(text, fields):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return (
        bool(fields["Last verified result"])
        or any(fields[k] for k in HANDOFF_KEYS if k != "Date")
        or normalized.strip() != template("HANDOFF.md").strip()
    )


def handoff_log(
    root,
    slug=None,
    *,
    since=None,
    until=None,
    query=None,
    blockers_only=False,
    include_snapshots=False,
    limit=None,
    shareable=False,
):
    if slug is not None:
        project_slug(slug)
    clean_since = validate_iso_date(since) if since is not None else None
    clean_until = validate_iso_date(until) if until is not None else None
    if clean_since is not None and clean_until is not None and clean_since > clean_until:
        raise ValueError("--since cannot be after --until.")
    clean_query = _validate_single_line_text(query, "--query") if query is not None else None
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("--limit must be a positive integer.")

    root = Path(root)
    _check_no_symlink_ancestors(root, "Workspace root must not pass through a symlink.")
    _validate_workspace_layout(root)

    target_slug = _select_target_project(root, None) if slug is None else slug
    active_dir = root / "10 Projects" / target_slug
    has_active = active_dir.exists() or active_dir.is_symlink()
    if has_active:
        _check_no_symlink_ancestors(active_dir, "Project directory must not pass through a symlink.")
        require_directory(active_dir)
        for name in PROJECT_FILES:
            require_file(active_dir / name)
        project_repository(active_dir, expected_slug=target_slug)
        deploy.read_deploy_record(active_dir, expected_slug=target_slug)

    archive_dir = root / "90 Archive" / target_slug
    archive_verified = False
    if archive_dir.exists() or archive_dir.is_symlink():
        _check_no_symlink_ancestors(archive_dir, "Archive directory must not pass through a symlink.")
        _verify_archive_subtree(archive_dir)
        archive_verified = True

    handoff_archives = _collect_handoff_archives(root, target_slug, verified=archive_verified)
    snapshot_archives = _collect_project_archive_snapshots(root, target_slug, verified=archive_verified)
    if not has_active and not handoff_archives and not snapshot_archives:
        raise ValueError(f"Project does not exist in active projects or archive: {target_slug}")

    def _build_entry(source, file_path, raw_text, *, archive_date=None, sequence=None, snapshot_name=None):
        raw_fields = _parse_handoff_text(raw_text)
        recorded_date = status_cards.parse_handoff_date(raw_fields["Date"])
        effective_date = recorded_date or archive_date
        raw_blocker = raw_fields["Open questions or blockers"]
        has_blocker = raw_blocker.strip().lower() not in workspace_ops.EMPTY_BLOCKERS
        raw_map = {
            "result": raw_fields["Last verified result"],
            "evidence": raw_fields["Evidence"],
            "decisions": raw_fields["Decisions"],
            "blocker": raw_blocker,
            "nextAction": raw_fields["Next action"],
        }
        entry = {
            "source": source,
            "archived": source != "active",
            "file": file_path.relative_to(root).as_posix(),
            "snapshot": snapshot_name,
            "date": effective_date,
            "recordedDate": recorded_date,
            "archiveDate": archive_date,
            "sequence": sequence,
            "hasBlocker": has_blocker,
            "result": status_cards.shareable_text(raw_map["result"]) if shareable else raw_map["result"],
            "evidence": status_cards.shareable_text(raw_map["evidence"]) if shareable else raw_map["evidence"],
            "decisions": status_cards.shareable_text(raw_map["decisions"]) if shareable else raw_map["decisions"],
            "blocker": status_cards.shareable_text(raw_map["blocker"]) if shareable else raw_map["blocker"],
            "nextAction": status_cards.shareable_text(raw_map["nextAction"]) if shareable else raw_map["nextAction"],
        }
        return entry, raw_map

    all_records = []
    active_recorded = False
    if has_active:
        active_handoff = active_dir / "HANDOFF.md"
        active_text = active_handoff.read_text(encoding="utf-8")
        active_fields = _parse_handoff_text(active_text)
        if _has_meaningful_handoff(active_text, active_fields):
            active_recorded = True
            all_records.append(_build_entry("active", active_handoff, active_text))

    archived_records = []
    for arch_date, seq, entry_path in handoff_archives:
        arch_text = entry_path.read_text(encoding="utf-8")
        built = _build_entry("archived_handoff", entry_path, arch_text, archive_date=arch_date, sequence=seq)
        archived_records.append((
            (built[0]["date"] or "", arch_date, 0, seq, entry_path.name),
            built,
        ))

    if include_snapshots:
        for snap_date, snap_seq, snap_dir in snapshot_archives:
            _inspect_project_snapshot(snap_dir, target_slug)
            snap_handoff = snap_dir / "HANDOFF.md"
            snap_text = snap_handoff.read_text(encoding="utf-8")
            snap_fields = _parse_handoff_text(snap_text)
            if _has_meaningful_handoff(snap_text, snap_fields):
                built = _build_entry(
                    "archived_project",
                    snap_handoff,
                    snap_text,
                    archive_date=snap_date,
                    sequence=snap_seq,
                    snapshot_name=snap_dir.name,
                )
                archived_records.append((
                    (built[0]["date"] or "", snap_date, 1, snap_seq, snap_dir.name),
                    built,
                ))

    archived_records.sort(key=lambda item: item[0], reverse=True)
    all_records.extend(record for _, record in archived_records)

    blocker_count = sum(1 for entry, _ in all_records if entry["hasBlocker"])
    query_needle = clean_query.lower() if clean_query is not None else None
    matched = []
    for entry, raw_map in all_records:
        if clean_since is not None and (entry["date"] is None or entry["date"] < clean_since):
            continue
        if clean_until is not None and (entry["date"] is None or entry["date"] > clean_until):
            continue
        if blockers_only and not entry["hasBlocker"]:
            continue
        if query_needle is not None:
            if not any(
                (not shareable or entry[field] == raw_map[field]) and query_needle in entry[field].lower()
                for field in ("result", "evidence", "decisions", "blocker", "nextAction")
            ):
                continue
        matched.append(entry)

    matched_count = len(matched)
    truncated = limit is not None and matched_count > limit
    returned_items = matched[:limit] if limit is not None else matched

    return {
        "project": target_slug,
        "activeExists": has_active,
        "activeRecorded": active_recorded,
        "shareable": bool(shareable),
        "includeSnapshots": bool(include_snapshots),
        "snapshotCount": len(snapshot_archives),
        "totalCount": len(all_records),
        "matchedCount": matched_count,
        "returnedCount": len(returned_items),
        "truncated": truncated,
        "blockerCount": blocker_count,
        "filters": {
            "since": clean_since,
            "until": clean_until,
            "query": (
                status_cards.shareable_text(clean_query)
                if (shareable and clean_query is not None)
                else clean_query
            ),
            "blockersOnly": bool(blockers_only),
            "limit": limit,
        },
        "items": returned_items,
    }


def format_handoff_log_text(data):
    lines = [
        f"Handoff log ({data['project']}): showing {data['returnedCount']} of {data['matchedCount']} matched "
        f"({data['totalCount']} total, blockers={data['blockerCount']})"
    ]
    if not data["items"]:
        lines.append("- None.")
    else:
        for item in data["items"]:
            date_label = item["date"] or "undated"
            result_line = (item["result"] or "pending").splitlines()[0]
            next_line = (item["nextAction"] or "none").splitlines()[0]
            blocker_suffix = (
                f" | blocker={item['blocker'].splitlines()[0]}"
                if item["hasBlocker"] and item["blocker"]
                else ""
            )
            lines.append(
                f"- [{date_label}] ({item['source']}: {item['file']}) {result_line} -> next: {next_line}{blocker_suffix}"
            )
    return "\n".join(lines)


def task_list(
    root,
    slug=None,
    *,
    statuses=None,
    open_only=False,
    owner=None,
    query=None,
    shareable=False,
):
    if slug is not None:
        project_slug(slug)
    if open_only and statuses:
        raise ValueError("Pass either --open-only or --status, not both.")
    normalized_statuses = None
    if statuses:
        normalized_statuses = []
        for raw_status in statuses:
            bucket = markdown_docs.normalize_task_status_filter(raw_status)
            if bucket not in normalized_statuses:
                normalized_statuses.append(bucket)
    clean_owner = _validate_single_line_text(owner, "--owner") if owner is not None else None
    clean_query = _validate_single_line_text(query, "--query") if query is not None else None

    root = Path(root)
    if shareable:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        target_slug = _select_target_project(root, slug)
        project = root / "10 Projects" / target_slug
        workspace_ops._check_path_ancestors(project)
        for name in PROJECT_FILES:
            require_file(project / name)
        project_repository(project)
        deploy.read_deploy_record(project)
    else:
        target_slug = resolve_target_project(root, slug)
        project = root / "10 Projects" / target_slug

    tasks_file = project / "TASKS.md"
    require_file(tasks_file)
    raw_text = tasks_file.read_text(encoding="utf-8")
    if not markdown_docs.has_valid_task_table(raw_text):
        raise ValueError("TASKS.md does not contain a valid task table.")

    rows_with_lines = _iter_task_rows_with_lines(raw_text)
    counts = {bucket: 0 for bucket in markdown_docs.TASK_STATUS_BUCKETS}
    matched_counts = {bucket: 0 for bucket in markdown_docs.TASK_STATUS_BUCKETS}
    seen_tasks = set()
    duplicate_tasks = []
    matched_items = []

    owner_needle = clean_owner.lower() if clean_owner is not None else None
    query_needle = clean_query.lower() if clean_query is not None else None

    for line_idx, raw_item in rows_with_lines:
        bucket = markdown_docs.classify_task_status(raw_item["status"])
        counts[bucket] += 1
        raw_title = raw_item["task"]
        if raw_title in seen_tasks:
            if raw_title not in duplicate_tasks:
                duplicate_tasks.append(raw_title)
        else:
            seen_tasks.add(raw_title)

        entry = {
            "line": line_idx + 1,
            "task": status_cards.shareable_text(raw_title) if shareable else raw_title,
            "owner": status_cards.shareable_text(raw_item["owner"]) if shareable else raw_item["owner"],
            "evidence": status_cards.shareable_text(raw_item["evidence"]) if shareable else raw_item["evidence"],
            "status": status_cards.shareable_text(raw_item["status"]) if shareable else raw_item["status"],
            "statusBucket": bucket,
            "nextAction": status_cards.shareable_text(raw_item["nextAction"]) if shareable else raw_item["nextAction"],
        }
        if open_only and bucket == "done":
            continue
        if normalized_statuses is not None and bucket not in normalized_statuses:
            continue
        if owner_needle is not None:
            searchable_owner = entry["owner"] if (not shareable or entry["owner"] == raw_item["owner"]) else ""
            if owner_needle not in searchable_owner.lower():
                continue
        if query_needle is not None:
            if not any(
                (not shareable or entry[field] == raw_item[field]) and query_needle in entry[field].lower()
                for field in ("task", "evidence", "nextAction")
            ):
                continue
        matched_counts[bucket] += 1
        matched_items.append(entry)

    reported_duplicates = (
        list(dict.fromkeys(status_cards.shareable_text(item) for item in duplicate_tasks))
        if shareable
        else duplicate_tasks
    )

    return {
        "project": target_slug,
        "tasksFile": f"10 Projects/{target_slug}/TASKS.md" if shareable else str(tasks_file),
        "shareable": bool(shareable),
        "totalCount": len(rows_with_lines),
        "matchedCount": len(matched_items),
        "counts": counts,
        "matchedCounts": matched_counts,
        "duplicateTasks": reported_duplicates,
        "filters": {
            "statuses": normalized_statuses,
            "openOnly": bool(open_only),
            "owner": status_cards.shareable_text(clean_owner) if (shareable and clean_owner is not None) else clean_owner,
            "query": status_cards.shareable_text(clean_query) if (shareable and clean_query is not None) else clean_query,
        },
        "items": matched_items,
    }


def format_task_list_text(data):
    counts = data["counts"]
    summary_parts = [
        f"open={counts['open']}",
        f"in_progress={counts['in_progress']}",
        f"in_review={counts['in_review']}",
        f"done={counts['done']}",
    ]
    if counts.get("other", 0):
        summary_parts.append(f"other={counts['other']}")
    lines = [
        f"Tasks ({data['project']}): showing {data['matchedCount']} of {data['totalCount']} "
        f"({' '.join(summary_parts)})"
    ]
    if data["duplicateTasks"]:
        lines.append(f"Warning: duplicate task row(s): {', '.join(data['duplicateTasks'])}")
    if not data["items"]:
        lines.append("- None.")
    else:
        for item in data["items"]:
            lines.append(
                f"- [{item['status']}] {item['task']} (owner: {item['owner']}) -> {item['nextAction']}"
            )
    return "\n".join(lines)


def task_add(root, slug=None, task=None, owner=None, evidence=None, next_action=None, status="Open"):
    if slug is not None:
        project_slug(slug)
    clean_task = _validate_single_line_text(task, "--task")
    clean_owner = _validate_single_line_text(owner, "--owner")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_status = _validate_single_line_text(status, "--status")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    if _is_placeholder_task_row(clean_task, clean_owner, clean_evidence, clean_status):
        raise ValueError("Refusing to add the shipped placeholder Example task row.")

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    require_file(tasks_file)

    expected = {
        "task": clean_task,
        "owner": clean_owner,
        "evidence": clean_evidence,
        "status": clean_status,
        "nextAction": clean_next_action,
    }
    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_text = handle.read()
    if not markdown_docs.has_valid_task_table(existing_text):
        raise ValueError("TASKS.md does not contain a valid task table.")
    existing_rows = _iter_task_rows_with_lines(existing_text)
    matches = [item for _, item in existing_rows if item["task"] == clean_task]
    if len(matches) > 1:
        raise ValueError(f"Duplicate task rows already exist in TASKS.md for task: {clean_task}")
    if len(matches) == 1:
        if matches[0] == expected:
            return {
                "project": target_slug,
                "tasksFile": str(tasks_file),
                "updated": False,
                "item": expected,
            }
        raise ValueError(
            f"Task already exists in TASKS.md with different fields: {clean_task}. "
            "Use task-update to modify it."
        )

    row_line = _format_task_row(clean_task, clean_owner, clean_evidence, clean_status, clean_next_action)
    updated_text = _insert_task_table_row(existing_text, row_line)
    write_verified_text(tasks_file, updated_text, overwrite=True, newline="")
    reloaded, _ = parse_tasks(tasks_file)
    if expected not in reloaded:
        raise ValueError(f"Task readback verification failed in {tasks_file}")
    return {
        "project": target_slug,
        "tasksFile": str(tasks_file),
        "updated": True,
        "item": expected,
    }


def task_update(root, slug=None, task=None, status=None, owner=None, evidence=None, next_action=None):
    if slug is not None:
        project_slug(slug)
    clean_task = _validate_single_line_text(task, "--task")
    if status is None and owner is None and evidence is None and next_action is None:
        raise ValueError("Provide at least one field to update (--status, --owner, --evidence, or --next-action).")
    new_status = _validate_single_line_text(status, "--status") if status is not None else None
    new_owner = _validate_single_line_text(owner, "--owner") if owner is not None else None
    new_evidence = _validate_single_line_text(evidence, "--evidence") if evidence is not None else None
    new_next_action = _validate_single_line_text(next_action, "--next-action") if next_action is not None else None

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    require_file(tasks_file)

    with tasks_file.open(encoding="utf-8", newline="") as handle:
        existing_text = handle.read()
    if not markdown_docs.has_valid_task_table(existing_text):
        raise ValueError("TASKS.md does not contain a valid task table.")
    existing_rows = _iter_task_rows_with_lines(existing_text)
    matches = [(line_idx, item) for line_idx, item in existing_rows if item["task"] == clean_task]
    if not matches:
        raise ValueError(f"Task not found in TASKS.md: {clean_task}")
    if len(matches) > 1:
        raise ValueError(f"Multiple rows match task in TASKS.md: {clean_task}")

    line_idx, current = matches[0]
    updated_item = {
        "task": current["task"],
        "owner": new_owner if new_owner is not None else current["owner"],
        "evidence": new_evidence if new_evidence is not None else current["evidence"],
        "status": new_status if new_status is not None else current["status"],
        "nextAction": new_next_action if new_next_action is not None else current["nextAction"],
    }
    if _is_placeholder_task_row(
        updated_item["task"], updated_item["owner"], updated_item["evidence"], updated_item["status"]
    ):
        raise ValueError("Refusing to convert a task into the shipped placeholder Example row.")
    if updated_item == current:
        return {
            "project": target_slug,
            "tasksFile": str(tasks_file),
            "updated": False,
            "item": updated_item,
        }

    lines = existing_text.splitlines(keepends=True)
    old_line = existing_text.splitlines()[line_idx]
    ending = lines[line_idx][len(old_line):]
    indent = old_line[:len(old_line) - len(old_line.lstrip(" "))]
    lines[line_idx] = indent + _format_task_row(
        updated_item["task"],
        updated_item["owner"],
        updated_item["evidence"],
        updated_item["status"],
        updated_item["nextAction"],
    )
    lines[line_idx] += ending
    updated_text = "".join(lines)
    write_verified_text(tasks_file, updated_text, overwrite=True, newline="")
    reloaded, _ = parse_tasks(tasks_file)
    if updated_item not in reloaded:
        raise ValueError(f"Task readback verification failed in {tasks_file}")
    return {
        "project": target_slug,
        "tasksFile": str(tasks_file),
        "updated": True,
        "item": updated_item,
    }


def close_session(
    root,
    slug,
    result,
    evidence,
    next_action,
    decision="None recorded.",
    blocker="None.",
    task=None,
    task_status=None,
    task_owner=None,
    task_evidence=None,
    task_next_action=None,
    date_str=None,
):
    if task is None and any(
        val is not None for val in (task_status, task_owner, task_evidence, task_next_action)
    ):
        raise ValueError("--task-status, --task-owner, --task-evidence, and --task-next-action require --task.")
    clean_result = _validate_single_line_text(result, "--result")
    clean_evidence = _validate_single_line_text(evidence, "--evidence")
    clean_next_action = _validate_single_line_text(next_action, "--next-action")
    clean_decision = _validate_single_line_text(decision, "--decision")
    clean_blocker = _validate_single_line_text(blocker, "--blocker")
    clean_task = _validate_single_line_text(task, "--task") if task is not None else None
    clean_task_status = _validate_single_line_text(task_status, "--task-status") if task_status is not None else None
    clean_task_owner = _validate_single_line_text(task_owner, "--task-owner") if task_owner is not None else None
    clean_task_evidence = (
        _validate_single_line_text(task_evidence, "--task-evidence") if task_evidence is not None else None
    )
    clean_task_next = (
        _validate_single_line_text(task_next_action, "--task-next-action") if task_next_action is not None else None
    )
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()

    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    tasks_file = project / "TASKS.md"
    handoff_file = project / "HANDOFF.md"
    require_file(tasks_file)
    require_file(handoff_file)
    _check_archive_dir_ready(root, target_slug)

    # Plan TASKS.md mutation before archiving or mutating either file
    updated_tasks_text = None
    expected_task_item = None
    if clean_task is not None:
        with tasks_file.open(encoding="utf-8", newline="") as handle:
            existing_tasks_text = handle.read()
        existing_rows = _iter_task_rows_with_lines(existing_tasks_text)
        matches = [(line_idx, item) for line_idx, item in existing_rows if item["task"] == clean_task]
        if len(matches) > 1:
            raise ValueError(f"Multiple rows match task in TASKS.md: {clean_task}")
        if matches:
            line_idx, current = matches[0]
            expected_task_item = {
                "task": current["task"],
                "owner": clean_task_owner if clean_task_owner is not None else current["owner"],
                "evidence": clean_task_evidence if clean_task_evidence is not None else clean_evidence,
                "status": clean_task_status if clean_task_status is not None else "Done",
                "nextAction": clean_task_next if clean_task_next is not None else clean_next_action,
            }
            if _is_placeholder_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
            ):
                raise ValueError("Refusing to convert a task into the shipped placeholder Example row.")
            if expected_task_item != current:
                lines = existing_tasks_text.splitlines(keepends=True)
                old_line = existing_tasks_text.splitlines()[line_idx]
                ending = lines[line_idx][len(old_line):]
                indent = old_line[:len(old_line) - len(old_line.lstrip(" "))]
                lines[line_idx] = indent + _format_task_row(
                    expected_task_item["task"],
                    expected_task_item["owner"],
                    expected_task_item["evidence"],
                    expected_task_item["status"],
                    expected_task_item["nextAction"],
                ) + ending
                updated_tasks_text = "".join(lines)
        else:
            expected_task_item = {
                "task": clean_task,
                "owner": clean_task_owner if clean_task_owner is not None else "AIWA / Owner",
                "evidence": clean_task_evidence if clean_task_evidence is not None else clean_evidence,
                "status": clean_task_status if clean_task_status is not None else "Done",
                "nextAction": clean_task_next if clean_task_next is not None else clean_next_action,
            }
            if _is_placeholder_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
            ):
                raise ValueError("Refusing to add the shipped placeholder Example task row.")
            row_line = _format_task_row(
                expected_task_item["task"],
                expected_task_item["owner"],
                expected_task_item["evidence"],
                expected_task_item["status"],
                expected_task_item["nextAction"],
            )
            updated_tasks_text = _insert_task_table_row(existing_tasks_text, row_line)

    # Plan HANDOFF.md mutation
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {chosen_date}\n"
        f"- Last verified result: {clean_result}\n"
        f"- Evidence: {clean_evidence}\n"
        f"- Decisions: {clean_decision}\n"
        f"- Open questions or blockers: {clean_blocker}\n"
        f"- Next action: {clean_next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    with handoff_file.open(encoding="utf-8", newline="") as handle:
        original_handoff = handle.read()
    existing_handoff = original_handoff.replace("\r\n", "\n").replace("\r", "\n")
    existing_fields = _parse_handoff_text(existing_handoff)
    prior_date = existing_fields["Date"]
    prior_valid_date = status_cards.parse_handoff_date(prior_date)
    same_handoff = existing_handoff == handoff_content
    if date_str is None and prior_valid_date is not None:
        same_handoff = existing_handoff == handoff_content.replace(
            f"- Date: {chosen_date}\n", f"- Date: {prior_valid_date}\n", 1
        )

    archived_path = None
    if not same_handoff:
        has_meaningful_handoff = _has_meaningful_handoff(existing_handoff, existing_fields)
        if has_meaningful_handoff:
            archived_path, _ = _write_handoff_archive(root, target_slug, original_handoff, existing_fields, newline="")

    task_updated = False
    if updated_tasks_text is not None:
        write_verified_text(tasks_file, updated_tasks_text, overwrite=True, newline="")
        reloaded, _ = parse_tasks(tasks_file)
        if expected_task_item not in reloaded:
            raise ValueError(f"Task readback verification failed in {tasks_file}")
        task_updated = True

    handoff_updated = False
    if not same_handoff:
        write_verified_text(handoff_file, handoff_content, overwrite=True)
        handoff_updated = True

    _validate_workspace(root)
    return {
        "project": target_slug,
        "date": prior_valid_date if (same_handoff and date_str is None and prior_valid_date is not None) else chosen_date,
        "updated": task_updated or handoff_updated,
        "taskUpdated": task_updated,
        "handoffUpdated": handoff_updated,
        "task": expected_task_item,
        "tasksFile": str(tasks_file),
        "handoffFile": str(handoff_file),
        "archivedHandoff": str(archived_path) if archived_path is not None else None,
    }


def _next_agents_backup_path(root, current_content, chosen_date):
    archive_root = root / "90 Archive"
    require_directory(archive_root)
    seq = 1
    while True:
        suffix = "" if seq == 1 else f"-{seq}"
        candidate = archive_root / f"AGENTS-{chosen_date}{suffix}.md"
        if candidate.is_symlink():
            raise ValueError(f"Expected a regular file: {candidate}")
        if not candidate.exists():
            return candidate, True
        require_file(candidate)
        if candidate.read_bytes() == current_content.encode("utf-8"):
            return candidate, False
        seq += 1


def upgrade_workspace(root, dry_run=False, claude_md=False, update_agents=False, date_str=None):
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace(root)

    planned = []
    for project in iter_project_dirs(root):
        config_file = project / "project.json"
        if not config_file.exists():
            repo_url = project_repository(project)
            planned.append({
                "action": "create-project-json",
                "project": project.name,
                "path": str(config_file),
                "repository": repo_url,
            })

    if claude_md:
        claude_file = root / "CLAUDE.md"
        if not claude_file.exists():
            planned.append({
                "action": "create-claude-md",
                "path": str(claude_file),
            })

    agents_file = root / "AGENTS.md"
    shipped_agents = template("AGENTS.md")
    with agents_file.open(encoding="utf-8", newline="") as handle:
        current_agents = handle.read()
    backup_target = None
    backup_needed = False
    if update_agents and current_agents.replace("\r\n", "\n").replace("\r", "\n") != shipped_agents:
        backup_target, backup_needed = _next_agents_backup_path(root, current_agents, chosen_date)
        if backup_needed:
            planned.append({
                "action": "backup-agents-md",
                "path": str(backup_target),
            })
        planned.append({
            "action": "update-agents-md",
            "path": str(agents_file),
            "backupPath": str(backup_target),
        })

    if dry_run or not planned:
        return {
            "workspace": str(root),
            "dryRun": dry_run,
            "updated": False,
            "plannedActions": planned,
            "appliedActions": [],
        }

    applied = []
    for step in planned:
        action = step["action"]
        if action == "create-project-json":
            write_verified_text(
                Path(step["path"]),
                format_project_config(step["project"], step["repository"]),
            )
            applied.append(step)
        elif action == "create-claude-md":
            write_verified_text(Path(step["path"]), template("CLAUDE.md"))
            applied.append(step)
        elif action == "backup-agents-md":
            write_verified_text(Path(step["path"]), current_agents, newline="")
            applied.append(step)
        elif action == "update-agents-md":
            write_verified_text(agents_file, shipped_agents, overwrite=True)
            applied.append(step)

    _validate_workspace(root)
    return {
        "workspace": str(root),
        "dryRun": False,
        "updated": bool(applied),
        "plannedActions": planned,
        "appliedActions": applied,
    }


