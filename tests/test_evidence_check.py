import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "aiworkspace.py"


class EvidenceCheckTests(unittest.TestCase):
    def _run(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_close_checks_files_dirs_all_workspace_folders_and_writes_status_to_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(Path(tmp) / "state"))
            self.assertEqual(self._run("setup", str(ws), "demo", env=env).returncode, 0)

            # 1. File in 10 Projects/
            ok = self._run(
                "close", str(ws), "demo",
                "--result", "Drafted API spec",
                "--evidence", "10 Projects/demo/TASKS.md",
                "--next-action", "Write tests",
                "--json",
                env=env,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            payload = json.loads(ok.stdout)
            self.assertEqual(payload["evidenceCheck"]["status"], "verified_file")
            self.assertTrue(payload["evidenceCheck"]["verified"])
            handoff_text = (ws / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertIn("10 Projects/demo/TASKS.md [checked: file exists]", handoff_text)

            # 2. File in 20 Library/ (folder with space outside first 3 prefixes)
            lib_file = ws / "20 Library" / "spec.md"
            lib_file.write_text("# Spec\n", encoding="utf-8")
            ok_lib = self._run(
                "close", str(ws), "demo",
                "--result", "Added spec",
                "--evidence", "20 Library/spec.md",
                "--next-action", "Review spec",
                "--strict-evidence",
                "--json",
                env=env,
            )
            self.assertEqual(ok_lib.returncode, 0, ok_lib.stderr)
            self.assertEqual(json.loads(ok_lib.stdout)["evidenceCheck"]["status"], "verified_file")

            # 3. Directory distinct from file -> verified_dir
            ok_dir = self._run(
                "close", str(ws), "demo",
                "--result", "Prepared folder",
                "--evidence", "10 Projects/demo",
                "--next-action", "Review",
                "--json",
                env=env,
            )
            self.assertEqual(ok_dir.returncode, 0, ok_dir.stderr)
            self.assertEqual(json.loads(ok_dir.stdout)["evidenceCheck"]["status"], "verified_dir")
            self.assertIn("[checked: directory exists]", (ws / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8"))

            # 4. Missing path -> warns in plain text, fails with --strict-evidence
            missing_text = self._run(
                "close", str(ws), "demo",
                "--result", "Missing check",
                "--evidence", "10 Projects/demo/DOES_NOT_EXIST.md",
                "--next-action", "Fix path",
                env=env,
            )
            self.assertEqual(missing_text.returncode, 0, missing_text.stderr)
            self.assertIn("[evidence: missing_path]", missing_text.stdout)
            self.assertIn("Warning: --evidence path not found", missing_text.stderr)
            self.assertIn("[unverified: path not found]", (ws / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8"))

            strict_fail = self._run(
                "close", str(ws), "demo",
                "--result", "Missing strict",
                "--evidence", "10 Projects/demo/DOES_NOT_EXIST.md",
                "--next-action", "Fix path",
                "--strict-evidence",
                "--json",
                env=env,
            )
            self.assertNotEqual(strict_fail.returncode, 0)

            # 5. External PR / URL ref -> external_ref, allowed only with --allow-external-evidence
            ext = self._run(
                "close", str(ws), "demo",
                "--result", "Merged PR",
                "--evidence", "PR #99",
                "--next-action", "Deploy",
                "--json",
                env=env,
            )
            self.assertEqual(ext.returncode, 0, ext.stderr)
            self.assertEqual(json.loads(ext.stdout)["evidenceCheck"]["status"], "external_ref")

            strict_ext_fail = self._run(
                "close", str(ws), "demo",
                "--result", "Merged PR",
                "--evidence", "https://github.com/example/repo/pull/99",
                "--next-action", "Deploy",
                "--strict-evidence",
                "--json",
                env=env,
            )
            self.assertNotEqual(strict_ext_fail.returncode, 0)

            strict_ext_ok = self._run(
                "close", str(ws), "demo",
                "--result", "Merged PR",
                "--evidence", "https://github.com/example/repo/pull/99",
                "--next-action", "Deploy",
                "--strict-evidence",
                "--allow-external-evidence",
                "--json",
                env=env,
            )
            self.assertEqual(strict_ext_ok.returncode, 0, strict_ext_ok.stderr)

    def test_close_verifies_git_commit_and_file_in_separate_project_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "AIWorkspace"
            checkout = base / "code-checkout"
            checkout.mkdir()
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(base / "state"))

            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.name", "Tester"], check=True)
            (checkout / "README.md").write_text("# Demo\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(checkout), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(checkout), "commit", "--quiet", "-m", "init"], check=True)
            sha = subprocess.check_output(
                ["git", "-C", str(checkout), "rev-parse", "--short=10", "HEAD"],
                text=True,
            ).strip()
            subprocess.run(
                ["git", "-C", str(checkout), "remote", "add", "origin", "https://github.com/example/demo"],
                check=True,
            )

            setup = self._run(
                "setup", str(ws), "demo",
                "--github", "https://github.com/example/demo",
                "--checkout", str(checkout),
                env=env,
            )
            self.assertEqual(setup.returncode, 0, setup.stderr)

            # Commit SHA lives ONLY in `checkout` outside `ws`, NEVER in `ws`
            res_commit = self._run(
                "close", str(ws), "demo",
                "--result", "Committed initial README",
                "--evidence", sha,
                "--next-action", "Run CI",
                "--strict-evidence",
                "--json",
                env=env,
            )
            self.assertEqual(res_commit.returncode, 0, res_commit.stderr)
            payload = json.loads(res_commit.stdout)
            self.assertEqual(payload["evidenceCheck"]["status"], "verified_commit")
            self.assertTrue(payload["evidenceCheck"]["verified"])
            self.assertIn("[checked: git commit exists]", (ws / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8"))

            # File inside separate checkout also resolves cleanly with checkout precedence
            (checkout / "LICENSE").write_text("MIT\n", encoding="utf-8")
            (checkout / "docs").mkdir()
            (checkout / "docs" / "API spec.md").write_text("# API\n", encoding="utf-8")
            # Same-name collision: README.md in BOTH workspace root AND checkout -> checkout MUST win!
            (ws / "README.md").write_text("workspace copy\n", encoding="utf-8")

            res_file = self._run(
                "close", str(ws), "demo",
                "--result", "Checked checkout file",
                "--evidence", "README.md",
                "--next-action", "Ship",
                "--strict-evidence",
                "--json",
                env=env,
            )
            self.assertEqual(res_file.returncode, 0, res_file.stderr)
            fp = json.loads(res_file.stdout)
            self.assertEqual(fp["evidenceCheck"]["status"], "verified_file")
            self.assertEqual(fp["evidenceCheck"]["matchedRoot"], "checkout")

            # Bare filename without extension (LICENSE) and spaced path (docs/API spec.md)
            for ev_path in ("LICENSE", "docs/API spec.md", "20 Library"):
                r = self._run(
                    "close", str(ws), "demo",
                    "--result", f"Checked {ev_path}",
                    "--evidence", ev_path,
                    "--next-action", "Next",
                    "--strict-evidence",
                    "--dry-run",
                    "--json",
                    env=env,
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                p = json.loads(r.stdout)
                self.assertTrue(p["dryRun"])
                self.assertFalse(p["updated"])
                self.assertTrue(p["evidenceCheck"]["verified"], f"Failed for {ev_path}: {p}")

    def test_chief_of_staff_parses_core_five_column_tasks_and_skips_example(self):
        sys.path.insert(0, str(ROOT / "modules" / "personal-chief-of-staff"))
        from cos import gtd
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(Path(tmp) / "state"))
            self.assertEqual(self._run("setup", str(ws), "demo", env=env).returncode, 0)
            self.assertEqual(
                self._run(
                    "task-add", str(ws), "demo",
                    "--task", "Ship v1.3.1",
                    "--owner", "Alice",
                    "--evidence", "tests green",
                    "--status", "In Progress",
                    "--next-action", "Tag release 2027-01-05",
                    env=env,
                ).returncode,
                0,
            )
            parsed = gtd.parse_tasks_markdown(ws / "10 Projects" / "demo" / "TASKS.md", "demo")
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0]["title"], "Ship v1.3.1")
            self.assertEqual(parsed[0]["owner"], "Alice")
            self.assertEqual(parsed[0]["bucket"], "focus")
            self.assertEqual(parsed[0]["due_date"], "2027-01-05")


if __name__ == "__main__":
    unittest.main()
