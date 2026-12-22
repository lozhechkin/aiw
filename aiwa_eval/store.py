"""Symlink-safe 0600 SQLite WAL storage and Model Drift detection for AIWA Meta-Eval."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
from typing import Any, Iterator
import urllib.parse

DEFAULT_EVAL_DB = Path.home() / ".local" / "state" / "aiwa" / "eval.db"
_UMASK_LOCK = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_runs (
    id TEXT PRIMARY KEY,
    suite_name TEXT NOT NULL,
    budget_mode TEXT NOT NULL,
    providers_json TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS eval_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    category TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    passed INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0.0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    usage_confidence TEXT NOT NULL DEFAULT 'none',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS eval_blind_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    category TEXT NOT NULL,
    winner_provider TEXT NOT NULL,
    loser_provider TEXT NOT NULL,
    judge_provider TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_eval_res_run ON eval_results(run_id);
CREATE INDEX IF NOT EXISTS idx_eval_res_prov_cat ON eval_results(provider, category, created_at);
"""


def utc_now_iso(now_iso: str = "") -> str:
    if now_iso:
        return now_iso
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chmod_0600_nofollow(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"refusing symlink path: {path}")
    if not path.exists():
        return
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"refusing non-regular file: {path}")
        if stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


class EvalStore:
    """Durable 0600 SQLite WAL store for Golden-Suite runs, blind votes, and drift alerts."""

    def __init__(self, db_path: Path | str = DEFAULT_EVAL_DB, *, create: bool = False) -> None:
        self.db_path = Path(db_path)
        self._schema_ready = False
        if create:
            self._init_schema()

    def _guard_symlinks(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            cand = Path(f"{self.db_path}{suffix}")
            if cand.is_symlink():
                raise OSError(f"refusing symlink eval DB path: {cand}")

    def _harden_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            cand = Path(f"{self.db_path}{suffix}")
            if cand.is_symlink() or cand.exists():
                _chmod_0600_nofollow(cand)

    @contextmanager
    def connect_ro(self) -> Iterator[sqlite3.Connection | None]:
        """Open existing eval DB read-only without creating files or directories."""
        self._guard_symlinks()
        if self.db_path.parent.is_symlink():
            raise OSError(f"refusing symlink eval DB parent: {self.db_path.parent}")
        if not self.db_path.is_file():
            yield None
            return
        uri = f"file:{urllib.parse.quote(str(self.db_path), safe='/')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self._guard_symlinks()
        if self.db_path.parent.is_symlink():
            raise OSError(f"refusing symlink eval DB parent: {self.db_path.parent}")
        parent_existed = self.db_path.parent.exists()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if not parent_existed:
            try:
                if not self.db_path.parent.is_symlink():
                    os.chmod(self.db_path.parent, 0o700)
            except OSError:
                pass
        conn: sqlite3.Connection | None = None
        with _UMASK_LOCK:
            old_umask = os.umask(0o077)
            try:
                conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                self._harden_files()
            except Exception:
                if conn is not None:
                    conn.close()
                raise
            finally:
                os.umask(old_umask)
        try:
            yield conn
        finally:
            try:
                self._harden_files()
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(_SCHEMA)
            self._harden_files()
        self._schema_ready = True

    def _ensure_schema(self) -> None:
        if not self._schema_ready or not self.db_path.is_file():
            self._init_schema()

    def save_run(
        self,
        *,
        suite_name: str,
        budget_mode: str,
        providers: list[str],
        results: list[dict[str, Any]],
        summary: dict[str, Any],
        now_iso: str = "",
    ) -> str:
        self._ensure_schema()
        run_id = f"eval_{secrets.token_hex(5)}"
        ts = utc_now_iso(now_iso)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO eval_runs (id, suite_name, budget_mode, providers_json, summary_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, suite_name, budget_mode, json.dumps(providers), json.dumps(summary, ensure_ascii=False), ts),
                )
                for r in results:
                    conn.execute(
                        """INSERT INTO eval_results
                           (run_id, case_id, category, provider, model, passed, score, duration_ms,
                            tokens_in, tokens_out, usage_confidence, detail_json, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            str(r.get("case_id") or ""),
                            str(r.get("category") or ""),
                            str(r.get("provider") or ""),
                            str(r.get("model") or ""),
                            1 if r.get("passed") else 0,
                            round(float(r.get("score") or 0.0), 4),
                            max(0, int(r.get("duration_ms") or 0)),
                            max(0, int(r.get("tokens_in") or 0)),
                            max(0, int(r.get("tokens_out") or 0)),
                            str(r.get("usage_confidence") or "none"),
                            json.dumps(r.get("detail") or {}, ensure_ascii=False),
                            ts,
                        ),
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return run_id

    def record_blind_vote(
        self,
        *,
        case_id: str,
        category: str,
        winner_provider: str,
        loser_provider: str,
        judge_provider: str,
        note: str = "",
        now_iso: str = "",
    ) -> None:
        w = str(winner_provider or "").strip().lower()
        l = str(loser_provider or "").strip().lower()
        j = str(judge_provider or "").strip().lower()
        if not w or not l or not j or w == l:
            raise ValueError("invalid blind vote providers: winner, loser, and judge must be non-empty and distinct")
        if j in {w, l}:
            raise ValueError("anti-bias violation: judge_provider must differ from both candidates")
        self._ensure_schema()
        ts = utc_now_iso(now_iso)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT INTO eval_blind_votes
                       (case_id, category, winner_provider, loser_provider, judge_provider, note, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (case_id, category, w, l, j, note[:300], ts),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def list_runs(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect_ro() as conn:
            if conn is None:
                return []
            try:
                rows = conn.execute("SELECT * FROM eval_runs ORDER BY created_at DESC LIMIT ?", (max(1, min(100, limit)),)).fetchall()
            except sqlite3.Error:
                return []
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["providers"] = json.loads(d.pop("providers_json") or "[]")
            d["summary"] = json.loads(d.pop("summary_json") or "{}")
            out.append(d)
        return out

    def latest_capability_scores(self) -> dict[str, dict[str, dict[str, Any]]]:
        """Return latest run score per (provider -> category -> {avg_score, pass_rate, cases})."""
        with self.connect_ro() as conn:
            if conn is None:
                return {}
            try:
                rows = conn.execute(
                    """SELECT r.provider, r.category, r.run_id,
                              AVG(r.score) AS avg_score, AVG(r.passed) AS pass_rate,
                              AVG(r.duration_ms) AS avg_duration_ms, COUNT(*) AS cases, MAX(r.created_at) AS ts
                       FROM eval_results r
                       GROUP BY r.provider, r.category, r.run_id
                       ORDER BY ts DESC, MAX(r.id) DESC"""
                ).fetchall()
            except sqlite3.Error:
                return {}
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for row in rows:
            p = row["provider"]
            c = row["category"]
            if p in out and c in out[p]:
                continue
            out.setdefault(p, {})[c] = {
                "run_id": row["run_id"],
                "avg_score": round(float(row["avg_score"] or 0.0), 3),
                "pass_rate": round(float(row["pass_rate"] or 0.0), 3),
                "avg_duration_ms": int(row["avg_duration_ms"] or 0),
                "cases": int(row["cases"] or 0),
                "created_at": row["ts"],
            }
        return out

    def detect_drift(self, *, drop_threshold: float = 0.10) -> list[dict[str, Any]]:
        """Detect model drift where latest run score drops >= drop_threshold vs prior rolling baseline."""
        if not isinstance(drop_threshold, (int, float)) or isinstance(drop_threshold, bool) or not math.isfinite(float(drop_threshold)) or float(drop_threshold) <= 0:
            raise ValueError("drop_threshold must be a finite number > 0")
        with self.connect_ro() as conn:
            if conn is None:
                return []
            try:
                rows = conn.execute(
                    """SELECT provider, category, run_id, AVG(score) AS avg_score, MAX(created_at) AS ts
                       FROM eval_results
                       GROUP BY provider, category, run_id
                       ORDER BY provider, category, ts DESC, MAX(id) DESC"""
                ).fetchall()
            except sqlite3.Error:
                return []
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for r in rows:
            grouped.setdefault((r["provider"], r["category"]), []).append(dict(r))

        alerts: list[dict[str, Any]] = []
        for (prov, cat), series in sorted(grouped.items()):
            if len(series) < 2:
                continue
            latest = float(series[0]["avg_score"] or 0.0)
            prev_vals = [float(x["avg_score"] or 0.0) for x in series[1:5]]
            baseline = sum(prev_vals) / len(prev_vals)
            delta = round(latest - baseline, 4)
            if delta <= -abs(drop_threshold):
                alerts.append(
                    {
                        "severity": "DRIFT_ALERT",
                        "provider": prov,
                        "category": cat,
                        "latest_run_id": series[0]["run_id"],
                        "latest_score": round(latest, 3),
                        "baseline_score": round(baseline, 3),
                        "delta": round(delta, 3),
                        "samples_in_baseline": len(prev_vals),
                    }
                )
        return alerts
