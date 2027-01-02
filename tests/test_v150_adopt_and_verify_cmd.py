import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = str(ROOT / "aiworkspace.py")


class V150AdoptAndVerifyCmdTests(unittest.TestCase):
    def test_adopt_dry_run_and_apply_preserve_existing_repo_and_import_todo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "legacy-service"
            ws = base / "AIWorkspace"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/example/legacy-service.git"], check=True)
            (repo / "README.md").write_text("# Legacy Service\n\nBilling webhook processor with idempotent retries.\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("# Repo-local rules\nAlways run pytest.\n", encoding="utf-8")
            (repo / "CLAUDE.md").write_text("# Claude adapter\nSee AGENTS.md.\n", encoding="utf-8")
            (repo / "TODO.md").write_text(
                "# TODO\n\n"
                "- [ ] Add retry jitter to webhook sender\n"
                "- [x] Fix signature header check\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

            old_state = os.environ.get("AIWORKSPACE_STATE_HOME")
            os.environ["AIWORKSPACE_STATE_HOME"] = str(base / "state")
            try:
                # 1. Dry-run creates nothing and detects goal, rules, and TODO tasks
                dry = subprocess.run(
                    [sys.executable, CLI, "adopt", str(repo), "--workspace", str(ws), "--dry-run", "--json"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(dry.returncode, 0, dry.stderr)
                dry_data = json.loads(dry.stdout)
                self.assertTrue(dry_data["dryRun"])
                self.assertEqual(dry_data["project"], "legacy-service")
                self.assertIn("Billing webhook processor", dry_data["goal"])
                self.assertEqual(len(dry_data["tasksToImport"]), 2)
                self.assertFalse(ws.exists())

                # 2. Apply creates external workspace, imports TODO tasks (no Example row), links checkout, leaves repo clean
                app = subprocess.run(
                    [sys.executable, CLI, "adopt", str(repo), "--workspace", str(ws), "--json"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(app.returncode, 0, app.stderr)
                app_data = json.loads(app.stdout)
                self.assertTrue(app_data["applied"])
                self.assertTrue(app_data["checkoutLinked"])
                self.assertEqual(app_data["tasksImported"], 2)

                status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=True)
                self.assertEqual(status.stdout.strip(), "", "Code repo working tree must stay 100% clean!")

                tasks_md = (ws / "10 Projects" / "legacy-service" / "TASKS.md").read_text(encoding="utf-8")
                self.assertIn("Add retry jitter to webhook sender", tasks_md)
                self.assertIn("Fix signature header check", tasks_md)
                self.assertNotIn("| Example |", tasks_md)

                started = subprocess.run([sys.executable, CLI, "start", str(ws), "legacy-service"], capture_output=True, text=True, check=True)
                self.assertIn("Billing webhook processor", started.stdout)
                self.assertIn("Active constraint:", started.stdout)
                self.assertIn("AGENTS.md", started.stdout)
            finally:
                if old_state is None:
                    os.environ.pop("AIWORKSPACE_STATE_HOME", None)
                else:
                    os.environ["AIWORKSPACE_STATE_HOME"] = old_state

    def test_verify_cmd_records_exit_code_and_blocks_strict_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "AIWorkspace"
            subprocess.run([sys.executable, CLI, "setup", str(ws), "app"], check=True, capture_output=True)

            # Failing command with --strict-evidence must fail cleanly with JSON error
            fail_proc = subprocess.run(
                [
                    sys.executable, CLI, "close", str(ws), "app",
                    "--result", "All tests passed",
                    "--evidence", "10 Projects/app/TASKS.md",
                    "--next-action", "Ship",
                    "--verify-cmd", f"{sys.executable} -c 'import sys; sys.exit(2)'",
                    "--strict-evidence",
                    "--json",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(fail_proc.returncode, 1)
            fail_data = json.loads(fail_proc.stdout)
            self.assertFalse(fail_data["ok"])
            self.assertIn("verify-cmd exit=2", fail_data["error"])

            # Passing command records verified cmd proof + sha256 in HANDOFF.md & JSON
            ok_proc = subprocess.run(
                [
                    sys.executable, CLI, "close", str(ws), "app",
                    "--result", "Unit check passed",
                    "--evidence", "10 Projects/app/TASKS.md",
                    "--next-action", "Open PR",
                    "--verify-cmd", f"{sys.executable} -c 'print(123)'",
                    "--strict-evidence",
                    "--json",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            ok_data = json.loads(ok_proc.stdout)
            self.assertTrue(ok_data["commandVerification"]["ok"])
            self.assertEqual(ok_data["commandVerification"]["exitCode"], 0)
            handoff_md = (ws / "10 Projects" / "app" / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("[verified: cmd exit=0", handoff_md)
            self.assertIn("sha256=", handoff_md)


if __name__ == "__main__":
    unittest.main()
