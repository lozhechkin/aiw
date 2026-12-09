import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class CleanInstallRehearsalTests(unittest.TestCase):
    def test_clean_install_setup_twice_reopens_saved_project_result_and_exposes_main_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            remote = temp / "remote-pilot"
            drive_parent = temp / "drive-parent"
            projects_dir = temp / "projects"
            state_home = temp / "state"
            for folder in (remote, drive_parent, projects_dir, state_home):
                folder.mkdir()

            subprocess.run(["git", "init", str(remote)], check=True, capture_output=True)
            (remote / "README.md").write_text("# Pilot\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(remote), "add", "README.md"], check=True)
            subprocess.run(
                [
                    "git", "-C", str(remote),
                    "-c", "user.name=Rehearsal",
                    "-c", "user.email=rehearsal@example.invalid",
                    "commit", "-m", "Initial commit",
                ],
                check=True, capture_output=True,
            )

            repo_url = "https://github.com/example/pilot"
            workspace = drive_parent / "AIWorkspace"
            checkout = projects_dir / "demo"
            env = dict(
                os.environ,
                AIWORKSPACE_STATE_HOME=str(state_home),
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                GIT_CONFIG_VALUE_0=repo_url,
            )

            def run_cli(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            # Verify --help exposes all 17 commands on main (9 from v0.2.0 + 8 added on main)
            help_out = run_cli("--help").stdout
            for cmd in (
                "init", "new", "check", "clone", "doctor", "setup",
                "docs-read", "docs-append", "pr-status",
                "select", "checkout-path", "archive-handoff", "discover-drive",
                "pr-queue", "summary", "review-handoff", "report",
            ):
                self.assertIn(cmd, help_out)

            # Clean install: doctor + setup #1 + check
            self.assertEqual(
                run_cli("doctor", "--workspace-parent", drive_parent, "--require-git").returncode,
                0,
            )
            setup_one = run_cli("setup", workspace, "demo", "--github", repo_url, "--checkout", checkout)
            self.assertEqual(setup_one.returncode, 0, setup_one.stderr)
            self.assertEqual(run_cli("check", workspace).returncode, 0)

            # Record a project result in HANDOFF.md
            marker = "CI-REHEARSAL-20261209-4A9E"
            handoff_file = workspace / "10 Projects" / "demo" / "HANDOFF.md"
            handoff_text = (
                "# Latest handoff\n\n"
                "- Date: 2026-12-09\n"
                f"- Last verified result: Clean-install rehearsal marker `{marker}` saved before setup rerun.\n"
                "- Evidence: Verified `project.json`, `REPOSITORY`, and local checkout.\n"
                "- Decisions: Keep Git checkouts outside synced folders.\n"
                "- Open questions or blockers: Real Drive and OAuth checks remain separate.\n"
                "- Next action: Reopen `HANDOFF.md` after rerunning `setup`.\n"
            )
            handoff_file.write_text(handoff_text, encoding="utf-8")

            # Rerun the exact same setup command (#2) and verify checkout + preserved result
            setup_two = run_cli("setup", workspace, "demo", "--github", repo_url, "--checkout", checkout)
            self.assertEqual(setup_two.returncode, 0, setup_two.stderr)
            self.assertIn("Existing checkout verified", setup_two.stdout)
            self.assertEqual(
                Path(run_cli("checkout-path", workspace, "demo").stdout.strip()),
                checkout.resolve(),
            )

            # Reopen saved project result in a fresh CLI invocation
            reopened = run_cli("summary", workspace, "--json")
            self.assertEqual(reopened.returncode, 0, reopened.stderr)
            summary = json.loads(reopened.stdout)
            proj = summary["projects"][0]
            self.assertIn(marker, proj["handoff"]["Last verified result"])
            self.assertEqual(
                proj["handoff"]["Next action"],
                "Reopen `HANDOFF.md` after rerunning `setup`.",
            )
            self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_text)


if __name__ == "__main__":
    unittest.main()
