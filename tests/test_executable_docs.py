"""Layer 3 Executable Docs CI Gate for lozhechkin/aiw.

Extracts every fenced ```bash block from README.md and executes it literally inside
a clean temporary $HOME, plus validates flagship opt-in module demo commands so
documented commands can never drift from real CLI behavior.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
FENCED_BASH_RE = re.compile(r"```bash\n([\s\S]*?)\n```")


class TestExecutableDocs(unittest.TestCase):
    def test_readme_bash_blocks_execute_literally_in_clean_home(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        blocks = FENCED_BASH_RE.findall(readme)
        self.assertGreaterEqual(len(blocks), 2, "Expected at least 2 fenced bash blocks in README.md")

        for idx, block in enumerate(blocks, 1):
            with tempfile.TemporaryDirectory(prefix=f"aiw-doc-{idx}-") as td:
                home = Path(td)
                # Block 2 references a pre-existing synced folder parent and an existing checkout for placeholder repo.
                (home / "path" / "to" / "synced-drive").mkdir(parents=True, exist_ok=True)
                if "your-account/demo" in block:
                    demo_co = home / "Projects" / "demo"
                    demo_co.mkdir(parents=True, exist_ok=True)
                    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(demo_co), check=True)
                    (demo_co / "README.md").write_text("# Demo\n", encoding="utf-8")
                    subprocess.run(["git", "add", "."], cwd=str(demo_co), check=True)
                    subprocess.run(
                        [
                            "git", "-c", "user.name=DocsBot", "-c", "user.email=docs@example.invalid",
                            "-c", "commit.gpgsign=false", "commit", "-qm", "init",
                        ],
                        cwd=str(demo_co),
                        check=True,
                    )
                    subprocess.run(
                        ["git", "remote", "add", "origin", "https://github.com/your-account/demo"],
                        cwd=str(demo_co),
                        check=True,
                    )
                env = dict(os.environ, HOME=str(home), PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0")
                exec_block = block
                run_cwd = REPO_ROOT
                if "https://github.com/lozhechkin/aiw.git" in exec_block:
                    # Execute the top-level clone+demo block from an EMPTY directory against local REPO_ROOT
                    # so offline CI tests the literal command structure before the release tag is published.
                    exec_block = re.sub(
                        r"git clone\s+--branch\s+v[0-9.]+\s+--depth\s+1\s+https://github\.com/lozhechkin/aiw\.git",
                        f"git clone --depth 1 file://{REPO_ROOT}",
                        exec_block,
                    )
                    run_cwd = home
                proc = subprocess.run(
                    ["bash", "-eu", "-c", exec_block],
                    cwd=str(run_cwd),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"README.md bash block #{idx} failed (exit={proc.returncode}):\n"
                    f"--- BLOCK ---\n{block}\n--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}",
                )

    def test_flagship_module_demo_commands_execute_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aiw-mod-demos-") as td:
            home = Path(td)
            env = dict(os.environ, HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
            commands = [
                [sys.executable, "modules/finops-registry/sub_manager.py", "demo"],
                [
                    sys.executable, "modules/llm-router/llm_router.py", "plan",
                    "--pool", "modules/llm-router/llm-pool.example.yaml",
                    "--quotas-json", "modules/llm-router/quotas.example.json",
                    "--profile", "aiwa-fast",
                ],
                [sys.executable, "modules/second-brain-wiki/wiki_tool.py", "init", str(home / "wiki")],
                [sys.executable, "modules/second-brain-wiki/wiki_tool.py", "build", str(home / "wiki")],
                [sys.executable, "modules/second-brain-wiki/wiki_tool.py", "check", str(home / "wiki")],
                [
                    sys.executable, "modules/second-brain-wiki/wiki_tool.py", "slice",
                    str(home / "wiki"), "--max-sensitivity", "personal",
                ],
                [sys.executable, "modules/voice-to-action/voice_to_action.py", "demo"],
            ]
            for cmd in commands:
                proc = subprocess.run(
                    cmd,
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"Documented module command failed: {cmd}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
                )


if __name__ == "__main__":
    unittest.main()
