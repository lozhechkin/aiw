"""Offline unit tests for modules/mobile-companion (AIWA Mobile Protocol v1)."""

from __future__ import annotations

from http.client import HTTPConnection
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_MOD_PATH = REPO_ROOT / "modules" / "mobile-companion" / "mobile_server.py"


def _load_mod():
    loader = SourceFileLoader("aiwa_mobile_companion_mod", str(SERVER_MOD_PATH))
    spec = spec_from_loader("aiwa_mobile_companion_mod", loader)
    assert spec is not None
    mod = module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class MobileCompanionModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_mod()

    def test_token_file_0600_and_pairing_uri(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tok_file = Path(td) / "mobile-token"
            tok = self.mod.ensure_token_file(tok_file)
            self.assertGreaterEqual(len(tok), 24)
            mode = stat.S_IMODE(tok_file.stat().st_mode)
            self.assertEqual(mode, 0o600)
            # Re-reading returns the same token
            self.assertEqual(self.mod.ensure_token_file(tok_file), tok)

            uri = self.mod.build_pairing_uri("https://mobile.example.com/", tok)
            self.assertTrue(uri.startswith("aiwa://pair?"))
            self.assertIn("url=https%3A%2F%2Fmobile.example.com", uri)
            self.assertIn(f"token={tok}", uri)

            with self.assertRaises(ValueError):
                self.mod.build_pairing_uri("http://insecure.example.com", tok)

    def test_backend_capabilities_capture_wiki_plugins_and_auth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "ws"
            wiki = root / "wiki"
            plugins = root / "plugins" / "scratchpad-demo"
            wiki.mkdir(parents=True)
            plugins.mkdir(parents=True)
            (root / "TASKS.md").write_text("- [ ] Ship mobile companion\n- [x] Done item\n", encoding="utf-8")
            (wiki / "home.md").write_text(
                "---\nsensitivity: personal\n---\n# Home\naccess: pin-123456\n  extra: hidden\nVisible content\n",
                encoding="utf-8",
            )
            # Fail-closed security fixtures that MUST all be excluded from mobile snapshots:
            (wiki / "confidential_late_fm.md").write_text(
                "---\nnotes: " + ("x" * 1500) + "\nsensitivity: confidential\n---\n# Secret Body\nNEVER_EXPORT\n",
                encoding="utf-8",
            )
            (wiki / "unclassified.md").write_text("# Unclassified\nNO_FRONTMATTER\n", encoding="utf-8")
            (wiki / "index.md").write_text("# Generated Index\n- confidential_late_fm\n", encoding="utf-8")
            (wiki / "raw").mkdir()
            (wiki / "raw" / "source.md").write_text("---\nsensitivity: personal\n---\n# Raw Dump\n", encoding="utf-8")
            (plugins / "manifest.json").write_text(
                json.dumps({"id": "scratchpad-demo", "title": "Offline Scratchpad", "version": "1.0.0", "offline": True}),
                encoding="utf-8",
            )
            (plugins / "index.html").write_text("<!doctype html><h1>Scratchpad</h1>", encoding="utf-8")

            token = "a" * 32
            be = self.mod.WorkspaceMobileBackend(root, token=token, wiki_dir=wiki, plugins_dir=root / "plugins")

            # Auth fail-closed checks
            self.assertFalse(be.is_authorized({}))
            self.assertFalse(be.is_authorized({"X-AIWA-Mobile-Token": "wrong"}))
            self.assertTrue(be.is_authorized({"X-AIWA-Mobile-Token": token}))
            self.assertTrue(be.is_authorized({"Authorization": f"Bearer {token}"}))

            # Capabilities detect both wiki and plugins
            code, caps = be.get_capabilities()
            self.assertEqual(code, 200)
            self.assertEqual(caps["schema"], "aiwa.mobile.capabilities.v1")
            self.assertIn("wiki", caps["modules"])
            self.assertIn("plugins", caps["modules"])
            self.assertEqual(len(caps["plugins"]), 1)
            self.assertEqual(caps["plugins"][0]["id"], "scratchpad-demo")

            # Bootstrap reads open tasks
            bcode, boot = be.get_bootstrap()
            self.assertEqual(bcode, 200)
            self.assertEqual(len(boot["decisions"]), 1)
            self.assertEqual(boot["decisions"][0]["title"], "Ship mobile companion")

            # Capture is idempotent and blocks secrets
            c1, r1 = be.post_capture({"client_id": "abc-1", "title": "Note", "text": "Hello offline"})
            self.assertEqual(c1, 200)
            self.assertFalse(r1["duplicate"])
            c2, r2 = be.post_capture({"client_id": "abc-1", "title": "Note", "text": "Hello offline"})
            self.assertEqual(c2, 200)
            self.assertTrue(r2["duplicate"])

            c_sec, r_sec = be.post_capture({"client_id": "abc-2", "text": "ghp_" + "x" * 30})
            self.assertEqual(c_sec, 400)
            self.assertEqual(r_sec["error"], "secret_detected")

            # Wiki snapshot strips access: lines and computes etag
            wcode, snap = be.get_wiki_snapshot()
            self.assertEqual(wcode, 200)
            self.assertEqual(snap["page_count"], 1)
            self.assertNotIn("pin-123456", snap["pages"][0]["body"])
            self.assertNotIn("hidden", snap["pages"][0]["body"])
            self.assertIn("Visible content", snap["pages"][0]["body"])
            self.assertTrue(snap["etag"])

            # Live localhost HTTP round-trip
            srv = self.mod.ThreadingHTTPServer(("127.0.0.1", 0), self.mod.make_handler(be))
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/healthz")
                self.assertEqual(conn.getresponse().status, 200)

                conn.request("GET", "/api/mobile/v1/capabilities")
                self.assertEqual(conn.getresponse().status, 401)

                conn.request("GET", "/api/mobile/v1/capabilities", headers={"X-AIWA-Mobile-Token": token})
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["protocol_version"], 1)
                conn.close()
            finally:
                srv.shutdown()
                srv.server_close()

    def test_demo_rehearsal_passes(self) -> None:
        self.assertEqual(self.mod.run_demo(), 0)

    def test_bundled_focus_scratchpad_plugin_loads(self) -> None:
        examples_dir = REPO_ROOT / "modules" / "mobile-companion" / "examples"
        with tempfile.TemporaryDirectory() as td:
            be = self.mod.WorkspaceMobileBackend(Path(td), token="b" * 32, plugins_dir=examples_dir)
            code, caps = be.get_capabilities()
            self.assertEqual(code, 200)
            self.assertIn("plugins", caps["modules"])
            ids = [p["id"] for p in caps["plugins"]]
            self.assertEqual(ids, ["focus-scratchpad-offline"])


if __name__ == "__main__":
    unittest.main()
