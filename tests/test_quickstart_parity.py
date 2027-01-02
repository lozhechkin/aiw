from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import uuid


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
README = REPO_ROOT / "README.md"
QUICKSTART = REPO_ROOT / "docs" / "QUICKSTART.md"


def _github_heading_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"`([^`]*)`", r"\1", slug)
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug)
    return slug


def _markdown_heading_slugs(path: Path) -> set[str]:
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if match:
            base = _github_heading_slug(match.group(1))
            idx = counts.get(base, 0)
            counts[base] = idx + 1
            slugs.add(base if idx == 0 else f"{base}-{idx}")
    return slugs


def _strip_fenced_and_inline_code(markdown_text: str) -> str:
    kept: list[str] = []
    fence_marker: str | None = None
    for line in markdown_text.splitlines():
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            token = match.group(1)
            if fence_marker is None:
                fence_marker = token
                continue
            if token[0] == fence_marker[0] and len(token) >= len(fence_marker) and line.strip() == token:
                fence_marker = None
                continue
        if fence_marker is None:
            kept.append(re.sub(r"`+[^`]*`+", "", line))
    return "\n".join(kept)


class QuickstartParityTests(unittest.TestCase):
    def _run_cli(
        self,
        *args: str,
        env: dict[str, str],
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def test_readme_quickstart_and_two_chat_walkthrough_execute_end_to_end(self) -> None:
        readme_text = README.read_text(encoding="utf-8")
        quickstart_text = QUICKSTART.read_text(encoding="utf-8")

        # Confirm the documented README and QUICKSTART command snippets match the exercised workflow
        self.assertIn(
            'python3 aiworkspace.py doctor --workspace-parent "$(dirname "$workspace")" --require-git',
            readme_text,
        )
        self.assertIn(
            'python3 aiworkspace.py setup "$workspace" demo --github "$repository" --checkout "$checkout"',
            readme_text,
        )
        self.assertIn('python3 aiworkspace.py check "$workspace"', readme_text)
        self.assertIn("git switch -c pilot/first-task", quickstart_text)
        self.assertIn("printf '%s\\n' 'AIWorkspace handoff pilot' > pilot-note.txt", quickstart_text)
        self.assertIn("10 Projects/demo/probe-id.txt", quickstart_text)
        self.assertIn("rain wind rain", quickstart_text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            drive_parent = home / "synced-drive"
            projects_parent = home / "Projects"
            state_home = root / "state"
            remote_repo = root / "remote-demo.git"
            seed_repo = root / "seed-demo"

            for folder in (home, drive_parent, projects_parent, state_home, seed_repo):
                folder.mkdir(parents=True, exist_ok=True)

            # Create a bare Git remote initialized with a README commit (matching README prerequisites)
            subprocess.run(["git", "init", "--quiet", "--bare", str(remote_repo)], check=True)
            subprocess.run(["git", "init", "--quiet", "-b", "main", str(seed_repo)], check=True)
            (seed_repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(seed_repo), "add", "README.md"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(seed_repo),
                    "-c",
                    "user.name=Quickstart",
                    "-c",
                    "user.email=quickstart@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "Initial commit",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(seed_repo), "remote", "add", "origin", str(remote_repo)], check=True)
            subprocess.run(["git", "-C", str(seed_repo), "push", "--quiet", "-u", "origin", "main"], check=True)
            subprocess.run(["git", "-C", str(remote_repo), "symbolic-ref", "HEAD", "refs/heads/main"], check=True)

            repo_url = "https://github.com/example/demo"
            workspace = drive_parent / "AIWorkspace"
            checkout = projects_parent / "demo"

            env = os.environ.copy()
            env.update(
                {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(root / "xdg"),
                    "AIWORKSPACE_STATE_HOME": str(state_home),
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": f"url.file://{remote_repo}.insteadOf",
                    "GIT_CONFIG_VALUE_0": repo_url,
                }
            )

            # 1. README Quick start commands
            self._run_cli("doctor", "--workspace-parent", str(workspace.parent), "--require-git", env=env)
            self._run_cli("setup", str(workspace), "demo", "--github", repo_url, "--checkout", str(checkout), env=env)
            self._run_cli("check", str(workspace), env=env)

            # Without transport-rewrite env overrides, `git remote get-url origin` reports the saved GitHub URL
            clean_git_env = {k: v for k, v in env.items() if not k.startswith("GIT_CONFIG_")}
            origin_out = subprocess.run(
                ["git", "-C", str(checkout), "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                env=clean_git_env,
                check=True,
            ).stdout.strip()
            self.assertEqual(origin_out, repo_url)

            # 2. QUICKSTART "Open a change in GitHub" branch + push steps
            subprocess.run(["git", "-C", str(checkout), "switch", "--quiet", "-c", "pilot/first-task"], env=env, check=True)
            (checkout / "pilot-note.txt").write_text("AIWorkspace handoff pilot\n", encoding="utf-8")
            diff_proc = subprocess.run(
                ["git", "-C", str(checkout), "diff", "--no-index", "--", os.devnull, "pilot-note.txt"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(diff_proc.returncode, 1)
            self.assertIn("+AIWorkspace handoff pilot", diff_proc.stdout)

            subprocess.run(["git", "-C", str(checkout), "add", "pilot-note.txt"], env=env, check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(checkout),
                    "-c",
                    "user.name=Quickstart",
                    "-c",
                    "user.email=quickstart@example.invalid",
                    "commit",
                    "--quiet",
                    "-m",
                    "Add handoff pilot note",
                ],
                env=env,
                check=True,
            )
            subprocess.run(["git", "-C", str(checkout), "push", "--quiet", "-u", "origin", "pilot/first-task"], env=env, check=True)
            pushed_sha = subprocess.run(
                ["git", "-C", str(remote_repo), "rev-parse", "refs/heads/pilot/first-task"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            local_sha = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertEqual(pushed_sha, local_sha)

            # 3. QUICKSTART "Continue a task in a new Antigravity chat" probe continuation
            probe_path = workspace / "10 Projects" / "demo" / "probe-id.txt"
            probe_id = str(uuid.uuid4())
            probe_path.write_text(f"{probe_id}\n", encoding="utf-8")

            distinct_count = len(set(probe_words := "rain wind rain".split()))
            self.assertEqual(len(probe_words), 3)
            self.assertEqual(distinct_count, 2)
            next_action = "Review pilot/first-task in a fresh second chat."

            self._run_cli(
                "close",
                str(workspace),
                "demo",
                "--task",
                f"Probe check ({probe_id}): count distinct words in 'rain wind rain'",
                "--task-owner",
                "AIWA",
                "--task-status",
                "Done",
                "--result",
                f"Recorded probe {probe_id} with distinct word count {distinct_count}.",
                "--evidence",
                f"10 Projects/demo/probe-id.txt ({probe_id}), count={distinct_count}, commit {local_sha}",
                "--next-action",
                next_action,
                "--date",
                "2026-12-09",
                env=env,
            )

            tasks_disk = (workspace / "10 Projects" / "demo" / "TASKS.md").read_text(encoding="utf-8")
            handoff_disk = (workspace / "10 Projects" / "demo" / "HANDOFF.md").read_text(encoding="utf-8")
            for content in (tasks_disk, handoff_disk):
                self.assertIn(probe_id, content)
                self.assertIn(str(distinct_count), content)
                self.assertIn(next_action, content)

            probe_path.unlink()
            self.assertFalse(probe_path.exists())
            self._run_cli("check", str(workspace), env=env)

            # Fresh second process reads only project files via `start --json`
            reopened = json.loads(self._run_cli("start", str(workspace), "demo", "--json", env=env).stdout)
            self.assertEqual(reopened["project"], "demo")
            self.assertEqual(reopened["checkout"]["status"], "verified")
            recorded_result = reopened["handoff"]["Last verified result"] or reopened["handoff"]["Last reported result"]
            self.assertIn(probe_id, recorded_result)
            self.assertIn("2", recorded_result)
            self.assertEqual(reopened["handoff"]["Next action"], next_action)

            # Rerunning `setup` with the same --github and --checkout reuses both and preserves HANDOFF.md
            saved_handoff_bytes = (workspace / "10 Projects" / "demo" / "HANDOFF.md").read_bytes()
            self._run_cli("setup", str(workspace), "demo", "--github", repo_url, "--checkout", str(checkout), env=env)
            self.assertEqual((workspace / "10 Projects" / "demo" / "HANDOFF.md").read_bytes(), saved_handoff_bytes)

    def test_all_repository_markdown_relative_links_and_anchors_resolve(self) -> None:
        markdown_files = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "CHANGELOG.md",
            *sorted((REPO_ROOT / "docs").glob("*.md")),
            *sorted((REPO_ROOT / "templates").glob("*.md")),
        ]
        self.assertGreaterEqual(len(markdown_files), 20)

        slug_cache: dict[Path, set[str]] = {}
        for doc_path in markdown_files:
            clean_text = _strip_fenced_and_inline_code(doc_path.read_text(encoding="utf-8"))
            for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", clean_text):
                raw_target = match.group(1).strip()
                if raw_target.startswith(("http://", "https://", "mailto:")):
                    continue
                path_part, _, fragment = raw_target.partition("#")
                resolved = (doc_path.parent / path_part).resolve() if path_part else doc_path.resolve()
                self.assertTrue(
                    resolved.exists(),
                    msg=f"Broken relative link {raw_target!r} in {doc_path.relative_to(REPO_ROOT)}",
                )
                if fragment and resolved.suffix == ".md":
                    headings = slug_cache.setdefault(resolved, _markdown_heading_slugs(resolved))
                    self.assertIn(
                        fragment,
                        headings,
                        msg=(
                            f"Broken heading anchor #{fragment} in {doc_path.relative_to(REPO_ROOT)} "
                            f"-> {resolved.relative_to(REPO_ROOT)} (available: {sorted(headings)})"
                        ),
                    )


if __name__ == "__main__":
    unittest.main()
