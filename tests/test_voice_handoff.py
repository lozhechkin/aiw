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


def apply_voice_handoff(project_dir, session_id, date_str, decision, next_action):
    """Reference helper matching docs/VOICE-HANDOFF.md Step 2-3 idempotent retry rules."""
    tasks_file = project_dir / "TASKS.md"
    handoff_file = project_dir / "HANDOFF.md"
    existing_tasks = tasks_file.read_text(encoding="utf-8")
    existing_handoff = handoff_file.read_text(encoding="utf-8")

    row = (
        f"| Voice handoff `{session_id}`: {decision} | AIWA / Owner | "
        f"ID `{session_id}` verified in `TASKS.md` and `HANDOFF.md` | Done | {next_action} |\n"
    )
    handoff_content = (
        "# Latest handoff\n\n"
        f"- Date: {date_str}\n"
        f"- Last verified result: Recorded voice session handoff `{session_id}` (`AIWA close` fixture rehearsal).\n"
        f"- Evidence: Read back `10 Projects/{project_dir.name}/TASKS.md` and `HANDOFF.md`.\n"
        f"- Decisions: {decision}\n"
        f"- Open questions or blockers: None (synthetic fixture rehearsal).\n"
        f"- Next action: {next_action}\n\n"
        "Keep earlier handoffs as dated files when they are needed for history.\n"
    )
    task_prefix = f"| Voice handoff `{session_id}`:"
    matching_rows = [line for line in existing_tasks.splitlines() if line.startswith(task_prefix)]
    if matching_rows and matching_rows != [row.rstrip("\n")]:
        raise ValueError("Conflicting task row for this session")

    fields = aiworkspace.parse_handoff(handoff_file)
    result = fields["Last verified result"]
    has_handoff = f"`{session_id}`" in result
    if has_handoff and fields != aiworkspace._parse_handoff_text(handoff_content):
        raise ValueError("Conflicting handoff for this session")
    if matching_rows and has_handoff:
        return False

    if result and not has_handoff:
        aiworkspace.archive_handoff(project_dir.parents[1], project_dir.name)
    if not matching_rows:
        aiworkspace.write_verified_text(
            tasks_file, existing_tasks.rstrip("\n") + "\n" + row, overwrite=True
        )
    if not has_handoff:
        aiworkspace.write_verified_text(handoff_file, handoff_content, overwrite=True)
    return True


class VoiceHandoffFixtureTests(unittest.TestCase):
    def test_synthetic_voice_handoff_readback_and_same_id_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            state_home = temp / "state"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(state_home))

            setup_res = subprocess.run(
                [sys.executable, str(CLI), "setup", str(root), "demo"],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(setup_res.returncode, 0, setup_res.stderr)

            durable_id = "VH-20261209-8d41c2f7"
            decision = (
                "Store only verified summaries and the durable voice ID "
                f"({durable_id}) in project files rather than committing raw audio or transcripts."
            )
            next_action = "Draft the static preview checklist in text chat."
            project_dir = root / "10 Projects" / "demo"

            tasks = project_dir / "TASKS.md"
            handoff = project_dir / "HANDOFF.md"
            initial_tasks = tasks.read_bytes()
            initial_handoff = handoff.read_bytes()
            # First delivery writes TASKS.md and HANDOFF.md
            wrote_first = apply_voice_handoff(
                project_dir, durable_id, "2026-12-09", decision, next_action
            )
            self.assertTrue(wrote_first)

            # Second clean reader inspects saved files alone via workspace_summary
            summary_first = aiworkspace.workspace_summary(root)
            proj = summary_first["projects"][0]
            self.assertIn(durable_id, proj["handoff"]["Last verified result"])
            self.assertEqual(proj["handoff"]["Decisions"], decision)
            self.assertEqual(proj["handoff"]["Next action"], next_action)
            self.assertEqual(proj["taskCounts"]["done"], 1)

            delivered_tasks = tasks.read_bytes()
            delivered_handoff = handoff.read_bytes()
            for missing, initial in [(tasks, initial_tasks), (handoff, initial_handoff)]:
                with self.subTest(missing=missing.name):
                    missing.write_bytes(initial)
                    before = (tasks.read_bytes(), handoff.read_bytes())
                    for altered_decision, altered_next in [
                        ("Different decision", next_action), (decision, "Different action")
                    ]:
                        with self.assertRaises(ValueError):
                            apply_voice_handoff(project_dir, durable_id, "2026-12-09",
                                                altered_decision, altered_next)
                        self.assertEqual((tasks.read_bytes(), handoff.read_bytes()), before)
                    self.assertTrue(apply_voice_handoff(project_dir, durable_id, "2026-12-09",
                                                        decision, next_action))
                    self.assertEqual((tasks.read_bytes(), handoff.read_bytes()),
                                     (delivered_tasks, delivered_handoff))

            # Retrying the same durable ID creates neither a duplicate task row nor a duplicate archive
            wrote_retry = apply_voice_handoff(
                project_dir, durable_id, "2026-12-09", decision, next_action
            )
            self.assertFalse(wrote_retry)
            items_after, counts_after = aiworkspace.parse_tasks(project_dir / "TASKS.md")
            self.assertEqual(len(items_after), 1)
            self.assertEqual(counts_after["done"], 1)

            for _ in range(2):
                arch = subprocess.run(
                    [sys.executable, str(CLI), "archive-handoff", str(root), "demo"],
                    capture_output=True, text=True, env=env,
                )
                self.assertEqual(arch.returncode, 0, arch.stderr)
            archives = list((root / "90 Archive" / "demo").iterdir())
            self.assertEqual(len(archives), 1)
            self.assertIn(durable_id, archives[0].read_text(encoding="utf-8"))

    def test_cli_voice_handoff_idempotency_recovery_escaping_and_archive_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            state_home = temp / "state"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(state_home))

            def run_cli(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            self.assertEqual(run_cli("setup", root, "demo").returncode, 0)
            project_dir = root / "10 Projects" / "demo"
            tasks_file = project_dir / "TASKS.md"
            handoff_file = project_dir / "HANDOFF.md"

            # Add a notes section below the task table to ensure insertion stays inside the task table
            tasks_file.write_text(
                tasks_file.read_text(encoding="utf-8")
                + "\n## Notes\n\n| Key | Value |\n| --- | --- |\n| mode | voice |\n",
                encoding="utf-8",
            )

            # Reject invalid session ID and multiline injection before mutating files
            before_invalid = (tasks_file.read_bytes(), handoff_file.read_bytes())
            self.assertEqual(
                run_cli(
                    "voice-handoff", root, "demo",
                    "--id", "../bad", "--decision", "Ok", "--next-action", "Next",
                ).returncode,
                1,
            )
            self.assertEqual(
                run_cli(
                    "voice-handoff", root, "demo",
                    "--id", "VH-20261209-1111aaaa",
                    "--decision", "Line 1\n- Next action: injected",
                    "--next-action", "Next",
                ).returncode,
                1,
            )
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), before_invalid)

            for char in ("\x84", "\x85", "\u2028", "\u2029"):
                with self.subTest(code_point=ord(char)):
                    with self.assertRaisesRegex(ValueError, "single-line"):
                        aiworkspace.voice_handoff(root, "demo", "VH-001", "Before" + char + "After", "Next")
                    self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), before_invalid)

            # Verify strings with existing escapes and references to a different session.
            vh1 = "VH-20261209-1111aaaa"
            decision1 = r"Keep A\|B and C\\|D for `VH-20261209-2222bbbb`."
            next1 = "Verify A|||B and trailing backslash " + chr(92)
            first = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", decision1,
                "--next-action", next1,
                "--date", "2026-12-09",
                "--json",
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            first_data = json.loads(first.stdout)
            self.assertTrue(first_data["updated"])
            self.assertTrue(first_data["tasksUpdated"])
            self.assertTrue(first_data["handoffUpdated"])
            self.assertIsNone(first_data["archivedHandoff"])

            # Clean second-context readback via summary --json recovers exact unescaped text
            summary_res = run_cli("summary", root, "--json")
            self.assertEqual(summary_res.returncode, 0, summary_res.stderr)
            proj = json.loads(summary_res.stdout)["projects"][0]
            self.assertIn(vh1, proj["handoff"]["Last verified result"])
            self.assertEqual(proj["handoff"]["Decisions"], decision1)
            self.assertEqual(proj["handoff"]["Next action"], next1)
            self.assertEqual(proj["taskCounts"]["done"], 1)
            items, _ = aiworkspace.parse_tasks(tasks_file)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["task"], f"Voice handoff `{vh1}`: {decision1}")
            self.assertEqual(items[0]["nextAction"], next1)
            self.assertIn("## Notes", tasks_file.read_text(encoding="utf-8"))

            # Idempotent retry produces no updates and no duplicate rows
            delivered_tasks = tasks_file.read_bytes()
            delivered_handoff = handoff_file.read_bytes()
            retry = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", decision1,
                "--next-action", next1,
                "--date", "2026-12-09",
                "--json",
            )
            self.assertEqual(retry.returncode, 0, retry.stderr)
            self.assertFalse(json.loads(retry.stdout)["updated"])
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), (delivered_tasks, delivered_handoff))

            # Conflicting payload for the same ID fails without touching files
            conflict = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", "Different decision",
                "--next-action", next1,
                "--date", "2026-12-09",
            )
            self.assertEqual(conflict.returncode, 1)
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), (delivered_tasks, delivered_handoff))

            # Partial-write recovery: remove HANDOFF.md back to template, verify conflict fails and exact retry recovers
            handoff_file.write_text(aiworkspace.template("HANDOFF.md"), encoding="utf-8")
            partial_conflict = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", decision1,
                "--next-action", "Changed next action",
                "--date", "2026-12-09",
            )
            self.assertEqual(partial_conflict.returncode, 1)
            recover = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", decision1,
                "--next-action", next1,
                "--date", "2026-12-09",
                "--json",
            )
            self.assertEqual(recover.returncode, 0, recover.stderr)
            rec_data = json.loads(recover.stdout)
            self.assertTrue(rec_data["updated"])
            self.assertFalse(rec_data["tasksUpdated"])
            self.assertTrue(rec_data["handoffUpdated"])
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), (delivered_tasks, delivered_handoff))

            # Archive failure before recording VH-2 leaves BOTH TASKS.md and HANDOFF.md intact
            archive_dir = root / "90 Archive" / "demo"
            archive_dir.write_text("blocker", encoding="utf-8")
            vh2 = "VH-20261209-2222bbbb"
            fail_arch = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh2,
                "--decision", "Promote preview build.",
                "--next-action", "Run smoke check.",
                "--date", "2026-12-09",
            )
            self.assertEqual(fail_arch.returncode, 1)
            self.assertEqual((tasks_file.read_bytes(), handoff_file.read_bytes()), (delivered_tasks, delivered_handoff))
            archive_dir.unlink()

            # Second voice handoff archives VH-1 and writes VH-2
            second = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh2,
                "--decision", "Promote preview build.",
                "--next-action", "Run smoke check.",
                "--date", "2026-12-09",
                "--json",
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            second_data = json.loads(second.stdout)
            self.assertTrue(second_data["updated"])
            self.assertIsNotNone(second_data["archivedHandoff"])
            self.assertEqual(Path(second_data["archivedHandoff"]).read_bytes(), delivered_handoff)

            # Stale replay of already-archived VH-1 is a safe no-op and does NOT clobber VH-2
            vh2_handoff = handoff_file.read_bytes()
            stale_replay = run_cli(
                "voice-handoff", root, "demo",
                "--id", vh1,
                "--decision", decision1,
                "--next-action", next1,
                "--date", "2026-12-09",
                "--json",
            )
            self.assertEqual(stale_replay.returncode, 0, stale_replay.stderr)
            self.assertFalse(json.loads(stale_replay.stdout)["updated"])
            self.assertEqual(handoff_file.read_bytes(), vh2_handoff)

            # A lost row for archived VH-1 must never displace the current VH-2.
            saved_rows = tasks_file.read_text(encoding="utf-8").splitlines(keepends=True)
            row_prefix = f"| Voice handoff `{vh1}`:"
            tasks_file.write_text("".join(row for row in saved_rows if not row.startswith(row_prefix)),
                                  encoding="utf-8")
            missing_row = tasks_file.read_bytes()
            archive_path = Path(second_data["archivedHandoff"])
            archive_before = sorted(archive_path.parent.iterdir())
            with self.assertRaisesRegex(ValueError, "Conflicting archived handoff"):
                aiworkspace.voice_handoff(root, "demo", vh1, "Changed decision", next1)
            self.assertEqual(tasks_file.read_bytes(), missing_row)
            self.assertEqual(handoff_file.read_bytes(), vh2_handoff)
            repair = aiworkspace.voice_handoff(root, "demo", vh1, decision1, next1)
            self.assertTrue(repair["tasksUpdated"])
            self.assertFalse(repair["handoffUpdated"])
            self.assertEqual(repair["archivedHandoff"], str(archive_path))
            self.assertEqual(repair["date"], "2026-12-09")
            self.assertCountEqual(tasks_file.read_text(encoding="utf-8").splitlines(keepends=True),
                                  saved_rows)
            self.assertEqual(handoff_file.read_bytes(), vh2_handoff)
            self.assertEqual(sorted(archive_path.parent.iterdir()), archive_before)
            self.assertEqual(archive_path.read_bytes(), delivered_handoff)
            replay = aiworkspace.voice_handoff(root, "demo", vh1, decision1, next1)
            self.assertFalse(replay["updated"])

    def test_voice_lookup_reopens_current_and_archived_sessions_and_rejects_inconsistencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(temp / "state"))

            def run_cli(*args):
                return subprocess.run(
                    [sys.executable, str(CLI), *map(str, args)],
                    capture_output=True, text=True, env=env,
                )

            self.assertEqual(run_cli("setup", root, "demo").returncode, 0)
            self.assertEqual(run_cli("new", root, "another").returncode, 0)
            self.assertEqual(run_cli("select", root, "another").returncode, 0)

            vh1 = "VH-20261209-7788ccdd"
            decision1 = r"Preserve A\|B and C\\|D summaries only."
            next1 = "Review checklist in desktop session."
            blocker1 = "Pending mobile microphone rehearsal."
            self.assertEqual(
                run_cli(
                    "voice-handoff", root, "demo",
                    "--id", vh1,
                    "--decision", decision1,
                    "--next-action", next1,
                    "--blocker", blocker1,
                    "--date", "2026-12-09",
                ).returncode,
                0,
            )

            # Lookup across workspace without slug succeeds even when ACTIVE_PROJECT is 'another'
            text_res = run_cli("voice-lookup", root, "--id", vh1)
            self.assertEqual(text_res.returncode, 0, text_res.stderr)
            self.assertIn("Project: demo", text_res.stdout)
            self.assertIn(f"Verified ID: {vh1}", text_res.stdout)
            self.assertIn(f"Decision: {decision1}", text_res.stdout)
            self.assertIn(f"Next action: {next1}", text_res.stdout)
            self.assertIn(f"Blockers: {blocker1}", text_res.stdout)

            json_current = json.loads(run_cli("voice-lookup", root, "--id", vh1, "--json").stdout)
            self.assertEqual(json_current["project"], "demo")
            self.assertEqual(json_current["handoffSource"], "current")
            self.assertIsNone(json_current["archivedHandoff"])
            self.assertTrue(json_current["verified"])

            # Explicit archive copy alongside matching current HANDOFF.md does not trigger false conflict
            self.assertEqual(run_cli("archive-handoff", root, "demo").returncode, 0)
            both_present = json.loads(run_cli("voice-lookup", root, "demo", "--id", vh1, "--json").stdout)
            self.assertEqual(both_present["handoffSource"], "current")
            self.assertIsNotNone(both_present["archivedHandoff"])

            # Subsequent handoff (even referencing vh1 in passing) rotates vh1 to archived lookup
            self.assertEqual(
                run_cli(
                    "handoff", root, "demo",
                    "--result", f"Completed follow-up after `{vh1}`.",
                    "--evidence", "Local check",
                    "--next-action", "Ship PR.",
                    "--date", "2026-12-10",
                ).returncode,
                0,
            )
            self.assertEqual(
                run_cli(
                    "task-update", root, "demo",
                    "--task", f"Voice handoff `{vh1}`: {decision1}",
                    "--next-action", "Completed in desktop session.",
                ).returncode,
                0,
            )

            archived_lookup = json.loads(run_cli("voice-lookup", root, "--id", vh1, "--json").stdout)
            self.assertEqual(archived_lookup["handoffSource"], "archived")
            self.assertEqual(archived_lookup["date"], "2026-12-09")
            self.assertEqual(archived_lookup["decision"], decision1)
            self.assertEqual(archived_lookup["nextAction"], "Completed in desktop session.")
            self.assertEqual(archived_lookup["handoffNextAction"], next1)

            # Scoped lookup to the wrong project fails cleanly; invalid and missing IDs fail cleanly
            self.assertEqual(run_cli("voice-lookup", root, "another", "--id", vh1).returncode, 1)
            self.assertEqual(run_cli("voice-lookup", root, "--id", "../bad").returncode, 1)
            self.assertEqual(run_cli("voice-lookup", root, "--id", "VH-20261209-missing").returncode, 1)

            # Duplicate ID across two projects requires an explicit project slug
            self.assertEqual(
                run_cli(
                    "voice-handoff", root, "another",
                    "--id", vh1,
                    "--decision", "Other project decision.",
                    "--next-action", "Other next.",
                    "--date", "2026-12-09",
                ).returncode,
                0,
            )
            dup_res = run_cli("voice-lookup", root, "--id", vh1)
            self.assertEqual(dup_res.returncode, 1)
            self.assertIn("Multiple projects", dup_res.stderr)
            self.assertEqual(run_cli("voice-lookup", root, "demo", "--id", vh1).returncode, 0)

            # Partial writes and conflicting decisions in 'another' are rejected
            another_dir = root / "10 Projects" / "another"
            another_handoff = another_dir / "HANDOFF.md"
            saved_another_handoff = another_handoff.read_text(encoding="utf-8")
            another_handoff.write_text(
                saved_another_handoff.replace("Other project decision.", "Tampered decision."),
                encoding="utf-8",
            )
            conflict_res = run_cli("voice-lookup", root, "another", "--id", vh1)
            self.assertEqual(conflict_res.returncode, 1)
            self.assertIn("Conflicting decision", conflict_res.stderr)

            another_handoff.write_text(aiworkspace.template("HANDOFF.md"), encoding="utf-8")
            missing_handoff_res = run_cli("voice-lookup", root, "another", "--id", vh1)
            self.assertEqual(missing_handoff_res.returncode, 1)
            self.assertIn("missing handoff record", missing_handoff_res.stderr)

            another_handoff.write_text(saved_another_handoff, encoding="utf-8")
            (another_dir / "TASKS.md").write_text(aiworkspace.template("TASKS.md"), encoding="utf-8")
            missing_task_res = run_cli("voice-lookup", root, "another", "--id", vh1)
            self.assertEqual(missing_task_res.returncode, 1)
            self.assertIn("missing task row", missing_task_res.stderr)

    def test_voice_handoff_preserves_crlf_tasks_and_exact_archived_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            root = temp / "AIWorkspace"
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(temp / "state"))
            setup_res = subprocess.run(
                [sys.executable, str(CLI), "setup", str(root), "demo"],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(setup_res.returncode, 0, setup_res.stderr)
            project = root / "10 Projects" / "demo"
            tasks_file = project / "TASKS.md"
            handoff_file = project / "HANDOFF.md"

            crlf_tasks = (
                "# Tasks\r\n\r\n"
                "| Task | Owner | Evidence of completion | Status | Blocker or next action |\r\n"
                "| --- | --- | --- | --- | --- |\r\n"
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
            tasks_file.write_bytes(crlf_tasks.encode("utf-8"))
            handoff_file.write_bytes(prior_handoff)

            res = aiworkspace.voice_handoff(
                root,
                "demo",
                "VH-20261209-crlf01",
                "Keep Windows line endings intact in TASKS.md.",
                "Verify lookup.",
                date_str="2026-12-09",
            )
            raw_tasks = tasks_file.read_bytes()
            self.assertIn(b"\r\n", raw_tasks)
            self.assertNotIn(b"\n", raw_tasks.replace(b"\r\n", b""))
            self.assertEqual(Path(res["archivedHandoff"]).read_bytes(), prior_handoff)
            looked_up = aiworkspace.voice_lookup(root, "VH-20261209-crlf01")
            self.assertEqual(looked_up["decision"], "Keep Windows line endings intact in TASKS.md.")


if __name__ == "__main__":
    unittest.main()
