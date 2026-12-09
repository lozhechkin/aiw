import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class DoctorHintsTests(unittest.TestCase):
    def _run_cli(self, *args: str, env_extra: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def test_json_reports_missing_remote_option(self):
        proc = self._run_cli("doctor", "--check-remote", "--json", check=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--check-remote requires --github.", json.loads(proc.stdout)["failures"])

    def test_doctor_json_and_hints_report_actionable_guidance_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "workspace"
            state_home = tmp_path / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            self._run_cli("init", str(ws), env_extra=env)
            self._run_cli("new", str(ws), "demo", env_extra=env)

            # Healthy workspace with pending handoff -> ok=True, warning + hint present.
            ok_proc = self._run_cli("doctor", "--root", str(ws), "--json", env_extra=env)
            ok_data = json.loads(ok_proc.stdout)
            self.assertTrue(ok_data["ok"])
            self.assertEqual(ok_data["failures"], [])
            self.assertTrue(any("Handoff pending verified result" in w for w in ok_data["warnings"]))
            self.assertTrue(any("handoff" in h["hint"] for h in ok_data["hints"]))

            # Break ACTIVE_PROJECT to point to nonexistent project -> ok=False, exit code 1, actionable hint.
            (ws / "99 System" / "ACTIVE_PROJECT").write_text("ghost-project\n", encoding="utf-8")
            bad_proc = self._run_cli("doctor", "--root", str(ws), "--json", env_extra=env, check=False)
            self.assertEqual(bad_proc.returncode, 1)
            bad_data = json.loads(bad_proc.stdout)
            self.assertFalse(bad_data["ok"])
            self.assertTrue(any("Active project does not exist" in f for f in bad_data["failures"]))
            self.assertTrue(any("correct the marker" in h["hint"] for h in bad_data["hints"]))

            # Text mode with --hints prints read-only hints section without mutating ACTIVE_PROJECT.
            text_proc = self._run_cli("doctor", "--root", str(ws), "--hints", env_extra=env, check=False)
            self.assertEqual(text_proc.returncode, 1)
            self.assertIn("Repair hints (read-only):", text_proc.stdout)
            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_text(encoding="utf-8"), "ghost-project\n")


if __name__ == "__main__":
    unittest.main()
