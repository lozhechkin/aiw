"""Request profile resolution, deterministic route selection, and CLI entrypoint for AIWA LLM Router."""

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

import llm_router as _llm_router
from llm_router import (
    BILLING_COST_SCORE,
    COMPLEXITY_WEIGHTS,
    DEFAULT_POOL_PATH,
    DEFAULT_PROFILE_PRESETS,
    LATENCY_TARGETS_MS,
    MAX_QUOTAS_BYTES,
    SENSITIVITY_LEVELS,
    VALID_CALLER_MODES,
    VALID_COMPLEXITIES,
    VALID_LATENCY_SLAS,
    VALID_MODALITIES,
    VALID_POLICY_STATUSES,
    VALID_TASK_CLASSES,
    _check_regular_file,
    _is_finite_number,
    _to_bool,
    _to_float,
    _to_int,
    extract_local_node_state,
    extract_quota_metrics,
    load_pool_config,
    load_telemetry_roi,
    validate_pool_config,
)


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


