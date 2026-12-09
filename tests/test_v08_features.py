from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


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
            self.assertEqual(by_provider["syncthing"]["workspaceCandidates"], [str(ws.relative_to(root))])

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
                "| Task | Owner | Evidence | Status | Next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| Build core | agent | pending | Open | ship |\n",
                encoding="utf-8",
            )
            (ws / "10 Projects" / "app" / "PROJECT.md").write_text(
                "---\ntitle: App\nmilestone: v0.8\ndepends_on: [core, secret]\n---\n# App\n", encoding="utf-8"
            )
            (ws / "10 Projects" / "secret" / "PROJECT.md").write_text(
                "---\ntitle: Secret\nmilestone: v0.8\nsensitivity: confidential\n---\n# Secret\n", encoding="utf-8"
            )

            scope = Path(tmp) / "scope.json"
            scope.write_text(json.dumps({"core": "public", "app": "personal", "secret": "confidential"}))
            args = ("milestones", str(ws), "--scope", str(scope))
            data = json.loads(self._run_cli(*args, "--project", "core", "--project", "app", "--json").stdout)
            self.assertNotEqual(self._run_cli(*args, "--project", "secret", check=False).returncode, 0)
            self.assertNotEqual(self._run_cli(*args, "--project", "not-listed", check=False).returncode, 0)
            self.assertNotIn("secret", json.dumps(data))
            self.assertTrue(data["missingDependencies"])
            scope.write_text(json.dumps({"secret": "public"}))
            conflict = self._run_cli(*args, "--project", "secret", check=False)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("conflicts", conflict.stderr)
            self.assertEqual(data["projectCount"], 2)
            v08 = data["milestones"][0]
            app = next(p for p in v08["projects"] if p["slug"] == "app")
            self.assertEqual(app["blockedBy"], ["core"])
            self.assertEqual(app["state"], "blocked")

    def test_preview_verify_uses_recorded_manifest_and_mocked_transport_only(self):
        import deploy
        import workspace_ops
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "10 Projects" / "demo"
            project.mkdir(parents=True)
            (project / "PROJECT.md").write_text("# Demo")
            build = root / "build"
            build.mkdir()
            (build / "index.html").write_text("expected page")
            manifest = deploy.build_manifest(build)
            stage = {"url": "https://preview.invalid/test", "urlVerified": True, "buildDigest": manifest["buildDigest"]}
            with patch.object(deploy, "read_deploy_record", return_value={"preview": stage}), patch.object(
                deploy, "verify_published_url"
            ) as verify:
                scope_file = root / "operator-scope.json"
                scope_file.write_text(json.dumps({"demo": {"sensitivity": "public", "previewUrl": stage["url"]}}))
                scope = workspace_ops.read_project_scope(scope_file)
                for denied in (
                    {"demo": "public"},
                    {"demo": {"sensitivity": "public"}, "other": scope["demo"]},
                    {"demo": {"sensitivity": "public", "previewUrl": "https://preview.invalid/other"}},
                ):
                    with self.assertRaises(ValueError):
                        workspace_ops.verify_project_preview(root, "demo", denied, build)
                    verify.assert_not_called()
                reply = workspace_ops.verify_project_preview(root, "demo", scope, build)
                verify.assert_called_once_with(stage["url"], manifest)
                self.assertTrue(reply["ok"])
                self.assertNotIn(stage["url"], json.dumps(reply))
                (build / "index.html").write_text("changed")
                with self.assertRaisesRegex(ValueError, "differs"):
                    workspace_ops.verify_project_preview(root, "demo", scope, build)
                verify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
