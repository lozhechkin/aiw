from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from aiwa import aiworkspace
from aiwa import markdown_docs


class ModularityAndPackagingTests(unittest.TestCase):
    def test_markdown_docs_exports_match_aiworkspace_aliases(self):
        self.assertEqual(aiworkspace.HANDOFF_KEYS, markdown_docs.HANDOFF_KEYS)
        self.assertIs(aiworkspace._parse_handoff_text, markdown_docs.parse_handoff_text)
        self.assertIs(aiworkspace._split_markdown_table_row, markdown_docs.split_markdown_table_row)
        self.assertIs(aiworkspace._iter_markdown_tables_with_spans, markdown_docs.iter_markdown_tables_with_spans)
        self.assertIs(aiworkspace._escape_markdown_table_cell, markdown_docs.escape_markdown_table_cell)
        self.assertIs(aiworkspace._insert_task_table_row, markdown_docs.insert_task_table_row)
        self.assertIs(aiworkspace._validate_single_line_text, markdown_docs.validate_single_line_text)
        self.assertIs(aiworkspace._validate_multiline_body, markdown_docs.validate_multiline_body)
        self.assertIs(aiworkspace._extract_project_goal, markdown_docs.extract_project_goal)

        # Direct smoke check of markdown_docs helpers
        table_text = (
            "# Tasks\n\n"
            "| Task | Owner | Evidence | Status | Next action |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Parse A \\| B | AIWA | unit test | Done | Ship |\n"
        )
        items, counts = markdown_docs.parse_tasks_text(table_text)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["task"], "Parse A | B")
        self.assertEqual(counts["done"], 1)

    def test_template_resolution_prefers_own_installed_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            local = base / "templates"
            local.mkdir()
            packaged = base / "aiwa_templates"
            with patch.object(aiworkspace, "__file__", str(base / "aiworkspace.py")):
                self.assertEqual(aiworkspace._resolve_templates_dir(), local)
                packaged.mkdir()
                self.assertEqual(aiworkspace._resolve_templates_dir(), packaged)

    def test_pyproject_metadata_and_module_inventory(self):
        pyproject = ROOT / "pyproject.toml"
        self.assertTrue(pyproject.is_file())
        if tomllib is None:
            return
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["name"], "aiwa")
        self.assertEqual(data["project"]["scripts"]["aiwa"], "aiworkspace:main")
        self.assertEqual(data["tool"]["setuptools"]["dynamic"]["version"]["attr"], "aiworkspace.VERSION")
        self.assertIn("release_dist", data["tool"]["setuptools"]["py-modules"])
        self.assertIn("status_cards", data["tool"]["setuptools"]["py-modules"])
        self.assertIn("skills_bundle", data["tool"]["setuptools"]["py-modules"])
        self.assertIn("skills_mirror", data["tool"]["setuptools"]["py-modules"])
        for mod in data["tool"]["setuptools"]["py-modules"]:
            self.assertTrue((ROOT / f"{mod}.py").is_file(), f"Missing module {mod}.py")
        self.assertEqual(data["tool"]["setuptools"]["package-dir"]["aiwa_templates"], "templates")
        self.assertTrue((ROOT / "templates" / "AGENTS.md").is_file())


if __name__ == "__main__":
    unittest.main()
