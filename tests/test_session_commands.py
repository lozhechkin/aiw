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


class SessionCommandsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args, input_text=None):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            input=input_text,
            capture_output=True, text=True, env=self.env,
        )

    def test_start_project_resolution_and_read_only_briefing(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        # Empty workspace fails cleanly
        no_proj = self.call("start", self.root)
        self.assertEqual(no_proj.returncode, 1)
        self.assertIn("no projects", no_proj.stderr)

        # Sole project resolves automatically
        self.assertEqual(self.call("new", self.root, "alpha").returncode, 0)
        sole = self.call("start", self.root, "--json")
        self.assertEqual(sole.returncode, 0, sole.stderr)
        sole_data = json.loads(sole.stdout)
        self.assertEqual(sole_data["project"], "alpha")
        self.assertIn("outcome this project exists to deliver", sole_data["goal"])

        # Two projects without ACTIVE_PROJECT requires explicit slug or select
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        ambiguous = self.call("start", self.root)
        self.assertEqual(ambiguous.returncode, 1)
        self.assertIn("alpha, beta", ambiguous.stderr)

        # Selecting beta makes start default to beta; explicit slug still works
        self.assertEqual(self.call("select", self.root, "beta").returncode, 0)
        active_res = self.call("start", self.root, "--json")
        self.assertEqual(active_res.returncode, 0, active_res.stderr)
        self.assertEqual(json.loads(active_res.stdout)["project"], "beta")
        self.assertTrue(json.loads(active_res.stdout)["active"])

        explicit_res = self.call("start", self.root, "alpha")
        self.assertEqual(explicit_res.returncode, 0, explicit_res.stderr)
        self.assertIn("Project: alpha", explicit_res.stdout)
        self.assertEqual(self.call("check", self.root).returncode, 0)

    def test_note_creation_idempotency_conflict_and_validation(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)

        # Create note via --stdin linked to demo
        first = self.call(
            "note", self.root, "meeting-notes",
            "--title", "Design alignment",
            "--stdin",
            "--project", "demo",
            "--date", "2026-12-09",
            "--json",
            input_text="Paragraph 1.\n\nParagraph 2 with\ttab.\n",
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        first_data = json.loads(first.stdout)
        self.assertTrue(first_data["updated"])
        note_path = Path(first_data["path"])
        self.assertEqual(note_path, self.root / "00 Inbox" / "2026-12-09-meeting-notes.md")
        saved = note_path.read_text(encoding="utf-8")
        self.assertIn("# Design alignment\n", saved)
        self.assertIn("- Project: demo\n", saved)
        self.assertIn("Paragraph 2 with\ttab.\n", saved)

        # Identical repeat is idempotent
        repeat = self.call(
            "note", self.root, "meeting-notes",
            "--title", "Design alignment",
            "--body", "Paragraph 1.\n\nParagraph 2 with\ttab.",
            "--project", "demo",
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(repeat.returncode, 0, repeat.stderr)
        self.assertFalse(json.loads(repeat.stdout)["updated"])

        # Different content for same date+slug fails without overwriting
        conflict = self.call(
            "note", self.root, "meeting-notes",
            "--title", "Design alignment",
            "--body", "Different text",
            "--project", "demo",
            "--date", "2026-12-09",
        )
        self.assertEqual(conflict.returncode, 1)
        self.assertIn("different content", conflict.stderr)
        self.assertEqual(note_path.read_text(encoding="utf-8"), saved)

        # Guard checks: mutually exclusive flags, unknown project, Unicode line breaks in title / body
        self.assertEqual(
            self.call("note", self.root, "bad", "--title", "T", "--body", "B", "--stdin").returncode,
            1,
        )
        self.assertEqual(
            self.call("note", self.root, "bad", "--title", "T", "--body", "B", "--project", "missing").returncode,
            1,
        )
        for bad_sep in ("\n", "\x85", "\u2028", "\u2029", "\x9f", "\ud800"):
            with self.subTest(title_sep=repr(bad_sep)):
                with self.assertRaises(ValueError):
                    aiworkspace.create_note(self.root, "bad", f"Line1{bad_sep}Line2", "Body")
        for bad_body in ("\x00", "\u2028", "\u2029", "\ud800"):
            with self.subTest(body_sep=repr(bad_body)):
                with self.assertRaises(ValueError):
                    aiworkspace.create_note(self.root, "bad", "Clean Title", f"Body{bad_body}text")

    def test_handoff_archives_prior_preserves_on_failure_and_validates_unicode(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        handoff_file = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        archive_dir = self.root / "90 Archive" / "demo"

        # Reject Unicode line separators in any single-line field before writing
        initial_bytes = handoff_file.read_bytes()
        for sep in ("\n", "\x85", "\u2028", "\u2029", "\x9f", "\ud800"):
            with self.subTest(sep=repr(sep)):
                with self.assertRaises(ValueError):
                    aiworkspace.record_handoff(
                        self.root, "demo",
                        result=f"Done{sep}Injected",
                        evidence="tests",
                        next_action="Next",
                    )
        self.assertEqual(handoff_file.read_bytes(), initial_bytes)

        # Record milestone A (sole project auto-resolved)
        res_a = self.call(
            "handoff", self.root,
            "--result", "Completed milestone A.",
            "--evidence", "python3 -m unittest (41/41)",
            "--decision", "Keep handoffs canonical.",
            "--blocker", "None.",
            "--next-action", "Start milestone B.",
            "--date", "2026-12-08",
            "--json",
        )
        self.assertEqual(res_a.returncode, 0, res_a.stderr)
        data_a = json.loads(res_a.stdout)
        self.assertTrue(data_a["updated"])
        self.assertIsNone(data_a["archivedHandoff"])
        handoff_a = handoff_file.read_text(encoding="utf-8")

        # Repeat milestone A without --date is idempotent (preserves prior date and creates no archive)
        repeat_a = self.call(
            "handoff", self.root,
            "--result", "Completed milestone A.",
            "--evidence", "python3 -m unittest (41/41)",
            "--decision", "Keep handoffs canonical.",
            "--blocker", "None.",
            "--next-action", "Start milestone B.",
            "--json",
        )
        self.assertEqual(repeat_a.returncode, 0, repeat_a.stderr)
        self.assertFalse(json.loads(repeat_a.stdout)["updated"])
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_a)

        # Archive failure leaves milestone A completely intact
        archive_dir.write_text("blocker", encoding="utf-8")
        fail_b = self.call(
            "handoff", self.root, "demo",
            "--result", "Completed milestone B.",
            "--evidence", "PR #99",
            "--next-action", "Verify release.",
            "--date", "2026-12-09",
        )
        self.assertEqual(fail_b.returncode, 1)
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_a)
        archive_dir.unlink()

        # Milestone B archives milestone A and updates HANDOFF.md
        res_b = self.call(
            "handoff", self.root, "demo",
            "--result", "Completed milestone B.",
            "--evidence", "PR #99",
            "--next-action", "Verify release.",
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(res_b.returncode, 0, res_b.stderr)
        data_b = json.loads(res_b.stdout)
        self.assertTrue(data_b["updated"])
        self.assertEqual(Path(data_b["archivedHandoff"]).read_text(encoding="utf-8"), handoff_a)

        # start reads back milestone B cleanly
        briefing = json.loads(self.call("start", self.root, "--json").stdout)
        self.assertEqual(briefing["handoff"]["Last verified result"], "Completed milestone B.")
        self.assertEqual(briefing["handoff"]["Next action"], "Verify release.")


if __name__ == "__main__":
    unittest.main()
