import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = str(ROOT / "aiworkspace.py")


class V141DxPolishTests(unittest.TestCase):
    def test_doctor_accepts_positional_workspace_and_setup_goal_constraint(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "AIWorkspace"
            res_setup = subprocess.run(
                [
                    sys.executable, CLI, "setup", str(ws), "ledger",
                    "--goal", "Exact decimal subscription ledger",
                    "--constraint", "ARCH-01: Never use floating point for money",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_setup.returncode, 0, res_setup.stderr)

            # Positional doctor <ws> must succeed just like doctor --root <ws>
            res_doc = subprocess.run(
                [sys.executable, CLI, "doctor", str(ws), "--json"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_doc.returncode, 0, res_doc.stderr)
            self.assertTrue(json.loads(res_doc.stdout)["ok"])

            # First start shows real Goal and Active constraint (zero template placeholder!)
            res_start = subprocess.run(
                [sys.executable, CLI, "start", str(ws), "ledger"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_start.returncode, 0, res_start.stderr)
            self.assertIn("Exact decimal subscription ledger", res_start.stdout)
            self.assertIn("ARCH-01: Never use floating point for money", res_start.stdout)
            self.assertNotIn("Describe the outcome this project exists to deliver.", res_start.stdout)

    def test_task_add_optional_evidence_and_close_decision_tip(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "AIWorkspace"
            subprocess.run([sys.executable, CLI, "setup", str(ws), "app"], check=True, capture_output=True)

            # Adding an In Progress task without --evidence succeeds with Pending
            res_add = subprocess.run(
                [
                    sys.executable, CLI, "task-add", str(ws), "app",
                    "--task", "Fix rounding", "--owner", "claude-code",
                    "--status", "In Progress", "--next-action", "Write unit test",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_add.returncode, 0, res_add.stderr)

            # Adding a Done task without --evidence still fails cleanly
            res_done_fail = subprocess.run(
                [
                    sys.executable, CLI, "task-add", str(ws), "app",
                    "--task", "Done without proof", "--owner", "claude-code",
                    "--status", "Done", "--next-action", "Ship",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_done_fail.returncode, 1)

            # Close with --decision without --persist-decision prints clear tip
            res_close = subprocess.run(
                [
                    sys.executable, CLI, "close", str(ws), "app",
                    "--result", "Drafted fix", "--evidence", "10 Projects/app/TASKS.md",
                    "--decision", "Use Decimal", "--next-action", "Run tests",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res_close.returncode, 0, res_close.stderr)
            self.assertIn("--persist-decision", res_close.stdout)

    def test_workflow_cli_demo_runs_without_db_flag(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "modules/dynamic-workflows/workflow_cli.py"), "demo"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload.get("ok"))


if __name__ == "__main__":
    unittest.main()
