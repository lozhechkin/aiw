import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import integrations


def document(text, revision):
    return {"revisionId": revision, "tabs": [{
        "tabProperties": {"tabId": "tab"},
        "documentTab": {"body": {"content": [
            {"paragraph": {"elements": [{"textRun": {"content": text}}]}},
        ]}},
    }]}


def rich_document(trailing_text, revision, include_image=True):
    inline_elements = [{"textRun": {"content": "Diagram: "}}]
    if include_image:
        inline_elements.append({"inlineObjectElement": {"inlineObjectId": "kix.img1"}})
    inline_elements.extend([
        {"richLink": {"richLinkProperties": {"uri": "https://github.com/example/pilot"}}},
        {"textRun": {"content": "\n"}},
    ])
    return {"revisionId": revision, "tabs": [{
        "tabProperties": {"tabId": "tab", "title": "Overview"},
        "documentTab": {"body": {"content": [
            {"sectionBreak": {}},
            {"paragraph": {"elements": [{"textRun": {"content": "Header\n"}}]}},
            {"table": {"tableRows": [{
                "tableCells": [
                    {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Task\n"}}]}}]},
                    {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Done\n"}}]}}]},
                ],
            }]}},
            {"tableOfContents": {"content": [
                {"paragraph": {"elements": [{"textRun": {"content": "1. Overview\n"}}]}},
            ]}},
            {"paragraph": {"elements": inline_elements}},
            {"paragraph": {"elements": [{"textRun": {"content": trailing_text}}]}},
        ]}},
    }]}


class DocsTests(unittest.TestCase):
    def test_append_uses_expected_revision_and_reads_back(self):
        with patch.object(integrations, "docs_request", side_effect=[
            document("before\n", "one"), {}, document("before\nновый текст\n", "two"),
        ]) as request:
            result = integrations.append_document("doc", "one", "новый текст\n")
        self.assertEqual(result, {"revision": "two", "verified": True})
        request.assert_any_call("doc", ":batchUpdate", {
            "writeControl": {"requiredRevisionId": "one"},
            "requests": [{"insertText": {
                "endOfSegmentLocation": {"tabId": "tab"}, "text": "\nновый текст",
            }}],
        })
        self.assertEqual(request.call_count, 3)

    def test_stale_revision_stops_before_mutation(self):
        with patch.object(integrations, "docs_request", return_value=document("before\n", "two")) as request:
            with self.assertRaisesRegex(ValueError, "revision changed"):
                integrations.append_document("doc", "one", "new")
        request.assert_called_once_with("doc", "?includeTabsContent=true")

    def test_readback_mismatch_is_reported(self):
        with patch.object(integrations, "docs_request", side_effect=[
            document("before\n", "one"), {}, document("unexpected\n", "two"),
        ]) as request:
            with self.assertRaisesRegex(ValueError, "readback differs"):
                integrations.append_document("doc", "one", "new")
        self.assertEqual(request.call_count, 3)

    def test_unsupported_tabs_fail_before_mutation(self):
        snapshot = document("before\n", "one")
        snapshot["tabs"].append({})
        with patch.object(integrations, "docs_request", return_value=snapshot) as request:
            with self.assertRaisesRegex(ValueError, "one tab"):
                integrations.append_document("doc", "one", "new")
        request.assert_called_once_with("doc", "?includeTabsContent=true")

    def test_invalid_document_id_stops_before_network(self):
        with patch.object(integrations, "build_opener") as opener:
            with self.assertRaisesRegex(ValueError, "document ID"):
                integrations.docs_request("../other", "")
        opener.assert_not_called()

    def test_permission_and_not_found_http_errors_are_visible(self):
        class FailingOpener:
            def __init__(self, code):
                self.code = code

            def open(self, *args, **kwargs):
                raise HTTPError("https://docs.googleapis.com/v1/documents/doc", self.code, "err", {}, io.BytesIO(b""))

        with patch.dict(os.environ, {"AIWORKSPACE_GOOGLE_ACCESS_TOKEN": "token"}):
            with patch.object(integrations, "build_opener", return_value=FailingOpener(403)):
                with self.assertRaisesRegex(ValueError, r"permission denied \(HTTP 403\)"):
                    integrations.docs_request("doc", "?includeTabsContent=true")
            with patch.object(integrations, "build_opener", return_value=FailingOpener(401)):
                with self.assertRaisesRegex(ValueError, r"permission denied \(HTTP 401\)"):
                    integrations.docs_request("doc", ":batchUpdate", {"requests": []})
            with patch.object(integrations, "build_opener", return_value=FailingOpener(404)):
                with self.assertRaisesRegex(ValueError, r"not found \(HTTP 404\)"):
                    integrations.docs_request("doc", "?includeTabsContent=true")

    def test_rich_document_survives_append_and_detects_structure_loss(self):
        before = rich_document("Summary\n", "rev-1", include_image=True)
        after_ok = rich_document("Summary\nNext step\n", "rev-2", include_image=True)
        with patch.object(integrations, "docs_request", side_effect=[before, {}, after_ok]):
            result = integrations.append_document("doc", "rev-1", "Next step\n")
        self.assertEqual(result, {"revision": "rev-2", "verified": True})

        after_lost_image = rich_document("Summary\nNext step\n", "rev-2", include_image=False)
        with patch.object(integrations, "docs_request", side_effect=[before, {}, after_lost_image]):
            with self.assertRaisesRegex(ValueError, "rich content structure changed"):
                integrations.append_document("doc", "rev-1", "Next step\n")

    def test_multi_tab_and_nested_child_tabs_support(self):
        multi = {
            "revisionId": "r1",
            "tabs": [{
                "tabProperties": {"tabId": "t.main", "title": "Main"},
                "documentTab": {"body": {"content": [
                    {"paragraph": {"elements": [{"textRun": {"content": "Main text\n"}}]}},
                ]}},
                "childTabs": [{
                    "tabProperties": {"tabId": "t.child", "title": "Child"},
                    "documentTab": {"body": {"content": [
                        {"paragraph": {"elements": [{"textRun": {"content": "Child text\n"}}]}},
                    ]}},
                }],
            }],
        }
        multi_after = json.loads(json.dumps(multi))
        multi_after["revisionId"] = "r2"
        multi_after["tabs"][0]["childTabs"][0]["documentTab"]["body"]["content"][0]["paragraph"]["elements"][0]["textRun"]["content"] = "Child text\nAppended\n"

        with patch.object(integrations, "docs_request", return_value=multi):
            all_tabs = integrations.document_tabs("doc")
            self.assertEqual([t["tab_id"] for t in all_tabs["tabs"]], ["t.main", "t.child"])
            self.assertEqual(all_tabs["tabs"][1]["parent_tab_id"], "t.main")
            child_snap = integrations.document_snapshot("doc", tab_id="t.child")
            self.assertEqual(child_snap["text"], "Child text\n")

        with patch.object(integrations, "docs_request", side_effect=[multi, {}, multi_after]) as req:
            res = integrations.append_document("doc", "r1", "Appended", tab_id="t.child")
        self.assertEqual(res, {"revision": "r2", "verified": True})
        req.assert_any_call("doc", ":batchUpdate", {
            "writeControl": {"requiredRevisionId": "r1"},
            "requests": [{"insertText": {
                "endOfSegmentLocation": {"tabId": "t.child"}, "text": "\nAppended",
            }}],
        })


class GitHubTests(unittest.TestCase):
    def test_report_keeps_exact_head_and_check_details(self):
        data = {"number": 42, "headRefOid": "a" * 40, "statusCheckRollup": [
            {"name": "tests", "conclusion": "SUCCESS", "detailsUrl": "https://github.com/example/test/actions/runs/1"},
        ]}
        with patch.object(integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(data), "",
        )) as gh:
            report = integrations.pull_request_report("example/test", 42)
        self.assertEqual(report["headRefOid"], "a" * 40)
        self.assertEqual(report["statusCheckRollup"], data["statusCheckRollup"])
        self.assertTrue(report["checksReported"])
        self.assertEqual(gh.call_args.args[0][:5], ["gh", "pr", "view", "42", "--repo"])

    def test_empty_checks_are_not_reported_as_success(self):
        data = {"number": 42, "headRefOid": "a" * 40, "statusCheckRollup": []}
        with patch.object(integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(data), "",
        )):
            self.assertFalse(integrations.pull_request_report("example/test", 42)["checksReported"])

    def test_pull_request_queue_surfaces_permission_failures_and_heads(self):
        prs = [
            {"number": 9, "title": "Second", "url": "https://github.com/example/open/pull/9",
             "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
             "headRefOid": "b" * 40, "statusCheckRollup": []},
            {"number": 3, "title": "First", "url": "https://github.com/example/open/pull/3",
             "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE",
             "headRefOid": "c" * 40, "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}]},
        ]
        responses = [
            subprocess.CompletedProcess([], 0, json.dumps(prs), ""),
            subprocess.CompletedProcess([], 1, "", "HTTP 403: Resource not accessible by personal access token"),
        ]
        with patch.object(integrations.subprocess, "run", side_effect=responses):
            queue = integrations.pull_request_queue({
                "example/open": ["demo", "alpha"],
                "example/restricted": ["secret-proj"],
            })
        self.assertFalse(queue["complete"])
        self.assertEqual(len(queue["repositories"]), 2)
        first_repo, second_repo = queue["repositories"]
        self.assertTrue(first_repo["ok"])
        self.assertEqual(first_repo["projects"], ["alpha", "demo"])
        self.assertEqual([p["number"] for p in first_repo["pullRequests"]], [3, 9])
        self.assertEqual(first_repo["pullRequests"][0]["headRefOid"], "c" * 40)
        self.assertTrue(first_repo["pullRequests"][0]["checksReported"])
        self.assertFalse(first_repo["pullRequests"][1]["checksReported"])
        self.assertFalse(second_repo["ok"])
        self.assertIn("permission or authentication failed", second_repo["error"])
        self.assertEqual(second_repo["projects"], ["secret-proj"])

    def test_handoff_inbox_paginates_filters_and_parses_strict_wp58_receipts(self):
        sha_done = "1" * 40
        sha_ack = "2" * 40
        sha_pending = "3" * 40
        sha_stale = "4" * 40
        sha_result = "5" * 40

        def make_pr(number, title, sha, sender="owner", base_ref="main", head_repo="owner/repo", state="open", merged=False):
            return {
                "number": number,
                "title": title,
                "html_url": f"https://github.com/owner/repo/pull/{number}",
                "state": state,
                "merged_at": "2026-12-09T00:00:00Z" if merged else None,
                "user": {"login": sender},
                "base": {"ref": base_ref, "repo": {"full_name": "owner/repo"}},
                "head": {"ref": f"branch-{number}", "sha": sha, "repo": {"full_name": head_repo} if head_repo else None},
            }

        # Two paginated PR pages including noise (fork, wrong sender, wrong base, wrong prefix)
        pr_page_1 = [
            make_pr(10, "[handoff to antigravity] Completed task", sha_done, state="closed", merged=True),
            make_pr(11, "[handoff to antigravity] Fork spoof", sha_pending, head_repo="attacker/repo"),
            make_pr(12, "[handoff to antigravity] Wrong sender", sha_pending, sender="stranger"),
            make_pr(13, "[handoff to other] Wrong receiver", sha_pending),
        ]
        pr_page_2 = [
            make_pr(14, "[handoff to antigravity] Wrong base", sha_pending, base_ref="dev"),
            make_pr(15, "[handoff to antigravity] Acknowledged task", sha_ack),
            make_pr(16, "[handoff to antigravity] Pending task", sha_pending),
        ]

        # Multi-page comments for PR #10 (valid ACK + valid RESULT on page 2)
        c10_p1 = [
            {"id": 1, "html_url": "https://github.com/owner/repo/pull/10#c1", "created_at": "2026-12-09T01:00:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 ACK {sha_done}\n"},
            {"id": 2, "html_url": "https://github.com/owner/repo/pull/10#c2", "created_at": "2026-12-09T01:05:00Z",
             "user": {"login": "stranger"}, "body": f"WP58 RESULT {sha_done} {sha_stale}"},
        ]
        c10_p2 = [
            {"id": 3, "html_url": "https://github.com/owner/repo/pull/10#c3", "created_at": "2026-12-09T02:00:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 RESULT {sha_done} {sha_result}\r\n"},
        ]
        # PR #15 has valid ACK + invalid multiline/prose/Unicode-separator RESULT attempts
        c15 = [
            {"id": 4, "html_url": "https://github.com/owner/repo/pull/15#c4", "created_at": "2026-12-09T03:00:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 ACK {sha_ack}"},
            {"id": 5, "html_url": "https://github.com/owner/repo/pull/15#c5", "created_at": "2026-12-09T03:05:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 RESULT {sha_ack} {sha_result}\nExtra line"},
            {"id": 6, "html_url": "https://github.com/owner/repo/pull/15#c6", "created_at": "2026-12-09T03:06:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 RESULT {sha_ack} {sha_result}\u2028"},
        ]
        # PR #16 only has a stale ACK for an older head SHA -> still pending
        c16 = [
            {"id": 7, "html_url": "https://github.com/owner/repo/pull/16#c7", "created_at": "2026-12-09T04:00:00Z",
             "user": {"login": "receiver-bot"}, "body": f"WP58 ACK {sha_stale}"},
        ]

        responses = [
            subprocess.CompletedProcess([], 0, json.dumps(pr_page_1) + "\n" + json.dumps(pr_page_2), ""),
            subprocess.CompletedProcess([], 0, json.dumps(c10_p1) + json.dumps(c10_p2), ""),
            subprocess.CompletedProcess([], 0, json.dumps({"sha": sha_result}), ""),
            subprocess.CompletedProcess([], 0, json.dumps(c15), ""),
            subprocess.CompletedProcess([], 0, json.dumps(c16), ""),
        ]
        with patch.object(integrations.subprocess, "run", side_effect=responses):
            inbox = integrations.handoff_inbox(
                "owner/repo",
                sender="owner",
                receiver="antigravity",
                base_branch="main",
                receiver_login="receiver-bot",
            )
        self.assertEqual(inbox["pendingCount"], 1)
        self.assertEqual(inbox["acknowledgedCount"], 1)
        self.assertEqual(inbox["completedCount"], 1)
        by_num = {item["number"]: item for item in inbox["handoffs"]}
        self.assertEqual(sorted(by_num), [10, 15, 16])
        self.assertEqual(by_num[10]["status"], "completed")
        self.assertEqual(by_num[10]["resultComments"][0]["resultCommitSha"], sha_result)
        self.assertEqual(by_num[15]["status"], "acknowledged")
        self.assertEqual(by_num[15]["resultComments"], [])
        self.assertEqual(by_num[16]["status"], "pending")
        self.assertEqual(by_num[16]["ackComments"], [])

        for code, body, stderr in [(1, "", "HTTP 404"), (1, "", "HTTP 403"),
                                   (0, json.dumps({"sha": sha_stale}), ""), (0, "{}", "")]:
            with self.subTest(code=code, body=body, stderr=stderr):
                replies = [
                    subprocess.CompletedProcess([], 0, json.dumps([pr_page_1[0]]), ""),
                    subprocess.CompletedProcess([], 0, json.dumps(c10_p2), ""),
                    subprocess.CompletedProcess([], code, body, stderr),
                ]
                with patch.object(integrations.subprocess, "run", side_effect=replies) as gh:
                    item = integrations.handoff_inbox(
                        "owner/repo", "owner", "antigravity", receiver_login="receiver-bot"
                    )["handoffs"][0]
                self.assertEqual(gh.call_args.args[0], ["gh", "api", f"repos/owner/repo/git/commits/{sha_result}"])
                self.assertEqual(item["status"], "pending")
                self.assertEqual(item["resultComments"], [])
                self.assertEqual(item["unverifiedResultComments"][0]["resultCommitSha"], sha_result)
                self.assertTrue(item["unverifiedResultComments"][0]["error"])

        # Invalid inputs fail before calling gh
        with patch.object(integrations.subprocess, "run") as gh_mock:
            with self.assertRaises(ValueError):
                integrations.handoff_inbox("owner/..", "owner", "antigravity")
            with self.assertRaises(ValueError):
                integrations.handoff_inbox("owner/repo", "bad login", "antigravity")
            with self.assertRaises(ValueError):
                integrations.handoff_inbox("owner/repo", "owner", "antigravity", base_branch="main\u2028dev")
        gh_mock.assert_not_called()

    def test_pull_request_queue_stops_at_max_limit(self):
        def fake_gh(cmd, *args, **kwargs):
            limit_idx = cmd.index("--limit") + 1
            limit = int(cmd[limit_idx])
            items = [
                {
                    "number": i + 1,
                    "title": f"PR {i + 1}",
                    "url": f"https://github.com/example/huge/pull/{i + 1}",
                    "state": "OPEN",
                    "isDraft": False,
                    "mergeable": "MERGEABLE",
                    "headRefOid": "a" * 40,
                    "statusCheckRollup": [],
                }
                for i in range(min(limit, total))
            ]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(items), "")

        maximum = integrations.MAX_PR_QUEUE_LIMIT
        for total in (maximum - 1, maximum, maximum + 1):
            with self.subTest(total=total), patch.object(
                integrations.subprocess, "run", side_effect=fake_gh
            ) as gh_run:
                entry = integrations.repository_pull_requests("example/huge")
                if total <= maximum:
                    self.assertTrue(entry["ok"])
                    self.assertEqual(len(entry["pullRequests"]), total)
                else:
                    self.assertFalse(entry["ok"])
                    self.assertIn(str(maximum), entry["error"])
                    self.assertEqual(entry["pullRequests"], [])
                self.assertLessEqual(gh_run.call_count, 5)


if __name__ == "__main__":
    unittest.main()
