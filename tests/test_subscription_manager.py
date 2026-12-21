from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
FINOPS_DIR = REPO_ROOT / "modules" / "finops-registry"
SUB_MANAGER = FINOPS_DIR / "sub_manager.py"
EXAMPLES_DIR = FINOPS_DIR / "examples"

sys.path.insert(0, str(FINOPS_DIR))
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
from submanager.pricing import load_rates, load_subscriptions, match_rate  # noqa: E402
from submanager.report import build_report, classify_renewal, render_markdown  # noqa: E402
from submanager.store import TelemetryStore  # noqa: E402


class SubscriptionManagerTests(unittest.TestCase):
    def test_validate_bundled_examples(self) -> None:
        today = datetime.date(2026, 12, 21)
        subs, sub_probs = load_subscriptions(EXAMPLES_DIR / "subscriptions.example.yaml")
        rates, rate_probs = load_rates(EXAMPLES_DIR / "rates.example.yaml", today=today)
        self.assertEqual(sub_probs, [])
        self.assertEqual(rate_probs, [])
        self.assertGreaterEqual(len(subs), 5)
        self.assertGreaterEqual(len(rates), 4)
        # Unknown model stays explicitly unpriced (never guessed)
        self.assertIsNone(match_rate(rates, "nonexistent-model-xyz", as_of=today))

    def test_store_0600_permissions_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "sub" / "telemetry.db"
            with TelemetryStore(db) as store:
                store.replace_source_usage(
                    "codex",
                    [
                        {
                            "day": "2026-12-20",
                            "provider": "codex",
                            "sessions": 1,
                            "requests": 2,
                            "input_tokens": 1000,
                            "output_tokens": 500,
                        }
                    ],
                    [
                        {
                            "day": "2026-12-20",
                            "provider": "codex",
                            "model": "gpt-5-codex",
                            "requests": 2,
                            "input_tokens": 1000,
                            "output_tokens": 500,
                        }
                    ],
                    "2026-12-21T00:00:00+00:00",
                )
            if os.name != "nt":
                mode = stat.S_IMODE(os.lstat(db).st_mode)
                self.assertEqual(mode, 0o600, f"Expected 0600 DB permissions, got {oct(mode)}")

            # Symlink DB must be rejected fail-closed
            link = Path(td) / "link.db"
            link.symlink_to(db)
            with self.assertRaises(ValueError):
                TelemetryStore(link)

            # Symlink YAML must be rejected fail-closed
            yaml_link = Path(td) / "subs-link.yaml"
            yaml_link.symlink_to(EXAMPLES_DIR / "subscriptions.example.yaml")
            with self.assertRaises(ValueError):
                load_subscriptions(yaml_link)

    def test_all_collectors_including_readonly_opencode_sqlite(self) -> None:
        # Built-in file collectors on synthetic logs
        p_codex, m_codex = collect_codex(EXAMPLES_DIR / "logs" / "codex")
        self.assertEqual(len(p_codex), 3)
        self.assertEqual(m_codex[0]["model"], "gpt-5-codex")

        p_claude, _ = collect_claude_ccusage(EXAMPLES_DIR / "logs" / "ccusage")
        self.assertEqual(len(p_claude), 2)

        p_kimi, _ = collect_kimi(EXAMPLES_DIR / "logs" / "kimi")
        self.assertEqual(len(p_kimi), 1)

        p_ollama, _ = collect_ollama(EXAMPLES_DIR / "logs" / "ollama")
        self.assertEqual(len(p_ollama), 3)

        p_gen, _ = collect_generic_jsonl(EXAMPLES_DIR / "logs" / "generic")
        self.assertEqual(len(p_gen), 1)

        # OpenCode read-only SQLite collector
        with tempfile.TemporaryDirectory() as td:
            oc_db = Path(td) / "opencode.db"
            conn = sqlite3.connect(str(oc_db))
            conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
            payload = {
                "providerID": "opencode",
                "modelID": "kimi-k2",
                "tokens": {"input": 500000, "output": 120000, "cache": {"read": 80000, "write": 10000}},
                "prompt": "SECRET USER PROMPT THAT MUST NEVER BE STORED",
            }
            ts_ms = int(datetime.datetime(2026, 12, 20, 12, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
            conn.execute("INSERT INTO message VALUES (?, ?, ?, ?)", ("m1", "s1", ts_ms, json.dumps(payload)))
            conn.commit()
            conn.close()

            p_oc, m_oc = collect_opencode(oc_db)
            self.assertEqual(len(p_oc), 1)
            self.assertEqual(p_oc[0]["input_tokens"], 500000)
            self.assertEqual(m_oc[0]["model"], "kimi-k2")
            self.assertNotIn("SECRET USER PROMPT", json.dumps(p_oc) + json.dumps(m_oc))

    def test_privacy_bounded_receipt_importer_strips_subject_and_body(self) -> None:
        res = filter_billing_receipts(
            EXAMPLES_DIR / "receipts.example.json",
            {"cloud-vendor.example.invalid"},
        )
        self.assertEqual(len(res["accepted"]), 1)
        self.assertEqual(res["skipped"], 1)
        rec = res["accepted"][0]
        self.assertEqual(rec["amount"], 20.0)
        self.assertEqual(rec["currency"], "USD")
        self.assertNotIn("subject", rec)
        self.assertNotIn("body", rec)
        self.assertNotIn("sender", rec)
        serialized = json.dumps(res)
        self.assertNotIn("Private invoice email subject", serialized)
        self.assertNotIn("account number 0000", serialized)

    def test_report_measured_estimated_unavailable_fx_and_signals(self) -> None:
        today = datetime.date(2026, 12, 21)
        subs, _ = load_subscriptions(EXAMPLES_DIR / "subscriptions.example.yaml")
        rates, _ = load_rates(EXAMPLES_DIR / "rates.example.yaml", today=today)
        samples, probs = load_quota_snapshots(EXAMPLES_DIR / "quota-snapshot.example.json")
        self.assertEqual(probs, [])

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "tel.db"
            with TelemetryStore(db) as store:
                for src, fn, path in (
                    ("codex", collect_codex, EXAMPLES_DIR / "logs" / "codex"),
                    ("claude_ccusage", collect_claude_ccusage, EXAMPLES_DIR / "logs" / "ccusage"),
                    ("ollama", collect_ollama, EXAMPLES_DIR / "logs" / "ollama"),
                ):
                    pr, mr = fn(path)
                    store.replace_source_usage(src, pr, mr, "2026-12-21T00:00:00Z")
                store.upsert_quota_samples(samples)

                # Multi-currency without FX: EUR & USD kept separate, no fabricated conversion
                rep = build_report(subs, rates, store, days=30, today=today)
                self.assertIn("USD", rep["totals_by_currency"])
                self.assertIn("EUR", rep["totals_by_currency"])
                self.assertFalse(rep["fx_summary"]["fx_supplied"])
                self.assertIsNone(rep["fx_summary"]["converted_monthly_total"])

                by_id = {s["id"]: s for s in rep["subscriptions"]}
                self.assertEqual(by_id["codex-pro"]["measured"]["provenance"], "measured")
                self.assertEqual(by_id["codex-pro"]["estimated"]["provenance"], "estimated")
                self.assertEqual(by_id["codex-pro"]["recommendation"]["signal"], "renew")
                self.assertEqual(by_id["claude-ide"]["recommendation"]["signal"], "downgrade")
                self.assertEqual(by_id["web-chat-only"]["measured"]["provenance"], "unavailable")
                self.assertEqual(by_id["web-chat-only"]["recommendation"]["signal"], "verify")
                self.assertEqual(by_id["local-ollama"]["recommendation"]["signal"], "keep")
                self.assertTrue(by_id["local-ollama"]["estimated"]["is_avoided_local_benchmark"])

                # With explicit user-supplied FX rates
                rep_fx = build_report(subs, rates, store, days=30, today=today, fx_rates={"EUR_USD": 1.10})
                self.assertTrue(rep_fx["fx_summary"]["fx_supplied"])
                self.assertAlmostEqual(rep_fx["fx_summary"]["converted_monthly_total"], 73.20, places=2)

                md = render_markdown(rep)
                self.assertIn("NOT guaranteed or proven cash savings", md)
                self.assertIn("CRITICAL_7D", md)

                # Cancel signal when logs ARE scanned for provider with 0 usage in window
                zero_sub = [
                    {
                        "id": "idle-codex",
                        "name": "Idle Codex",
                        "provider": "codex",
                        "plan": "Pro",
                        "category": "llm-subscription",
                        "billing_cycle": "monthly",
                        "cost": 20.0,
                        "monthly_cost": 20.0,
                        "annual_cost": 240.0,
                        "currency": "USD",
                        "status": "active",
                        "renewal_date": "2026-12-19",
                        "lower_tier_cost": None,
                        "budget_cap": None,
                        "local_baseline_model": None,
                        "has_local_logs": True,
                        "notes": "",
                    }
                ]
                rep_future = build_report(zero_sub, rates, store, days=7, today=datetime.date(2027, 3, 1))
                self.assertEqual(rep_future["subscriptions"][0]["recommendation"]["signal"], "cancel")
                self.assertEqual(classify_renewal("2026-12-19", datetime.date(2026, 12, 21))["status"], "overdue")

    def test_cli_demo_validate_scan_query_report_and_receipts(self) -> None:
        # 1. Demo JSON & Markdown
        res_demo = subprocess.run(
            [sys.executable, str(SUB_MANAGER), "demo", "--format", "json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_demo.returncode, 0, res_demo.stderr)
        parsed = json.loads(res_demo.stdout)
        self.assertEqual(parsed["schema"], "aiwa-subscription-report-v1")
        self.assertEqual(len(parsed["subscriptions"]), 5)

        # 2. Validate
        res_val = subprocess.run(
            [
                sys.executable,
                str(SUB_MANAGER),
                "validate",
                "--subscriptions",
                str(EXAMPLES_DIR / "subscriptions.example.yaml"),
                "--rates",
                str(EXAMPLES_DIR / "rates.example.yaml"),
                "--today",
                "2026-12-21",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_val.returncode, 0, res_val.stderr)

        # 3. Scan -> Query -> Report in temp dir
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "cli.db"
            res_scan = subprocess.run(
                [
                    sys.executable,
                    str(SUB_MANAGER),
                    "scan",
                    "--db",
                    str(db),
                    "--codex-dir",
                    str(EXAMPLES_DIR / "logs" / "codex"),
                    "--ollama-log",
                    str(EXAMPLES_DIR / "logs" / "ollama"),
                    "--quotas-file",
                    str(EXAMPLES_DIR / "quota-snapshot.example.json"),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_scan.returncode, 0, res_scan.stderr)
            scan_out = json.loads(res_scan.stdout)
            self.assertEqual(scan_out["quotas_imported"], 3)

            res_query = subprocess.run(
                [sys.executable, str(SUB_MANAGER), "query", "--db", str(db), "--today", "2026-12-21", "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_query.returncode, 0, res_query.stderr)
            self.assertEqual(len(json.loads(res_query.stdout)["providers"]), 2)

            res_rep = subprocess.run(
                [
                    sys.executable,
                    str(SUB_MANAGER),
                    "report",
                    "--db",
                    str(db),
                    "--subscriptions",
                    str(EXAMPLES_DIR / "subscriptions.example.yaml"),
                    "--rates",
                    str(EXAMPLES_DIR / "rates.example.yaml"),
                    "--today",
                    "2026-12-21",
                    "--format",
                    "markdown",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_rep.returncode, 0, res_rep.stderr)
            self.assertIn("Coding CLI Pro Plan", res_rep.stdout)

        # 4. Import receipts CLI
        res_rec = subprocess.run(
            [
                sys.executable,
                str(SUB_MANAGER),
                "import-receipts",
                "--file",
                str(EXAMPLES_DIR / "receipts.example.json"),
                "--allow-domain",
                "cloud-vendor.example.invalid",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_rec.returncode, 0, res_rec.stderr)
        self.assertEqual(len(json.loads(res_rec.stdout)["accepted"]), 1)


if __name__ == "__main__":
    unittest.main()
