import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from aiwa import aiworkspace as aw  # noqa: E402


class V140DecisionsAndGuardTests(unittest.TestCase):
    def test_three_session_durable_decision_recall_and_handoff_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "AIWorkspace"
            with redirect_stdout(io.StringIO()):
                aw.setup(ws, "ledger-app")
            # Session 1: persist architectural constraint ARCH-01
            res1 = aw.close_session(
                ws,
                "ledger-app",
                result="Reproduced overdraft rounding bug",
                evidence="10 Projects/ledger-app/TASKS.md",
                next_action="Switch to integer cents",
                decision="ARCH-01: store amounts in integer cents and reject overdrafts before mutation",
                persist_decision=True,
                date_str="2027-01-02",
            )
            self.assertTrue(res1["projectUpdated"])
            s2 = aw.start_session(ws, "ledger-app")
            s2_text = aw.format_start_text(s2)
            self.assertIn("ARCH-01:", s2_text)
            self.assertTrue(any("ARCH-01:" in d for d in s2["decisions"]))

            # Session 2: close WITHOUT repeating --decision
            res2 = aw.close_session(
                ws,
                "ledger-app",
                result="Switched to integer cents; all 3 unit tests pass",
                evidence="10 Projects/ledger-app/TASKS.md",
                next_action="Add CLI summary command",
                date_str="2027-01-02",
            )
            self.assertFalse(res2["projectUpdated"])
            # Session 3: start MUST still recall ARCH-01 from PROJECT.md!
            s3 = aw.start_session(ws, "ledger-app")
            s3_text = aw.format_start_text(s3)
            self.assertIn("Active constraint:", s3_text)
            self.assertIn("ARCH-01:", s3_text)

            # Default handoff-log text must also display archived decision text
            log_data = aw.handoff_log(ws, "ledger-app")
            log_text = aw.format_handoff_log_text(log_data)
            self.assertIn("decisions=ARCH-01:", log_text)

    def test_setup_refuses_existing_git_repo_without_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "legacy-service"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            (repo / "README.md").write_text("# Legacy Service\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("# Existing Repo Agent Rules\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Refusing to initialize AIWorkspace inside an existing Git repository"):
                aw.setup(repo, "legacy-service")
            # Working tree and existing AGENTS.md must remain completely untouched
            self.assertFalse((repo / "00 Inbox").exists())
            self.assertFalse((repo / "10 Projects").exists())
            self.assertEqual((repo / "AGENTS.md").read_text(encoding="utf-8"), "# Existing Repo Agent Rules\n")

            # Explicit --allow-in-git opt-in still works without overwriting existing AGENTS.md
            with redirect_stdout(io.StringIO()):
                aw.setup(repo, "legacy-service", allow_in_git=True)
            self.assertTrue((repo / "10 Projects" / "legacy-service" / "PROJECT.md").is_file())
            self.assertEqual((repo / "AGENTS.md").read_text(encoding="utf-8"), "# Existing Repo Agent Rules\n")

    def test_staleness_ignores_pycache_noise_but_warns_on_tracked_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "AIWorkspace"
            checkout = base / "code-repo"
            state_home = base / "state"
            checkout.mkdir()
            subprocess.run(["git", "-C", str(checkout), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", "https://github.com/example/code-repo.git"], check=True)
            (checkout / "app.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(checkout), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(checkout), "commit", "-q", "-m", "init"], check=True)

            old_state = os.environ.get("AIWORKSPACE_STATE_HOME")
            os.environ["AIWORKSPACE_STATE_HOME"] = str(state_home)
            try:
                with redirect_stdout(io.StringIO()):
                    aw.setup(ws, "code-repo", github="https://github.com/example/code-repo", destination=checkout)
                    aw.close_session(ws, "code-repo", result="Tests ok", evidence="app.py", next_action="Next")
                # Create __pycache__ noise ONLY -> should NOT trigger staleness warning!
                cache = checkout / "__pycache__"
                cache.mkdir()
                (cache / "app.cpython-312.pyc").write_bytes(b"\x00")
                clean_start = aw.start_session(ws, "code-repo")
                self.assertFalse(clean_start["staleness"]["stale"], clean_start["staleness"])

                # Now modify tracked source file -> MUST trigger tracked-change warning!
                (checkout / "app.py").write_text("x = 2\n", encoding="utf-8")
                dirty_start = aw.start_session(ws, "code-repo")
                self.assertTrue(dirty_start["staleness"]["stale"])
                self.assertTrue(any("1 tracked change(s)" in w for w in dirty_start["staleness"]["warnings"]))
            finally:
                if old_state is None:
                    os.environ.pop("AIWORKSPACE_STATE_HOME", None)
                else:
                    os.environ["AIWORKSPACE_STATE_HOME"] = old_state

    def test_strict_evidence_json_error_and_richer_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "AIWorkspace"
            with redirect_stdout(io.StringIO()):
                aw.setup(ws, "demo")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "aiworkspace.py"),
                    "close",
                    str(ws),
                    "demo",
                    "--result",
                    "Done",
                    "--evidence",
                    "does-not-exist.log",
                    "--next-action",
                    "Next",
                    "--strict-evidence",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("--strict-evidence failed", payload["error"])

        demo_proc = subprocess.run(
            [sys.executable, str(ROOT / "aiworkspace.py"), "demo"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(demo_proc.returncode, 0, demo_proc.stderr)
        self.assertIn("ARCH-01:", demo_proc.stdout)
        self.assertIn("Active constraint:", demo_proc.stdout)
        self.assertNotIn("Describe the outcome this project exists to deliver.", demo_proc.stdout)


if __name__ == "__main__":
    unittest.main()
