#!/usr/bin/env python3
"""Dynamic multi-provider + local LLM routing engine for AIWA.

Pure Python 3.9+ standard library (zero external dependencies). Ranks a
declarative pool of $0 local Ollama nodes, prepaid subscription APIs, official
CLI subscription lanes, and opt-in PAYG backends using multi-factor scoring and
fail-closed safety gates.

Signals consumed (all read-only, zero secrets):
  - Declarative pool registry: YAML or JSON (see llm-pool.example.yaml)
  - Optional live quota & local node health snapshot: JSON (see quotas.example.json)
  - Optional 30-day provider utilization & monthly spend: SQLite read-only DB
  - Optional rolling 15-minute backend error stats & active cooldowns

Fail-closed invariants:
  - sensitivity == "secret" (or any unknown sensitivity) is NEVER routed.
  - personal / workspace-private / confidential require trusted_pool == true
    and backend.max_sensitivity >= request.sensitivity.
  - OAuth CLI subscriptions (policy_status == "cli-only-no-proxy") are NEVER
    selected unless caller_mode == "cli_worker".
  - payg and prepaid-grant backends require explicit opt-in (allow_payg /
    allow_prepaid_grant).
  - Hard quota fuse: any non-local provider with worst-window usage >=
    quota_fuse_pct (default 92%) or unauthenticated status is excluded.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
from typing import Any
import urllib.parse


DEFAULT_POOL_PATH = Path(__file__).resolve().parent / "llm-pool.example.yaml"
MAX_CONFIG_BYTES = 1 * 1024 * 1024
MAX_QUOTAS_BYTES = 2 * 1024 * 1024

SENSITIVITY_LEVELS: dict[str, int] = {
    "public": 0,
    "synthetic": 0,
    "personal": 1,
    "workspace-private": 2,
    "confidential": 3,
    "secret": 4,
}

VALID_TASK_CLASSES = ("fast", "balanced", "deep", "code", "vision", "json", "long_context")
VALID_COMPLEXITIES = ("low", "medium", "high")
VALID_MODALITIES = ("text", "vision", "audio_transcript")
VALID_LATENCY_SLAS = ("realtime", "interactive", "background")
VALID_CALLER_MODES = ("http_proxy", "cli_worker")
VALID_LANES = (
    "http_local",
    "http_prepaid_api",
    "cli_subscription",
    "http_prepaid_grant",
    "http_payg",
)
VALID_BILLING_MODES = ("free-local", "subscription-api", "subscription-cli", "prepaid-grant", "payg")
VALID_POLICY_STATUSES = ("sanctioned", "cli-only-no-proxy", "requires-opt-in")

EXPECTED_LANE_FOR_BILLING: dict[str, str] = {
    "free-local": "http_local",
    "subscription-api": "http_prepaid_api",
    "subscription-cli": "cli_subscription",
    "prepaid-grant": "http_prepaid_grant",
    "payg": "http_payg",
}

LATENCY_TARGETS_MS: dict[str, float] = {
    "realtime": 2500.0,
    "interactive": 6000.0,
    "background": 30000.0,
}

COMPLEXITY_WEIGHTS: dict[str, tuple[float, float, float, float]] = {
    # (quality, latency, quota_efficiency, cost_preference)
    "low": (0.30, 0.25, 0.15, 0.30),
    "medium": (0.45, 0.20, 0.20, 0.15),
    "high": (0.60, 0.10, 0.25, 0.05),
}

BILLING_COST_SCORE: dict[str, float] = {
    "free-local": 1.00,
    "subscription-api": 0.85,
    "subscription-cli": 0.80,
    "prepaid-grant": 0.45,
    "payg": 0.15,
}

DEFAULT_PROFILE_PRESETS: dict[str, dict[str, Any]] = {
    "aiwa-auto": {"task_class": "balanced", "complexity": "medium", "modality": "text", "latency_sla": "interactive", "only_free_local": False},
    "aiwa-fast": {"task_class": "fast", "complexity": "low", "modality": "text", "latency_sla": "realtime", "only_free_local": False},
    "aiwa-smart": {"task_class": "deep", "complexity": "high", "modality": "text", "latency_sla": "interactive", "only_free_local": False},
    "aiwa-deep": {"task_class": "deep", "complexity": "high", "modality": "text", "latency_sla": "background", "only_free_local": False},
    "aiwa-code": {"task_class": "code", "complexity": "high", "modality": "text", "latency_sla": "background", "only_free_local": False},
    "aiwa-vision": {"task_class": "vision", "complexity": "medium", "modality": "vision", "latency_sla": "interactive", "only_free_local": False},
    "aiwa-local": {"task_class": "balanced", "complexity": "low", "modality": "text", "latency_sla": "interactive", "only_free_local": True},
}

_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(?:[ ]+(.*))?$")
_RESET_TOKEN_RE = re.compile(
    r"(?<!\d)(\d+)\s*(months?|mo|weeks?|w|days?|d|hours?|hrs?|h|mins?|minutes?|m)(?![a-z])",
    re.IGNORECASE,
)
_LABEL_HOURS_RE = re.compile(r"(?<!\d)(\d+)\s*h(?![a-z])", re.IGNORECASE)
_LABEL_DAYS_RE = re.compile(r"(?<!\d)(\d+)\s*d(?![a-z])", re.IGNORECASE)
_LABEL_WEEKS_RE = re.compile(r"(?<!\d)(\d+)\s*w(?![a-z])", re.IGNORECASE)


class PoolConfigError(ValueError):
    """Raised when a declarative LLM pool YAML/JSON file cannot be parsed."""


def _parse_yaml_scalar(raw: str) -> str:
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return ""
    if raw[0] in "\"'":
        quote = raw[0]
        end = raw.find(quote, 1)
        if end == -1:
            raise PoolConfigError(f"unclosed quote: {raw}")
        return raw[1:end]
    cut = raw.find(" #")
    if cut != -1:
        raw = raw[:cut]
    return raw.strip()


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse a clean subset of YAML (mappings, lists, scalars) with zero third-party deps."""
    lines: list[list[Any]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("\ufeff"):
            raw = raw[1:]
        head = raw[: len(raw) - len(raw.lstrip())]
        if "\t" in head:
            raise PoolConfigError(f"line {number}: tabs are not allowed in indentation")
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append([number, len(raw) - len(raw.lstrip(" ")), stripped])

    state = {"i": 0}

    def at_end() -> bool:
        return state["i"] >= len(lines)

    def is_item(content: str) -> bool:
        return content == "-" or content.startswith("- ")

    def parse_block(indent: int) -> Any:
        content = lines[state["i"]][2]
        return parse_list(indent) if is_item(content) else parse_map(indent)

    def parse_map(indent: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while not at_end():
            number, ind, content = lines[state["i"]]
            if ind < indent or (ind == indent and is_item(content)):
                break
            if ind > indent:
                raise PoolConfigError(f"line {number}: unexpected indentation")
            match = _KEY_RE.match(content)
            if not match:
                raise PoolConfigError(f"line {number}: expected 'key: value'")
            key, rest = match.group(1), match.group(2)
            state["i"] += 1
            rest = "" if rest is None else rest.strip()
            if rest == "" or rest.startswith("#"):
                if not at_end() and lines[state["i"]][1] > indent:
                    result[key] = parse_block(lines[state["i"]][1])
                elif not at_end() and lines[state["i"]][1] == indent and is_item(lines[state["i"]][2]):
                    result[key] = parse_list(indent)
                else:
                    result[key] = ""
            else:
                result[key] = _parse_yaml_scalar(rest)
        return result

    def parse_list(indent: int) -> list[Any]:
        result: list[Any] = []
        while not at_end():
            number, ind, content = lines[state["i"]]
            if ind != indent or not is_item(content):
                break
            after = content[1:]
            rest = after.lstrip(" ")
            if rest == "" or rest.startswith("#"):
                state["i"] += 1
                if not at_end() and lines[state["i"]][1] > indent:
                    result.append(parse_block(lines[state["i"]][1]))
                else:
                    result.append("")
            elif _KEY_RE.match(rest):
                inner = indent + 1 + (len(after) - len(rest))
                lines[state["i"]] = [number, inner, rest]
                result.append(parse_map(inner))
            else:
                state["i"] += 1
                result.append(_parse_yaml_scalar(rest))
        return result

    if at_end():
        return {}
    data = parse_block(lines[0][1])
    if not at_end():
        raise PoolConfigError(f"line {lines[state['i']][0]}: trailing unexpected indentation")
    if not isinstance(data, dict):
        raise PoolConfigError("pool config root must be a mapping")
    return data


def _is_strict_bool_value(val: Any) -> bool:
    if isinstance(val, bool):
        return True
    if isinstance(val, str):
        return val.strip().lower() in ("true", "false", "yes", "no")
    return False


def _to_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return bool(val)
    if isinstance(val, float):
        return bool(val) if math.isfinite(val) else default
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "on"):
            return True
        if low in ("false", "no", "0", "off"):
            return False
    return default


def _to_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _to_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return int(f)
    except (TypeError, ValueError, OverflowError):
        return default


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _check_regular_file(path: Path, max_bytes: int | None = None) -> None:
    """Reject missing paths, symlinks, non-regular files, and oversized files."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"refusing symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular file: {path}")
    if max_bytes is not None and st.st_size > max_bytes:
        raise ValueError(f"file exceeds {max_bytes} bytes: {path}")


def parse_reset_in_hours(raw: str | None) -> float | None:
    """Parse short reset_in duration string (e.g. '2d 3h', '1 month', '4h 15m') into hours."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s or s in ("—", "-", "n/a"):
        return None
    total_h = 0.0
    matched = False
    for num_s, unit_raw in _RESET_TOKEN_RE.findall(s):
        n = float(num_s)
        u = unit_raw.lower()
        if u.startswith(("month", "mo")):
            total_h += n * 720.0
        elif u.startswith("week") or u == "w":
            total_h += n * 168.0
        elif u.startswith("d"):
            total_h += n * 24.0
        elif u.startswith("h"):
            total_h += n
        elif u.startswith("min") or u == "m":
            total_h += n / 60.0
        matched = True
    return round(total_h, 3) if matched else None


def infer_window_duration_hours(label: str | None, fallback_hours: float) -> float:
    """Infer window duration in hours from a label (e.g. '5h window', '7d', 'monthly')."""
    s = (label or "").strip().lower()
    m_h = _LABEL_HOURS_RE.search(s)
    if m_h:
        return max(1.0, float(m_h.group(1)))
    m_d = _LABEL_DAYS_RE.search(s)
    if m_d:
        return max(1.0, float(m_d.group(1)) * 24.0)
    m_w = _LABEL_WEEKS_RE.search(s)
    if m_w:
        return max(1.0, float(m_w.group(1)) * 168.0)
    if "week" in s:
        return 168.0
    if "month" in s:
        return 720.0
    return max(fallback_hours, 24.0)


def load_pool_config(path: Path | None = None) -> dict[str, Any]:
    """Load declarative pool config from YAML or JSON with symlink/size checks."""
    p = path if path is not None else DEFAULT_POOL_PATH
    _check_regular_file(p, max_bytes=MAX_CONFIG_BYTES)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        raw = json.loads(text)
    else:
        raw = parse_simple_yaml(text)
    if not isinstance(raw, dict):
        raise PoolConfigError(f"pool config root must be a mapping: {p}")
    return raw


def validate_pool_config(cfg: dict[str, Any]) -> list[str]:
    """Validate declarative LLM pool configuration; returns a list of error strings."""
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["root must be a mapping"]

    defaults_raw = cfg.get("defaults")
    if defaults_raw is not None and not isinstance(defaults_raw, dict):
        errors.append("defaults must be a mapping")
        defaults: dict[str, Any] = {}
    else:
        defaults = defaults_raw or {}

    fuse = _to_float(defaults.get("quota_fuse_pct", 92.0), -1.0)
    if fuse <= 0.0 or fuse > 100.0:
        errors.append(f"defaults.quota_fuse_pct out of range (0, 100]: {defaults.get('quota_fuse_pct')}")
    unk_h = _to_float(defaults.get("unknown_quota_headroom", 0.5), -1.0)
    if unk_h < 0.0 or unk_h > 1.0:
        errors.append(f"defaults.unknown_quota_headroom out of range [0, 1]: {defaults.get('unknown_quota_headroom')}")
    def_sens = str(defaults.get("default_sensitivity", "workspace-private") or "").strip().lower()
    if def_sens not in SENSITIVITY_LEVELS or SENSITIVITY_LEVELS[def_sens] >= SENSITIVITY_LEVELS["secret"]:
        errors.append(f"defaults.default_sensitivity invalid: '{def_sens}'")
    for bkey in ("allow_payg", "allow_prepaid_grant"):
        if bkey in defaults and not _is_strict_bool_value(defaults.get(bkey)):
            errors.append(f"defaults.{bkey} must be boolean")

    profiles_raw = cfg.get("profiles")
    if profiles_raw is not None:
        if not isinstance(profiles_raw, dict):
            errors.append("profiles must be a mapping")
        else:
            for pname, pval in profiles_raw.items():
                if not isinstance(pval, dict):
                    errors.append(f"profiles.{pname} must be a mapping")
                    continue
                tc = str(pval.get("task_class") or "").strip().lower()
                if tc not in VALID_TASK_CLASSES:
                    errors.append(f"profiles.{pname}: invalid task_class '{tc}'")
                cx = str(pval.get("complexity") or "").strip().lower()
                if cx not in VALID_COMPLEXITIES:
                    errors.append(f"profiles.{pname}: invalid complexity '{cx}'")
                md = str(pval.get("modality") or "").strip().lower()
                if md not in VALID_MODALITIES:
                    errors.append(f"profiles.{pname}: invalid modality '{md}'")
                ls = str(pval.get("latency_sla") or "").strip().lower()
                if ls not in VALID_LATENCY_SLAS:
                    errors.append(f"profiles.{pname}: invalid latency_sla '{ls}'")
                if "only_free_local" in pval and not _is_strict_bool_value(pval.get("only_free_local")):
                    errors.append(f"profiles.{pname}: only_free_local must be boolean")

    backends = cfg.get("backends")
    if not isinstance(backends, list) or not backends:
        errors.append("backends must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    for idx, b in enumerate(backends):
        if not isinstance(b, dict):
            errors.append(f"backends[{idx}] must be a mapping")
            continue
        bid = str(b.get("id") or "").strip()
        if not bid:
            errors.append(f"backends[{idx}].id is required")
            continue
        if bid in seen_ids:
            errors.append(f"duplicate backend id: {bid}")
        seen_ids.add(bid)
        if not str(b.get("provider") or "").strip():
            errors.append(f"{bid}: provider is required")
        if not str(b.get("model") or "").strip():
            errors.append(f"{bid}: model is required")
        lane = str(b.get("lane") or "").strip()
        if lane not in VALID_LANES:
            errors.append(f"{bid}: invalid lane '{lane}'")
        billing = str(b.get("billing_mode") or "").strip()
        if billing not in VALID_BILLING_MODES:
            errors.append(f"{bid}: invalid billing_mode '{billing}'")
        policy = str(b.get("policy_status") or "").strip()
        if policy not in VALID_POLICY_STATUSES:
            errors.append(f"{bid}: invalid policy_status '{policy}'")
        if billing in EXPECTED_LANE_FOR_BILLING and lane != EXPECTED_LANE_FOR_BILLING[billing]:
            errors.append(
                f"{bid}: billing_mode '{billing}' requires lane '{EXPECTED_LANE_FOR_BILLING[billing]}', got '{lane}'"
            )
        if billing == "subscription-cli" and policy != "cli-only-no-proxy":
            errors.append(f"{bid}: subscription-cli must have policy_status 'cli-only-no-proxy'")
        if billing in ("payg", "prepaid-grant") and policy != "requires-opt-in":
            errors.append(f"{bid}: billing_mode '{billing}' must have policy_status 'requires-opt-in'")
        if not _is_strict_bool_value(b.get("trusted_pool")):
            errors.append(f"{bid}: trusted_pool must be boolean")
        if not _is_strict_bool_value(b.get("enabled")):
            errors.append(f"{bid}: enabled must be boolean")
        max_sens = str(b.get("max_sensitivity") or "").strip().lower()
        if max_sens not in SENSITIVITY_LEVELS or SENSITIVITY_LEVELS[max_sens] >= SENSITIVITY_LEVELS["secret"]:
            errors.append(f"{bid}: invalid max_sensitivity '{max_sens}'")
        if _to_int(b.get("max_context_tokens"), 0) <= 0:
            errors.append(f"{bid}: max_context_tokens must be > 0")
        if _to_float(b.get("latency_ms_p50"), 0.0) <= 0.0:
            errors.append(f"{bid}: latency_ms_p50 must be > 0")
        w = _to_float(b.get("weight", 1.0), -1.0)
        if w <= 0.0:
            errors.append(f"{bid}: weight must be > 0")
        mf = _to_float(b.get("monthly_fixed_usd", 0.0), -1.0)
        if mf < 0.0:
            errors.append(f"{bid}: monthly_fixed_usd must be >= 0")
        mc = _to_float(b.get("monthly_budget_cap_usd", 0.0), -1.0)
        if mc < 0.0:
            errors.append(f"{bid}: monthly_budget_cap_usd must be >= 0")
        caps = b.get("capabilities")
        if not isinstance(caps, dict) or not caps:
            errors.append(f"{bid}: capabilities mapping is required")
        else:
            for c_key, c_val in caps.items():
                if c_key not in VALID_TASK_CLASSES:
                    errors.append(f"{bid}: unknown capability '{c_key}'")
                score = _to_float(c_val, -1.0)
                if score < 0.0 or score > 1.0:
                    errors.append(f"{bid}: capability '{c_key}' must be in [0, 1], got {c_val}")
    return errors


def load_telemetry_roi(
    db_path: Path,
    days: int = 30,
    now_utc: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Read 30-day provider_usage_daily from a local SQLite telemetry DB (read-only)."""
    try:
        _check_regular_file(db_path)
    except (OSError, ValueError):
        return {}
    ref = now_utc or datetime.now(timezone.utc)
    since_day = (ref - timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d")
    out: dict[str, dict[str, Any]] = {}
    try:
        quoted = urllib.parse.quote(str(db_path.resolve()), safe="/")
        con = sqlite3.connect(f"file:{quoted}?mode=ro", uri=True, timeout=3.0)
        try:
            tables = {
                str(r[0])
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "provider_usage_daily" in tables:
                cur = con.execute(
                    """
                    SELECT provider,
                           SUM(turns) AS turns,
                           SUM(input_tokens + output_tokens) AS total_tokens,
                           SUM(COALESCE(implied_api_usd, 0.0)) AS implied_api_usd
                    FROM provider_usage_daily
                    WHERE day >= ?
                    GROUP BY provider
                    """,
                    (since_day,),
                )
                for row in cur.fetchall():
                    prov = str(row[0] or "").strip()
                    if not prov:
                        continue
                    implied = max(0.0, _to_float(row[3], 0.0))
                    out[prov] = {
                        "turns": max(0, _to_int(row[1], 0)),
                        "total_tokens": max(0, _to_int(row[2], 0)),
                        "implied_api_usd": round(implied, 4),
                    }
        finally:
            con.close()
    except (sqlite3.Error, OSError, ValueError, OverflowError):
        return {}
    return out


def extract_quota_metrics(
    quotas_snap: dict[str, Any] | None,
    provider_key: str,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Extract worst-window usage % and paired time-left fraction from a quota snapshot."""
    if not provider_key or not isinstance(quotas_snap, dict):
        return {"status": "unknown", "max_used_pct": None, "time_left_frac": None}
    providers = quotas_snap.get("providers")
    if not isinstance(providers, dict):
        return {"status": "unknown", "max_used_pct": None, "time_left_frac": None}
    entry = providers.get(provider_key)
    if not isinstance(entry, dict):
        return {"status": "unknown", "max_used_pct": None, "time_left_frac": None}
    status = str(entry.get("status") or "unknown").strip().lower()
    if status != "ok":
        return {"status": status, "max_used_pct": None, "time_left_frac": None}

    windows: list[dict[str, Any]] = []
    if isinstance(entry.get("windows"), list):
        windows.extend(w for w in entry["windows"] if isinstance(w, dict))
    for wkey in ("window_5h", "window_7d", "window_month", "window_weekly"):
        w = entry.get(wkey)
        if isinstance(w, dict):
            windows.append(w)

    paired: list[tuple[float, float | None]] = []
    ref_ts = now_ts if now_ts is not None else time.time()

    for w in windows:
        used_raw = w.get("used_percent")
        if not _is_finite_number(used_raw):
            continue
        used_pct = max(0.0, float(used_raw))
        t_frac: float | None = None
        reset_ts = w.get("reset_at_ts")
        dur_sec = w.get("window_duration_sec")
        if _is_finite_number(reset_ts) and _is_finite_number(dur_sec) and float(dur_sec) > 0.0:
            rem_sec = max(0.0, float(reset_ts) - ref_ts)
            t_frac = min(1.0, rem_sec / float(dur_sec))
        else:
            hrs = parse_reset_in_hours(w.get("reset_in"))
            if hrs is not None:
                win_h = infer_window_duration_hours(str(w.get("label") or ""), hrs)
                t_frac = min(1.0, max(0.0, hrs / win_h))
        paired.append((used_pct, t_frac))

    if not paired:
        return {"status": "ok", "max_used_pct": None, "time_left_frac": None}

    bottleneck_used, bottleneck_t_left = max(
        paired,
        key=lambda item: (item[0], -(item[1] if item[1] is not None else 1.0)),
    )
    return {
        "status": "ok",
        "max_used_pct": bottleneck_used,
        "time_left_frac": bottleneck_t_left,
    }


def extract_local_node_state(quotas_snap: dict[str, Any] | None, node_id: str) -> str | None:
    """Return local Ollama node state ('online'|'paused'|'offline'|'missing') from quotas_snap."""
    if not node_id or not isinstance(quotas_snap, dict):
        return None
    providers = quotas_snap.get("providers")
    if not isinstance(providers, dict):
        return None
    loc = providers.get("local_ollama")
    if not isinstance(loc, dict):
        return None
    if str(loc.get("status") or "").strip().lower() != "ok":
        return "offline"
    nodes = loc.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return None
    target = node_id.strip().lower()
    for n in nodes:
        if not isinstance(n, dict):
            continue
        nid = str(n.get("id") or n.get("node") or "").strip().lower()
        if nid == target:
            return str(n.get("state") or "unknown").strip().lower()
    return "missing"


def resolve_request_profile(
    pool_cfg: dict[str, Any],
    profile: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge named profile preset from pool config with explicit request-level overrides."""
    defaults = pool_cfg.get("defaults") if isinstance(pool_cfg.get("defaults"), dict) else {}
    profiles = dict(DEFAULT_PROFILE_PRESETS)
    cfg_profiles = pool_cfg.get("profiles")
    if isinstance(cfg_profiles, dict):
        for k, v in cfg_profiles.items():
            if isinstance(v, dict):
                profiles[str(k)] = dict(v)

    prof_key = (profile or "aiwa-auto").strip()
    profile_fallback = prof_key not in profiles
    base = dict(profiles.get(prof_key) or profiles["aiwa-auto"])
    req: dict[str, Any] = {
        "profile": prof_key,
        "profile_fallback": profile_fallback,
        "task_class": str(base.get("task_class") or "balanced").strip().lower(),
        "complexity": str(base.get("complexity") or "medium").strip().lower(),
        "modality": str(base.get("modality") or "text").strip().lower(),
        "latency_sla": str(base.get("latency_sla") or "interactive").strip().lower(),
        "sensitivity": str(defaults.get("default_sensitivity") or "workspace-private").strip().lower(),
        "context_tokens": 0,
        "only_free_local": _to_bool(base.get("only_free_local"), False),
        "caller_mode": "http_proxy",
        "allowed_lanes": ["http_local", "http_prepaid_api"],
        "allow_payg": _to_bool(defaults.get("allow_payg"), False),
        "allow_prepaid_grant": _to_bool(defaults.get("allow_prepaid_grant"), False),
    }

    if isinstance(overrides, dict):
        for key in ("task_class", "complexity", "modality", "latency_sla", "sensitivity", "caller_mode"):
            val = overrides.get(key)
            if isinstance(val, str) and val.strip():
                req[key] = val.strip().lower()
        if overrides.get("context_tokens") is not None:
            req["context_tokens"] = max(0, _to_int(overrides["context_tokens"], 0))
        if overrides.get("only_free_local") is not None:
            req["only_free_local"] = _to_bool(overrides["only_free_local"], req["only_free_local"])
        if overrides.get("allow_payg") is not None:
            req["allow_payg"] = _to_bool(overrides["allow_payg"], req["allow_payg"])
        if overrides.get("allow_prepaid_grant") is not None:
            req["allow_prepaid_grant"] = _to_bool(overrides["allow_prepaid_grant"], req["allow_prepaid_grant"])
        if overrides.get("allowed_lanes") is not None:
            raw_lanes = overrides["allowed_lanes"]
            if isinstance(raw_lanes, str):
                req["allowed_lanes"] = [x.strip() for x in raw_lanes.split(",") if x.strip()]
            elif isinstance(raw_lanes, (list, tuple, set)):
                req["allowed_lanes"] = [str(x).strip() for x in raw_lanes if str(x).strip()]

    if req["task_class"] not in VALID_TASK_CLASSES:
        req["task_class"] = "balanced"
    if req["complexity"] not in VALID_COMPLEXITIES:
        req["complexity"] = "medium"
    if req["modality"] not in VALID_MODALITIES:
        req["modality"] = "text"
    if req["latency_sla"] not in VALID_LATENCY_SLAS:
        req["latency_sla"] = "interactive"
    if req["caller_mode"] not in VALID_CALLER_MODES:
        req["caller_mode"] = "http_proxy"
    return req


def select_route(
    pool_cfg: dict[str, Any],
    request: dict[str, Any] | None = None,
    *,
    quotas_snap: dict[str, Any] | None = None,
    telemetry_roi: dict[str, dict[str, Any]] | None = None,
    cooldowns: dict[str, float] | None = None,
    error_stats_15m: dict[str, dict[str, int]] | None = None,
    now_mono: float | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Dynamically rank sanctioned LLM pool backends for a single request."""
    defaults = pool_cfg.get("defaults") if isinstance(pool_cfg.get("defaults"), dict) else {}
    fuse_pct = _to_float(defaults.get("quota_fuse_pct", 92.0), -1.0)
    unknown_headroom = max(0.0, min(1.0, _to_float(defaults.get("unknown_quota_headroom", 0.5), 0.5)))
    req_in = request if isinstance(request, dict) else {}
    req = resolve_request_profile(pool_cfg, profile=req_in.get("profile"), overrides=req_in)

    backends = pool_cfg.get("backends") if isinstance(pool_cfg.get("backends"), list) else []
    rejected: list[dict[str, str]] = []
    candidates: list[dict[str, Any]] = []

    if not (0.0 < fuse_pct <= 100.0):
        return {
            "ok": False,
            "error": "invalid_quota_fuse_pct",
            "request": req,
            "candidates": [],
            "rejected": [{"id": str(b.get("id") or "?"), "reason": "invalid_quota_fuse_pct"} for b in backends if isinstance(b, dict)],
        }

    # Fail-closed sensitivity gate: secret or unknown class is never routed
    sens = req["sensitivity"]
    secret_level = SENSITIVITY_LEVELS["secret"]
    sens_level = SENSITIVITY_LEVELS.get(sens, secret_level)
    if sens_level >= secret_level:
        for b in backends:
            if isinstance(b, dict) and b.get("id"):
                rejected.append({"id": str(b["id"]), "reason": "secret_blocked"})
        return {
            "ok": False,
            "error": "secret_blocked",
            "request": req,
            "candidates": [],
            "rejected": rejected,
        }

    ref_mono = now_mono if (now_mono is not None and math.isfinite(now_mono)) else time.monotonic()
    allowed_lanes = set(req["allowed_lanes"])
    cd_map = cooldowns if isinstance(cooldowns, dict) else {}
    err_map = error_stats_15m if isinstance(error_stats_15m, dict) else {}
    roi_map = telemetry_roi if isinstance(telemetry_roi, dict) else {}
    w_qual, w_lat, w_quota, w_cost = COMPLEXITY_WEIGHTS[req["complexity"]]
    lat_target = LATENCY_TARGETS_MS[req["latency_sla"]]

    for b in backends:
        if not isinstance(b, dict):
            continue
        bid = str(b.get("id") or "").strip()
        if not bid:
            continue
        lane = str(b.get("lane") or "").strip()
        billing = str(b.get("billing_mode") or "").strip()
        policy = str(b.get("policy_status") or "").strip()
        trusted = _to_bool(b.get("trusted_pool"), False)
        enabled = _to_bool(b.get("enabled"), False)
        max_sens = str(b.get("max_sensitivity") or "public").strip().lower()
        max_sens_lvl = SENSITIVITY_LEVELS.get(max_sens, 0)
        caps = b.get("capabilities") if isinstance(b.get("capabilities"), dict) else {}

        if not enabled:
            rejected.append({"id": bid, "reason": "disabled_in_pool"})
            continue
        if policy not in VALID_POLICY_STATUSES:
            rejected.append({"id": bid, "reason": "invalid_policy_status"})
            continue
        if sens_level > 0 and (not trusted or max_sens_lvl < sens_level):
            rejected.append({"id": bid, "reason": "untrusted_provider"})
            continue
        if req["only_free_local"] and billing != "free-local":
            rejected.append({"id": bid, "reason": "profile_local_only"})
            continue
        if (
            policy == "cli-only-no-proxy"
            or lane == "cli_subscription"
            or billing == "subscription-cli"
        ) and req["caller_mode"] != "cli_worker":
            rejected.append({"id": bid, "reason": "no_oauth_proxy"})
            continue
        if lane not in allowed_lanes:
            rejected.append({"id": bid, "reason": "lane_not_allowed"})
            continue
        if billing == "payg" and not req["allow_payg"]:
            rejected.append({"id": bid, "reason": "payg_opt_in_required"})
            continue
        if billing == "prepaid-grant" and not req["allow_prepaid_grant"]:
            rejected.append({"id": bid, "reason": "grant_opt_in_required"})
            continue
        if policy == "requires-opt-in" and not (
            (billing == "payg" and req["allow_payg"]) or (billing == "prepaid-grant" and req["allow_prepaid_grant"])
        ):
            rejected.append({"id": bid, "reason": "opt_in_required"})
            continue
        if req["modality"] == "vision" and _to_float(caps.get("vision"), 0.0) <= 0.0:
            rejected.append({"id": bid, "reason": "modality_unsupported"})
            continue
        max_ctx = _to_int(b.get("max_context_tokens"), 0)
        if max_ctx <= 0:
            rejected.append({"id": bid, "reason": "invalid_context_limit"})
            continue
        if req["context_tokens"] > 0 and req["context_tokens"] > max_ctx:
            rejected.append({"id": bid, "reason": "context_exceeded"})
            continue
        if _to_float(cd_map.get(bid), 0.0) > ref_mono:
            rejected.append({"id": bid, "reason": "in_cooldown"})
            continue

        # Local node pause / offline / missing pre-filter
        local_node_id = str(b.get("local_node_id") or "").strip()
        if billing == "free-local" and local_node_id:
            n_state = extract_local_node_state(quotas_snap, local_node_id)
            if n_state is not None and n_state != "online":
                reason = "node_paused" if "pause" in n_state else f"node_{n_state}"
                rejected.append({"id": bid, "reason": reason})
                continue

        # Live quota & monthly budget cap circuit-breaker (>= quota_fuse_pct)
        q_key = str(b.get("live_quota_key") or "").strip()
        q_info = (
            extract_quota_metrics(quotas_snap, q_key, now_ts=now_ts)
            if (q_key and billing != "free-local")
            else {"status": "unlimited" if billing == "free-local" else "unknown", "max_used_pct": None, "time_left_frac": None}
        )
        if q_info["status"] == "unauthenticated":
            rejected.append({"id": bid, "reason": "provider_unauthenticated"})
            continue

        used_pct = q_info["max_used_pct"]
        t_prov = str(b.get("telemetry_provider") or b.get("provider") or "").strip()
        t_entry = roi_map.get(t_prov) if isinstance(roi_map.get(t_prov), dict) else None
        cap_usd = _to_float(b.get("monthly_budget_cap_usd", 0.0), 0.0)
        if used_pct is None and cap_usd > 0.0 and t_entry is not None and "month_spend_usd" in t_entry:
            spend_raw = t_entry.get("month_spend_usd")
            if not _is_finite_number(spend_raw) or float(spend_raw) < 0.0:
                rejected.append({"id": bid, "reason": "quota_invalid_telemetry"})
                continue
            used_pct = round(float(spend_raw) / cap_usd * 100.0, 2)

        if used_pct is not None and used_pct >= fuse_pct:
            rejected.append({"id": bid, "reason": f"quota_fuse>={fuse_pct:g}%"})
            continue

        # Multi-objective scoring
        task_key = req["task_class"]
        if req["modality"] == "vision":
            qual_score = max(0.0, min(1.0, _to_float(caps.get("vision"), 0.0)))
        else:
            qual_score = max(0.0, min(1.0, _to_float(caps.get(task_key), _to_float(caps.get("balanced"), 0.5))))

        lat_ms = max(1.0, _to_float(b.get("latency_ms_p50"), 3000.0))
        lat_score = 1.0 if lat_ms <= lat_target else max(0.15, min(1.0, lat_target / lat_ms))

        roi_boost = 0.0
        roi_ratio: float | None = None
        if billing == "free-local":
            quota_score = 0.85
        else:
            headroom = unknown_headroom if used_pct is None else max(0.0, min(1.0, (fuse_pct - used_pct) / fuse_pct))
            t_left = q_info.get("time_left_frac")
            if t_left is not None and used_pct is not None:
                rem_frac = max(0.0, (100.0 - used_pct) / 100.0)
                burn_urg = min(1.5, rem_frac / max(float(t_left), 0.15)) / 1.5
                quota_score = 0.65 * headroom + 0.35 * burn_urg
            else:
                quota_score = headroom

            monthly_fixed = _to_float(b.get("monthly_fixed_usd", 0.0), 0.0)
            if monthly_fixed > 0.0 and cap_usd <= 0.0 and roi_map:
                implied_usd = max(0.0, _to_float(t_entry.get("implied_api_usd") if t_entry else 0.0, 0.0))
                roi_ratio = round(implied_usd / monthly_fixed, 4)
                if roi_ratio < 0.7:
                    roi_boost = round(0.18 * (0.7 - roi_ratio) / 0.7, 4)
                    quota_score = min(1.0, quota_score + roi_boost)

        cost_score = BILLING_COST_SCORE.get(billing, 0.5)

        estats = err_map.get(bid) if isinstance(err_map.get(bid), dict) else {}
        failures = max(0, _to_int(estats.get("failures"), 0))
        total_req = max(failures, _to_int(estats.get("total"), 0))
        reliability = max(0.15, 1.0 - (failures / (total_req + 3.0)))

        weight = max(0.1, _to_float(b.get("weight", 1.0), 1.0))
        raw_score = (w_qual * qual_score) + (w_lat * lat_score) + (w_quota * quota_score) + (w_cost * cost_score)
        final_score = round(raw_score * reliability * weight, 4)

        candidates.append(
            {
                "id": bid,
                "provider": str(b.get("provider") or ""),
                "model": str(b.get("model") or ""),
                "lane": lane,
                "billing_mode": billing,
                "score": final_score,
                "latency_ms_p50": int(lat_ms),
                "breakdown": {
                    "quality": round(qual_score, 4),
                    "latency": round(lat_score, 4),
                    "quota": round(quota_score, 4),
                    "cost": round(cost_score, 4),
                    "reliability": round(reliability, 4),
                    "used_pct": used_pct,
                    "roi_ratio": roi_ratio,
                    "roi_boost": roi_boost,
                },
            }
        )

    candidates.sort(key=lambda c: (-c["score"], c["latency_ms_p50"], c["id"]))
    return {
        "ok": bool(candidates),
        "request": req,
        "candidates": candidates,
        "rejected": rejected,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="AIWA dynamic multi-provider + local LLM router")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate declarative LLM pool YAML/JSON")
    p_val.add_argument("--pool", type=Path, default=DEFAULT_POOL_PATH)

    p_plan = sub.add_parser("plan", help="Compute dynamic ranked routing plan for a request")
    p_plan.add_argument("--pool", type=Path, default=DEFAULT_POOL_PATH)
    p_plan.add_argument("--profile", default="aiwa-auto")
    p_plan.add_argument("--task-class", default="")
    p_plan.add_argument("--complexity", default="")
    p_plan.add_argument("--modality", default="")
    p_plan.add_argument("--latency-sla", default="")
    p_plan.add_argument("--sensitivity", default="")
    p_plan.add_argument("--context-tokens", type=int, default=0)
    p_plan.add_argument("--caller-mode", default="http_proxy", choices=VALID_CALLER_MODES)
    p_plan.add_argument("--lanes", default="http_local,http_prepaid_api")
    p_plan.add_argument("--allow-payg", action="store_true", default=None)
    p_plan.add_argument("--allow-prepaid-grant", action="store_true", default=None)
    p_plan.add_argument("--quotas-json", type=Path, default=None)
    p_plan.add_argument("--telemetry-db", type=Path, default=None)
    p_plan.add_argument("--json", action="store_true", dest="as_json")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        cfg = load_pool_config(args.pool)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"POOL LOAD ERROR: {exc}", file=sys.stderr)
        return 2

    errs = validate_pool_config(cfg)
    if args.cmd == "validate":
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(f"OK: {len(cfg.get('backends') or [])} backends validated ({args.pool})")
        return 0

    if errs:
        for e in errs:
            print(f"POOL CONFIG ERROR: {e}", file=sys.stderr)
        return 2

    quotas_snap: dict[str, Any] | None = None
    if args.quotas_json is not None:
        try:
            _check_regular_file(args.quotas_json, max_bytes=MAX_QUOTAS_BYTES)
            parsed = json.loads(args.quotas_json.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("quotas JSON root must be an object")
            quotas_snap = parsed
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"QUOTAS LOAD ERROR: {exc}", file=sys.stderr)
            return 2

    telemetry_roi: dict[str, dict[str, Any]] = {}
    if args.telemetry_db is not None:
        try:
            _check_regular_file(args.telemetry_db)
        except (OSError, ValueError) as exc:
            print(f"TELEMETRY LOAD ERROR: {exc}", file=sys.stderr)
            return 2
        telemetry_roi = load_telemetry_roi(args.telemetry_db)

    req = {
        "profile": args.profile,
        "task_class": args.task_class,
        "complexity": args.complexity,
        "modality": args.modality,
        "latency_sla": args.latency_sla,
        "sensitivity": args.sensitivity,
        "context_tokens": args.context_tokens,
        "caller_mode": args.caller_mode,
        "allowed_lanes": args.lanes,
        "allow_payg": args.allow_payg,
        "allow_prepaid_grant": args.allow_prepaid_grant,
    }
    res = select_route(cfg, req, quotas_snap=quotas_snap, telemetry_roi=telemetry_roi)
    if args.as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"Profile={res['request']['profile']} ok={res['ok']} candidates={len(res['candidates'])}")
        for idx, c in enumerate(res["candidates"], 1):
            print(f"  {idx}. {c['id']} ({c['provider']}/{c['model']}) score={c['score']} lane={c['lane']}")
        if res["rejected"]:
            print("Rejected: " + ", ".join(f"{r['id']}={r['reason']}" for r in res["rejected"]))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
