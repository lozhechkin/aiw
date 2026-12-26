from __future__ import annotations

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request


REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "modules" / "corp-edition" / "corp_edition.py"
PROXY_PATH = REPO_ROOT / "modules" / "corp-edition" / "corp_proxy.py"
POLICY_EXAMPLE = REPO_ROOT / "modules" / "corp-edition" / "corp-policy.example.json"
MCP_EXAMPLE = REPO_ROOT / "modules" / "corp-edition" / "corp-mcp.example.json"

SPEC = importlib.util.spec_from_file_location("corp_edition", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
corp_edition = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(corp_edition)

PROXY_SPEC = importlib.util.spec_from_file_location("corp_proxy", PROXY_PATH)
assert PROXY_SPEC is not None and PROXY_SPEC.loader is not None
corp_proxy = importlib.util.module_from_spec(PROXY_SPEC)
PROXY_SPEC.loader.exec_module(corp_proxy)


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

    def test_hybrid_coexistence_scaffold_and_fail_closed_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            corp_ws = root / "work" / "aiwa-corp"
            personal_ws = root / "personal" / "aiwa"
            personal_ws.mkdir(parents=True, exist_ok=True)

            # Hybrid init creates extra isolation templates
            init_res = corp_edition.init_corp_workspace(corp_ws, apply=True, hybrid=True)
            self.assertTrue(init_res["ok"])
            self.assertTrue(init_res["hybrid"])
            for fname in (".gitconfig-corp.example", "corp-shell.env.example", ".mcp.json"):
                self.assertIn(fname, init_res["written"])

            # Clean isolated env passes with 0 errors and 0 warnings
            clean_env = {
                "AIWS_ROOT": str(corp_ws),
                "AIWS_PROFILE": str(corp_ws / "corp-policy.json"),
                "CLAUDE_CONFIG_DIR": str(corp_ws / ".agent-home" / "claude"),
                "CODEX_HOME": str(corp_ws / ".agent-home" / "codex"),
            }
            ok_res = corp_edition.audit_hybrid_isolation(corp_ws, personal_dir=personal_ws, env=clean_env)
            self.assertTrue(ok_res["ok"], f"Unexpected errors: {ok_res['errors']}")
            self.assertEqual(ok_res["warnings"], [])

            # Nested corp inside personal fails closed
            nested = corp_edition.audit_hybrid_isolation(personal_ws / "corp", personal_dir=personal_ws, env=clean_env)
            self.assertFalse(nested["ok"])
            self.assertTrue(any("overlap or are nested" in e for e in nested["errors"]))

            # Personal env var + AIWS_ROOT pointing to personal fails closed
            leaked_env = dict(clean_env)
            leaked_env["AIWS_ROOT"] = str(personal_ws)
            leaked_env["TELEGRAM_BOT_TOKEN"] = "dummy-value"
            leaked_env["GMAIL_ACCOUNT"] = "dummy-value"
            env_res = corp_edition.audit_hybrid_isolation(corp_ws, personal_dir=personal_ws, env=leaked_env)
            self.assertFalse(env_res["ok"])
            self.assertTrue(any("AIWS_ROOT points inside personal_dir" in e for e in env_res["errors"]))
            self.assertTrue(any("TELEGRAM_BOT_TOKEN" in e for e in env_res["errors"]))
            self.assertTrue(any("GMAIL_ACCOUNT" in e for e in env_res["errors"]))

            # Personal MCP in workspace .mcp.json or corp-mcp.json fails closed
            (corp_ws / ".mcp.json").write_text(
                json.dumps({"mcpServers": {"gmail-personal": {"command": "gmail"}}}),
                encoding="utf-8",
            )
            mcp_res = corp_edition.audit_hybrid_isolation(corp_ws, personal_dir=personal_ws, env=clean_env)
            self.assertFalse(mcp_res["ok"])
            self.assertTrue(any("personal/consumer MCP forbidden" in e for e in mcp_res["errors"]))
            (corp_ws / ".mcp.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")

            # Consumer email in .gitconfig-corp fails closed
            consumer_addr = "person" + "@" + "gmail.com"
            (corp_ws / ".gitconfig-corp").write_text(f"[user]\n  email = {consumer_addr}\n", encoding="utf-8")
            git_res = corp_edition.audit_hybrid_isolation(corp_ws, personal_dir=personal_ws, env=clean_env)
            self.assertFalse(git_res["ok"])
            self.assertTrue(any("consumer email domain" in e for e in git_res["errors"]))

    def test_corp_proxy_end_to_end_dlp_routing_and_loopback_guards(self) -> None:
        base_policy = json.loads(POLICY_EXAMPLE.read_text(encoding="utf-8"))
        base_mcp = json.loads(MCP_EXAMPLE.read_text(encoding="utf-8"))

        # 1. Non-loopback bind is rejected fail-closed
        with self.assertRaises(ValueError):
            corp_proxy.CorpProxyServer(("0.0.0.0", 0), policy=base_policy, mcp_catalog=base_mcp)

        # 2. Spin up real mock upstream loopback server
        upstream_hits: list[dict] = []

        class MockUpstream(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                ln = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(ln).decode("utf-8"))
                upstream_hits.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "model": body.get("model"),
                    }
                )
                resp = json.dumps({"id": "cmpl-mock", "model": body.get("model"), "ok": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), MockUpstream)
        up_port = upstream.server_address[1]
        up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        up_thread.start()

        # Point local-device route to mock upstream with api_key_env to test real TCP forwarding + token injection
        local_policy = copy.deepcopy(base_policy)
        local_policy["routes"][0]["enabled"] = False  # disable remote corp-gw-frontier so local-device wins
        local_policy["routes"][1]["gateway_url"] = f"http://127.0.0.1:{up_port}/v1"
        local_policy["routes"][1]["api_key_env"] = "MOCK_CORP_GW_TOKEN"

        with tempfile.TemporaryDirectory() as td:
            audit_path = Path(td) / "proxy-audit.jsonl"
            env_state = {"MOCK_CORP_GW_TOKEN": "mock-gw-session-value"}
            proxy = corp_proxy.CorpProxyServer(
                ("127.0.0.1", 0),
                policy=local_policy,
                mcp_catalog=base_mcp,
                audit_log=audit_path,
                env_provider=lambda: dict(env_state),
            )
            p_port = proxy.server_address[1]
            p_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            p_thread.start()

            def _http(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict, dict]:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                hdrs = {"Content-Type": "application/json"} if data is not None else {}
                hdrs.update(headers or {})
                req = urllib.request.Request(f"http://127.0.0.1:{p_port}{path}", data=data, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, dict(r.headers.items()), json.loads(r.read().decode("utf-8"))
                except urllib.error.HTTPError as e:
                    return e.code, dict(e.headers.items()), json.loads(e.read().decode("utf-8"))

            try:
                # /healthz & /v1/models
                st_h, _, body_h = _http("GET", "/healthz")
                self.assertEqual(st_h, 200)
                self.assertTrue(body_h["ok"])
                st_m, _, body_m = _http("GET", "/v1/models")
                self.assertEqual(st_m, 200)
                self.assertGreaterEqual(len(body_m["data"]), 3)

                # Clean request forwards with rewritten model + injected Bearer from api_key_env (never client key)
                st_ok, hdr_ok, body_ok = _http(
                    "POST",
                    "/v1/chat/completions",
                    {"model": "client-requested-model", "messages": [{"role": "user", "content": "Summarize RFC"}]},
                    {"Authorization": "Bearer client-leaked-key", "X-AIWA-Data-Class": "public", "X-AIWA-MCP": "corp-tracker"},
                )
                self.assertEqual(st_ok, 200)
                self.assertTrue(body_ok["ok"])
                self.assertEqual(hdr_ok.get("X-AIWA-Effective-Class"), "corp-confidential")
                self.assertEqual(hdr_ok.get("X-AIWA-Route-Id"), "local-ollama-device")
                self.assertEqual(len(upstream_hits), 1)
                self.assertEqual(upstream_hits[0]["auth"], "Bearer mock-gw-session-value")
                self.assertEqual(upstream_hits[0]["model"], "qwen3:14b")

                # Secret in prompt -> HTTP 400 DLP blocked, upstream NOT called, raw secret NOT in response/audit
                fake_pat = "ghp_" + "X" * 24
                st_dlp, hdr_dlp, body_dlp = _http(
                    "POST",
                    "/v1/chat/completions",
                    {"model": "x", "messages": [{"role": "user", "content": f"Use {fake_pat} and INTERNAL-SECRET-PROJECT"}]},
                )
                self.assertEqual(st_dlp, 400)
                self.assertEqual(hdr_dlp.get("X-AIWA-DLP"), "blocked")
                self.assertEqual(body_dlp["error"]["type"], "aiwa_dlp_blocked")
                self.assertIn("github_pat", body_dlp["error"]["finding_kinds"])
                self.assertNotIn(fake_pat, json.dumps(body_dlp))
                self.assertEqual(len(upstream_hits), 1)

                # Missing gateway token env -> fail-closed HTTP 503
                env_state.clear()
                st_503, _, body_503 = _http(
                    "POST",
                    "/v1/chat/completions",
                    {"model": "x", "messages": [{"role": "user", "content": "Hello"}]},
                )
                self.assertEqual(st_503, 503)
                self.assertEqual(body_503["error"]["type"], "aiwa_missing_gateway_token")
                self.assertEqual(len(upstream_hits), 1)

                # Audit log exists, is 0600, and never stores raw secrets or prompt text
                audit_text = audit_path.read_text(encoding="utf-8")
                self.assertNotIn(fake_pat, audit_text)
                self.assertNotIn("Summarize RFC", audit_text)
                self.assertEqual(audit_path.stat().st_mode & 0o777, 0o600)
            finally:
                proxy.shutdown()
                proxy.server_close()

            # 3. Policy fail-closed HTTP 403 when only ToS-blocked personal-sub route is enabled
            personal_only = copy.deepcopy(base_policy)
            for idx in (0, 1, 2):
                personal_only["routes"][idx]["enabled"] = False
            proxy_403 = corp_proxy.CorpProxyServer(
                ("127.0.0.1", 0),
                policy=personal_only,
                mcp_catalog=base_mcp,
                dry_run_proxy=True,
            )
            p403_port = proxy_403.server_address[1]
            threading.Thread(target=proxy_403.serve_forever, daemon=True).start()
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{p403_port}/v1/chat/completions",
                    data=json.dumps({"model": "x", "messages": [{"role": "user", "content": "Corp code"}]}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-AIWA-Data-Class": "corp-confidential"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
                err_body = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertEqual(err_body["error"]["type"], "aiwa_policy_blocked")
            finally:
                proxy_403.shutdown()
                proxy_403.server_close()
        upstream.shutdown()
        upstream.server_close()

    def test_corp_proxy_sse_streaming_and_anthropic_messages(self) -> None:
        base_policy = json.loads(POLICY_EXAMPLE.read_text(encoding="utf-8"))
        base_mcp = json.loads(MCP_EXAMPLE.read_text(encoding="utf-8"))
        hits: list[dict] = []

        class StreamAndAnthropicUpstream(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                ln = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(ln).decode("utf-8"))
                hits.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "x_api_key": self.headers.get("x-api-key"),
                        "anthropic_version": self.headers.get("anthropic-version"),
                        "stream": bool(body.get("stream", False)),
                    }
                )
                if body.get("stream"):
                    chunks = (
                        b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n',
                        b'data: {"choices":[{"delta":{"content":"corp"}}]}\n\n',
                        b"data: [DONE]\n\n",
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.end_headers()
                    for c in chunks:
                        self.wfile.write(c)
                        self.wfile.flush()
                    return
                resp = json.dumps(
                    {
                        "id": "msg_mock",
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Anthropic OK"}],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        up = ThreadingHTTPServer(("127.0.0.1", 0), StreamAndAnthropicUpstream)
        up_port = up.server_address[1]
        threading.Thread(target=up.serve_forever, daemon=True).start()

        local_policy = copy.deepcopy(base_policy)
        local_policy["routes"][0]["enabled"] = False
        local_policy["routes"][1]["gateway_url"] = f"http://127.0.0.1:{up_port}/v1"
        local_policy["routes"][1]["api_key_env"] = "MOCK_CORP_GW_TOKEN"

        proxy = corp_proxy.CorpProxyServer(
            ("127.0.0.1", 0),
            policy=local_policy,
            mcp_catalog=base_mcp,
            env_provider=lambda: {"MOCK_CORP_GW_TOKEN": "gw-secret-session"},
        )
        p_port = proxy.server_address[1]
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        try:
            # 1. Real SSE stream forwarding on /v1/chat/completions
            req_sse = urllib.request.Request(
                f"http://127.0.0.1:{p_port}/v1/chat/completions",
                data=json.dumps({"model": "x", "stream": True, "messages": [{"role": "user", "content": "Hi"}]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_sse, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/event-stream", resp.headers.get("Content-Type") or "")
                self.assertEqual(resp.headers.get("X-AIWA-DLP"), "clean")
                raw_sse = resp.read().decode("utf-8")
            self.assertIn("Hello ", raw_sse)
            self.assertIn("data: [DONE]", raw_sse)
            self.assertEqual(hits[0]["auth"], "Bearer gw-secret-session")

            # 2. Anthropic /v1/messages (Claude Code): injects x-api-key from env & strips client key
            req_anth = urllib.request.Request(
                f"http://127.0.0.1:{p_port}/v1/messages",
                data=json.dumps({"model": "claude-sonnet", "max_tokens": 64, "messages": [{"role": "user", "content": "Ping"}]}).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-api-key": "client-ignored-key", "anthropic-version": "2023-06-01"},
                method="POST",
            )
            with urllib.request.urlopen(req_anth, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                anth_body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(anth_body["type"], "message")
            self.assertEqual(hits[1]["path"], "/v1/messages")
            self.assertEqual(hits[1]["x_api_key"], "gw-secret-session")
            self.assertEqual(hits[1]["anthropic_version"], "2023-06-01")

            # 3. Anthropic dry-run SSE stream shape
            dry_proxy = corp_proxy.CorpProxyServer(("127.0.0.1", 0), policy=base_policy, mcp_catalog=base_mcp, dry_run_proxy=True)
            dp_port = dry_proxy.server_address[1]
            threading.Thread(target=dry_proxy.serve_forever, daemon=True).start()
            try:
                req_dry = urllib.request.Request(
                    f"http://127.0.0.1:{dp_port}/v1/messages",
                    data=json.dumps({"model": "claude", "stream": True, "messages": [{"role": "user", "content": "Test"}]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_dry, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    dry_sse = resp.read().decode("utf-8")
                self.assertIn("event: message_start", dry_sse)
                self.assertIn("event: message_stop", dry_sse)
            finally:
                dry_proxy.shutdown()
                dry_proxy.server_close()
        finally:
            proxy.shutdown()
            proxy.server_close()
            up.shutdown()
            up.server_close()


if __name__ == "__main__":
    unittest.main()
