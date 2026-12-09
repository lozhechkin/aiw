from __future__ import annotations

import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class _PreviewHandler(http.server.BaseHTTPRequestHandler):
    BODY = b"<html><body><h1>AIWA v0.8 Preview</h1></body></html>\n"

    def do_GET(self):
        if self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Length", str(len(self.BODY)))
            self.end_headers()
            self.wfile.write(self.BODY)
        elif self.path == "/redirect-outside":
            self.send_response(302)
            self.send_header("Location", "https://example.org/escape")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


class V08FeaturesTests(unittest.TestCase):
    def _run_cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            check=check,
        )

    def test_discover_sync_finds_multiple_providers_and_workspaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "Syncthing-Work" / "AIWA"
            (ws / "10 Projects").mkdir(parents=True)
            (ws / "99 System").mkdir(parents=True)
            (root / "Dropbox").mkdir()

            data = json.loads(self._run_cli("discover-sync", "--search-root", str(root), "--json").stdout)
            by_provider = {item["provider"]: item for item in data["syncFolders"]}
            self.assertEqual(set(by_provider.keys()), {"dropbox", "syncthing"})
            self.assertEqual(by_provider["syncthing"]["workspaceCandidates"], [str(ws)])

    def test_milestones_rolls_up_dependencies_cycles_and_omits_confidential(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self._run_cli("init", str(ws))
            self._run_cli("new", str(ws), "core")
            self._run_cli("new", str(ws), "app")
            self._run_cli("new", str(ws), "secret")

            (ws / "10 Projects" / "core" / "PROJECT.md").write_text(
                "---\ntitle: Core\nmilestone: v0.8\n---\n# Core\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "core" / "TASKS.md").write_text(
                "| Task | Status | Owner | Evidence | Blocker / Next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| Build core | Open | agent | pending | ship |\n",
                encoding="utf-8",
            )
            (ws / "10 Projects" / "app" / "PROJECT.md").write_text(
                "---\ntitle: App\nmilestone: v0.8\ndepends_on: [core]\n---\n# App\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "secret" / "PROJECT.md").write_text(
                "---\ntitle: Secret\nmilestone: v0.8\nsensitivity: confidential\n---\n# Secret\n", encoding="utf-8"
            )

            data = json.loads(self._run_cli("milestones", str(ws), "--json").stdout)
            self.assertEqual(data["projectCount"], 2)
            self.assertEqual(data["omittedConfidentialCount"], 1)
            v08 = data["milestones"][0]
            app = next(p for p in v08["projects"] if p["slug"] == "app")
            self.assertEqual(app["blockedBy"], ["core"])
            self.assertEqual(app["state"], "blocked")

    def test_preview_verify_checks_loopback_sha256_markers_and_rejects_cross_origin(self) -> None:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PreviewHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            with tempfile.TemporaryDirectory() as tmp:
                built = Path(tmp) / "index.html"
                built.write_bytes(_PreviewHandler.BODY)
                ok = self._run_cli(
                    "preview-verify",
                    "--url", f"http://127.0.0.1:{port}/index.html",
                    "--expect-file", str(built),
                    "--expect-marker", "AIWA v0.8 Preview",
                    "--json",
                )
                self.assertTrue(json.loads(ok.stdout)["ok"])

                redir = self._run_cli(
                    "preview-verify",
                    "--url", f"http://127.0.0.1:{port}/redirect-outside",
                    "--json",
                    check=False,
                )
                self.assertEqual(redir.returncode, 1)
                self.assertFalse(json.loads(redir.stdout)["ok"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
