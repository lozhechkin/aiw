"""Trust & data-integrity regression tests for v1.5.2 (Section 17 CI checklist)."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class TestV152TrustRegressions(unittest.TestCase):
    def _run(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(CLI), *[str(a) for a in args]],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _init_repo(self, repo_dir: Path, readme: str, todo: str, extra_files=None):
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
        (repo_dir / "README.md").write_text(readme, encoding="utf-8")
        (repo_dir / "TODO.md").write_text(todo, encoding="utf-8")
        for name, content in (extra_files or {}).items():
            (repo_dir / name).write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
        subprocess.run(
            [
                "git",
                "-c", "user.name=Lab",
                "-c", "user.email=lab@example.invalid",
                "-c", "commit.gpgsign=false",
                "commit", "-qm", "Init",
            ],
            cwd=str(repo_dir),
            check=True,
        )

    def test_adopt_preserves_existing_completed_and_workspace_only_tasks_and_dry_run_conflicts(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "w"
            self._init_repo(repo, "# Billing\n\nCompute bills.\n", "- [ ] Review\n")

            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)
            self.assertEqual(
                self._run(
                    "close", ws, "app",
                    "--task", "Review",
                    "--evidence", "README.md",
                    "--result", "Read the report",
                    "--next-action", "Prepare draft",
                ).returncode,
                0,
            )
            self.assertEqual(
                self._run(
                    "task-add", ws, "app",
                    "--task", "New local task",
                    "--owner", "Owner",
                    "--next-action", "Prepare draft",
                ).returncode,
                0,
            )

            # Add a genuinely new task in TODO.md and dry-run re-adopt
            (repo / "TODO.md").write_text("- [ ] Review\n- [ ] Add export\n", encoding="utf-8")
            dry = self._run("adopt", repo, "--workspace", ws, "--dry-run", "--json")
            self.assertEqual(dry.returncode, 0, dry.stderr)
            dry_data = json.loads(dry.stdout)
            self.assertTrue(dry_data["reAdopt"])
            self.assertEqual(dry_data["existingTasksPreserved"], 2)
            self.assertEqual(len(dry_data["tasksToAdd"]), 1)
            self.assertEqual(dry_data["tasksToAdd"][0]["task"], "Add export")
            self.assertEqual(len(dry_data["statusConflicts"]), 1)
            self.assertEqual(dry_data["statusConflicts"][0]["workspaceStatus"], "Done")

            # Apply re-adopt: must preserve Review=Done, keep New local task, and append Add export
            applied = self._run("adopt", repo, "--workspace", ws, "--json")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            tl = json.loads(self._run("task-list", ws, "app", "--json").stdout)
            by_name = {i["task"]: i["status"] for i in tl["items"]}
            self.assertEqual(by_name["Review"], "Done")
            self.assertEqual(by_name["New local task"], "Open")
            self.assertEqual(by_name["Add export"], "Open")

    def test_adopt_rejects_checkout_identity_collision_in_dry_run_and_apply(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            r1 = base / "one" / "ledger"
            r2 = base / "two" / "ledger"
            ws = base / "w"
            self._init_repo(r1, "# Billing\n\nRepo one.\n", "- [ ] Fix duplicates\n")
            self._init_repo(r2, "# Billing\n\nRepo two.\n", "- [ ] Team export\n")

            self.assertEqual(self._run("adopt", r1, "--workspace", ws).returncode, 0)
            dry_bad = self._run("adopt", r2, "--workspace", ws, "--dry-run")
            self.assertNotEqual(dry_bad.returncode, 0, "dry-run must fail on checkout identity collision")
            self.assertIn("--slug", dry_bad.stderr + dry_bad.stdout)

            bad = self._run("adopt", r2, "--workspace", ws)
            self.assertNotEqual(bad.returncode, 0, "apply must refuse mixing two different repos under one slug")

            # Explicit distinct --slug succeeds cleanly without touching 'ledger'
            good = self._run("adopt", r2, "--workspace", ws, "--slug", "two-ledger")
            self.assertEqual(good.returncode, 0, good.stderr)

    def test_verified_dirty_checkout_reverted_to_head_triggers_staleness_warning(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "ledger"
            ws = base / "w"
            buggy = "def total(): return 119\n"
            fixed = "def total(): return 20\n"
            test_py = "import unittest, cost\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(cost.total(), 20)\n"
            self._init_repo(repo, "# Ledger\n\nTest.\n", "- [ ] Fix bug\n", {"cost.py": buggy, "test_cost.py": test_py})
            self.assertEqual(self._run("adopt", repo, "--workspace", ws).returncode, 0)

            # Fix uncommitted, verify, and close
            (repo / "cost.py").write_text(fixed, encoding="utf-8")
            cl = self._run(
                "close", ws, "ledger",
                "--result", "All tests pass",
                "--task", "Fix bug",
                "--evidence", "cost.py",
                "--verify-cmd", "python3 -m unittest -v",
                "--strict-evidence",
                "--next-action", "Ship release",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr + cl.stdout)

            # Immediately clean start -> not stale
            st1 = json.loads(self._run("start", ws, "ledger", "--json").stdout)
            self.assertFalse(st1["staleness"]["stale"])

            # Revert cost.py back to clean HEAD (bug returns!)
            time.sleep(1.1)
            (repo / "cost.py").write_text(buggy, encoding="utf-8")
            st2 = json.loads(self._run("start", ws, "ledger", "--json").stdout)
            self.assertTrue(st2["staleness"]["stale"], "Reverting verified dirty fix to clean HEAD MUST trigger staleness!")
            self.assertTrue(
                any("reverted to clean HEAD" in w for w in st2["staleness"]["warnings"]),
                st2["staleness"]["warnings"],
            )

    def test_failed_verification_preserved_across_start_json_summary_status_card_and_task_not_done(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "demo", "--goal", "Check billing").returncode, 0)
            self.assertEqual(
                self._run("task-add", ws, "demo", "--task", "Billing", "--owner", "Owner", "--next-action", "Test").returncode,
                0,
            )
            cl = self._run(
                "close", ws, "demo",
                "--task", "Billing",
                "--result", "Tests passed",
                "--evidence", "AGENTS.md",
                "--verify-cmd", 'python3 -c "exit(1)"',
                "--next-action", "Release",
                "--json",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr + cl.stdout)

            # Task must NOT be silently marked Done when --verify-cmd failed!
            tl = json.loads(self._run("task-list", ws, "demo", "--json").stdout)
            billing = next(i for i in tl["items"] if i["task"] == "Billing")
            self.assertEqual(billing["status"], "In Review")

            # start --json & summary --json expose structured verification.status == "failed"
            st = json.loads(self._run("start", ws, "demo", "--json").stdout)
            self.assertEqual(st["verification"]["status"], "failed")
            self.assertFalse(st["verification"]["verified"])

            sm = json.loads(self._run("summary", ws, "--json").stdout)
            self.assertEqual(sm["projects"][0]["verification"]["status"], "failed")

            # status-card Markdown must NOT claim "Last verified result"
            card = self._run("status-card", ws, "demo")
            self.assertEqual(card.returncode, 0, card.stderr)
            self.assertIn("Last reported result (verification FAILED)", card.stdout)
            self.assertNotIn("Last verified result:", card.stdout)

    def test_upgrade_detects_and_recovers_legacy_v150_glued_task_rows(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "w"
            self.assertEqual(self._run("setup", ws, "ledger-app").returncode, 0)
            glued = (
                "# Tasks\n\n"
                "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| Support cents | Owner | TODO.md | Done | Imported as done || "
                "Fix duplicates | Owner | Pending | Open | Review and prioritize || "
                "Export CSV | Owner | Pending | Open | Review and prioritize |"
            )
            tasks_file = ws / "10 Projects" / "ledger-app" / "TASKS.md"
            tasks_file.write_text(glued, encoding="utf-8")

            # check fails with recovery hint
            chk_bad = self._run("check", ws)
            self.assertNotEqual(chk_bad.returncode, 0)
            self.assertIn("upgrade", chk_bad.stderr + chk_bad.stdout)

            # upgrade --dry-run previews repair without touching the malformed file
            dry = self._run("upgrade", ws, "--dry-run", "--json")
            self.assertEqual(dry.returncode, 0, dry.stderr + dry.stdout)
            dry_data = json.loads(dry.stdout)
            self.assertEqual(dry_data["plannedActions"][0]["action"], "repair-malformed-tasks")
            self.assertEqual(dry_data["plannedActions"][0]["rowsRecovered"], 3)
            self.assertEqual(tasks_file.read_text(encoding="utf-8"), glued)

            # upgrade apply repairs cleanly, creates archive backup, and restores all 3 tasks!
            app = self._run("upgrade", ws, "--json")
            self.assertEqual(app.returncode, 0, app.stderr + app.stdout)
            self.assertEqual(self._run("check", ws).returncode, 0)
            tl = json.loads(self._run("task-list", ws, "ledger-app", "--json").stdout)
            self.assertEqual(tl["totalCount"], 3)
            self.assertEqual(tl["counts"]["done"], 1)
            self.assertEqual(tl["counts"]["open"], 2)


if __name__ == "__main__":
    unittest.main()
