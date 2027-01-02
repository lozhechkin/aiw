"""Identity, relocation, detached-checkout fail-closed, staleness, dedupe, and billing demo regressions (v1.5.5)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class TestV155IdentityAndLifecycle(unittest.TestCase):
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

    def _init_repo(self, repo_dir: Path, label: str, extra_files=None):
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo_dir), check=True)
        (repo_dir / "README.md").write_text(f"# {label}\n", encoding="utf-8")
        (repo_dir / "TODO.md").write_text(f"- [ ] {label}\n", encoding="utf-8")
        (repo_dir / "check.py").write_text(f"print({label!r})\n", encoding="utf-8")
        for rel, content in (extra_files or {}).items():
            p = repo_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
        subprocess.run(
            [
                "git", "-c", "user.name=Lab", "-c", "user.email=lab@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", label,
            ],
            cwd=str(repo_dir),
            check=True,
        )

    def test_strict_close_and_verify_cmd_fail_closed_when_bound_checkout_missing(self):
        """P0-1 (detached.py): never silently run --verify-cmd against workspace tests/ after checkout moves."""
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            base = Path(td)
            repo = base / "ledger"
            ws = base / "w"
            failing_test = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.assertEqual(20, 119)\n"
            passing_test = "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.assertEqual(20, 20)\n"
            self._init_repo(repo, "Check billing", {"tests/test_amount.py": failing_test})
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            # Place a DIFFERENT passing test suite inside workspace root
            (ws / "tests").mkdir()
            (ws / "tests" / "test_amount.py").write_text(passing_test, encoding="utf-8")

            # Move original checkout away
            repo.rename(base / "moved-ledger")
            cl = self._run(
                "close", ws, "ledger",
                "--task", "Check billing",
                "--evidence", "tests/",
                "--verify-cmd", f"{sys.executable} -m unittest discover -s tests",
                "--strict-evidence",
                "--result", "Billing suite passed",
                "--next-action", "Review",
            )
            self.assertNotEqual(cl.returncode, 0, "close MUST block verification when bound checkout is missing!")
            self.assertIn("Verification blocked", cl.stderr + cl.stdout)

    def test_unrelated_repo_at_same_path_blocked_across_start_adopt_and_close(self):
        """P0-2 (identity.py): replacing a local Git repo at the exact same path triggers identity_mismatch."""
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            base = Path(td)
            repo = base / "one" / "app"
            ws = base / "w"
            self._init_repo(repo, "Alpha")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            # Move Alpha away and create an unrelated Bravo repo at the exact same path
            repo.rename(base / "moved-alpha")
            self._init_repo(repo, "Bravo")

            st = json.loads(self._run("start", ws, "app", "--json").stdout)
            self.assertEqual(st["checkout"]["status"], "identity_mismatch")
            self.assertTrue(st["staleness"]["stale"])

            re_ad = self._run("adopt", repo, "--workspace", ws)
            self.assertNotEqual(re_ad.returncode, 0, "adopt MUST reject unrelated Git history at same path")

            cl = self._run(
                "close", ws, "app",
                "--task", "Alpha",
                "--result", "Alpha passed",
                "--evidence", "check.py",
                "--verify-cmd", f"{sys.executable} check.py",
                "--strict-evidence",
                "--next-action", "Ship",
            )
            self.assertNotEqual(cl.returncode, 0, "close MUST block verification against impostor repo")

    def test_checkout_rebind_moves_compatible_repo_and_rejects_unrelated_without_force(self):
        """P1-1 (lifecycle.py A): explicit checkout-rebind preserves tasks/projectId and checks history."""
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            base = Path(td)
            r1 = base / "one" / "app"
            r_other = base / "other" / "app"
            ws = base / "w"
            self._init_repo(r1, "Alpha")
            self._init_repo(r_other, "Bravo")
            self.assertEqual(self._run("adopt", r1, "--workspace", ws).returncode, 0)

            moved = base / "work" / "app"
            moved.parent.mkdir(parents=True)
            r1.rename(moved)

            # Unrelated repo rejected without --force
            bad = self._run("checkout-rebind", ws, "app", r_other)
            self.assertNotEqual(bad.returncode, 0)

            # Compatible moved repo succeeds in dry-run and apply
            dry = json.loads(self._run("checkout-rebind", ws, "app", moved, "--dry-run", "--json").stdout)
            self.assertTrue(dry["historyCompatible"])
            self.assertFalse(dry["applied"])

            applied = json.loads(self._run("checkout-rebind", ws, "app", moved, "--json").stdout)
            self.assertTrue(applied["applied"])
            st = json.loads(self._run("start", ws, "app", "--json").stdout)
            self.assertEqual(st["checkout"]["status"], "verified")
            self.assertEqual(st["checkout"]["path"], str(moved.resolve()))

    def test_status_card_and_status_index_warn_on_changed_checkout_after_verification(self):
        """P1-2 (lifecycle.py D/E): status-card and status-index surface code staleness."""
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "w"
            self._init_repo(repo, "Alpha")
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            self.assertEqual(
                self._run(
                    "close", ws, "app",
                    "--task", "Alpha",
                    "--result", "Alpha passed",
                    "--evidence", "check.py",
                    "--verify-cmd", f"{sys.executable} check.py",
                    "--strict-evidence",
                    "--next-action", "Ship",
                ).returncode,
                0,
            )
            (repo / "check.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
            card_md = self._run("status-card", ws, "app").stdout
            card_j = json.loads(self._run("status-card", ws, "app", "--json").stdout)
            idx_md = self._run("status-index", ws, "--project", "app").stdout
            idx_j = json.loads(self._run("status-index", ws, "--project", "app", "--json").stdout)

            self.assertTrue(card_j["staleness"]["stale"])
            self.assertEqual(card_j["codeState"], "changed_since_verification")
            self.assertIn("Changed after verification", card_md)
            self.assertTrue(idx_j["entries"][0]["codeStale"])
            self.assertIn("Changed after verification", idx_md)

    def test_upgrade_detects_and_dedupes_open_done_conflicts_after_legacy_repair(self):
        """P1-3 (legacy-more.py): detect duplicate task rows and cleanly resolve with --dedupe-tasks."""
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            ws = Path(td) / "w"
            self.assertEqual(self._run("setup", ws, "demo").returncode, 0)
            tf = ws / "10 Projects" / "demo" / "TASKS.md"
            tf.write_text(
                "# Tasks\n\n"
                "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| Support cents | Owner | TODO.md | Done | Imported || Fix duplicates | Owner | Pending | Open | Review || Export CSV | Owner | Pending | Open | Review |\n"
                "| Fix duplicates | AIWA | cost.py | Done | Next: Export CSV |\n",
                encoding="utf-8",
            )
            dry = json.loads(self._run("upgrade", ws, "--dry-run", "--json").stdout)
            self.assertEqual(len(dry["duplicateTasks"]), 1)
            self.assertTrue(dry["duplicateTasks"][0]["duplicates"][0]["hasStatusConflict"])

            # Apply with --dedupe-tasks resolves Open + Done conflict cleanly keeping Done
            res = json.loads(self._run("upgrade", ws, "--dedupe-tasks", "--json").stdout)
            self.assertTrue(res["updated"])
            self.assertEqual(res["duplicateTasks"], [])
            tl = json.loads(self._run("task-list", ws, "demo", "--json").stdout)
            self.assertEqual(tl["totalCount"], 3)
            by_name = {i["task"]: i["status"] for i in tl["items"]}
            self.assertEqual(by_name["Fix duplicates"], "Done")

    def test_demo_billing_scenario_executes_real_bug_fix_and_three_tests(self):
        """Real-bug 3-test demo (`aiwa demo --scenario billing`) runs end-to-end offline."""
        p = self._run("demo", "--scenario", "billing", "--json")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        self.assertNotEqual(data["initialTestExitCode"], 0)
        self.assertEqual(data["verification"]["commandStatus"], "passed")
        self.assertEqual(data["taskCounts"]["done"], 2)
        self.assertEqual(data["taskCounts"]["open"], 1)


if __name__ == "__main__":
    unittest.main()
