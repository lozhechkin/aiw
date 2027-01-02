import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class Batch2RehearsalTests(unittest.TestCase):
    def test_dev10_three_item_worklist_resumption_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(temp / "state"))

            def call(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            # Session 1: A done, B externally verified but locally In Progress, C open
            self.assertEqual(call("setup", root, "demo").returncode, 0)
            self.assertEqual(
                call("task-add", root, "demo", "--task", "WORK-A: Bootstrap layout", "--owner", "AIWA",
                     "--evidence", "check passed", "--status", "Done", "--next-action", "Complete").returncode,
                0,
            )
            self.assertEqual(
                call("task-add", root, "demo", "--task", "WORK-B: Publish preview receipt", "--owner", "AIWA",
                     "--evidence", "pending local reconciliation", "--status", "In Progress",
                     "--next-action", "Reconcile external receipt EXT-B-20261209").returncode,
                0,
            )
            self.assertEqual(
                call("task-add", root, "demo", "--task", "WORK-C: Verify final summary", "--owner", "AIWA",
                     "--evidence", "pending", "--status", "Open", "--next-action", "Run summary and close").returncode,
                0,
            )
            self.assertEqual(
                call("handoff", root, "demo",
                     "--result", "WORK-A finished; WORK-B external receipt EXT-B-20261209 recorded before interruption.",
                     "--evidence", "10 Projects/demo/TASKS.md",
                     "--next-action", "Reconcile WORK-B locally and complete WORK-C.",
                     "--date", "2026-12-09").returncode,
                0,
            )

            # Fresh process 2 inspects state, reconciles B, and completes C
            before_resume = json.loads(call("start", root, "demo", "--json").stdout)
            self.assertEqual(before_resume["taskCounts"], {"open": 1, "in_progress": 1, "in_review": 0, "done": 1, "other": 0})
            self.assertEqual(
                call("task-update", root, "demo", "--task", "WORK-B: Publish preview receipt",
                     "--status", "Done", "--evidence", "Reconciled external receipt EXT-B-20261209",
                     "--next-action", "Complete").returncode,
                0,
            )
            self.assertEqual(
                call("task-update", root, "demo", "--task", "WORK-C: Verify final summary",
                     "--status", "Done", "--evidence", "summary --json verified 3/3 done",
                     "--next-action", "Complete").returncode,
                0,
            )
            self.assertEqual(
                call("handoff", root, "demo",
                     "--result", "Reconciled WORK-B (EXT-B-20261209) and completed WORK-C (3/3 done).",
                     "--evidence", "10 Projects/demo/TASKS.md and summary --json",
                     "--next-action", "Ready for review.",
                     "--date", "2026-12-09").returncode,
                0,
            )
            self.assertEqual(call("check", root).returncode, 0)

            summary_done = json.loads(call("summary", root, "--json").stdout)
            self.assertEqual(summary_done["taskTotals"]["done"], 3)
            self.assertEqual(summary_done["projects"][0]["openTasks"], [])

            tasks_file = root / "10 Projects" / "demo" / "TASKS.md"
            handoff_file = root / "10 Projects" / "demo" / "HANDOFF.md"
            snapshot = (tasks_file.read_bytes(), handoff_file.read_bytes())
            archives_before = sorted(p.name for p in (root / "90 Archive" / "demo").iterdir())
            self.assertEqual(len(archives_before), 1)

            # Second run creates zero duplicate evidence, tasks, or archives
            r_b = json.loads(call("task-update", root, "demo", "--task", "WORK-B: Publish preview receipt",
                                  "--status", "Done", "--evidence", "Reconciled external receipt EXT-B-20261209",
                                  "--next-action", "Complete", "--json").stdout)
            r_c = json.loads(call("task-update", root, "demo", "--task", "WORK-C: Verify final summary",
                                  "--status", "Done", "--evidence", "summary --json verified 3/3 done",
                                  "--next-action", "Complete", "--json").stdout)
            r_h = json.loads(call("handoff", root, "demo",
                                  "--result", "Reconciled WORK-B (EXT-B-20261209) and completed WORK-C (3/3 done).",
                                  "--evidence", "10 Projects/demo/TASKS.md and summary --json",
                                  "--next-action", "Ready for review.",
                                  "--date", "2026-12-09", "--json").stdout)
            self.assertFalse(r_b["updated"])
            self.assertFalse(r_c["updated"])
            self.assertFalse(r_h["updated"])
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), snapshot)
            self.assertEqual(sorted(p.name for p in (root / "90 Archive" / "demo").iterdir()), archives_before)

    def test_dev13_voice_reopen_by_id_without_transcript_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(temp / "state"))

            def call(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            self.assertEqual(call("setup", root, "demo").returncode, 0)
            voice_id = "VH-20261209-9f2a1c40"
            decision = "Record durable voice IDs and verified summaries only; never commit raw audio."
            next_action = "Confirm deployment checklist in desktop chat."

            first = json.loads(call(
                "voice-handoff", root, "demo",
                "--id", voice_id, "--decision", decision, "--next-action", next_action,
                "--date", "2026-12-09", "--json",
            ).stdout)
            self.assertTrue(first["updated"])

            # Fresh second process locates result by durable ID from saved files alone
            reopened = json.loads(call("start", root, "demo", "--json").stdout)
            self.assertIn(voice_id, reopened["handoff"]["Last verified result"])
            self.assertEqual(reopened["handoff"]["Decisions"], decision)
            self.assertEqual(reopened["handoff"]["Next action"], next_action)

            # A newer handoff moves the voice record out of the latest slot.
            self.assertEqual(call("handoff", root, "demo", "--result", "Later result",
                                  "--evidence", "Local rehearsal", "--next-action", "Review",
                                  "--date", "2026-12-10").returncode, 0)
            self.assertEqual(call("setup", root, "another").returncode, 0)
            guide = (CLI.parent / "docs/VOICE-HANDOFF.md").read_text(encoding="utf-8")
            source = guide.split('<<\'PYTHON\'\n', 1)[1].split('\nPYTHON\n', 1)[0]
            lookup = subprocess.run([sys.executable, "-c", source, str(root), voice_id],
                                    cwd=CLI.parent, capture_output=True, text=True, check=True)
            self.assertIn(f"Decision: {decision}", lookup.stdout)
            self.assertIn(f"Next action: {next_action}", lookup.stdout)
            self.assertIn("Project: demo", lookup.stdout)

            # Replaying the exact same ID creates no duplicate task or archive
            replay = json.loads(call(
                "voice-handoff", root, "demo",
                "--id", voice_id, "--decision", decision, "--next-action", next_action,
                "--date", "2026-12-09", "--json",
            ).stdout)
            self.assertFalse(replay["updated"])
            items, _ = aiworkspace.parse_tasks(root / "10 Projects" / "demo" / "TASKS.md")
            self.assertEqual(len(items), 1)

    def test_dev18_blank_profile_onboarding_repeat_setup_and_fresh_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            home_dir = temp / "home"
            xdg_dir = temp / "xdg"
            state_dir = temp / "state"
            drive_parent = temp / "drive-parent"
            projects_dir = temp / "projects"
            remote = temp / "remote-pilot"
            for folder in (home_dir, xdg_dir, state_dir, drive_parent, projects_dir, remote):
                folder.mkdir()

            subprocess.run(["git", "init", str(remote)], check=True, capture_output=True)
            (remote / "README.md").write_text("# Pilot\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(remote), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(remote), "-c", "user.name=Onboarding",
                 "-c", "user.email=onboarding@example.invalid", "commit", "-m", "Initial"],
                check=True, capture_output=True,
            )

            repo_url = "https://github.com/example/pilot"
            workspace = drive_parent / "AIWorkspace"
            checkout = projects_dir / "demo"
            env = dict(
                os.environ,
                HOME=str(home_dir),
                XDG_CONFIG_HOME=str(xdg_dir),
                AIWORKSPACE_STATE_HOME=str(state_dir),
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                GIT_CONFIG_VALUE_0=repo_url,
            )

            def call(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            self.assertEqual(
                call("doctor", "--workspace-parent", drive_parent, "--require-git",
                     "--discover-drive", "--drive-search-root", drive_parent).returncode,
                0,
            )
            self.assertEqual(call("setup", workspace, "demo", "--github", repo_url, "--checkout", checkout).returncode, 0)
            self.assertEqual(call("check", workspace).returncode, 0)
            self.assertEqual(Path(call("checkout-path", workspace, "demo").stdout.strip()), checkout.resolve())

            marker = "ONBOARD-20261209-OK"
            self.assertEqual(
                call("handoff", workspace, "demo",
                     "--result", f"Blank-profile onboarding marker {marker} verified.",
                     "--evidence", "doctor, setup, check, and checkout-path passed",
                     "--next-action", "Reopen this handoff in a fresh process after rerunning setup.",
                     "--date", "2026-12-09").returncode,
                0,
            )

            # Repeat setup preserves handoff edits and reuses checkout
            setup2 = call("setup", workspace, "demo", "--github", repo_url, "--checkout", checkout)
            self.assertEqual(setup2.returncode, 0, setup2.stderr)
            self.assertIn("Existing checkout verified", setup2.stdout)

            # Reopen in a fresh second process
            reopened = json.loads(call("start", workspace, "demo", "--json").stdout)
            self.assertIn(marker, reopened["handoff"]["Last verified result"])
            self.assertEqual(reopened["checkout"]["status"], "verified")


if __name__ == "__main__":
    unittest.main()
