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


class TaskCliTests(unittest.TestCase):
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

    def test_task_add_and_update_with_pipes_notes_fences_and_idempotency(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        tasks_file = self.root / "10 Projects" / "demo" / "TASKS.md"

        # Add a fenced example table AND a trailing Notes table that must stay completely untouched
        extra_sections = (
            "\n```markdown\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Ship A \\| B | ExampleOwner | Example | Open | Do not touch |\n"
            "```\n\n"
            "## Notes\n\n"
            "| Topic | Owner | Reference | Status | Follow-up |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Ship A \\| B | Team | Doc | Open | Keep intact |\n"
        )
        tasks_file.write_text(tasks_file.read_text(encoding="utf-8") + extra_sections, encoding="utf-8")

        # 1. Add task containing literal pipe and escaped backslash-pipe
        task_name = "Ship A | B"
        evidence_v1 = r"tests/test_tasks_cli.py \| log"
        add1 = self.call(
            "task-add", self.root, "demo",
            "--task", task_name,
            "--owner", "AIWA",
            "--evidence", evidence_v1,
            "--status", "In Progress",
            "--next-action", "Verify preview | prod",
            "--json",
        )
        self.assertEqual(add1.returncode, 0, add1.stderr)
        self.assertTrue(json.loads(add1.stdout)["updated"])

        # Round-trip via parse_tasks and summary --json
        items, counts = aiworkspace.parse_tasks(tasks_file)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0], {
            "task": task_name,
            "owner": "AIWA",
            "evidence": evidence_v1,
            "status": "In Progress",
            "nextAction": "Verify preview | prod",
        })
        self.assertEqual(counts["in_progress"], 1)

        # 2. Idempotent repeat of task-add creates no duplicate and returns updated=False
        before_repeat = tasks_file.read_bytes()
        add2 = self.call(
            "task-add", self.root, "demo",
            "--task", task_name,
            "--owner", "AIWA",
            "--evidence", evidence_v1,
            "--status", "In Progress",
            "--next-action", "Verify preview | prod",
            "--json",
        )
        self.assertEqual(add2.returncode, 0, add2.stderr)
        self.assertFalse(json.loads(add2.stdout)["updated"])
        self.assertEqual(tasks_file.read_bytes(), before_repeat)

        # 3. Conflicting task-add for same task name fails without modifying TASKS.md
        add_conflict = self.call(
            "task-add", self.root, "demo",
            "--task", task_name,
            "--owner", "AIWA",
            "--evidence", "Different",
            "--status", "Done",
            "--next-action", "None",
        )
        self.assertEqual(add_conflict.returncode, 1)
        self.assertIn("task-update", add_conflict.stderr)
        self.assertEqual(tasks_file.read_bytes(), before_repeat)

        # 4. task-update updates ONLY the real task row and leaves fenced/Notes tables untouched
        upd1 = self.call(
            "task-update", self.root, "demo",
            "--task", task_name,
            "--status", "Done",
            "--evidence", "CI green | 44 tests",
            "--next-action", "Await coordinator review",
            "--json",
        )
        self.assertEqual(upd1.returncode, 0, upd1.stderr)
        self.assertTrue(json.loads(upd1.stdout)["updated"])

        items_after, counts_after = aiworkspace.parse_tasks(tasks_file)
        self.assertEqual(len(items_after), 1)
        self.assertEqual(items_after[0]["status"], "Done")
        self.assertEqual(items_after[0]["evidence"], "CI green | 44 tests")
        self.assertEqual(items_after[0]["nextAction"], "Await coordinator review")
        self.assertEqual(counts_after["done"], 1)
        self.assertEqual(counts_after["in_progress"], 0)
        raw_after = tasks_file.read_text(encoding="utf-8")
        self.assertIn("| Ship A \\| B | ExampleOwner | Example | Open | Do not touch |", raw_after)
        self.assertIn("| Ship A \\| B | Team | Doc | Open | Keep intact |", raw_after)

        # 5. Repeat identical task-update is idempotent (updated=False)
        after_update_bytes = tasks_file.read_bytes()
        upd2 = self.call(
            "task-update", self.root, "demo",
            "--task", task_name,
            "--status", "Done",
            "--json",
        )
        self.assertEqual(upd2.returncode, 0, upd2.stderr)
        self.assertFalse(json.loads(upd2.stdout)["updated"])
        self.assertEqual(tasks_file.read_bytes(), after_update_bytes)

    def test_changes_preserve_existing_line_endings_and_unrelated_bytes(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        path = self.root / "10 Projects" / "demo" / "TASKS.md"
        template = path.read_bytes().rstrip(b"\r\n").replace(b"\n", b"\r\n")
        for suffix in (b"", b"\r\n\r\n## Notes\nKeep this exact"):
            with self.subTest(suffix=suffix):
                path.write_bytes(template + suffix)
                aiworkspace.task_add(self.root, "demo", "Check", "Owner", "File", "Next")
                row = b"| Check | Owner | File | Open | Next |"
                self.assertEqual(path.read_bytes(), template + b"\r\n" + row + suffix)
                aiworkspace.task_update(self.root, "demo", "Check", status="Done")
                self.assertEqual(path.read_bytes(), template + b"\r\n" + row.replace(b"Open", b"Done") + suffix)

    def test_task_validation_guards_and_duplicate_protection(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        tasks_file = self.root / "10 Projects" / "demo" / "TASKS.md"
        initial = tasks_file.read_bytes()

        # Reject Unicode line separators in any field before writing
        for sep in ("\n", "\x85", "\u2028", "\u2029", "\x9f", "\ud800"):
            with self.subTest(sep=repr(sep)):
                with self.assertRaises(ValueError):
                    aiworkspace.task_add(
                        self.root, "demo",
                        task=f"Task{sep}Injected",
                        owner="Owner",
                        evidence="Ev",
                        next_action="Next",
                    )
        self.assertEqual(tasks_file.read_bytes(), initial)

        # Reject placeholder Example row
        self.assertEqual(
            self.call(
                "task-add", self.root, "demo",
                "--task", "Example",
                "--owner", "Owner",
                "--evidence", "One verified result file",
                "--status", "Open",
                "--next-action", "Define first task",
            ).returncode,
            1,
        )

        # Reject task-update with no update flags or unknown task
        self.assertEqual(self.call("task-update", self.root, "demo", "--task", "Missing").returncode, 1)
        self.assertEqual(
            self.call("task-update", self.root, "demo", "--task", "Missing", "--status", "Done").returncode,
            1,
        )

        # Reject ambiguous duplicate rows in TASKS.md without modifying file
        tasks_file.write_text(
            tasks_file.read_text(encoding="utf-8")
            + "| Dup task | A | Ev1 | Open | Next1 |\n"
            + "| Dup task | B | Ev2 | Open | Next2 |\n",
            encoding="utf-8",
        )
        dup_bytes = tasks_file.read_bytes()
        dup_upd = self.call("task-update", self.root, "demo", "--task", "Dup task", "--status", "Done")
        self.assertEqual(dup_upd.returncode, 1)
        self.assertIn("Multiple rows match", dup_upd.stderr)
        self.assertEqual(tasks_file.read_bytes(), dup_bytes)


if __name__ == "__main__":
    unittest.main()
