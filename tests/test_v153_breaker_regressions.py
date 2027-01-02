"""Regression tests for all 5 bugs discovered by AIWA Layer 2 Execution Breaker (v1.5.3)."""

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


class TestV153BreakerRegressions(unittest.TestCase):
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

    def _init_repo(self, repo_dir: Path, todo: str = ""):
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo_dir), check=True)
        (repo_dir / "README.md").write_text("# Sample\n\nDemo goal.\n", encoding="utf-8")
        if todo:
            (repo_dir / "TODO.md").write_text(todo, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
        subprocess.run(
            [
                "git", "-c", "user.name=QA", "-c", "user.email=qa@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "init",
            ],
            cwd=str(repo_dir),
            check=True,
        )

    def test_re_adopt_preserves_custom_notes_and_sections_in_tasks_md(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "repo"
            ws = base / "w"
            self._init_repo(repo)
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            tasks_f = ws / "10 Projects" / "repo" / "TASKS.md"
            with tasks_f.open("a", encoding="utf-8") as fh:
                fh.write("\n## Notes\nKeep API v1 until migration completes.\n")
            self.assertEqual(self._run("check", ws).returncode, 0)

            (repo / "TODO.md").write_text("- [ ] Migrate API\n", encoding="utf-8")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            after = tasks_f.read_text(encoding="utf-8")
            self.assertIn("Keep API v1 until migration completes.", after)
            self.assertIn("Migrate API", after)

    def test_task_row_missing_trailing_pipe_rejected_by_check_and_adopt(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "repo"
            ws = base / "w"
            self._init_repo(repo)
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            tasks_f = ws / "10 Projects" / "repo" / "TASKS.md"
            with tasks_f.open("a", encoding="utf-8") as fh:
                fh.write("| Local | QA | proof.md | Done | ship\n")

            chk = self._run("check", ws)
            self.assertNotEqual(chk.returncode, 0, "check MUST reject task row missing trailing pipe")

            (repo / "TODO.md").write_text("- [ ] Migrate\n", encoding="utf-8")
            re_ad = self._run("adopt", repo, "--workspace", ws)
            self.assertNotEqual(re_ad.returncode, 0, "adopt MUST refuse to overwrite malformed TASKS.md")
            self.assertIn("Local", tasks_f.read_text(encoding="utf-8"))

    def test_untracked_nested_directory_file_edit_triggers_staleness(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "repo"
            ws = base / "w"
            self._init_repo(repo)
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            (repo / "src").mkdir()
            (repo / "src" / "new.py").write_text("return 1\n", encoding="utf-8")
            cl = self._run(
                "close", ws, "repo",
                "--result", "tested",
                "--evidence", "src/new.py",
                "--strict-evidence",
                "--next-action", "deploy",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr)
            st1 = json.loads(self._run("start", ws, "repo", "--json").stdout)
            self.assertFalse(st1["staleness"]["stale"])

            (repo / "src" / "new.py").write_text("return 2222\n", encoding="utf-8")
            st2 = json.loads(self._run("start", ws, "repo", "--json").stdout)
            self.assertTrue(st2["staleness"]["stale"], "Editing untracked nested src/new.py MUST trigger staleness")

    def test_failed_verify_cmd_never_populates_verified_result_in_json_projections(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "d").returncode, 0)
            cl = self._run(
                "close", ws, "d",
                "--result", "green",
                "--evidence", "AGENTS.md",
                "--verify-cmd", f"{sys.executable} -c \"import sys; sys.exit(1)\"",
                "--next-action", "retry",
                "--task", "test",
                "--json",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr)
            st = json.loads(self._run("start", ws, "d", "--json").stdout)
            sm = json.loads(self._run("summary", ws, "--json").stdout)["projects"][0]
            cd = json.loads(self._run("status-card", ws, "d", "--json").stdout)
            self.assertEqual(st["handoff"]["Last verified result"], "")
            self.assertEqual(st["handoff"]["Last reported result"], "green")
            self.assertEqual(sm["handoff"]["Last verified result"], "")
            self.assertEqual(sm["handoff"]["Last reported result"], "green")
            self.assertIsNone(cd["lastVerifiedResult"])
            self.assertEqual(cd["lastReportedResult"], "green")

    def test_reported_handoff_with_untagged_evidence_stays_unverified(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "d").returncode, 0)
            (ws / "10 Projects" / "d" / "HANDOFF.md").write_text(
                "# Latest handoff\n\n"
                "- Date: 2027-01-02\n"
                "- Last reported result: Draft\n"
                "- Evidence: Not tested yet\n"
                "- Decisions: None\n"
                "- Open questions or blockers: None\n"
                "- Next action: verify\n",
                encoding="utf-8",
            )
            self.assertEqual(self._run("check", ws).returncode, 0)
            st = json.loads(self._run("start", ws, "d", "--json").stdout)
            sm = json.loads(self._run("summary", ws, "--json").stdout)["projects"][0]
            card_md = self._run("status-card", ws, "d").stdout
            self.assertFalse(st["verification"]["verified"])
            self.assertFalse(sm["verification"]["verified"])
            self.assertNotIn("Last verified result:** Draft", card_md)
            self.assertIn("Last reported result (unverified):** Draft", card_md)


if __name__ == "__main__":
    unittest.main()
