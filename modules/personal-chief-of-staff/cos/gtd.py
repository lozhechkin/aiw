"""Personal GTD SQLite WAL store (0600) + standard AIWA TASKS.md importer."""

from __future__ import annotations

import datetime
import os
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any

VALID_BUCKETS = ("inbox", "focus", "next", "waiting", "someday", "done", "dropped")
DONE_STATUSES = frozenset({"done", "completed", "closed", "cancelled", "dropped", "готово", "закрыто"})
FOCUS_STATUSES = frozenset({"in_progress", "in-progress", "active", "focus", "doing", "в работе"})
WAITING_STATUSES = frozenset({"waiting", "blocked", "pending", "ждёт", "ожидание"})

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS gtd_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    bucket TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT 'general',
    due_date TEXT,
    owner TEXT NOT NULL DEFAULT 'owner',
    source TEXT NOT NULL DEFAULT 'manual',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


def _guard_path(path: Path) -> None:
    if path.exists() or path.is_symlink():
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink path: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing non-regular path: {path}")


def _enforce_0600(db_path: Path) -> None:
    if os.name == "nt":
        return
    for candidate in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
        if candidate.exists() and not candidate.is_symlink():
            os.chmod(candidate, 0o600)


class GtdStore:
    """Hardened local SQLite WAL GTD store."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        _guard_path(self.db_path)
        if not self.db_path.exists():
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(self.db_path), flags, 0o600)
            os.close(fd)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        _enforce_0600(self.db_path)

    def close(self) -> None:
        _enforce_0600(self.db_path)
        self.conn.close()

    def __enter__(self) -> "GtdStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def upsert_item(
        self,
        *,
        item_id: str,
        title: str,
        bucket: str = "inbox",
        project: str = "general",
        due_date: str | None = None,
        owner: str = "owner",
        source: str = "manual",
        notes: str = "",
        updated_at: str | None = None,
    ) -> None:
        b = bucket.strip().lower()
        if b not in VALID_BUCKETS:
            raise ValueError(f"invalid GTD bucket '{bucket}'; expected one of {VALID_BUCKETS}")
        now_iso = updated_at or datetime.datetime.now(tz=datetime.timezone.utc).replace(microsecond=0).isoformat()
        self.conn.execute(
            """
            INSERT INTO gtd_items (id, title, bucket, project, due_date, owner, source, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                bucket = excluded.bucket,
                project = excluded.project,
                due_date = excluded.due_date,
                owner = excluded.owner,
                source = excluded.source,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (item_id, title.strip(), b, project.strip() or "general", due_date, owner.strip(), source, notes, now_iso),
        )
        self.conn.commit()
        _enforce_0600(self.db_path)

    def list_items(self, bucket: str | None = None) -> list[dict[str, Any]]:
        if bucket:
            rows = self.conn.execute(
                "SELECT * FROM gtd_items WHERE bucket = ? ORDER BY COALESCE(due_date, '9999-99-99'), id",
                (bucket,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM gtd_items ORDER BY bucket, COALESCE(due_date, '9999-99-99'), id"
            ).fetchall()
        return [dict(r) for r in rows]


def _status_to_bucket(status_text: str) -> str:
    low = status_text.strip().lower()
    norm = low.replace(" ", "_")
    if any(tok in low or tok in norm for tok in DONE_STATUSES):
        return "done"
    if any(tok in low or tok in norm for tok in FOCUS_STATUSES) or "in progress" in low or "in_progress" in norm:
        return "focus"
    if any(tok in low or tok in norm for tok in WAITING_STATUSES):
        return "waiting"
    return "next"


def parse_tasks_markdown(path: Path, project_slug: str) -> list[dict[str, Any]]:
    """Parse standard AIWA Core 5-column TASKS.md tables (Task | Owner | Evidence | Status | Next action),
    legacy ID-prefixed 5-column tables (ID | Task | Status | Owner | Notes), or checkbox lists."""
    _guard_path(path)
    items: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8", errors="ignore")
    date_re = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
    table_mode = "legacy"  # "core" when header starts with Task | Owner | ...

    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("|") and line.endswith("|"):
            cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
            if len(cells) < 3:
                continue
            if all(set(c) <= {"-", ":", " "} for c in cells):
                continue
            first_low = cells[0].lower()
            if first_low in ("id", "task", "#"):
                if first_low == "task" and len(cells) >= 4 and "owner" in cells[1].lower():
                    table_mode = "core"
                else:
                    table_mode = "legacy"
                continue
            if table_mode == "core":
                # AIWA Core schema: Task | Owner | Evidence of completion | Status | Blocker or next action
                title = cells[0]
                owner_cell = cells[1] if len(cells) > 1 and cells[1] else "owner"
                evidence_cell = cells[2] if len(cells) > 2 else ""
                status_cell = cells[3] if len(cells) > 3 else "open"
                notes_cell = cells[4] if len(cells) > 4 else ""
                # Skip shipped Core placeholder row
                if title.lower() == "example" and owner_cell.lower() in ("name", "owner") and status_cell.lower() in ("open", ""):
                    continue
                tid = f"L{line_no}"
                dm = date_re.search(notes_cell) or date_re.search(evidence_cell)
            else:
                tid = cells[0]
                title = cells[1]
                status_cell = cells[2] if len(cells) > 2 else "next"
                owner_cell = cells[3] if len(cells) > 3 and cells[3] else "owner"
                notes_cell = cells[4] if len(cells) > 4 else ""
                dm = date_re.search(notes_cell) or date_re.search(status_cell)
            items.append(
                {
                    "id": f"{project_slug}:{tid}",
                    "title": title,
                    "bucket": _status_to_bucket(status_cell),
                    "project": project_slug,
                    "due_date": dm.group(1) if dm else None,
                    "owner": owner_cell,
                    "source": f"tasks_md:{project_slug}",
                    "notes": notes_cell,
                }
            )
            continue

        # Also support standard Markdown checkboxes: - [ ] Task title (due 2026-12-25)
        cb = re.match(r"^[-*]\s+\[([ xX])\]\s+(.+)$", line)
        if cb:
            checked = cb.group(1).lower() == "x"
            title = cb.group(2).strip()
            dm = date_re.search(title)
            items.append(
                {
                    "id": f"{project_slug}:L{line_no}",
                    "title": title,
                    "bucket": "done" if checked else "next",
                    "project": project_slug,
                    "due_date": dm.group(1) if dm else None,
                    "owner": "owner",
                    "source": f"tasks_md:{project_slug}",
                    "notes": "",
                }
            )
    return items


def sync_workspace_tasks(workspace_root: Path, store: GtdStore) -> int:
    """Import TASKS.md files from `<workspace>/10 Projects/*/TASKS.md` into GtdStore."""
    projects_dir = workspace_root.expanduser() / "10 Projects"
    if not projects_dir.is_dir():
        return 0
    count = 0
    for proj_dir in sorted(projects_dir.iterdir()):
        if not proj_dir.is_dir() or proj_dir.is_symlink():
            continue
        tasks_file = proj_dir / "TASKS.md"
        if not tasks_file.is_file() or tasks_file.is_symlink():
            continue
        for item in parse_tasks_markdown(tasks_file, proj_dir.name):
            store.upsert_item(
                item_id=item["id"],
                title=item["title"],
                bucket=item["bucket"],
                project=item["project"],
                due_date=item["due_date"],
                owner=item["owner"],
                source=item["source"],
                notes=item["notes"],
            )
            count += 1
    return count
