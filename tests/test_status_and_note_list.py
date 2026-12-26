from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestStatusAndNoteList(unittest.TestCase):
    def test_status_valid_workspace_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "AIWorkspace"
            self.assertEqual(_run("setup", str(ws), "demo").returncode, 0)
            self.assertEqual(_run("select", str(ws), "demo").returncode, 0)
            self.assertEqual(
                _run(
                    "note",
                    str(ws),
                    "first-note",
                    "--title",
                    "First Note",
                    "--body",
                    "Synthetic body.",
                    "--project",
                    "demo",
                    "--date",
                    "2026-12-20",
                ).returncode,
                0,
            )
            self.assertEqual(
                _run(
                    "close",
                    str(ws),
                    "demo",
                    "--result",
                    "Verified status",
                    "--evidence",
                    "10 Projects/demo/TASKS.md",
                    "--next-action",
                    "Keep going",
                ).returncode,
                0,
            )

            res_json = _run("status", str(ws), "--json")
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            payload = json.loads(res_json.stdout)
            self.assertTrue(payload["checkOk"])
            self.assertEqual(payload["activeProject"], "demo")
            self.assertEqual(payload["projectCount"], 1)
            self.assertEqual(payload["noteCount"], 1)
            self.assertEqual(payload["latestHandoff"]["project"], "demo")
            self.assertEqual(payload["latestHandoff"]["result"], "Verified status")
            self.assertIsNotNone(payload["latestHandoff"]["date"])

            res_txt = _run("status", str(ws))
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertIn("Check: ok", res_txt.stdout)
            self.assertIn("Active project: demo", res_txt.stdout)
            self.assertIn("Inbox notes: 1", res_txt.stdout)

    def test_status_invalid_workspace_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "does-not-exist"
            res = _run("status", str(missing), "--json")
            self.assertEqual(res.returncode, 1)
            payload = json.loads(res.stdout)
            self.assertFalse(payload["checkOk"])

    def test_note_list_filters_limit_and_skips_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "AIWorkspace"
            outside = Path(td) / "secret.md"
            outside.write_text("# Secret\n\nDO_NOT_READ\n", encoding="utf-8")

            self.assertEqual(_run("setup", str(ws), "alpha").returncode, 0)
            self.assertEqual(_run("new", str(ws), "beta").returncode, 0)

            empty = _run("note-list", str(ws))
            self.assertEqual(empty.returncode, 0)
            self.assertIn("No inbox notes found.", empty.stdout)

            self.assertEqual(
                _run("note", str(ws), "n1", "--title", "Alpha One", "--body", "Body", "--project", "alpha", "--date", "2026-12-20").returncode,
                0,
            )
            self.assertEqual(
                _run("note", str(ws), "n2", "--title", "Beta One", "--body", "Body", "--project", "beta", "--date", "2026-12-21").returncode,
                0,
            )
            self.assertEqual(
                _run("note", str(ws), "n3", "--title", "Alpha Two", "--body", "Body", "--project", "alpha", "--date", "2026-12-22").returncode,
                0,
            )

            # Symlink inside 00 Inbox must be skipped (read-only safety)
            (ws / "00 Inbox" / "2026-12-25-link.md").symlink_to(outside)

            all_res = _run("note-list", str(ws), "--json")
            self.assertEqual(all_res.returncode, 0, all_res.stderr)
            all_data = json.loads(all_res.stdout)
            self.assertEqual(all_data["total"], 3)
            self.assertEqual(all_data["count"], 3)
            self.assertEqual([n["title"] for n in all_data["notes"]], ["Alpha Two", "Beta One", "Alpha One"])

            proj_res = _run("note-list", str(ws), "--project", "alpha", "--limit", "1", "--json")
            self.assertEqual(proj_res.returncode, 0, proj_res.stderr)
            proj_data = json.loads(proj_res.stdout)
            self.assertEqual(proj_data["total"], 2)
            self.assertEqual(proj_data["count"], 1)
            self.assertEqual(proj_data["notes"][0]["title"], "Alpha Two")

            bad_limit = _run("note-list", str(ws), "--limit", "0")
            self.assertNotEqual(bad_limit.returncode, 0)

    def test_help_lists_status_and_note_list(self) -> None:
        res = _run("--help")
        self.assertEqual(res.returncode, 0)
        self.assertIn("status", res.stdout)
        self.assertIn("note-list", res.stdout)


if __name__ == "__main__":
    unittest.main()
