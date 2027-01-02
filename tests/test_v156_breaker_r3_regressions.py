"""Regression tests for AIWA v1.5.6 (all 3 bugs caught autonomously by Execution Breaker Round 3).

1. P0-1 (repro_setup_identity): `setup --github` / `clone` persists `repoRootCommits` so replacing
   the checkout with an unrelated Git repository carrying the exact same `origin` URL fails closed.
2. P0-2 (repro_unborn): re-running `adopt` when an unborn (`git init`, 0 commits) or non-git directory
   replaces the original adopted repo fails closed instead of importing foreign tasks.
3. P1-1 (repro_separator): deleting the Markdown table delimiter row in `TASKS.md` is rejected by
   `aiwa check` and cleanly recovered (with archive backup) by `aiwa upgrade`.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "aiworkspace.py"


def _run_cli(args: list[str], *, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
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
    _git(repo, "init")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "initial commit")


class TestV156BreakerR3Regressions(unittest.TestCase):
    def test_setup_github_persists_root_commits_and_blocks_impostor_with_same_origin(self) -> None:
        """P0-1: setup --github --checkout records repoRootCommits so impostor with identical origin fails closed."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws = base / "AIWorkspace"
            origin_url = "https://github.com/example/demo"
            checkout = base / "demo"
            _init_repo(checkout, {"README.md": "# Original\n", "app.py": "print('orig')\n"})
            _git(checkout, "remote", "add", "origin", origin_url)

            env = {"AIWA_STATE_DIR": str(base / "state")}
            s_p = _run_cli(
                ["setup", str(ws), "demo", "--github", origin_url, "--checkout", str(checkout)],
                env_extra=env,
            )
            self.assertEqual(s_p.returncode, 0, s_p.stdout + s_p.stderr)
            cfg = json.loads((ws / "10 Projects" / "demo" / "project.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg.get("repoRootCommits"), f"expected repoRootCommits in project.json, got {cfg}")

            # Replace checkout with an unrelated Git repository carrying the EXACT same remote.origin.url
            shutil.rmtree(checkout)
            _init_repo(checkout, {"README.md": "# Replacement\n", "app.py": "print('impostor')\n"})
            _git(checkout, "remote", "add", "origin", origin_url)

            c_p = _run_cli(
                [
                    "close", str(ws), "demo",
                    "--result", "replacement",
                    "--evidence", "app.py",
                    "--strict-evidence",
                    "--verify-cmd", f"{sys.executable} -c \"print('ok')\"",
                    "--next-action", "next",
                    "--json",
                ],
                env_extra=env,
            )
            self.assertNotEqual(c_p.returncode, 0, f"expected strict close to reject impostor with same origin: {c_p.stdout}")

            # Re-running setup on the impostor checkout must also refuse
            s2_p = _run_cli(
                ["setup", str(ws), "demo", "--github", origin_url, "--checkout", str(checkout)],
                env_extra=env,
            )
            self.assertNotEqual(s2_p.returncode, 0, f"expected setup to reject impostor checkout: {s2_p.stdout}")

    def test_re_adopt_rejects_unborn_repo_at_old_path_and_preserves_tasks(self) -> None:
        """P0-2: replacing adopted repo with unborn `git init` at same path must NOT import foreign tasks."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws = base / "AIWorkspace"
            repo = base / "demo"
            moved = base / "demo-moved"
            _init_repo(repo, {"README.md": "# Real Demo\n", "TODO.md": "- [ ] Original task\n"})
            env = {"AIWA_STATE_DIR": str(base / "state")}

            a1 = _run_cli(["adopt", str(repo), "--workspace", str(ws)], env_extra=env)
            self.assertEqual(a1.returncode, 0, a1.stdout + a1.stderr)

            # Move real repo away and create an unborn `git init` directory with foreign TODO.md
            shutil.move(str(repo), str(moved))
            repo.mkdir()
            _git(repo, "init")
            (repo / "TODO.md").write_text("- [ ] FOREIGN task\n", encoding="utf-8")

            a2 = _run_cli(["adopt", str(repo), "--workspace", str(ws)], env_extra=env)
            self.assertNotEqual(a2.returncode, 0, f"expected adopt to reject unborn repo at old path: {a2.stdout}")
            tasks_txt = (ws / "10 Projects" / "demo" / "TASKS.md").read_text(encoding="utf-8")
            self.assertNotIn("FOREIGN task", tasks_txt)
            self.assertIn("Original task", tasks_txt)

    def test_check_rejects_missing_table_separator_and_upgrade_recovers_it(self) -> None:
        """P1-1: deleting the TASKS.md separator row fails check and is recovered by upgrade with backup."""
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ws = base / "AIWorkspace"
            env = {"AIWA_STATE_DIR": str(base / "state")}
            self.assertEqual(_run_cli(["setup", str(ws), "demo"], env_extra=env).returncode, 0)
            self.assertEqual(_run_cli(["task-add", str(ws), "demo", "--task", "Keep me", "--owner", "me", "--next-action", "Verify"], env_extra=env).returncode, 0)

            tasks_path = ws / "10 Projects" / "demo" / "TASKS.md"
            orig = tasks_path.read_text(encoding="utf-8")
            broken = "\n".join(ln for ln in orig.splitlines() if not ln.strip().startswith("| ---")) + "\n"
            tasks_path.write_text(broken, encoding="utf-8")

            chk_bad = _run_cli(["check", str(ws)], env_extra=env)
            self.assertNotEqual(chk_bad.returncode, 0, f"check must fail when separator row is missing: {chk_bad.stdout}")

            upg_dry = _run_cli(["upgrade", str(ws), "--dry-run", "--json"], env_extra=env)
            self.assertEqual(upg_dry.returncode, 0, upg_dry.stdout + upg_dry.stderr)
            dry_data = json.loads(upg_dry.stdout)
            actions = [p.get("action") for p in dry_data.get("plannedActions", [])]
            self.assertIn("repair-missing-task-separator", actions, dry_data)

            upg_apply = _run_cli(["upgrade", str(ws), "--json"], env_extra=env)
            self.assertEqual(upg_apply.returncode, 0, upg_apply.stdout + upg_apply.stderr)

            chk_ok = _run_cli(["check", str(ws)], env_extra=env)
            self.assertEqual(chk_ok.returncode, 0, chk_ok.stdout + chk_ok.stderr)

            tl = _run_cli(["task-list", str(ws), "demo", "--json"], env_extra=env)
            self.assertEqual(tl.returncode, 0, tl.stdout + tl.stderr)
            tl_data = json.loads(tl.stdout)
            rows = tl_data.get("items") if isinstance(tl_data, dict) else tl_data
            titles = [t["task"] for t in (rows or [])]
            self.assertIn("Keep me", titles)


if __name__ == "__main__":
    unittest.main()
