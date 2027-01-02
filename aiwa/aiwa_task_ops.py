"""Task list, add, and update operations for AIWA CLI."""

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
    clean_status = _validate_single_line_text(status, "--status")
    if evidence is None:
        if clean_status.strip().lower() == "done":
            raise ValueError("Adding a Done task requires --evidence.")
        clean_evidence = "Pending"
    else:
        clean_evidence = _validate_single_line_text(evidence, "--evidence")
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
    with _aw.project_write_lock(root, target_slug):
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

    with _aw.project_write_lock(root, target_slug):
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
