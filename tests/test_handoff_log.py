from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class HandoffLogAndArchiveOrderingTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def test_empty_template_active_project_resolution_and_scoping(self) -> None:
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)

        empty_res = self.call("handoff-log", self.root, "--json")
        self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
        empty_data = json.loads(empty_res.stdout)
        self.assertEqual(empty_data["project"], "alpha")
        self.assertTrue(empty_data["activeExists"])
        self.assertFalse(empty_data["activeRecorded"])
        self.assertEqual(empty_data["snapshotCount"], 0)
        self.assertEqual(empty_data["totalCount"], 0)
        self.assertEqual(empty_data["matchedCount"], 0)
        self.assertEqual(empty_data["items"], [])
        self.assertNotIn(str(self.temp), empty_res.stdout)

        text_empty = self.call("handoff-log", self.root)
        self.assertEqual(text_empty.returncode, 0, text_empty.stderr)
        self.assertIn("Handoff log (alpha): showing 0 of 0 matched", text_empty.stdout)
        self.assertIn("- None.", text_empty.stdout)

        # Unrelated project with corrupt DEPLOY.json does not break scoped handoff-log on alpha
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        (self.root / "10 Projects" / "beta" / "DEPLOY.json").write_text("{corrupt", encoding="utf-8")

        ambig = self.call("handoff-log", self.root)
        self.assertEqual(ambig.returncode, 1)
        self.assertIn("Multiple projects exist", ambig.stderr)

        scoped_ok = self.call("handoff-log", self.root, "alpha", "--json")
        self.assertEqual(scoped_ok.returncode, 0, scoped_ok.stderr)
        self.assertEqual(json.loads(scoped_ok.stdout)["project"], "alpha")

        (self.root / "99 System" / "ACTIVE_PROJECT").write_text("alpha\n", encoding="utf-8")
        active_ok = self.call("handoff-log", self.root, "--json")
        self.assertEqual(active_ok.returncode, 0, active_ok.stderr)
        self.assertEqual(json.loads(active_ok.stdout)["project"], "alpha")

        bad_beta = self.call("handoff-log", self.root, "beta")
        self.assertEqual(bad_beta.returncode, 1)
        self.assertIn("Invalid JSON in deploy record", bad_beta.stderr)

        ghost = self.call("handoff-log", self.root, "ghost")
        self.assertEqual(ghost.returncode, 1)
        self.assertIn("Project does not exist in active projects or archive: ghost", ghost.stderr)

    def test_numeric_ordering_filters_shareable_redaction_and_snapshots(self) -> None:
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)

        # Record 3 handoffs on 2026-12-08, then rename -3 -> -10 to test numeric (-10 > -2 > base) ordering
        for idx in (1, 2, 3):
            self.assertEqual(
                self.call(
                    "handoff",
                    self.root,
                    "demo",
                    "--date",
                    "2026-12-08",
                    "--result",
                    f"Milestone 2026-12-08 #{idx}",
                    "--evidence",
                    f"pytest batch {idx}",
                    "--blocker",
                    "Waiting on staging token" if idx == 2 else "None.",
                    "--next-action",
                    f"Proceed after #{idx}",
                ).returncode,
                0,
            )

        # Rotate #3 into 90 Archive/demo by recording a 2026-12-09 handoff before archiving project
        self.assertEqual(
            self.call(
                "handoff",
                self.root,
                "demo",
                "--date",
                "2026-12-09",
                "--result",
                "Generation 1 final snapshot handoff",
                "--evidence",
                "local check /opt/private/gen1-build",
                "--decision",
                "Freeze gen 1 and archive snapshot",
                "--next-action",
                "Restore or start gen 2",
            ).returncode,
            0,
        )
        archive_dir = self.root / "90 Archive" / "demo"
        (archive_dir / "HANDOFF-2026-12-08-3.md").rename(archive_dir / "HANDOFF-2026-12-08-10.md")

        # Archive project demo on 2026-12-09 -> creates 90 Archive/demo/project-2026-12-09
        self.assertEqual(
            self.call("project-archive", self.root, "demo", "--date", "2026-12-09").returncode,
            0,
        )

        # Archived-only project works with and without --include-snapshots
        archived_only = json.loads(self.call("handoff-log", self.root, "demo", "--json").stdout)
        self.assertFalse(archived_only["activeExists"])
        self.assertEqual(archived_only["snapshotCount"], 1)
        self.assertEqual(
            [item["file"] for item in archived_only["items"]],
            [
                "90 Archive/demo/HANDOFF-2026-12-08-10.md",
                "90 Archive/demo/HANDOFF-2026-12-08-2.md",
                "90 Archive/demo/HANDOFF-2026-12-08.md",
            ],
        )

        # Recreate active demo with a local reference + credentialed URL + active blocker on 2026-12-10
        self.assertEqual(self.call("new", self.root, "demo").returncode, 0)
        self.assertEqual(
            self.call(
                "handoff",
                self.root,
                "demo",
                "--date",
                "2026-12-10",
                "--result",
                "Active gen 2 verified against https://ops:secret@example.invalid/status",
                "--evidence",
                "Report at /Users/alice/private/report.txt",
                "--blocker",
                "Need approval on PR #99",
                "--next-action",
                "Await review",
            ).returncode,
            0,
        )

        full = json.loads(
            self.call("handoff-log", self.root, "demo", "--include-snapshots", "--json").stdout
        )
        self.assertTrue(full["activeExists"])
        self.assertTrue(full["activeRecorded"])
        self.assertEqual(full["snapshotCount"], 1)
        self.assertEqual(full["totalCount"], 5)
        self.assertEqual(full["blockerCount"], 2)
        self.assertEqual(
            [(item["source"], item["file"], item["sequence"]) for item in full["items"]],
            [
                ("active", "10 Projects/demo/HANDOFF.md", None),
                ("archived_project", "90 Archive/demo/project-2026-12-09/HANDOFF.md", 1),
                ("archived_handoff", "90 Archive/demo/HANDOFF-2026-12-08-10.md", 10),
                ("archived_handoff", "90 Archive/demo/HANDOFF-2026-12-08-2.md", 2),
                ("archived_handoff", "90 Archive/demo/HANDOFF-2026-12-08.md", 1),
            ],
        )

        # Date range + blockers-only + limit
        blockers = json.loads(
            self.call(
                "handoff-log",
                self.root,
                "demo",
                "--include-snapshots",
                "--blockers-only",
                "--limit",
                "1",
                "--json",
            ).stdout
        )
        self.assertEqual(blockers["matchedCount"], 2)
        self.assertEqual(blockers["returnedCount"], 1)
        self.assertTrue(blockers["truncated"])
        self.assertEqual(blockers["items"][0]["source"], "active")

        date_filtered = json.loads(
            self.call(
                "handoff-log",
                self.root,
                "demo",
                "--include-snapshots",
                "--since",
                "2026-12-09",
                "--until",
                "2026-12-09",
                "--json",
            ).stdout
        )
        self.assertEqual(date_filtered["matchedCount"], 1)
        self.assertEqual(date_filtered["items"][0]["snapshot"], "project-2026-12-09")

        # Shareable redaction strips local paths & credentials and blocks query oracle probing
        shareable_res = self.call(
            "handoff-log",
            self.root,
            "demo",
            "--include-snapshots",
            "--shareable",
            "--json",
        )
        self.assertEqual(shareable_res.returncode, 0, shareable_res.stderr)
        self.assertNotIn("/Users/alice", shareable_res.stdout)
        self.assertNotIn("/opt/private", shareable_res.stdout)
        self.assertNotIn("ops:secret", shareable_res.stdout)
        self.assertNotIn(str(self.temp), shareable_res.stdout)
        shareable_data = json.loads(shareable_res.stdout)
        self.assertEqual(shareable_data["items"][0]["result"], "[credentialed URL omitted]")
        self.assertEqual(shareable_data["items"][0]["evidence"], "[local reference omitted]")

        for oracle_probe, expected_query in (
            ("/Users/alice", "[local reference omitted]"),
            ("https://ops:secret@example.invalid/status", "[credentialed URL omitted]"),
            ("secret", "secret"),
            ("local reference omitted", "local reference omitted"),
            ("credentialed url omitted", "credentialed url omitted"),
        ):
            probed = json.loads(
                self.call(
                    "handoff-log",
                    self.root,
                    "demo",
                    "--include-snapshots",
                    "--shareable",
                    "--query",
                    oracle_probe,
                    "--json",
                ).stdout
            )
            self.assertEqual(probed["matchedCount"], 0, msg=f"Oracle leaked for {oracle_probe!r}")
            self.assertEqual(probed["filters"]["query"], expected_query)
            self.assertNotIn("/Users/alice", json.dumps(probed))
            self.assertNotIn("ops:secret", json.dumps(probed))

        # Safe query still matches unredacted fields under --shareable
        safe_query = json.loads(
            self.call(
                "handoff-log",
                self.root,
                "demo",
                "--include-snapshots",
                "--shareable",
                "--query",
                "PR #99",
                "--json",
            ).stdout
        )
        self.assertEqual(safe_query["matchedCount"], 1)

        text_shareable = self.call("handoff-log", self.root, "demo", "--include-snapshots", "--shareable")
        self.assertEqual(text_shareable.returncode, 0, text_shareable.stderr)
        self.assertIn("blocker=Need approval on PR #99", text_shareable.stdout)
        self.assertNotIn("/Users/alice", text_shareable.stdout)
        self.assertNotIn("ops:secret", text_shareable.stdout)

        # Validation failures for invalid date range and non-positive limit
        self.assertEqual(
            self.call("handoff-log", self.root, "demo", "--since", "2026-12-10", "--until", "2026-12-09").returncode,
            1,
        )
        self.assertEqual(self.call("handoff-log", self.root, "demo", "--limit", "0").returncode, 1)
        self.assertEqual(self.call("handoff-log", self.root, "demo", "--limit", "-2").returncode, 1)

    def test_monotonic_archive_sequences_invalid_dates_and_voice_lookup_order(self) -> None:
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        handoff_path = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        archive_dir = self.root / "90 Archive" / "demo"

        # 1. Invalid calendar date inside existing HANDOFF.md falls back cleanly during rotation
        handoff_path.write_text(
            "# Latest handoff\n\n"
            "- Date: 2026-02-30\n"
            "- Last verified result: Legacy handoff with bad date.\n"
            "- Evidence: manual edit\n"
            "- Decisions: None recorded.\n"
            "- Open questions or blockers: None.\n"
            "- Next action: Rotate safely.\n",
            encoding="utf-8",
        )
        rot = self.call(
            "handoff",
            self.root,
            "demo",
            "--date",
            "2026-12-09",
            "--result",
            "Clean dated handoff",
            "--evidence",
            "unit test",
            "--next-action",
            "Verify archive fallback",
            "--json",
        )
        self.assertEqual(rot.returncode, 0, rot.stderr)
        rot_data = json.loads(rot.stdout)
        self.assertTrue(rot_data["updated"])
        archived_fallback = Path(rot_data["archivedHandoff"])
        self.assertTrue(archived_fallback.is_file())

        log_after = json.loads(self.call("handoff-log", self.root, "demo", "--json").stdout)
        fallback_entries = [it for it in log_after["items"] if it["source"] == "archived_handoff"]
        self.assertEqual(len(fallback_entries), 1)
        self.assertIsNone(fallback_entries[0]["recordedDate"])
        self.assertIsNotNone(fallback_entries[0]["date"])
        archived_fallback.unlink()

        # 2. Monotonic handoff archive numbering and deduplication across sequence gaps (-10 present, -2..-9 absent)
        h1 = (
            "# Latest handoff\n\n"
            "- Date: 2026-12-09\n"
            "- Last verified result: First archived.\n"
            "- Evidence: e1\n"
            "- Decisions: None.\n"
            "- Open questions or blockers: None.\n"
            "- Next action: n1\n"
        )
        h10 = h1.replace("First archived.", "Tenth archived.")
        archive_dir.mkdir(parents=True, exist_ok=True)
        (archive_dir / "HANDOFF-2026-12-09.md").write_text(h1, encoding="utf-8")
        (archive_dir / "HANDOFF-2026-12-09-10.md").write_text(h10, encoding="utf-8")

        # Re-archiving content identical to -10 reuses -10 rather than creating -2
        handoff_path.write_text(h10, encoding="utf-8")
        dup_arch = aiworkspace.archive_handoff(self.root, "demo", date_str="2026-12-09")
        self.assertEqual(dup_arch.name, "HANDOFF-2026-12-09-10.md")
        self.assertFalse((archive_dir / "HANDOFF-2026-12-09-2.md").exists())

        # Archiving new content allocates -11 (strictly after -10)
        h11 = h1.replace("First archived.", "Eleventh archived.")
        handoff_path.write_text(h11, encoding="utf-8")
        next_arch = aiworkspace.archive_handoff(self.root, "demo", date_str="2026-12-09")
        self.assertEqual(next_arch.name, "HANDOFF-2026-12-09-11.md")

        # 3. Monotonic project-archive numbering after restoring snapshot seq=1 while seq=2 remains
        self.assertEqual(self.call("new", self.root, "cycle").returncode, 0)
        self.assertEqual(
            self.call("project-archive", self.root, "cycle", "--date", "2026-12-09").returncode,
            0,
        )
        self.assertEqual(self.call("new", self.root, "cycle").returncode, 0)
        self.assertEqual(
            self.call("project-archive", self.root, "cycle", "--date", "2026-12-09").returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "project-restore", self.root, "cycle", "--snapshot", "project-2026-12-09"
            ).returncode,
            0,
        )
        rearchived = json.loads(
            self.call("project-archive", self.root, "cycle", "--date", "2026-12-09", "--json").stdout
        )
        self.assertTrue(rearchived["destination"].endswith("90 Archive/cycle/project-2026-12-09-3"))

        # 4. voice-lookup picks numeric latest standalone handoff (-10 over base and -2)
        self.assertEqual(self.call("new", self.root, "voiceproj").returncode, 0)
        vh_id = "VH-20261209-order10"
        self.assertEqual(
            self.call(
                "voice-handoff",
                self.root,
                "voiceproj",
                "--id",
                vh_id,
                "--decision",
                "Numeric order voice check.",
                "--next-action",
                "Check latest rotated path.",
                "--date",
                "2026-12-09",
            ).returncode,
            0,
        )
        vp_handoff = (self.root / "10 Projects" / "voiceproj" / "HANDOFF.md").read_text(encoding="utf-8")
        vp_arch = self.root / "90 Archive" / "voiceproj"
        vp_arch.mkdir(parents=True, exist_ok=True)
        (vp_arch / "HANDOFF-2026-12-09.md").write_text(vp_handoff, encoding="utf-8")
        (vp_arch / "HANDOFF-2026-12-09-2.md").write_text(vp_handoff, encoding="utf-8")
        (vp_arch / "HANDOFF-2026-12-09-10.md").write_text(vp_handoff, encoding="utf-8")
        (self.root / "10 Projects" / "voiceproj" / "HANDOFF.md").write_text(
            aiworkspace.template("HANDOFF.md"), encoding="utf-8"
        )
        looked = aiworkspace.voice_lookup(self.root, vh_id, slug="voiceproj")
        self.assertEqual(looked["handoffFile"], "90 Archive/voiceproj/HANDOFF-2026-12-09-10.md")
        self.assertEqual(looked["archivedHandoff"], "90 Archive/voiceproj/HANDOFF-2026-12-09-10.md")

        # 5. 'None recorded.' blocker normalization and chronological ordering when snapshot recordedDate is older
        self.assertEqual(self.call("new", self.root, "chrono").returncode, 0)
        self.assertEqual(
            self.call(
                "handoff",
                self.root,
                "chrono",
                "--date",
                "2026-12-05",
                "--result",
                "Older snapshot result",
                "--evidence",
                "e-old",
                "--blocker",
                "None recorded.",
                "--next-action",
                "Archive later",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call("project-archive", self.root, "chrono", "--date", "2026-12-10").returncode,
            0,
        )
        chrono_arch = self.root / "90 Archive" / "chrono"
        (chrono_arch / "HANDOFF-2026-12-08.md").write_text(
            "# Latest handoff\n\n"
            "- Date: 2026-12-08\n"
            "- Last verified result: Newer rotated handoff\n"
            "- Evidence: e-new\n"
            "- Decisions: None recorded.\n"
            "- Open questions or blockers: None recorded\n"
            "- Next action: Continue\n",
            encoding="utf-8",
        )
        chrono_log = aiworkspace.handoff_log(self.root, "chrono", include_snapshots=True)
        self.assertEqual(chrono_log["blockerCount"], 0)
        self.assertEqual(
            [(item["date"], item["source"]) for item in chrono_log["items"]],
            [("2026-12-08", "archived_handoff"), ("2026-12-05", "archived_project")],
        )

    def test_malformed_archive_entries_and_symlinks_rejected(self) -> None:
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        archive_dir = self.root / "90 Archive" / "demo"
        archive_dir.mkdir(parents=True, exist_ok=True)

        for bad_name in (
            "HANDOFF-2026-02-30.md",
            "HANDOFF-2026-12-09-0.md",
            "HANDOFF-2026-12-09-1.md",
            "HANDOFF-2026-12-09-02.md",
        ):
            with self.subTest(bad_name=bad_name):
                bad_file = archive_dir / bad_name
                bad_file.write_text("# bad\n", encoding="utf-8")
                res = self.call("handoff-log", self.root, "demo")
                self.assertEqual(res.returncode, 1)
                self.assertIn("Invalid archived handoff filename", res.stderr)
                bad_file.unlink()

        bad_dir = archive_dir / "HANDOFF-2026-12-09.md"
        bad_dir.mkdir()
        res_dir = self.call("handoff-log", self.root, "demo")
        self.assertEqual(res_dir.returncode, 1)
        self.assertIn("Expected a regular file for archived handoff", res_dir.stderr)
        bad_dir.rmdir()

        outside = self.temp / "secret.md"
        outside.write_text("# secret\n", encoding="utf-8")
        sym = archive_dir / "HANDOFF-2026-12-09.md"
        sym.symlink_to(outside)
        res_sym = self.call("handoff-log", self.root, "demo")
        self.assertEqual(res_sym.returncode, 1)
        self.assertIn("symlink", res_sym.stderr.lower())
        sym.unlink()

        root_link = self.temp / "ws-link"
        root_link.symlink_to(self.root)
        res_root_sym = self.call("handoff-log", root_link, "demo")
        self.assertEqual(res_root_sym.returncode, 1)
        self.assertIn("symlink", res_root_sym.stderr.lower())


if __name__ == "__main__":
    unittest.main()
