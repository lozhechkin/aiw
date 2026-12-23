"""Offline unit tests for modules/integration-hub."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "modules" / "integration-hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

from hub_mcp import PortableHubMcpServer, check_recursion_depth  # noqa: E402
from hub_registry import (  # noqa: E402
    IntegrationRegistryError,
    load_registry,
    probe_integrations,
    render_agents_block,
    scrub_text,
    update_marked_file,
)


class TestModuleIntegrationHub(unittest.TestCase):
    def test_example_registry_loads_probes_and_renders_agents_block(self) -> None:
        reg = HUB_DIR / "integrations.example.yaml"
        specs, policies = load_registry(reg)
        self.assertGreaterEqual(len(specs), 5)
        self.assertIn("mail", policies)

        rows = probe_integrations(
            specs,
            live=True,
            resolver=lambda c: f"/usr/bin/{c}" if c in {"gh", "ollama"} else None,
            runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "ok", ""),
        )
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id["github"]["status"], "ok")
        self.assertEqual(by_id["local-llm"]["status"], "ok")
        self.assertEqual(by_id["gmail"]["status"], "missing")

        block = render_agents_block(specs, policies)
        self.assertIn("<!-- BEGIN AIWA-INTEGRATIONS -->", block)
        self.assertIn("<!-- END AIWA-INTEGRATIONS -->", block)
        self.assertIn("`github`", block)

    def test_secret_rejection_symlink_refusal_and_dry_run_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad = root / "bad.yaml"
            bad.write_text("schema_version: 1\nintegrations:\n  - id: x\n    domain: mail\n    mode: read-only\n    sensitivity_max: personal\n    cli: x\n    notes: ghp_" + "A" * 24 + "\n", encoding="utf-8")
            with self.assertRaises(IntegrationRegistryError):
                load_registry(bad)

            good = HUB_DIR / "integrations.example.yaml"
            sym = root / "sym.yaml"
            sym.symlink_to(good)
            with self.assertRaises(IntegrationRegistryError):
                load_registry(sym)

            specs, policies = load_registry(good)
            block = render_agents_block(specs, policies)
            agents = root / "AGENTS.md"
            agents.write_text("# Rules\n", encoding="utf-8")

            dry = update_marked_file(agents, block, apply=False)
            self.assertTrue(dry["changed"])
            self.assertFalse(dry["applied"])
            self.assertEqual(agents.read_text(encoding="utf-8"), "# Rules\n")

            applied = update_marked_file(agents, block, apply=True)
            self.assertTrue(applied["applied"])
            self.assertEqual(applied["action"], "append")
            again = update_marked_file(agents, block, apply=True)
            self.assertFalse(again["changed"])

            self.assertNotIn("987654", scrub_text("Your verification code is 987654"))

    def test_mcp_stdio_protocol_and_guards(self) -> None:
        reg = HUB_DIR / "integrations.example.yaml"
        srv = PortableHubMcpServer(
            reg,
            resolver=lambda c: f"/usr/bin/{c}",
            runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "ok", ""),
        )
        req_lines = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "integrations_status", "arguments": {"domain": "code"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "integrations_agents_preview", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "write_file", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "integrations_status", "arguments": {"unknown": 1}}}),
            ]
        ) + "\n"
        out = io.StringIO()
        rc = srv.serve_stdio(io.StringIO(req_lines), out)
        self.assertEqual(rc, 0)
        resps = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(resps), 6)  # notification emits no response
        self.assertEqual(resps[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(len(resps[1]["result"]["tools"]), 3)
        self.assertFalse(resps[2]["result"]["isError"])
        self.assertEqual(resps[2]["result"]["structuredContent"]["count"], 1)
        self.assertIn("AIWA-INTEGRATIONS", resps[3]["result"]["structuredContent"]["markdown"])
        self.assertTrue(resps[4]["result"]["isError"])
        self.assertTrue(resps[5]["result"]["isError"])

        self.assertEqual(check_recursion_depth({"AIWA_HUB_MCP_DEPTH": "0"}), 1)
        with self.assertRaises(PermissionError):
            check_recursion_depth({"AIWA_HUB_MCP_DEPTH": "2"})

        # Oversized stdio line (> 1 MiB) emits -32600 error and recovers cleanly for the next frame
        big_line = ("x" * (1024 * 1024 + 64)) + "\n"
        ping_line = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}) + "\n"
        out2 = io.StringIO()
        srv.serve_stdio(io.StringIO(big_line + ping_line), out2)
        resps2 = [json.loads(line) for line in out2.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(resps2), 2)
        self.assertEqual(resps2[0]["error"]["code"], -32600)
        self.assertEqual(resps2[1]["id"], 99)

    def test_cli_validate_smoke(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(HUB_DIR / "hub_cli.py"), "validate"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["count"], 5)


if __name__ == "__main__":
    unittest.main()
