from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
MODULES_DIR = REPO_ROOT / "modules"


class TestModulesWorkersAndFactory(unittest.TestCase):
    def test_worker_modules_ship_required_files_and_valid_json(self) -> None:
        mcp_dir = MODULES_DIR / "github-mcp-proxy"
        tg_dir = MODULES_DIR / "telegram-inbox-worker"

        for req in (
            mcp_dir / "README.md",
            mcp_dir / "package.json",
            mcp_dir / "wrangler.example.jsonc",
            mcp_dir / "src" / "index.ts",
            mcp_dir / "test" / "policy.test.ts",
            tg_dir / "README.md",
            tg_dir / "package.json",
            tg_dir / "wrangler.toml.example",
            tg_dir / "src" / "index.js",
            tg_dir / "test" / "webhook.test.mjs",
        ):
            self.assertTrue(req.is_file(), f"Missing expected module file: {req}")

        for pkg_path in (mcp_dir / "package.json", tg_dir / "package.json"):
            pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            self.assertIn("scripts", pkg)
            self.assertIn("test", pkg["scripts"])

    def test_aiwa_build_skill_bundles_verifies_and_mirrors_with_core_cli(self) -> None:
        skill_dir = MODULES_DIR / "sync-and-factory" / "skills" / "aiwa-build"
        self.assertTrue((skill_dir / "SKILL.md").is_file())
        self.assertTrue((skill_dir / "constitution.template.md").is_file())

        with tempfile.TemporaryDirectory() as td:
            bundle_dir = Path(td) / "bundle"
            install_dir = Path(td) / "installed"
            mirror_file = Path(td) / "SKILLS-MIRROR.md"

            res_bundle = subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "skills-bundle",
                    "--skill-dir",
                    str(skill_dir),
                    "--output",
                    str(bundle_dir),
                    "--revision",
                    "v1.0.0",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            bundle_data = json.loads(res_bundle.stdout)
            self.assertTrue(bundle_data.get("bundleDigest"))

            subprocess.run(
                [sys.executable, str(CLI), "skills-verify", "--bundle", str(bundle_dir), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            subprocess.run(
                [sys.executable, str(CLI), "skills-install", str(bundle_dir), str(install_dir), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "skills-verify",
                    "--installed",
                    str(install_dir),
                    "--bundle",
                    str(bundle_dir),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            subprocess.run(
                [sys.executable, str(CLI), "skills-mirror", str(bundle_dir), "--output", str(mirror_file)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("aiwa-build", mirror_file.read_text(encoding="utf-8"))

    def test_sync_and_factory_markdown_links_resolve(self) -> None:
        sf_dir = MODULES_DIR / "sync-and-factory"
        for md_path in sorted(sf_dir.rglob("*.md")):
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


if __name__ == "__main__":
    unittest.main()
