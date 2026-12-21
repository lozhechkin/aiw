from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
COS_DIR = REPO_ROOT / "modules" / "personal-chief-of-staff"
CLI = COS_DIR / "chief_of_staff.py"
EXAMPLES = COS_DIR / "examples"

sys.path.insert(0, str(COS_DIR))
from cos.brief import compose_morning_brief, render_morning_brief_markdown  # noqa: E402
from cos.gtd import GtdStore, sync_workspace_tasks  # noqa: E402
from cos.meeting_brief import build_meeting_briefs  # noqa: E402
from cos.radar import scan_commitments  # noqa: E402


class PersonalChiefOfStaffTests(unittest.TestCase):
    def test_gtd_sqlite_0600_and_tasks_md_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "gtd.db"
            with GtdStore(db) as store:
                synced = sync_workspace_tasks(EXAMPLES / "sample-workspace", store)
                self.assertEqual(synced, 4)
                items = {i["id"]: i for i in store.list_items()}
                self.assertEqual(items["design-launch:T-01"]["bucket"], "focus")
                self.assertEqual(items["design-launch:T-02"]["due_date"], "2026-12-19")
                self.assertEqual(items["design-launch:T-03"]["bucket"], "waiting")
                self.assertEqual(items["design-launch:T-04"]["bucket"], "done")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.lstat(db).st_mode), 0o600)

            link = Path(td) / "link.db"
            link.symlink_to(db)
            with self.assertRaises(ValueError):
                GtdStore(link)

    def test_commitments_radar_filters_automated_and_enforces_draft_first(self) -> None:
        now = datetime.datetime(2026, 12, 21, 8, 30, tzinfo=datetime.timezone.utc)
        rep = scan_commitments(EXAMPLES / "messages.example.json", now=now, stale_hours=48.0)
        self.assertTrue(rep["draft_first_enforced"])
        self.assertEqual(rep["filtered_automated_count"], 1)
        self.assertEqual(len(rep["needs_reply"]), 1)
        self.assertTrue(rep["needs_reply"][0]["overdue"])
        self.assertTrue(rep["needs_reply"][0]["draft_reply"]["draft_only"])
        self.assertFalse(rep["needs_reply"][0]["draft_reply"]["auto_send"])
        self.assertEqual(len(rep["owner_promises"]), 1)
        self.assertEqual(len(rep["waiting_on_others"]), 1)
        self.assertTrue(rep["waiting_on_others"][0]["draft_followup"]["draft_only"])

    def test_meeting_brief_joins_context_and_fails_closed_on_secret_wiki(self) -> None:
        now = datetime.datetime(2026, 12, 21, 8, 30, tzinfo=datetime.timezone.utc)
        radar = scan_commitments(EXAMPLES / "messages.example.json", now=now)
        with tempfile.TemporaryDirectory() as td:
            with GtdStore(Path(td) / "gtd.db") as store:
                sync_workspace_tasks(EXAMPLES / "sample-workspace", store)
                items = store.list_items()
        briefs = build_meeting_briefs(
            EXAMPLES / "calendar.example.json",
            items,
            radar,
            wiki_dir=EXAMPLES / "sample-wiki",
        )
        self.assertEqual(len(briefs), 1)
        mb = briefs[0]
        self.assertEqual(len(mb["linked_tasks"]), 3)
        self.assertGreaterEqual(len(mb["linked_commitments"]), 2)
        self.assertEqual(len(mb["wiki_context"]), 1)
        self.assertEqual(mb["wiki_context"][0]["file"], "design-launch-notes.md")
        self.assertNotIn("Private Compensation", json.dumps(mb))
        self.assertTrue(mb["draft_agenda"]["draft_only"])

    def test_cli_demo_markdown_and_json_run_offline(self) -> None:
        res_json = subprocess.run(
            [sys.executable, str(CLI), "demo", "--format", "json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        data = json.loads(res_json.stdout)
        self.assertEqual(data["schema"], "aiwa-morning-brief-v1")
        self.assertTrue(data["draft_first_enforced"])
        self.assertEqual(data["summary_counts"]["overdue_tasks"], 1)
        self.assertEqual(data["summary_counts"]["meetings"], 1)

        res_md = subprocess.run(
            [sys.executable, str(CLI), "demo", "--format", "markdown"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_md.returncode, 0, res_md.stderr)
        self.assertIn("Draft-First Safety", res_md.stdout)
        self.assertIn("Design Launch Sync", res_md.stdout)


if __name__ == "__main__":
    unittest.main()
