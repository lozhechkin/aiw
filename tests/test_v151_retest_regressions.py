"""Regression tests for v1.5.1 reliability fixes (from external retest harness)."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class TestV151RetestRegressions(unittest.TestCase):
    def _run(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(CLI), *[str(a) for a in args]],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def _init_git_repo(self, repo_dir: Path, *, with_origin: bool = False):
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=str(repo_dir), check=True)
        if with_origin:
            subprocess.run(
                ["git", "remote", "add", "origin", "https://github.com/example/aiwa-test.git"],
                cwd=str(repo_dir),
                check=True,
            )
        (repo_dir / "README.md").write_text("# Billing\n\nCalculate totals in USD.\n", encoding="utf-8")
        (repo_dir / "TODO.md").write_text(
            "- [x] Support cents\n- [ ] Fix duplicates\n- [ ] Export CSV\n",
            encoding="utf-8",
        )
        (repo_dir / "test_cost.py").write_text(
            "import unittest\nclass Test(unittest.TestCase):\n    def test_cost(self): self.assertEqual(20, 20)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
        subprocess.run(
            [
                "git",
                "-c", "user.name=Lab",
                "-c", "user.email=lab@example.invalid",
                "-c", "commit.gpgsign=false",
                "commit", "-qm", "Local fixture",
            ],
            cwd=str(repo_dir),
            check=True,
        )

    def test_adopt_multi_task_roundtrip_and_local_git_checkout_without_origin(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "demo3"
            ws = base / "ws-demo3"
            self._init_git_repo(repo, with_origin=False)

            proc = self._run("adopt", repo, "--workspace", ws, "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            info = json.loads(proc.stdout)
            self.assertEqual(info["tasksImported"], 3)
            self.assertTrue(info["checkoutLinked"], "Local-only Git repo must link checkout without GitHub origin")

            # Verify all 3 tasks are parsed back by task-list and start
            tl = self._run("task-list", ws, "demo3", "--json")
            self.assertEqual(tl.returncode, 0, tl.stderr)
            tl_data = json.loads(tl.stdout)
            self.assertEqual(tl_data["totalCount"], 3)
            self.assertEqual(tl_data["counts"]["done"], 1)
            self.assertEqual(tl_data["counts"]["open"], 2)

            # Verify aiwa check passes on valid table and FAILS on glued malformed table
            chk = self._run("check", ws)
            self.assertEqual(chk.returncode, 0, chk.stderr + chk.stdout)

            # Verify --verify-cmd runs inside the local-only Git checkout (not workspace root!)
            cl = self._run(
                "close", ws, "demo3",
                "--evidence", "test_cost.py",
                "--verify-cmd", "python3 -m unittest -v",
                "--strict-evidence",
                "--result", "tests pass",
                "--task", "Fix duplicates",
                "--next-action", "Export CSV",
            )
            self.assertEqual(cl.returncode, 0, cl.stderr + cl.stdout)

            st = self._run("start", ws, "demo3")
            self.assertEqual(st.returncode, 0, st.stderr)
            self.assertIn("open=1", st.stdout)
            self.assertIn("done=2", st.stdout)
            self.assertIn("[checked: file exists]", st.stdout)
            self.assertIn("[verified: cmd exit=0", st.stdout)
            self.assertIn("Last verified result: tests pass", st.stdout)

            # Now corrupt TASKS.md with a glued row and ensure `aiwa check` catches it!
            tasks_file = ws / "10 Projects" / "demo3" / "TASKS.md"
            tasks_file.write_text(
                "# Tasks\n\n| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| A | Owner | TODO.md | Done | x || B | Owner | Pending | Open | y |\n",
                encoding="utf-8",
            )
            bad_chk = self._run("check", ws)
            self.assertNotEqual(bad_chk.returncode, 0, "aiwa check must reject malformed glued task rows")

    def test_strict_evidence_rejects_missing_path_even_with_passing_verify_cmd_and_reports_independently(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            ws = base / "proof"
            self.assertEqual(self._run("setup", ws, "demo", "--goal", "Check supplied report").returncode, 0)

            # Strict mode MUST reject missing_path even if --verify-cmd exits 0
            bad = self._run(
                "close", ws, "demo",
                "--evidence", "missing/report.txt",
                "--verify-cmd", 'python3 -c "exit(0)"',
                "--strict-evidence",
                "--result", "All tests passed",
                "--next-action", "Review",
                "--json",
            )
            self.assertNotEqual(bad.returncode, 0, "Passing --verify-cmd must not override missing_path in --strict-evidence")

            # Non-strict mode records BOTH missing_path and cmd exit=0 independently AND labels as Last reported result
            ok = self._run(
                "close", ws, "demo",
                "--evidence", "missing/report.txt",
                "--verify-cmd", 'python3 -c "exit(0)"',
                "--result", "All tests passed",
                "--next-action", "Review",
                "--json",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
            st = self._run("start", ws, "demo")
            self.assertEqual(st.returncode, 0, st.stderr)
            self.assertIn("[unverified: path not found]", st.stdout)
            self.assertIn("[verified: cmd exit=0", st.stdout)
            self.assertIn("Last reported result: All tests passed", st.stdout)
            self.assertNotIn("Last verified result: All tests passed", st.stdout)

    def test_staleness_ignores_project_pycache_and_pre_existing_dirty_checkout(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            base = Path(td)
            repo = base / "app"
            ws = base / "ws"
            self._init_git_repo(repo, with_origin=False)
            self.assertEqual(self._run("adopt", repo, "--workspace", ws, "--json").returncode, 0)

            # Modify tracked file BEFORE aiwa close (uncommitted work verified at close time)
            (repo / "README.md").write_text("# Billing\n\nUpdated before close.\n", encoding="utf-8")
            self.assertEqual(
                self._run(
                    "close", ws, "app",
                    "--evidence", "test_cost.py",
                    "--result", "Checked uncommitted fix",
                    "--next-action", "Commit changes",
                ).returncode,
                0,
            )

            # Immediately running aiwa start must NOT emit a false dirty-tree warning!
            st1 = self._run("start", ws, "app", "--json")
            self.assertEqual(st1.returncode, 0, st1.stderr)
            d1 = json.loads(st1.stdout)
            self.assertFalse(d1["staleness"]["stale"], f"Unexpected false warning: {d1['staleness']}")

            # Creating __pycache__/*.pyc inside project folder after close must NOT warn either
            time.sleep(1.2)
            cache = ws / "10 Projects" / "app" / "__pycache__"
            cache.mkdir(exist_ok=True)
            (cache / "generated.pyc").write_bytes(b"test")
            st2 = self._run("start", ws, "app", "--json")
            d2 = json.loads(st2.stdout)
            self.assertFalse(d2["staleness"]["stale"], f"__pycache__ triggered false staleness: {d2['staleness']}")

            # Modifying tracked code AFTER close MUST trigger a real staleness warning!
            (repo / "README.md").write_text("# Billing\n\nEdited AFTER close.\n", encoding="utf-8")
            st3 = self._run("start", ws, "app", "--json")
            d3 = json.loads(st3.stdout)
            self.assertTrue(d3["staleness"]["stale"], "Post-close edit MUST trigger staleness warning")

    def test_concurrent_close_never_loses_tasks_or_history(self):
        real_tmp = str(Path(tempfile.gettempdir()).resolve())
        with tempfile.TemporaryDirectory(dir=real_tmp) as td:
            base = Path(td)
            for n in range(15):
                ws = base / f"pair{n}"
                self.assertEqual(self._run("setup", ws, "demo").returncode, 0)
                procs = [
                    subprocess.Popen(
                        [
                            sys.executable, str(CLI),
                            "close", str(ws), "demo",
                            "--task", name,
                            "--result", f"{name} done",
                            "--evidence", "AGENTS.md",
                            "--strict-evidence",
                            "--next-action", f"Review {name}",
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )
                    for name in ("Alpha", "Bravo")
                ]
                outputs = [p.communicate(timeout=20)[0] for p in procs]
                rcs = [p.returncode for p in procs]
                self.assertEqual(rcs, [0, 0], f"pair{n} failed: rcs={rcs} outputs={outputs}")
                state = json.loads(self._run("start", ws, "demo", "--json").stdout)
                self.assertEqual(
                    state["taskCounts"]["done"], 2,
                    f"pair{n} lost a task! counts={state['taskCounts']} outputs={outputs}",
                )
                hl = self._run("handoff-log", ws, "demo")
                self.assertEqual(hl.returncode, 0, f"pair{n} handoff-log failed: {hl.stderr}")
                hist = hl.stdout
                self.assertIn("Alpha done", hist, f"pair{n} lost Alpha in handoff-log:\n{hist}")
                self.assertIn("Bravo done", hist, f"pair{n} lost Bravo in handoff-log:\n{hist}")


if __name__ == "__main__":
    unittest.main()
