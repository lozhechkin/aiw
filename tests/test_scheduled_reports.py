import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI_DIR = Path(__file__).resolve().parents[1]
CLI = CLI_DIR / "aiworkspace.py"


class ScheduledReportWorkflowTests(unittest.TestCase):
    def test_manual_scheduler_invocation_repeat_second_date_and_unavailable_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            temp = Path(tmp)
            workspace = temp / "AIWorkspace"
            state_home = temp / "state"
            err_log = temp / "logs" / "report.err.log"
            err_log.parent.mkdir(parents=True)
            env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(state_home))

            setup_res = subprocess.run(
                [
                    sys.executable, str(CLI), "setup", str(workspace), "demo",
                    "--github", "https://github.com/example/pilot",
                ],
                cwd=str(CLI_DIR), capture_output=True, text=True, env=env,
            )
            self.assertEqual(setup_res.returncode, 0, setup_res.stderr)

            def run_scheduled(target_workspace, date_str):
                with err_log.open("a", encoding="utf-8") as log_handle:
                    return subprocess.run(
                        [
                            sys.executable, "aiworkspace.py", "report",
                            str(target_workspace), "--write-inbox", "--date", date_str,
                        ],
                        cwd=str(CLI_DIR),
                        stdout=subprocess.DEVNULL,
                        stderr=log_handle,
                        text=True,
                        env=env,
                    )

            # 1. Run twice for 2026-12-08: verify filename, contents, and unchanged output on repeat
            first = run_scheduled(workspace, "2026-12-08")
            self.assertEqual(first.returncode, 0)
            self.assertEqual(err_log.read_text(encoding="utf-8"), "")
            report_d1 = workspace / "00 Inbox" / "status-report-2026-12-08.md"
            self.assertTrue(report_d1.is_file())
            content_d1 = report_d1.read_text(encoding="utf-8")
            digest_d1 = hashlib.sha256(content_d1.encode("utf-8")).hexdigest()
            self.assertIn("# Workspace status report (2026-12-08)", content_d1)
            self.assertIn("## Verified", content_d1)
            self.assertIn("## Unverified or blocked", content_d1)

            repeat = run_scheduled(workspace, "2026-12-08")
            self.assertEqual(repeat.returncode, 0)
            self.assertEqual(sorted(p.name for p in (workspace / "00 Inbox").iterdir() if p.name != ".gitkeep"), [
                "status-report-2026-12-08.md",
            ])
            self.assertEqual(
                hashlib.sha256(report_d1.read_bytes()).hexdigest(),
                digest_d1,
            )

            # 2. Run once for 2026-12-09: verify both dated files and preserved 2026-12-08 report
            second_date = run_scheduled(workspace, "2026-12-09")
            self.assertEqual(second_date.returncode, 0)
            self.assertEqual(sorted(p.name for p in (workspace / "00 Inbox").iterdir() if p.name != ".gitkeep"), [
                "status-report-2026-12-08.md",
                "status-report-2026-12-09.md",
            ])
            report_d2 = workspace / "00 Inbox" / "status-report-2026-12-09.md"
            self.assertIn("# Workspace status report (2026-12-09)", report_d2.read_text(encoding="utf-8"))
            self.assertEqual(report_d1.read_text(encoding="utf-8"), content_d1)
            self.assertEqual(err_log.read_text(encoding="utf-8"), "")

            # 3. Unavailable workspace fails visibly with non-zero exit and stderr error log entry
            missing_ws = temp / "unmounted-drive" / "AIWorkspace"
            failed = run_scheduled(missing_ws, "2026-12-09")
            self.assertEqual(failed.returncode, 1)
            logged = err_log.read_text(encoding="utf-8")
            self.assertIn("AIWorkspace: Expected a real directory:", logged)
            self.assertIn("unmounted-drive", logged)


if __name__ == "__main__":
    unittest.main()
