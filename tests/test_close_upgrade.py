import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aiworkspace

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class CloseAndUpgradeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True, text=True, env=self.env,
        )

    def test_close_updates_task_preserves_crlf_archives_handoff_and_is_idempotent(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        project = self.root / "10 Projects" / "demo"
        tasks_file = project / "TASKS.md"
        handoff_file = project / "HANDOFF.md"
        archive_dir = self.root / "90 Archive" / "demo"

        # Seed TASKS.md with CRLF line endings and an in-progress task
        crlf_tasks = (
            "# Tasks\r\n\r\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\r\n"
            "| --- | --- | --- | --- | --- |\r\n"
            "| Ship close CLI | Owner | Pending | In Progress | Finish tests |\r\n"
        )
        with tasks_file.open("w", encoding="utf-8", newline="") as handle:
            handle.write(crlf_tasks)

        # Reject task sub-flags without --task and Unicode line separators before mutating files
        self.assertEqual(
            self.call(
                "close", self.root, "demo",
                "--result", "Done", "--evidence", "tests", "--next-action", "Next",
                "--task-status", "Done",
            ).returncode,
            1,
        )
        for sep in ("\n", "\x85", "\u2028", "\u2029", "\x9f", "\ud800"):
            with self.subTest(sep=repr(sep)):
                with self.assertRaises(ValueError):
                    aiworkspace.close_session(
                        self.root, "demo",
                        result=f"Done{sep}Injected",
                        evidence="tests",
                        next_action="Next",
                    )

        # First close updates the existing task (preserving CRLF) and writes HANDOFF.md
        close1 = self.call(
            "close", self.root,
            "--result", "Shipped close command.",
            "--evidence", "tests/test_close_upgrade.py",
            "--decision", "Validate task and archive before mutating.",
            "--next-action", "Open PR for coordinator review.",
            "--task", "Ship close CLI",
            "--task-status", "Done",
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(close1.returncode, 0, close1.stderr)
        data1 = json.loads(close1.stdout)
        self.assertTrue(data1["updated"])
        self.assertTrue(data1["taskUpdated"])
        self.assertTrue(data1["handoffUpdated"])
        self.assertIsNone(data1["archivedHandoff"])

        # Verify CRLF preserved in TASKS.md and row updated with original owner preserved
        raw_tasks = tasks_file.read_bytes()
        self.assertIn(b"\r\n", raw_tasks)
        self.assertNotIn(b"\n", raw_tasks.replace(b"\r\n", b""))
        items, counts = aiworkspace.parse_tasks(tasks_file)
        self.assertEqual(counts["done"], 1)
        self.assertEqual(items[0]["owner"], "Owner")
        self.assertEqual(items[0]["status"], "Done")

        # Idempotent repeat produces zero writes and zero extra archive
        after_first = (tasks_file.read_bytes(), handoff_file.read_bytes())
        close2 = self.call(
            "close", self.root,
            "--result", "Shipped close command.",
            "--evidence", "tests/test_close_upgrade.py",
            "--decision", "Validate task and archive before mutating.",
            "--next-action", "Open PR for coordinator review.",
            "--task", "Ship close CLI",
            "--task-status", "Done",
            "--json",
        )
        self.assertEqual(close2.returncode, 0, close2.stderr)
        data2 = json.loads(close2.stdout)
        self.assertFalse(data2["updated"])
        self.assertFalse(data2["taskUpdated"])
        self.assertFalse(data2["handoffUpdated"])
        self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), after_first)

        # Archive failure on next close leaves BOTH TASKS.md and HANDOFF.md completely intact
        archive_dir.write_text("blocker", encoding="utf-8")
        fail_close = self.call(
            "close", self.root, "demo",
            "--result", "Added follow-up task.",
            "--evidence", "CI",
            "--next-action", "Merge",
            "--task", "Follow-up item",
            "--date", "2026-12-09",
        )
        self.assertEqual(fail_close.returncode, 1)
        self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), after_first)
        archive_dir.unlink()

        # Next close adds new task row and archives previous HANDOFF.md
        close3 = self.call(
            "close", self.root, "demo",
            "--result", "Added follow-up task.",
            "--evidence", "CI",
            "--next-action", "Merge",
            "--task", "Follow-up item",
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(close3.returncode, 0, close3.stderr)
        data3 = json.loads(close3.stdout)
        self.assertTrue(data3["updated"])
        self.assertTrue(data3["taskUpdated"])
        self.assertEqual(Path(data3["archivedHandoff"]).read_bytes(), after_first[1])
        self.assertEqual(len(aiworkspace.parse_tasks(tasks_file)[0]), 2)

    def test_close_and_upgrade_preserve_exact_archived_bytes(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        previous = b"# Custom\r\n\r\nEnd with CR\r"
        project = self.root / "10 Projects" / "demo"
        (project / "HANDOFF.md").write_bytes(previous)
        closed = aiworkspace.close_session(self.root, "demo", "Done", "tests", "Next")
        self.assertEqual(Path(closed["archivedHandoff"]).read_bytes(), previous)

        (self.root / "AGENTS.md").write_bytes(previous)
        first_backup = self.root / "90 Archive" / "AGENTS-2026-12-09.md"
        first_backup.write_bytes(previous.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        aiworkspace.upgrade_workspace(self.root, update_agents=True, date_str="2026-12-09")
        self.assertEqual(first_backup.with_name("AGENTS-2026-12-09-2.md").read_bytes(), previous)

        # archive-handoff and handoff preserve exact CRLF bytes and deduplicate with close
        crlf_handoff = (
            b"# Latest handoff\r\n\r\n"
            b"- Date: 2026-12-08\r\n"
            b"- Last verified result: Verified CRLF handoff.\r\n"
            b"- Evidence: local check\r\n"
            b"- Decisions: Preserve exact bytes.\r\n"
            b"- Open questions or blockers: None.\r\n"
            b"- Next action: Archive once.\r\n"
        )
        (project / "HANDOFF.md").write_bytes(crlf_handoff)
        arch_res = self.call("archive-handoff", self.root, "demo")
        self.assertEqual(arch_res.returncode, 0, arch_res.stderr)
        archived_once = self.root / "90 Archive" / "demo" / "HANDOFF-2026-12-08.md"
        self.assertEqual(archived_once.read_bytes(), crlf_handoff)
        recorded = aiworkspace.record_handoff(
            self.root, "demo",
            result="Updated after CRLF archive.",
            evidence="tests",
            next_action="Verify single archive.",
            date_str="2026-12-09",
        )
        self.assertEqual(Path(recorded["archivedHandoff"]), archived_once)
        self.assertFalse((self.root / "90 Archive" / "demo" / "HANDOFF-2026-12-08-2.md").exists())

    def test_upgrade_dry_run_legacy_workspace_and_agents_backup(self):
        repo_url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "alpha", "--github", repo_url).returncode, 0)
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)

        # Simulate a legacy v0.1/v0.2 workspace: remove project.json and customize AGENTS.md
        (self.root / "10 Projects" / "alpha" / "project.json").unlink()
        (self.root / "10 Projects" / "beta" / "project.json").unlink()
        custom_agents = "# Legacy custom AGENTS\n\nKeep my local note.\n"
        (self.root / "AGENTS.md").write_text(custom_agents, encoding="utf-8")

        # Dry run reports all planned actions without modifying any file
        dry = self.call(
            "upgrade", self.root,
            "--dry-run", "--claude-md", "--update-agents", "--date", "2026-12-09", "--json",
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        dry_data = json.loads(dry.stdout)
        self.assertTrue(dry_data["dryRun"])
        self.assertFalse(dry_data["updated"])
        planned_actions = [step["action"] for step in dry_data["plannedActions"]]
        self.assertEqual(
            planned_actions,
            ["create-project-json", "create-project-json", "create-claude-md", "backup-agents-md", "update-agents-md"],
        )
        self.assertFalse((self.root / "10 Projects" / "alpha" / "project.json").exists())
        self.assertFalse((self.root / "CLAUDE.md").exists())
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), custom_agents)

        # Upgrade without --update-agents creates project.json + CLAUDE.md and preserves custom AGENTS.md
        up1 = self.call("upgrade", self.root, "--claude-md", "--json")
        self.assertEqual(up1.returncode, 0, up1.stderr)
        up1_data = json.loads(up1.stdout)
        self.assertTrue(up1_data["updated"])
        self.assertEqual(
            json.loads((self.root / "10 Projects" / "alpha" / "project.json").read_text(encoding="utf-8"))["repository"],
            repo_url,
        )
        self.assertIsNone(
            json.loads((self.root / "10 Projects" / "beta" / "project.json").read_text(encoding="utf-8"))["repository"]
        )
        self.assertTrue((self.root / "CLAUDE.md").is_file())
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), custom_agents)

        # Edit CLAUDE.md and run --update-agents: CLAUDE.md stays intact, AGENTS.md is backed up then updated
        (self.root / "CLAUDE.md").write_text("# Custom CLAUDE\n", encoding="utf-8")
        up2 = self.call("upgrade", self.root, "--claude-md", "--update-agents", "--date", "2026-12-09", "--json")
        self.assertEqual(up2.returncode, 0, up2.stderr)
        up2_data = json.loads(up2.stdout)
        self.assertTrue(up2_data["updated"])
        backup_file = self.root / "90 Archive" / "AGENTS-2026-12-09.md"
        self.assertEqual(backup_file.read_text(encoding="utf-8"), custom_agents)
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), aiworkspace.template("AGENTS.md"))
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "# Custom CLAUDE\n")
        self.assertEqual(self.call("check", self.root).returncode, 0)

        # Repeat upgrade is a complete no-op
        up3 = self.call("upgrade", self.root, "--claude-md", "--update-agents", "--date", "2026-12-09", "--json")
        self.assertEqual(up3.returncode, 0, up3.stderr)
        up3_data = json.loads(up3.stdout)
        self.assertFalse(up3_data["updated"])
        self.assertEqual(up3_data["plannedActions"], [])


if __name__ == "__main__":
    unittest.main()
