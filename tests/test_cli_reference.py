import re
import subprocess
import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
DOCS_DIR = REPO_ROOT / "docs"
CLI_REFERENCE = DOCS_DIR / "CLI-REFERENCE.md"
ROADMAP = DOCS_DIR / "ROADMAP.md"


def _cli_subcommands() -> list[str]:
    completed = subprocess.run(
        [sys.executable, str(CLI), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    match = re.search(r"\{([^}]+)\}", completed.stdout)
    if not match:
        raise AssertionError("Could not parse subcommand list from aiworkspace.py --help")
    return [item.strip() for item in match.group(1).split(",") if item.strip()]


def _documented_table_commands(markdown_text: str) -> list[str]:
    return re.findall(r"^\|\s*`([a-z0-9-]+)`\s*\|", markdown_text, flags=re.MULTILINE)


class CliReferenceTests(unittest.TestCase):
    def test_every_cli_subcommand_is_documented_once_in_cli_reference(self) -> None:
        cli_commands = _cli_subcommands()
        self.assertGreater(len(cli_commands), 0)

        text = CLI_REFERENCE.read_text(encoding="utf-8")
        doc_commands = _documented_table_commands(text)

        self.assertEqual(
            len(doc_commands),
            len(set(doc_commands)),
            msg=f"Duplicate command entries in docs/CLI-REFERENCE.md: {doc_commands}",
        )
        self.assertEqual(
            set(cli_commands),
            set(doc_commands),
            msg=(
                f"Missing from CLI-REFERENCE.md: {sorted(set(cli_commands) - set(doc_commands))}; "
                f"Extra in CLI-REFERENCE.md: {sorted(set(doc_commands) - set(cli_commands))}"
            ),
        )

    def test_relative_markdown_links_resolve(self) -> None:
        for doc_path in (CLI_REFERENCE, ROADMAP):
            text = doc_path.read_text(encoding="utf-8")
            links = re.findall(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text)
            for target in links:
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (doc_path.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    msg=f"Broken link {target!r} in {doc_path.name} (resolved to {resolved})",
                )


if __name__ == "__main__":
    unittest.main()
