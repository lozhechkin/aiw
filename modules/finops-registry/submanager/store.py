"""Hardened local SQLite WAL telemetry store (0600 permissions, symlink guard).

Stores only aggregated daily token counts, quota snapshots, and scan checkpoints
— never prompt text, completions, or credentials.
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path
import sqlite3
import stat
from typing import Any


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS provider_usage_daily (
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    source TEXT NOT NULL,
    sessions INTEGER NOT NULL DEFAULT 0,
    requests INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, provider, source)
);

CREATE TABLE IF NOT EXISTS model_usage_daily (
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    source TEXT NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, provider, model, source)
);

CREATE TABLE IF NOT EXISTS quota_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    window_name TEXT NOT NULL,
    used_pct REAL,
    remaining_pct REAL,
    resets_at TEXT,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    UNIQUE (captured_at, provider, window_name, source)
);

CREATE TABLE IF NOT EXISTS scan_checkpoints (
    file_path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    scanned_at TEXT NOT NULL
);
"""


def _guard_db_path(db_path: Path) -> None:
    if db_path.exists() or db_path.is_symlink():
        st = os.lstat(db_path)
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"refusing symlink database path: {db_path}")
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing non-regular database path: {db_path}")
    for suffix in ("-wal", "-shm"):
        companion = Path(str(db_path) + suffix)
        if companion.exists() or companion.is_symlink():
            if stat.S_ISLNK(os.lstat(companion).st_mode):
                raise ValueError(f"refusing symlink WAL/SHM file: {companion}")


def _enforce_0600(db_path: Path) -> None:
    if os.name == "nt":
        return
    for candidate in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
        if candidate.exists() and not candidate.is_symlink():
            os.chmod(candidate, 0o600)


class TelemetryStore:
    """SQLite WAL store for AI Subscription Manager telemetry."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt" and not self.db_path.parent.is_symlink():
            try:
                os.chmod(self.db_path.parent, 0o700)
            except PermissionError:
                pass
        _guard_db_path(self.db_path)

        # Ensure new DB file is created atomically with 0600 and O_NOFOLLOW
        if not self.db_path.exists():
            flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(self.db_path), flags, 0o600)
            os.close(fd)

        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        _enforce_0600(self.db_path)

    def close(self) -> None:
        _enforce_0600(self.db_path)
        self.conn.close()

    def __enter__(self) -> "TelemetryStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def file_needs_scan(self, path: Path) -> bool:
        st = os.lstat(path)
        row = self.conn.execute(
            "SELECT mtime_ns, size_bytes FROM scan_checkpoints WHERE file_path = ?",
            (str(path.resolve()),),
        ).fetchone()
        if row is None:
            return True
        return int(row["mtime_ns"]) != st.st_mtime_ns or int(row["size_bytes"]) != st.st_size

    def mark_file_scanned(self, path: Path, now_iso: str) -> None:
        st = os.lstat(path)
        self.conn.execute(
            """
            INSERT INTO scan_checkpoints (file_path, mtime_ns, size_bytes, scanned_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                mtime_ns = excluded.mtime_ns,
                size_bytes = excluded.size_bytes,
                scanned_at = excluded.scanned_at
            """,
            (str(path.resolve()), st.st_mtime_ns, st.st_size, now_iso),
        )

    def replace_source_usage(
        self,
        source: str,
        provider_rows: list[dict[str, Any]],
        model_rows: list[dict[str, Any]],
        now_iso: str,
    ) -> None:
        """Atomically replace daily aggregates for one collector source (idempotent re-scans)."""
        self.conn.execute("DELETE FROM provider_usage_daily WHERE source = ?", (source,))
        self.conn.execute("DELETE FROM model_usage_daily WHERE source = ?", (source,))
        self.conn.executemany(
            """
            INSERT INTO provider_usage_daily (
                day, provider, source, sessions, requests,
                input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r["day"],
                    r["provider"],
                    source,
                    int(r.get("sessions", 0)),
                    int(r.get("requests", 0)),
                    int(r.get("input_tokens", 0)),
                    int(r.get("output_tokens", 0)),
                    int(r.get("cache_read_tokens", 0)),
                    int(r.get("cache_write_tokens", 0)),
                    now_iso,
                )
                for r in provider_rows
            ],
        )
        self.conn.executemany(
            """
            INSERT INTO model_usage_daily (
                day, provider, model, source, requests,
                input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    r["day"],
                    r["provider"],
                    r["model"],
                    source,
                    int(r.get("requests", 0)),
                    int(r.get("input_tokens", 0)),
                    int(r.get("output_tokens", 0)),
                    int(r.get("cache_read_tokens", 0)),
                    int(r.get("cache_write_tokens", 0)),
                    now_iso,
                )
                for r in model_rows
            ],
        )
        self.conn.commit()
        _enforce_0600(self.db_path)

    def upsert_quota_samples(self, samples: list[dict[str, Any]]) -> int:
        inserted = 0
        for s in samples:
            cur = self.conn.execute(
                """
                INSERT INTO quota_samples (
                    captured_at, provider, window_name, used_pct, remaining_pct, resets_at, status, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(captured_at, provider, window_name, source) DO UPDATE SET
                    used_pct = excluded.used_pct,
                    remaining_pct = excluded.remaining_pct,
                    resets_at = excluded.resets_at,
                    status = excluded.status
                """,
                (
                    s["captured_at"],
                    s["provider"],
                    s["window_name"],
                    s.get("used_pct"),
                    s.get("remaining_pct"),
                    s.get("resets_at"),
                    s["status"],
                    s["source"],
                ),
            )
            inserted += cur.rowcount
        self.conn.commit()
        _enforce_0600(self.db_path)
        return inserted

    def query_provider_usage(self, days: int = 30, today: datetime.date | None = None) -> list[dict[str, Any]]:
        ref = today or datetime.date.today()
        start_day = (ref - datetime.timedelta(days=max(1, days) - 1)).isoformat()
        end_day = ref.isoformat()
        rows = self.conn.execute(
            """
            SELECT provider,
                   SUM(sessions) AS sessions,
                   SUM(requests) AS requests,
                   SUM(input_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(cache_read_tokens) AS cache_read_tokens,
                   SUM(cache_write_tokens) AS cache_write_tokens,
                   COUNT(DISTINCT day) AS active_days,
                   MAX(day) AS last_day
            FROM provider_usage_daily
            WHERE day >= ? AND day <= ?
            GROUP BY provider
            ORDER BY provider ASC
            """,
            (start_day, end_day),
        ).fetchall()
        return [dict(r) for r in rows]

    def query_model_usage(self, days: int = 30, today: datetime.date | None = None) -> list[dict[str, Any]]:
        ref = today or datetime.date.today()
        start_day = (ref - datetime.timedelta(days=max(1, days) - 1)).isoformat()
        end_day = ref.isoformat()
        rows = self.conn.execute(
            """
            SELECT provider,
                   model,
                   SUM(requests) AS requests,
                   SUM(input_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(cache_read_tokens) AS cache_read_tokens,
                   SUM(cache_write_tokens) AS cache_write_tokens,
                   MAX(day) AS last_day
            FROM model_usage_daily
            WHERE day >= ? AND day <= ?
            GROUP BY provider, model
            ORDER BY provider ASC, model ASC
            """,
            (start_day, end_day),
        ).fetchall()
        return [dict(r) for r in rows]

    def query_latest_quotas(self) -> dict[str, list[dict[str, Any]]]:
        rows = self.conn.execute(
            """
            SELECT q.*
            FROM quota_samples q
            INNER JOIN (
                SELECT provider, window_name, MAX(captured_at) AS max_ts
                FROM quota_samples
                GROUP BY provider, window_name
            ) latest
              ON q.provider = latest.provider
             AND q.window_name = latest.window_name
             AND q.captured_at = latest.max_ts
            ORDER BY q.provider ASC, q.window_name ASC
            """
        ).fetchall()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            d = dict(row)
            grouped.setdefault(d["provider"], []).append(d)
        return grouped

    def scanned_sources(self) -> set[str]:
        rows = self.conn.execute("SELECT DISTINCT source FROM provider_usage_daily").fetchall()
        return {str(r["source"]) for r in rows}
