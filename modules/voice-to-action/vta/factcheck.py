"""Bounded read-only workspace fact-checker before any TASKS.md / HANDOFF.md write."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any


TOKEN_RE = re.compile(r"[a-z0-9а-яё]{3,}", re.IGNORECASE)


def _safe_resolve_under(base: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    try:
        resolved_base = base.resolve()
        candidate = (resolved_base / rel).resolve()
        candidate.relative_to(resolved_base)
    except (OSError, ValueError):
        return None
    return candidate


def _read_existing_tasks(tasks_path: Path) -> list[str]:
    if not tasks_path.is_file() or tasks_path.is_symlink():
        return []
    lines: list[str] = []
    for line in tasks_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith(("- [ ]", "- [x]", "- [X]", "|")):
            lines.append(stripped)
    return lines


def _is_duplicate_or_conflict(item: dict[str, Any], existing_lines: list[str]) -> str | None:
    vid = str(item.get("voice_id", ""))
    title = str(item.get("title", ""))
    item_tokens = set(TOKEN_RE.findall(title.lower()))

    for line in existing_lines:
        if vid and vid in line:
            return f"Voice ID {vid} already recorded in TASKS.md"
        if len(item_tokens) >= 4:
            line_tokens = set(TOKEN_RE.findall(line.lower()))
            if len(line_tokens) >= 4:
                overlap = len(item_tokens & line_tokens) / min(len(item_tokens), len(line_tokens))
                if overlap >= 0.75:
                    return f"Near-duplicate task already present in TASKS.md: {line[:90]}"
    return None


def factcheck_items(
    triage_result: dict[str, Any],
    *,
    workspace_root: Path,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Read-only verification of project slugs, referenced files, and existing TASKS.md."""
    checked_items: list[dict[str, Any]] = []
    verdict_counts = {"verified": 0, "mismatch": 0, "conflict": 0, "unverified": 0}

    for item in triage_result.get("items", []):
        project = str(item.get("project", "demo"))
        project_dir = workspace_root / "10 Projects" / project
        project_exists = project_dir.is_dir() and not project_dir.is_symlink()

        tasks_path = project_dir / "TASKS.md"
        existing_tasks = _read_existing_tasks(tasks_path) if project_exists else []
        conflict_reason = _is_duplicate_or_conflict(item, existing_tasks)

        search_bases: list[Path] = []
        if project_exists:
            search_bases.append(project_dir)
        search_bases.append(workspace_root)
        if repo_root and repo_root.is_dir():
            search_bases.append(repo_root)

        verified_refs: list[str] = []
        missing_refs: list[str] = []
        for ref in item.get("file_refs", []):
            found = False
            for base in search_bases:
                cand = _safe_resolve_under(base, str(ref))
                if cand is not None and cand.exists():
                    found = True
                    break
            if found:
                verified_refs.append(str(ref))
            else:
                missing_refs.append(str(ref))

        notes: list[str] = []
        if conflict_reason:
            verdict = "conflict"
            notes.append(conflict_reason)
        elif not project_exists:
            verdict = "mismatch"
            notes.append(f"Project directory not found: 10 Projects/{project}")
        elif missing_refs:
            verdict = "mismatch"
            notes.append(f"Referenced file(s) not found: {', '.join(missing_refs)}")
        elif verified_refs:
            verdict = "verified"
            notes.append(f"Verified project and file reference(s): {', '.join(verified_refs)}")
        else:
            verdict = "unverified"
            notes.append(f"Project 10 Projects/{project} exists; no concrete file path referenced to verify.")

        verdict_counts[verdict] += 1
        enriched = dict(item)
        enriched["factcheck"] = {
            "verdict": verdict,
            "project_exists": project_exists,
            "verified_refs": verified_refs,
            "missing_refs": missing_refs,
            "notes": notes,
        }
        checked_items.append(enriched)

    return {
        "schema": "aiwa-vta-factcheck-v1",
        "workspace_root": str(workspace_root),
        "read_only": True,
        "verdict_counts": verdict_counts,
        "items": checked_items,
    }
