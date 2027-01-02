#!/usr/bin/env python3
"""AIWA AI Subscription Manager CLI (extends modules/finops-registry).

Pure Python 3.9+ standard library + built-in SQLite WAL (0600 permissions).
Zero network calls, zero third-party packages, zero prompt text retention.

Subcommands:
  validate         Validate subscriptions YAML and verified API rates YAML.
  scan             Scan local CLI usage logs & optional quota snapshots into SQLite WAL.
  query            Query daily/window token telemetry from local SQLite DB.
  report           Generate Measured / Estimated / Unavailable ROI & renewal report.
  import-receipts  Privacy-bounded billing receipt filter (strict vendor-domain allowlist).
  demo             Run a 100% offline end-to-end demo on bundled synthetic fixtures.
"""

from __future__ import annotations

import argparse
import datetime
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

MODULE_DIR = Path(__file__).resolve().parent
if str(MODULE_DIR) not in sys.path:
    sys.path.insert(0, str(MODULE_DIR))

from registry_check import parse_date  # noqa: E402
from submanager.collectors import (  # noqa: E402
    collect_claude_ccusage,
    collect_codex,
    collect_generic_jsonl,
    collect_kimi,
    collect_ollama,
    collect_opencode,
    filter_billing_receipts,
    load_quota_snapshots,
)
from submanager.pricing import load_rates, load_subscriptions  # noqa: E402
from submanager.report import build_report, render_markdown  # noqa: E402
from submanager.store import TelemetryStore  # noqa: E402

EXAMPLES_DIR = MODULE_DIR / "examples"


def _now_iso() -> str:
    return datetime.datetime.now(tz=datetime.timezone.utc).replace(microsecond=0).isoformat()


def _parse_fx_arg(raw: str | None) -> dict[str, float] | None:
    if not raw:
        return None
    p = Path(raw)
    text = p.read_text(encoding="utf-8") if p.is_file() else raw
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("--fx-rates must be a JSON object like '{\"EUR_USD\": 1.08}'")
    return {str(k).upper(): float(v) for k, v in parsed.items()}


def _cmd_validate(args: argparse.Namespace) -> int:
    today = parse_date(args.today) if args.today else datetime.date.today()
    if today is None:
        print("ERROR: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    subs, sub_probs = load_subscriptions(args.subscriptions)
    rates, rate_probs = load_rates(args.rates, today=today)
    all_probs = sub_probs + rate_probs
    for p in all_probs:
        print(p, file=sys.stderr)
    if all_probs:
        return 1
    print(f"OK: validated {len(subs)} subscriptions and {len(rates)} verified rate entries.")
    return 0


def _run_scan(
    db_path: Path,
    *,
    codex_dir: Path | None = None,
    ccusage_path: Path | None = None,
    opencode_db: Path | None = None,
    kimi_dir: Path | None = None,
    ollama_path: Path | None = None,
    jsonl_dir: Path | None = None,
    quotas_file: Path | None = None,
) -> dict[str, Any]:
    now_iso = _now_iso()
    summary: dict[str, Any] = {"db": str(db_path), "collectors": {}, "quotas_imported": 0}
    collector_specs = [
        ("codex", codex_dir, collect_codex),
        ("claude_ccusage", ccusage_path, collect_claude_ccusage),
        ("opencode", opencode_db, collect_opencode),
        ("kimi", kimi_dir, collect_kimi),
        ("ollama", ollama_path, collect_ollama),
        ("generic_jsonl", jsonl_dir, collect_generic_jsonl),
    ]
    with TelemetryStore(db_path) as store:
        for name, path, fn in collector_specs:
            if path is None:
                continue
            prows, mrows = fn(path)
            store.replace_source_usage(name, prows, mrows, now_iso)
            summary["collectors"][name] = {
                "provider_days": len(prows),
                "model_days": len(mrows),
                "total_requests": sum(int(r["requests"]) for r in prows),
            }
        if quotas_file is not None:
            samples, probs = load_quota_snapshots(quotas_file)
            if probs:
                raise ValueError("; ".join(probs))
            summary["quotas_imported"] = store.upsert_quota_samples(samples)
    return summary


def _cmd_scan(args: argparse.Namespace) -> int:
    try:
        summary = _run_scan(
            args.db,
            codex_dir=args.codex_dir,
            ccusage_path=args.ccusage_file,
            opencode_db=args.opencode_db,
            kimi_dir=args.kimi_dir,
            ollama_path=args.ollama_log,
            jsonl_dir=args.jsonl_dir,
            quotas_file=args.quotas_file,
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: scan failed ({exc})", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"OK: scanned into {summary['db']} (quotas={summary['quotas_imported']})")
        for name, stats in summary["collectors"].items():
            print(f"  - {name}: {stats['total_requests']} requests across {stats['provider_days']} provider-day(s)")
    return 0


def _cmd_query(args: argparse.Namespace) -> int:
    today = parse_date(args.today) if args.today else datetime.date.today()
    if today is None:
        print("ERROR: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    with TelemetryStore(args.db) as store:
        payload = {
            "window_days": args.days,
            "as_of": today.isoformat(),
            "providers": store.query_provider_usage(days=args.days, today=today),
            "models": store.query_model_usage(days=args.days, today=today),
            "latest_quotas": store.query_latest_quotas(),
        }
    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Telemetry ({args.days}d as of {today.isoformat()}):")
        for row in payload["providers"]:
            tot = row["input_tokens"] + row["output_tokens"] + row["cache_read_tokens"] + row["cache_write_tokens"]
            print(f"  - {row['provider']}: {row['requests']} req, {tot:,} tokens ({row['active_days']} active days)")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    today = parse_date(args.today) if args.today else datetime.date.today()
    if today is None:
        print("ERROR: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    subs, sub_probs = load_subscriptions(args.subscriptions)
    rates, rate_probs = load_rates(args.rates, today=today)
    if sub_probs or rate_probs:
        for p in sub_probs + rate_probs:
            print(p, file=sys.stderr)
        return 1
    fx_rates = _parse_fx_arg(args.fx_rates)
    with TelemetryStore(args.db) as store:
        rep = build_report(
            subs,
            rates,
            store,
            days=args.days,
            today=today,
            fx_rates=fx_rates,
            base_currency=args.base_currency.upper(),
        )
    if args.format == "json":
        print(json.dumps(rep, indent=2))
    else:
        print(render_markdown(rep))
    return 0


def _cmd_import_receipts(args: argparse.Namespace) -> int:
    try:
        res = filter_billing_receipts(args.file, set(args.allow_domain or []))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: receipt import failed ({exc})", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"OK: accepted {len(res['accepted'])} billing receipt(s), skipped {res['skipped']} "
            f"(domains: {', '.join(res['allowed_domains'])})"
        )
        for item in res["accepted"]:
            print(
                f"  - {item['billed_at']} | {item['vendor']} ({item['plan']}): "
                f"{item['amount']:.2f} {item['currency']} (renews: {item['renewal_date'] or 'n/a'})"
            )
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    demo_today = datetime.date(2026, 12, 21)
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "demo-telemetry.db"
        _run_scan(
            db,
            codex_dir=EXAMPLES_DIR / "logs" / "codex",
            ccusage_path=EXAMPLES_DIR / "logs" / "ccusage",
            kimi_dir=EXAMPLES_DIR / "logs" / "kimi",
            ollama_path=EXAMPLES_DIR / "logs" / "ollama",
            jsonl_dir=EXAMPLES_DIR / "logs" / "generic",
            quotas_file=EXAMPLES_DIR / "quota-snapshot.example.json",
        )
        subs, sub_probs = load_subscriptions(EXAMPLES_DIR / "subscriptions.example.yaml")
        rates, rate_probs = load_rates(EXAMPLES_DIR / "rates.example.yaml", today=demo_today)
        if sub_probs or rate_probs:
            print(f"ERROR: invalid bundled examples: {sub_probs + rate_probs}", file=sys.stderr)
            return 2
        with TelemetryStore(db) as store:
            rep = build_report(subs, rates, store, days=30, today=demo_today)
    if args.format == "json":
        print(json.dumps(rep, indent=2))
    else:
        print(render_markdown(rep))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIWA AI Subscription Manager (zero-dependency FinOps telemetry)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate subscriptions YAML and verified API rates YAML")
    p_val.add_argument("--subscriptions", type=Path, default=EXAMPLES_DIR / "subscriptions.example.yaml")
    p_val.add_argument("--rates", type=Path, default=EXAMPLES_DIR / "rates.example.yaml")
    p_val.add_argument("--today", help="Override reference date (YYYY-MM-DD)")

    p_scan = sub.add_parser("scan", help="Scan local CLI usage logs & optional quota snapshots into SQLite WAL")
    p_scan.add_argument("--db", type=Path, required=True)
    p_scan.add_argument("--codex-dir", type=Path)
    p_scan.add_argument("--ccusage-file", type=Path)
    p_scan.add_argument("--opencode-db", type=Path)
    p_scan.add_argument("--kimi-dir", type=Path)
    p_scan.add_argument("--ollama-log", type=Path)
    p_scan.add_argument("--jsonl-dir", type=Path)
    p_scan.add_argument("--quotas-file", type=Path)
    p_scan.add_argument("--json", action="store_true", dest="as_json")

    p_query = sub.add_parser("query", help="Query aggregated usage from local SQLite telemetry DB")
    p_query.add_argument("--db", type=Path, required=True)
    p_query.add_argument("--days", type=int, default=30)
    p_query.add_argument("--today", help="Override reference date (YYYY-MM-DD)")
    p_query.add_argument("--json", action="store_true", dest="as_json")

    p_rep = sub.add_parser("report", help="Generate Measured/Estimated/Unavailable ROI & renewal report")
    p_rep.add_argument("--subscriptions", type=Path, default=EXAMPLES_DIR / "subscriptions.example.yaml")
    p_rep.add_argument("--rates", type=Path, default=EXAMPLES_DIR / "rates.example.yaml")
    p_rep.add_argument("--db", type=Path, required=True)
    p_rep.add_argument("--days", type=int, default=30)
    p_rep.add_argument("--today", help="Override reference date (YYYY-MM-DD)")
    p_rep.add_argument("--fx-rates", help="Optional JSON string or file path mapping FX pairs, e.g. '{\"EUR_USD\":1.08}'")
    p_rep.add_argument("--base-currency", default="USD")
    p_rep.add_argument("--format", choices=("markdown", "json"), default="markdown")

    p_rec = sub.add_parser("import-receipts", help="Filter normalized billing receipts by strict vendor domain allowlist")
    p_rec.add_argument("--file", type=Path, required=True)
    p_rec.add_argument("--allow-domain", action="append", required=True)
    p_rec.add_argument("--json", action="store_true", dest="as_json")

    p_demo = sub.add_parser("demo", help="Run 100%% offline end-to-end demo on bundled synthetic fixtures")
    p_demo.add_argument("--format", choices=("markdown", "json"), default="markdown")

    args = parser.parse_args(argv)
    handlers = {
        "validate": _cmd_validate,
        "scan": _cmd_scan,
        "query": _cmd_query,
        "report": _cmd_report,
        "import-receipts": _cmd_import_receipts,
        "demo": _cmd_demo,
    }
    return handlers[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
