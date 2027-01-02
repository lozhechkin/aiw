import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "space with spaces"
        self.state_home = self.temp / "local-state"

    def call(self, *args, env=None):
        merged_env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))
        if env:
            merged_env.update(env)
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True, text=True, env=merged_env,
        )

    def test_version(self):
        self.assertEqual(self.call("--version").stdout.strip(), "1.5.0")

    def test_setup_can_resume_without_overwriting(self):
        self.root.mkdir()
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        brief = self.root / "10 Projects" / "demo" / "PROJECT.md"
        brief.write_text("Keep my edits")
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url + "2").returncode, 1)
        self.assertEqual(brief.read_text(), "Keep my edits")

    def test_setup_links_existing_local_project_without_changing_files(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        project = self.root / "10 Projects" / "demo"
        brief = project / "PROJECT.md"
        brief.write_text("Keep my edits")
        for _ in range(2):
            result = self.call("setup", self.root, "demo", "--github", url)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((project / "REPOSITORY").read_text(), url + "\n")
        self.assertEqual(brief.read_text(), "Keep my edits")

    def test_doctor_checks_parent_without_creating_it(self):
        self.assertEqual(self.call("doctor", "--workspace-parent", self.temp).returncode, 0)
        self.assertEqual(self.call("doctor", "--workspace-parent", self.root).returncode, 1)
        self.assertFalse(self.root.exists())

    def test_lifecycle(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        self.assertEqual(self.call("new", self.root, "demo").returncode, 0)
        self.assertIn("1 project(s)", self.call("check", self.root).stdout)
        project = self.root / "10 Projects" / "demo"
        self.assertTrue((project / "PROJECT.md").read_text().startswith("# demo\n"))
        self.assertTrue((project / "HANDOFF.md").is_file())

    def test_nonempty_root_is_preserved(self):
        self.root.mkdir()
        existing = self.root / "existing.txt"
        existing.write_text("keep")
        self.assertEqual(self.call("init", self.root).returncode, 1)
        self.assertEqual(list(self.root.iterdir()), [existing])
        self.assertEqual(existing.read_text(), "keep")

    def test_duplicate_project_is_preserved(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        self.assertEqual(self.call("new", self.root, "demo").returncode, 0)
        brief = self.root / "10 Projects" / "demo" / "PROJECT.md"
        brief.write_text("Edited")
        self.assertEqual(self.call("new", self.root, "demo").returncode, 1)
        self.assertEqual(brief.read_text(), "Edited")

    def test_refuses_invalid_slug(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        self.assertEqual(self.call("new", self.root, "../elsewhere").returncode, 1)
        self.assertEqual([p for p in (self.root / "10 Projects").iterdir() if p.name != ".gitkeep"], [])

    def test_github_link_and_clone_with_local_git_transport(self):
        repo = self.temp / "remote"
        repo.mkdir()
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        (repo / "README.md").write_text("Pilot")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Pilot",
                        "-c", "user.email=pilot@example.invalid", "commit", "-m", "Pilot"],
                       check=True, capture_output=True)
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("init", self.root).returncode, 0)
        self.assertEqual(self.call("new", self.root, "demo", "--github", url).returncode, 0)
        self.assertEqual(self.call("check", self.root).returncode, 0)
        project = self.root / "10 Projects" / "demo"
        self.assertEqual((project / "REPOSITORY").read_text().strip(), url)
        self.assertIn(url, (project / "PROJECT.md").read_text())
        self.assertEqual(self.call("clone", self.root, "demo", self.root / "checkout").returncode, 1)
        checkout = self.temp / "checkout"
        git_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{repo.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": url,
        }
        result = self.call("clone", self.root, "demo", checkout, env=git_env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((checkout / "README.md").read_text(), "Pilot")
        self.assertEqual(Path(self.call("checkout-path", self.root, "demo").stdout.strip()), checkout.resolve())
        setup_root = self.temp / "setup workspace"
        setup_checkout = self.temp / "setup checkout"
        result = self.call("setup", setup_root, "demo", "--github", url, "--checkout", setup_checkout, env=git_env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((setup_checkout / "README.md").read_text(), "Pilot")

    def test_setup_reuses_checkout_and_rejects_unrelated_directory(self):
        url = "https://github.com/example/pilot"
        checkout = self.temp / "checkout"
        checkout.mkdir()
        args = ("setup", self.root, "demo", "--github", url, "--checkout", checkout)
        self.assertEqual(self.call(*args).returncode, 1)
        self.assertFalse(self.root.exists())
        subprocess.run(["git", "init", str(checkout)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", url], check=True)
        self.assertEqual(self.call(*args).returncode, 1)
        self.assertFalse(self.root.exists())
        subprocess.run(
            ["git", "-C", str(checkout), "-c", "user.name=Test", "-c", "user.email=test@example.com",
             "commit", "--allow-empty", "-m", "Initial commit"],
            check=True, capture_output=True,
        )
        for _ in range(2):
            result = self.call(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Existing checkout verified", result.stdout)

    def test_github_url_cannot_carry_credentials(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        for url in ("https://user@github.com/example/pilot", "https://github.com/example/pilot?x=y",
                    "https://example.org/example/pilot", "https://github.com/example/.."):
            with self.subTest(url=url):
                result = self.call("new", self.root, "demo", "--github", url)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn(url, result.stderr)
        self.assertEqual([p for p in (self.root / "10 Projects").iterdir() if p.name != ".gitkeep"], [])

    def test_check_reports_missing_file_without_writing(self):
        self.assertEqual(self.call("init", self.root).returncode, 0)
        self.assertEqual(self.call("new", self.root, "demo").returncode, 0)
        handoff = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        handoff.unlink()
        check = self.call("check", self.root)
        self.assertEqual(check.returncode, 1)
        self.assertIn("HANDOFF.md", check.stderr)
        self.assertFalse(handoff.exists())

    def test_versioned_project_config_and_mismatch_detection(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        config_file = self.root / "10 Projects" / "demo" / "project.json"
        data = json.loads(config_file.read_text(encoding="utf-8"))
        self.assertEqual(data, {"schemaVersion": 1, "slug": "demo", "repository": url})

        # Legacy workspace without project.json remains valid on check and upgrades on setup
        config_file.unlink()
        self.assertEqual(self.call("check", self.root).returncode, 0)
        self.assertFalse(config_file.exists())
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        self.assertTrue(config_file.is_file())

        # Conflicting project.json and REPOSITORY fails check
        config_file.write_text(json.dumps({
            "schemaVersion": 1,
            "slug": "demo",
            "repository": "https://github.com/example/other",
        }))
        self.assertEqual(self.call("check", self.root).returncode, 1)

    def test_select_active_project_and_stale_pointer_check(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        self.assertEqual(self.call("new", self.root, "second").returncode, 0)
        self.assertEqual(self.call("select", self.root, "missing").returncode, 1)
        self.assertEqual(self.call("select", self.root, "second").returncode, 0)
        marker = self.root / "99 System" / "ACTIVE_PROJECT"
        self.assertEqual(marker.read_text(encoding="utf-8"), "second\n")
        self.assertEqual(self.call("check", self.root).returncode, 0)

        shutil.rmtree(self.root / "10 Projects" / "second")
        self.assertEqual(self.call("check", self.root).returncode, 1)

    def test_checkout_registry_rejects_synced_workspace_and_detects_tampered_origin(self):
        url = "https://github.com/example/pilot"
        checkout = self.temp / "checkout"
        checkout.mkdir()
        subprocess.run(["git", "init", str(checkout)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", url], check=True)
        subprocess.run(
            ["git", "-C", str(checkout), "-c", "user.name=Test", "-c", "user.email=test@example.com",
             "commit", "--allow-empty", "-m", "Initial"],
            check=True, capture_output=True,
        )
        # Refuses AIWORKSPACE_STATE_HOME inside the synced workspace
        inside_state = self.root / "99 System" / "state"
        bad = self.call(
            "setup", self.root, "demo", "--github", url, "--checkout", checkout,
            env={"AIWORKSPACE_STATE_HOME": str(inside_state)},
        )
        self.assertEqual(bad.returncode, 1)

        shutil.rmtree(self.root, ignore_errors=True)
        ok = self.call("setup", self.root, "demo", "--github", url, "--checkout", checkout)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(Path(self.call("checkout-path", self.root, "demo").stdout.strip()), checkout.resolve())

        # Changing remote origin invalidates checkout-path and doctor --root
        subprocess.run(
            ["git", "-C", str(checkout), "remote", "set-url", "origin", "https://github.com/example/other"],
            check=True,
        )
        self.assertEqual(self.call("checkout-path", self.root, "demo").returncode, 1)
        self.assertEqual(self.call("doctor", "--root", self.root).returncode, 1)

    def test_claude_md_flag_and_preservation(self):
        self.assertEqual(self.call("init", self.root, "--claude-md").returncode, 0)
        claude_md = self.root / "CLAUDE.md"
        self.assertTrue(claude_md.is_file())
        self.assertIn("AGENTS.md", claude_md.read_text(encoding="utf-8"))
        claude_md.write_text("Custom CLAUDE rules\n", encoding="utf-8")
        self.assertEqual(self.call("setup", self.root, "demo", "--claude-md").returncode, 0)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "Custom CLAUDE rules\n")

    def test_archive_handoff_idempotency_and_empty_guard(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        # Template handoff has empty Last verified result -> refused
        self.assertEqual(self.call("archive-handoff", self.root, "demo").returncode, 1)

        handoff = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        handoff.write_text(
            "# Latest handoff\n\n"
            "- Date: 2026-12-08\n"
            "- Last verified result: Passed 19 tests.\n"
            "- Evidence: unittest\n"
            "- Decisions: None\n"
            "- Open questions or blockers: None\n"
            "- Next action: Open PR\n",
            encoding="utf-8",
        )
        first = self.call("archive-handoff", self.root, "demo")
        self.assertEqual(first.returncode, 0, first.stderr)
        archived_one = self.root / "90 Archive" / "demo" / "HANDOFF-2026-12-08.md"
        self.assertTrue(archived_one.is_file())

        # Re-running with identical content does not duplicate
        second = self.call("archive-handoff", self.root, "demo")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("already archived", second.stdout)
        self.assertFalse((self.root / "90 Archive" / "demo" / "HANDOFF-2026-12-08-2.md").exists())

        # Updated handoff on same date writes -2
        handoff.write_text(handoff.read_text(encoding="utf-8").replace("Open PR", "Merge PR"), encoding="utf-8")
        third = self.call("archive-handoff", self.root, "demo")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertTrue((self.root / "90 Archive" / "demo" / "HANDOFF-2026-12-08-2.md").is_file())

    def test_discover_drive_and_doctor_remote_diagnostics(self):
        drive_parent = self.temp / "cloud"
        my_drive = drive_parent / "GoogleDrive-acct" / "My Drive"
        my_drive.mkdir(parents=True)
        res = self.call("discover-drive", "--search-root", drive_parent, "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        parsed = json.loads(res.stdout)
        self.assertEqual(parsed["drives"], [{"path": str(my_drive), "accessible": True, "error": None}])

        # Doctor validates remote GitHub access via local git transport without leaking bad URLs
        bad_url = "https://token@github.com/example/pilot"
        bad_doc = self.call("doctor", "--github", bad_url)
        self.assertEqual(bad_doc.returncode, 1)
        self.assertNotIn("token@", bad_doc.stderr)

        remote = self.temp / "remote-git"
        remote.mkdir()
        subprocess.run(["git", "init", str(remote)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(remote), "-c", "user.name=T", "-c", "user.email=t@example.invalid",
             "commit", "--allow-empty", "-m", "Init"],
            check=True, capture_output=True,
        )
        url = "https://github.com/example/pilot"
        git_env = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{remote.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": url,
        }
        good_doc = self.call(
            "doctor", "--discover-drive", "--drive-search-root", drive_parent,
            "--github", url, "--check-remote", env=git_env,
        )
        self.assertEqual(good_doc.returncode, 0, good_doc.stderr)
        self.assertIn("GitHub remote access verified.", good_doc.stdout)

    def test_summary_review_handoff_and_idempotent_report(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        self.assertEqual(self.call("new", self.root, "docs-proj").returncode, 0)
        self.assertEqual(self.call("select", self.root, "demo").returncode, 0)

        tasks_file = self.root / "10 Projects" / "demo" / "TASKS.md"
        tasks_file.write_text(
            "# Tasks\n\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Example | Owner | One verified result file | Open | Define the first small task |\n"
            "| Ship CLI | AIWA | PR #7 | In Review | Codex review |\n"
            "| Init repo | Owner | SHA abc | Done | None |\n",
            encoding="utf-8",
        )
        summary_res = self.call("summary", self.root, "--json")
        self.assertEqual(summary_res.returncode, 0, summary_res.stderr)
        summary_json = json.loads(summary_res.stdout)
        self.assertEqual(summary_json["activeProject"], "demo")
        self.assertEqual(summary_json["taskTotals"]["in_review"], 1)
        self.assertEqual(summary_json["taskTotals"]["done"], 1)
        self.assertEqual(summary_json["taskTotals"]["open"], 0)

        # Test review-handoff (in-process with mocked GitHub CLI response)
        pr_payload = {
            "number": 7,
            "url": "https://github.com/example/pilot/pull/7",
            "state": "OPEN",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "headRefOid": "d" * 40,
            "statusCheckRollup": [],
        }
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_payload), "",
        )), contextlib.redirect_stdout(io.StringIO()):
            rh_code = aiworkspace.main([
                "review-handoff", str(self.root), "demo", "7",
                "--question", "Should we split the CLI module?",
            ])
        self.assertEqual(rh_code, 0)
        handoff_text = (self.root / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("d" * 40, handoff_text)
        self.assertIn("Should we split the CLI module?", handoff_text)
        self.assertIn("Unverified: no CI checks reported", handoff_text)

        # Test idempotent scheduled report (--write-inbox survives re-runs without duplicate records)
        first_rep = self.call("report", self.root, "--write-inbox", "--date", "2026-12-08", "--json")
        self.assertEqual(first_rep.returncode, 0, first_rep.stderr)
        first_data = json.loads(first_rep.stdout)
        inbox_files = [p for p in (self.root / "00 Inbox").iterdir() if p.name != ".gitkeep"]
        self.assertEqual(len(inbox_files), 1)
        self.assertTrue(first_data["writtenFiles"][0]["updated"])

        second_rep = self.call("report", self.root, "--write-inbox", "--date", "2026-12-08", "--json")
        self.assertEqual(second_rep.returncode, 0, second_rep.stderr)
        second_data = json.loads(second_rep.stdout)
        self.assertEqual(len([p for p in (self.root / "00 Inbox").iterdir() if p.name != ".gitkeep"]), 1)
        self.assertFalse(second_data["writtenFiles"][0]["updated"])

    def test_review_handoff_preserves_prior_handoff_is_idempotent_and_aborts_on_archive_failure(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        handoff_file = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        archive_dir = self.root / "90 Archive" / "demo"

        handoff_a = (
            "# Latest handoff\n\n"
            "- Date: 2026-12-07\n"
            "- Last verified result: Recorded baseline milestone A.\n"
            "- Evidence: tests/test_cli.py\n"
            "- Decisions: Keep baseline recoverable.\n"
            "- Open questions or blockers: None.\n"
            "- Next action: Prepare review B.\n\n"
            "Keep earlier handoffs as dated files when they are needed for history.\n"
        )
        handoff_file.write_text(handoff_a, encoding="utf-8")

        pr_b = {
            "number": 11,
            "url": "https://github.com/example/pilot/pull/11",
            "state": "OPEN",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "headRefOid": "b" * 40,
            "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}],
        }

        # Cover archive failure first: block 90 Archive/demo with a regular file -> A stays intact
        archive_dir.write_text("blocker", encoding="utf-8")
        err_buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_b), "",
        )), contextlib.redirect_stderr(err_buf):
            fail_code = aiworkspace.main(["review-handoff", str(self.root), "demo", "11"])
        self.assertEqual(fail_code, 1)
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_a)
        archive_dir.unlink()

        # Generate review B: A is archived and can be reopened; B becomes current
        out_first = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_b), "",
        )), contextlib.redirect_stdout(out_first):
            ok_first = aiworkspace.main([
                "review-handoff", str(self.root), "demo", "11",
                "--question", "Verify migration path?",
            ])
        self.assertEqual(ok_first, 0)
        first_payload = json.loads(out_first.getvalue())
        archived_a_path = Path(first_payload["archivedHandoff"])
        self.assertTrue(archived_a_path.is_file())
        self.assertEqual(archived_a_path.read_text(encoding="utf-8"), handoff_a)
        handoff_b = handoff_file.read_text(encoding="utf-8")
        self.assertIn("b" * 40, handoff_b)
        self.assertIn("Verify migration path?", handoff_b)
        self.assertEqual(sorted(p.name for p in archive_dir.iterdir()), ["HANDOFF-2026-12-07.md"])

        # Request review B again: B remains current and no extra archive is produced
        out_second = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_b), "",
        )), contextlib.redirect_stdout(out_second):
            ok_second = aiworkspace.main([
                "review-handoff", str(self.root), "demo", "11",
                "--question", "Verify migration path?",
            ])
        self.assertEqual(ok_second, 0)
        second_payload = json.loads(out_second.getvalue())
        self.assertIsNone(second_payload["archivedHandoff"])
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_b)
        self.assertEqual(sorted(p.name for p in archive_dir.iterdir()), ["HANDOFF-2026-12-07.md"])
        self.assertEqual(archived_a_path.read_text(encoding="utf-8"), handoff_a)

        annotated = handoff_b + "\n## Reviewer context\nKeep this decision.\n"
        handoff_file.write_text(annotated, encoding="utf-8")
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_b), "",
        )):
            result = aiworkspace.review_handoff(self.root, "demo", 11, question="Verify migration path?")
        self.assertEqual(Path(result["archivedHandoff"]).read_text(encoding="utf-8"), annotated)
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), handoff_b)

    def test_cli_pr_queue_exit_codes_and_flag_guards(self):
        self.assertEqual(self.call("docs-read", "doc", "--tab", "t1", "--all-tabs").returncode, 1)
        self.assertEqual(self.call("pr-queue").returncode, 1)

        url_ok = "https://github.com/example/open"
        url_denied = "https://github.com/example/denied"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url_ok).returncode, 0)
        self.assertEqual(self.call("new", self.root, "restricted", "--github", url_denied).returncode, 0)

        responses = [
            subprocess.CompletedProcess([], 1, "", "HTTP 403 Forbidden"),
            subprocess.CompletedProcess([], 0, json.dumps([{
                "number": 5,
                "title": "Quickstart",
                "url": "https://github.com/example/open/pull/5",
                "state": "OPEN",
                "isDraft": False,
                "mergeable": "MERGEABLE",
                "headRefOid": "e" * 40,
                "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}],
            }]), ""),
        ]
        buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=responses), \
             contextlib.redirect_stdout(buf):
            exit_code = aiworkspace.main(["pr-queue", str(self.root)])
        self.assertEqual(exit_code, 1)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["complete"])
        by_repo = {entry["repository"]: entry for entry in payload["repositories"]}
        self.assertFalse(by_repo["example/denied"]["ok"])
        self.assertEqual(by_repo["example/open"]["pullRequests"][0]["headRefOid"], "e" * 40)

    def test_task_table_examples_in_indented_and_fenced_code(self):
        tasks = self.root / "TASKS.md"
        tasks.parent.mkdir(parents=True, exist_ok=True)
        rows = ["| Task | Owner | Evidence | Status | Next action |",
                "| --- | --- | --- | --- | --- |",
                "| Real | Owner | Test | Open | Review |"]
        table = "\n".join(rows)
        for indent in ("    ", "\t", "  \t"):
            with self.subTest(indent=indent):
                example = "\n".join(indent + row for row in rows)
                tasks.write_text(
                    f"{example}\n\n{indent}```\n\n"
                    f"   ~~~~text\n{indent}~~~~\n{table}\n"
                    f"~~~\n{table}\n~~~~ ~~~~\n{table}\n"
                    f"  ~~~~~ \t\n{table}\n", encoding="utf-8")
                items, counts = aiworkspace.parse_tasks(tasks)
                self.assertEqual([item["task"] for item in items], ["Real"])
                self.assertEqual(counts["open"], 1)

    def test_parse_tasks_limits_to_task_schema_and_supports_escaped_pipes(self):
        self.assertEqual(self.call("setup", self.root, "demo").returncode, 0)
        tasks_file = self.root / "10 Projects" / "demo" / "TASKS.md"

        # Shipped template still parses cleanly with zero real tasks
        template_items, template_counts = aiworkspace.parse_tasks(tasks_file)
        self.assertEqual(template_items, [])
        self.assertEqual(
            template_counts,
            {"open": 0, "in_progress": 0, "in_review": 0, "done": 0, "other": 0},
        )

        # Fixture with two tasks, an escaped pipe in a task name, and separate notes tables
        tasks_file.write_text(
            "# Tasks\n\n"
            "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
            "| :--- | --- | --- | :---: | ---: |\n"
            "| Example | Owner | One verified result file | Open | Define the first small task |\n"
            "| Parse `A \\| B` rows | AIWA | `tests/test_cli.py` | In Progress | Check notes \\| legend table |\n"
            "| Verify template compatibility | Owner | `templates/TASKS.md` | Done | Completed |\n\n"
            "## Notes\n\n"
            "| Note | Owner | Reference | Status | Follow-up |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Non-task 5-column table | Team | Design doc | Open | Keep out of task counts |\n\n"
            "| Command | Meaning |\n"
            "| --- | --- |\n"
            "| `aiwa-start` | Read project files |\n",
            encoding="utf-8",
        )
        items, counts = aiworkspace.parse_tasks(tasks_file)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {
            "task": "Parse `A | B` rows",
            "owner": "AIWA",
            "evidence": "`tests/test_cli.py`",
            "status": "In Progress",
            "nextAction": "Check notes | legend table",
        })
        self.assertEqual(items[1], {
            "task": "Verify template compatibility",
            "owner": "Owner",
            "evidence": "`templates/TASKS.md`",
            "status": "Done",
            "nextAction": "Completed",
        })
        self.assertEqual(
            counts,
            {"open": 0, "in_progress": 1, "in_review": 0, "done": 1, "other": 0},
        )

        summary_res = self.call("summary", self.root, "--json")
        self.assertEqual(summary_res.returncode, 0, summary_res.stderr)
        summary_data = json.loads(summary_res.stdout)
        self.assertEqual(summary_data["taskTotals"], counts)
        self.assertEqual(len(summary_data["projects"][0]["openTasks"]), 1)
        self.assertEqual(
            summary_data["projects"][0]["openTasks"][0]["task"],
            "Parse `A | B` rows",
        )

    def test_scheduled_report_distinguishes_four_ci_states_and_preserves_partial_results(self):
        url_open = "https://github.com/example/open"
        url_denied = "https://github.com/example/denied"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url_open).returncode, 0)
        self.assertEqual(self.call("new", self.root, "restricted", "--github", url_denied).returncode, 0)

        sha_fail = "1" * 40
        sha_pending = "2" * 40
        sha_pass = "3" * 40
        sha_none = "4" * 40
        prs_open = [
            {
                "number": 21,
                "title": "Failing PR",
                "url": "https://github.com/example/open/pull/21",
                "state": "OPEN",
                "isDraft": False,
                "mergeable": "MERGEABLE",
                "headRefOid": sha_fail,
                "statusCheckRollup": [
                    {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
                    {"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"},
                ],
            },
            {
                "number": 22,
                "title": "Pending PR",
                "url": "https://github.com/example/open/pull/22",
                "state": "OPEN",
                "isDraft": False,
                "mergeable": "MERGEABLE",
                "headRefOid": sha_pending,
                "statusCheckRollup": [
                    {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"},
                    {"name": "build", "status": "IN_PROGRESS", "conclusion": ""},
                ],
            },
            {
                "number": 23,
                "title": "Passing PR",
                "url": "https://github.com/example/open/pull/23",
                "state": "OPEN",
                "isDraft": False,
                "mergeable": "MERGEABLE",
                "headRefOid": sha_pass,
                "statusCheckRollup": [
                    {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
                    {"context": "ci/docs", "state": "SUCCESS"},
                ],
            },
            {
                "number": 24,
                "title": "Unchecked PR",
                "url": "https://github.com/example/open/pull/24",
                "state": "OPEN",
                "isDraft": True,
                "mergeable": "UNKNOWN",
                "headRefOid": sha_none,
                "statusCheckRollup": [],
            },
        ]

        def fake_gh(cmd, *args, **kwargs):
            if "github.com/example/denied" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "HTTP 403 Forbidden")
            return subprocess.CompletedProcess(cmd, 0, json.dumps(prs_open), "")

        json_buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=fake_gh), \
             contextlib.redirect_stdout(json_buf):
            code_json = aiworkspace.main([
                "report", str(self.root), "--include-github", "--date", "2026-12-09", "--json",
            ])
        self.assertEqual(code_json, 0)
        report_json = json.loads(json_buf.getvalue())

        # Partial repository results preserved
        self.assertFalse(report_json["pullRequestQueue"]["complete"])
        repos = {r["repository"]: r for r in report_json["pullRequestQueue"]["repositories"]}
        self.assertFalse(repos["example/denied"]["ok"])
        self.assertTrue(repos["example/open"]["ok"])
        by_num = {pr["number"]: pr for pr in repos["example/open"]["pullRequests"]}

        # JSON distinguishes all four CI states with exact PR number and head SHA
        self.assertTrue(by_num[21]["checksReported"])
        self.assertEqual(by_num[21]["checksState"], "failing")
        self.assertEqual(by_num[21]["headRefOid"], sha_fail)
        self.assertEqual(by_num[21]["failingChecks"], ["tests=FAILURE"])

        self.assertTrue(by_num[22]["checksReported"])
        self.assertEqual(by_num[22]["checksState"], "pending")
        self.assertEqual(by_num[22]["headRefOid"], sha_pending)
        self.assertEqual(by_num[22]["pendingChecks"], ["build=IN_PROGRESS"])

        self.assertTrue(by_num[23]["checksReported"])
        self.assertEqual(by_num[23]["checksState"], "passing")
        self.assertEqual(by_num[23]["headRefOid"], sha_pass)

        self.assertFalse(by_num[24]["checksReported"])
        self.assertEqual(by_num[24]["checksState"], "no_checks")
        self.assertEqual(by_num[24]["headRefOid"], sha_none)

        # Failed check is visible as a blocker in unverified even though checksReported is True
        unverified_text = "\n".join(report_json["unverified"])
        verified_text = "\n".join(report_json["verified"])
        self.assertIn(f"Blocker: `example/open` PR #21 (`{sha_fail}`) has failing CI checks (tests=FAILURE).", unverified_text)
        self.assertIn(f"`example/open` PR #22 (`{sha_pending}`) has pending CI checks (build=IN_PROGRESS).", unverified_text)
        self.assertIn(f"`example/open` PR #23 (`{sha_pass}`) passed CI checks (tests=SUCCESS, ci/docs=SUCCESS).", verified_text)
        self.assertIn(f"`example/open` PR #24 (`{sha_none}`) has no CI checks reported.", unverified_text)
        self.assertIn("GitHub queue for `example/denied` failed:", unverified_text)

        # Markdown output also identifies PR and exact head for all four cases and unreadable repo
        md_buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=fake_gh), \
             contextlib.redirect_stdout(md_buf):
            code_md = aiworkspace.main([
                "report", str(self.root), "--include-github", "--date", "2026-12-09",
            ])
        self.assertEqual(code_md, 0)
        md = md_buf.getvalue()
        self.assertIn(f"Blocker: `example/open` PR #21 (`{sha_fail}`)", md)
        self.assertIn(f"`example/open` #21 (`{sha_fail}`): Failing PR (CI failing — blocker: tests=FAILURE)", md)
        self.assertIn(f"`example/open` #22 (`{sha_pending}`): Pending PR (CI pending: build=IN_PROGRESS)", md)
        self.assertIn(f"`example/open` #23 (`{sha_pass}`): Passing PR (CI passing: tests=SUCCESS, ci/docs=SUCCESS)", md)
        self.assertIn(f"`example/open` #24 (`{sha_none}`): Unchecked PR (no CI checks reported)", md)
        self.assertIn("`example/denied`: ERROR —", md)

    def test_inbox_check_workspace_resolution_and_pending_only(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        self.assertEqual(self.call("select", self.root, "demo").returncode, 0)

        # Reject conflicting --repo + --workspace before calling GitHub
        self.assertEqual(
            self.call(
                "inbox-check", "--repo", "example/pilot", "--workspace", self.root,
                "--sender", "example", "--receiver", "antigravity",
            ).returncode,
            1,
        )

        sha_done = "a" * 40
        sha_open = "b" * 40
        sha_res = "c" * 40
        pulls = [
            {
                "number": 1,
                "title": "[handoff to antigravity] Done item",
                "html_url": "https://github.com/example/pilot/pull/1",
                "state": "closed",
                "merged_at": "2026-12-09T00:00:00Z",
                "user": {"login": "example"},
                "base": {"ref": "main", "repo": {"full_name": "example/pilot"}},
                "head": {"ref": "h1", "sha": sha_done, "repo": {"full_name": "example/pilot"}},
            },
            {
                "number": 2,
                "title": "[handoff to antigravity] Pending item",
                "html_url": "https://github.com/example/pilot/pull/2",
                "state": "open",
                "merged_at": None,
                "user": {"login": "example"},
                "base": {"ref": "main", "repo": {"full_name": "example/pilot"}},
                "head": {"ref": "h2", "sha": sha_open, "repo": {"full_name": "example/pilot"}},
            },
        ]
        responses = [
            subprocess.CompletedProcess([], 0, json.dumps(pulls), ""),
            subprocess.CompletedProcess([], 0, json.dumps([
                {"id": 10, "html_url": "https://github.com/example/pilot/pull/1#c10",
                 "created_at": "2026-12-09T01:00:00Z",
                 "user": {"login": "example"}, "body": f"WP58 RESULT {sha_done} {sha_res}"},
            ]), ""),
            subprocess.CompletedProcess([], 0, json.dumps({"sha": sha_res}), ""),
            subprocess.CompletedProcess([], 0, json.dumps([]), ""),
        ]
        buf = io.StringIO()
        with patch.object(aiworkspace.integrations.subprocess, "run", side_effect=responses), \
             contextlib.redirect_stdout(buf):
            code = aiworkspace.main([
                "inbox-check", "--workspace", str(self.root),
                "--sender", "example", "--receiver", "antigravity",
                "--pending-only", "--json",
            ])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["repository"], "example/pilot")
        self.assertEqual(data["completedCount"], 1)
        self.assertEqual(data["pendingCount"], 1)
        self.assertEqual([h["number"] for h in data["handoffs"]], [2])

    def test_review_handoff_uses_normalized_ci_states_and_rejects_multiline_question(self):
        url = "https://github.com/example/pilot"
        self.assertEqual(self.call("setup", self.root, "demo", "--github", url).returncode, 0)
        handoff_file = self.root / "10 Projects" / "demo" / "HANDOFF.md"
        original = handoff_file.read_text(encoding="utf-8")

        # Multiline --question must be rejected before calling GitHub or mutating HANDOFF.md
        with patch.object(aiworkspace.integrations.subprocess, "run") as gh_mock:
            for separator in ("\n", "\x85", "\u2028", "\u2029", "\x9f", "\ud800"):
                with self.subTest(separator=repr(separator)), self.assertRaisesRegex(
                    ValueError, "single-line plain text"
                ):
                    aiworkspace.review_handoff(
                        self.root, "demo", 19, question=f"Line one{separator}Line two"
                    )
        gh_mock.assert_not_called()
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), original)

        # Mixed-case passing, pending, and failing checks are normalized consistently via summarize_checks
        pr_mixed = {
            "number": 19,
            "url": "https://github.com/example/pilot/pull/19",
            "state": "OPEN",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "headRefOid": "f" * 40,
            "statusCheckRollup": [
                {"name": "lint", "status": "completed", "conclusion": "success"},
                {"name": "build", "status": "in_progress", "conclusion": ""},
                {"name": "tests", "status": "completed", "conclusion": "failure"},
            ],
        }
        with patch.object(aiworkspace.integrations.subprocess, "run", return_value=subprocess.CompletedProcess(
            [], 0, json.dumps(pr_mixed), "",
        )):
            result = aiworkspace.review_handoff(self.root, "demo", 19, question="Inspect test log?")
        self.assertEqual(result["checksState"], "failing")
        fields = aiworkspace.parse_handoff(handoff_file)
        self.assertIn("CI blocker: tests=FAILURE.", fields["Open questions or blockers"])
        self.assertIn("CI pending: build=IN_PROGRESS.", fields["Open questions or blockers"])
        self.assertNotIn("lint=SUCCESS", fields["Open questions or blockers"])
        self.assertIn("lint=SUCCESS", fields["Evidence"])
        self.assertIn("Inspect test log?", fields["Open questions or blockers"])


if __name__ == "__main__":
    unittest.main()
