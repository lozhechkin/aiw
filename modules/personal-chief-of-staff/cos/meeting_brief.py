"""Pre-Meeting 1-Pager Brief generator with fail-closed wiki secret stripping."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from typing import Any

FRONTMATTER_RE = re.compile(r"\A---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|\Z)")
ALLOWED_WIKI_TIERS = frozenset({"public", "personal"})
SECRET_INLINE_RE = re.compile(
    r"(?:\b(?:ghp|gho|sk-|AIza|AKIA)[A-Za-z0-9_-]{12,}\b|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----)"
)


ACCESS_LINE_RE = re.compile(r"^\s*access\s*:", re.IGNORECASE)


def _strip_access_blocks(text: str) -> str:
    """Strip inline and multiline `access:` blocks (even across blank lines)."""
    out: list[str] = []
    skip_indent: int | None = None
    for line in (text or "").splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        if skip_indent is not None:
            if stripped == "":
                continue
            if indent > skip_indent or stripped.startswith("- "):
                continue
            skip_indent = None
        if ACCESS_LINE_RE.match(line):
            skip_indent = indent
            continue
        out.append(line)
    return "\n".join(out)


def _load_safe_wiki_snippets(wiki_dir: Path | None, keywords: set[str]) -> list[dict[str, str]]:
    """Read only public/personal Markdown notes matching keywords (fail-closed on secret/confidential)."""
    if wiki_dir is None or not wiki_dir.is_dir() or wiki_dir.is_symlink():
        return []
    matches: list[dict[str, str]] = []
    kw_lower = {k.lower() for k in keywords if len(k) >= 3}
    if not kw_lower:
        return []

    for path in sorted(wiki_dir.rglob("*.md")):
        rel_parts = path.relative_to(wiki_dir).parts
        if rel_parts and (rel_parts[0] == "raw" or path.name.lower() == "index.md"):
            continue
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        raw = path.read_text(encoding="utf-8", errors="ignore")
        fm = FRONTMATTER_RE.match(raw)
        sensitivity = "unknown"
        body = raw
        if fm:
            body = raw[fm.end() :]
            sens_values: list[str] = []
            for line in fm.group(1).splitlines():
                if not line or line[0] in (" ", "\t"):
                    continue
                sm = re.match(r"^sensitivity\s*:\s*(.*)$", line, flags=re.IGNORECASE)
                if sm:
                    sens_values.append(sm.group(1).strip().strip("\"'").lower())
            if len(sens_values) == 1:
                sensitivity = sens_values[0]
        # Strict fail-closed: only explicitly tagged public & personal notes may appear in meeting briefs
        if sensitivity not in ALLOWED_WIKI_TIERS:
            continue
        sanitized_body = _strip_access_blocks(body)
        haystack = (path.stem + " " + sanitized_body[:500]).lower()
        if any(k in haystack for k in kw_lower):
            cleaned_excerpt = SECRET_INLINE_RE.sub("[REDACTED_SECRET]", sanitized_body.strip())
            first_line = next((ln.strip("# ").strip() for ln in cleaned_excerpt.splitlines() if ln.strip()), path.stem)
            matches.append({"file": path.relative_to(wiki_dir).as_posix(), "excerpt": first_line[:160]})
            if len(matches) >= 3:
                break
    return matches


def build_meeting_briefs(
    calendar_path: Path,
    gtd_items: list[dict[str, Any]],
    radar_report: dict[str, Any],
    *,
    wiki_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Build 1-page pre-meeting briefs joining calendar, tasks, commitments & safe wiki notes."""
    st = os.lstat(calendar_path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing symlink or non-regular file: {calendar_path}")

    data = json.loads(calendar_path.read_text(encoding="utf-8"))
    events = data.get("events") if isinstance(data, dict) else data
    if not isinstance(events, list):
        raise ValueError("calendar JSON must contain an 'events' list")

    briefs: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        title = str(ev.get("title") or "Untitled Meeting").strip()
        start = str(ev.get("start") or "").strip()
        project = str(ev.get("project") or "").strip().lower()
        attendees = [str(a).strip() for a in (ev.get("attendees") or []) if str(a).strip()]
        keywords = set(re.findall(r"[A-Za-z0-9_-]{3,}", title)) | ({project} if project else set())

        linked_tasks = [
            {"id": t["id"], "title": t["title"], "bucket": t["bucket"], "due_date": t["due_date"]}
            for t in gtd_items
            if t["bucket"] not in ("done", "dropped")
            and (
                (project and t["project"].lower() == project)
                or any(k.lower() in t["title"].lower() for k in keywords)
            )
        ][:5]

        att_lower = {a.lower() for a in attendees}
        linked_commitments: list[dict[str, Any]] = []
        for grp_name in ("needs_reply", "owner_promises", "waiting_on_others"):
            for c in radar_report.get(grp_name, []):
                cp = c.get("counterparty", "").lower()
                c_proj = c.get("project", "").lower()
                if (project and c_proj == project) or any(a in cp or cp in a for a in att_lower):
                    linked_commitments.append(
                        {
                            "type": grp_name,
                            "counterparty": c["counterparty"],
                            "subject": c["subject"],
                            "age_hours": c["age_hours"],
                        }
                    )

        wiki_notes = _load_safe_wiki_snippets(wiki_dir, keywords)

        agenda_points = [f"Confirm status on: {t['title']}" for t in linked_tasks[:3]]
        if linked_commitments:
            agenda_points.append(
                f"Resolve open thread: {linked_commitments[0]['subject']} ({linked_commitments[0]['type']})"
            )
        if not agenda_points:
            agenda_points.append("Align on goals, decisions, and clear next-action owners.")

        briefs.append(
            {
                "title": title,
                "start": start,
                "project": project or "general",
                "attendees": attendees,
                "linked_tasks": linked_tasks,
                "linked_commitments": linked_commitments,
                "wiki_context": wiki_notes,
                "draft_agenda": {
                    "draft_only": True,
                    "auto_send": False,
                    "points": agenda_points,
                },
            }
        )
    return briefs
