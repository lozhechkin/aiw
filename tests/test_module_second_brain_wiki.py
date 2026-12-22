from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = REPO_ROOT / "modules" / "second-brain-wiki"
sys.path.insert(0, str(MODULE_DIR))

import wiki_tool as wt  # noqa: E402


class TestModuleSecondBrainWiki(unittest.TestCase):
    def test_init_build_check_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "my-wiki"
            wt.init_wiki(root)
            res1 = wt.build_wiki(root)
            self.assertEqual(res1["pages"], 2)
            self.assertGreaterEqual(res1["updated_files"], 1)

            # Second build must be strictly idempotent
            res2 = wt.build_wiki(root)
            self.assertEqual(res2["updated_files"], 0)

            self.assertEqual(wt.check_wiki(root), [])
            home_text = (root / "wiki" / "home.md").read_text(encoding="utf-8")
            self.assertIn("## Backlinks", home_text)
            self.assertIn("[[atoms/welcome-memory|Welcome Memory Atom]]", home_text)
            self.assertTrue((root / "index.md").is_file())

    def test_check_catches_broken_links_orphans_sensitivity_and_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "bad-wiki"
            wt.init_wiki(root)
            (root / "wiki" / "orphan.md").write_text(
                "---\ntitle: Orphan\nsensitivity: bogus\n---\n\nSee [[wiki/missing]] and ghp_123456789012345678901234.\n",
                encoding="utf-8",
            )
            joined = "\n".join(wt.check_wiki(root))
            self.assertIn("invalid or missing frontmatter 'sensitivity'", joined)
            self.assertIn("potential secret detected", joined)
            self.assertIn("broken wikilink [[wiki/missing]]", joined)
            self.assertIn("orphan page", joined)

    def test_slice_is_fail_closed_and_strips_raw_confidential_secret_and_access(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "slice-wiki"
            wt.init_wiki(root)
            (root / "raw" / "raw-source.md").write_text("RAW_PRIVATE_CAPTURE\n", encoding="utf-8")
            (root / "atoms" / "conf.md").write_text(
                "---\ntitle: Confidential\nsensitivity: confidential\n---\n\nCONFIDENTIAL_BODY\n",
                encoding="utf-8",
            )
            (root / "atoms" / "unlabeled.md").write_text(
                "---\ntitle: Unlabeled\n---\n\nUNLABELED_BODY\n",
                encoding="utf-8",
            )
            (root / "atoms" / "personal-with-access.md").write_text(
                "---\ntitle: Personal Doc\nsensitivity: personal\n---\n\nVisible fact.\naccess: DO_NOT_EXPORT_CODE\n",
                encoding="utf-8",
            )

            slice_personal = wt.build_agent_slice(root, max_sensitivity="personal")
            self.assertIn("Visible fact.", slice_personal)
            self.assertIn("Welcome Memory Atom", slice_personal)
            self.assertNotIn("RAW_PRIVATE_CAPTURE", slice_personal)
            self.assertNotIn("CONFIDENTIAL_BODY", slice_personal)
            self.assertNotIn("UNLABELED_BODY", slice_personal)
            self.assertNotIn("DO_NOT_EXPORT_CODE", slice_personal)

            slice_public = wt.build_agent_slice(root, max_sensitivity="public")
            self.assertIn("Home", slice_public)
            self.assertNotIn("Visible fact.", slice_public)

            with self.assertRaises(ValueError):
                wt.build_agent_slice(root, max_sensitivity="confidential")

    def test_bundled_sample_wiki_passes_check_and_slices_safely(self) -> None:
        sample = MODULE_DIR / "examples" / "sample-wiki"
        self.assertTrue(sample.is_dir(), f"Missing synthetic example: {sample}")
        self.assertEqual(wt.check_wiki(sample), [])

        slice_personal = wt.build_agent_slice(sample, max_sensitivity="personal")
        self.assertIn("Cross-Model Workflow", slice_personal)
        self.assertIn("Project Decision Example", slice_personal)
        self.assertNotIn("RAW_EXAMPLE_NOTE", slice_personal)
        self.assertNotIn("CONFIDENTIAL_EXAMPLE_MARKER", slice_personal)
        self.assertNotIn("SYNTHETIC_EXAMPLE_ACCESS_CODE_STRIPPED_FROM_SLICES", slice_personal)

        slice_public = wt.build_agent_slice(sample, max_sensitivity="public")
        self.assertIn("Cross-Model Workflow", slice_public)
        self.assertNotIn("Project Decision Example", slice_public)

    def test_cli_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "cli-wiki"
            out_slice = Path(td) / "slice.md"
            buf_out, buf_err = io.StringIO(), io.StringIO()
            with redirect_stdout(buf_out), redirect_stderr(buf_err):
                self.assertEqual(wt.main(["init", str(root)]), 0)
                self.assertEqual(wt.main(["build", str(root)]), 0)
                self.assertEqual(wt.main(["check", str(root)]), 0)
                self.assertEqual(wt.main(["slice", str(root), "--max-sensitivity", "personal", "--output", str(out_slice)]), 0)
            self.assertTrue(out_slice.is_file())


if __name__ == "__main__":
    unittest.main()
