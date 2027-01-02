import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(name: str, rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class SecurityAndHelpRegressionTests(unittest.TestCase):
    def test_all_module_clis_support_help_without_argparse_crash(self):
        clis = [
            "modules/personal-chief-of-staff/chief_of_staff.py",
            "modules/voice-to-action/voice_to_action.py",
            "modules/finops-registry/sub_manager.py",
            "modules/vault-and-secrets-guard/vault_guard.py",
            "modules/second-brain-wiki/wiki_tool.py",
            "modules/llm-router/llm_router.py",
            "modules/mobile-companion/mobile_server.py",
            "modules/session-hub/session_hub.py",
            "modules/gws-bridge/gws_bridge.py",
            "modules/corp-edition/corp_edition.py",
            "modules/integration-hub/hub_cli.py",
            "modules/dynamic-workflows/workflow_cli.py",
        ]
        for rel in clis:
            with self.subTest(cli=rel):
                proc = subprocess.run(
                    [sys.executable, str(ROOT / rel), "--help"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"{rel} --help failed: {proc.stderr}")

    def test_nested_sensitivity_spoof_and_multiline_access_blocked(self):
        wiki_tool = _load("sec_wiki_tool", "modules/second-brain-wiki/wiki_tool.py")
        mobile = _load("sec_mobile", "modules/mobile-companion/mobile_server.py")
        sys.path.insert(0, str(ROOT / "modules" / "personal-chief-of-staff"))
        from cos import meeting_brief

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wiki = base / "wiki"
            (wiki / "wiki").mkdir(parents=True)
            # Spoof 1: top-level secret followed by nested indented public
            (wiki / "wiki" / "secret_after.md").write_text(
                "---\nsensitivity: secret\nmetadata:\n  sensitivity: public\n---\n# Secret After\nTOP_SECRET_1\n",
                encoding="utf-8",
            )
            # Spoof 2: nested indented public preceding top-level secret
            (wiki / "wiki" / "secret_before.md").write_text(
                "---\nmetadata:\n  sensitivity: public\nsensitivity: secret\n---\n# Secret Before\nTOP_SECRET_2\n",
                encoding="utf-8",
            )
            # Multiline access block WITH an internal blank line on a personal page + inline access on meeting note
            (wiki / "wiki" / "pub.md").write_text(
                "---\ntitle: Public Note\nsensitivity: personal\naccess:\n  first: QA_ONE\n\n  second: QA_TWO\n---\n# Public Note\nSafe body.\naccess:\n  - PRIVATE_PIN_999\n\n  - SECOND_PIN_888\nVisible tail.\n",
                encoding="utf-8",
            )
            (wiki / "wiki" / "brief_access.md").write_text(
                "---\ntitle: Brief Access\nsensitivity: personal\n---\naccess: QA_ONLY\n\n  nested: 445566\n# Real Summary\nQuarterly launch checklist.\n",
                encoding="utf-8",
            )

            sliced = wiki_tool.build_agent_slice(wiki, max_sensitivity="personal")
            self.assertNotIn("TOP_SECRET_1", sliced)
            self.assertNotIn("TOP_SECRET_2", sliced)
            self.assertNotIn("PRIVATE_PIN_999", sliced)
            self.assertNotIn("SECOND_PIN_888", sliced)
            self.assertNotIn("QA_ONLY", sliced)
            self.assertNotIn("445566", sliced)
            self.assertIn("Safe body.", sliced)
            self.assertIn("Visible tail.", sliced)

            be = mobile.WorkspaceMobileBackend(base, token="t" * 32, wiki_dir=wiki / "wiki")
            _, snap = be.get_wiki_snapshot()
            exported_paths = sorted(p["path"] for p in snap["pages"])
            self.assertEqual(exported_paths, ["brief_access.md", "pub.md"])
            snap_blob = str(snap)
            for forbidden in ("QA_ONE", "QA_TWO", "PRIVATE_PIN_999", "SECOND_PIN_888", "QA_ONLY", "445566"):
                self.assertNotIn(forbidden, snap_blob)

            briefs_secret_kw = meeting_brief._load_safe_wiki_snippets(wiki / "wiki", {"445566", "qa_only"})
            self.assertEqual(briefs_secret_kw, [])
            briefs = meeting_brief._load_safe_wiki_snippets(wiki / "wiki", {"secret", "public", "safe", "quarterly"})
            self.assertTrue(all("secret_" not in b["file"] for b in briefs))
            for b in briefs:
                self.assertNotIn("QA_ONLY", b["excerpt"])
                self.assertNotIn("445566", b["excerpt"])

    def test_eval_strips_non_loopback_ollama_host(self):
        import aiwa_eval.harness as harness
        cleaned = harness._sanitized_cli_env({"OLLAMA_HOST": "https://example.invalid", "PATH": "/usr/bin"})
        self.assertNotIn("OLLAMA_HOST", cleaned)
        kept = harness._sanitized_cli_env({"OLLAMA_HOST": "http://127.0.0.1:11434", "PATH": "/usr/bin"})
        self.assertEqual(kept.get("OLLAMA_HOST"), "http://127.0.0.1:11434")

    def test_vta_writer_rejects_path_traversal_project_slug(self):
        sys.path.insert(0, str(ROOT / "modules" / "voice-to-action"))
        from vta import writer
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                writer.apply_to_workspace(
                    {
                        "items": [
                            {
                                "voice_id": "V-1",
                                "kind": "task",
                                "autonomy_level": "A",
                                "project": "../../escape",
                                "title": "Bad",
                                "factcheck": {"verdict": "verified"},
                            }
                        ]
                    },
                    workspace_root=Path(tmp),
                    session_id="s1",
                    apply=False,
                )

    def test_escaped_pipe_core_task_rows_parsed_cleanly_in_cos_and_mobile(self):
        sys.path.insert(0, str(ROOT / "modules" / "personal-chief-of-staff"))
        from cos import gtd
        mobile = _load("sec_mobile2", "modules/mobile-companion/mobile_server.py")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            pdir = ws / "10 Projects" / "demo"
            pdir.mkdir(parents=True)
            (pdir / "TASKS.md").write_text(
                "# Tasks\n\n"
                "| Task | Owner | Evidence of completion | Status | Blocker or next action |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| A \\| B | Alice | spec.md | Done | Proceed |\n"
                "| C \\| D | Bob | wip.md | Open | Finish |\n",
                encoding="utf-8",
            )
            items = gtd.parse_tasks_markdown(pdir / "TASKS.md", "demo")
            self.assertEqual(items[0]["title"], "A | B")
            self.assertEqual(items[0]["owner"], "Alice")
            self.assertEqual(items[0]["bucket"], "done")

            be = mobile.WorkspaceMobileBackend(ws, token="t" * 32)
            open_tasks = be._read_open_tasks()
            self.assertEqual(len(open_tasks), 1)
            self.assertEqual(open_tasks[0]["title"], "C | D")

    def test_git_archive_portability_and_setup_recovery(self):
        from aiwa import aiworkspace as aw

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "AIWorkspace"
            with redirect_stdout(io.StringIO()):
                aw.setup(ws, "demo")
                aw.close_session(
                    ws,
                    "demo",
                    result="Initial prototype ready",
                    evidence="10 Projects/demo/TASKS.md",
                    next_action="Run portability check",
                    task="Prototype",
                )
            for name in aw.DIRECTORIES:
                self.assertTrue((ws / name / ".gitkeep").is_file(), f"Missing .gitkeep in {name}")

            # Commit workspace into Git and export via git archive
            subprocess.run(["git", "-C", str(ws), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(ws), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(ws), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(ws), "add", "."], check=True)
            subprocess.run(["git", "-C", str(ws), "commit", "-q", "-m", "initial"], check=True)

            tar_path = base / "ws.tar"
            subprocess.run(["git", "-C", str(ws), "archive", "--format=tar", "-o", str(tar_path), "HEAD"], check=True)
            restored = base / "RestoredWorkspace"
            restored.mkdir()
            with tarfile.open(tar_path) as tf:
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(restored, filter="data")
                else:
                    tf.extractall(restored)

            # All canonical commands must succeed immediately after git archive restore
            with redirect_stdout(io.StringIO()):
                aw.check(restored)
                started = aw.start_session(restored, "demo")
                doc = aw.doctor(restored, None, return_report=True)
                hist = aw.handoff_log(restored, "demo")
                aw.setup(restored, "second-project")
            self.assertTrue(doc["ok"], doc)
            self.assertEqual(started["handoff"]["Last verified result"], "Initial prototype ready")
            self.assertGreaterEqual(len(hist["items"]), 1)

            # Also verify setup self-heals an older restored workspace missing empty canonical dirs
            stripped = base / "StrippedWorkspace"
            shutil.copytree(restored, stripped)
            for empty_dir in ("00 Inbox", "20 Library", "30 Templates", "99 System"):
                shutil.rmtree(stripped / empty_dir)
            before_handoff = (stripped / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                aw.setup(stripped, "demo")
                aw.check(stripped)
            after_handoff = (stripped / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertEqual(before_handoff, after_handoff)

    def test_start_session_warns_on_unclosed_modifications(self):
        from aiwa import aiworkspace as aw

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "AIWorkspace"
            checkout = base / "demo-repo"
            state_home = base / "state"
            checkout.mkdir()
            subprocess.run(["git", "-C", str(checkout), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(checkout), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", "https://github.com/example/demo.git"], check=True)
            (checkout / "app.py").write_text("print('ok')\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(checkout), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(checkout), "commit", "-q", "-m", "init"], check=True)

            old_state = os.environ.get("AIWORKSPACE_STATE_HOME")
            os.environ["AIWORKSPACE_STATE_HOME"] = str(state_home)
            try:
                with redirect_stdout(io.StringIO()):
                    aw.setup(ws, "demo", github="https://github.com/example/demo", destination=checkout)
                    aw.close_session(
                        ws,
                        "demo",
                        result="All tests pass",
                        evidence="app.py",
                        next_action="Ship v1",
                    )
                fresh = aw.start_session(ws, "demo")
                self.assertFalse(fresh["staleness"]["stale"])
                self.assertNotIn("WARNING:", aw.format_start_text(fresh))

                # Case A: modify a file inside project directory after HANDOFF.md without aiwa close
                handoff_mtime = (ws / "10 Projects" / "demo" / "HANDOFF.md").stat().st_mtime
                notes = ws / "10 Projects" / "demo" / "notes.md"
                notes.write_text("edited during crashed session\n", encoding="utf-8")
                os.utime(notes, (handoff_mtime + 10, handoff_mtime + 10))
                stale_proj = aw.start_session(ws, "demo")
                self.assertTrue(stale_proj["staleness"]["stale"])
                self.assertIn("WARNING:", aw.format_start_text(stale_proj))
                self.assertIn("notes.md", aw.format_start_text(stale_proj))

                # Case B: dirty linked Git checkout without aiwa close
                (checkout / "app.py").write_text("print('broken')\n", encoding="utf-8")
                stale_git = aw.start_session(ws, "demo")
                self.assertTrue(stale_git["staleness"]["stale"])
                self.assertTrue(any("uncommitted changes" in w for w in stale_git["staleness"]["warnings"]))
            finally:
                if old_state is None:
                    os.environ.pop("AIWORKSPACE_STATE_HOME", None)
                else:
                    os.environ["AIWORKSPACE_STATE_HOME"] = old_state


if __name__ == "__main__":
    unittest.main()
