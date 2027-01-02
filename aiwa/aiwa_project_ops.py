"""Workspace summary, inbox config, status cards, start, notes, status, and demo operations for AIWA CLI."""

import datetime
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from . import deploy
from . import status_cards
from . import workspace_ops

from . import aiworkspace as _aw
from .aiworkspace import (
    PROJECT_FILES,
    VERSION,
    _extract_project_goal,
    _summarize_deploy_status,
    _validate_multiline_body,
    _validate_single_line_text,
    _validate_workspace,
    _validate_workspace_layout,
    active_project,
    format_project_config,
    is_valid_checkout,
    iter_project_dirs,
    lookup_checkout,
    owner_repo_slug,
    parse_handoff,
    parse_tasks,
    project_repository,
    project_slug,
    read_project_config,
    repository_url,
    require_directory,
    require_file,
    select_project,
    setup,
    validate_inbox_config,
    validate_iso_date,
    write_verified_text,
)


def collect_repository_targets(root=None, explicit_repos=None):
    mapping = {}
    if root is not None:
        _validate_workspace(root)
        for project in iter_project_dirs(root):
            url = project_repository(project)
            if url is not None:
                repo = url[len("https://github.com/"):]
                mapping.setdefault(repo, []).append(project.name)
    for raw in explicit_repos or ():
        repo = owner_repo_slug(raw)
        mapping.setdefault(repo, [])
    if not mapping:
        raise ValueError("No linked GitHub repositories found. Pass a workspace with linked projects or --repo.")
    return mapping


def workspace_summary(root, *, selected_slugs=None):
    if selected_slugs is None:
        _validate_workspace(root)
        selected = active_project(root)
        project_dirs = list(iter_project_dirs(root))
    else:
        workspace_ops._check_path_ancestors(root)
        _validate_workspace_layout(root)
        marker = root / "99 System" / "ACTIVE_PROJECT"
        selected = None
        if marker.exists() or marker.is_symlink():
            require_file(marker)
            candidate_slug = project_slug(marker.read_text(encoding="utf-8").strip())
            if candidate_slug in selected_slugs:
                selected = candidate_slug
        project_dirs = []
        for slug in sorted(selected_slugs):
            project_slug(slug)
            proj_dir = root / "10 Projects" / slug
            workspace_ops._check_path_ancestors(proj_dir)
            require_directory(proj_dir)
            for name in PROJECT_FILES:
                require_file(proj_dir / name)
            project_repository(proj_dir)
            deploy.read_deploy_record(proj_dir)
            project_dirs.append(proj_dir)
    projects_data = []
    totals = {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0}
    for project in project_dirs:
        tasks, counts = parse_tasks(project / "TASKS.md")
        for key in totals:
            totals[key] += counts[key]
        handoff = parse_handoff(project / "HANDOFF.md")
        repo_url = project_repository(project)
        if selected_slugs is not None:
            checkout_info = {"status": "not_checked", "path": None}
        else:
            recorded = lookup_checkout(root, project.name)
            if recorded is None:
                checkout_info = {"status": "unregistered", "path": None}
            elif is_valid_checkout(recorded, repo_url):
                ok_id, reason_id, _roots = _aw.check_checkout_identity(project, recorded)
                checkout_info = {
                    "status": (
                        "identity_mismatch"
                        if not ok_id
                        else ("identity_unverified" if reason_id == "unrecorded" else "verified")
                    ),
                    "path": str(recorded),
                }
            else:
                checkout_info = {"status": "invalid", "path": str(recorded)}
        staleness = _detect_session_staleness(project, handoff, checkout_info) if selected_slugs is None else {"stale": False, "warnings": []}
        projects_data.append({
            "slug": project.name,
            "active": project.name == selected,
            "repository": repo_url,
            "checkout": checkout_info,
            "staleness": staleness,
            "deploy": _summarize_deploy_status(project, inspect_local=selected_slugs is None),
            "taskCounts": counts,
            "openTasks": [item for item in tasks if item["status"].lower() != "done"],
            "verification": _aw.markdown_docs.summarize_handoff_verification(handoff),
            "handoff": handoff,
        })
    return {
        "workspace": str(root),
        "activeProject": selected,
        "projectCount": len(projects_data),
        "taskTotals": totals,
        "projects": projects_data,
    }


def format_inbox_text(data):
    lines = [
        f"Handoff inbox ({data['repository']} -> {data['receiver']}): "
        f"pending={data['pendingCount']} acknowledged={data['acknowledgedCount']} completed={data['completedCount']}"
    ]
    if not data["handoffs"]:
        lines.append("- None.")
    for item in data["handoffs"]:
        lines.append(
            f"- PR #{item['number']} [{item['status']}] ({item['headSha']}): {item['title']} ({item['url']})"
        )
        for receipt in item["unverifiedResultComments"]:
            lines.append(f"  Unverified RESULT {receipt['resultCommitSha']}: {receipt['error']}")
    return "\n".join(lines)


def format_handoff_lookup_text(data):
    lines = [
        f"Handoff PR #{data['number']} ({data['repository']} -> {data['receiver']}): {data['status']}",
        f"- Expected head: {data['expectedHeadSha']}",
        f"- Current head: {data['currentHeadSha']}",
        f"- PR URL: {data['url']}",
    ]
    if data["status"] == "verified_result":
        lines.append(f"- Result commit: {data['resultCommitSha']} ({data['resultCommitUrl']})")
        if data["resultCommentUrl"]:
            lines.append(f"- Result receipt: {data['resultCommentUrl']}")
    elif data["status"] == "unavailable_result":
        for receipt in data["unverifiedResultComments"]:
            lines.append(f"- Unverified result {receipt['resultCommitSha']}: {receipt['error']}")
    elif data["status"] == "acknowledged":
        lines.append(f"- ACK receipts: {len(data['ackComments'])}")
    return "\n".join(lines)


def resolve_inbox_settings(
    repo=None,
    workspace=None,
    project_slug_arg=None,
    sender=None,
    receiver=None,
    receiver_login=None,
    base_branch=None,
):
    saved = None
    linked_repo = None
    if workspace is not None:
        slug = resolve_target_project(workspace, project_slug_arg)
        project = workspace / "10 Projects" / slug
        if (project / "project.json").exists():
            saved = read_project_config(project).get("inbox")
        url = project_repository(project)
        if url is not None:
            linked_repo = url[len("https://github.com/"):]
    elif project_slug_arg is not None:
        raise ValueError("--project requires --workspace.")

    if repo is not None:
        target_repo = owner_repo_slug(repo)
    elif saved is not None:
        target_repo = saved["repository"]
    elif linked_repo is not None:
        target_repo = linked_repo
    else:
        raise ValueError("Pass --repo owner/repository or --workspace <root> with a linked or configured project.")

    final_sender = sender if sender is not None else (saved["sender"] if saved else None)
    final_receiver = receiver if receiver is not None else (saved["receiver"] if saved else None)
    if final_sender is None or final_receiver is None:
        raise ValueError(
            "Pass --sender and --receiver, or configure a project inbox first with 'inbox-config'."
        )
    if receiver_login is not None:
        final_receiver_login = receiver_login
    elif saved is not None and final_sender == saved["sender"]:
        final_receiver_login = saved["receiverLogin"]
    else:
        final_receiver_login = final_sender
    final_base = base_branch if base_branch is not None else (saved["baseBranch"] if saved else "main")
    return {
        "repository": target_repo,
        "sender": final_sender,
        "receiver": final_receiver,
        "receiverLogin": final_receiver_login,
        "baseBranch": final_base,
    }


def configure_project_inbox(
    root,
    slug=None,
    repo=None,
    sender=None,
    receiver=None,
    receiver_login=None,
    base_branch=None,
    dry_run=False,
    disable=False,
    show=False,
):
    target_slug = resolve_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    config_file = project / "project.json"
    existing_repo_url = project_repository(project)
    existing_cfg = read_project_config(project) if config_file.exists() else None
    before_inbox = existing_cfg.get("inbox") if existing_cfg is not None else None

    if show:
        return {
            "project": target_slug,
            "configFile": str(config_file),
            "configured": before_inbox is not None,
            "inbox": before_inbox,
            "dryRun": False,
            "updated": False,
            "changes": [],
        }

    if disable:
        after_inbox = None
    else:
        linked_repo = existing_repo_url[len("https://github.com/"):] if existing_repo_url else None
        chosen_repo = (
            owner_repo_slug(repo)
            if repo is not None
            else (before_inbox["repository"] if before_inbox else linked_repo)
        )
        if chosen_repo is None:
            raise ValueError("Pass --repo owner/repository or link a GitHub repository to the project first.")
        chosen_sender = sender if sender is not None else (before_inbox["sender"] if before_inbox else None)
        chosen_receiver = receiver if receiver is not None else (before_inbox["receiver"] if before_inbox else None)
        if chosen_sender is None or chosen_receiver is None:
            raise ValueError("Configuring a project inbox requires --sender and --receiver.")
        if receiver_login is not None:
            chosen_receiver_login = receiver_login
        elif before_inbox is not None and chosen_sender == before_inbox["sender"]:
            chosen_receiver_login = before_inbox["receiverLogin"]
        else:
            chosen_receiver_login = chosen_sender
        chosen_base = base_branch if base_branch is not None else (before_inbox["baseBranch"] if before_inbox else "main")
        after_inbox = validate_inbox_config({
            "repository": chosen_repo,
            "sender": chosen_sender,
            "receiver": chosen_receiver,
            "receiverLogin": chosen_receiver_login,
            "baseBranch": chosen_base,
        })

    changes = []
    if before_inbox != after_inbox:
        for key in ("repository", "sender", "receiver", "receiverLogin", "baseBranch"):
            old_val = before_inbox.get(key) if before_inbox else None
            new_val = after_inbox.get(key) if after_inbox else None
            if old_val != new_val:
                changes.append({"field": key, "before": old_val, "after": new_val})

    if dry_run or not changes:
        return {
            "project": target_slug,
            "configFile": str(config_file),
            "configured": after_inbox is not None,
            "before": before_inbox,
            "after": after_inbox,
            "inbox": after_inbox if not dry_run else before_inbox,
            "dryRun": dry_run,
            "updated": False,
            "changes": changes,
        }

    write_verified_text(
        config_file,
        format_project_config(target_slug, existing_repo_url, inbox=after_inbox, existing=existing_cfg),
        overwrite=True,
    )
    _validate_workspace(root)
    return {
        "project": target_slug,
        "configFile": str(config_file),
        "configured": after_inbox is not None,
        "before": before_inbox,
        "after": after_inbox,
        "inbox": after_inbox,
        "dryRun": False,
        "updated": True,
        "changes": changes,
    }


def resolve_inbox_repository(repo=None, workspace=None, project_slug_arg=None):
    if repo is not None and workspace is not None:
        raise ValueError("Pass either --repo or --workspace, not both.")
    if repo is not None:
        return owner_repo_slug(repo)
    if workspace is None:
        raise ValueError("Pass --repo owner/repository or --workspace <root> [--project <slug>].")
    _validate_workspace(workspace)
    slug = project_slug(project_slug_arg) if project_slug_arg is not None else active_project(workspace)
    if slug is None:
        raise ValueError("--workspace requires --project or an active project in 99 System/ACTIVE_PROJECT.")
    project = workspace / "10 Projects" / slug
    if not project.exists():
        raise ValueError(f"Project does not exist: {slug}")
    require_directory(project)
    url = repository_url(project)
    return url[len("https://github.com/"):]


def format_summary_text(data):
    lines = [f"Workspace summary ({data['projectCount']} project(s))"]
    if data["activeProject"]:
        lines.append(f"Active project: {data['activeProject']}")
    for proj in data["projects"]:
        marker = " [active]" if proj["active"] else ""
        counts = proj["taskCounts"]
        last = proj["handoff"]["Last verified result"] or "pending"
        next_step = proj["handoff"]["Next action"] or "none"
        deploy_info = proj.get("deploy")
        deploy_suffix = ""
        if deploy_info and deploy_info.get("configured"):
            preview = deploy_info.get("preview")
            prod = deploy_info.get("production")
            if deploy_info.get("pendingHandoff"):
                deploy_suffix = f" | deploy=recovery-pending({deploy_info['pendingHandoff']})"
            elif (preview and preview["localStatus"] in ("drifted", "invalid")) or (
                prod and prod["localStatus"] in ("drifted", "invalid")
            ):
                deploy_suffix = " | deploy=drifted"
            elif prod is not None and deploy_info.get("inSync"):
                deploy_suffix = f" | deploy=prod:{prod['buildDigest'][:12]}"
            elif prod is not None and deploy_info["recordedDigestsMatch"]:
                deploy_suffix = f" | deploy=recorded-prod:{prod['buildDigest'][:12]}"
            elif prod is not None and preview is not None:
                deploy_suffix = f" | deploy=preview:{preview['buildDigest'][:12]}->prod:{prod['buildDigest'][:12]}"
            elif preview is not None:
                deploy_suffix = f" | deploy=preview-only:{preview['buildDigest'][:12]}"
        lines.append(
            f"- {proj['slug']}{marker}: open={counts['open']} in_progress={counts['in_progress']} "
            f"in_review={counts['in_review']} done={counts['done']} | last={last} | next={next_step}{deploy_suffix}"
        )
    return "\n".join(lines)


def resolve_target_project(root, slug=None):
    _validate_workspace(root)
    return _select_target_project(root, slug)


def _select_target_project(root, slug):
    if slug is not None:
        project_slug(slug)
        target = root / "10 Projects" / slug
        if not target.exists():
            raise ValueError(f"Project does not exist: {slug}")
        require_directory(target)
        return slug
    selected = active_project(root)
    if selected is not None:
        return selected
    project_names = [project.name for project in iter_project_dirs(root)]
    if len(project_names) == 1:
        return project_names[0]
    if not project_names:
        raise ValueError("Workspace has no projects yet. Create one with 'new' or 'setup'.")
    raise ValueError(
        f"Multiple projects exist ({', '.join(project_names)}). "
        "Pass a project slug or run 'select <workspace> <slug>'."
    )


def project_status_card(root, slug=None):
    _validate_workspace_layout(root)
    target_slug = _select_target_project(root, slug)
    project = root / "10 Projects" / target_slug
    for filename in PROJECT_FILES:
        require_file(project / filename)
    project_text = (project / "PROJECT.md").read_text(encoding="utf-8")
    tasks, counts = parse_tasks(project / "TASKS.md")
    handoff = parse_handoff(project / "HANDOFF.md")
    repo_url = project_repository(project)
    recorded = lookup_checkout(root, target_slug)
    if recorded is None:
        checkout_info = {"status": "unregistered", "path": None}
    elif is_valid_checkout(recorded, repo_url):
        ok_id, reason_id, _roots = _aw.check_checkout_identity(project, recorded)
        checkout_info = {
            "status": (
                "identity_mismatch"
                if not ok_id
                else ("identity_unverified" if reason_id == "unrecorded" else "verified")
            ),
            "path": str(recorded),
        }
    else:
        checkout_info = {"status": "invalid", "path": str(recorded)}
    staleness = _detect_session_staleness(project, handoff, checkout_info)
    card = status_cards.build_status_card(
        target_slug,
        _extract_project_goal(project_text),
        project_text,
        tasks,
        counts,
        handoff,
        repository_url=repo_url,
        staleness=staleness,
        checkout_status=checkout_info.get("status"),
    )
    return card, status_cards.render_status_card_markdown(card)


def project_status_index(root, slugs, observed_date=None, stale_days=status_cards.DEFAULT_STALE_DAYS, card_base_url=None):
    if not slugs:
        raise ValueError("Specify at least one project slug with --project.")
    observed = validate_iso_date(observed_date) if observed_date is not None else datetime.date.today().isoformat()
    ordered_slugs = []
    seen = set()
    for raw_slug in slugs:
        slug = project_slug(raw_slug)
        if slug not in seen:
            seen.add(slug)
            ordered_slugs.append(slug)
    cards = []
    for slug in ordered_slugs:
        card, _ = project_status_card(root, slug)
        cards.append(card)
    index_data = status_cards.build_status_index(
        cards,
        observed_date_str=observed,
        stale_days=stale_days,
        card_base_url=card_base_url,
    )
    return index_data, status_cards.render_status_index_markdown(index_data)


_IGNORED_UNTRACKED_PARTS = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "node_modules", ".DS_Store",
})
_IGNORED_UNTRACKED_SUFFIXES = (".pyc", ".pyo", ".pyd")
_PROJECT_DECISION_PLACEHOLDER = "Record decisions that affect future work, with a date and source where available."
_EMPTY_DECISION_VALUES = frozenset({"", "none", "none.", "none recorded", "none recorded."})


def _extract_project_decisions(project_text):
    """Extract durable decisions/constraints recorded under `## Decisions and constraints` in PROJECT.md."""
    lines = project_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    heading_re = re.compile(r"^##\s+Decisions and constraints\s*$", re.IGNORECASE)
    idx = next((i for i, ln in enumerate(lines) if heading_re.match(ln.strip())), None)
    if idx is None:
        return []
    out = []
    for ln in lines[idx + 1 :]:
        if ln.lstrip().startswith("## "):
            break
        stripped = ln.strip()
        if not stripped or stripped == _PROJECT_DECISION_PLACEHOLDER:
            continue
        if stripped.startswith(("- ", "* ")):
            item = stripped[2:].strip()
            if item and item.lower() not in _EMPTY_DECISION_VALUES:
                out.append(item)
    return out


def _is_ignored_untracked_artifact(rel_path):
    clean = rel_path.strip().strip('"').rstrip("/")
    parts = Path(clean).parts
    if any(part in _IGNORED_UNTRACKED_PARTS for part in parts):
        return True
    if clean.lower().endswith(_IGNORED_UNTRACKED_SUFFIXES):
        return True
    return False


def compute_checkout_dirty_fingerprint(checkout_path):
    """Return a deterministic SHA-256 fingerprint of tracked + non-ignored untracked changes in a Git checkout."""
    if not checkout_path or not shutil.which("git"):
        return None
    cp = Path(checkout_path)
    if not cp.is_dir():
        return None
    try:
        head_proc = subprocess.run(
            ["git", "-C", str(cp), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        status_proc = subprocess.run(
            ["git", "-C", str(cp), "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if status_proc.returncode != 0:
            return None
        dirty_lines = []
        untracked_paths = []
        entries = status_proc.stdout.split("\0")
        idx = 0
        while idx < len(entries):
            entry = entries[idx]
            idx += 1
            if len(entry) < 4:
                continue
            code = entry[:2]
            rel = entry[3:]
            if code[0] in ("R", "C") or code[1] in ("R", "C"):
                # Rename/copy in -z format is followed by an extra NUL-terminated original path
                if idx < len(entries):
                    idx += 1
            if code == "??":
                if not _is_ignored_untracked_artifact(rel):
                    dirty_lines.append(f"?? {rel}")
                    untracked_paths.append(rel)
            else:
                dirty_lines.append(f"{code} {rel}")
        if not dirty_lines:
            return f"clean:{head_proc.stdout.strip()}"
        diff_wt = subprocess.run(
            ["git", "-C", str(cp), "diff"],
            capture_output=True, timeout=5, check=False,
        )
        diff_idx = subprocess.run(
            ["git", "-C", str(cp), "diff", "--cached"],
            capture_output=True, timeout=5, check=False,
        )
        import hashlib
        h = hashlib.sha256()
        h.update((head_proc.stdout.strip() + "\n").encode("utf-8", errors="replace"))
        h.update(("\n".join(sorted(dirty_lines)) + "\n").encode("utf-8", errors="replace"))
        h.update(diff_wt.stdout or b"")
        h.update(b"\x00")
        h.update(diff_idx.stdout or b"")
        for rel in sorted(untracked_paths):
            cand = cp / rel
            try:
                if cand.is_file() and not cand.is_symlink():
                    st = cand.stat()
                    h.update(f"\x01{rel}:{st.st_size}:{st.st_mtime_ns}:".encode("utf-8", errors="replace"))
                    with cand.open("rb") as fh:
                        h.update(fh.read(262144))
            except OSError:
                continue
        return f"dirty:{h.hexdigest()[:24]}"
    except (OSError, subprocess.TimeoutExpired):
        return None


def compute_checkout_tracked_fingerprint(checkout_path):
    """Return a deterministic digest of HEAD + tracked working-tree/index diffs (ignoring untracked test artifacts).

    Used to detect TOCTOU mutations to HEAD or tracked source files during `--verify-cmd` execution.
    """
    import hashlib
    if not shutil.which("git"):
        return None
    cp = Path(checkout_path)
    if not cp.is_dir() or cp.is_symlink():
        return None
    try:
        head_proc = subprocess.run(
            ["git", "-C", str(cp), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else "nohead"
        st_proc = subprocess.run(
            ["git", "-C", str(cp), "status", "--porcelain=v1", "-z", "--untracked-files=no"],
            capture_output=True, timeout=3, check=False,
        )
        if st_proc.returncode != 0:
            return None
        raw_entries = [item.decode("utf-8", errors="replace") for item in st_proc.stdout.split(b"\x00") if item]
        if not raw_entries:
            return f"tracked-clean:{head_sha}"
        diff_wt = subprocess.run(["git", "-C", str(cp), "diff"], capture_output=True, timeout=5, check=False)
        diff_idx = subprocess.run(["git", "-C", str(cp), "diff", "--cached"], capture_output=True, timeout=5, check=False)
        h = hashlib.sha256()
        h.update((head_sha + "\n").encode("utf-8", errors="replace"))
        h.update(("\n".join(sorted(raw_entries)) + "\n").encode("utf-8", errors="replace"))
        h.update(diff_wt.stdout or b"")
        h.update(b"\x00")
        h.update(diff_idx.stdout or b"")
        return f"tracked-dirty:{h.hexdigest()[:24]}"
    except (OSError, subprocess.TimeoutExpired):
        return None


def _detect_session_staleness(project, handoff, checkout_info):
    warnings = []
    ch_status = checkout_info.get("status")
    if ch_status == "identity_mismatch":
        warnings.append(
            f"Linked Git checkout ({checkout_info.get('path')}) has unrelated Git history compared to the recorded project identity; "
            "refuse to trust or overwrite until verified/rebound."
        )
    elif ch_status == "invalid":
        warnings.append(
            f"Linked Git checkout ({checkout_info.get('path')}) is unavailable or moved; "
            "reconnect with 'aiwa checkout-rebind' and re-verify before trusting the last recorded result."
        )
    if not (handoff.get("Last verified result") or handoff.get("Last reported result")):
        return {"stale": bool(warnings), "warnings": warnings}
    handoff_file = project / "HANDOFF.md"
    try:
        handoff_mtime = handoff_file.stat().st_mtime
    except OSError:
        return {"stale": False, "warnings": warnings}

    modified_files = []
    skip_names = {"HANDOFF.md", "project.json", "REPOSITORY"}
    for entry in sorted(project.rglob("*")):
        if entry.is_symlink() or not entry.is_file():
            continue
        rel_entry = entry.relative_to(project)
        if any(part.startswith(".") for part in rel_entry.parts):
            continue
        rel_posix = rel_entry.as_posix()
        if _is_ignored_untracked_artifact(rel_posix):
            continue
        if entry.name in skip_names and entry.parent == project:
            continue
        try:
            if entry.stat().st_mtime > handoff_mtime + 1.0:
                modified_files.append(rel_posix)
        except OSError:
            continue
    if modified_files:
        preview = ", ".join(modified_files[:3])
        extra = f" (+{len(modified_files) - 3} more)" if len(modified_files) > 3 else ""
        warnings.append(
            f"Project files modified after last HANDOFF.md ({preview}{extra}); "
            "a prior session may have ended without 'aiwa close' — verify current state before continuing."
        )

    if checkout_info.get("status") in ("verified", "identity_unverified") and checkout_info.get("path") and shutil.which("git"):
        checkout_path = checkout_info["path"]
        saved_fp = None
        config_file = project / "project.json"
        if config_file.is_file() and not config_file.is_symlink():
            try:
                saved_fp = read_project_config(project, expected_slug=project.name).get("lastCloseCheckoutFingerprint")
            except Exception:
                saved_fp = None
        try:
            current_fp = compute_checkout_dirty_fingerprint(checkout_path)
            status_proc = subprocess.run(
                ["git", "-C", checkout_path, "status", "--porcelain"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            tracked_dirty = []
            untracked_dirty = []
            if status_proc.returncode == 0 and status_proc.stdout.strip():
                for line in status_proc.stdout.splitlines():
                    if len(line) < 4:
                        continue
                    code = line[:2]
                    rel = line[3:].strip()
                    if code == "??":
                        if not _is_ignored_untracked_artifact(rel):
                            untracked_dirty.append(rel)
                    else:
                        tracked_dirty.append(rel)
            if tracked_dirty or untracked_dirty:
                if not (saved_fp and current_fp and saved_fp == current_fp):
                    parts = []
                    if tracked_dirty:
                        parts.append(f"{len(tracked_dirty)} tracked change(s)")
                    if untracked_dirty:
                        parts.append(f"{len(untracked_dirty)} untracked file(s)")
                    warnings.append(
                        f"Linked Git checkout ({checkout_path}) has uncommitted changes ({', '.join(parts)}) since last HANDOFF.md; "
                        "verify working tree before trusting the last recorded result."
                    )
            elif saved_fp and current_fp and saved_fp != current_fp:
                if saved_fp.startswith("dirty:") and current_fp.startswith("clean:"):
                    warnings.append(
                        f"Linked Git checkout ({checkout_path}) reverted to clean HEAD since last verified uncommitted HANDOFF.md; "
                        "re-run verification before trusting the last recorded result."
                    )
                else:
                    warnings.append(
                        f"Linked Git checkout ({checkout_path}) changed HEAD/state since last HANDOFF.md; "
                        "verify working tree before trusting the last recorded result."
                    )
            log_proc = subprocess.run(
                ["git", "-C", checkout_path, "log", "-1", "--format=%ct"],
                capture_output=True, text=True, timeout=3, check=False,
            )
            if log_proc.returncode == 0 and log_proc.stdout.strip().isdigit():
                commit_ts = float(log_proc.stdout.strip())
                if commit_ts > handoff_mtime + 1.0:
                    warnings.append(
                        f"Linked Git checkout ({checkout_path}) has commits newer than HANDOFF.md; "
                        "run 'aiwa close' after checking latest git log."
                    )
        except (OSError, subprocess.TimeoutExpired):
            pass

    return {"stale": bool(warnings), "warnings": warnings}


def start_session(root, slug=None):
    target_slug = resolve_target_project(root, slug)
    selected = active_project(root)
    project = root / "10 Projects" / target_slug
    project_text = (project / "PROJECT.md").read_text(encoding="utf-8")
    tasks, counts = parse_tasks(project / "TASKS.md")
    handoff = parse_handoff(project / "HANDOFF.md")
    decisions = _extract_project_decisions(project_text)
    repo_url = project_repository(project)
    recorded = lookup_checkout(root, target_slug)
    if recorded is None:
        checkout_info = {"status": "unregistered", "path": None}
    elif is_valid_checkout(recorded, repo_url):
        ok_id, reason_id, _roots = _aw.check_checkout_identity(project, recorded)
        checkout_info = {
            "status": (
                "identity_mismatch"
                if not ok_id
                else ("identity_unverified" if reason_id == "unrecorded" else "verified")
            ),
            "path": str(recorded),
        }
    else:
        checkout_info = {"status": "invalid", "path": str(recorded)}
    staleness = _detect_session_staleness(project, handoff, checkout_info)
    verification = _aw.markdown_docs.summarize_handoff_verification(handoff)
    return {
        "workspace": str(root),
        "project": target_slug,
        "active": target_slug == selected,
        "goal": _extract_project_goal(project_text),
        "decisions": decisions,
        "repository": repo_url,
        "checkout": checkout_info,
        "staleness": staleness,
        "verification": verification,
        "taskCounts": counts,
        "openTasks": [item for item in tasks if item["status"].lower() != "done"],
        "handoff": handoff,
        "files": {
            "project": str(project / "PROJECT.md"),
            "tasks": str(project / "TASKS.md"),
            "handoff": str(project / "HANDOFF.md"),
        },
    }


def format_start_text(data):
    marker = " [active]" if data["active"] else ""
    lines = [f"Project: {data['project']}{marker}"]
    if data["goal"]:
        lines.append(f"Goal: {data['goal'].splitlines()[0]}")
    if data["repository"]:
        lines.append(f"Repository: {data['repository']} (checkout: {data['checkout']['status']})")
    elif data["checkout"]["status"] == "verified" and data["checkout"].get("path"):
        lines.append(f"Checkout: {data['checkout']['path']} (local git, verified)")
    elif data["checkout"]["status"] == "invalid" and data["checkout"].get("path"):
        lines.append(f"Checkout: {data['checkout']['path']} (unavailable — reconnect with 'aiwa checkout-rebind')")
    elif data["checkout"]["status"] in ("identity_mismatch", "identity_unverified") and data["checkout"].get("path"):
        lines.append(f"Checkout: {data['checkout']['path']} (local git, {data['checkout']['status']})")
    handoff = data["handoff"]
    verification = data.get("verification") or _aw.markdown_docs.summarize_handoff_verification(handoff)
    result_text = (handoff.get("Last verified result") or handoff.get("Last reported result") or "").strip()
    result_label = "Last verified result" if verification.get("verified") else "Last reported result"
    lines.append(f"{result_label}: {result_text or 'pending'}")
    if handoff["Evidence"]:
        lines.append(f"Evidence: {handoff['Evidence']}")
    ho_dec = (handoff.get("Decisions") or "").strip()
    if ho_dec and ho_dec.lower() not in _EMPTY_DECISION_VALUES:
        lines.append(f"Decisions: {ho_dec}")
    for constraint in data.get("decisions", ()):
        lines.append(f"Active constraint: {constraint}")
    if handoff["Open questions or blockers"]:
        lines.append(f"Blockers: {handoff['Open questions or blockers']}")
    lines.append(f"Next action: {handoff['Next action'] or 'none'}")
    for warn in data.get("staleness", {}).get("warnings", ()):
        lines.append(f"WARNING: {warn}")
    counts = data["taskCounts"]
    lines.append(
        f"Tasks: open={counts['open']} in_progress={counts['in_progress']} "
        f"in_review={counts['in_review']} done={counts['done']}"
    )
    for item in data["openTasks"]:
        lines.append(f"- [{item['status']}] {item['task']} -> {item['nextAction']}")
    return "\n".join(lines)


def create_note(root, slug, title, body, project=None, date_str=None):
    project_slug(slug)
    clean_title = _validate_single_line_text(title, "--title")
    clean_body = _validate_multiline_body(body, "--body")
    chosen_date = validate_iso_date(date_str) if date_str is not None else datetime.date.today().isoformat()
    _validate_workspace(root)
    if project is not None:
        project_slug(project)
        project_dir = root / "10 Projects" / project
        if not project_dir.exists():
            raise ValueError(f"Project does not exist: {project}")
        require_directory(project_dir)

    meta_lines = [f"- Date: {chosen_date}"]
    if project is not None:
        meta_lines.append(f"- Project: {project}")
    content = f"# {clean_title}\n\n" + "\n".join(meta_lines) + f"\n\n{clean_body}\n"

    target = root / "00 Inbox" / f"{chosen_date}-{slug}.md"
    if target.is_symlink():
        raise ValueError(f"Refusing to write through a symlink: {target}")
    if target.exists():
        require_file(target)
        if target.read_text(encoding="utf-8") == content:
            return {
                "path": str(target),
                "date": chosen_date,
                "slug": slug,
                "project": project,
                "updated": False,
            }
        raise ValueError(f"Inbox note already exists with different content: {target}")
    write_verified_text(target, content)
    return {
        "path": str(target),
        "date": chosen_date,
        "slug": slug,
        "project": project,
        "updated": True,
    }


def list_notes(root, *, project=None, limit=None):
    _validate_workspace(root)
    if project is not None:
        project_slug(project)
    if limit is not None and limit < 1:
        raise ValueError("--limit must be a positive integer.")

    inbox_dir = root / "00 Inbox"
    if not inbox_dir.is_dir():
        return {"workspace": str(root), "total": 0, "count": 0, "notes": []}

    date_prefix_re = re.compile(r"^(\d{4}-\d{2}-\d{2})-")
    items = []
    for path in sorted(inbox_dir.iterdir()):
        if path.name.startswith(".") or path.suffix.lower() != ".md":
            continue
        if path.is_symlink():
            continue
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        title = None
        note_date = None
        note_project = None
        for line in text.splitlines():
            stripped = line.strip()
            if title is None and stripped.startswith("# "):
                title = stripped[2:].strip()
            elif note_date is None and stripped.startswith("- Date:"):
                candidate = stripped.split(":", 1)[1].strip()
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
                    note_date = candidate
            elif note_project is None and stripped.startswith("- Project:"):
                candidate = stripped.split(":", 1)[1].strip()
                if candidate:
                    note_project = candidate
        if note_date is None:
            match = date_prefix_re.match(path.name)
            if match:
                note_date = match.group(1)
        if project is not None and note_project != project:
            continue
        items.append({
            "file": path.name,
            "title": title or path.stem,
            "date": note_date,
            "project": note_project,
            "bytes": path.stat().st_size,
        })

    items.sort(key=lambda item: (item["date"] or "", item["file"]), reverse=True)
    total = len(items)
    if limit is not None:
        items = items[:limit]
    return {
        "workspace": str(root),
        "total": total,
        "count": len(items),
        "notes": items,
    }


def format_note_list_text(data):
    if not data["notes"]:
        return "No inbox notes found."
    header = f"Inbox notes ({data['count']} of {data['total']}):"
    lines = [header]
    for item in data["notes"]:
        date_part = item["date"] or "undated"
        project_part = f" [{item['project']}]" if item["project"] else ""
        lines.append(f"- {date_part} · {item['title']}{project_part} ({item['file']})")
    return "\n".join(lines)


def workspace_status(root):
    try:
        _validate_workspace(root)
    except (OSError, ValueError) as exc:
        return {
            "workspace": str(root),
            "version": VERSION,
            "checkOk": False,
            "checkMessage": str(exc),
            "activeProject": None,
            "projectCount": 0,
            "noteCount": 0,
            "taskTotals": {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0},
            "latestHandoff": None,
        }

    project_dirs = list(iter_project_dirs(root))
    selected = active_project(root)
    if selected is None and len(project_dirs) == 1:
        selected = project_dirs[0].name
    inbox_dir = root / "00 Inbox"
    note_count = 0
    if inbox_dir.is_dir():
        for path in inbox_dir.iterdir():
            if not path.name.startswith(".") and path.suffix.lower() == ".md" and not path.is_symlink() and path.is_file():
                note_count += 1

    totals = {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0}
    latest_handoff = None
    for project in project_dirs:
        _, counts = parse_tasks(project / "TASKS.md")
        for key in totals:
            totals[key] += counts[key]
        if project.name == selected:
            ho = parse_handoff(project / "HANDOFF.md")
            latest_handoff = {
                "project": project.name,
                "date": ho.get("Date") or None,
                "result": ho.get("Last verified result") or None,
            }

    return {
        "workspace": str(root),
        "version": VERSION,
        "checkOk": True,
        "checkMessage": f"Workspace layout is valid ({len(project_dirs)} project(s)).",
        "activeProject": selected,
        "projectCount": len(project_dirs),
        "noteCount": note_count,
        "taskTotals": totals,
        "latestHandoff": latest_handoff,
    }


def format_status_text(data):
    check_label = "ok" if data["checkOk"] else "failed"
    lines = [
        f"Workspace: {data['workspace']}",
        f"Version: {data['version']}",
        f"Check: {check_label} ({data['checkMessage']})",
    ]
    if data["checkOk"]:
        totals = data["taskTotals"]
        lines.append(f"Active project: {data['activeProject'] or 'none'}")
        lines.append(f"Projects: {data['projectCount']}")
        lines.append(f"Inbox notes: {data['noteCount']}")
        lines.append(
            f"Tasks: open={totals['open']} in_progress={totals['in_progress']} "
            f"in_review={totals['in_review']} done={totals['done']}"
        )
        if data["latestHandoff"]:
            ho = data["latestHandoff"]
            lines.append(f"Latest handoff ({ho['project']}): {ho['date'] or 'undated'} — {ho['result'] or 'none'}")
    return "\n".join(lines)


def _run_billing_demo(keep_dir=None):
    """Run a self-contained real-bug 3-test walkthrough (119 USD -> 20 USD) with real Git & unittest."""
    if keep_dir is not None:
        base = Path(keep_dir).expanduser()
        if base.is_symlink():
            raise ValueError(f"Refusing to write demo through a symlink: {base}")
        if base.exists():
            raise ValueError(f"Demo destination already exists (choose a new path): {base}")
        if not base.parent.exists():
            raise ValueError(f"Parent directory does not exist: {base.parent}")
        workspace_ops._check_path_ancestors(base.parent)
        base.mkdir(parents=True)
        kept = True
        tmp_ctx = None
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="aiwa-demo-billing-")
        base = Path(tmp_ctx.name)
        kept = False

    try:
        repo = base / "ledger"
        ws = base / "AIWorkspace-demo"
        repo.mkdir(parents=True)
        buggy_cost = (
            "def totals_by_currency(invoices):\n"
            "    totals = {}\n"
            "    for inv in invoices:\n"
            "        cur = inv['currency']\n"
            "        totals[cur] = totals.get(cur, 0) + inv['cents']\n"
            "    return totals\n"
        )
        fixed_cost = (
            "def totals_by_currency(invoices):\n"
            "    totals = {}\n"
            "    seen = set()\n"
            "    for inv in invoices:\n"
            "        if inv['id'] in seen:\n"
            "            continue\n"
            "        seen.add(inv['id'])\n"
            "        cur = inv['currency']\n"
            "        totals[cur] = totals.get(cur, 0) + inv['cents']\n"
            "    return totals\n"
        )
        test_cost = (
            "import unittest\n"
            "from cost import totals_by_currency\n\n"
            "class TestLedger(unittest.TestCase):\n"
            "    def test_cents(self):\n"
            "        self.assertEqual(totals_by_currency([{'id': 'a', 'currency': 'USD', 'cents': 1250}, {'id': 'b', 'currency': 'USD', 'cents': 750}]), {'USD': 2000})\n"
            "    def test_currency(self):\n"
            "        self.assertEqual(totals_by_currency([{'id': 'a', 'currency': 'USD', 'cents': 1000}, {'id': 'b', 'currency': 'EUR', 'cents': 500}]), {'USD': 1000, 'EUR': 500})\n"
            "    def test_duplicates(self):\n"
            "        self.assertEqual(totals_by_currency([{'id': 'inv-1', 'currency': 'USD', 'cents': 2000}, {'id': 'inv-1', 'currency': 'USD', 'cents': 9900}]), {'USD': 2000})\n"
        )
        (repo / "README.md").write_text("# Billing\n\nTotal subscriptions by currency.\n", encoding="utf-8")
        (repo / "TODO.md").write_text("- [x] Support cents\n- [ ] Fix duplicates\n- [ ] Export CSV\n", encoding="utf-8")
        (repo / "cost.py").write_text(buggy_cost, encoding="utf-8")
        (repo / "test_cost.py").write_text(test_cost, encoding="utf-8")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(
            ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "Initial billing fixture"],
            cwd=str(repo), check=True,
        )
        _aw.adopt_repository(repo, workspace=ws)
        fail_run = subprocess.run([sys.executable, "-m", "unittest", "-v"], cwd=str(repo), capture_output=True, text=True, check=False)
        _aw.close_session(
            ws, "ledger",
            result="Reproduced duplicate invoice bug (119 USD instead of 20 USD; 1/3 tests failing)",
            evidence="test_cost.py",
            decision="ARCH-02: Keep first occurrence on duplicate invoice IDs. Preserve original tests.",
            persist_decision=True,
            task="Fix duplicates",
            task_status="In Progress",
            next_action="Fix cost.py under ARCH-02 and run full unittest suite",
        )
        mid_start = start_session(ws, "ledger")
        (repo / "cost.py").write_text(fixed_cost, encoding="utf-8")
        _aw.close_session(
            ws, "ledger",
            result="Fixed duplicate invoice handling in cost.py; 3/3 tests passed",
            evidence="cost.py",
            verify_cmd=f"{sys.executable} -m unittest -v",
            strict_evidence=True,
            task="Fix duplicates",
            task_status="Done",
            next_action="Implement Export CSV next",
        )
        final_start = start_session(ws, "ledger")
        status_res = workspace_status(ws)
        return {
            "ok": bool(status_res["checkOk"] and fail_run.returncode != 0 and final_start["verification"]["commandStatus"] == "passed"),
            "scenario": "billing",
            "kept": kept,
            "workspace": str(ws) if kept else None,
            "repo": str(repo) if kept else None,
            "project": "ledger",
            "goal": final_start["goal"],
            "decisions": final_start["decisions"],
            "initialTestExitCode": fail_run.returncode,
            "midStartPreview": format_start_text(mid_start),
            "startPreview": format_start_text(final_start),
            "verification": final_start["verification"],
            "taskCounts": final_start["taskCounts"],
            "handoff": final_start["handoff"],
            "steps": [
                {"step": "adopt", "detail": "Adopted local Git repo 'ledger' (3 tasks, 3 real unit tests)"},
                {"step": "reproduce", "detail": f"Initial test run failed as expected (exit={fail_run.returncode}: 119 USD != 20 USD)"},
                {"step": "close-model-a", "detail": "Saved ARCH-02 decision + HANDOFF.md in Model A"},
                {"step": "start-model-b", "detail": "Model B restored goal, ARCH-02 constraint & failing task"},
                {"step": "verify-close", "detail": "Applied 4-line fix to cost.py, passed 3/3 tests via --verify-cmd --strict-evidence"},
            ],
            "status": status_res,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def run_demo(keep_dir=None, scenario="core"):
    """Run a self-contained offline walkthrough (`core` or real 3-test `billing` scenario)."""
    if scenario == "billing":
        return _run_billing_demo(keep_dir=keep_dir)
    if scenario != "core":
        raise ValueError(f"Unknown demo scenario: {scenario!r} (choose 'core' or 'billing').")
    from contextlib import redirect_stdout
    import io

    if keep_dir is not None:
        ws = Path(keep_dir).expanduser()
        if ws.is_symlink():
            raise ValueError(f"Refusing to write demo workspace through a symlink: {ws}")
        if ws.exists():
            raise ValueError(f"Demo destination already exists (choose a new path): {ws}")
        if not ws.parent.exists():
            raise ValueError(f"Parent directory does not exist: {ws.parent}")
        workspace_ops._check_path_ancestors(ws.parent)
        kept = True
        tmp_ctx = None
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="aiwa-demo-")
        ws = Path(tmp_ctx.name) / "AIWorkspace-demo"
        kept = False

    try:
        with redirect_stdout(io.StringIO()):
            setup(ws, "demo")
            select_project(ws, "demo")
        # Replace default template Goal placeholder with a realistic demo goal
        proj_file = ws / "10 Projects" / "demo" / "PROJECT.md"
        proj_text = proj_file.read_text(encoding="utf-8").replace(
            "Describe the outcome this project exists to deliver.",
            "Cross-model API spec & subscription ledger verification.",
        )
        write_verified_text(proj_file, proj_text, overwrite=True)
        task_res = _aw.task_add(
            ws,
            "demo",
            task="Draft cross-model API spec",
            owner="model-a",
            evidence="10 Projects/demo/PROJECT.md",
            next_action="Review spec and implement tests in Model B",
            status="in_progress",
        )
        note_res = create_note(
            ws,
            "kickoff",
            title="Kickoff decisions",
            body="Agreed to keep project state in plain Markdown + Git so any model can continue cleanly.",
            project="demo",
        )
        close_res = _aw.close_session(
            ws,
            "demo",
            result="API spec drafted and checked in Model A",
            evidence="10 Projects/demo/TASKS.md",
            next_action="Implement tests in Model B (Claude, Codex, Gemini, or local Ollama)",
            decision="ARCH-01: Keep core zero-dependency and use integer cents for ledger math.",
            persist_decision=True,
        )
        start_res = start_session(ws, "demo")
        status_res = workspace_status(ws)
        notes_res = list_notes(ws)
        ho = start_res["handoff"]
        return {
            "ok": bool(status_res["checkOk"]),
            "kept": kept,
            "workspace": str(ws) if kept else None,
            "project": "demo",
            "goal": start_res["goal"],
            "decisions": start_res["decisions"],
            "startPreview": format_start_text(start_res),
            "steps": [
                {"step": "setup", "detail": "Initialized workspace and created project 'demo'"},
                {"step": "task-add", "detail": task_res["item"]["task"]},
                {"step": "note", "detail": Path(note_res["path"]).name},
                {"step": "close", "detail": ho["Last verified result"]},
                {"step": "start", "detail": ho["Next action"]},
                {"step": "status", "detail": status_res["checkMessage"]},
            ],
            "status": status_res,
            "noteCount": notes_res["count"],
            "handoff": ho,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def format_demo_text(data):
    if data.get("scenario") == "billing":
        lines = [
            "AIWA Real-Bug Billing Demo (Git repo + 3 real unittest tests: 119 USD -> 20 USD)",
            "",
        ]
        for idx, st in enumerate(data.get("steps") or [], 1):
            lines.append(f"{idx}. [{st['step']}] {st['detail']}")
        lines.append("")
        lines.append("Final verified state (aiwa start):")
        for preview_line in (data.get("startPreview") or "").splitlines():
            lines.append(f"   | {preview_line}")
        if data.get("kept") and data.get("workspace"):
            lines.append(f"\nKept demo workspace: {data['workspace']} (repo: {data.get('repo')})")
        return "\n".join(lines)
    lines = [
        "AIWA 10-Second Offline Demo (Model A -> HANDOFF.md + PROJECT.md -> Model B)",
        "",
        "1. Setup workspace & active project: demo",
        f"2. Recorded task: {data['steps'][1]['detail']}",
        f"3. Saved inbox note: 00 Inbox/{data['steps'][2]['detail']}",
        f"4. Model A closed session (aiwa close --persist-decision): {data['handoff']['Last verified result']}",
        "5. Model B picked up exact state (aiwa start):",
    ]
    for preview_line in (data.get("startPreview") or "").splitlines():
        lines.append(f"   | {preview_line}")
    lines.extend([
        f"6. Workspace check (aiwa status): {data['status']['checkMessage']} ({data['noteCount']} inbox note)",
        "",
    ])
    if data["kept"] and data["workspace"]:
        lines.append(f"Demo workspace kept at: {data['workspace']}")
    else:
        lines.append("Temporary demo files cleaned up automatically (pass --keep DIR to inspect them).")
    lines.append("Next step: aiwa setup ~/AIWorkspace my-project")
    return "\n".join(lines)
