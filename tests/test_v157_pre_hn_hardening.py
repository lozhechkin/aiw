"""Regression tests for AIWA v1.5.7 (pre-Show-HN reliability & T-9627 hardening).

Covers all findings from AIWA-1.5.6-retest.zip and T-9627:
1. P0-1 (from152.py): legacy 1.5.2 project migration via `aiwa upgrade` + fail-closed mismatch detection
   even before running `upgrade`, and `identity_unverified` status when unmigrated.
2. P0/P1-2 (during.py): TOCTOU mutation to tracked files or Git HEAD while `--verify-cmd` is running
   invalidates verification (`verification_invalidated`), blocks `--strict-evidence`, and prevents auto-Done.
3. P1-3 (move.py B & C): shallow clone -> `git fetch --unshallow` preserves identity (`compatible_deepened`)
   and full -> shallow rebind of same repo succeeds without `--force` (`compatible_shallow`).
4. P1-4 (move.py A): moved/unavailable checkout flags `staleness.stale=true`, `codeState=checkout_unavailable`,
   and explicit warnings across `start`, `status-card`, and `status-index`.
5. T-9627 #1: `aiwa clone` checks `check_checkout_identity` before overwriting `repoRootCommits` / bindings.
6. T-9627 #3: case-insensitive task match in `aiwa close --task` updates existing row without conflicting duplicates.
7. T-9627 #4: `aiwa adopt --replace-tasks` with empty `TODO.md` backs up and clears `TASKS.md` honestly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "aiworkspace.py"


def _run_cli(args: list[str], *, env_extra: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else None,
        env=env,
        timeout=30,
    )


def _git(repo: Path, *args: str) -> str:
    env = os.environ.copy()
    env["GIT_AUTHOR_NAME"] = "Test User"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test User"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path, files: dict[str, str]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial commit")


class TestV157PreHnHardening(unittest.TestCase):
    def test_legacy_152_upgrade_migrates_identity_and_unmigrated_impostor_fails_closed(self) -> None:
        """P0-1 (from152.py): upgrade migrates missing repoRootCommits; unmigrated swap fails closed."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {"HOME": str(base), "AIWA_STATE_DIR": str(base / "state")}
            for mode in ("upgrade", "no-upgrade"):
                ws = base / f"ws-{mode}"
                repo = base / mode / "app"
                _init_repo(repo, {"README.md": "# Alpha\n", "TODO.md": "- [ ] Alpha\n", "check.py": "print('Alpha')\n"})
                self.assertEqual(_run_cli(["adopt", str(repo), "--workspace", str(ws)], env_extra=env).returncode, 0)
                self.assertEqual(
                    _run_cli(
                        [
                            "close", str(ws), "app", "--task", "Alpha", "--result", "Alpha passed",
                            "--evidence", "check.py", "--verify-cmd", f"{sys.executable} check.py",
                            "--strict-evidence", "--next-action", "Ship Alpha",
                        ],
                        env_extra=env,
                    ).returncode,
                    0,
                )
                # Simulate a legacy 1.5.2 project.json lacking repoRootCommits / repoAnchorCommit / repoIsShallow
                cfg_path = ws / "10 Projects" / "app" / "project.json"
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                for key in ("repoRootCommits", "repoIsShallow", "repoAnchorCommit"):
                    cfg.pop(key, None)
                cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

                st_before = json.loads(_run_cli(["start", str(ws), "app", "--json"], env_extra=env).stdout)
                self.assertEqual(st_before["checkout"]["status"], "identity_unverified")

                if mode == "upgrade":
                    dry = json.loads(_run_cli(["upgrade", str(ws), "--dry-run", "--json"], env_extra=env).stdout)
                    self.assertIn("migrate-checkout-identity", [a["action"] for a in dry["plannedActions"]], dry)
                    applied = json.loads(_run_cli(["upgrade", str(ws), "--json"], env_extra=env).stdout)
                    self.assertTrue(applied["updated"], applied)
                    cfg_after = json.loads(cfg_path.read_text(encoding="utf-8"))
                    self.assertTrue(cfg_after.get("repoRootCommits"))
                    st_mig = json.loads(_run_cli(["start", str(ws), "app", "--json"], env_extra=env).stdout)
                    self.assertEqual(st_mig["checkout"]["status"], "verified")

                # Swap Alpha with unrelated Bravo at exact same path
                repo.rename(base / f"moved-{mode}")
                _init_repo(repo, {"README.md": "# Bravo\n", "TODO.md": "- [ ] Bravo\n", "check.py": "print('Bravo')\n"})
                st_swap = json.loads(_run_cli(["start", str(ws), "app", "--json"], env_extra=env).stdout)
                self.assertEqual(st_swap["checkout"]["status"], "identity_mismatch", f"mode={mode}: {st_swap}")
                c_swap = _run_cli(
                    [
                        "close", str(ws), "app", "--task", "Alpha", "--result", "Impostor",
                        "--evidence", "check.py", "--verify-cmd", f"{sys.executable} check.py",
                        "--strict-evidence", "--next-action", "Stop",
                    ],
                    env_extra=env,
                )
                self.assertNotEqual(c_swap.returncode, 0, f"mode={mode} strict close must fail on swapped repo")

    def test_toctou_code_or_head_mutation_during_verify_cmd_invalidates_verification(self) -> None:
        """P0/P1-2 (during.py): mutating tracked file or HEAD while --verify-cmd runs invalidates verification."""
        for mode in ("uncommitted", "commit"):
            with tempfile.TemporaryDirectory() as td:
                base = Path(td)
                env = os.environ.copy()
                env.update({"HOME": str(base), "AIWA_STATE_DIR": str(base / "state"), "PYTHONDONTWRITEBYTECODE": "1"})
                repo = base / "ledger"
                _init_repo(
                    repo,
                    {
                        "README.md": "# Billing\n",
                        "TODO.md": "- [ ] Billing\n",
                        "amount.py": "amount = 20\n",
                        "test_cost.py": (
                            "from amount import amount\n"
                            "from unittest import TestCase\n"
                            "from pathlib import Path\n"
                            "import time\n"
                            "class T(TestCase):\n"
                            "    def test_amount(self):\n"
                            "        self.assertEqual(amount, 20)\n"
                            "        Path('../read').touch()\n"
                            "        for _ in range(400):\n"
                            "            if Path('../resume').exists():\n"
                            "                return\n"
                            "            time.sleep(0.01)\n"
                            "        self.fail('sync timeout')\n"
                        ),
                    },
                )
                ws = base / "ws"
                self.assertEqual(_run_cli(["adopt", str(repo), "--workspace", str(ws)], env_extra=env).returncode, 0)

                proc = subprocess.Popen(
                    [
                        sys.executable, str(CLI), "close", str(ws), "ledger",
                        "--task", "Billing", "--result", "Billing test passed",
                        "--evidence", "amount.py",
                        "--verify-cmd", f"{sys.executable} -m unittest -v",
                        "--strict-evidence", "--next-action", "Release", "--json",
                    ],
                    cwd=str(base), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                for _ in range(400):
                    if (base / "read").exists():
                        break
                    time.sleep(0.01)
                self.assertTrue((base / "read").exists())
                (repo / "amount.py").write_text("amount = 119\n", encoding="utf-8")
                if mode == "commit":
                    _git(repo, "commit", "-qam", "concurrent break")
                (base / "resume").touch()
                out, _ = proc.communicate(timeout=20)
                self.assertNotEqual(proc.returncode, 0, f"mode={mode}: strict close must fail on TOCTOU mutation: {out}")
                self.assertIn("verification_invalidated", out)

                # Non-strict close also marks invalidated (not verified, task stays In Review, not Done)
                (repo / "amount.py").write_text("amount = 20\n", encoding="utf-8")
                (base / "read").unlink(missing_ok=True)
                (base / "resume").unlink(missing_ok=True)
                proc2 = subprocess.Popen(
                    [
                        sys.executable, str(CLI), "close", str(ws), "ledger",
                        "--task", "Billing", "--result", "Billing test passed",
                        "--evidence", "amount.py",
                        "--verify-cmd", f"{sys.executable} -m unittest -v",
                        "--next-action", "Release", "--json",
                    ],
                    cwd=str(base), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                )
                for _ in range(400):
                    if (base / "read").exists():
                        break
                    time.sleep(0.01)
                (repo / "amount.py").write_text("amount = 119\n", encoding="utf-8")
                (base / "resume").touch()
                out2, _ = proc2.communicate(timeout=20)
                self.assertEqual(proc2.returncode, 0, out2)
                c_data = json.loads(out2)
                self.assertTrue(c_data["commandVerification"]["invalidated"])
                self.assertFalse(c_data["commandVerification"]["ok"])
                self.assertEqual(c_data["task"]["status"], "In Review")
                st = json.loads(_run_cli(["start", str(ws), "ledger", "--json"], env_extra=env).stdout)
                self.assertFalse(st["verification"]["verified"])
                self.assertEqual(st["verification"]["status"], "failed")

    def test_shallow_unshallow_and_full_to_shallow_rebind_and_unavailable_checkout_reporting(self) -> None:
        """P1-3 & P1-4 (move.py A, B, C): shallow->unshallow, full->shallow rebind, unavailable checkout visibility."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {"HOME": str(base), "AIWA_STATE_DIR": str(base / "state")}
            src = base / "upstream" / "app"
            _init_repo(src, {"README.md": "# Alpha\n", "TODO.md": "- [ ] Alpha\n", "check.py": "print('ok')\n"})
            (src / "README.md").write_text("# Alpha\n\nSecond commit\n", encoding="utf-8")
            _git(src, "commit", "-qam", "second")

            # B: Shallow clone -> adopt -> close -> git fetch --unshallow -> stays verified!
            sh = base / "shallow" / "app"
            sh.parent.mkdir()
            subprocess.run(["git", "clone", "-q", "--depth", "1", src.as_uri(), str(sh)], check=True)
            ws_sh = base / "ws-shallow"
            self.assertEqual(_run_cli(["adopt", str(sh), "--workspace", str(ws_sh)], env_extra=env).returncode, 0)
            self.assertEqual(
                _run_cli(
                    [
                        "close", str(ws_sh), "app", "--task", "Alpha", "--result", "ok",
                        "--evidence", "check.py", "--verify-cmd", f"{sys.executable} check.py",
                        "--strict-evidence", "--next-action", "next",
                    ],
                    env_extra=env,
                ).returncode,
                0,
            )
            _git(sh, "fetch", "--unshallow")
            st_un = json.loads(_run_cli(["start", str(ws_sh), "app", "--json"], env_extra=env).stdout)
            self.assertEqual(st_un["checkout"]["status"], "verified", st_un)
            self.assertEqual(
                _run_cli(
                    [
                        "close", str(ws_sh), "app", "--task", "Alpha", "--result", "still ok",
                        "--evidence", "check.py", "--verify-cmd", f"{sys.executable} check.py",
                        "--strict-evidence", "--next-action", "done",
                    ],
                    env_extra=env,
                ).returncode,
                0,
            )

            # C: Full clone -> rebind to shallow clone of same repo succeeds without --force
            ws_full = base / "ws-full"
            self.assertEqual(_run_cli(["adopt", str(src), "--workspace", str(ws_full)], env_extra=env).returncode, 0)
            sh2 = base / "second" / "app"
            sh2.parent.mkdir()
            subprocess.run(["git", "clone", "-q", "--depth", "1", src.as_uri(), str(sh2)], check=True)
            rb = _run_cli(["checkout-rebind", str(ws_full), "app", str(sh2), "--dry-run", "--json"], env_extra=env)
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            self.assertTrue(json.loads(rb.stdout)["historyCompatible"])

            # A: Unavailable / moved checkout warns clearly in start, status-card, and status-index
            moved = base / "moved-app"
            sh.rename(moved)
            st_miss = json.loads(_run_cli(["start", str(ws_sh), "app", "--json"], env_extra=env).stdout)
            self.assertEqual(st_miss["checkout"]["status"], "invalid")
            self.assertTrue(st_miss["staleness"]["stale"], st_miss)
            st_txt = _run_cli(["start", str(ws_sh), "app"], env_extra=env).stdout
            self.assertIn("unavailable", st_txt.lower())
            card_md = _run_cli(["status-card", str(ws_sh), "app"], env_extra=env).stdout
            self.assertIn("Unavailable", card_md)
            card_j = json.loads(_run_cli(["status-card", str(ws_sh), "app", "--json"], env_extra=env).stdout)
            self.assertEqual(card_j["codeState"], "checkout_unavailable")
            self.assertEqual(card_j["currentVerification"], "unknown")
            idx_md = _run_cli(["status-index", str(ws_sh), "--project", "app"], env_extra=env).stdout
            self.assertIn("Unavailable", idx_md)

    def test_t9627_clone_identity_case_insensitive_close_and_empty_replace_tasks(self) -> None:
        """T-9627: clone refuses swapped history, close matches case-insensitively, empty replace-tasks clears table."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {"HOME": str(base), "AIWA_STATE_DIR": str(base / "state")}

            # 1. Case-insensitive task match in close --task
            ws = base / "ws-case"
            self.assertEqual(_run_cli(["setup", str(ws), "demo"], env_extra=env).returncode, 0)
            self.assertEqual(
                _run_cli(
                    ["task-add", str(ws), "demo", "--task", "Build", "--owner", "me", "--next-action", "go"],
                    env_extra=env,
                ).returncode,
                0,
            )
            self.assertEqual(
                _run_cli(
                    [
                        "close", str(ws), "demo", "--task", "build", "--result", "built",
                        "--evidence", "AGENTS.md", "--next-action", "ship",
                    ],
                    env_extra=env,
                ).returncode,
                0,
            )
            upg = json.loads(_run_cli(["upgrade", str(ws), "--dry-run", "--json"], env_extra=env).stdout)
            self.assertEqual(upg["duplicateTasks"], [], upg)

            # 2. adopt --replace-tasks with empty TODO.md honestly clears TASKS.md
            repo = base / "empty-todo"
            _init_repo(repo, {"README.md": "# Empty\n", "TODO.md": "- [ ] original\n"})
            ws_emp = base / "ws-emp"
            self.assertEqual(_run_cli(["adopt", str(repo), "--workspace", str(ws_emp)], env_extra=env).returncode, 0)
            (repo / "TODO.md").write_text("# TODO\n", encoding="utf-8")
            rep = _run_cli(["adopt", str(repo), "--workspace", str(ws_emp), "--replace-tasks", "--json"], env_extra=env)
            self.assertEqual(rep.returncode, 0, rep.stdout + rep.stderr)
            tl = json.loads(_run_cli(["task-list", str(ws_emp), "empty-todo", "--json"], env_extra=env).stdout)
            self.assertEqual(tl.get("items", []), [], tl)
            self.assertEqual(_run_cli(["check", str(ws_emp)], env_extra=env).returncode, 0)

            # 3. clone_project refuses unrelated Git history and preserves original repoRootCommits
            # Note: clone_project requires https://github.com/ URL, so test directly via git URL rewrite or unit call
            bare_orig = base / "orig.git"
            bare_fake = base / "fake.git"
            src_orig = base / "src-orig"
            src_fake = base / "src-fake"
            _init_repo(src_orig, {"README.md": "# Orig\n"})
            _init_repo(src_fake, {"README.md": "# Fake\n"})
            subprocess.run(["git", "clone", "-q", "--bare", str(src_orig), str(bare_orig)], check=True)
            subprocess.run(["git", "clone", "-q", "--bare", str(src_fake), str(bare_fake)], check=True)
            ws_cl = base / "ws-clone"
            co1 = base / "co-orig"
            gh_url = "https://github.com/example/swaptest"
            cfg_env = dict(env, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{bare_orig.as_uri()}.insteadOf", GIT_CONFIG_VALUE_0=gh_url)
            self.assertEqual(
                _run_cli(["setup", str(ws_cl), "demo", "--github", gh_url, "--checkout", str(co1)], env_extra=cfg_env).returncode,
                0,
            )
            orig_cfg = json.loads((ws_cl / "10 Projects" / "demo" / "project.json").read_text(encoding="utf-8"))
            orig_roots = orig_cfg["repoRootCommits"]

            # Now remote points to unrelated fake repo
            co2 = base / "co-fake"
            fake_env = dict(env, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{bare_fake.as_uri()}.insteadOf", GIT_CONFIG_VALUE_0=gh_url)
            cl_p = _run_cli(["clone", str(ws_cl), "demo", str(co2)], env_extra=fake_env)
            self.assertNotEqual(cl_p.returncode, 0, f"clone must reject unrelated history: {cl_p.stdout}")
            after_cfg = json.loads((ws_cl / "10 Projects" / "demo" / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(after_cfg["repoRootCommits"], orig_roots)


if __name__ == "__main__":
    unittest.main()
