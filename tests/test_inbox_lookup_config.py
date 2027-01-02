import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class InboxLookupAndConfigTests(unittest.TestCase):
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

    def _make_pr(self, number, sha, sender="owner", receiver="antigravity", base_ref="main", head_repo="owner/repo"):
        return {
            "number": number,
            "title": f"[handoff to {receiver}] Task batch",
            "html_url": f"https://github.com/owner/repo/pull/{number}",
            "state": "open",
            "merged_at": None,
            "user": {"login": sender},
            "base": {"ref": base_ref, "repo": {"full_name": "owner/repo"}},
            "head": {"ref": f"handoff-{number}", "sha": sha, "repo": {"full_name": head_repo}},
        }

    def test_dev09_single_handoff_lookup_distinguishes_all_five_states(self):
        sha_old = "1" * 40
        sha_cur = "2" * 40
        sha_new = "3" * 40
        sha_res = "4" * 40
        sha_missing = "5" * 40

        # 1. Pending (including an answer for an OLD revision -> must NOT complete current revision)
        pr_cur = self._make_pr(34, sha_cur)
        old_answer_comments = [
            {
                "id": 1, "html_url": "https://github.com/owner/repo/pull/34#c1",
                "created_at": "2026-12-09T01:00:00Z", "user": {"login": "owner"},
                "body": f"WP58 RESULT {sha_old} {sha_res}",
            },
        ]
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr_cur), ""),
            subprocess.CompletedProcess([], 0, json.dumps(old_answer_comments), ""),
        ]):
            pending = aiworkspace.integrations.handoff_lookup(
                "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
            )
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["resultCommitUrl"])

        # 2. Acknowledged
        ack_comments = [
            {
                "id": 2, "html_url": "https://github.com/owner/repo/pull/34#c2",
                "created_at": "2026-12-09T02:00:00Z", "user": {"login": "owner"},
                "body": f"WP58 ACK {sha_cur}",
            },
        ]
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr_cur), ""),
            subprocess.CompletedProcess([], 0, json.dumps(ack_comments), ""),
        ]):
            acked = aiworkspace.integrations.handoff_lookup(
                "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
            )
        self.assertEqual(acked["status"], "acknowledged")
        self.assertEqual(len(acked["ackComments"]), 1)

        # 3. Verified result (reports commit URL and receipt comment URL)
        res_comments = ack_comments + [
            {
                "id": 3, "html_url": "https://github.com/owner/repo/pull/34#c3",
                "created_at": "2026-12-09T03:00:00Z", "user": {"login": "owner"},
                "body": f"WP58 RESULT {sha_cur} {sha_res}",
            },
        ]
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr_cur), ""),
            subprocess.CompletedProcess([], 0, json.dumps(res_comments), ""),
            subprocess.CompletedProcess([], 0, json.dumps({"sha": sha_res}), ""),
        ]):
            verified = aiworkspace.integrations.handoff_lookup(
                "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
            )
        self.assertEqual(verified["status"], "verified_result")
        self.assertEqual(verified["resultCommitSha"], sha_res)
        self.assertEqual(verified["resultCommitUrl"], f"https://github.com/owner/repo/commit/{sha_res}")
        self.assertEqual(verified["resultCommentUrl"], "https://github.com/owner/repo/pull/34#c3")
        text_out = aiworkspace.format_handoff_lookup_text(verified)
        self.assertIn(verified["resultCommitUrl"], text_out)
        self.assertIn(verified["resultCommentUrl"], text_out)

        # 4. Unavailable result (result commit cannot be fetched -> NOT verified_result)
        missing_comments = [
            {
                "id": 4, "html_url": "https://github.com/owner/repo/pull/34#c4",
                "created_at": "2026-12-09T04:00:00Z", "user": {"login": "owner"},
                "body": f"WP58 RESULT {sha_cur} {sha_missing}",
            },
        ]
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr_cur), ""),
            subprocess.CompletedProcess([], 0, json.dumps(missing_comments), ""),
            subprocess.CompletedProcess([], 1, "", "HTTP 404 Not Found"),
        ]):
            unavail = aiworkspace.integrations.handoff_lookup(
                "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
            )
        self.assertEqual(unavail["status"], "unavailable_result")
        self.assertEqual(len(unavail["unverifiedResultComments"]), 1)
        self.assertIsNone(unavail["resultCommitUrl"])

        # 5. Superseded request (PR head advanced to sha_new -> never completes sha_cur)
        pr_new = self._make_pr(34, sha_new)
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr_new), ""),
        ]):
            superseded = aiworkspace.integrations.handoff_lookup(
                "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
            )
        self.assertEqual(superseded["status"], "superseded")
        self.assertEqual(superseded["expectedHeadSha"], sha_cur)
        self.assertEqual(superseded["currentHeadSha"], sha_new)

        # Trust rules reject fork PRs
        fork_pr = self._make_pr(34, sha_cur, head_repo="attacker/repo")
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(fork_pr), "",
        )):
            with self.assertRaisesRegex(ValueError, "does not match approved handoff"):
                aiworkspace.integrations.handoff_lookup(
                    "owner/repo", 34, sha_cur, sender="owner", receiver="antigravity"
                )

    def test_reconfiguration_preserves_project_metadata_and_receiver_login(self):
        self.assertEqual(self.call("setup", self.root, "alpha", "--github", "https://github.com/owner/demo").returncode, 0)
        cfg = self.root / "10 Projects" / "alpha" / "project.json"
        data = json.loads(cfg.read_text())
        data["layout"] = {"version": 1}
        cfg.write_text(json.dumps(data))
        args = ("inbox-config", self.root, "alpha", "--sender", "owner", "--receiver", "agent")
        self.assertEqual(self.call(*args, "--receiver-login", "reviewer").returncode, 0)
        self.assertEqual(self.call(*args).returncode, 0)
        updated = json.loads(cfg.read_text())
        self.assertEqual(updated["inbox"]["receiverLogin"], "reviewer")
        self.assertEqual(updated["layout"], data["layout"])

    def test_dev14_persistent_inbox_config_idempotency_local_isolation_and_preview(self):
        repo_url = "https://github.com/owner/repo"
        self.assertEqual(self.call("setup", self.root, "alpha", "--github", repo_url).returncode, 0)
        self.assertEqual(self.call("new", self.root, "local-only").returncode, 0)

        # Enable inbox on alpha twice (idempotent on second run)
        en1 = self.call(
            "inbox-config", self.root, "alpha",
            "--sender", "owner", "--receiver", "antigravity", "--base", "main", "--json",
        )
        self.assertEqual(en1.returncode, 0, en1.stderr)
        en1_data = json.loads(en1.stdout)
        self.assertTrue(en1_data["updated"])
        self.assertEqual(en1_data["inbox"]["repository"], "owner/repo")

        cfg_bytes = (self.root / "10 Projects" / "alpha" / "project.json").read_bytes()
        en2 = self.call(
            "inbox-config", self.root, "alpha",
            "--sender", "owner", "--receiver", "antigravity", "--base", "main", "--json",
        )
        self.assertEqual(en2.returncode, 0, en2.stderr)
        self.assertFalse(json.loads(en2.stdout)["updated"])
        self.assertEqual((self.root / "10 Projects" / "alpha" / "project.json").read_bytes(), cfg_bytes)

        # Read settings back in a fresh process; local-only stays local
        shown_alpha = json.loads(self.call("inbox-config", self.root, "alpha", "--show", "--json").stdout)
        self.assertTrue(shown_alpha["configured"])
        self.assertEqual(shown_alpha["inbox"]["receiver"], "antigravity")

        shown_local = json.loads(self.call("inbox-config", self.root, "local-only", "--show", "--json").stdout)
        self.assertFalse(shown_local["configured"])
        self.assertIsNone(shown_local["inbox"])
        self.assertNotIn("inbox", json.loads((self.root / "10 Projects" / "local-only" / "project.json").read_text()))

        # Previewing a change of receiver shows exact diff without mutating project.json
        preview_change = self.call(
            "inbox-config", self.root, "alpha", "--receiver", "codex", "--dry-run", "--json"
        )
        self.assertEqual(preview_change.returncode, 0, preview_change.stderr)
        preview_data = json.loads(preview_change.stdout)
        self.assertTrue(preview_data["dryRun"])
        self.assertFalse(preview_data["updated"])
        self.assertEqual(preview_data["changes"], [{"field": "receiver", "before": "antigravity", "after": "codex"}])
        self.assertEqual((self.root / "10 Projects" / "alpha" / "project.json").read_bytes(), cfg_bytes)

        # Offline discovery (inbox-check and inbox-lookup) reuses saved project.json settings
        sha = "a" * 40
        pr = self._make_pr(40, sha)
        buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps([pr]), ""),
            subprocess.CompletedProcess([], 0, json.dumps([]), ""),
        ]), contextlib.redirect_stdout(buf):
            code = aiworkspace.main(["inbox-check", "--workspace", str(self.root), "--project", "alpha", "--json"])
        self.assertEqual(code, 0)
        inbox_data = json.loads(buf.getvalue())
        self.assertEqual(inbox_data["repository"], "owner/repo")
        self.assertEqual(inbox_data["receiver"], "antigravity")
        self.assertEqual(inbox_data["pendingCount"], 1)

        buf2 = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(pr), ""),
            subprocess.CompletedProcess([], 0, json.dumps([]), ""),
        ]), contextlib.redirect_stdout(buf2):
            code2 = aiworkspace.main([
                "inbox-lookup", "--workspace", str(self.root), "--project", "alpha",
                "--pr", "40", "--head", sha, "--json",
            ])
        self.assertEqual(code2, 0)
        self.assertEqual(json.loads(buf2.getvalue())["status"], "pending")

        # Rerun setup preserves saved inbox config
        self.assertEqual(self.call("setup", self.root, "alpha", "--github", repo_url).returncode, 0)
        self.assertEqual(
            json.loads(self.call("inbox-config", self.root, "alpha", "--show", "--json").stdout)["inbox"]["receiver"],
            "antigravity",
        )


if __name__ == "__main__":
    unittest.main()
