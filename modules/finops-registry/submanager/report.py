"""Honest subscription utilization, renewal alert, routing & ROI reporting engine.

Strictly separates:
- `measured`: observed local token counts, active subscription charges, verified receipts.
- `estimated`: API-equivalent benchmark value at verified rates (explicitly NOT proven cash savings).
- `unavailable`: missing local logs, unpriced models, or absent live quota snapshots.
"""

from __future__ import annotations

import datetime
from typing import Any

from registry_check import parse_date
from submanager.pricing import estimate_tokens_cost, match_rate
from submanager.store import TelemetryStore


API_EQUIV_DISCLAIMER = (
    "API-equivalent figures are benchmark estimates computed at verified public API rates, "
    "NOT guaranteed or proven cash savings."
)


def classify_renewal(renewal_date_str: str | None, today: datetime.date) -> dict[str, Any]:
    if not renewal_date_str:
        return {"status": "none", "days_until": None, "renewal_date": None}
    dt = parse_date(renewal_date_str)
    if dt is None:
        return {"status": "invalid", "days_until": None, "renewal_date": renewal_date_str}
    delta = (dt - today).days
    if delta < 0:
        level = "overdue"
    elif delta <= 7:
        level = "critical_7d"
    elif delta <= 14:
        level = "warn_14d"
    elif delta <= 30:
        level = "upcoming_30d"
    else:
        level = "ok"
    return {"status": level, "days_until": delta, "renewal_date": renewal_date_str}


def _convert_currency(amount: float, src: str, dst: str, fx_rates: dict[str, float] | None) -> float | None:
    if src == dst:
        return amount
    if not fx_rates:
        return None
    direct_key = f"{src}_{dst}"
    if direct_key in fx_rates and fx_rates[direct_key] > 0:
        return round(amount * fx_rates[direct_key], 2)
    inv_key = f"{dst}_{src}"
    if inv_key in fx_rates and fx_rates[inv_key] > 0:
        return round(amount / fx_rates[inv_key], 2)
    return None


def build_report(
    subscriptions: list[dict[str, Any]],
    rates: list[dict[str, Any]],
    store: TelemetryStore,
    *,
    days: int = 30,
    today: datetime.date | None = None,
    fx_rates: dict[str, float] | None = None,
    base_currency: str = "USD",
) -> dict[str, Any]:
    ref_today = today or datetime.date.today()
    provider_usage = {r["provider"]: r for r in store.query_provider_usage(days=days, today=ref_today)}
    model_usage_rows = store.query_model_usage(days=days, today=ref_today)
    latest_quotas = store.query_latest_quotas()
    scanned_sources = store.scanned_sources()

    # Group model usage by provider
    models_by_provider: dict[str, list[dict[str, Any]]] = {}
    for row in model_usage_rows:
        models_by_provider.setdefault(row["provider"], []).append(row)

    totals_by_currency: dict[str, dict[str, float]] = {}
    converted_monthly_total: float | None = 0.0 if fx_rates is not None else None
    missing_fx_currencies: set[str] = set()

    renewal_alerts: list[dict[str, Any]] = []
    sub_reports: list[dict[str, Any]] = []
    routing_hints: list[str] = []

    for sub in subscriptions:
        if sub["status"] != "active":
            continue
        cur = sub["currency"]
        if sub["monthly_cost"] > 0:
            bucket = totals_by_currency.setdefault(cur, {"monthly": 0.0, "annual": 0.0})
            bucket["monthly"] = round(bucket["monthly"] + sub["monthly_cost"], 2)
            bucket["annual"] = round(bucket["annual"] + sub["annual_cost"], 2)
            if converted_monthly_total is not None:
                conv = _convert_currency(sub["monthly_cost"], cur, base_currency, fx_rates)
                if conv is None:
                    missing_fx_currencies.add(cur)
                else:
                    converted_monthly_total = round(converted_monthly_total + conv, 2)

        renewal = classify_renewal(sub["renewal_date"], ref_today)
        if renewal["status"] in ("overdue", "critical_7d", "warn_14d", "upcoming_30d"):
            renewal_alerts.append(
                {
                    "subscription_id": sub["id"],
                    "name": sub["name"],
                    "provider": sub["provider"],
                    "renewal_date": renewal["renewal_date"],
                    "days_until": renewal["days_until"],
                    "severity": renewal["status"],
                    "cost": sub["cost"],
                    "currency": cur,
                }
            )

        prov = sub["provider"]
        usage = provider_usage.get(prov)
        prov_models = models_by_provider.get(prov, [])
        quotas = latest_quotas.get(prov, [])

        is_local = sub["category"] == "local-hardware" or sub["billing_cycle"] == "free" or prov == "ollama"

        # Measured metrics
        if usage is not None:
            total_in = int(usage["input_tokens"])
            total_out = int(usage["output_tokens"])
            total_cache_r = int(usage["cache_read_tokens"])
            total_cache_w = int(usage["cache_write_tokens"])
            total_tokens = total_in + total_out + total_cache_r + total_cache_w
            cache_denom = total_in + total_cache_r
            cache_hit_pct = round((total_cache_r / cache_denom) * 100.0, 1) if cache_denom > 0 else 0.0
            measured_block: dict[str, Any] = {
                "provenance": "measured",
                "sessions": int(usage["sessions"]),
                "requests": int(usage["requests"]),
                "input_tokens": total_in,
                "output_tokens": total_out,
                "cache_read_tokens": total_cache_r,
                "cache_write_tokens": total_cache_w,
                "total_tokens": total_tokens,
                "cache_hit_ratio_pct": cache_hit_pct,
                "active_days": int(usage["active_days"]),
                "last_day": usage["last_day"],
            }
        else:
            measured_block = {
                "provenance": "unavailable",
                "reason": "no_local_logs_configured" if not sub["has_local_logs"] else "no_usage_in_window",
                "sessions": 0,
                "requests": 0,
                "total_tokens": 0,
            }

        # Estimated API-equivalent benchmark (or local avoided benchmark)
        est_usd = 0.0
        priced_models: list[str] = []
        unpriced_models: list[str] = []
        baseline_model_used: str | None = None

        if usage is not None and prov_models:
            for mrow in prov_models:
                if is_local and sub["local_baseline_model"]:
                    rate = match_rate(rates, sub["local_baseline_model"], as_of=ref_today)
                    baseline_model_used = sub["local_baseline_model"]
                else:
                    rate = match_rate(rates, mrow["model"], provider=prov, as_of=ref_today)
                if rate is None:
                    unpriced_models.append(mrow["model"])
                    continue
                priced_models.append(mrow["model"])
                est_usd += estimate_tokens_cost(
                    rate,
                    input_tokens=int(mrow["input_tokens"]),
                    output_tokens=int(mrow["output_tokens"]),
                    cache_read_tokens=int(mrow["cache_read_tokens"]),
                    cache_write_tokens=int(mrow["cache_write_tokens"]),
                )
            est_usd = round(est_usd, 2)

        if priced_models:
            estimated_block: dict[str, Any] = {
                "provenance": "estimated",
                "api_equivalent_usd": est_usd,
                "is_avoided_local_benchmark": is_local,
                "baseline_model": baseline_model_used,
                "priced_models": sorted(set(priced_models)),
                "unpriced_models": sorted(set(unpriced_models)),
                "disclaimer": API_EQUIV_DISCLAIMER,
            }
        else:
            estimated_block = {
                "provenance": "unavailable",
                "api_equivalent_usd": None,
                "is_avoided_local_benchmark": is_local,
                "baseline_model": baseline_model_used,
                "priced_models": [],
                "unpriced_models": sorted(set(unpriced_models)),
                "reason": "unpriced_models" if unpriced_models else "no_measured_tokens",
            }

        # Live quota block (explicitly unavailable unless supplied via quota-snapshot contract)
        if quotas:
            max_used_pct = max(
                (float(q["used_pct"]) for q in quotas if q.get("used_pct") is not None),
                default=None,
            )
            quota_block: dict[str, Any] = {
                "provenance": "measured" if max_used_pct is not None else "unavailable",
                "windows": quotas,
                "max_used_pct": max_used_pct,
            }
        else:
            max_used_pct = None
            quota_block = {
                "provenance": "unavailable",
                "windows": [],
                "max_used_pct": None,
                "reason": "no_quota_snapshot_imported",
            }

        # Deterministic recommendation signal (transparent rules)
        monthly_usd_cmp = _convert_currency(sub["monthly_cost"], cur, "USD", fx_rates)
        if is_local:
            if measured_block["provenance"] == "measured" and measured_block["requests"] > 0:
                signal, reason = "keep", "Active $0 local model workload"
            else:
                signal, reason = "verify", "No local model usage recorded in window"
        elif sub["category"] not in ("llm-subscription", "llm-api", "coding-agent"):
            signal, reason = "verify", "Non-LLM infrastructure/tool cost (track via TCO)"
        elif not sub["has_local_logs"]:
            signal, reason = "verify", "No local CLI logs available for this plan; verify utilization manually"
        elif measured_block["provenance"] == "unavailable":
            if prov in scanned_sources or any(prov in s for s in scanned_sources):
                signal, reason = "cancel", f"0 measured requests in the last {days} days despite scanned logs"
            else:
                signal, reason = "verify", "No collector logs scanned for this provider yet"
        elif estimated_block["provenance"] == "unavailable" or monthly_usd_cmp is None:
            signal, reason = "verify", "Measured tokens exist, but verified rate or FX conversion is unavailable"
        else:
            ratio = (est_usd / monthly_usd_cmp) if monthly_usd_cmp > 0 else 0.0
            if ratio >= 1.2:
                signal = "renew"
                reason = f"Est. API benchmark (${est_usd:.2f}) >= 1.2x monthly plan (${monthly_usd_cmp:.2f})"
            elif ratio >= 0.5:
                signal = "watch"
                reason = f"Est. API benchmark (${est_usd:.2f}) is {ratio:.2f}x monthly plan (${monthly_usd_cmp:.2f})"
            elif sub["lower_tier_cost"] is not None:
                signal = "downgrade"
                reason = (
                    f"Est. API benchmark (${est_usd:.2f}) < 0.5x monthly plan (${monthly_usd_cmp:.2f}); "
                    f"lower tier (${sub['lower_tier_cost']:.2f}/mo) configured"
                )
            else:
                signal = "downgrade"
                reason = f"Low utilization: est. API benchmark (${est_usd:.2f}) < 0.5x monthly plan (${monthly_usd_cmp:.2f})"

        if max_used_pct is not None and max_used_pct >= 85.0:
            routing_hints.append(
                f"{sub['name']} ({prov}) quota window is at {max_used_pct:.0f}% — shift routine drafts/summaries to $0 local models or an underutilized provider."
            )
        if signal == "downgrade":
            routing_hints.append(
                f"{sub['name']} ({prov}) is underutilized ({reason}) — consolidate workloads or downgrade before renewal."
            )

        sub_reports.append(
            {
                "id": sub["id"],
                "name": sub["name"],
                "provider": prov,
                "plan": sub["plan"],
                "category": sub["category"],
                "billing_cycle": sub["billing_cycle"],
                "monthly_cost": sub["monthly_cost"],
                "annual_cost": sub["annual_cost"],
                "currency": cur,
                "renewal": renewal,
                "measured": measured_block,
                "estimated": estimated_block,
                "quota": quota_block,
                "recommendation": {"signal": signal, "reason": reason},
            }
        )

    renewal_alerts.sort(key=lambda a: (a["days_until"] if a["days_until"] is not None else 9999, a["name"]))

    # Also summarize local model offloading if active
    if "ollama" in provider_usage and provider_usage["ollama"]["requests"] > 0:
        routing_hints.append(
            f"Local $0 Ollama handled {provider_usage['ollama']['requests']} requests in the last {days} days — keep routing routine/private tasks locally first."
        )

    return {
        "schema": "aiwa-subscription-report-v1",
        "generated_for_date": ref_today.isoformat(),
        "window_days": days,
        "disclaimer": API_EQUIV_DISCLAIMER,
        "totals_by_currency": dict(sorted(totals_by_currency.items())),
        "fx_summary": {
            "base_currency": base_currency,
            "fx_supplied": fx_rates is not None,
            "converted_monthly_total": converted_monthly_total if not missing_fx_currencies else None,
            "missing_fx_currencies": sorted(missing_fx_currencies),
        },
        "renewal_alerts": renewal_alerts,
        "subscriptions": sub_reports,
        "routing_recommendations": routing_hints,
    }


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# AI Subscription Manager Report ({report['window_days']}-day window as of {report['generated_for_date']})",
        "",
        f"> **Methodology:** {report['disclaimer']}",
        "",
        "## 1. Active Spend by Currency (Measured)",
        "",
    ]
    if report["totals_by_currency"]:
        for cur, vals in report["totals_by_currency"].items():
            lines.append(f"- **{cur}:** {vals['monthly']:.2f}/mo ({vals['annual']:.2f}/yr)")
    else:
        lines.append("- No active paid subscriptions recorded.")

    fx = report["fx_summary"]
    if fx["fx_supplied"] and fx["converted_monthly_total"] is not None:
        lines.append(
            f"- **Combined ({fx['base_currency']}, user-supplied FX):** {fx['converted_monthly_total']:.2f}/mo"
        )
    elif len(report["totals_by_currency"]) > 1:
        lines.append("- *Multi-currency totals kept separate (no FX rates fabricated; pass `--fx-rates` to convert).*")

    lines.extend(
        [
            "",
            "## 2. Subscription Utilization & Signals",
            "",
            "| Subscription | Plan/mo (Measured) | Tokens (Measured) | Cache Hit | API Equiv* (Estimated) | Quota | Signal |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
    )
    for s in report["subscriptions"]:
        plan_str = f"{s['monthly_cost']:.2f} {s['currency']}" if s["monthly_cost"] > 0 else f"0.00 {s['currency']}"
        meas = s["measured"]
        if meas["provenance"] == "measured":
            tok_str = f"{_fmt_tokens(meas['total_tokens'])} ({meas['requests']} req)"
            cache_str = f"{meas['cache_hit_ratio_pct']:.0f}%"
        else:
            tok_str = f"unavailable ({meas['reason']})"
            cache_str = "—"

        est = s["estimated"]
        if est["provenance"] == "estimated" and est["api_equivalent_usd"] is not None:
            suffix = " avoided*" if est["is_avoided_local_benchmark"] else " est.*"
            est_str = f"~${est['api_equivalent_usd']:.2f}{suffix}"
        else:
            est_str = f"unavailable ({est.get('reason', 'n/a')})"

        q = s["quota"]
        if q["max_used_pct"] is not None:
            q_str = f"{q['max_used_pct']:.0f}% used"
        else:
            q_str = "unavailable"

        sig = s["recommendation"]["signal"].upper()
        lines.append(f"| {s['name']} | {plan_str} | {tok_str} | {cache_str} | {est_str} | {q_str} | **{sig}** |")

    if report["renewal_alerts"]:
        lines.extend(["", "## 3. Upcoming Renewal Alerts", ""])
        for a in report["renewal_alerts"]:
            lines.append(
                f"- **[{a['severity'].upper()}]** {a['name']} — renews `{a['renewal_date']}` "
                f"({a['days_until']}d, {a['cost']:.2f} {a['currency']})"
            )

    if report["routing_recommendations"]:
        lines.extend(["", "## 4. Optimization & Routing Recommendations", ""])
        for hint in report["routing_recommendations"]:
            lines.append(f"- {hint}")

    lines.extend(["", "*`*` Benchmark estimate at verified public API rates — not proven cash savings.*", ""])
    return "\n".join(lines)
