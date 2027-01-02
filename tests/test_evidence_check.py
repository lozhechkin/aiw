import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "aiworkspace.py"


class EvidenceCheckTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_close_reports_verified_file_missing_path_and_unverified_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            self.assertEqual(self._run("setup", str(ws), "demo").returncode, 0)

            ok = self._run(
                "close", str(ws), "demo",
                "--result", "Drafted API spec",
                "--evidence", "10 Projects/demo/TASKS.md",
                "--next-action", "Write tests",
                "--json",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            payload = json.loads(ok.stdout)
            self.assertEqual(payload["evidenceCheck"]["status"], "verified_file")
            self.assertTrue(payload["evidenceCheck"]["verified"])

            missing = self._run(
                "close", str(ws), "demo",
                "--result", "Drafted API spec",
                "--evidence", "10 Projects/demo/DOES_NOT_EXIST.md",
                "--next-action", "Fix path",
                "--json",
            )
            self.assertEqual(missing.returncode, 0, missing.stderr)
            self.assertEqual(json.loads(missing.stdout)["evidenceCheck"]["status"], "missing_path")

            strict_fail = self._run(
                "close", str(ws), "demo",
                "--result", "Drafted API spec",
                "--evidence", "10 Projects/demo/DOES_NOT_EXIST.md",
                "--next-action", "Fix path",
                "--strict-evidence",
                "--json",
            )
            self.assertNotEqual(strict_fail.returncode, 0)

            freeform = self._run(
                "close", str(ws), "demo",
                "--result", "Merged PR",
                "--evidence", "PR #99",
                "--next-action", "Deploy",
                "--json",
            )
            self.assertEqual(freeform.returncode, 0, freeform.stderr)
            self.assertEqual(json.loads(freeform.stdout)["evidenceCheck"]["status"], "unverified_ref")

            strict_freeform = self._run(
                "close", str(ws), "demo",
                "--result", "Merged PR",
                "--evidence", "PR #99",
                "--next-action", "Deploy",
                "--strict-evidence",
                "--json",
            )
            self.assertNotEqual(strict_freeform.returncode, 0)


if __name__ == "__main__":
    unittest.main()
