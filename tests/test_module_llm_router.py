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
        # Tiered sensitivity isolation: confidential must NOT route to workspace-private cloud backends
        self.assertEqual(rej.get("sub-api-primary"), "untrusted_provider")
        self.assertEqual([c["id"] for c in res_priv["candidates"]], ["local-fast"])

        res_pub = router.select_route(cfg, {"profile": "aiwa-auto", "sensitivity": "public"}, quotas_snap=self.quotas)
        self.assertIn("untrusted-cloud", {c["id"] for c in res_pub["candidates"]})

    def test_tiered_sensitivity_isolation(self) -> None:
        cfg = json.loads(json.dumps(self.pool))
        for b in cfg["backends"]:
            if b["id"] == "payg-vision-overflow":
                b["enabled"] = True

        # confidential -> only max_sensitivity=confidential (local Ollama), never workspace-private or personal
        res_conf = router.select_route(
            cfg,
            {
                "profile": "aiwa-smart",
                "sensitivity": "confidential",
                "caller_mode": "cli_worker",
                "allowed_lanes": ["http_local", "http_prepaid_api", "cli_subscription", "http_payg"],
                "allow_payg": True,
            },
            quotas_snap=self.quotas,
        )
        rej_conf = {r["id"]: r["reason"] for r in res_conf["rejected"]}
        self.assertEqual(rej_conf.get("sub-api-primary"), "untrusted_provider")
        self.assertEqual(rej_conf.get("sub-cli-frontier"), "untrusted_provider")
        self.assertEqual(rej_conf.get("payg-vision-overflow"), "untrusted_provider")
        self.assertEqual([c["id"] for c in res_conf["candidates"]], ["local-fast"])

        # workspace-private -> rejects personal-capped backend, allows workspace-private & confidential
        res_wp = router.select_route(
            cfg,
            {
                "profile": "aiwa-vision",
                "sensitivity": "workspace-private",
                "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"],
                "allow_payg": True,
            },
            quotas_snap=self.quotas,
        )
        self.assertFalse(res_wp["ok"])
        self.assertEqual({r["id"]: r["reason"] for r in res_wp["rejected"]}.get("payg-vision-overflow"), "untrusted_provider")

        # personal -> allows personal-capped backend when opted in
        res_pers = router.select_route(
            cfg,
            {
                "profile": "aiwa-vision",
                "sensitivity": "personal",
                "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"],
                "allow_payg": True,
            },
            quotas_snap=self.quotas,
        )
        self.assertTrue(res_pers["ok"])
        self.assertEqual(res_pers["candidates"][0]["id"], "payg-vision-overflow")

    def test_no_oauth_proxy_defense_in_depth_on_unvalidated_pool(self) -> None:
        cfg = json.loads(json.dumps(self.pool))
        for b in cfg["backends"]:
            if b["id"] == "sub-cli-frontier":
                b["policy_status"] = "sanctioned"
        res = router.select_route(
            cfg,
            {
                "profile": "aiwa-smart",
                "caller_mode": "http_proxy",
                "allowed_lanes": ["http_local", "http_prepaid_api", "cli_subscription"],
            },
            quotas_snap=self.quotas,
        )
        self.assertEqual({r["id"]: r["reason"] for r in res["rejected"]}.get("sub-cli-frontier"), "no_oauth_proxy")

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
            {"profile": "aiwa-vision", "sensitivity": "personal", "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"]},
            quotas_snap=self.quotas,
        )
        self.assertFalse(res_blocked["ok"])
        self.assertEqual({r["id"]: r["reason"] for r in res_blocked["rejected"]}.get("payg-vision-overflow"), "payg_opt_in_required")

        res_opt = router.select_route(
            cfg,
            {"profile": "aiwa-vision", "sensitivity": "personal", "allowed_lanes": ["http_local", "http_prepaid_api", "http_payg"], "allow_payg": True},
            quotas_snap=self.quotas,
        )
        self.assertTrue(res_opt["ok"])
        self.assertEqual(res_opt["candidates"][0]["id"], "payg-vision-overflow")

        res_rel = router.select_route(
            self.pool,
            {"profile": "aiwa-smart"},
            quotas_snap=self.quotas,
            error_stats_15m={"sub-api-primary": {"failures": 12, "total": 12}},
        )
        self.assertTrue(res_rel["ok"])
        self.assertEqual(res_rel["candidates"][0]["id"], "local-fast")
        by_id_rel = {c["id"]: c for c in res_rel["candidates"]}
        self.assertAlmostEqual(by_id_rel["sub-api-primary"]["breakdown"]["reliability"], 0.2)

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

    def test_prepaid_grant_unauth_budget_cap_local_only_and_cli_defaults(self) -> None:
        cfg = json.loads(json.dumps(self.pool))
        cfg["backends"].append(
            {
                "id": "grant-deep",
                "provider": "grant_cloud",
                "model": "grant-model",
                "lane": "http_prepaid_grant",
                "billing_mode": "prepaid-grant",
                "policy_status": "requires-opt-in",
                "trusted_pool": True,
                "max_sensitivity": "workspace-private",
                "enabled": True,
                "latency_ms_p50": 1800,
                "max_context_tokens": 128000,
                "weight": 1.0,
                "monthly_budget_cap_usd": 100.0,
                "capabilities": {"balanced": 0.95, "deep": 0.98},
            }
        )

        # prepaid-grant opt-in required
        res_grant_blocked = router.select_route(
            cfg,
            {"profile": "aiwa-smart", "allowed_lanes": ["http_local", "http_prepaid_grant"]},
            quotas_snap=self.quotas,
        )
        self.assertEqual({r["id"]: r["reason"] for r in res_grant_blocked["rejected"]}.get("grant-deep"), "grant_opt_in_required")

        # monthly_budget_cap_usd fuse triggers at >= 92%
        res_cap = router.select_route(
            cfg,
            {"profile": "aiwa-smart", "allowed_lanes": ["http_local", "http_prepaid_grant"], "allow_prepaid_grant": True},
            quotas_snap=self.quotas,
            telemetry_roi={"grant_cloud": {"month_spend_usd": 95.0}},
        )
        self.assertEqual({r["id"]: r["reason"] for r in res_cap["rejected"]}.get("grant-deep"), "quota_fuse>=92%")

        # unauthenticated provider excluded
        unauth_quotas = json.loads(json.dumps(self.quotas))
        unauth_quotas["providers"]["prepaid_coding"] = {"status": "unauthenticated"}
        res_unauth = router.select_route(self.pool, {"profile": "aiwa-smart"}, quotas_snap=unauth_quotas)
        self.assertEqual({r["id"]: r["reason"] for r in res_unauth["rejected"]}.get("sub-api-primary"), "provider_unauthenticated")

        # aiwa-local only allows free-local
        res_loc = router.select_route(self.pool, {"profile": "aiwa-local"}, quotas_snap=self.quotas)
        self.assertEqual({r["id"]: r["reason"] for r in res_loc["rejected"]}.get("sub-api-primary"), "profile_local_only")
        self.assertEqual([c["id"] for c in res_loc["candidates"]], ["local-fast"])

        # CLI omitted --allow-payg must NOT clobber defaults.allow_payg=true from pool config
        with tempfile.TemporaryDirectory() as td:
            pool_json = Path(td) / "pool.json"
            cfg_cli = json.loads(json.dumps(self.pool))
            cfg_cli["defaults"]["allow_payg"] = True
            for b in cfg_cli["backends"]:
                if b["id"] == "payg-vision-overflow":
                    b["enabled"] = True
            pool_json.write_text(json.dumps(cfg_cli), encoding="utf-8")

            sym_pool = Path(td) / "pool-link.json"
            sym_pool.symlink_to(pool_json)

            buf_out, buf_err = io.StringIO(), io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                rc_sym = router.main(["validate", "--pool", str(sym_pool)])
                rc_cli = router.main(
                    [
                        "plan",
                        "--pool",
                        str(pool_json),
                        "--profile",
                        "aiwa-vision",
                        "--sensitivity",
                        "personal",
                        "--lanes",
                        "http_local,http_payg",
                        "--json",
                    ]
                )
            self.assertEqual(rc_sym, 2)
            self.assertEqual(rc_cli, 0)
            payload = json.loads(buf_out.getvalue())
            self.assertTrue(payload["request"]["allow_payg"])
            self.assertEqual(payload["candidates"][0]["id"], "payg-vision-overflow")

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
