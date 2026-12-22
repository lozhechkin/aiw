"""Phase 1: Passive Prod-Eval, Subscription ROI & Router Recommendations (0 extra tokens)."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
import urllib.parse

from aiwa_eval.store import DEFAULT_EVAL_DB, EvalStore

DEFAULT_WORKFLOWS_DB = Path.home() / ".local" / "state" / "aiwa" / "workflows.db"
_PROVIDER_TCO_ALIASES: dict[str, tuple[str, ...]] = {
    "codex": ("codex", "openai", "chatgpt"),
    "antigravity": ("antigravity", "gemini", "google-ai", "google"),
    "claude": ("claude", "anthropic"),
    "zai": ("zai", "glm", "zhipu"),
    "kimi": ("kimi", "moonshot"),
    "local_ollama": ("ollama", "local_ollama"),
}


def _safe_connect_ro(path: Path) -> sqlite3.Connection | None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        if Path(f"{path}{suffix}").is_symlink():
            return None
    if not path.is_file():
        return None
    try:
        uri = f"file:{urllib.parse.quote(str(path), safe='/')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _load_tco_subscriptions(tco_registry_path: Path | None) -> dict[str, dict[str, Any]]:
    """Parse active LLM subscription monthly costs & renewal dates from a YAML subscription registry."""
    if tco_registry_path is None or tco_registry_path.is_symlink() or not tco_registry_path.is_file():
        return {}
    try:
        text = tco_registry_path.read_text(encoding="utf-8", errors="replace")[:131072]
    except OSError:
        return {}

    items: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    in_subs = False
    for raw in text.splitlines():
        clean = re.sub(r"\s+#.*$", "", raw)
        stripped = clean.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(clean) - len(clean.lstrip(" "))
        if indent == 0 and stripped.endswith(":"):
            in_subs = stripped[:-1].strip().lower() in {"subscriptions", "items"}
            cur = None
            continue
        if not in_subs:
            continue
        if stripped.startswith("- "):
            cur = {}
            items.append(cur)
            rest = stripped[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                cur[k.strip().lower()] = v.strip().strip("'\"")
        elif cur is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            cur[k.strip().lower()] = v.strip().strip("'\"")

    today = date.today()
    out: dict[str, dict[str, Any]] = {}
    for it in items:
        if it.get("category", "").lower() not in {"llm", "llm-subscription", ""}:
            continue
        if it.get("status", "active").lower() != "active":
            continue
        sub_id = (it.get("id") or it.get("name") or "").lower()
        vendor = (it.get("vendor") or "").lower()
        raw_cost = it.get("cost_amount") or it.get("cost") or it.get("cost_usd") or 0.0
        try:
            cost = float(raw_cost)
        except ValueError:
            cost = 0.0
        cycle = (it.get("billing_cycle") or it.get("cadence") or "monthly").lower()
        monthly_usd = round(cost / 12.0, 2) if cycle in {"annual", "yearly"} else round(cost, 2)
        ren = it.get("next_renewal_date") or it.get("renewal_date") or ""
        days_to_ren: int | None = None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ren):
            try:
                days_to_ren = (date.fromisoformat(ren) - today).days
            except ValueError:
                days_to_ren = None

        matched_prov = ""
        for hint_key in ("utilization_key", "provider"):
            hint_val = (it.get(hint_key) or "").strip().lower()
            if hint_val in _PROVIDER_TCO_ALIASES:
                matched_prov = hint_val
                break
        if not matched_prov:
            blob = f"{sub_id} {vendor} {it.get('provider', '').lower()} {it.get('name', '').lower()}"
            for prov, aliases in _PROVIDER_TCO_ALIASES.items():
                if any(a in blob for a in aliases):
                    matched_prov = prov
                    break
        if matched_prov:
            prev = out.get(matched_prov)
            if prev is None:
                out[matched_prov] = {
                    "subscription_id": it.get("id") or matched_prov,
                    "name": it.get("name") or matched_prov,
                    "monthly_cost_usd": monthly_usd,
                    "currency": it.get("currency") or "USD",
                    "next_renewal_date": ren,
                    "days_to_renewal": days_to_ren,
                }
            else:
                prev["monthly_cost_usd"] = round(prev["monthly_cost_usd"] + monthly_usd, 2)
    return out


def compute_prod_eval(
    *,
    workflows_db: Path | str = DEFAULT_WORKFLOWS_DB,
    tco_registry: Path | str | None = None,
) -> dict[str, Any]:
    """Compute zero-cost passive production evaluation metrics from persisted Dynamic Workflows."""
    wf_path = Path(workflows_db)
    tco_map = _load_tco_subscriptions(Path(tco_registry) if tco_registry else None)
    conn = _safe_connect_ro(wf_path)
    wf_rows: list[Any] = []
    st_rows: list[Any] = []
    has_tel = False
    if conn is not None:
        try:
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if {"workflows", "workflow_steps"}.issubset(tables):
                cols = {r["name"] for r in conn.execute("PRAGMA table_info(workflow_steps)").fetchall()}
                has_tel = {"model", "duration_ms", "tokens_in", "tokens_out", "usage_confidence"}.issubset(cols)
                wf_rows = conn.execute("SELECT id, status, critic_result_json, usage_json FROM workflows").fetchall()
                if has_tel:
                    st_rows = conn.execute(
                        """SELECT workflow_id, kind, required_capability, assigned_provider, status,
                                  attempts, error, model, duration_ms, tokens_in, tokens_out, usage_confidence
                           FROM workflow_steps"""
                    ).fetchall()
                else:
                    st_rows = conn.execute(
                        """SELECT workflow_id, kind, required_capability, assigned_provider, status, attempts, error
                           FROM workflow_steps"""
                    ).fetchall()
        except sqlite3.Error:
            wf_rows, st_rows = [], []
        finally:
            conn.close()

    wf_critic: dict[str, dict[str, Any]] = {}
    for w in wf_rows:
        try:
            wf_critic[w["id"]] = json.loads(w["critic_result_json"] or "{}")
        except ValueError:
            wf_critic[w["id"]] = {}

    prov_stats: dict[str, dict[str, Any]] = {}
    cap_stats: dict[str, dict[str, dict[str, Any]]] = {}

    def _ensure_p(pname: str) -> dict[str, Any]:
        key = pname.lower() or "unknown"
        if key not in prov_stats:
            tco = tco_map.get(key) or {}
            prov_stats[key] = {
                "provider": key,
                "is_local_zero_cost": key == "local_ollama",
                "steps_total": 0,
                "steps_completed": 0,
                "steps_failed": 0,
                "timeout_count": 0,
                "total_attempts": 0,
                "first_pass_steps": 0,
                "impl_critic_total": 0,
                "impl_critic_pass": 0,
                "duration_ms_sum": 0,
                "duration_samples": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "models": [],
                "monthly_cost_usd": 0.0 if key == "local_ollama" else float(tco.get("monthly_cost_usd") or 0.0),
                "currency": "USD" if key == "local_ollama" else str(tco.get("currency") or "USD").upper(),
                "next_renewal_date": str(tco.get("next_renewal_date") or ""),
                "days_to_renewal": tco.get("days_to_renewal"),
            }
        return prov_stats[key]

    for s in st_rows:
        prov = str(s["assigned_provider"] or "").strip().lower()
        if not prov or prov.startswith(("blocked_", "deferred_")):
            continue
        status = str(s["status"] or "")
        if status in {"pending", "shadow", "skipped", "cancelled"}:
            continue
        p = _ensure_p(prov)
        p["steps_total"] += 1
        att = max(1, int(s["attempts"] or 1))
        p["total_attempts"] += att
        err = str(s["error"] or "").lower()
        if "timeout" in err or "stuck" in err:
            p["timeout_count"] += 1
        if status == "completed":
            p["steps_completed"] += 1
            if att == 1:
                p["first_pass_steps"] += 1
        elif status == "failed":
            p["steps_failed"] += 1

        if has_tel:
            m = str(s["model"] or "").strip()
            if m and m not in p["models"]:
                p["models"].append(m)
            dur = max(0, int(s["duration_ms"] or 0))
            if dur > 0:
                p["duration_ms_sum"] += dur
                p["duration_samples"] += 1
            p["tokens_in"] += max(0, int(s["tokens_in"] or 0))
            p["tokens_out"] += max(0, int(s["tokens_out"] or 0))

        # Track independent cross-model critic first-pass acceptance for implement steps
        if str(s["kind"] or "") in {"implement", "execute"} and status == "completed":
            crit = wf_critic.get(s["workflow_id"]) or {}
            if crit.get("verdict") and str(crit.get("provider") or "").lower() != prov:
                p["impl_critic_total"] += 1
                if str(crit.get("verdict")).upper() == "PASS":
                    p["impl_critic_pass"] += 1

        cap = str(s["required_capability"] or s["kind"] or "general").lower()
        cs = cap_stats.setdefault(cap, {}).setdefault(prov, {"total": 0, "completed": 0, "timeouts": 0})
        cs["total"] += 1
        if status == "completed":
            cs["completed"] += 1
        if "timeout" in err or "stuck" in err:
            cs["timeouts"] += 1

    # Ensure active TCO subscriptions with 0 workflow steps also appear (critical for cancel detection!)
    for prov_k in tco_map:
        _ensure_p(prov_k)

    providers_out: list[dict[str, Any]] = []
    for p in prov_stats.values():
        tot = p["steps_total"]
        comp = p["steps_completed"]
        rel = round(100.0 * comp / tot, 1) if tot > 0 else None
        fp_rate = round(100.0 * p["first_pass_steps"] / tot, 1) if tot > 0 else None
        crit_rate = round(100.0 * p["impl_critic_pass"] / p["impl_critic_total"], 1) if p["impl_critic_total"] > 0 else None
        avg_dur = int(p["duration_ms_sum"] / p["duration_samples"]) if p["duration_samples"] > 0 else 0
        cost_per_step = round(p["monthly_cost_usd"] / comp, 2) if (comp > 0 and p["monthly_cost_usd"] > 0) else (0.0 if p["is_local_zero_cost"] else None)
        providers_out.append(
            {
                "provider": p["provider"],
                "is_local_zero_cost": p["is_local_zero_cost"],
                "models": p["models"],
                "steps_total": tot,
                "steps_completed": comp,
                "steps_failed": p["steps_failed"],
                "timeout_count": p["timeout_count"],
                "reliability_pct": rel,
                "first_pass_pct": fp_rate,
                "cross_critic_pass_pct": crit_rate,
                "avg_duration_ms": avg_dur,
                "tokens_total": p["tokens_in"] + p["tokens_out"],
                "monthly_cost_usd": p["monthly_cost_usd"],
                "currency": p["currency"],
                "cost_per_completed_step_usd": cost_per_step,
                "next_renewal_date": p["next_renewal_date"],
                "days_to_renewal": p["days_to_renewal"],
            }
        )
    providers_out.sort(key=lambda x: (-x["steps_completed"], x["provider"]))

    cap_matrix: dict[str, list[dict[str, Any]]] = {}
    for cap, pmap in sorted(cap_stats.items()):
        ranked = [
            {
                "provider": pr,
                "completed": v["completed"],
                "total": v["total"],
                "reliability_pct": round(100.0 * v["completed"] / max(1, v["total"]), 1),
                "timeouts": v["timeouts"],
            }
            for pr, v in pmap.items()
        ]
        ranked.sort(key=lambda x: (-x["reliability_pct"], x["timeouts"], -x["completed"], x["provider"]))
        cap_matrix[cap] = ranked

    return {
        "ok": True,
        "source": "passive_prod_eval",
        "workflows_analyzed": len(wf_rows),
        "providers": providers_out,
        "capability_matrix": cap_matrix,
    }


def recommend_subscriptions(
    prod_eval: dict[str, Any],
    active_scores: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Generate explainable KEEP / REVIEW_DOWNGRADE / CANDIDATE_CANCEL recommendations."""
    act = active_scores or {}
    recs: list[dict[str, Any]] = []
    for p in prod_eval.get("providers") or []:
        prov = p["provider"]
        p_act = act.get(prov) or {}
        avg_active = (
            round(sum(v["avg_score"] for v in p_act.values()) / len(p_act), 3)
            if p_act
            else None
        )
        cost = float(p.get("monthly_cost_usd") or 0.0)
        cur_code = str(p.get("currency") or "USD").upper()
        cur_sym = "€" if cur_code == "EUR" else ("$" if cur_code == "USD" else f"{cur_code} ")
        tot = int(p.get("steps_total") or 0)
        rel = p.get("reliability_pct")
        timeouts = int(p.get("timeout_count") or 0)
        reasons: list[str] = []

        if p.get("is_local_zero_cost"):
            action = "KEEP_LOCAL_ZERO_COST"
            reasons.append("$0 local pool; required for confidential local-only tasks and cloud offload")
        elif cost > 0 and tot == 0 and avg_active is None:
            action = "CANDIDATE_CANCEL"
            reasons.append(f"0 completed steps at {cur_sym}{cost:.0f}/mo")
        elif cost >= 50.0 and ((rel is not None and rel < 65.0) or (avg_active is not None and avg_active < 0.65)):
            action = "REVIEW_DOWNGRADE"
            if rel is not None and rel < 65.0:
                reasons.append(f"low production reliability ({rel}%, timeouts: {timeouts})")
            if avg_active is not None and avg_active < 0.65:
                reasons.append(f"low Golden Suite score ({avg_active})")
        elif tot == 0 and avg_active is None:
            action = "INSUFFICIENT_DATA"
            reasons.append("no Prod-Eval or Golden Suite data yet — run `aiwa eval run`")
        else:
            action = "KEEP"
            if rel is not None:
                reasons.append(f"prod reliability {rel}% ({p['steps_completed']}/{tot})")
            if avg_active is not None:
                reasons.append(f"Golden Suite avg={avg_active}")
            if timeouts > 0:
                reasons.append(f"watch: {timeouts} timeout(s) — verify headless CLI flags")

        recs.append(
            {
                "provider": prov,
                "action": action,
                "monthly_cost_usd": cost,
                "currency": cur_code,
                "days_to_renewal": p.get("days_to_renewal"),
                "renewal_alert": isinstance(p.get("days_to_renewal"), int) and 0 <= p["days_to_renewal"] <= 10,
                "prod_reliability_pct": rel,
                "golden_avg_score": avg_active,
                "reasons": reasons,
            }
        )
    return recs


def recommend_router_weights(
    prod_eval: dict[str, Any],
    active_scores: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Produce an auditable capability -> provider routing recommendation (never auto-mutates config)."""
    act = active_scores or {}
    caps = {"coding", "critic", "research", "writing", "confidential_local"}
    caps.update((prod_eval.get("capability_matrix") or {}).keys())
    for pmap in act.values():
        caps.update(pmap.keys())

    prod_by_cap = prod_eval.get("capability_matrix") or {}
    matrix: dict[str, list[dict[str, Any]]] = {}
    for cap in sorted(caps):
        cand_provs: set[str] = set()
        for row in prod_by_cap.get(cap) or []:
            cand_provs.add(row["provider"])
        for prov, cmap in act.items():
            if cap in cmap:
                cand_provs.add(prov)
        if "confidential" in cap:
            cand_provs = {"local_ollama"}

        ranked: list[dict[str, Any]] = []
        for prov in sorted(cand_provs):
            p_row = next((r for r in (prod_by_cap.get(cap) or []) if r["provider"] == prov), None)
            a_row = (act.get(prov) or {}).get(cap)
            prod_s = (p_row["reliability_pct"] / 100.0) if p_row else None
            act_s = a_row["avg_score"] if a_row else None
            if prod_s is not None and act_s is not None:
                combined = round(0.55 * act_s + 0.45 * prod_s, 3)
            elif act_s is not None:
                combined = round(act_s, 3)
            elif prod_s is not None:
                combined = round(prod_s, 3)
            else:
                combined = 0.5
            # Mild tie-breaker preference for $0 local when quality is strong (>= 0.80)
            if prov == "local_ollama" and combined >= 0.80:
                combined = round(min(1.0, combined + 0.05), 3)
            ranked.append(
                {
                    "provider": prov,
                    "suggested_weight": combined,
                    "golden_score": act_s,
                    "prod_reliability": prod_s,
                    "zero_cost": prov == "local_ollama",
                }
            )
        ranked.sort(key=lambda x: (-x["suggested_weight"], x["provider"]))
        matrix[cap] = ranked
    return {"ok": True, "auto_applied": False, "capabilities": matrix}


def build_eval_executive_report(
    *,
    workflows_db: Path | str = DEFAULT_WORKFLOWS_DB,
    eval_db: Path | str = DEFAULT_EVAL_DB,
    tco_registry: Path | str | None = None,
) -> dict[str, Any]:
    """Assemble full Meta-Eval executive report combining Passive Prod-Eval, Golden Suite, Drift & TCO."""
    prod = compute_prod_eval(workflows_db=workflows_db, tco_registry=tco_registry)
    store = EvalStore(eval_db)
    active_scores = store.latest_capability_scores()
    drift = store.detect_drift()
    sub_recs = recommend_subscriptions(prod, active_scores)
    router_recs = recommend_router_weights(prod, active_scores)
    return {
        "ok": True,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "prod_eval": prod,
        "golden_scores": active_scores,
        "recent_runs": store.list_runs(limit=10),
        "drift_alerts": drift,
        "subscription_recommendations": sub_recs,
        "router_recommendations": router_recs,
    }
