from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "modules" / "corp-edition" / "corp_edition.py"
POLICY_EXAMPLE = REPO_ROOT / "modules" / "corp-edition" / "corp-policy.example.json"
MCP_EXAMPLE = REPO_ROOT / "modules" / "corp-edition" / "corp-mcp.example.json"

SPEC = importlib.util.spec_from_file_location("corp_edition", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
corp_edition = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(corp_edition)


class CorpEditionTests(unittest.TestCase):
    def test_example_configs_pass_doctor(self) -> None:
        policy = json.loads(POLICY_EXAMPLE.read_text(encoding="utf-8"))
        mcp = json.loads(MCP_EXAMPLE.read_text(encoding="utf-8"))
        res = corp_edition.audit_policy(policy, mcp)
        self.assertTrue(res["ok"], f"Unexpected errors: {res['errors']}")
        self.assertTrue(res["corp_confidential_ready"])
        self.assertEqual(res["route_count"], 4)

    def test_init_dry_run_apply_and_cloud_sync_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "corp-aiwa"

            dry = corp_edition.init_corp_workspace(ws, apply=False)
            self.assertTrue(dry["ok"])
            self.assertFalse(dry["applied"])
            self.assertFalse(ws.exists())

            applied = corp_edition.init_corp_workspace(ws, apply=True)
            self.assertTrue(applied["ok"])
            self.assertTrue(applied["applied"])
            self.assertEqual(
                sorted(applied["written"]),
                ["AGENTS.md", "corp-mcp.json", "corp-policy.json"],
            )

            (ws / "AGENTS.md").write_text("# custom\n", encoding="utf-8")
            again = corp_edition.init_corp_workspace(ws, apply=True)
            self.assertEqual(again["written"], [])
            self.assertEqual(len(again["skipped"]), 3)
            self.assertEqual((ws / "AGENTS.md").read_text(encoding="utf-8"), "# custom\n")

            cloud = root / "OneDrive" / "corp-aiwa"
            refused = corp_edition.init_corp_workspace(cloud, apply=True)
            self.assertFalse(refused["ok"])
            self.assertEqual(refused["error"], "refusing_cloud_sync_path")
            self.assertFalse(cloud.exists())

    def test_doctor_rejects_security_and_tos_violations(self) -> None:
        base_policy = json.loads(POLICY_EXAMPLE.read_text(encoding="utf-8"))
        base_mcp = json.loads(MCP_EXAMPLE.read_text(encoding="utf-8"))

        p1 = copy.deepcopy(base_policy)
        p1["routes"][0]["api_key"] = "not-allowed-literal"
        r1 = corp_edition.audit_policy(p1, base_mcp)
        self.assertFalse(r1["ok"])
        self.assertTrue(any("literal 'api_key'" in e for e in r1["errors"]))

        p2 = copy.deepcopy(base_policy)
        fake_pat = "ghp_" + "Z" * 24
        p2["routes"][0]["notes"] = fake_pat
        r2 = corp_edition.audit_policy(p2, base_mcp)
        self.assertFalse(r2["ok"])
        self.assertTrue(any("literal secret-like" in e for e in r2["errors"]))

        p3 = copy.deepcopy(base_policy)
        p3["network"]["local_bind_host"] = "0.0.0.0"
        p3["network"]["allow_external_tunnels"] = True
        r3 = corp_edition.audit_policy(p3, base_mcp)
        self.assertFalse(r3["ok"])
        self.assertTrue(any("loopback" in e for e in r3["errors"]))
        self.assertTrue(any("allow_external_tunnels" in e for e in r3["errors"]))

        p4 = copy.deepcopy(base_policy)
        p4["routes"][0]["gateway_url"] = "http://llm-gateway.corp.example/v1"
        r4 = corp_edition.audit_policy(p4, base_mcp)
        self.assertFalse(r4["ok"])
        self.assertTrue(any("remote_gateway_requires_https" in e for e in r4["errors"]))

        p5 = copy.deepcopy(base_policy)
        p5["routes"][3]["allowed_classes"] = ["corp-internal", "public"]
        p5["routes"][3]["tos_allows_corp_use"] = False
        r5 = corp_edition.audit_policy(p5, base_mcp)
        self.assertFalse(r5["ok"])
        self.assertTrue(any("tos_allows_corp_use=false" in e for e in r5["errors"]))

        p6 = copy.deepcopy(base_policy)
        p6["routes"][1]["gateway_url"] = "http://10.0.0.5:11434/v1"
        r6 = corp_edition.audit_policy(p6, base_mcp)
        self.assertFalse(r6["ok"])
        self.assertTrue(any("local_device_must_use_loopback" in e for e in r6["errors"]))

    def test_route_selection_mcp_elevation_and_tos_fail_closed(self) -> None:
        policy = json.loads(POLICY_EXAMPLE.read_text(encoding="utf-8"))
        mcp = json.loads(MCP_EXAMPLE.read_text(encoding="utf-8"))

        res_conf = corp_edition.select_route(policy, data_class="corp-confidential", task="coding", mcp_catalog=mcp)
        self.assertTrue(res_conf["ok"])
        self.assertEqual(res_conf["selected"]["id"], "corp-gw-frontier")
        self.assertEqual(res_conf["selected"]["tier"], "corp-managed")
        self.assertTrue(res_conf["selected"]["via_corp_gateway"])

        res_elev = corp_edition.select_route(
            policy,
            data_class="public",
            task="analysis",
            mcp_catalog=mcp,
            require_mcp="corp-tracker",
        )
        self.assertTrue(res_elev["ok"])
        self.assertEqual(res_elev["effective_class"], "corp-confidential")
        self.assertTrue(res_elev["mcp_elevated"])
        self.assertEqual(res_elev["selected"]["tier"], "corp-managed")

        res_unknown_mcp = corp_edition.select_route(
            policy,
            data_class="public",
            mcp_catalog=mcp,
            require_mcp="nonexistent-mcp",
        )
        self.assertFalse(res_unknown_mcp["ok"])
        self.assertIn("unknown_mcp_server", res_unknown_mcp["error"])

        only_personal = copy.deepcopy(policy)
        only_personal["routes"] = [copy.deepcopy(policy["routes"][3])]
        only_personal["routes"][0]["allowed_classes"] = ["corp-internal", "public"]
        only_personal["routes"][0]["tos_allows_corp_use"] = False
        blocked = corp_edition.select_route(only_personal, data_class="corp-internal", task="writing")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "no_compliant_route_fail_closed")
        self.assertTrue(any(r["reason"] == "tos_blocks_corp_use" for r in blocked["rejected"]))

        allowed_pub = corp_edition.select_route(only_personal, data_class="public", task="writing")
        self.assertTrue(allowed_pub["ok"])
        self.assertEqual(allowed_pub["selected"]["tier"], "personal-sub")

        only_personal["routes"][0]["tos_allows_corp_use"] = True
        allowed_corp = corp_edition.select_route(only_personal, data_class="corp-internal", task="writing")
        self.assertTrue(allowed_corp["ok"])
        self.assertEqual(allowed_corp["selected"]["id"], "corp-gw-personal-sub")

    def test_scan_dlp_detects_secrets_without_echoing_values(self) -> None:
        fake_pat = "ghp_" + "A" * 24
        fake_jwt = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"])
        fake_age = "AGE-SECRET-KEY-" + "1" + "Q" * 26
        sample = f"Note: {fake_pat} | {fake_jwt} | {fake_age} | INTERNAL-SECRET-PROJECT"
        res = corp_edition.scan_text_dlp(sample, [r"\bINTERNAL-SECRET-PROJECT\b"])
        self.assertFalse(res["ok"])
        kinds = {f["kind"] for f in res["findings"]}
        self.assertIn("github_pat", kinds)
        self.assertIn("jwt_token", kinds)
        self.assertIn("age_secret_key", kinds)
        self.assertIn("corp_dlp_0", kinds)
        self.assertNotIn(fake_pat, res["redacted_preview"])
        self.assertNotIn(fake_jwt, res["redacted_preview"])
        self.assertNotIn(fake_age, res["redacted_preview"])
        self.assertNotIn("INTERNAL-SECRET-PROJECT", res["redacted_preview"])

    def test_cli_demo_and_route_exit_codes(self) -> None:
        demo_proc = subprocess.run(
            [sys.executable, str(MODULE_PATH), "demo", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(demo_proc.returncode, 0, demo_proc.stderr or demo_proc.stdout)
        payload = json.loads(demo_proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["personal_sub_fail_closed"])

        route_proc = subprocess.run(
            [
                sys.executable,
                str(MODULE_PATH),
                "route",
                str(POLICY_EXAMPLE),
                "--class",
                "public",
                "--mcp-catalog",
                str(MCP_EXAMPLE),
                "--require-mcp",
                "corp-git",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(route_proc.returncode, 0, route_proc.stderr or route_proc.stdout)
        r_payload = json.loads(route_proc.stdout)
        self.assertEqual(r_payload["effective_class"], "corp-confidential")
        self.assertEqual(r_payload["selected"]["tier"], "corp-managed")


if __name__ == "__main__":
    unittest.main()
