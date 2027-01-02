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
            task_text = task_text[:140]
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


def adopt_repository(
    repo_path,
    *,
    workspace=None,
    slug=None,
    dry_run=False,
    goal=None,
    constraints=None,
):
    repo_dir = Path(repo_path).expanduser().resolve()
    info = inspect_existing_repo(repo_dir)
    target_slug = project_slug(slug) if slug else _derive_slug(repo_dir)
    ws_root = Path(workspace).expanduser() if workspace else (Path.home() / "AIWorkspace")

    if ws_root.resolve().is_relative_to(repo_dir) or repo_dir.is_relative_to(ws_root.resolve()):
        raise ValueError(
            f"External workspace ({ws_root}) and code repository ({repo_dir}) must not contain each other."
        )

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

    plan = {
        "ok": True,
        "dryRun": bool(dry_run),
        "repoPath": info["repoPath"],
        "isGit": info["isGit"],
        "github": info["github"],
        "workspace": str(ws_root),
        "project": target_slug,
        "preservedFiles": info["preservedFiles"],
        "goal": final_goal,
        "constraints": final_constraints,
        "tasksToImport": info["detectedTasks"],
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

    # Link local-only Git checkout (no GitHub origin required) in both checkout registry and project.json
    if can_link_local:
        record_checkout(ws_root, target_slug, repo_dir)
        config_file = project_dir / "project.json"
        if config_file.is_file():
            existing_cfg = _aw.read_project_config(project_dir)
            existing_cfg["adoptedLocalRepo"] = str(repo_dir)
            write_verified_text(
                config_file,
                format_project_config(target_slug, existing_cfg.get("repository"), inbox=existing_cfg.get("inbox"), existing=existing_cfg),
                overwrite=True,
            )

    # Import TODO.md tasks cleanly, replacing the default shipped Example placeholder row,
    # and verify round-trip parsing so no row can silently vanish.
    tasks_imported = 0
    if info["detectedTasks"]:
        tasks_file = project_dir / "TASKS.md"
        header = (
            "# Tasks\n\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| --- | --- | --- | --- | --- |\n"
        )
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
        with _aw.project_write_lock(ws_root, target_slug):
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

    plan["applied"] = True
    plan["checkoutLinked"] = checkout_linked
    plan["tasksImported"] = tasks_imported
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
        f"- Tasks from TODO: {len(data['tasksToImport'])}",
    ]
    for item in data["tasksToImport"][:8]:
        lines.append(f"  - [{item['status']}] {item['task']}")
    if len(data["tasksToImport"]) > 8:
        lines.append(f"  - ... (+{len(data['tasksToImport']) - 8} more)")
    if data.get("dryRun"):
        lines.append("Next: re-run without --dry-run to create the external workspace without modifying your repo.")
    else:
        lines.append(f"Done: repo working tree untouched. Run: aiwa start {data['workspace']} {data['project']}")
    return "\n".join(lines)
