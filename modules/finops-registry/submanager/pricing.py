"""Unified verified pricing table and declarative subscription registry loader.

Pure Python 3.9+ standard library. Never fabricates FX rates or guesses
unverified model prices: unknown models remain explicitly marked `unpriced`.
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path
import stat
from typing import Any

from registry_check import MAX_FILE_BYTES, parse_date, parse_simple_yaml

BILLING_CYCLES = ("monthly", "annual", "one-time", "pay-as-you-go", "free")
SUB_STATUSES = ("active", "paused", "cancelled")


def check_regular_non_symlink(path: Path, max_bytes: int = MAX_FILE_BYTES) -> None:
    """Reject symlinks, non-regular files, and oversized inputs."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"refusing symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"refusing non-regular file: {path}")
    if st.st_size > max_bytes:
        raise ValueError(f"file exceeds {max_bytes} bytes: {path}")


def _to_float(raw: Any, field: str, label: str) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}: {field} must be numeric (got {raw!r})") from exc
    if val < 0:
        raise ValueError(f"{label}: {field} must be >= 0 (got {val})")
    return val


def load_subscriptions(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Load and validate a declarative subscriptions YAML file."""
    check_regular_non_symlink(path)
    data = parse_simple_yaml(path.read_text(encoding="utf-8"))
    problems: list[str] = []
    items = data.get("subscriptions")
    if not isinstance(items, list) or not items:
        return [], ["subscriptions: expected non-empty list"]

    default_currency = str(data.get("currency") or "USD").strip().upper()
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for idx, entry in enumerate(items, 1):
        if not isinstance(entry, dict):
            problems.append(f"subscription {idx}: expected mapping")
            continue
        sub_id = str(entry.get("id") or "").strip()
        label = sub_id or f"subscription {idx}"
        if not sub_id:
            problems.append(f"{label}: missing required field 'id'")
        elif sub_id in seen_ids:
            problems.append(f"{label}: duplicate id")
        else:
            seen_ids.add(sub_id)

        name = str(entry.get("name") or sub_id).strip()
        provider = str(entry.get("provider") or "").strip().lower()
        if not provider:
            problems.append(f"{label}: missing required field 'provider'")

        cycle = str(entry.get("billing_cycle") or entry.get("cadence") or "monthly").strip().lower()
        if cycle not in BILLING_CYCLES:
            problems.append(f"{label}: invalid billing_cycle '{cycle}'")

        status = str(entry.get("status") or "active").strip().lower()
        if status not in SUB_STATUSES:
            problems.append(f"{label}: invalid status '{status}'")

        currency = str(entry.get("currency") or default_currency).strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            problems.append(f"{label}: currency must be a 3-letter ISO code (got '{currency}')")

        raw_cost_field = entry.get("cost") if entry.get("cost") not in (None, "") else entry.get("cost_usd", 0)
        try:
            cost = _to_float(raw_cost_field, "cost", label)
        except ValueError as exc:
            problems.append(str(exc))
            cost = 0.0

        lower_tier_cost: float | None = None
        if entry.get("lower_tier_cost") not in (None, ""):
            try:
                lower_tier_cost = _to_float(entry["lower_tier_cost"], "lower_tier_cost", label)
            except ValueError as exc:
                problems.append(str(exc))

        budget_cap: float | None = None
        if entry.get("budget_cap") not in (None, ""):
            try:
                budget_cap = _to_float(entry["budget_cap"], "budget_cap", label)
            except ValueError as exc:
                problems.append(str(exc))

        renewal_raw = str(entry.get("renewal_date") or "").strip()
        renewal_date: str | None = None
        if renewal_raw:
            if parse_date(renewal_raw) is None:
                problems.append(f"{label}: renewal_date must be YYYY-MM-DD (got '{renewal_raw}')")
            else:
                renewal_date = renewal_raw

        if cycle == "annual":
            monthly_cost = round(cost / 12.0, 2)
        elif cycle == "monthly":
            monthly_cost = round(cost, 2)
        else:
            monthly_cost = 0.0

        has_local_logs_raw = str(entry.get("has_local_logs") or "true").strip().lower()
        has_local_logs = has_local_logs_raw not in ("false", "0", "no")

        normalized.append(
            {
                "id": sub_id or f"sub-{idx}",
                "name": name,
                "provider": provider,
                "plan": str(entry.get("plan") or "").strip(),
                "category": str(entry.get("category") or "llm-subscription").strip().lower(),
                "billing_cycle": cycle,
                "cost": round(cost, 2),
                "monthly_cost": monthly_cost,
                "annual_cost": round(monthly_cost * 12.0, 2) if cycle in ("monthly", "annual") else round(cost, 2),
                "currency": currency,
                "status": status,
                "renewal_date": renewal_date,
                "lower_tier_cost": lower_tier_cost,
                "budget_cap": budget_cap,
                "local_baseline_model": str(entry.get("local_baseline_model") or "").strip() or None,
                "has_local_logs": has_local_logs,
                "notes": str(entry.get("notes") or "").strip(),
            }
        )

    return normalized, problems


def load_rates(path: Path, today: datetime.date | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Load and validate verified model API rates YAML."""
    check_regular_non_symlink(path)
    data = parse_simple_yaml(path.read_text(encoding="utf-8"))
    ref_today = today or datetime.date.today()
    problems: list[str] = []
    rows = data.get("rates")
    if not isinstance(rows, list) or not rows:
        return [], ["rates: expected non-empty list"]

    normalized: list[dict[str, Any]] = []
    for idx, entry in enumerate(rows, 1):
        if not isinstance(entry, dict):
            problems.append(f"rate {idx}: expected mapping")
            continue
        model = str(entry.get("model") or "").strip()
        provider = str(entry.get("provider") or "").strip().lower()
        label = model or f"rate {idx}"
        if not model:
            problems.append(f"{label}: missing required field 'model'")
        if not provider:
            problems.append(f"{label}: missing required field 'provider'")

        source = str(entry.get("source") or "").strip()
        if not source.startswith("https://"):
            problems.append(f"{label}: source must start with https://")

        eff_raw = str(entry.get("effective_from") or "").strip()
        eff_date = parse_date(eff_raw)
        if eff_date is None:
            problems.append(f"{label}: effective_from must be YYYY-MM-DD")

        verified_raw = str(entry.get("verified_at") or eff_raw).strip()
        verified_date = parse_date(verified_raw)
        if verified_date is None:
            problems.append(f"{label}: verified_at must be YYYY-MM-DD")
        elif verified_date > ref_today:
            problems.append(f"{label}: verified_at {verified_raw} is in the future")

        until_raw = str(entry.get("valid_until") or "").strip()
        until_date: datetime.date | None = None
        if until_raw:
            until_date = parse_date(until_raw)
            if until_date is None:
                problems.append(f"{label}: valid_until must be YYYY-MM-DD")
            elif eff_date is not None and until_date < eff_date:
                problems.append(f"{label}: valid_until is before effective_from")

        currency = str(entry.get("currency") or "USD").strip().upper()
        try:
            inp = _to_float(entry.get("input_per_1m", 0), "input_per_1m", label)
            out = _to_float(entry.get("output_per_1m", 0), "output_per_1m", label)
            cache_r = _to_float(entry.get("cache_read_per_1m", 0), "cache_read_per_1m", label)
            cache_w = _to_float(entry.get("cache_write_per_1m", 0), "cache_write_per_1m", label)
        except ValueError as exc:
            problems.append(str(exc))
            inp = out = cache_r = cache_w = 0.0

        normalized.append(
            {
                "model": model,
                "provider": provider,
                "currency": currency,
                "input_per_1m": inp,
                "output_per_1m": out,
                "cache_read_per_1m": cache_r,
                "cache_write_per_1m": cache_w,
                "effective_from": eff_raw,
                "valid_until": until_raw or None,
                "verified_at": verified_raw,
                "source": source,
                "is_expired": bool(until_date is not None and until_date < ref_today),
            }
        )

    return normalized, problems


def match_rate(
    rates: list[dict[str, Any]],
    model: str,
    *,
    provider: str | None = None,
    as_of: datetime.date | None = None,
) -> dict[str, Any] | None:
    """Resolve the active verified rate for a model; returns None (unpriced) if unknown."""
    target_model = model.strip().lower()
    target_provider = (provider or "").strip().lower()
    candidates: list[dict[str, Any]] = []
    for rate in rates:
        if rate["model"].strip().lower() != target_model:
            continue
        if target_provider and rate["provider"] != target_provider:
            continue
        if as_of is not None:
            eff = parse_date(rate["effective_from"])
            until = parse_date(rate["valid_until"]) if rate["valid_until"] else None
            if eff and as_of < eff:
                continue
            if until and as_of > until:
                continue
        candidates.append(rate)
    if not candidates and target_provider:
        return match_rate(rates, model, provider=None, as_of=as_of)
    if not candidates:
        return None
    candidates.sort(key=lambda r: r["effective_from"], reverse=True)
    return candidates[0]


def estimate_tokens_cost(
    rate: dict[str, Any],
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Compute API-equivalent benchmark estimate from token counts and a verified rate."""
    non_cached_in = max(0, input_tokens)
    cost = (
        (non_cached_in / 1_000_000.0) * rate["input_per_1m"]
        + (max(0, output_tokens) / 1_000_000.0) * rate["output_per_1m"]
        + (max(0, cache_read_tokens) / 1_000_000.0) * rate["cache_read_per_1m"]
        + (max(0, cache_write_tokens) / 1_000_000.0) * rate["cache_write_per_1m"]
    )
    return round(cost, 4)
