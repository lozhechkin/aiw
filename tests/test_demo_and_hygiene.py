from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
CLI_REFERENCE = REPO_ROOT / "docs" / "CLI-REFERENCE.md"

INTERNAL_JARGON_RE = re.compile(r"\b(?:WP\d{2,3}|T-\d{3,4})\b")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


class TestDemoAndCliHygiene(unittest.TestCase):
    def test_demo_ephemeral_text_and_json(self) -> None:
        res_txt = _run("demo")
        self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
        self.assertIn("AIWA 10-Second Offline Demo", res_txt.stdout)
        self.assertIn("Model B picked up exact state", res_txt.stdout)
        self.assertIn("cleaned up automatically", res_txt.stdout)

        res_json = _run("demo", "--json")
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        payload = json.loads(res_json.stdout)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["kept"])
        self.assertIsNone(payload["workspace"])
        self.assertEqual(payload["project"], "demo")
        self.assertEqual(payload["noteCount"], 1)
        self.assertTrue(payload["status"]["checkOk"])

    def test_demo_keep_writes_valid_workspace_and_refuses_overwrite_or_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "kept-demo"
            res = _run("demo", "--keep", str(target), "--json")
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["kept"])
            self.assertEqual(payload["workspace"], str(target))
            self.assertTrue((target / "10 Projects" / "demo" / "HANDOFF.md").is_file())
            self.assertEqual(_run("check", str(target)).returncode, 0)

            # Refuses existing destination
            dup = _run("demo", "--keep", str(target))
            self.assertNotEqual(dup.returncode, 0)

            # Refuses symlink destination
            link = Path(td) / "link-demo"
            link.symlink_to(Path(td) / "nonexistent-target")
            sym = _run("demo", "--keep", str(link))
            self.assertNotEqual(sym.returncode, 0)

    def test_public_cli_help_and_reference_have_no_internal_wp_or_task_ids(self) -> None:
        for cmd in (["--help"], ["inbox-check", "--help"], ["inbox-lookup", "--help"], ["inbox-ack", "--help"], ["inbox-result", "--help"]):
            res = _run(*cmd)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIsNone(
                INTERNAL_JARGON_RE.search(res.stdout),
                f"Internal ID leaked in {' '.join(cmd)}: {res.stdout}",
            )

        ref_text = CLI_REFERENCE.read_text(encoding="utf-8")
        self.assertIsNone(
            INTERNAL_JARGON_RE.search(ref_text),
            "Internal WP/T-NNN ID leaked in docs/CLI-REFERENCE.md",
        )

    def test_help_highlights_five_core_daily_commands(self) -> None:
        res = _run("--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Core daily commands", res.stdout)
        for cmd in ("demo", "setup", "status", "start", "close"):
            self.assertIn(cmd, res.stdout)


if __name__ == "__main__":
    unittest.main()
