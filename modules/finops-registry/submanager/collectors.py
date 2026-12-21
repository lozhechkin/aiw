"""Read-only local CLI usage log collectors, quota snapshot importer & billing receipt filter.

Extracts ONLY timestamps, provider, model, session/request counters, and token counts.
Zero prompt text, completion text, email bodies, or credentials are retained.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import sqlite3
import stat
from typing import Any

from registry_check import parse_date
from submanager.pricing import check_regular_non_symlink

MAX_LOG_BYTES = 64 * 1024 * 1024
QUOTA_STATUSES = ("ok", "warning", "exhausted", "unavailable")


def _extract_day(raw_ts: Any) -> str | None:
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        ts_val = float(raw_ts)
        if ts_val > 1e12:
            ts_val /= 1000.0
        try:
            return datetime.datetime.fromtimestamp(ts_val, tz=datetime.timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(raw_ts).strip()
    if len(text) >= 10 and parse_date(text[:10]) is not None:
        return text[:10]
    return None


def _safe_int(value: Any) -> int:
    try:
        iv = int(value or 0)
        return iv if iv >= 0 else 0
    except (TypeError, ValueError):
        return 0


class _Aggregator:
    """In-memory daily provider & model token counter accumulator."""

    def __init__(self) -> None:
        self.providers: dict[tuple[str, str], dict[str, Any]] = {}
        self.models: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._sessions_seen: dict[tuple[str, str], set[str]] = {}

    def add(
        self,
        *,
        day: str,
        provider: str,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        requests: int = 1,
        session_id: str | None = None,
    ) -> None:
        prov = provider.strip().lower()
        mod = (model or "unknown").strip()
        pkey = (day, prov)
        prow = self.providers.setdefault(
            pkey,
            {
                "day": day,
                "provider": prov,
                "sessions": 0,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        )
        prow["requests"] += max(0, requests)
        prow["input_tokens"] += max(0, input_tokens)
        prow["output_tokens"] += max(0, output_tokens)
        prow["cache_read_tokens"] += max(0, cache_read_tokens)
        prow["cache_write_tokens"] += max(0, cache_write_tokens)
        if session_id:
            seen = self._sessions_seen.setdefault(pkey, set())
            if session_id not in seen:
                seen.add(session_id)
                prow["sessions"] = len(seen)

        mkey = (day, prov, mod)
        mrow = self.models.setdefault(
            mkey,
            {
                "day": day,
                "provider": prov,
                "model": mod,
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
            },
        )
        mrow["requests"] += max(0, requests)
        mrow["input_tokens"] += max(0, input_tokens)
        mrow["output_tokens"] += max(0, output_tokens)
        mrow["cache_read_tokens"] += max(0, cache_read_tokens)
        mrow["cache_write_tokens"] += max(0, cache_write_tokens)

    def rows(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return list(self.providers.values()), list(self.models.values())


def _iter_safe_files(root: Path, pattern: str) -> list[Path]:
    if not root.exists():
        return []
    if stat.S_ISLNK(os.lstat(root).st_mode):
        raise ValueError(f"refusing symlink log directory: {root}")
    if root.is_file():
        check_regular_non_symlink(root, MAX_LOG_BYTES)
        return [root]
    found: list[Path] = []
    for path in sorted(root.rglob(pattern)):
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        if st.st_size > MAX_LOG_BYTES:
            continue
        found.append(path)
    return found


def collect_codex(codex_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan Codex CLI rollout-*.jsonl session logs for token usage metadata only."""
    agg = _Aggregator()
    for path in _iter_safe_files(codex_dir, "rollout-*.jsonl"):
        session_model = "gpt-5-codex"
        session_id = path.stem
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                if ev.get("type") == "session_meta" and payload.get("model"):
                    session_model = str(payload["model"])
                    continue
                if ev.get("model"):
                    session_model = str(ev["model"])
                usage = None
                if ev.get("type") == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                    usage = info.get("last_token_usage") or info.get("total_token_usage")
                elif isinstance(ev.get("usage"), dict):
                    usage = ev["usage"]
                if not isinstance(usage, dict):
                    continue
                day = _extract_day(ev.get("timestamp") or ev.get("ts") or ev.get("date"))
                if not day:
                    continue
                model = str(ev.get("model") or payload.get("model") or session_model)
                raw_in = _safe_int(usage.get("input_tokens"))
                cached = _safe_int(usage.get("cached_input_tokens") or usage.get("cache_read_tokens"))
                non_cached = max(0, raw_in - cached) if raw_in >= cached else raw_in
                agg.add(
                    day=day,
                    provider="codex",
                    model=model,
                    input_tokens=non_cached,
                    output_tokens=_safe_int(usage.get("output_tokens")),
                    cache_read_tokens=cached,
                    cache_write_tokens=_safe_int(usage.get("cache_write_tokens")),
                    requests=1,
                    session_id=session_id,
                )
    return agg.rows()


def collect_claude_ccusage(ccusage_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan Claude Code / ccusage JSON export (daily or sessions structure)."""
    agg = _Aggregator()
    files = _iter_safe_files(ccusage_path, "*.json")
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = []
        if isinstance(data, dict):
            entries = data.get("daily") or data.get("sessions") or []
        elif isinstance(data, list):
            entries = data
        for idx, item in enumerate(entries):
            if not isinstance(item, dict):
                continue
            day = _extract_day(item.get("date") or item.get("day") or item.get("timestamp"))
            if not day:
                continue
            session_id = str(item.get("sessionId") or f"{path.stem}-{day}-{idx}")
            breakdowns = item.get("modelBreakdowns")
            if isinstance(breakdowns, list) and breakdowns:
                for mb in breakdowns:
                    if not isinstance(mb, dict):
                        continue
                    agg.add(
                        day=day,
                        provider="claude",
                        model=str(mb.get("modelName") or mb.get("model") or "claude-unknown"),
                        input_tokens=_safe_int(mb.get("inputTokens") or mb.get("input_tokens")),
                        output_tokens=_safe_int(mb.get("outputTokens") or mb.get("output_tokens")),
                        cache_read_tokens=_safe_int(mb.get("cacheReadTokens") or mb.get("cache_read_tokens")),
                        cache_write_tokens=_safe_int(mb.get("cacheCreationTokens") or mb.get("cache_write_tokens")),
                        requests=_safe_int(mb.get("requests") or 1),
                        session_id=session_id,
                    )
            else:
                agg.add(
                    day=day,
                    provider="claude",
                    model=str(item.get("model") or "claude-unknown"),
                    input_tokens=_safe_int(item.get("inputTokens") or item.get("input_tokens")),
                    output_tokens=_safe_int(item.get("outputTokens") or item.get("output_tokens")),
                    cache_read_tokens=_safe_int(item.get("cacheReadTokens") or item.get("cache_read_tokens")),
                    cache_write_tokens=_safe_int(item.get("cacheCreationTokens") or item.get("cache_write_tokens")),
                    requests=_safe_int(item.get("requests") or 1),
                    session_id=session_id,
                )
    return agg.rows()


def collect_opencode(opencode_db: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan OpenCode local SQLite DB in strict read-only mode (token metadata only)."""
    if not opencode_db.exists():
        return [], []
    check_regular_non_symlink(opencode_db, MAX_LOG_BYTES)
    agg = _Aggregator()
    conn = sqlite3.connect(f"file:{opencode_db.resolve()}?mode=ro", uri=True)
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "message" not in tables:
            return [], []
        cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(message)").fetchall()
        }
        if "data" not in cols:
            return [], []
        ts_col = "time_created" if "time_created" in cols else None
        sess_col = "session_id" if "session_id" in cols else None
        select_cols = ["data"]
        if ts_col:
            select_cols.append(ts_col)
        if sess_col:
            select_cols.append(sess_col)
        for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM message"):
            raw_json = row[0]
            if not raw_json:
                continue
            try:
                meta = json.loads(raw_json)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(meta, dict):
                continue
            tokens = meta.get("tokens")
            if not isinstance(tokens, dict):
                continue
            ts_val = row[1] if ts_col else meta.get("time", {}).get("created")
            day = _extract_day(ts_val)
            if not day:
                continue
            cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
            sess = str(row[2] if (ts_col and sess_col) else (row[1] if sess_col else "opencode"))
            agg.add(
                day=day,
                provider=str(meta.get("providerID") or "opencode").lower(),
                model=str(meta.get("modelID") or "opencode-unknown"),
                input_tokens=_safe_int(tokens.get("input")),
                output_tokens=_safe_int(tokens.get("output")),
                cache_read_tokens=_safe_int(cache.get("read")),
                cache_write_tokens=_safe_int(cache.get("write")),
                requests=1,
                session_id=sess,
            )
    finally:
        conn.close()
    return agg.rows()


def collect_kimi(kimi_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan Kimi Code wire.jsonl logs for token usage metadata only."""
    agg = _Aggregator()
    for path in _iter_safe_files(kimi_dir, "wire.jsonl"):
        session_id = path.parent.name or path.stem
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                usage = ev.get("usage") or (ev.get("payload") or {}).get("usage")
                if not isinstance(usage, dict):
                    continue
                day = _extract_day(ev.get("timestamp") or ev.get("ts") or ev.get("date"))
                if not day:
                    continue
                agg.add(
                    day=day,
                    provider="kimi",
                    model=str(ev.get("model") or (ev.get("payload") or {}).get("model") or "kimi-k2"),
                    input_tokens=_safe_int(usage.get("input_tokens") or usage.get("prompt_tokens")),
                    output_tokens=_safe_int(usage.get("output_tokens") or usage.get("completion_tokens")),
                    cache_read_tokens=_safe_int(usage.get("cache_read_tokens") or usage.get("cached_tokens")),
                    cache_write_tokens=_safe_int(usage.get("cache_write_tokens")),
                    requests=1,
                    session_id=session_id,
                )
    return agg.rows()


def collect_ollama(ollama_path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan local $0 Ollama / self-hosted JSONL usage logs (token counts only)."""
    agg = _Aggregator()
    for path in _iter_safe_files(ollama_path, "*.jsonl"):
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                day = _extract_day(ev.get("timestamp") or ev.get("ts") or ev.get("date"))
                if not day:
                    continue
                inp = _safe_int(ev.get("prompt_eval_count") or ev.get("input_tokens"))
                out = _safe_int(ev.get("eval_count") or ev.get("output_tokens"))
                if inp == 0 and out == 0:
                    continue
                agg.add(
                    day=day,
                    provider=str(ev.get("provider") or "ollama").lower(),
                    model=str(ev.get("model") or "local-ollama"),
                    input_tokens=inp,
                    output_tokens=out,
                    requests=1,
                    session_id=str(ev.get("session_id") or f"ollama-{day}"),
                )
    return agg.rows()


def collect_generic_jsonl(jsonl_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan provider-agnostic JSONL logs (`ts`/`date`, `provider`, `model`, token counts)."""
    agg = _Aggregator()
    for path in _iter_safe_files(jsonl_dir, "*.jsonl"):
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                day = _extract_day(ev.get("date") or ev.get("ts") or ev.get("timestamp"))
                provider = str(ev.get("provider") or "").strip().lower()
                if not day or not provider:
                    continue
                agg.add(
                    day=day,
                    provider=provider,
                    model=str(ev.get("model") or f"{provider}-unknown"),
                    input_tokens=_safe_int(ev.get("input_tokens")),
                    output_tokens=_safe_int(ev.get("output_tokens")),
                    cache_read_tokens=_safe_int(ev.get("cache_read_tokens")),
                    cache_write_tokens=_safe_int(ev.get("cache_write_tokens")),
                    requests=_safe_int(ev.get("requests") or 1),
                    session_id=str(ev.get("session_id") or f"{provider}-{day}"),
                )
    return agg.rows()


def load_quota_snapshots(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate and load pluggable quota snapshots (`quota-snapshot.schema.json` contract)."""
    check_regular_non_symlink(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    if not isinstance(data, dict) or data.get("schema") != "aiwa-quota-snapshot-v1":
        return [], ["quota snapshot must be an object with schema='aiwa-quota-snapshot-v1'"]
    raw_samples = data.get("samples")
    if not isinstance(raw_samples, list):
        return [], ["quota snapshot must contain a 'samples' list"]

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_samples, 1):
        if not isinstance(item, dict):
            problems.append(f"sample {idx}: expected object")
            continue
        provider = str(item.get("provider") or "").strip().lower()
        window_name = str(item.get("window_name") or "").strip()
        captured_at = str(item.get("captured_at") or "").strip()
        status = str(item.get("status") or "").strip().lower()
        source = str(item.get("source") or "external-adapter").strip()
        if not provider or not window_name or not captured_at:
            problems.append(f"sample {idx}: provider, window_name, and captured_at are required")
            continue
        if status not in QUOTA_STATUSES:
            problems.append(f"sample {idx}: invalid status '{status}'")
            continue
        used_pct = item.get("used_pct")
        rem_pct = item.get("remaining_pct")
        if used_pct is not None:
            used_pct = float(used_pct)
            if not (0.0 <= used_pct <= 100.0):
                problems.append(f"sample {idx}: used_pct must be 0..100")
                continue
        if rem_pct is not None:
            rem_pct = float(rem_pct)
            if not (0.0 <= rem_pct <= 100.0):
                problems.append(f"sample {idx}: remaining_pct must be 0..100")
                continue
        if used_pct is not None and rem_pct is None:
            rem_pct = round(100.0 - used_pct, 2)
        normalized.append(
            {
                "captured_at": captured_at,
                "provider": provider,
                "window_name": window_name,
                "used_pct": used_pct,
                "remaining_pct": rem_pct,
                "resets_at": str(item.get("resets_at") or "").strip() or None,
                "status": status,
                "source": source,
            }
        )
    return normalized, problems


def filter_billing_receipts(
    path: Path,
    allowed_domains: set[str],
) -> dict[str, Any]:
    """Privacy-bounded receipt importer: allowlists sender domain & drops subject/body."""
    check_regular_non_symlink(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_items = data.get("receipts") if isinstance(data, dict) else data
    if not isinstance(raw_items, list):
        raise ValueError("receipts input must be a JSON list or object with 'receipts' list")
    norm_domains = {d.strip().lower().lstrip("@") for d in allowed_domains if d.strip()}
    if not norm_domains:
        raise ValueError("at least one --allow-domain is required for privacy-bounded receipt import")

    accepted: list[dict[str, Any]] = []
    skipped = 0
    for item in raw_items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        sender = str(item.get("sender") or "").strip().lower()
        domain = sender.split("@", 1)[1] if "@" in sender else ""
        if not domain or domain not in norm_domains:
            skipped += 1
            continue
        amount = float(item.get("amount") or 0.0)
        currency = str(item.get("currency") or "USD").strip().upper()
        billed_at = _extract_day(item.get("billed_at") or item.get("date"))
        renewal_date = _extract_day(item.get("renewal_date"))
        if amount < 0 or not billed_at:
            skipped += 1
            continue
        # Strictly retain ONLY minimal billing metadata — never subject, body, or sender email
        accepted.append(
            {
                "vendor_domain": domain,
                "vendor": str(item.get("vendor") or domain).strip(),
                "provider": str(item.get("provider") or item.get("vendor") or domain).strip().lower(),
                "plan": str(item.get("plan") or "subscription").strip(),
                "amount": round(amount, 2),
                "currency": currency,
                "billed_at": billed_at,
                "renewal_date": renewal_date,
            }
        )
    return {"accepted": accepted, "skipped": skipped, "allowed_domains": sorted(norm_domains)}
