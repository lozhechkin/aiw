from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = REPO_ROOT / "modules" / "voice-to-action"
CLI_PATH = MOD_DIR / "voice_to_action.py"
EXAMPLES_DIR = MOD_DIR / "examples"


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class VoiceToActionTests(unittest.TestCase):
    def test_ledger_permissions_symlink_guard_secret_redaction_and_stt_hook(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aiwa-vta-ledger-") as tmp:
            tmp_path = Path(tmp)
            ledger_dir = tmp_path / "ledger"
            audio_file = tmp_path / "walk.wav"
            audio_file.write_bytes(b"SYNTHETIC_AUDIO_HEADER")

            # Construct synthetic secret fragments dynamically at runtime (never literal in repo)
            fake_gh = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
            fake_sk = "sk" + "-proj-" + "ZzYyXxWwVvUuTtSsRrQqPpOoNnMm"
            mock_stt = tmp_path / "mock_stt.py"
            mock_stt.write_text(
                "import sys\n"
                f"print('Task: For project demo, update src/router.py using token {fake_gh} and {fake_sk} from ' + sys.argv[1])\n",
                encoding="utf-8",
            )

            proc = _run_cli(
                [
                    "ingest",
                    "--ledger-dir",
                    str(ledger_dir),
                    "--audio",
                    str(audio_file),
                    "--stt-cmd",
                    f"{sys.executable} {mock_stt} {{audio}}",
                    "--format",
                    "json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            entry = json.loads(proc.stdout)
            self.assertIn("github_token", entry["redacted_secret_kinds"])
            self.assertIn("provider_api_key", entry["redacted_secret_kinds"])
            self.assertNotIn(fake_gh, entry["text"])
            self.assertNotIn(fake_sk, entry["text"])
            self.assertIn("[REDACTED_SECRET]", entry["text"])

            transcript_file = ledger_dir / "raw-transcript.jsonl"
            session_file = ledger_dir / "session.json"
            self.assertTrue(transcript_file.is_file())
            self.assertTrue(session_file.is_file())
            raw_on_disk = transcript_file.read_text(encoding="utf-8")
            self.assertNotIn(fake_gh, raw_on_disk)
            self.assertNotIn(fake_sk, raw_on_disk)

            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(transcript_file.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(session_file.stat().st_mode), 0o600)

                # Symlink ledger target must be rejected fail-closed
                symlink_dir = tmp_path / "sym-ledger"
                symlink_dir.mkdir()
                victim = tmp_path / "victim.jsonl"
                victim.write_text("do-not-touch\n", encoding="utf-8")
                (symlink_dir / "raw-transcript.jsonl").symlink_to(victim)
                bad = _run_cli(
                    [
                        "ingest",
                        "--ledger-dir",
                        str(symlink_dir),
                        "--text",
                        "Task: test symlink rejection",
                    ]
                )
                self.assertNotEqual(bad.returncode, 0)
                self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch\n")

    def test_triage_factcheck_dry_run_apply_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aiwa-vta-pipe-") as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            ledger = tmp_path / "ledger"
            shutil.copytree(EXAMPLES_DIR / "sample-workspace", ws)

            tasks_path = ws / "10 Projects" / "demo" / "TASKS.md"
            handoff_path = ws / "10 Projects" / "demo" / "HANDOFF.md"
            tasks_before = tasks_path.read_text(encoding="utf-8")
            handoff_before = handoff_path.read_text(encoding="utf-8")

            # 1. Dry-run by default: zero workspace mutations
            dry = _run_cli(
                [
                    "pipeline",
                    "--ledger-dir",
                    str(ledger),
                    "--workspace",
                    str(ws),
                    "--default-project",
                    "demo",
                    "--input-file",
                    str(EXAMPLES_DIR / "sample-transcript.txt"),
                    "--format",
                    "json",
                ]
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            dry_data = json.loads(dry.stdout)
            self.assertEqual(dry_data["mode"], "dry_run")
            self.assertEqual(dry_data["summary"]["files_written"], 0)
            self.assertEqual(tasks_path.read_text(encoding="utf-8"), tasks_before)
            self.assertEqual(handoff_path.read_text(encoding="utf-8"), handoff_before)

            # Verify all key classifications & fact-check verdicts
            self.assertGreaterEqual(dry_data["verdict_counts"]["verified"], 2)
            self.assertGreaterEqual(dry_data["verdict_counts"]["mismatch"], 1)
            self.assertGreaterEqual(dry_data["verdict_counts"]["conflict"], 1)
            self.assertEqual(dry_data["summary"]["level_b_owner_forks"], 1)
            self.assertEqual(dry_data["summary"]["level_c_owner_actions"], 1)
            self.assertEqual(dry_data["summary"]["open_questions"], 1)

            # 2. Explicit --apply writes ONLY eligible Level-A non-mismatch items
            applied = _run_cli(
                [
                    "apply",
                    "--ledger-dir",
                    str(ledger),
                    "--workspace",
                    str(ws),
                    "--default-project",
                    "demo",
                    "--apply",
                    "--format",
                    "json",
                ]
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)
            app_data = json.loads(applied.stdout)
            self.assertEqual(app_data["mode"], "applied")
            self.assertEqual(app_data["summary"]["applied_or_planned_tasks"], 1)
            self.assertEqual(app_data["summary"]["applied_or_planned_decisions"], 1)
            self.assertGreaterEqual(app_data["summary"]["held_by_factcheck"], 2)

            tasks_after = tasks_path.read_text(encoding="utf-8")
            handoff_after = handoff_path.read_text(encoding="utf-8")
            self.assertIn("src/router.py", tasks_after)
            self.assertNotIn("src/legacy_v1.py", tasks_after)
            self.assertNotIn("SQLite WAL", tasks_after)
            self.assertNotIn("example-demo.dev", tasks_after)
            self.assertIn("stdlib-only", handoff_after)
            self.assertNotIn("example-demo.dev", handoff_after)

            # 3. Re-running --apply must be 100% idempotent (0 new writes)
            rerun = _run_cli(
                [
                    "apply",
                    "--ledger-dir",
                    str(ledger),
                    "--workspace",
                    str(ws),
                    "--default-project",
                    "demo",
                    "--apply",
                    "--format",
                    "json",
                ]
            )
            self.assertEqual(rerun.returncode, 0, rerun.stderr)
            rerun_data = json.loads(rerun.stdout)
            self.assertEqual(rerun_data["summary"]["files_written"], 0)
            self.assertEqual(tasks_path.read_text(encoding="utf-8"), tasks_after)
            self.assertEqual(handoff_path.read_text(encoding="utf-8"), handoff_after)

    def test_pluggable_llm_hook_and_unverified_verdict(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aiwa-vta-llm-") as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            ledger = tmp_path / "ledger"
            shutil.copytree(EXAMPLES_DIR / "sample-workspace", ws)

            mock_llm = tmp_path / "mock_llm.py"
            mock_llm.write_text(
                "import json, sys\n"
                "_ = sys.stdin.read()\n"
                "print(json.dumps({'items': [{'kind': 'task', 'autonomy_level': 'A', 'project': 'demo', 'title': 'Draft release checklist for beta testers', 'file_refs': []}]}))\n",
                encoding="utf-8",
            )

            proc = _run_cli(
                [
                    "pipeline",
                    "--ledger-dir",
                    str(ledger),
                    "--workspace",
                    str(ws),
                    "--default-project",
                    "demo",
                    "--text",
                    "Short synthetic note for pluggable LLM hook test.",
                    "--llm-cmd",
                    f"{sys.executable} {mock_llm}",
                    "--format",
                    "json",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["verdict_counts"]["unverified"], 1)
            self.assertEqual(data["summary"]["applied_or_planned_tasks"], 1)

    def test_offline_demo_markdown_and_json(self) -> None:
        md = _run_cli(["demo"])
        self.assertEqual(md.returncode, 0, md.stderr)
        self.assertIn("AIWA Voice to Action — Follow-Up Digest", md.stdout)
        self.assertIn("Held by Read-Only Fact-Check", md.stdout)
        self.assertIn("Level-B Owner Decision Forks", md.stdout)
        self.assertIn("Level-C Owner-Only Actions", md.stdout)

        js = _run_cli(["demo", "--format", "json"])
        self.assertEqual(js.returncode, 0, js.stderr)
        payload = json.loads(js.stdout)
        self.assertEqual(payload["schema"], "aiwa-vta-digest-v1")
        self.assertEqual(payload["mode"], "applied")
        self.assertEqual(payload["summary"]["applied_or_planned_tasks"], 1)


if __name__ == "__main__":
    unittest.main()
