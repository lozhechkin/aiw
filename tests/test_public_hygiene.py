from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("GitHub classic PAT", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("GitHub fine-grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("OpenAI/Anthropic-style key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{25,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("PEM private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

FORBIDDEN_PERSONAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Local Linux user home path", re.compile(r"/home/[a-z0-9_-]+/workspace/", re.IGNORECASE)),
    ("Personal gmail address", re.compile(r"[A-Za-z0-9._%+-]+@gmail\.com\b", re.IGNORECASE)),
]

MAX_UI_EXAMPLES_PER_MODULE = 1
MAX_UI_EXAMPLE_HTML_BYTES = 20 * 1024
OFFTOPIC_EXAMPLE_PATTERN = re.compile(
    r"(?:^|[^a-z0-9])(chess|sudoku|tetris|snake|tic[-_]?tac[-_]?toe|travel[-_]?card|"
    r"weather[-_]?widget|horoscope|trivia|poker|blackjack|flappy)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)


def _public_markdown_files() -> list[Path]:
    files: list[Path] = [REPO_ROOT / "README.md", REPO_ROOT / "CHANGELOG.md"]
    for subdir in ("docs", "modules", "templates"):
        root = REPO_ROOT / subdir
        if root.exists():
            files.extend(sorted(root.rglob("*.md")))
    return files


class PublicHygieneTests(unittest.TestCase):
    def test_no_secrets_or_personal_paths_in_public_files(self) -> None:
        scan_paths: list[Path] = list(_public_markdown_files())
        for ext in ("*.py", "*.toml", "*.yaml", "*.yml", "*.json", "*.jsonc", "*.js", "*.ts", "*.sh"):
            for path in sorted(REPO_ROOT.rglob(ext)):
                if ".git" in path.parts or "__pycache__" in path.parts or "tests" in path.parts:
                    continue
                scan_paths.append(path)

        for path in scan_paths:
            text = path.read_text(encoding="utf-8", errors="ignore")
            rel = path.relative_to(REPO_ROOT)
            for label, pattern in FORBIDDEN_SECRET_PATTERNS:
                self.assertIsNone(
                    pattern.search(text),
                    msg=f"Potential secret ({label}) found in {rel}",
                )
            for label, pattern in FORBIDDEN_PERSONAL_PATTERNS:
                self.assertIsNone(
                    pattern.search(text),
                    msg=f"Personal value ({label}) found in {rel}",
                )

    def test_readme_has_local_quickstart_and_modules_catalog(self) -> None:
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("## 60-second local quick start", readme)
        self.assertIn("modules/README.md", readme)
        self.assertTrue((REPO_ROOT / "modules" / "README.md").is_file())
        self.assertTrue((REPO_ROOT / ".gitleaks.toml").is_file())

    def test_modules_markdown_relative_links_resolve(self) -> None:
        modules_dir = REPO_ROOT / "modules"
        self.assertTrue(modules_dir.is_dir())
        for md_path in sorted(modules_dir.rglob("*.md")):
            text = md_path.read_text(encoding="utf-8")
            for match in re.finditer(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)\s]*)?\)", text):
                target = match.group(1)
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (md_path.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    msg=f"Broken link {target!r} in {md_path.relative_to(REPO_ROOT)}",
                )

    def test_module_examples_respect_scope_budget(self) -> None:
        modules_dir = REPO_ROOT / "modules"
        self.assertTrue(modules_dir.is_dir())
        for mod_dir in sorted(p for p in modules_dir.iterdir() if p.is_dir()):
            examples_dir = mod_dir / "examples"
            if not examples_dir.is_dir():
                continue

            ui_example_dirs: set[Path] = set()
            for path in sorted(examples_dir.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(REPO_ROOT)
                rel_posix = rel.as_posix()
                self.assertIsNone(
                    OFFTOPIC_EXAMPLE_PATTERN.search(rel_posix),
                    msg=f"Off-topic example path {rel_posix!r} violates Product Scope & Non-Goals",
                )
                if path.name == "index.html":
                    ui_example_dirs.add(path.parent)
                    size = path.stat().st_size
                    self.assertLessEqual(
                        size,
                        MAX_UI_EXAMPLE_HTML_BYTES,
                        msg=f"HTML example {rel_posix} is {size} bytes (max {MAX_UI_EXAMPLE_HTML_BYTES})",
                    )
                elif path.name == "manifest.json":
                    ui_example_dirs.add(path.parent)
                    data = json.loads(path.read_text(encoding="utf-8"))
                    for field in ("id", "title", "description"):
                        val = str(data.get(field, ""))
                        self.assertIsNone(
                            OFFTOPIC_EXAMPLE_PATTERN.search(val),
                            msg=f"Off-topic manifest {field}={val!r} in {rel_posix}",
                        )

            self.assertLessEqual(
                len(ui_example_dirs),
                MAX_UI_EXAMPLES_PER_MODULE,
                msg=(
                    f"Module {mod_dir.name} ships {len(ui_example_dirs)} interactive UI examples "
                    f"(budget: <= {MAX_UI_EXAMPLES_PER_MODULE} per module): "
                    f"{[d.name for d in sorted(ui_example_dirs)]}"
                ),
            )

    def test_scope_charter_and_release_audit_documented(self) -> None:
        contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        self.assertIn("## Product Scope & Non-Goals", contributing)
        release_doc = (REPO_ROOT / "docs" / "RELEASE-DISTRIBUTION.md").read_text(encoding="utf-8")
        self.assertIn("Pre-Release Scope Audit", release_doc)


if __name__ == "__main__":
    unittest.main()
