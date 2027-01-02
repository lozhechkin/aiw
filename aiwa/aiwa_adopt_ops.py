"""Non-destructive existing-repository adoption (`aiwa adopt`) for AIWA CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
import datetime
import io
from pathlib import Path
import re
import shutil
import subprocess

from . import aiworkspace as _aw
from . import markdown_docs
from .aiworkspace import (
    format_project_config,
    is_valid_checkout,
    project_slug,
    record_checkout,
    require_directory,
    setup,
    write_verified_text,
)

_TODO_CHECKBOX_RE = re.compile(r"^\s*[-*]\s*\[(?P<state>[ xX])\]\s+(?P<text>.+?)\s*$")
_TODO_BULLET_RE = re.compile(r"^\s*[-*]\s+(?P<text>.+?)\s*$")
_HEADING_RE = re.compile(r"^\s*#+\s+(?P<title>.+?)\s*$")
_MAX_IMPORTED_TASKS = 20


def _derive_slug(repo_dir: Path) -> str:
    raw = re.sub(r"[^a-z0-9]+", "-", repo_dir.name.lower()).strip("-")
    if not raw or not raw[0].isalpha():
        raw = f"project-{raw or 'adopted'}"
    raw = raw[:63].rstrip("-")
    return project_slug(raw)


def _normalize_github_origin(repo_dir: Path) -> str | None:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        return None
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "config", "--local", "--get-all", "remote.origin.url"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if len(lines) != 1:
        return None
    url = lines[0].rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]
    if _aw.GITHUB_URL.fullmatch(url):
        return url
    return None


def _extract_readme_goal(repo_dir: Path) -> str | None:
    for name in ("README.md", "readme.md", "README.MD"):
        candidate = repo_dir / name
        if candidate.is_file() and not candidate.is_symlink():
            try:
                text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lines = text.splitlines()
            title = None
            summary = None
            in_code = False
            for ln in lines:
                s = ln.strip()
                if s.startswith("```"):
                    in_code = not in_code
                    continue
                if in_code or not s:
                    continue
                if s.startswith("# "):
                    if title is None:
                        title = s[2:].strip()
                    continue
                if s.startswith(("![", "[![", "<", "#", "---", "===")):
                    continue
                summary = s
                break
            if summary:
                return summary[:200]
            if title:
                return title[:200]
    return None


def _extract_todo_tasks(repo_dir: Path) -> list[dict[str, str]]:
    tasks: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in ("TODO.md", "todo.md", "TODO.txt"):
        candidate = repo_dir / name
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        in_code = False
        for ln in text.splitlines():
            s = ln.strip()
            if s.startswith("```"):
                in_code = not in_code
                continue
            if in_code or not s or _HEADING_RE.match(s):
                continue
            m_cb = _TODO_CHECKBOX_RE.match(ln)
            if m_cb:
                task_text = re.sub(r"\s+", " ", m_cb.group("text")).strip()
                status = "Done" if m_cb.group("state").lower() == "x" else "Open"
            else:
                m_b = _TODO_BULLET_RE.match(ln)
                if not m_b:
                    continue
                task_text = re.sub(r"\s+", " ", m_b.group("text")).strip()
                status = "Open"
            if len(task_text) < 3:
                continue
            low = task_text.lower()
            if low in seen:
                continue
            seen.add(low)
            tasks.append({
                "task": task_text,
                "owner": "Owner",
                "evidence": name if status == "Done" else "Pending",
                "status": status,
                "nextAction": "Review and prioritize" if status != "Done" else "Imported as done",
                "source": name,
            })
            if len(tasks) >= _MAX_IMPORTED_TASKS:
                return tasks
    return tasks


def inspect_existing_repo(repo_dir: Path) -> dict[str, object]:
    repo_dir = Path(repo_dir).expanduser().resolve()
    require_directory(repo_dir)
    is_git = (repo_dir / ".git").exists()
    github_url = _normalize_github_origin(repo_dir)
    preserved_files = [
        name for name in ("AGENTS.md", "CLAUDE.md", ".cursorrules", "README.md", "TODO.md")
        if (repo_dir / name).is_file() and not (repo_dir / name).is_symlink()
    ]
    goal = _extract_readme_goal(repo_dir)
    tasks = _extract_todo_tasks(repo_dir)
    return {
        "repoPath": str(repo_dir),
        "isGit": is_git,
        "github": github_url,
        "preservedFiles": preserved_files,
        "detectedGoal": goal,
        "detectedTasks": tasks,
    }


def _backup_tasks_file(ws_root: Path, slug: str, tasks_file: Path) -> Path:
    archive_dir = ws_root / "90 Archive" / slug
    if archive_dir.is_symlink() or (archive_dir.exists() and not archive_dir.is_dir()):
        raise ValueError(f"Expected a real directory: {archive_dir}")
    archive_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    seq = 1
    while True:
        suffix = "" if seq == 1 else f"-{seq}"
        candidate = archive_dir / f"TASKS-{today}{suffix}.md"
        if candidate.is_symlink():
            raise ValueError(f"Expected a regular file: {candidate}")
        if not candidate.exists():
            write_verified_text(candidate, tasks_file.read_text(encoding="utf-8"), overwrite=False, newline="")
            return candidate
        seq += 1


def _check_existing_project_identity(ws_root: Path, target_slug: str, repo_dir: Path, github_url: str | None):
    """Fail closed if target_slug in ws_root is already bound to a different repository."""
    project_dir = ws_root / "10 Projects" / target_slug
    if not project_dir.is_dir():
        return
    bound_paths: list[Path] = []
    reg_checkout = _aw.lookup_checkout(ws_root, target_slug)
    if reg_checkout is not None:
        bound_paths.append(Path(reg_checkout).resolve())
    cfg = None
    config_file = project_dir / "project.json"
    if config_file.is_file() and not config_file.is_symlink():
        try:
            cfg = _aw.read_project_config(project_dir, expected_slug=target_slug)
            local_repo = cfg.get("adoptedLocalRepo")
            if isinstance(local_repo, str) and local_repo.strip():
                bound_paths.append(Path(local_repo).expanduser().resolve())
        except Exception:
            cfg = None
    parent_hint = re.sub(r"[^a-z0-9]+", "-", repo_dir.parent.name.lower()).strip("-") or "alt"
    suggested_slug = f"{parent_hint}-{target_slug}"[:63].rstrip("-")
    for existing in bound_paths:
        if existing != repo_dir:
            raise ValueError(
                f"Project '{target_slug}' in {ws_root} is already bound to a different repository ({existing}). "
                f"Refusing to mix project contexts; pass --slug {suggested_slug} to adopt {repo_dir} separately."
            )
    if cfg is not None and cfg.get("repository") and github_url and cfg["repository"].rstrip("/") != github_url.rstrip("/"):
        raise ValueError(
            f"Project '{target_slug}' in {ws_root} is already linked to {cfg['repository']} "
            f"(attempted to adopt {github_url}). Pass --slug {suggested_slug} instead."
        )
    # P0-2 (v1.5.5 / v1.5.6): Guard against unrelated, unborn, or non-git repository at the same directory path
    ok_id, reason_id, _roots = _aw.check_checkout_identity(project_dir, repo_dir)
    if not ok_id:
        raise ValueError(
            f"Repository at {repo_dir} failed Git identity check ({reason_id}) compared to project '{target_slug}' "
            f"in {ws_root}. Refusing to mix project contexts; pass --slug {suggested_slug} to adopt separately."
        )


def adopt_repository(
    repo_path,
    *,
    workspace=None,
    slug=None,
    dry_run=False,
    goal=None,
    constraints=None,
    replace_tasks=False,
):
    repo_dir = Path(repo_path).expanduser().resolve()
    info = inspect_existing_repo(repo_dir)
    target_slug = project_slug(slug) if slug else _derive_slug(repo_dir)
    ws_root = Path(workspace).expanduser() if workspace else (Path.home() / "AIWorkspace")

    if ws_root.resolve().is_relative_to(repo_dir) or repo_dir.is_relative_to(ws_root.resolve()):
        raise ValueError(
            f"External workspace ({ws_root}) and code repository ({repo_dir}) must not contain each other."
        )

    # P0-2: Guard against slug/identity collision BEFORE dry-run or any write
    _check_existing_project_identity(ws_root, target_slug, repo_dir, info["github"])

    final_goal = goal or info["detectedGoal"] or f"Maintain and evolve {target_slug}."
    final_constraints = list(constraints or [])
    if "AGENTS.md" in info["preservedFiles"]:
        note = f"Keep repository-local AGENTS.md in {repo_dir.name} authoritative for code edits."
        if not any(note in c for c in final_constraints):
            final_constraints.append(note)
    if "CLAUDE.md" in info["preservedFiles"]:
        note = f"Preserve repository-local CLAUDE.md in {repo_dir.name}."
        if not any(note in c for c in final_constraints):
            final_constraints.append(note)

    # P0-1: Inspect existing workspace TASKS.md so re-adopt preserves completed & local tasks by default
    existing_project_dir = ws_root / "10 Projects" / target_slug
    existing_tasks: list[dict[str, str]] = []
    if (existing_project_dir / "TASKS.md").is_file():
        existing_tasks, _ = markdown_docs.parse_tasks_text(
            (existing_project_dir / "TASKS.md").read_text(encoding="utf-8")
        )
    existing_by_key = {item["task"].strip().lower(): item for item in existing_tasks}
    tasks_to_add: list[dict[str, str]] = []
    tasks_skipped_existing: list[str] = []
    tasks_replaced: list[str] = []
    status_conflicts: list[dict[str, str]] = []
    for item in info["detectedTasks"]:
        key = item["task"].strip().lower()
        if key in existing_by_key:
            cur_status = existing_by_key[key]["status"]
            if replace_tasks:
                tasks_replaced.append(item["task"])
                tasks_to_add.append(item)
            else:
                tasks_skipped_existing.append(item["task"])
            if cur_status.lower() != item["status"].lower():
                status_conflicts.append({
                    "task": item["task"],
                    "workspaceStatus": cur_status,
                    "todoStatus": item["status"],
                })
        else:
            tasks_to_add.append(item)
    if replace_tasks:
        detected_keys = {item["task"].strip().lower() for item in info["detectedTasks"]}
        for ex in existing_tasks:
            if ex["task"].strip().lower() not in detected_keys:
                tasks_replaced.append(ex["task"])

    plan = {
        "ok": True,
        "dryRun": bool(dry_run),
        "repoPath": info["repoPath"],
        "isGit": info["isGit"],
        "github": info["github"],
        "workspace": str(ws_root),
        "project": target_slug,
        "reAdopt": bool(existing_project_dir.is_dir()),
        "replaceTasks": bool(replace_tasks),
        "preservedFiles": info["preservedFiles"],
        "goal": final_goal,
        "constraints": final_constraints,
        "tasksToImport": info["detectedTasks"],
        "existingTasksPreserved": len(existing_tasks) if not replace_tasks else 0,
        "tasksToAdd": tasks_to_add,
        "tasksSkippedExisting": tasks_skipped_existing,
        "tasksReplaced": tasks_replaced,
        "statusConflicts": status_conflicts,
        "repoModified": False,
        "applied": False,
    }
    if dry_run:
        return plan

    github_arg = info["github"]
    can_link_github = bool(github_arg) and is_valid_checkout(repo_dir, expected_github=github_arg)
    can_link_local = bool(info["isGit"]) and not can_link_github and is_valid_checkout(repo_dir, expected_github=None)
    checkout_linked = can_link_github or can_link_local
    with redirect_stdout(io.StringIO()):
        setup(
            ws_root,
            target_slug,
            github=github_arg if can_link_github else None,
            destination=repo_dir if can_link_github else None,
            goal=final_goal,
            constraints=final_constraints or None,
        )
    project_dir = ws_root / "10 Projects" / target_slug

    # Persist stable projectId and canonical source path (Git OR non-Git folder) in project.json & registry
    if can_link_local:
        record_checkout(ws_root, target_slug, repo_dir)
    config_file = project_dir / "project.json"
    if config_file.is_file():
        import hashlib
        existing_cfg = _aw.read_project_config(project_dir)
        cfg_changed = False
        if not can_link_github and existing_cfg.get("adoptedLocalRepo") != str(repo_dir):
            existing_cfg["adoptedLocalRepo"] = str(repo_dir)
            cfg_changed = True
        if not existing_cfg.get("projectId"):
            seed = f"{target_slug}:{info['github'] or str(repo_dir)}"
            existing_cfg["projectId"] = f"proj-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"
            cfg_changed = True
        if info["isGit"]:
            roots = _aw.get_git_root_commits(repo_dir)
            if roots and existing_cfg.get("repoRootCommits") != roots:
                existing_cfg["repoRootCommits"] = roots
                cfg_changed = True
            shallow = _aw.is_shallow_git_repo(repo_dir)
            if existing_cfg.get("repoIsShallow") != shallow:
                existing_cfg["repoIsShallow"] = shallow
                cfg_changed = True
            anchor = _aw.get_git_head_sha(repo_dir)
            if anchor and existing_cfg.get("repoAnchorCommit") != anchor:
                existing_cfg["repoAnchorCommit"] = anchor
                cfg_changed = True
        if cfg_changed:
            write_verified_text(
                config_file,
                format_project_config(target_slug, existing_cfg.get("repository"), inbox=existing_cfg.get("inbox"), existing=existing_cfg),
                overwrite=True,
            )

    # Import / merge TODO.md tasks safely under project_write_lock with round-trip readback verification
    tasks_imported = 0
    tasks_backup_path = None
    tasks_file = project_dir / "TASKS.md"
    with _aw.project_write_lock(ws_root, target_slug):
        cur_text = tasks_file.read_text(encoding="utf-8")
        pre_malformed = markdown_docs.find_malformed_task_rows(cur_text)
        if pre_malformed and not replace_tasks:
            raise ValueError(
                f"Existing TASKS.md contains malformed task table row(s) {pre_malformed}; "
                "run `aiwa upgrade` or fix TASKS.md before re-running `aiwa adopt`."
            )
        cur_items, _ = markdown_docs.parse_tasks_text(cur_text)
        header = (
            "# Tasks\n\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| --- | --- | --- | --- | --- |\n"
        )
        if replace_tasks:
            if cur_text.strip():
                tasks_backup_path = _backup_tasks_file(ws_root, target_slug, tasks_file)
            if info["detectedTasks"]:
                rows = [
                    markdown_docs.format_task_row(
                        item["task"],
                        item["owner"],
                        item["evidence"],
                        item["status"],
                        item["nextAction"],
                    )
                    for item in info["detectedTasks"]
                ]
                rendered_tasks = header + "\n".join(rows) + "\n"
            else:
                rendered_tasks = header
            write_verified_text(tasks_file, rendered_tasks, overwrite=True, newline="")
            reloaded_text = tasks_file.read_text(encoding="utf-8")
            malformed = markdown_docs.find_malformed_task_rows(reloaded_text)
            if malformed:
                raise ValueError(f"Task import generated malformed Markdown table row(s): {malformed}")
            parsed_items, _ = markdown_docs.parse_tasks_text(reloaded_text)
            expected_pairs = [(item["task"], item["status"]) for item in info["detectedTasks"]]
            actual_pairs = [(item["task"], item["status"]) for item in parsed_items]
            if actual_pairs != expected_pairs:
                raise ValueError(
                    f"Task import readback mismatch: expected {len(expected_pairs)} task(s), parsed {len(actual_pairs)}."
                )
            tasks_imported = len(parsed_items)
        else:
            # Safe merge: preserve ALL existing tasks, custom notes, and extra sections in TASKS.md
            cur_keys = {item["task"].strip().lower() for item in cur_items}
            new_items = [item for item in info["detectedTasks"] if item["task"].strip().lower() not in cur_keys]
            if new_items:
                updated_text = markdown_docs.remove_placeholder_task_row(cur_text) if not cur_items else cur_text
                for item in new_items:
                    row_line = markdown_docs.format_task_row(
                        item["task"],
                        item["owner"],
                        item["evidence"],
                        item["status"],
                        item["nextAction"],
                    )
                    updated_text = markdown_docs.insert_task_table_row(updated_text, row_line)
                write_verified_text(tasks_file, updated_text, overwrite=True, newline="")
                reloaded_text = tasks_file.read_text(encoding="utf-8")
                if markdown_docs.find_malformed_task_rows(reloaded_text):
                    raise ValueError("Task merge generated malformed Markdown table row(s).")
                parsed_items, _ = markdown_docs.parse_tasks_text(reloaded_text)
                if len(parsed_items) != len(cur_items) + len(new_items):
                    raise ValueError(
                        f"Task merge readback mismatch: expected {len(cur_items) + len(new_items)}, parsed {len(parsed_items)}."
                    )
                tasks_imported = len(new_items)

    plan["applied"] = True
    plan["checkoutLinked"] = checkout_linked
    plan["tasksImported"] = tasks_imported
    plan["tasksBackup"] = str(tasks_backup_path) if tasks_backup_path else None
    plan["projectDir"] = str(project_dir)
    plan["adoptedAt"] = datetime.date.today().isoformat()
    return plan


def format_adopt_text(data):
    mode = "dry-run" if data.get("dryRun") else "applied"
    lines = [
        f"AIWA adopt ({mode}): {data['repoPath']}",
        f"- Workspace: {data['workspace']} (project: {data['project']})",
        f"- Git repo: {'yes' if data['isGit'] else 'no'}"
        + (f" ({data['github']})" if data.get("github") else " (local-only)"),
        f"- Preserved in repo (untouched): {', '.join(data['preservedFiles']) if data['preservedFiles'] else 'none'}",
        f"- Goal: {data['goal']}",
        f"- Constraints: {len(data['constraints'])}",
    ]
    if data.get("reAdopt") and not data.get("replaceTasks"):
        lines.append(
            f"- Re-adopt merge: preserving {data.get('existingTasksPreserved', 0)} existing workspace task(s), "
            f"adding {len(data.get('tasksToAdd', []))} new task(s), "
            f"skipping {len(data.get('tasksSkippedExisting', []))} already tracked"
        )
        for conf in data.get("statusConflicts", []):
            lines.append(
                f"  - [status preserved] {conf['task']}: workspace={conf['workspaceStatus']} (TODO.md={conf['todoStatus']})"
            )
    else:
        lines.append(f"- Tasks from TODO: {len(data['tasksToImport'])}")
        for item in data["tasksToImport"][:8]:
            lines.append(f"  - [{item['status']}] {item['task']}")
        if len(data["tasksToImport"]) > 8:
            lines.append(f"  - ... (+{len(data['tasksToImport']) - 8} more)")
    if data.get("tasksBackup"):
        lines.append(f"- Prior TASKS.md backup: {data['tasksBackup']}")
    if data.get("dryRun"):
        lines.append("Next: re-run without --dry-run to apply without modifying your repo.")
    else:
        lines.append(f"Done: repo working tree untouched. Run: aiwa start {data['workspace']} {data['project']}")
    return "\n".join(lines)


def rebind_project_checkout(root, slug, new_checkout_path, *, dry_run=False, force=False):
    """Explicitly rebind a moved local Git checkout to an existing workspace project without touching tasks/decisions."""
    ws_root = Path(root).expanduser()
    _aw._validate_workspace(ws_root)
    target_slug = _aw.resolve_target_project(ws_root, slug)
    project_dir = ws_root / "10 Projects" / target_slug
    new_dir = Path(new_checkout_path).expanduser().resolve()
    if not new_dir.is_dir() or new_dir.is_symlink():
        raise ValueError(f"New checkout must be an existing non-symlink directory: {new_dir}")
    if ws_root.resolve().is_relative_to(new_dir) or new_dir.is_relative_to(ws_root.resolve()):
        raise ValueError("Checkout directory and workspace root must not contain each other.")
    repo_url = _aw.project_repository(project_dir)
    if not is_valid_checkout(new_dir, expected_github=repo_url):
        raise ValueError(f"Directory is not a valid Git checkout for '{target_slug}': {new_dir}")

    cfg = _aw.read_project_config(project_dir, expected_slug=target_slug) if (project_dir / "project.json").is_file() else {}
    prev_checkout = _aw.lookup_checkout(ws_root, target_slug) or cfg.get("adoptedLocalRepo")
    prev_path = Path(prev_checkout).expanduser() if prev_checkout else None
    ref_checkout = prev_path if (prev_path is not None and prev_path.is_dir()) else None
    saved_roots = cfg.get("repoRootCommits") if isinstance(cfg.get("repoRootCommits"), list) else []
    ok_id, reason_id, new_roots = _aw.check_checkout_identity(project_dir, new_dir, reference_checkout=ref_checkout)
    history_compatible = bool(ok_id)
    if saved_roots and not history_compatible and not force:
        raise ValueError(
            f"Refusing to rebind '{target_slug}' to {new_dir}: Git history is unrelated ({reason_id}) to recorded project identity. "
            "Pass --force only if you intentionally want to replace the linked repository history."
        )
    head_proc = subprocess.run(
        ["git", "-C", str(new_dir), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True, check=False,
    )
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else None
    result = {
        "ok": True,
        "dryRun": bool(dry_run),
        "workspace": str(ws_root),
        "project": target_slug,
        "projectId": cfg.get("projectId"),
        "previousCheckout": str(prev_checkout) if prev_checkout else None,
        "newCheckout": str(new_dir),
        "historyCompatible": history_compatible,
        "identityReason": reason_id,
        "headSha": head_sha,
        "tasksPreserved": True,
        "applied": False,
    }
    if dry_run:
        return result

    record_checkout(ws_root, target_slug, new_dir)
    config_file = project_dir / "project.json"
    if config_file.is_file():
        updated_cfg = _aw.read_project_config(project_dir, expected_slug=target_slug)
        if not repo_url:
            updated_cfg["adoptedLocalRepo"] = str(new_dir)
        new_shallow = _aw.is_shallow_git_repo(new_dir)
        new_anchor = _aw.get_git_head_sha(new_dir)
        if new_roots and (not saved_roots or force or reason_id == "compatible_deepened"):
            updated_cfg["repoRootCommits"] = new_roots
            updated_cfg["repoIsShallow"] = new_shallow
        if new_anchor:
            updated_cfg["repoAnchorCommit"] = new_anchor
        write_verified_text(
            config_file,
            format_project_config(target_slug, updated_cfg.get("repository"), inbox=updated_cfg.get("inbox"), existing=updated_cfg),
            overwrite=True,
        )
    result["applied"] = True
    return result


def format_rebind_text(data):
    mode = "dry-run" if data.get("dryRun") else "applied"
    lines = [
        f"AIWA checkout-rebind ({mode}): {data['project']}",
        f"- Project ID: {data.get('projectId') or 'unassigned'}",
        f"- Previous checkout: {data.get('previousCheckout') or 'none'}",
        f"- New checkout: {data['newCheckout']}",
        f"- Repository history: {'compatible' if data.get('historyCompatible') else 'overridden (--force)'}",
        f"- Current HEAD: {data.get('headSha') or 'unknown'}",
        "- Tasks, decisions, and handoff history: preserved untouched.",
    ]
    return "\n".join(lines)
