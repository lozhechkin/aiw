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


from .aiwa_task_ops import (
    task_list,
    format_task_list_text,
    task_add,
    task_update,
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
    with _aw.project_write_lock(root, target_slug):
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
            dec_raw = (item.get("decisions") or "").splitlines()[0].strip() if item.get("decisions") else ""
            dec_suffix = (
                f" | decisions={dec_raw}"
                if dec_raw and dec_raw.lower() not in ("none.", "none", "none recorded.", "none recorded")
                else ""
            )
            lines.append(
                f"- [{date_label}] ({item['source']}: {item['file']}) {result_line} -> next: {next_line}{dec_suffix}{blocker_suffix}"
            )
    return "\n".join(lines)


_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_EXTERNAL_PR_RE = re.compile(r"^PR\s*#\d+$", re.IGNORECASE)
_PATH_EXT_SUFFIXES = (".md", ".py", ".json", ".yaml", ".yml", ".txt", ".toml", ".sh", ".js", ".ts", ".html", ".css")

_EVIDENCE_LABELS = {
    "verified_file": "[checked: file exists]",
    "verified_dir": "[checked: directory exists]",
    "verified_commit": "[checked: git commit exists]",
    "missing_path": "[unverified: path not found]",
    "external_ref": "[unverified: external ref]",
    "unverified_ref": "[unverified: freeform text]",
}


def format_evidence_line(clean_evidence, evidence_check):
    label = _EVIDENCE_LABELS.get(evidence_check["status"], "[unverified]")
    if clean_evidence.endswith(label):
        return clean_evidence
    return f"{clean_evidence} {label}"


def _resolve_project_checkout(root, target_slug):
    """Return resolved Path to the project's validated registered Git checkout outside workspace."""
    try:
        checkout = _aw.lookup_checkout(root, target_slug)
    except Exception:
        return None
    if checkout is None:
        return None
    try:
        resolved = Path(checkout).resolve()
    except OSError:
        return None
    if not resolved.is_dir():
        return None
    project_dir = Path(root).resolve() / "10 Projects" / target_slug
    expected_github = None
    try:
        expected_github = project_repository(project_dir, expected_slug=target_slug)
    except Exception:
        pass
    if not _aw.is_valid_checkout(resolved, expected_github=expected_github):
        return None
    return resolved


def _inspect_bound_checkout(root, target_slug):
    """Classify the project's checkout binding: ('unbound'|'verified'|'missing'|'identity_mismatch', path_or_None, expected_hint)."""
    root_resolved = Path(root).resolve()
    project_dir = (root_resolved / "10 Projects" / target_slug).resolve()
    repo_url = _aw.project_repository(project_dir)
    cfg = None
    if (project_dir / "project.json").is_file() and not (project_dir / "project.json").is_symlink():
        try:
            cfg = _aw.read_project_config(project_dir, expected_slug=target_slug)
        except Exception:
            cfg = None
    recorded = _aw.lookup_checkout(root_resolved, target_slug)
    adopted_local = None
    if isinstance(cfg, dict) and isinstance(cfg.get("adoptedLocalRepo"), str) and cfg["adoptedLocalRepo"].strip():
        adopted_local = Path(cfg["adoptedLocalRepo"]).expanduser()
    has_git_identity = isinstance(cfg, dict) and isinstance(cfg.get("repoRootCommits"), list) and bool(cfg["repoRootCommits"])
    candidate = recorded or adopted_local

    # Project never had any checkout or Git repo bound -> unbound (workspace root is valid)
    if candidate is None and not repo_url and not has_git_identity:
        return "unbound", None, None

    if candidate is None:
        return "missing", None, repo_url or "(unregistered checkout)"

    try:
        resolved_cand = candidate.resolve()
    except OSError:
        return "missing", None, str(candidate)

    if not resolved_cand.is_dir():
        return "missing", None, str(candidate)

    if repo_url is not None or has_git_identity or (resolved_cand / ".git").exists():
        if not _aw.is_valid_checkout(resolved_cand, expected_github=repo_url):
            return "missing", None, str(candidate)
        ok_id, _reason, _roots = _aw.check_checkout_identity(project_dir, resolved_cand)
        if not ok_id:
            return "identity_mismatch", resolved_cand, str(resolved_cand)
        return "verified", resolved_cand, str(resolved_cand)

    # Non-Git adopted local folder that still exists
    return "verified", resolved_cand, str(resolved_cand)


def verify_evidence(root, target_slug, evidence_text):
    """Best-effort, read-only verification of --evidence references.

    Checks the project's validated registered Git checkout FIRST (outside synced workspace),
    then project directory and workspace root across all canonical DIRECTORIES.
    If the project has a bound checkout that is missing or has an identity mismatch,
    checkout-relative paths DO NOT silently fall back to the workspace root.
    """
    text = evidence_text.strip().strip("`")
    if not text:
        return {"status": "unverified_ref", "verified": False, "checked": None, "matchedRoot": None}

    if text.startswith(("http://", "https://")) or _EXTERNAL_PR_RE.match(text):
        return {"status": "external_ref", "verified": False, "checked": text, "matchedRoot": None}

    root_resolved = Path(root).resolve()
    project_dir = (root_resolved / "10 Projects" / target_slug).resolve()
    binding_status, checkout_dir, expected_hint = _inspect_bound_checkout(root_resolved, target_slug)

    raw_path = text.replace("\\", "/")
    ws_prefixes = tuple(f"{d}/" for d in _aw.DIRECTORIES)
    explicit_workspace_path = raw_path.startswith(ws_prefixes) or raw_path in ("AGENTS.md", "CLAUDE.md")

    # P0-1 / P0-2: If bound checkout is missing or replaced by an unrelated repo, never silently
    # resolve repo-relative paths like `tests/` or `check.py` against the workspace root!
    if binding_status in ("missing", "identity_mismatch") and not explicit_workspace_path:
        fail_status = "checkout_unavailable" if binding_status == "missing" else "checkout_identity_mismatch"
        return {"status": fail_status, "verified": False, "checked": expected_hint, "matchedRoot": None}

    # 1. Direct existence check (checkout FIRST, then project dir, then workspace root)
    search_triples = []
    if checkout_dir is not None and binding_status == "verified":
        search_triples.append(("checkout", checkout_dir, checkout_dir / raw_path))
    search_triples.append(("workspace", root_resolved, project_dir / raw_path))
    search_triples.append(("workspace", root_resolved, root_resolved / raw_path))

    for root_kind, base_dir, cand in search_triples:
        try:
            resolved = cand.resolve()
            rel = resolved.relative_to(base_dir)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return {"status": "verified_file", "verified": True, "checked": str(rel), "matchedRoot": root_kind}
        if resolved.is_dir():
            return {"status": "verified_dir", "verified": True, "checked": str(rel), "matchedRoot": root_kind}

    # 2. If not found, check if it looks like a missing path
    ws_prefixes = tuple(f"{d}/" for d in _aw.DIRECTORIES)
    looks_like_path = (
        ("/" in text or "\\" in text or (" " not in text and text.lower().endswith(_PATH_EXT_SUFFIXES)))
    ) or text.startswith(ws_prefixes)
    if looks_like_path and not (" " in text and not text.startswith(ws_prefixes) and "/" not in text):
        return {"status": "missing_path", "verified": False, "checked": raw_path, "matchedRoot": None}

    # 3. Git commit SHA check (registered checkout FIRST, then workspace root)
    if _COMMIT_SHA_RE.match(text):
        git_pairs = []
        if checkout_dir is not None:
            git_pairs.append(("checkout", checkout_dir))
        git_pairs.append(("workspace", root_resolved))
        for root_kind, git_dir in git_pairs:
            proc = subprocess.run(
                ["git", "-C", str(git_dir), "cat-file", "-e", f"{text}^{{commit}}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if proc.returncode == 0:
                return {"status": "verified_commit", "verified": True, "checked": text, "matchedRoot": root_kind}
        return {"status": "unverified_ref", "verified": False, "checked": None, "matchedRoot": None}

    return {"status": "unverified_ref", "verified": False, "checked": None, "matchedRoot": None}


_EMPTY_DECISION_VALUES = frozenset({"", "none", "none.", "none recorded", "none recorded."})
_PROJECT_DECISION_PLACEHOLDER = "Record decisions that affect future work, with a date and source where available."


def _plan_project_decision_update(project_text, chosen_date, clean_decision):
    if clean_decision.strip().lower() in _EMPTY_DECISION_VALUES:
        return None
    normalized = project_text.replace("\r\n", "\n").replace("\r", "\n")
    # Avoid duplicating an already-recorded decision text
    for line in normalized.splitlines():
        if clean_decision in line and line.lstrip().startswith("- "):
            return None
    bullet = f"- {chosen_date}: {clean_decision}"
    heading_re = re.compile(r"^##\s+Decisions and constraints\s*$", re.IGNORECASE)
    lines = normalized.splitlines()
    idx = next((i for i, ln in enumerate(lines) if heading_re.match(ln.strip())), None)
    if idx is None:
        tail = "\n" if normalized.endswith("\n") else "\n\n"
        return normalized.rstrip("\n") + "\n\n## Decisions and constraints\n\n" + bullet + "\n"
    # Find section end
    end = idx + 1
    while end < len(lines) and not lines[end].lstrip().startswith("## "):
        end += 1
    sec_lines = [ln for ln in lines[idx + 1 : end] if ln.strip() != _PROJECT_DECISION_PLACEHOLDER]
    while sec_lines and sec_lines[-1].strip() == "":
        sec_lines.pop()
    if not sec_lines or sec_lines[0].strip() != "":
        sec_lines.insert(0, "")
    sec_lines.append(bullet)
    if end < len(lines):
        sec_lines.append("")
    rebuilt = lines[: idx + 1] + sec_lines + lines[end:]
    return "\n".join(rebuilt).rstrip("\n") + "\n"


def _run_verify_command(root, target_slug, verify_cmd, timeout=60):
    """Execute an opt-in verification command and return reproducible proof metadata.

    Fails closed if the project has a bound checkout that is currently unavailable or
    replaced by an unrelated Git repository — never silently falls back to cwd=workspace.
    """
    import hashlib
    import shlex
    import shutil
    import subprocess
    import time

    binding_status, checkout, expected_hint = _inspect_bound_checkout(root, target_slug)
    if binding_status == "missing":
        raise ValueError(
            f"Verification blocked: linked Git checkout is unavailable (expected: {expected_hint}). "
            "The verification command was not executed. Reconnect with 'aiwa checkout-rebind' first."
        )
    if binding_status == "identity_mismatch":
        raise ValueError(
            f"Verification blocked: repository at {expected_hint} has unrelated Git history (identity mismatch). "
            "The verification command was not executed."
        )
    cwd = checkout if checkout is not None else root
    verification_root = "checkout" if checkout is not None else "workspace"
    argv = shlex.split(verify_cmd)
    if not argv:
        raise ValueError("--verify-cmd must not be empty.")
    from .aiwa_project_ops import compute_checkout_dirty_fingerprint, compute_checkout_tracked_fingerprint
    pre_head_full = _aw.get_git_head_sha(cwd)
    head_sha = pre_head_full[:7] if pre_head_full else None
    pre_tracked_fp = compute_checkout_tracked_fingerprint(cwd) if checkout is not None else None
    pre_dirty_fp = compute_checkout_dirty_fingerprint(cwd) if checkout is not None else None
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout)),
            check=False,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        combined = (proc.stdout or "") + (proc.stderr or "")
        digest = hashlib.sha256(combined.encode("utf-8", errors="replace")).hexdigest()
        post_head_full = _aw.get_git_head_sha(cwd)
        post_tracked_fp = compute_checkout_tracked_fingerprint(cwd) if checkout is not None else None
        mutated_during_cmd = bool(
            (pre_head_full and post_head_full and pre_head_full != post_head_full)
            or (pre_tracked_fp and post_tracked_fp and pre_tracked_fp != post_tracked_fp)
        )
        if mutated_during_cmd:
            return {
                "ran": True,
                "ok": False,
                "invalidated": True,
                "status": "verification_invalidated",
                "command": verify_cmd,
                "cwd": str(cwd),
                "verificationRoot": verification_root,
                "headSha": head_sha,
                "headBefore": pre_head_full[:7] if pre_head_full else None,
                "headAfter": post_head_full[:7] if post_head_full else None,
                "preCheckoutFingerprint": pre_dirty_fp,
                "exitCode": proc.returncode,
                "durationMs": duration_ms,
                "outputSha256": digest,
                "error": (
                    "Checkout HEAD or tracked files changed while --verify-cmd was running; "
                    "verification invalidated — re-run verification on a stable working tree."
                ),
            }
        return {
            "ran": True,
            "ok": proc.returncode == 0,
            "invalidated": False,
            "status": "passed" if proc.returncode == 0 else "failed",
            "command": verify_cmd,
            "cwd": str(cwd),
            "verificationRoot": verification_root,
            "headSha": head_sha,
            "preCheckoutFingerprint": pre_dirty_fp,
            "exitCode": proc.returncode,
            "durationMs": duration_ms,
            "outputSha256": digest,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        duration_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ran": True,
            "ok": False,
            "invalidated": False,
            "status": "failed",
            "command": verify_cmd,
            "cwd": str(cwd),
            "verificationRoot": verification_root,
            "headSha": head_sha,
            "exitCode": -1,
            "durationMs": duration_ms,
            "outputSha256": hashlib.sha256(str(exc).encode("utf-8", errors="replace")).hexdigest(),
            "error": str(exc),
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
    strict_evidence=False,
    allow_external_evidence=False,
    dry_run=False,
    persist_decision=False,
    verify_cmd=None,
    verify_timeout=60,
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
    evidence_check = verify_evidence(root, target_slug, clean_evidence)
    command_verification = None
    if verify_cmd is not None:
        if dry_run:
            command_verification = {"ran": False, "ok": None, "command": verify_cmd}
        else:
            command_verification = _run_verify_command(root, target_slug, verify_cmd, timeout=verify_timeout)
            if strict_evidence and not command_verification["ok"]:
                if command_verification.get("invalidated"):
                    raise ValueError(
                        f"--strict-evidence failed (verification_invalidated): {command_verification.get('error')}"
                    )
                raise ValueError(
                    f"--strict-evidence failed (verify-cmd exit={command_verification['exitCode']}): {verify_cmd}"
                )
    evidence_ok = evidence_check["verified"] or (
        allow_external_evidence and evidence_check["status"] == "external_ref"
    )
    if strict_evidence and not evidence_ok:
        raise ValueError(
            f"--strict-evidence failed ({evidence_check['status']}): {clean_evidence}"
        )

    with _aw.project_write_lock(root, target_slug):
        # Plan TASKS.md mutation before archiving or mutating either file
        updated_tasks_text = None
        expected_task_item = None
        if clean_task is not None:
            with tasks_file.open(encoding="utf-8", newline="") as handle:
                existing_tasks_text = handle.read()
            existing_rows = _iter_task_rows_with_lines(existing_tasks_text)
            matches = [(line_idx, item) for line_idx, item in existing_rows if item["task"] == clean_task]
            if not matches:
                clean_lower = clean_task.strip().lower()
                matches = [
                    (line_idx, item)
                    for line_idx, item in existing_rows
                    if item["task"].strip().lower() == clean_lower
                ]
            if len(matches) > 1:
                raise ValueError(f"Multiple rows match task in TASKS.md: {clean_task}")
            default_task_status = (
                "In Review"
                if (command_verification is not None and command_verification.get("ran") and not command_verification.get("ok"))
                else "Done"
            )
            if matches:
                line_idx, current = matches[0]
                expected_task_item = {
                    "task": current["task"],
                    "owner": clean_task_owner if clean_task_owner is not None else current["owner"],
                    "evidence": clean_task_evidence if clean_task_evidence is not None else clean_evidence,
                    "status": clean_task_status if clean_task_status is not None else default_task_status,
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
                    "status": clean_task_status if clean_task_status is not None else default_task_status,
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

        # Plan HANDOFF.md mutation: always keep file/commit evidence status independent of command verification
        ev_formatted = format_evidence_line(clean_evidence, evidence_check)
        if command_verification is not None and command_verification.get("ran"):
            short_hash = command_verification["outputSha256"][:12]
            sha_part = f" head={command_verification['headSha']}" if command_verification.get("headSha") else ""
            if command_verification.get("invalidated"):
                cmd_label = f"[failed: cmd exit=invalidated{sha_part} sha256={short_hash}]"
            elif command_verification["ok"]:
                cmd_label = f"[verified: cmd exit=0{sha_part} sha256={short_hash}]"
            else:
                cmd_label = f"[failed: cmd exit={command_verification['exitCode']}{sha_part} sha256={short_hash}]"
            formatted_evidence = f"{ev_formatted} | {cmd_label}"
        else:
            formatted_evidence = ev_formatted

        result_is_verified = evidence_check["verified"] and (
            command_verification is None or bool(command_verification.get("ok"))
        )
        result_key = "Last verified result" if result_is_verified else "Last reported result"
        handoff_content = (
            "# Latest handoff\n\n"
            f"- Date: {chosen_date}\n"
            f"- {result_key}: {clean_result}\n"
            f"- Evidence: {formatted_evidence}\n"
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

        project_file = project / "PROJECT.md"
        require_file(project_file)
        updated_project_text = None
        if persist_decision:
            existing_project_text = project_file.read_text(encoding="utf-8")
            updated_project_text = _plan_project_decision_update(existing_project_text, chosen_date, clean_decision)

        if dry_run:
            return {
                "project": target_slug,
                "date": prior_valid_date if (same_handoff and date_str is None and prior_valid_date is not None) else chosen_date,
                "dryRun": True,
                "updated": False,
                "wouldUpdateTask": updated_tasks_text is not None,
                "wouldUpdateHandoff": not same_handoff,
                "wouldUpdateProject": updated_project_text is not None,
                "taskUpdated": False,
                "handoffUpdated": False,
                "projectUpdated": False,
                "evidenceCheck": evidence_check,
                "commandVerification": command_verification,
                "task": expected_task_item,
                "tasksFile": str(tasks_file),
                "handoffFile": str(handoff_file),
                "projectFile": str(project_file),
                "archivedHandoff": None,
            }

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

        project_updated = False
        if updated_project_text is not None:
            write_verified_text(project_file, updated_project_text, overwrite=True)
            project_updated = True

        # Persist current checkout working-tree fingerprint in project.json so `aiwa start`
        # distinguishes pre-existing uncommitted work from edits made after `aiwa close`.
        checkout_dir = _resolve_project_checkout(root, target_slug)
        config_file = project / "project.json"
        if checkout_dir is not None and config_file.is_file() and not config_file.is_symlink():
            try:
                from .aiwa_project_ops import compute_checkout_dirty_fingerprint
                fp = (
                    command_verification.get("preCheckoutFingerprint")
                    if isinstance(command_verification, dict) and command_verification.get("preCheckoutFingerprint")
                    else compute_checkout_dirty_fingerprint(checkout_dir)
                )
                cfg = _aw.read_project_config(project, expected_slug=target_slug)
                cfg_changed = False
                if fp and cfg.get("lastCloseCheckoutFingerprint") != fp:
                    cfg["lastCloseCheckoutFingerprint"] = fp
                    cfg_changed = True
                anchor = _aw.get_git_head_sha(checkout_dir)
                if anchor and cfg.get("repoAnchorCommit") != anchor:
                    cfg["repoAnchorCommit"] = anchor
                    cfg_changed = True
                if cfg_changed:
                    write_verified_text(
                        config_file,
                        format_project_config(target_slug, cfg.get("repository"), inbox=cfg.get("inbox"), existing=cfg),
                        overwrite=True,
                    )
            except Exception:
                pass

        _validate_workspace(root)
    return {
        "project": target_slug,
        "date": prior_valid_date if (same_handoff and date_str is None and prior_valid_date is not None) else chosen_date,
        "updated": task_updated or handoff_updated or project_updated,
        "taskUpdated": task_updated,
        "handoffUpdated": handoff_updated,
        "projectUpdated": project_updated,
        "evidenceCheck": evidence_check,
        "commandVerification": command_verification,
        "task": expected_task_item,
        "tasksFile": str(tasks_file),
        "handoffFile": str(handoff_file),
        "projectFile": str(project_file),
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


def _next_tasks_backup_path(root, slug, current_content, chosen_date):
    archive_dir = root / "90 Archive" / slug
    if archive_dir.is_symlink() or (archive_dir.exists() and not archive_dir.is_dir()):
        raise ValueError(f"Expected a real directory: {archive_dir}")
    seq = 1
    while True:
        suffix = "" if seq == 1 else f"-{seq}"
        candidate = archive_dir / f"TASKS-{chosen_date}{suffix}.md"
        if candidate.is_symlink():
            raise ValueError(f"Expected a regular file: {candidate}")
        if not candidate.exists():
            return candidate, True
        require_file(candidate)
        if candidate.read_bytes() == current_content.encode("utf-8"):
            return candidate, False
        seq += 1


def upgrade_workspace(root, dry_run=False, claude_md=False, update_agents=False, date_str=None, dedupe_tasks=False):
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace_layout(root)

    planned = []
    repair_payloads = {}
    duplicate_diagnostics = []
    for project in iter_project_dirs(root):
        for name in PROJECT_FILES:
            require_file(project / name)
        project_repository(project)
        deploy.read_deploy_record(project)

        # P1-3 (v1.5.6): Detect & recover missing Markdown task table separator row before full check
        tasks_file = project / "TASKS.md"
        tasks_text = tasks_file.read_text(encoding="utf-8")
        effective_tasks_text = tasks_text
        if not markdown_docs.has_valid_or_legacy_task_table(effective_tasks_text):
            repaired_sep, fixed_sep = markdown_docs.repair_missing_task_table_separator(effective_tasks_text)
            if not fixed_sep or repaired_sep is None:
                raise ValueError(
                    f"Missing valid task table in {tasks_file} (cannot be repaired automatically)."
                )
            backup_path, backup_needed = _next_tasks_backup_path(root, project.name, tasks_text, chosen_date)
            planned.append({
                "action": "repair-missing-task-separator",
                "project": project.name,
                "path": str(tasks_file),
                "backupPath": str(backup_path),
                "backupNeeded": backup_needed,
            })
            repair_payloads[str(tasks_file)] = (tasks_text, repaired_sep, backup_path, backup_needed)
            effective_tasks_text = repaired_sep

        # P1-3: Detect & plan recovery for legacy v1.5.0 glued TASKS.md rows before full check
        malformed = markdown_docs.find_malformed_task_rows(effective_tasks_text)
        if malformed:
            repaired_text, recovered_rows = markdown_docs.repair_glued_task_rows(effective_tasks_text)
            if repaired_text is None:
                details = ", ".join(f"line {ln} ({cols} cols)" for ln, cols in malformed[:3])
                raise ValueError(
                    f"Malformed task table row(s) in {tasks_file} cannot be repaired automatically: {details}"
                )
            if str(tasks_file) in repair_payloads:
                orig_t, _prev_r, backup_path, backup_needed = repair_payloads[str(tasks_file)]
                repair_payloads[str(tasks_file)] = (orig_t, repaired_text, backup_path, backup_needed)
            else:
                backup_path, backup_needed = _next_tasks_backup_path(root, project.name, tasks_text, chosen_date)
                repair_payloads[str(tasks_file)] = (tasks_text, repaired_text, backup_path, backup_needed)
            planned.append({
                "action": "repair-malformed-tasks",
                "project": project.name,
                "path": str(tasks_file),
                "rowsRecovered": recovered_rows,
                "backupPath": str(backup_path),
                "backupNeeded": backup_needed,
            })
            effective_tasks_text = repaired_text

        # P1-3 (v1.5.5): Detect logical duplicate task rows (e.g. Open + Done after splitting glued v1.5.0 rows)
        dups = markdown_docs.find_duplicate_tasks(effective_tasks_text)
        if dups:
            duplicate_diagnostics.append({"project": project.name, "duplicates": dups})
            if dedupe_tasks:
                deduped_text, dropped_count = markdown_docs.dedupe_task_rows(effective_tasks_text)
                if deduped_text is not None and dropped_count > 0:
                    if str(tasks_file) in repair_payloads:
                        orig_t, _prev_r, bak_p, need_b = repair_payloads[str(tasks_file)]
                        repair_payloads[str(tasks_file)] = (orig_t, deduped_text, bak_p, need_b)
                    else:
                        bak_p, need_b = _next_tasks_backup_path(root, project.name, tasks_text, chosen_date)
                        repair_payloads[str(tasks_file)] = (tasks_text, deduped_text, bak_p, need_b)
                    planned.append({
                        "action": "dedupe-duplicate-tasks",
                        "project": project.name,
                        "path": str(tasks_file),
                        "rowsRemoved": dropped_count,
                        "backupPath": str(repair_payloads[str(tasks_file)][2]),
                        "backupNeeded": repair_payloads[str(tasks_file)][3],
                    })

        config_file = project / "project.json"
        if not config_file.exists():
            repo_url = project_repository(project)
            planned.append({
                "action": "create-project-json",
                "project": project.name,
                "path": str(config_file),
                "repository": repo_url,
            })
        else:
            # P0-1 (v1.5.7): Migrate legacy pre-1.5.5 projects missing repoRootCommits
            try:
                existing_cfg = _aw.read_project_config(project, expected_slug=project.name)
            except Exception:
                existing_cfg = None
            if isinstance(existing_cfg, dict) and not (
                isinstance(existing_cfg.get("repoRootCommits"), list) and existing_cfg["repoRootCommits"]
            ):
                recorded_chk = _aw.lookup_checkout(root, project.name)
                repo_url = project_repository(project)
                if recorded_chk is not None and _aw.is_valid_checkout(recorded_chk, repo_url):
                    ok_id, reason_id, roots = _aw.check_checkout_identity(project, recorded_chk)
                    if not ok_id:
                        raise ValueError(
                            f"Checkout identity mismatch during upgrade for '{project.name}' ({reason_id}): {recorded_chk}"
                        )
                    if roots:
                        planned.append({
                            "action": "migrate-checkout-identity",
                            "project": project.name,
                            "path": str(config_file),
                            "checkoutPath": str(recorded_chk),
                            "rootCount": len(roots),
                            "isShallow": _aw.is_shallow_git_repo(recorded_chk),
                        })

    if not repair_payloads:
        _validate_workspace(root)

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
            "duplicateTasks": duplicate_diagnostics,
        }

    applied = []
    written_tasks_files = set()
    for step in planned:
        action = step["action"]
        if action in ("repair-missing-task-separator", "repair-malformed-tasks", "dedupe-duplicate-tasks"):
            if step["path"] not in written_tasks_files:
                orig_text, repaired_text, backup_path, need_bak = repair_payloads[step["path"]]
                with _aw.project_write_lock(root, step["project"]):
                    if need_bak:
                        backup_path.parent.mkdir(parents=True, exist_ok=True)
                        write_verified_text(backup_path, orig_text, overwrite=False, newline="")
                    write_verified_text(Path(step["path"]), repaired_text, overwrite=True, newline="")
                written_tasks_files.add(step["path"])
            applied.append(step)
        elif action == "create-project-json":
            write_verified_text(
                Path(step["path"]),
                format_project_config(step["project"], step["repository"]),
            )
            applied.append(step)
        elif action == "migrate-checkout-identity":
            proj_dir = Path(step["path"]).parent
            _aw._persist_checkout_root_commits(proj_dir, Path(step["checkoutPath"]))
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
        "duplicateTasks": [] if dedupe_tasks else duplicate_diagnostics,
    }
