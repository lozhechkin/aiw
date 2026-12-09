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
    if session_id in existing_tasks and session_id in existing_handoff:
        return False

    row = (
        f"| Voice handoff `{session_id}`: record spoken decision | AIWA / Owner | "
        f"ID `{session_id}` verified in `TASKS.md` and `HANDOFF.md` | Done | {next_action} |\n"
    )
    aiworkspace.write_verified_text(
        tasks_file, existing_tasks.rstrip("\n") + "\n" + row, overwrite=True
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


if __name__ == "__main__":
    unittest.main()
