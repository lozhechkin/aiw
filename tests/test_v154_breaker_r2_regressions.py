"""Regression tests for all 6 Round-2 Execution Breaker findings (v1.5.4)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class TestV154BreakerR2Regressions(unittest.TestCase):
    def _run(self, *args, cwd=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run(
            [sys.executable, str(CLI), *[str(a) for a in args]],
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_edited_example_placeholder_row_is_preserved_on_re_adopt(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "w"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            tf = ws / "10 Projects" / "app" / "TASKS.md"
            tf.write_text(
                tf.read_text(encoding="utf-8").replace("Define the first small task", "Contact legal by Friday"),
                encoding="utf-8",
            )
            (repo / "TODO.md").write_text("- [ ] Build\n", encoding="utf-8")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            after = tf.read_text(encoding="utf-8")
            self.assertIn("Contact legal by Friday", after)
            self.assertIn("Build", after)

    def test_long_todo_tasks_with_shared_140_char_prefix_do_not_collide(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "w"
            repo.mkdir()
            prefix = "x" * 140
            (repo / "TODO.md").write_text(f"- [x] {prefix} alpha\n- [ ] {prefix} beta\n", encoding="utf-8")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            st = json.loads(self._run("start", ws, "app", "--json").stdout)
            self.assertEqual(st["taskCounts"]["done"], 1)
            self.assertEqual(st["taskCounts"]["open"], 1)
            self.assertIn("beta", (ws / "10 Projects" / "app" / "TASKS.md").read_text(encoding="utf-8"))

    def test_replace_tasks_dry_run_matches_apply_and_reports_replaced(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "w"
            repo.mkdir()
            (repo / "TODO.md").write_text("- [ ] Build\n", encoding="utf-8")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            self.assertEqual(self._run("task-update", ws, "app", "--task", "Build", "--status", "Done").returncode, 0)
            plan = json.loads(self._run("adopt", repo, "--workspace", ws, "--replace-tasks", "--dry-run", "--json").stdout)
            self.assertEqual(plan["tasksSkippedExisting"], [])
            self.assertIn("Build", plan["tasksReplaced"])

    def test_non_git_folder_slug_collision_fails_closed(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            r1 = base / "one" / "app"
            r2 = base / "two" / "app"
            ws = base / "w"
            r1.mkdir(parents=True)
            r2.mkdir(parents=True)
            (r1 / "TODO.md").write_text("- [ ] First\n", encoding="utf-8")
            (r2 / "TODO.md").write_text("- [ ] Second\n", encoding="utf-8")
            self.assertEqual(self._run("adopt", r1, "--workspace", ws).returncode, 0)
            bad = self._run("adopt", r2, "--workspace", ws)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("--slug", bad.stderr + bad.stdout)

    def test_evidence_filename_containing_bracketed_failed_text_does_not_spoof_verification(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "app").returncode, 0)
            (ws / "[failed: cmd].txt").write_text("ok\n", encoding="utf-8")
            cl = self._run(
                "close", ws, "app",
                "--result", "passed",
                "--task", "run",
                "--next-action", "ship",
                "--evidence", "[failed: cmd].txt",
                "--verify-cmd", f"{sys.executable} -c \"import sys; sys.exit(0)\"",
                "--strict-evidence",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr)
            st = json.loads(self._run("start", ws, "app", "--json").stdout)
            self.assertTrue(st["verification"]["verified"])
            self.assertEqual(st["verification"]["commandStatus"], "passed")
            card = self._run("status-card", ws, "app").stdout
            self.assertNotIn("verification FAILED", card)

    def test_task_row_missing_leading_pipe_is_rejected_by_check(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "app").returncode, 0)
            tf = ws / "10 Projects" / "app" / "TASKS.md"
            with tf.open("a", encoding="utf-8") as fh:
                fh.write("Broken | Me | proof | Open | go |\n| Lost | Me | proof | Open | go |\n")
            chk = self._run("check", ws)
            self.assertNotEqual(chk.returncode, 0)


if __name__ == "__main__":
    unittest.main()
