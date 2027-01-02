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

    def test_task_list_filters_lines_duplicates_and_corrupted_table_guard(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        tasks_file = self.root / "10 Projects" / "demo" / "TASKS.md"

        # Fresh project ignores placeholder Example row
        empty_res = self.call("task-list", self.root, "demo", "--json")
        self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
        empty_data = json.loads(empty_res.stdout)
        self.assertEqual(empty_data["totalCount"], 0)
        self.assertEqual(empty_data["matchedCount"], 0)
        self.assertEqual(empty_data["items"], [])
        self.assertIn("- None.", self.call("task-list", self.root, "demo").stdout)

        # Prepend a fenced table to verify 1-based line numbers match real lines
        prefix = (
            "```markdown\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Fake fenced task | Nobody | None | Open | Ignore |\n"
            "```\n\n"
        )
        tasks_file.write_text(prefix + tasks_file.read_text(encoding="utf-8"), encoding="utf-8")

        self.assertEqual(
            self.call(
                "task-add", self.root, "demo",
                "--task", "Build release manifest",
                "--owner", "AIWA (Dev)",
                "--evidence", "release_dist.py",
                "--status", "In Progress",
                "--next-action", "Run unit tests",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "task-add", self.root, "demo",
                "--task", "Review schema docs",
                "--owner", "Coordinator",
                "--evidence", "docs/SCHEMAS-V1.md",
                "--status", "In-Review",
                "--next-action", "Approve PR #88",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "task-add", self.root, "demo",
                "--task", "Bootstrap workspace",
                "--owner", "AIWA (Dev)",
                "--evidence", "check passed",
                "--status", "Done",
                "--next-action", "Completed",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "task-add", self.root, "demo",
                "--task", "Triage external pilot",
                "--owner", "Owner",
                "--evidence", "Pending account",
                "--status", "Blocked",
                "--next-action", "Provision test repo",
            ).returncode,
            0,
        )

        # Verify 1-based line numbers match disk lines
        all_res = json.loads(self.call("task-list", self.root, "demo", "--json").stdout)
        self.assertEqual(all_res["totalCount"], 4)
        self.assertEqual(
            all_res["counts"],
            {"open": 0, "in_progress": 1, "in_review": 1, "done": 1, "other": 1},
        )
        disk_lines = tasks_file.read_text(encoding="utf-8").splitlines()
        for entry in all_res["items"]:
            self.assertIn(entry["task"], disk_lines[entry["line"] - 1])

        # Filter by repeatable --status (hyphen/case normalized)
        active_review = json.loads(
            self.call(
                "task-list", self.root, "demo",
                "--status", "in-progress",
                "--status", "IN_REVIEW",
                "--json",
            ).stdout
        )
        self.assertEqual(active_review["matchedCount"], 2)
        self.assertEqual(
            [item["task"] for item in active_review["items"]],
            ["Build release manifest", "Review schema docs"],
        )

        # Filter by --open-only + --owner + --query
        filtered = json.loads(
            self.call(
                "task-list", self.root, "demo",
                "--open-only",
                "--owner", "aiwa",
                "--query", "release_dist",
                "--json",
            ).stdout
        )
        self.assertEqual(filtered["matchedCount"], 1)
        self.assertEqual(filtered["items"][0]["task"], "Build release manifest")

        # Mutually exclusive --open-only and --status, and invalid --status bucket
        both = self.call("task-list", self.root, "demo", "--open-only", "--status", "open")
        self.assertEqual(both.returncode, 1)
        self.assertIn("not both", both.stderr)

        bad_status = self.call("task-list", self.root, "demo", "--status", "unknown_bucket")
        self.assertEqual(bad_status.returncode, 1)
        self.assertIn("Invalid --status filter", bad_status.stderr)

        # Duplicate task detection in JSON and human text output
        tasks_file.write_text(
            tasks_file.read_text(encoding="utf-8")
            + "| Build release manifest | Other | Extra | Open | Deduplicate |\n",
            encoding="utf-8",
        )
        dup_json = json.loads(self.call("task-list", self.root, "demo", "--json").stdout)
        self.assertEqual(dup_json["duplicateTasks"], ["Build release manifest"])
        dup_text = self.call("task-list", self.root, "demo").stdout
        self.assertIn("Warning: duplicate task row(s): Build release manifest", dup_text)

        # Corrupted TASKS.md without a valid 5-column task table fails across task-list, task-add, and task-update
        tasks_file.write_text("# Tasks\n\nNo valid table here.\n", encoding="utf-8")
        for cmd in (
            ("task-list", self.root, "demo"),
            ("task-add", self.root, "demo", "--task", "Any", "--owner", "AIWA", "--evidence", "ev", "--next-action", "next"),
            ("task-update", self.root, "demo", "--task", "Any", "--status", "Done"),
        ):
            failed = self.call(*cmd)
            self.assertEqual(failed.returncode, 1)
            self.assertIn("valid task table", failed.stderr)

    def test_active_and_sole_project_resolution_for_task_commands(self):
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)

        # Sole project resolves automatically without slug
        self.assertEqual(
            self.call(
                "task-add", self.root,
                "--task", "Alpha sole task",
                "--owner", "AIWA",
                "--evidence", "sole-check",
                "--next-action", "Verify update",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "task-update", self.root,
                "--task", "Alpha sole task",
                "--status", "In Progress",
            ).returncode,
            0,
        )
        sole_list = json.loads(self.call("task-list", self.root, "--json").stdout)
        self.assertEqual(sole_list["project"], "alpha")
        self.assertEqual(sole_list["items"][0]["status"], "In Progress")

        # Add second project without ACTIVE_PROJECT -> omitted slug fails cleanly without mutating
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        alpha_bytes = (self.root / "10 Projects" / "alpha" / "TASKS.md").read_bytes()
        beta_bytes = (self.root / "10 Projects" / "beta" / "TASKS.md").read_bytes()

        ambiguous = self.call("task-list", self.root)
        self.assertEqual(ambiguous.returncode, 1)
        self.assertIn("Multiple projects exist", ambiguous.stderr)
        ambiguous_add = self.call(
            "task-add", self.root,
            "--task", "Ambiguous",
            "--owner", "AIWA",
            "--evidence", "ev",
            "--next-action", "next",
        )
        self.assertEqual(ambiguous_add.returncode, 1)
        self.assertEqual((self.root / "10 Projects" / "alpha" / "TASKS.md").read_bytes(), alpha_bytes)
        self.assertEqual((self.root / "10 Projects" / "beta" / "TASKS.md").read_bytes(), beta_bytes)

        # Selecting beta routes omitted-slug task commands to beta while preserving alpha byte-for-byte
        self.assertEqual(self.call("select", self.root, "beta").returncode, 0)
        self.assertEqual(
            self.call(
                "task-add", self.root,
                "--task", "Beta active task",
                "--owner", "Owner",
                "--evidence", "selected",
                "--next-action", "Ship beta",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "task-update", self.root,
                "--task", "Beta active task",
                "--status", "Done",
            ).returncode,
            0,
        )
        beta_list = json.loads(self.call("task-list", self.root, "--json").stdout)
        self.assertEqual(beta_list["project"], "beta")
        self.assertEqual(beta_list["items"][0]["task"], "Beta active task")
        self.assertEqual(beta_list["items"][0]["statusBucket"], "done")
        self.assertEqual((self.root / "10 Projects" / "alpha" / "TASKS.md").read_bytes(), alpha_bytes)

    def test_task_list_shareable_redacts_paths_credentials_and_prevents_query_oracle(self):
        self.assertEqual(self.call("setup", self.root, "public-proj").returncode, 0)
        self.assertEqual(self.call("new", self.root, "unrelated").returncode, 0)

        self.assertEqual(
            self.call(
                "task-add", self.root, "public-proj",
                "--task", "Verify local build at /opt/private-host/build",
                "--owner", "Owner (~/.ssh/id_ed25519)",
                "--evidence", "https://token:supersecret@example.com/ci/1",
                "--status", "In Progress",
                "--next-action", "Ship clean summary",
            ).returncode,
            0,
        )

        self.assertEqual(
            self.call(
                "task-add", self.root, "public-proj",
                "--task", "Verify second local build at /srv/other-host/out",
                "--owner", "AIWA",
                "--evidence", "https://github.com/example/repo/pull/1",
                "--status", "Open",
                "--next-action", "Await review",
            ).returncode,
            0,
        )

        # Corrupt unrelated sibling project's DEPLOY.json to verify --shareable isolates to selected project
        (self.root / "10 Projects" / "unrelated" / "DEPLOY.json").write_text("{bad json", encoding="utf-8")
        self.assertEqual(self.call("task-list", self.root, "public-proj").returncode, 1)

        res = self.call("task-list", self.root, "public-proj", "--shareable", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["shareable"])
        self.assertEqual(data["tasksFile"], "10 Projects/public-proj/TASKS.md")
        self.assertEqual(data["duplicateTasks"], [])
        self.assertNotIn(str(self.root), res.stdout)
        self.assertNotIn("private-host", res.stdout)
        self.assertNotIn("other-host", res.stdout)
        self.assertNotIn("supersecret", res.stdout)
        self.assertNotIn("id_ed25519", res.stdout)
        self.assertEqual(data["items"][0]["task"], "[local reference omitted]")
        self.assertEqual(data["items"][0]["owner"], "[local reference omitted]")
        self.assertEqual(data["items"][0]["evidence"], "[credentialed URL omitted]")
        self.assertEqual(data["items"][0]["nextAction"], "Ship clean summary")

        # Query/owner filters in --shareable mode match unredacted fields only (no oracle or banner match)
        clean_match = self.call(
            "task-list", self.root, "public-proj",
            "--shareable", "--query", "Ship clean", "--json",
        )
        self.assertEqual(json.loads(clean_match.stdout)["matchedCount"], 1)

        banner_probe = self.call(
            "task-list", self.root, "public-proj",
            "--shareable", "--query", "local reference omitted", "--json",
        )
        self.assertEqual(json.loads(banner_probe.stdout)["matchedCount"], 0)
        probe_path = self.call(
            "task-list", self.root, "public-proj",
            "--shareable", "--query", "/opt/private-host", "--json",
        )
        self.assertEqual(probe_path.returncode, 0, probe_path.stderr)
        probe_data = json.loads(probe_path.stdout)
        self.assertEqual(probe_data["matchedCount"], 0)
        self.assertEqual(probe_data["filters"]["query"], "[local reference omitted]")

        probe_secret = self.call(
            "task-list", self.root, "public-proj",
            "--shareable", "--query", "supersecret", "--json",
        )
        self.assertEqual(json.loads(probe_secret.stdout)["matchedCount"], 0)

        # Multiple distinct redacted duplicate rows collapse to a single redacted warning entry
        pub_tasks = self.root / "10 Projects" / "public-proj" / "TASKS.md"
        pub_tasks.write_text(
            pub_tasks.read_text(encoding="utf-8")
            + "| Verify local build at /opt/private-host/build | Other | Ev | Open | Dedupe 1 |\n"
            + "| Verify second local build at /srv/other-host/out | Other | Ev | Open | Dedupe 2 |\n",
            encoding="utf-8",
        )
        dup_shareable = json.loads(self.call("task-list", self.root, "public-proj", "--shareable", "--json").stdout)
        self.assertEqual(dup_shareable["duplicateTasks"], ["[local reference omitted]"])

        # Symlinked workspace alias is rejected in --shareable mode
        symlink_ws = self.temp / "ws-link"
        symlink_ws.symlink_to(self.root)
        sym_res = self.call("task-list", symlink_ws, "public-proj", "--shareable")
        self.assertEqual(sym_res.returncode, 1)
        self.assertIn("symlink", sym_res.stderr)



if __name__ == "__main__":
    unittest.main()
