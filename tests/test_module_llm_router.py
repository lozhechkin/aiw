from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = REPO_ROOT / "modules" / "llm-router"
sys.path.insert(0, str(MODULE_DIR))

import llm_router as router  # noqa: E402


class TestModuleLlmRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.example_pool_path = MODULE_DIR / "llm-pool.example.yaml"
        self.example_quotas_path = MODULE_DIR / "quotas.example.json"
        self.pool = router.load_pool_config(self.example_pool_path)
        self.quotas = json.loads(self.example_quotas_path.read_text(encoding="utf-8"))

    def test_example_pool_validates_cleanly(self) -> None:
        self.assertEqual(router.validate_pool_config(self.pool), [])

    def test_validate_catches_schema_and_policy_errors(self) -> None:
        bad = {
            "defaults": {"quota_fuse_pct": 120.0, "unknown_quota_headroom": 2.0, "default_sensitivity": "secret"},
            "profiles": {"p1": {"task_class": "bogus", "complexity": "x", "modality": "y", "latency_sla": "z", "only_free_local": "maybe"}},
            "backends": [
                {
                    "id": "b1",
                    "provider": "p",
                    "model": "m",
                    "lane": "http_prepaid_api",
                    "billing_mode": "subscription-cli",
                    "policy_status": "sanctioned",
                    "trusted_pool": "notabool",
                    "enabled": "notabool",
                    "max_sensitivity": "secret",
                    "max_context_tokens": 0,
                    "latency_ms_p50": -1,
                    "weight": 0,
                    "monthly_fixed_usd": -5,
                    "monthly_budget_cap_usd": -1,
                    "capabilities": {"unknown_cap": 1.5},
                }
            ],
        }
        errs = "\n".join(router.validate_pool_config(bad))
        for needle in (
            "quota_fuse_pct",
            "unknown_quota_headroom",
            "default_sensitivity",
            "profiles.p1",
            "requires lane 'cli_subscription'",
            "subscription-cli must have policy_status 'cli-only-no-proxy'",
            "trusted_pool must be boolean",
            "max_context_tokens",
            "weight must be > 0",
            "monthly_fixed_usd",
            "unknown capability",
        ):
            self.assertIn(needle, errs)

    def test_secret_and_unknown_sensitivity_fail_closed(self) -> None:
        for sens in ("secret", "top-secret-unknown"):
            res = router.select_route(
                self.pool,
                {"profile": "aiwa-smart", "sensitivity": sens},
                quotas_snap=self.quotas,
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "secret_blocked")
            self.assertEqual(res["candidates"], [])

    def test_untrusted_provider_rejected_for_private_data(self) -> None:
        cfg = json.loads(json.dumps(self.pool))
        cfg["backends"].append(
            {
                "id": "untrusted-cloud",
                "provider": "thirdparty",
                "model": "ext-1",
                "lane": "http_prepaid_api",
                "billing_mode": "subscription-api",
                "policy_status": "sanctioned",
                "trusted_pool": False,
                "max_sensitivity": "public",
                "enabled": True,
                "latency_ms_p50": 500,
                "max_context_tokens": 128000,
                "weight": 1.0,
                "capabilities": {"balanced": 1.0, "deep": 1.0},
            }
        )
        res_priv = router.select_route(cfg, {"profile": "aiwa-auto", "sensitivity": "confidential"}, quotas_snap=self.quotas)
        rej = {r["id"]: r["reason"] for r in res_priv["rejected"]}
        self.assertEqual(rej.get("untrusted-cloud"), "untrusted_provider")

        res_pub = router.select_route(cfg, {"profile": "aiwa-auto", "sensitivity": "public"}, quotas_snap=self.quotas)
        self.assertIn("untrusted-cloud", {c["id"] for c in res_pub["candidates"]})

    def test_cli_only_no_proxy_gate_and_local_pause_failover(self) -> None:
        res_http = router.select_route(
            self.pool,
            {
                "profile": "aiwa-smart",
                "caller_mode": "http_proxy",
                "allowed_lanes": ["http_local", "http_prepaid_api", "cli_subscription"],
            },
            quotas_snap=self.quotas,
        )
        rej_http = {r["id"]: r["reason"] for r in res_http["rejected"]}
        self.assertEqual(rej_http.get("sub-cli-frontier"), "no_oauth_proxy")
        self.assertEqual(rej_http.get("local-large"), "node_paused")
        self.assertTrue(res_http["ok"])
        self.assertEqual(res_http["candidates"][0]["id"], "sub-api-primary")

        res_cli = router.select_route(
            self.pool,
            {
                "profile": "aiwa-smart",
                "caller_mode": "cli_worker",
                "allowed_lanes": ["http_local", "http_prepaid_api", "cli_subscription"],
            },
            quotas_snap=self.quotas,
        )
        self.assertTrue(res_cli["ok"])
        self.assertEqual(res_cli["candidates"][0]["id"], "sub-cli-frontier")

    def test_low_complexity_prefers_free_local_and_quota_fuse_blocks_saturated(self) -> None:
        res_fast = router.select_route(self.pool, {"profile": "aiwa-fast"}, quotas_snap=self.quotas)
        self.assertTrue(res_fast["ok"])
        self.assertEqual(res_fast["candidates"][0]["id"], "local-fast")

        saturated = json.loads(json.dumps(self.quotas))
        saturated["providers"]["prepaid_coding"]["windows"][0]["used_percent"] = 95.0
        res_fuse = router.select_route(self.pool, {"profile": "aiwa-smart"}, quotas_snap=saturated)
        self.assertTrue(res_fuse["ok"])
        rej = {r["id"]: r["reason"] for r in res_fuse["rejected"]}
        self.assertEqual(rej.get("sub-api-primary"), "quota_fuse>=92%")
        self.assertEqual(res_fuse["candidates"][0]["id"], "local-fast")

    def test_telemetry_roi_boost_and_symlink_db_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "telemetry.db"
            con = sqlite3.connect(db)
            con.execute(
                "CREATE TABLE provider_usage_daily (day TEXT, provider TEXT, turns INT, input_tokens INT, output_tokens INT, implied_api_usd REAL)"
            )
            con.execute(
                "INSERT INTO provider_usage_daily VALUES ('2026-12-18', 'prepaid_coding', 10, 1000, 500, 5.0)"
            )
            con.commit()
            con.close()

            now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
            roi = router.load_telemetry_roi(db, days=30, now_utc=now)
            self.assertAlmostEqual(roi["prepaid_coding"]["implied_api_usd"], 5.0)

            sym = Path(td) / "link.db"
            sym.symlink_to(db)
            self.assertEqual(router.load_telemetry_roi(sym, days=30, now_utc=now), {})

            res = router.select_route(self.pool, {"profile": "aiwa-auto"}, quotas_snap=self.quotas, telemetry_roi=roi)
            by_id = {c["id"]: c for c in res["candidates"]}
            self.assertGreater(by_id["sub-api-primary"]["breakdown"]["roi_boost"], 0.14)

    def test_payg_opt_in_cooldown_reliability_and_context_gates(self) -> None:
        cfg = json.loads(json.dumps(self.pool))
        for b in cfg["backends"]:
            if b["id"] == "payg-vision-overflow":
                b["enabled"] = True

        res_blocked = router.select_route(
            cfg,
            {"profile": "aiwa-vision", "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"]},
            quotas_snap=self.quotas,
        )
        self.assertFalse(res_blocked["ok"])
        self.assertEqual({r["id"]: r["reason"] for r in res_blocked["rejected"]}.get("payg-vision-overflow"), "payg_opt_in_required")

        res_opt = router.select_route(
            cfg,
            {"profile": "aiwa-vision", "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"], "allow_payg": True},
            quotas_snap=self.quotas,
        )
        self.assertTrue(res_opt["ok"])
        self.assertEqual(res_opt["candidates"][0]["id"], "payg-vision-overflow")

        res_ctx = router.select_route(
            self.pool,
            {"profile": "aiwa-auto", "context_tokens": 64000},
            quotas_snap=self.quotas,
        )
        self.assertEqual({r["id"]: r["reason"] for r in res_ctx["rejected"]}.get("local-fast"), "context_exceeded")

        res_cd = router.select_route(
            self.pool,
            {"profile": "aiwa-smart"},
            quotas_snap=self.quotas,
            cooldowns={"sub-api-primary": 2000.0},
            now_mono=1000.0,
        )
        self.assertEqual({r["id"]: r["reason"] for r in res_cd["rejected"]}.get("sub-api-primary"), "in_cooldown")

    def test_cli_exit_codes(self) -> None:
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc_val = router.main(["validate", "--pool", str(self.example_pool_path)])
            rc_plan = router.main(
                ["plan", "--pool", str(self.example_pool_path), "--quotas-json", str(self.example_quotas_path), "--profile", "aiwa-auto", "--json"]
            )
            rc_secret = router.main(["plan", "--pool", str(self.example_pool_path), "--sensitivity", "secret", "--json"])
            rc_missing = router.main(["validate", "--pool", "/nonexistent/llm-pool.yaml"])
        self.assertEqual(rc_val, 0)
        self.assertEqual(rc_plan, 0)
        self.assertEqual(rc_secret, 1)
        self.assertEqual(rc_missing, 2)


if __name__ == "__main__":
    unittest.main()
