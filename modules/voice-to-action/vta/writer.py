"""Dry-run-by-default idempotent TASKS.md & HANDOFF.md writer + closed-loop follow-up digest."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


ELIGIBLE_VERDICTS = {"verified", "unverified"}
_PROJECT_SLUG_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", re.ASCII)


def _write_text_nofollow(path: Path, content: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to write symlink: {path}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _insert_task_line(existing: str, task_line: str, *, vid: str = "", title: str = "", verdict: str = "") -> str:
    if not existing.strip():
        return f"# TASKS\n\n## Open\n\n{task_line}\n"
    lines = existing.splitlines()
    # If file uses AIWA Core 5-column Markdown table, append a Core-compatible table row
    if vid and title:
        for idx, line in enumerate(lines):
            low = line.strip().lower()
            if low.startswith("|") and "task" in low and "owner" in low and "status" in low:
                insert_at = idx + 1
                while insert_at < len(lines) and lines[insert_at].strip().startswith("|"):
                    insert_at += 1
                safe_title = title.replace("|", "\\|")
                row = f"| [{vid}] {safe_title} | Voice | voice fact-check: {verdict} | Open | Review voice item |"
                lines.insert(insert_at, row)
                return "\n".join(lines).rstrip() + "\n"
    for idx, line in enumerate(lines):
        if line.strip().lower() == "## open":
            insert_at = idx + 1
            while insert_at < len(lines) and (
                not lines[insert_at].strip() or lines[insert_at].lstrip().startswith("- ")
            ):
                insert_at += 1
            lines.insert(insert_at, task_line)
            return "\n".join(lines).rstrip() + "\n"
    return existing.rstrip() + f"\n\n## Open\n\n{task_line}\n"


def apply_to_workspace(
    factcheck_result: dict[str, Any],
    *,
    workspace_root: Path,
    session_id: str,
    session_sha256: str = "",
    redacted_secret_kinds: list[str] | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Plan or apply eligible Level-A items to TASKS.md and HANDOFF.md (dry-run by default)."""
    now_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    items = factcheck_result.get("items", [])

    applied_tasks: list[dict[str, Any]] = []
    applied_decisions: list[dict[str, Any]] = []
    held_factcheck: list[dict[str, Any]] = []
    level_b_forks: list[dict[str, Any]] = []
    level_c_owner: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []

    by_project_tasks: dict[str, list[dict[str, Any]]] = {}
    by_project_handoff: dict[str, list[dict[str, Any]]] = {}

    for item in items:
        level = item.get("autonomy_level", "B")
        kind = item.get("kind", "task")
        verdict = item.get("factcheck", {}).get("verdict", "unverified")

        if level == "C":
            level_c_owner.append(item)
            continue
        if level == "B":
            if kind == "question":
                open_questions.append(item)
            else:
                level_b_forks.append(item)
            continue

        # Level A
        if verdict not in ELIGIBLE_VERDICTS:
            held_factcheck.append(item)
            continue

        project = str(item.get("project", "demo"))
        if kind == "task":
            by_project_tasks.setdefault(project, []).append(item)
        else:
            by_project_handoff.setdefault(project, []).append(item)

    files_written: list[str] = []
    skipped_duplicates = 0

    projects_base = (workspace_root / "10 Projects").resolve()
    all_projects = sorted(set(by_project_tasks) | set(by_project_handoff))
    for project in all_projects:
        if not _PROJECT_SLUG_RE.match(project):
            raise ValueError(f"Invalid project slug for workspace write: {project!r}")
        project_dir = (projects_base / project).resolve()
        try:
            project_dir.relative_to(projects_base)
        except ValueError as exc:
            raise ValueError(f"Project path escapes 10 Projects boundary: {project!r}") from exc
        tasks_path = project_dir / "TASKS.md"
        handoff_path = project_dir / "HANDOFF.md"

        # 1. TASKS.md
        proj_tasks = by_project_tasks.get(project, [])
        if proj_tasks:
            existing_tasks = tasks_path.read_text(encoding="utf-8") if tasks_path.is_file() else ""
            updated_tasks = existing_tasks
            wrote_any_task = False
            for item in proj_tasks:
                vid = item["voice_id"]
                verdict = item["factcheck"]["verdict"]
                line = f"- [ ] [{vid}] {item['title']} *(voice · fact-check: {verdict})*"
                if vid in updated_tasks:
                    skipped_duplicates += 1
                    continue
                updated_tasks = _insert_task_line(updated_tasks, line, vid=vid, title=item["title"], verdict=verdict)
                wrote_any_task = True
                applied_tasks.append(
                    {
                        "voice_id": vid,
                        "project": project,
                        "title": item["title"],
                        "verdict": verdict,
                        "target_file": f"10 Projects/{project}/TASKS.md",
                        "written": apply,
                    }
                )
            if apply and wrote_any_task:
                _write_text_nofollow(tasks_path, updated_tasks)
                files_written.append(f"10 Projects/{project}/TASKS.md")

        # 2. HANDOFF.md
        proj_decisions = by_project_handoff.get(project, [])
        marker = f"<!-- vta-session:{session_id} -->"
        existing_handoff = handoff_path.read_text(encoding="utf-8") if handoff_path.is_file() else ""
        if marker in existing_handoff:
            skipped_duplicates += 1
        elif proj_tasks or proj_decisions:
            block_lines = [
                f"\n## Voice Handoff ({now_date} · `{session_id}`)",
                marker,
                "",
            ]
            if proj_decisions:
                block_lines.append("### Decisions")
                for dec in proj_decisions:
                    block_lines.append(
                        f"- [{dec['voice_id']}] {dec['title']} *(fact-check: {dec['factcheck']['verdict']})*"
                    )
                    applied_decisions.append(
                        {
                            "voice_id": dec["voice_id"],
                            "project": project,
                            "title": dec["title"],
                            "verdict": dec["factcheck"]["verdict"],
                            "target_file": f"10 Projects/{project}/HANDOFF.md",
                            "written": apply,
                        }
                    )
                block_lines.append("")
            if proj_tasks:
                block_lines.append("### Next Actions Captured to TASKS.md")
                for tsk in proj_tasks:
                    block_lines.append(f"- [{tsk['voice_id']}] {tsk['title']}")
                block_lines.append("")

            new_handoff = (existing_handoff.rstrip() + "\n" + "\n".join(block_lines)).lstrip("\n")
            if apply:
                _write_text_nofollow(handoff_path, new_handoff)
                files_written.append(f"10 Projects/{project}/HANDOFF.md")

    return {
        "schema": "aiwa-vta-digest-v1",
        "mode": "applied" if apply else "dry_run",
        "session_id": session_id,
        "session_sha256": session_sha256,
        "redacted_secret_kinds": redacted_secret_kinds or [],
        "verdict_counts": factcheck_result.get("verdict_counts", {}),
        "summary": {
            "applied_or_planned_tasks": len(applied_tasks),
            "applied_or_planned_decisions": len(applied_decisions),
            "held_by_factcheck": len(held_factcheck),
            "level_b_owner_forks": len(level_b_forks),
            "level_c_owner_actions": len(level_c_owner),
            "open_questions": len(open_questions),
            "skipped_duplicates": skipped_duplicates,
            "files_written": len(files_written),
        },
        "files_written": files_written,
        "applied_tasks": applied_tasks,
        "applied_decisions": applied_decisions,
        "held_factcheck": held_factcheck,
        "level_b_forks": level_b_forks,
        "level_c_owner": level_c_owner,
        "open_questions": open_questions,
    }


def render_digest(digest: dict[str, Any], fmt: str = "markdown") -> str:
    """Render the closed-loop follow-up digest as Markdown or JSON."""
    if fmt == "json":
        return json.dumps(digest, indent=2, ensure_ascii=False)

    mode_label = "APPLIED" if digest.get("mode") == "applied" else "DRY-RUN (pass --apply to write)"
    s = digest["summary"]
    lines = [
        "# AIWA Voice to Action — Follow-Up Digest",
        "",
        f"- **Mode:** `{mode_label}`",
        f"- **Session ID:** `{digest.get('session_id', 'n/a')}`",
    ]
    if digest.get("session_sha256"):
        lines.append(f"- **Ledger SHA-256:** `{digest['session_sha256'][:16]}...`")
    redactions = digest.get("redacted_secret_kinds") or []
    lines.append(
        f"- **Secret scrubbing:** `{'redacted: ' + ', '.join(redactions) if redactions else 'clean (0 secrets found)'}`"
    )
    vc = digest.get("verdict_counts") or {}
    lines.append(
        f"- **Fact-check verdicts:** verified={vc.get('verified', 0)}, unverified={vc.get('unverified', 0)}, mismatch={vc.get('mismatch', 0)}, conflict={vc.get('conflict', 0)}"
    )
    lines.append("")

    verb = "Applied" if digest.get("mode") == "applied" else "Planned"
    lines.append(f"## 1. Level-A Workspace Updates ({verb}: {s['applied_or_planned_tasks']} tasks, {s['applied_or_planned_decisions']} decisions)")
    if not digest["applied_tasks"] and not digest["applied_decisions"]:
        lines.append("- None (0 new Level-A updates).")
    for item in digest["applied_tasks"]:
        lines.append(
            f"- **[{item['voice_id']}]** `{item['target_file']}` ({item['verdict']}): {item['title']}"
        )
    for item in digest["applied_decisions"]:
        lines.append(
            f"- **[{item['voice_id']}]** `{item['target_file']}` ({item['verdict']}): {item['title']}"
        )
    if s["skipped_duplicates"]:
        lines.append(f"- *Idempotency:* skipped {s['skipped_duplicates']} duplicate entry/entries already in workspace.")
    lines.append("")

    lines.append(f"## 2. Held by Read-Only Fact-Check ({s['held_by_factcheck']})")
    if not digest["held_factcheck"]:
        lines.append("- None.")
    for item in digest["held_factcheck"]:
        fc = item.get("factcheck", {})
        note = "; ".join(fc.get("notes", []))
        lines.append(
            f"- **[{item['voice_id']}]** `{fc.get('verdict', 'mismatch')}` (`{item['project']}`): {item['title']} — *{note}*"
        )
    lines.append("")

    lines.append(f"## 3. Level-B Owner Decision Forks ({s['level_b_owner_forks']} — never auto-applied)")
    if not digest["level_b_forks"]:
        lines.append("- None.")
    for item in digest["level_b_forks"]:
        lines.append(f"- **[{item['voice_id']}]** (`{item['project']}`): {item['title']}")
        for idx, opt in enumerate(item.get("options", []), start=1):
            lines.append(f"  {idx}. {opt}")
    lines.append("")

    lines.append(f"## 4. Level-C Owner-Only Actions ({s['level_c_owner_actions']} — manual execution required)")
    if not digest["level_c_owner"]:
        lines.append("- None.")
    for item in digest["level_c_owner"]:
        lines.append(
            f"- **[{item['voice_id']}]** (`{item['project']}`): {item['title']} — *{item.get('autonomy_reason', '')}*"
        )
    lines.append("")

    if digest["open_questions"]:
        lines.append(f"## 5. Open Questions ({s['open_questions']})")
        for item in digest["open_questions"]:
            lines.append(f"- **[{item['voice_id']}]** (`{item['project']}`): {item['title']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
