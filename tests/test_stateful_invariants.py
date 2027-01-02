"""Deterministic stateful invariant & adversarial lifecycle tests for AIWA Core.

Rather than testing single commands in isolation, this suite runs seeded multi-step
lifecycle sequences (adopt -> work -> dirty -> close -> revert-to-clean -> re-adopt ->
failed --verify-cmd -> slug collision -> upgrade) and asserts global system invariants
across EVERY read projection (`start`, `summary`, `status-card`, `check`, `HANDOFF.md`)
after EVERY transition.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = REPO_ROOT / "aiworkspace.py"


def _run_cli(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, str(CLI_PATH), *args],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _git(repo: Path, *args: str) -> str:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="Invariant Bot",
        GIT_AUTHOR_EMAIL="bot@example.invalid",
        GIT_COMMITTER_NAME="Invariant Bot",
        GIT_COMMITTER_EMAIL="bot@example.invalid",
    )
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def _init_repo(repo: Path, initial_todo: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "TODO.md").write_text(initial_todo, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")


class TestStatefulInvariants(unittest.TestCase):
    def _assert_global_invariants(
        self,
        *,
        ws: Path,
        slug: str,
        expected_tasks: set[str],
        done_tasks: set[str],
        last_cmd_failed: bool | None,
        expect_stale: bool,
        step_label: str,
    ) -> None:
        # 1. Structural integrity (`aiwa check`) MUST pass after every transition.
        chk = _run_cli(["check", str(ws)])
        self.assertEqual(chk.returncode, 0, f"[{step_label}] aiwa check failed:\n{chk.stdout}\n{chk.stderr}")

        # 2. Task conservation: no Done or workspace task may silently disappear.
        tasks_md = (ws / "10 Projects" / slug / "TASKS.md").read_text(encoding="utf-8")
        for title in expected_tasks:
            self.assertIn(title, tasks_md, f"[{step_label}] Silent task loss: {title!r} missing from TASKS.md")
        for done_title in done_tasks:
            matching_lines = [ln for ln in tasks_md.splitlines() if done_title in ln]
            self.assertTrue(matching_lines, f"[{step_label}] Done task missing: {done_title!r}")
            self.assertTrue(
                any("| Done |" in ln for ln in matching_lines),
                f"[{step_label}] Done task regressed status: {matching_lines}",
            )

        # 3. Cross-view projection consistency: start --json, summary --json, status-card, HANDOFF.md
        start_p = _run_cli(["start", str(ws), slug, "--json"])
        self.assertEqual(start_p.returncode, 0, f"[{step_label}] start --json failed: {start_p.stderr}")
        start_j = json.loads(start_p.stdout)

        sum_p = _run_cli(["summary", str(ws), "--json"])
        self.assertEqual(sum_p.returncode, 0, f"[{step_label}] summary --json failed: {sum_p.stderr}")
        sum_all = json.loads(sum_p.stdout)
        sum_projects = sum_all.get("projects") or []
        sum_j = next((p for p in sum_projects if p.get("slug") == slug), {})
        self.assertTrue(sum_j, f"[{step_label}] project {slug!r} missing from summary --json")

        card_p = _run_cli(["status-card", str(ws), slug])
        self.assertEqual(card_p.returncode, 0, f"[{step_label}] status-card failed: {card_p.stderr}")
        card_txt = card_p.stdout
        handoff_txt = (ws / "10 Projects" / slug / "HANDOFF.md").read_text(encoding="utf-8")

        self.assertEqual(
            start_j.get("verification"),
            sum_j.get("verification"),
            f"[{step_label}] start vs summary verification mismatch",
        )

        if last_cmd_failed is True:
            self.assertFalse(
                bool((start_j.get("verification") or {}).get("verified")),
                f"[{step_label}] expected verification.verified==False, got {start_j.get('verification')}",
            )
            self.assertEqual(
                (start_j.get("verification") or {}).get("commandStatus"),
                "failed",
                f"[{step_label}] expected verification.commandStatus=='failed', got {start_j.get('verification')}",
            )
            self.assertFalse(start_j["handoff"].get("Last verified result"), f"[{step_label}] start JSON leaked verified result on failed cmd")
            self.assertFalse(sum_j["handoff"].get("Last verified result"), f"[{step_label}] summary JSON leaked verified result on failed cmd")
            card_j = json.loads(_run_cli(["status-card", str(ws), slug, "--json"]).stdout)
            self.assertIsNone(card_j.get("lastVerifiedResult"), f"[{step_label}] status-card JSON leaked lastVerifiedResult on failed cmd")
            self.assertNotIn("Last verified result:", handoff_txt, f"[{step_label}] HANDOFF mislabels failed verify-cmd")
            self.assertNotIn("Last verified result:", card_txt, f"[{step_label}] status-card mislabels failed verify-cmd")
            self.assertIn("FAILED", card_txt, f"[{step_label}] status-card missing FAILED indicator")
        elif last_cmd_failed is False:
            self.assertTrue(
                bool((start_j.get("verification") or {}).get("verified")),
                f"[{step_label}] expected verification.verified==True, got {start_j.get('verification')}",
            )
            self.assertEqual(
                (start_j.get("verification") or {}).get("commandStatus"),
                "passed",
                f"[{step_label}] expected verification.commandStatus=='passed', got {start_j.get('verification')}",
            )

        # 4. Staleness symmetry (clean->dirty, dirty->different dirty, dirty->clean revert, new commit)
        staleness = start_j.get("staleness") or {}
        self.assertEqual(
            bool(staleness.get("stale")),
            expect_stale,
            f"[{step_label}] stale mismatch: expected {expect_stale}, got {staleness.get('stale')} warnings={staleness.get('warnings')}",
        )
        card_staleness = json.loads(_run_cli(["status-card", str(ws), slug, "--json"]).stdout).get("staleness") or {}
        self.assertEqual(
            bool(card_staleness.get("stale")),
            expect_stale,
            f"[{step_label}] status-card stale mismatch: expected {expect_stale}, got {card_staleness}",
        )

    def test_seeded_adversarial_lifecycle_state_machine(self) -> None:
        """Run 2 deterministic seeds x 14 stateful transitions and verify all invariants after every step."""
        for seed in (101, 202):
            rng = random.Random(seed)
            with tempfile.TemporaryDirectory() as td:
                base = Path(td)
                ws = base / "AIWorkspace"
                repo_a = base / "one" / "ledger"
                repo_b = base / "two" / "ledger"
                _init_repo(repo_a, "# TODO\n- [ ] Alpha baseline\n- [ ] Beta baseline\n")
                _init_repo(repo_b, "# TODO\n- [ ] Foreign repo task\n")

                # Initial adopt (creates workspace & adopts repo_a)
                adopt_p = _run_cli(["adopt", str(repo_a), "--workspace", str(ws)])
                self.assertEqual(adopt_p.returncode, 0, adopt_p.stdout + adopt_p.stderr)
                slug = "ledger"

                expected_tasks = {"Alpha baseline", "Beta baseline"}
                done_tasks: set[str] = set()
                last_cmd_failed: bool | None = None
                repo_state_token = ("clean", _git(repo_a, "rev-parse", "HEAD"), "")
                closed_state_token: tuple[str, str, str] | None = None
                revision_counter = 1

                actions = [
                    "edit_dirty",
                    "revert_clean",
                    "commit_change",
                    "task_add",
                    "close_pass",
                    "close_fail",
                    "close_strict_fail",
                    "re_adopt_new_todo",
                    "collision_adopt",
                    "upgrade",
                ]

                for step_idx in range(14):
                    # Guarantee critical adversarial transitions happen early in every seed
                    if step_idx == 0:
                        act = "edit_dirty"
                    elif step_idx == 1:
                        act = "close_pass"
                    elif step_idx == 2:
                        act = "revert_clean"
                    elif step_idx == 3:
                        act = "collision_adopt"
                    elif step_idx == 4:
                        act = "close_fail"
                    elif step_idx == 5:
                        act = "re_adopt_new_todo"
                    else:
                        act = rng.choice(actions)

                    label = f"seed={seed} step={step_idx} act={act}"

                    if act == "edit_dirty":
                        revision_counter += 1
                        (repo_a / "app.py").write_text(f"VALUE = {revision_counter}\n", encoding="utf-8")
                        repo_state_token = ("dirty", _git(repo_a, "rev-parse", "HEAD"), f"VALUE={revision_counter}")
                    elif act == "revert_clean":
                        _git(repo_a, "checkout", "--", "app.py")
                        repo_state_token = ("clean", _git(repo_a, "rev-parse", "HEAD"), "")
                    elif act == "commit_change":
                        revision_counter += 1
                        (repo_a / "app.py").write_text(f"VALUE = {revision_counter}\n", encoding="utf-8")
                        _git(repo_a, "add", "app.py")
                        _git(repo_a, "commit", "-m", f"rev {revision_counter}")
                        repo_state_token = ("clean", _git(repo_a, "rev-parse", "HEAD"), "")
                    elif act == "task_add":
                        title = f"Workspace task s{seed}-{step_idx}"
                        p = _run_cli(["task-add", str(ws), slug, "--task", title, "--owner", "Owner", "--next-action", "Check invariant"])
                        self.assertEqual(p.returncode, 0, f"[{label}] task-add failed: {p.stderr}")
                        expected_tasks.add(title)
                    elif act == "close_pass":
                        task_title = "Alpha baseline"
                        p = _run_cli([
                            "close", str(ws), slug,
                            "--result", f"Step {step_idx} verified ok",
                            "--evidence", f"10 Projects/{slug}/TASKS.md",
                            "--verify-cmd", f"{sys.executable} -c \"import sys; sys.exit(0)\"",
                            "--strict-evidence",
                            "--task", task_title,
                            "--task-status", "Done",
                            "--next-action", f"Proceed after step {step_idx}",
                        ])
                        self.assertEqual(p.returncode, 0, f"[{label}] close_pass failed: {p.stdout}\n{p.stderr}")
                        done_tasks.add(task_title)
                        last_cmd_failed = False
                        closed_state_token = repo_state_token
                    elif act == "close_fail":
                        p = _run_cli([
                            "close", str(ws), slug,
                            "--result", f"Step {step_idx} reported ok despite failing check",
                            "--evidence", f"10 Projects/{slug}/TASKS.md",
                            "--verify-cmd", f"{sys.executable} -c \"import sys; sys.exit(1)\"",
                            "--task", "Beta baseline",
                            "--next-action", f"Investigate failure from step {step_idx}",
                        ])
                        self.assertEqual(p.returncode, 0, f"[{label}] close_fail failed: {p.stdout}\n{p.stderr}")
                        # Without explicit --task-status, failed verify-cmd MUST NOT mark task Done
                        tasks_txt = (ws / "10 Projects" / slug / "TASKS.md").read_text(encoding="utf-8")
                        beta_lines = [ln for ln in tasks_txt.splitlines() if "Beta baseline" in ln]
                        self.assertFalse(any("| Done |" in ln for ln in beta_lines), f"[{label}] Beta wrongly marked Done")
                        last_cmd_failed = True
                        closed_state_token = repo_state_token
                    elif act == "close_strict_fail":
                        before_h = (ws / "10 Projects" / slug / "HANDOFF.md").read_bytes()
                        before_t = (ws / "10 Projects" / slug / "TASKS.md").read_bytes()
                        p = _run_cli([
                            "close", str(ws), slug,
                            "--result", "Should be rejected",
                            "--evidence", f"10 Projects/{slug}/TASKS.md",
                            "--verify-cmd", f"{sys.executable} -c \"import sys; sys.exit(2)\"",
                            "--strict-evidence",
                            "--next-action", "Never written",
                        ])
                        self.assertNotEqual(p.returncode, 0, f"[{label}] strict-evidence MUST reject failing cmd")
                        self.assertEqual((ws / "10 Projects" / slug / "HANDOFF.md").read_bytes(), before_h)
                        self.assertEqual((ws / "10 Projects" / slug / "TASKS.md").read_bytes(), before_t)
                    elif act == "re_adopt_new_todo":
                        new_todo = f"Imported todo s{seed}-{step_idx}"
                        with (repo_a / "TODO.md").open("a", encoding="utf-8") as fh:
                            fh.write(f"- [ ] {new_todo}\n")
                        _git(repo_a, "add", "TODO.md")
                        _git(repo_a, "commit", "-m", f"add {new_todo}")
                        repo_state_token = ("dirty" if repo_state_token[0] == "dirty" else "clean", _git(repo_a, "rev-parse", "HEAD"), repo_state_token[2])
                        p = _run_cli(["adopt", str(repo_a), "--workspace", str(ws)])
                        self.assertEqual(p.returncode, 0, f"[{label}] re-adopt failed: {p.stdout}\n{p.stderr}")
                        expected_tasks.add(new_todo)
                    elif act == "collision_adopt":
                        before_proj = (ws / "10 Projects" / slug / "project.json").read_bytes()
                        before_tasks = (ws / "10 Projects" / slug / "TASKS.md").read_bytes()
                        p = _run_cli(["adopt", str(repo_b), "--workspace", str(ws)])
                        self.assertNotEqual(p.returncode, 0, f"[{label}] slug collision MUST fail closed")
                        self.assertEqual((ws / "10 Projects" / slug / "project.json").read_bytes(), before_proj)
                        self.assertEqual((ws / "10 Projects" / slug / "TASKS.md").read_bytes(), before_tasks)
                    elif act == "upgrade":
                        p = _run_cli(["upgrade", str(ws)])
                        self.assertEqual(p.returncode, 0, f"[{label}] upgrade failed: {p.stdout}\n{p.stderr}")

                    expect_stale = closed_state_token is not None and repo_state_token != closed_state_token
                    self._assert_global_invariants(
                        ws=ws,
                        slug=slug,
                        expected_tasks=expected_tasks,
                        done_tasks=done_tasks,
                        last_cmd_failed=last_cmd_failed,
                        expect_stale=expect_stale,
                        step_label=label,
                    )

    def test_readme_demo_command_executes_cleanly(self) -> None:
        """Verify the headline README `python3 aiworkspace.py demo` command exits 0 cleanly."""
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("python3 aiworkspace.py demo", readme)
        p = _run_cli(["demo"])
        self.assertEqual(p.returncode, 0, f"aiworkspace.py demo failed:\n{p.stdout}\n{p.stderr}")
        self.assertIn("HANDOFF", p.stdout)


if __name__ == "__main__":
    unittest.main()
