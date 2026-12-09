import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class StatusCardsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True, text=True, env=self.env,
        )

    def test_dev11_single_project_status_card_links_missing_date_determinism_and_no_local_paths(self):
        repo_url = "https://github.com/example/alpha-repo"
        self.assertEqual(self.call("setup", self.root, "alpha", "--github", repo_url).returncode, 0)
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)

        # Populate alpha PROJECT.md with external links + a local path that MUST be excluded
        alpha_dir = self.root / "10 Projects" / "alpha"
        (alpha_dir / "PROJECT.md").write_text(
            "# alpha\n\n"
            "## Goal\n\n"
            "Deliver mobile status summaries.\n\n"
            "## Working material\n\n"
            "- [Design Spec](https://docs.google.com/document/d/spec123)\n"
            "- Local scratch: /Users/alice/private/local.txt\n"
            "- https://example.com/runbook\n\n"
            "## Code repository\n\n"
            f"{repo_url}\n",
            encoding="utf-8",
        )
        # Leave Date blank in HANDOFF.md to test explicit missing-date handling
        (alpha_dir / "HANDOFF.md").write_text(
            "# Latest handoff\n\n"
            "- Date:\n"
            "- Last verified result: Card parser implemented.\n"
            "- Evidence: /Users/example/Private Notes/check.txt\n"
            "- Decisions: Exclude machine-local paths.\n"
            "- Open questions or blockers: Confirm phone font sizing.\n"
            "- Next action: Publish index page.\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self.call(
                "task-add", self.root, "alpha",
                "--task", "Review mobile layout",
                "--owner", "Owner",
                "--evidence", "Screenshot",
                "--status", "In Progress",
                "--next-action", "Check on iOS",
            ).returncode,
            0,
        )

        public_card = self.call("status-card", self.root, "alpha", "--json")
        self.assertNotIn("Private Notes", public_card.stdout)
        self.assertEqual(json.loads(public_card.stdout)["evidence"], "[local reference omitted]")

        # Render only alpha from two-project fixture; identical inputs produce identical output
        card1_md = self.call("status-card", self.root, "alpha")
        card2_md = self.call("status-card", self.root, "alpha")
        self.assertEqual(card1_md.returncode, 0, card1_md.stderr)
        self.assertEqual(card1_md.stdout, card2_md.stdout)
        md = card1_md.stdout
        self.assertIn("# alpha — Status card", md)
        self.assertNotIn("beta", md)
        self.assertIn("missing (no ISO date recorded)", md)
        self.assertIn("[Design Spec](https://docs.google.com/document/d/spec123)", md)
        self.assertIn("https://example.com/runbook", md)
        self.assertIn(repo_url, md)
        self.assertIn("Confirm phone font sizing.", md)
        self.assertIn("Publish index page.", md)
        # Machine-local paths MUST NOT appear in shareable card
        self.assertNotIn(str(self.temp), md)
        self.assertNotIn("/Users/alice/private/local.txt", md)

        card_json = json.loads(self.call("status-card", self.root, "alpha", "--json").stdout)
        self.assertIsNone(card_json["lastUpdated"])
        self.assertEqual(card_json["lastUpdatedStatus"], "missing")
        self.assertEqual(len(card_json["openWork"]), 1)
        self.assertEqual([l["url"] for l in card_json["links"]], [
            "https://docs.google.com/document/d/spec123",
            "https://example.com/runbook",
            repo_url,
        ])
        self.assertNotIn(str(self.temp), json.dumps(card_json))

    def test_dev12_selected_project_status_index_freshness_and_separate_observation_date(self):
        self.assertEqual(self.call("setup", self.root, "fresh-proj").returncode, 0)
        self.assertEqual(self.call("new", self.root, "stale-proj").returncode, 0)
        self.assertEqual(self.call("new", self.root, "excluded-proj").returncode, 0)

        self.assertEqual(
            self.call(
                "handoff", self.root, "fresh-proj",
                "--result", "Fresh milestone verified.",
                "--evidence", "CI",
                "--next-action", "Ship next slice.",
                "--date", "2026-12-08",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.call(
                "handoff", self.root, "stale-proj",
                "--result", "Old milestone verified.",
                "--evidence", "CI",
                "--next-action", "Check staleness.",
                "--date", "2026-11-20",
            ).returncode,
            0,
        )

        # Select ONLY fresh-proj and stale-proj out of three projects
        idx_json_res = self.call(
            "status-index", self.root,
            "--project", "fresh-proj",
            "--project", "stale-proj",
            "--observed-at", "2026-12-09",
            "--stale-days", "7",
            "--card-base-url", "https://cards.example.com/aiwa",
            "--json",
        )
        self.assertEqual(idx_json_res.returncode, 0, idx_json_res.stderr)
        idx = json.loads(idx_json_res.stdout)
        self.assertEqual(idx["observedDate"], "2026-12-09")
        self.assertEqual(idx["selectedProjects"], ["fresh-proj", "stale-proj"])
        by_proj = {entry["project"]: entry for entry in idx["entries"]}
        self.assertNotIn("excluded-proj", by_proj)
        self.assertEqual(by_proj["fresh-proj"]["freshness"], "fresh")
        self.assertEqual(by_proj["fresh-proj"]["lastProjectUpdate"], "2026-12-08")
        self.assertEqual(by_proj["fresh-proj"]["cardLink"], "https://cards.example.com/aiwa/fresh-proj.md")
        self.assertEqual(by_proj["stale-proj"]["freshness"], "stale")
        self.assertEqual(by_proj["stale-proj"]["ageDays"], 19)

        idx_md = self.call(
            "status-index", self.root,
            "--project", "fresh-proj",
            "--project", "stale-proj",
            "--observed-at", "2026-12-09",
            "--stale-days", "7",
            "--card-base-url", "https://cards.example.com/aiwa",
        )
        self.assertEqual(idx_md.returncode, 0, idx_md.stderr)
        self.assertIn("**Observation date:** 2026-12-09", idx_md.stdout)
        self.assertIn("**Last project update:** 2026-12-08", idx_md.stdout)
        self.assertIn("**Last project update:** 2026-11-20", idx_md.stdout)
        self.assertIn("[fresh-proj](https://cards.example.com/aiwa/fresh-proj.md)", idx_md.stdout)
        self.assertIn("stale (19d > 7d)", idx_md.stdout)
        self.assertNotIn("excluded-proj", idx_md.stdout)
        self.assertNotIn(str(self.temp), idx_md.stdout)

    def test_selected_reports_do_not_depend_on_other_project_records(self):
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        (self.root / "10 Projects" / "beta" / "DEPLOY.json").write_text("unfinished", encoding="utf-8")
        for args in (("status-card", self.root, "alpha"), ("status-index", self.root, "--project", "alpha")):
            reply = self.call(*args)
            self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertNotEqual(self.call("check", self.root).returncode, 0)

    def test_credentialed_urls_redacted_and_output_path_guards(self):
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)
        alpha_dir = self.root / "10 Projects" / "alpha"
        (alpha_dir / "HANDOFF.md").write_text(
            "# Latest handoff\n\n"
            "- Date: 2026-12-09\n"
            "- Last verified result: Checked staging feed.\n"
            "- Evidence: Fetched https://deploy_user:secret_token_99@internal.example.com/status\n"
            "- Decisions: Keep credentials out of shareable summaries.\n"
            "- Open questions or blockers: Rotate HtTpS://token_abc@git.example.com/org/repo\n"
            "- Next action: Publish sanitized card.\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self.call(
                "task-add", self.root, "alpha",
                "--task", "Audit https://bot:pass123@ci.example.com/job/1",
                "--owner", "Owner",
                "--evidence", "Log",
                "--status", "Open",
                "--next-action", "Remove inline token",
            ).returncode,
            0,
        )

        card_res = self.call("status-card", self.root, "alpha", "--json")
        self.assertEqual(card_res.returncode, 0, card_res.stderr)
        self.assertNotIn("secret_token_99", card_res.stdout)
        self.assertNotIn("token_abc", card_res.stdout)
        self.assertNotIn("pass123", card_res.stdout)
        card_data = json.loads(card_res.stdout)
        self.assertEqual(card_data["evidence"], "[credentialed URL omitted]")
        self.assertEqual(card_data["blocker"], "[credentialed URL omitted]")
        self.assertEqual(card_data["openWork"][0]["task"], "[credentialed URL omitted]")

        idx_res = self.call("status-index", self.root, "--project", "alpha", "--observed-at", "2026-12-09")
        self.assertEqual(idx_res.returncode, 0, idx_res.stderr)
        self.assertNotIn("token_abc", idx_res.stdout)
        self.assertIn("[credentialed URL omitted]", idx_res.stdout)

        # Missing project slug gives clean error
        missing_proj = self.call("status-card", self.root, "nonexistent")
        self.assertEqual(missing_proj.returncode, 1)
        self.assertIn("Project does not exist: nonexistent", missing_proj.stderr)

        # --output idempotency, CRLF normalization, and symlink/directory rejection
        out_dir = self.temp / "cards-out"
        out_dir.mkdir()
        card_file = out_dir / "alpha.md"
        self.assertEqual(self.call("status-card", self.root, "alpha", "--output", card_file).returncode, 0)
        mtime1 = card_file.stat().st_mtime_ns
        self.assertEqual(self.call("status-card", self.root, "alpha", "--output", card_file).returncode, 0)
        self.assertEqual(card_file.stat().st_mtime_ns, mtime1)

        # CRLF drift in existing output file is rewritten back to LF
        lf_bytes = card_file.read_bytes()
        self.assertNotIn(b"\r", lf_bytes)
        card_file.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
        self.assertEqual(self.call("status-card", self.root, "alpha", "--output", card_file).returncode, 0)
        self.assertEqual(card_file.read_bytes(), lf_bytes)

        # Symlink pointing to an already-matching file is still rejected on both status-card and status-index
        sym_card = out_dir / "sym-alpha.md"
        sym_card.symlink_to(card_file)
        sym_card_res = self.call("status-card", self.root, "alpha", "--output", sym_card)
        self.assertEqual(sym_card_res.returncode, 1)
        self.assertIn("symlink", sym_card_res.stderr.lower())

        idx_file = out_dir / "index.md"
        self.assertEqual(
            self.call("status-index", self.root, "--project", "alpha", "--observed-at", "2026-12-09", "--output", idx_file).returncode,
            0,
        )
        sym_idx = out_dir / "sym-index.md"
        sym_idx.symlink_to(idx_file)
        sym_idx_res = self.call(
            "status-index", self.root, "--project", "alpha", "--observed-at", "2026-12-09", "--output", sym_idx
        )
        self.assertEqual(sym_idx_res.returncode, 1)
        self.assertIn("symlink", sym_idx_res.stderr.lower())

        # Directory passed to --output fails cleanly without traceback
        dir_out_res = self.call("status-card", self.root, "alpha", "--output", out_dir)
        self.assertEqual(dir_out_res.returncode, 1)
        self.assertIn("regular file", dir_out_res.stderr)


if __name__ == "__main__":
    unittest.main()
