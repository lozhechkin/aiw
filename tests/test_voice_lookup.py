import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace


REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "aiworkspace.py"


class VoiceLookupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.temp = Path(self._tmp.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def test_replay_checks_active_and_rotated_copies(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        args = ("voice-handoff", self.root, "demo", "--id", "VH-replay-123",
                "--decision", "Choose A", "--next-action", "Record decision")
        self.assertEqual(self.call(*args).returncode, 0)
        handoff = self.root / "10 Projects/demo/HANDOFF.md"
        archive = self.root / "90 Archive/demo/HANDOFF-2026-12-09.md"
        archive.parent.mkdir(exist_ok=True)
        original = handoff.read_text()
        archive.write_text(original)
        self.assertEqual(self.call(*args).returncode, 0)
        conflicting = original.replace("Decisions: Choose A", "Decisions: Choose B")
        self.assertNotEqual(conflicting, original)
        archive.write_text(conflicting)
        replay = self.call(*args)
        self.assertNotEqual(replay.returncode, 0)
        self.assertIn("Conflicting archived handoff", replay.stderr)
        self.assertEqual(handoff.read_text(), original)
        self.assertEqual(archive.read_text(), conflicting)

    def test_lookup_across_active_rotated_handoff_and_task_updates_is_portable(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)

        vh1 = "VH-20261209-a1b2c3d4"
        decision1 = "Keep verified voice summaries in Markdown; never commit raw audio."
        next1 = "Draft static deploy smoke check."
        vh2 = "VH-20261209-e5f60718"
        decision2 = "Approve preview check before production promote."
        next2 = "Run deploy-preview on staging bundle."

        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "demo",
                "--id",
                vh1,
                "--decision",
                decision1,
                "--next-action",
                next1,
                "--status",
                "Open",
                "--date",
                "2026-12-08",
            ).returncode,
            0,
        )

        # Active lookup (JSON and text) returns portable relative paths without host temp path
        active_res = self.call("voice-lookup", self.root, "--id", vh1, "--json")
        self.assertEqual(active_res.returncode, 0, active_res.stderr)
        active_data = json.loads(active_res.stdout)
        self.assertTrue(active_data["found"])
        self.assertEqual(active_data["project"], "demo")
        self.assertEqual(active_data["location"], "active")
        self.assertFalse(active_data["archived"])
        self.assertFalse(active_data["projectArchived"])
        self.assertEqual(active_data["date"], "2026-12-08")
        self.assertEqual(active_data["status"], "Open")
        self.assertEqual(active_data["decision"], decision1)
        self.assertEqual(active_data["nextAction"], next1)
        self.assertEqual(active_data["handoffNextAction"], next1)
        self.assertEqual(active_data["tasksFile"], "10 Projects/demo/TASKS.md")
        self.assertEqual(active_data["handoffFile"], "10 Projects/demo/HANDOFF.md")
        self.assertIsNone(active_data["archivedHandoff"])
        self.assertNotIn(str(self.temp), active_res.stdout)

        text_res = self.call("voice-lookup", self.root, "--id", vh1)
        self.assertEqual(text_res.returncode, 0, text_res.stderr)
        self.assertIn(f"Voice handoff {vh1} (demo, active):", text_res.stdout)
        self.assertNotIn(str(self.temp), text_res.stdout)

        # Second voice handoff rotates vh1 into 90 Archive/demo/HANDOFF-2026-12-08.md
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "demo",
                "--id",
                vh2,
                "--decision",
                decision2,
                "--next-action",
                next2,
                "--date",
                "2026-12-09",
            ).returncode,
            0,
        )

        # Progressing vh1 via task-update preserves lookup and distinguishes current vs recorded nextAction
        self.assertEqual(
            self.call(
                "task-update",
                self.root,
                "demo",
                "--task",
                f"Voice handoff `{vh1}`: {decision1}",
                "--status",
                "Done",
                "--next-action",
                "Completed in PR #42.",
            ).returncode,
            0,
        )

        rot_res = self.call("voice-lookup", self.root, "--id", vh1, "--json")
        self.assertEqual(rot_res.returncode, 0, rot_res.stderr)
        rot_data = json.loads(rot_res.stdout)
        self.assertTrue(rot_data["found"])
        self.assertEqual(rot_data["location"], "archived_handoff")
        self.assertTrue(rot_data["archived"])
        self.assertFalse(rot_data["projectArchived"])
        self.assertEqual(rot_data["status"], "Done")
        self.assertEqual(rot_data["decision"], decision1)
        self.assertEqual(rot_data["nextAction"], "Completed in PR #42.")
        self.assertEqual(rot_data["handoffNextAction"], next1)
        self.assertEqual(rot_data["tasksFile"], "10 Projects/demo/TASKS.md")
        self.assertEqual(rot_data["handoffFile"], "90 Archive/demo/HANDOFF-2026-12-08.md")
        self.assertEqual(rot_data["archivedHandoff"], "90 Archive/demo/HANDOFF-2026-12-08.md")

        rot_text = self.call("voice-lookup", self.root, "--id", vh1)
        self.assertEqual(rot_text.returncode, 0, rot_text.stderr)
        self.assertIn("- Next action: Completed in PR #42.", rot_text.stdout)
        self.assertIn(f"- Recorded next action: {next1}", rot_text.stdout)

    def test_lookup_and_replay_across_archived_projects_and_recreated_slugs(self):
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)
        # Non-slug operator folder in 90 Archive must not break workspace-wide voice-lookup
        (self.root / "90 Archive" / "Operator Notes").mkdir(parents=True)

        vh_rotated = "VH-20261208-11112222"
        vh_latest = "VH-20261209-33334444"
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "alpha",
                "--id",
                vh_rotated,
                "--decision",
                "First generation rotated decision.",
                "--next-action",
                "Rotate then archive project.",
                "--date",
                "2026-12-08",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "alpha",
                "--id",
                vh_latest,
                "--decision",
                "First generation final decision.",
                "--next-action",
                "Archive alpha cleanly.",
                "--date",
                "2026-12-09",
            ).returncode,
            0,
        )

        # Archive sole project -> 0 active projects remain in 10 Projects
        self.assertEqual(
            self.call("project-archive", self.root, "alpha", "--date", "2026-12-09").returncode,
            0,
        )
        self.assertEqual(self.call("check", self.root).returncode, 0)

        # Both rotated handoff and snapshot handoff remain discoverable with 0 active projects
        for session_id, expected_handoff in (
            (vh_rotated, "90 Archive/alpha/HANDOFF-2026-12-08.md"),
            (vh_latest, "90 Archive/alpha/project-2026-12-09/HANDOFF.md"),
        ):
            for extra_args in ((), ("alpha",), ("--project", "alpha")):
                res = self.call("voice-lookup", self.root, *extra_args, "--id", session_id, "--json")
                self.assertEqual(res.returncode, 0, res.stderr)
                payload = json.loads(res.stdout)
                self.assertTrue(payload["found"])
                self.assertEqual(payload["project"], "alpha")
                self.assertEqual(payload["location"], "archived_project")
                self.assertTrue(payload["archived"])
                self.assertTrue(payload["projectArchived"])
                self.assertEqual(payload["tasksFile"], "90 Archive/alpha/project-2026-12-09/TASKS.md")
                self.assertEqual(payload["handoffFile"], expected_handoff)

        # Recreate alpha and record a new generation handoff
        self.assertEqual(self.call("new", self.root, "alpha").returncode, 0)
        vh_gen2 = "VH-20261210-55556666"
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "alpha",
                "--id",
                vh_gen2,
                "--decision",
                "Second generation active decision.",
                "--next-action",
                "Keep active.",
                "--date",
                "2026-12-10",
            ).returncode,
            0,
        )

        # Exact stale replay of archived-project vh_rotated or vh_latest is a no-op and leaves new alpha untouched
        active_alpha = self.root / "10 Projects" / "alpha"
        before_replay = ((active_alpha / "TASKS.md").read_bytes(), (active_alpha / "HANDOFF.md").read_bytes())
        replay_ok = self.call(
            "voice-handoff",
            self.root,
            "alpha",
            "--id",
            vh_rotated,
            "--decision",
            "First generation rotated decision.",
            "--next-action",
            "Rotate then archive project.",
            "--date",
            "2026-12-08",
            "--json",
        )
        self.assertEqual(replay_ok.returncode, 0, replay_ok.stderr)
        self.assertFalse(json.loads(replay_ok.stdout)["updated"])
        self.assertEqual(
            ((active_alpha / "TASKS.md").read_bytes(), (active_alpha / "HANDOFF.md").read_bytes()),
            before_replay,
        )

        # Conflicting replay against archived project fails without touching active alpha
        replay_conflict = self.call(
            "voice-handoff",
            self.root,
            "alpha",
            "--id",
            vh_latest,
            "--decision",
            "Tampered decision.",
            "--next-action",
            "Archive alpha cleanly.",
            "--date",
            "2026-12-09",
        )
        self.assertEqual(replay_conflict.returncode, 1)
        self.assertIn("Conflicting archived project record", replay_conflict.stderr)
        self.assertEqual(
            ((active_alpha / "TASKS.md").read_bytes(), (active_alpha / "HANDOFF.md").read_bytes()),
            before_replay,
        )

        # Archive second generation on the same date -> project-2026-12-09-2, all 3 IDs still resolve cleanly
        self.assertEqual(
            self.call("project-archive", self.root, "alpha", "--date", "2026-12-09").returncode,
            0,
        )
        # Even with another active project selected in ACTIVE_PROJECT, unscoped lookup discovers archived alpha
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        self.assertEqual(self.call("select", self.root, "beta").returncode, 0)
        gen2_lookup = json.loads(
            self.call("voice-lookup", self.root, "--id", vh_gen2, "--json").stdout
        )
        self.assertTrue(gen2_lookup["found"])
        self.assertEqual(gen2_lookup["project"], "alpha")
        self.assertEqual(gen2_lookup["tasksFile"], "90 Archive/alpha/project-2026-12-09-2/TASKS.md")
        self.assertEqual(gen2_lookup["handoffFile"], "90 Archive/alpha/project-2026-12-09-2/HANDOFF.md")

        # Nested symlink inside an archived project snapshot is rejected
        nested_dir = self.root / "90 Archive" / "alpha" / "project-2026-12-09-2" / "notes"
        nested_dir.mkdir(parents=True)
        outside = self.temp / "secret.txt"
        outside.write_text("secret\n", encoding="utf-8")
        (nested_dir / "leak.txt").symlink_to(outside)
        nested_sym = self.call("voice-lookup", self.root, "alpha", "--id", vh_gen2)
        self.assertEqual(nested_sym.returncode, 1)
        self.assertIn("symlink", nested_sym.stderr.lower())

    def test_scoped_isolation_ambiguity_missing_corrupt_and_symlink_guards(self):
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)

        vh_shared = "VH-20261209-shared01"
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "alpha",
                "--id",
                vh_shared,
                "--decision",
                "Alpha decision.",
                "--next-action",
                "Alpha next.",
                "--date",
                "2026-12-09",
            ).returncode,
            0,
        )

        # Missing session ID returns exit 1 with structured JSON or stderr text
        missing_json = self.call("voice-lookup", self.root, "--id", "VH-20261209-missing", "--json")
        self.assertEqual(missing_json.returncode, 1)
        missing_payload = json.loads(missing_json.stdout)
        self.assertFalse(missing_payload["found"])
        self.assertIsNone(missing_payload["project"])

        missing_txt = self.call("voice-lookup", self.root, "--id", "VH-20261209-missing")
        self.assertEqual(missing_txt.returncode, 1)
        self.assertIn("Voice handoff not found", missing_txt.stderr)

        # Invalid session ID and missing project fail cleanly
        self.assertEqual(self.call("voice-lookup", self.root, "--id", "../bad").returncode, 1)
        self.assertEqual(
            self.call("voice-lookup", self.root, "--project", "ghost", "--id", vh_shared).returncode,
            1,
        )

        # Scoped lookup succeeds for alpha even if unrelated beta has broken DEPLOY.json,
        # while corrupt DEPLOY.json on the selected alpha project itself is rejected.
        beta_deploy = self.root / "10 Projects" / "beta" / "DEPLOY.json"
        beta_deploy.write_text("{corrupt", encoding="utf-8")
        scoped_ok = self.call("voice-lookup", self.root, "--project", "alpha", "--id", vh_shared, "--json")
        self.assertEqual(scoped_ok.returncode, 0, scoped_ok.stderr)
        self.assertTrue(json.loads(scoped_ok.stdout)["found"])
        beta_deploy.unlink()

        alpha_deploy = self.root / "10 Projects" / "alpha" / "DEPLOY.json"
        alpha_deploy.write_text("{corrupt", encoding="utf-8")
        self.assertEqual(
            self.call("voice-lookup", self.root, "--project", "alpha", "--id", vh_shared).returncode,
            1,
        )
        alpha_deploy.unlink()

        # Duplicate session ID across two projects fails unscoped, succeeds when scoped
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "beta",
                "--id",
                vh_shared,
                "--decision",
                "Beta decision.",
                "--next-action",
                "Beta next.",
                "--date",
                "2026-12-09",
            ).returncode,
            0,
        )
        ambig = self.call("voice-lookup", self.root, "--id", vh_shared)
        self.assertEqual(ambig.returncode, 1)
        self.assertIn("Ambiguous voice session ID", ambig.stderr)
        self.assertEqual(
            self.call("voice-lookup", self.root, "--project", "beta", "--id", vh_shared).returncode,
            0,
        )

        # Conflicting decision and partial records fail cleanly
        beta_dir = self.root / "10 Projects" / "beta"
        beta_handoff = beta_dir / "HANDOFF.md"
        saved_handoff = beta_handoff.read_text(encoding="utf-8")
        beta_handoff.write_text(
            saved_handoff.replace("Beta decision.", "Tampered decision."),
            encoding="utf-8",
        )
        conflict = self.call("voice-lookup", self.root, "beta", "--id", vh_shared)
        self.assertEqual(conflict.returncode, 1)
        self.assertIn("Conflicting decision", conflict.stderr)

        beta_handoff.write_text(aiworkspace.template("HANDOFF.md"), encoding="utf-8")
        no_handoff = self.call("voice-lookup", self.root, "beta", "--id", vh_shared)
        self.assertEqual(no_handoff.returncode, 1)
        self.assertIn("missing handoff record", no_handoff.stderr)

        beta_handoff.write_text(saved_handoff, encoding="utf-8")
        (beta_dir / "TASKS.md").write_text(aiworkspace.template("TASKS.md"), encoding="utf-8")
        no_task = self.call("voice-lookup", self.root, "beta", "--id", vh_shared)
        self.assertEqual(no_task.returncode, 1)
        self.assertIn("missing task row", no_task.stderr)

        # Symlink inside 90 Archive is rejected
        outside = self.temp / "outside.md"
        outside.write_text("# secret\n", encoding="utf-8")
        arch_alpha = self.root / "90 Archive" / "alpha"
        arch_alpha.mkdir(parents=True, exist_ok=True)
        link = arch_alpha / "HANDOFF-2026-12-09.md"
        link.symlink_to(outside)
        sym_res = self.call("voice-lookup", self.root, "alpha", "--id", vh_shared)
        self.assertEqual(sym_res.returncode, 1)
        self.assertIn("symlink", sym_res.stderr.lower())

    def test_voice_handoff_preserves_crlf_tasks_and_exact_archived_handoff_bytes(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        project = self.root / "10 Projects" / "demo"
        tasks_file = project / "TASKS.md"
        handoff_file = project / "HANDOFF.md"

        crlf_tasks = (
            b"# Tasks\r\n\r\n"
            b"| Task | Owner | Evidence of completion | Status | Blocker or next action |\r\n"
            b"| --- | --- | --- | --- | --- |\r\n"
        )
        prior_handoff = (
            b"# Latest handoff\r\n\r\n"
            b"- Date: 2026-12-08\r\n"
            b"- Last verified result: Prior CRLF milestone.\r\n"
            b"- Evidence: check\r\n"
            b"- Decisions: Keep CRLF.\r\n"
            b"- Open questions or blockers: None.\r\n"
            b"- Next action: Continue.\r\n"
        )
        tasks_file.write_bytes(crlf_tasks)
        handoff_file.write_bytes(prior_handoff)

        res = aiworkspace.voice_handoff(
            self.root,
            "demo",
            "VH-20261209-crlf01",
            "Preserve CRLF line endings in TASKS.md and archived handoff.",
            "Run voice-lookup.",
            date_str="2026-12-09",
        )
        raw_tasks = tasks_file.read_bytes()
        self.assertIn(b"\r\n", raw_tasks)
        self.assertNotIn(b"\n", raw_tasks.replace(b"\r\n", b""))
        self.assertEqual(Path(res["archivedHandoff"]).read_bytes(), prior_handoff)

        looked = aiworkspace.voice_lookup(self.root, "VH-20261209-crlf01")
        self.assertTrue(looked["found"])
        self.assertEqual(
            looked["decision"],
            "Preserve CRLF line endings in TASKS.md and archived handoff.",
        )


if __name__ == "__main__":
    unittest.main()
