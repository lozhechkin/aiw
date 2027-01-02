from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from aiwa import aiworkspace
from aiwa import integrations


REQ_HEAD = "a" * 40
OTHER_HEAD = "b" * 40
RES_SHA_1 = "c" * 40
RES_SHA_2 = "d" * 40


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr)


class _FakeGitHub:
    def __init__(
        self,
        *,
        head_sha: str = REQ_HEAD,
        auth_login: str = "owner",
        valid_commits: set[str] | None = None,
        comments: list[dict] | None = None,
        drop_posted_from_readback: bool = False,
    ) -> None:
        self.head_sha = head_sha
        self.auth_login = auth_login
        self.valid_commits = set(valid_commits or {RES_SHA_1, RES_SHA_2})
        self.comments = list(comments or [])
        self.drop_posted_from_readback = drop_posted_from_readback
        self.posted_bodies: list[str] = []
        self._next_id = 1000

    def __call__(self, args, **kwargs):
        if args[:2] != ["gh", "api"]:
            raise AssertionError(f"Unexpected subprocess command: {args}")

        if args == ["gh", "api", "user"]:
            return _completed(stdout=json.dumps({"login": self.auth_login}))

        if len(args) == 3 and args[2] == "repos/owner/repo/pulls/42":
            return _completed(
                stdout=json.dumps(
                    {
                        "number": 42,
                        "title": "[handoff to antigravity] Synthetic task",
                        "html_url": "https://github.com/owner/repo/pull/42",
                        "state": "open",
                        "merged_at": None,
                        "user": {"login": "owner"},
                        "base": {
                            "ref": "main",
                            "repo": {"full_name": "owner/repo"},
                        },
                        "head": {
                            "ref": "docs/task",
                            "sha": self.head_sha,
                            "repo": {"full_name": "owner/repo"},
                        },
                    }
                )
            )

        if "--paginate" in args and "repos/owner/repo/issues/42/comments?per_page=100" in args:
            return _completed(stdout=json.dumps(self.comments))

        if len(args) == 3 and args[2].startswith("repos/owner/repo/git/commits/"):
            sha = args[2].rsplit("/", 1)[-1]
            if sha in self.valid_commits:
                return _completed(stdout=json.dumps({"sha": sha}))
            return _completed(stderr="HTTP 404: Not Found", returncode=1)

        if "--method" in args and "POST" in args and "repos/owner/repo/issues/42/comments" in args:
            payload = json.loads(kwargs["input"])
            body = payload["body"]
            self.posted_bodies.append(body)
            self._next_id += 1
            entry = {
                "id": self._next_id,
                "html_url": f"https://github.com/owner/repo/pull/42#issuecomment-{self._next_id}",
                "created_at": "2026-12-09T16:00:00Z",
                "user": {"login": self.auth_login},
                "body": body,
            }
            if not self.drop_posted_from_readback:
                self.comments.append(entry)
            return _completed(stdout=json.dumps(entry))

        raise AssertionError(f"Unhandled gh api call: {args}")


class InboxReceiptHelpersTests(unittest.TestCase):
    def test_unavailable_existing_result_prevents_another_receipt(self):
        fake = _FakeGitHub()
        arguments = dict(sender="owner", receiver="antigravity")
        with mock.patch.object(integrations.subprocess, "run", side_effect=fake):
            integrations.handoff_result("owner/repo", 42, REQ_HEAD, RES_SHA_1,
                                        allow_without_ack=True, **arguments)
            fake.valid_commits.remove(RES_SHA_1)
            with self.assertRaises(ValueError):
                integrations.handoff_ack("owner/repo", 42, REQ_HEAD, **arguments)
            with self.assertRaises(ValueError):
                integrations.handoff_result("owner/repo", 42, REQ_HEAD, RES_SHA_2,
                                            allow_without_ack=True, **arguments)
        self.assertEqual(len(fake.posted_bodies), 1)

    def test_inbox_ack_dry_run_post_verify_and_idempotent_rerun(self) -> None:
        fake = _FakeGitHub()
        with mock.patch.object(integrations.subprocess, "run", side_effect=fake):
            dry = integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity", dry_run=True)
            self.assertTrue(dry["dryRun"])
            self.assertFalse(dry["posted"])
            self.assertFalse(dry["alreadyPresent"])
            self.assertEqual(fake.posted_bodies, [])

            posted = integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")
            self.assertTrue(posted["posted"])
            self.assertTrue(posted["verifiedReadback"])
            self.assertEqual(posted["status"], "acknowledged")
            self.assertEqual(posted["ackCount"], 1)
            self.assertEqual(fake.posted_bodies, [f"WP58 ACK {REQ_HEAD}"])

            # Second call is strictly idempotent: zero new comments posted.
            rerun = integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")
            self.assertFalse(rerun["posted"])
            self.assertTrue(rerun["alreadyPresent"])
            self.assertEqual(rerun["comment"]["id"], posted["comment"]["id"])
            self.assertEqual(len(fake.posted_bodies), 1)

    def test_inbox_ack_rejects_superseded_head_wrong_login_and_failed_readback(self) -> None:
        superseded = _FakeGitHub(head_sha=OTHER_HEAD)
        with mock.patch.object(integrations.subprocess, "run", side_effect=superseded):
            with self.assertRaisesRegex(ValueError, "head moved"):
                integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")
            self.assertEqual(superseded.posted_bodies, [])

        wrong_login = _FakeGitHub(auth_login="someone-else")
        with mock.patch.object(integrations.subprocess, "run", side_effect=wrong_login):
            with self.assertRaisesRegex(ValueError, "does not match approved receiverLogin"):
                integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")
            self.assertEqual(wrong_login.posted_bodies, [])

        bad_readback = _FakeGitHub(drop_posted_from_readback=True)
        with mock.patch.object(integrations.subprocess, "run", side_effect=bad_readback):
            with self.assertRaisesRegex(ValueError, "readback verification failed"):
                integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")

    def test_inbox_result_requires_ack_verifies_commit_posts_and_prevents_duplicates_or_conflicts(self) -> None:
        fake = _FakeGitHub()
        with mock.patch.object(integrations.subprocess, "run", side_effect=fake):
            # Rejects missing ACK by default.
            with self.assertRaisesRegex(ValueError, "no WP58 ACK"):
                integrations.handoff_result("owner/repo", 42, REQ_HEAD, RES_SHA_1, sender="owner", receiver="antigravity")
            self.assertEqual(fake.posted_bodies, [])

            # Rejects result SHA equal to request head.
            with self.assertRaisesRegex(ValueError, "distinct from the request head"):
                integrations.handoff_result("owner/repo", 42, REQ_HEAD, REQ_HEAD, sender="owner", receiver="antigravity")

            # Post ACK first.
            integrations.handoff_ack("owner/repo", 42, REQ_HEAD, sender="owner", receiver="antigravity")

            # Rejects nonexistent commit SHA before posting.
            with self.assertRaisesRegex(ValueError, "Cannot post WP58 RESULT"):
                integrations.handoff_result(
                    "owner/repo", 42, REQ_HEAD, "e" * 40, sender="owner", receiver="antigravity"
                )
            self.assertEqual(len(fake.posted_bodies), 1)

            # Dry-run validates without posting.
            dry = integrations.handoff_result(
                "owner/repo", 42, REQ_HEAD, RES_SHA_1, sender="owner", receiver="antigravity", dry_run=True
            )
            self.assertTrue(dry["dryRun"])
            self.assertFalse(dry["posted"])
            self.assertTrue(dry["resultCommitVerified"])
            self.assertEqual(len(fake.posted_bodies), 1)

            # Real post succeeds with readback verification.
            posted = integrations.handoff_result(
                "owner/repo", 42, REQ_HEAD, RES_SHA_1, sender="owner", receiver="antigravity"
            )
            self.assertTrue(posted["posted"])
            self.assertTrue(posted["verifiedReadback"])
            self.assertEqual(posted["status"], "verified_result")
            self.assertEqual(posted["resultCommitSha"], RES_SHA_1)
            self.assertEqual(fake.posted_bodies[-1], f"WP58 RESULT {REQ_HEAD} {RES_SHA_1}")

            # Repeat with same result SHA is idempotent.
            rerun = integrations.handoff_result(
                "owner/repo", 42, REQ_HEAD, RES_SHA_1, sender="owner", receiver="antigravity"
            )
            self.assertFalse(rerun["posted"])
            self.assertTrue(rerun["alreadyPresent"])
            self.assertEqual(len(fake.posted_bodies), 2)

            # Repeat with a different result SHA fails rather than posting a conflicting receipt.
            with self.assertRaisesRegex(ValueError, "conflicting result"):
                integrations.handoff_result(
                    "owner/repo", 42, REQ_HEAD, RES_SHA_2, sender="owner", receiver="antigravity"
                )
            self.assertEqual(len(fake.posted_bodies), 2)

    def test_inbox_result_allow_without_ack_and_cli_with_workspace_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            aiworkspace.init(ws)
            aiworkspace.new_project(ws, "demo", github="https://github.com/owner/repo")
            aiworkspace.configure_project_inbox(
                ws,
                slug="demo",
                sender="owner",
                receiver="antigravity",
                receiver_login="owner",
                base_branch="main",
            )

            fake = _FakeGitHub()
            with mock.patch.object(integrations.subprocess, "run", side_effect=fake):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = aiworkspace.main(
                        [
                            "inbox-ack",
                            "--workspace",
                            str(ws),
                            "--project",
                            "demo",
                            "--pr",
                            "42",
                            "--head",
                            REQ_HEAD,
                            "--json",
                        ]
                    )
                self.assertEqual(rc, 0)
                ack_data = json.loads(buf.getvalue())
                self.assertTrue(ack_data["posted"])

                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = aiworkspace.main(
                        [
                            "inbox-result",
                            "--workspace",
                            str(ws),
                            "--project",
                            "demo",
                            "--pr",
                            "42",
                            "--head",
                            REQ_HEAD,
                            "--result-sha",
                            RES_SHA_1,
                            "--json",
                        ]
                    )
                self.assertEqual(rc2, 0)
                res_data = json.loads(buf2.getvalue())
                self.assertTrue(res_data["posted"])
                self.assertEqual(res_data["status"], "verified_result")

        # Separate check: --allow-without-ack works when explicitly requested.
        fake_no_ack = _FakeGitHub()
        with mock.patch.object(integrations.subprocess, "run", side_effect=fake_no_ack):
            res = integrations.handoff_result(
                "owner/repo",
                42,
                REQ_HEAD,
                RES_SHA_1,
                sender="owner",
                receiver="antigravity",
                allow_without_ack=True,
            )
            self.assertTrue(res["posted"])
            self.assertEqual(res["status"], "verified_result")
            self.assertEqual(fake_no_ack.posted_bodies, [f"WP58 RESULT {REQ_HEAD} {RES_SHA_1}"])


if __name__ == "__main__":
    unittest.main()
