from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"
PYPROJECT = REPO_ROOT / "pyproject.toml"
SCHEMAS_DOC = REPO_ROOT / "docs" / "SCHEMAS-V1.md"


def _parse_py_modules(pyproject_text: str) -> list[str]:
    match = re.search(r"^\s*py-modules\s*=\s*(\[[^\]]+\])", pyproject_text, flags=re.MULTILINE)
    if not match:
        raise AssertionError("Could not parse py-modules from pyproject.toml")
    modules = ast.literal_eval(match.group(1))
    if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
        raise AssertionError("Invalid py-modules list in pyproject.toml")
    return modules


class V1SchemasAndPackagingTests(unittest.TestCase):
    def _run_cli(
        self,
        *args: str,
        cli_path: Path = CLI,
        env_extra: dict[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(cli_path), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def test_v1_schemas_for_project_deploy_and_skills_bundle_and_future_version_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            state_home = root / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            self._run_cli("init", str(ws), env_extra=env)
            self._run_cli("new", str(ws), "alpha", "--github", "https://github.com/example/alpha", env_extra=env)

            # 1. project.json v1 contract
            proj_cfg_path = ws / "10 Projects" / "alpha" / "project.json"
            proj_cfg = json.loads(proj_cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(proj_cfg["schemaVersion"], 1)
            self.assertEqual(proj_cfg["slug"], "alpha")
            self.assertEqual(proj_cfg["repository"], "https://github.com/example/alpha")

            # Reject unsupported future schemaVersion in project.json
            saved_proj_bytes = proj_cfg_path.read_bytes()
            proj_cfg_path.write_text(json.dumps({"schemaVersion": 99, "repository": None}) + "\n", encoding="utf-8")
            bad_proj = self._run_cli("check", str(ws), env_extra=env, check=False)
            self.assertNotEqual(bad_proj.returncode, 0)
            proj_cfg_path.write_bytes(saved_proj_bytes)

            # 2. DEPLOY.json v1 contract via deploy-preview
            site_src = root / "site-dist"
            site_src.mkdir()
            (site_src / "index.html").write_text("<!doctype html><h1>v1</h1>\n", encoding="utf-8")
            preview_dir = root / "preview-out"
            self._run_cli(
                "deploy-preview",
                str(ws),
                "alpha",
                "--source",
                str(site_src),
                "--preview-dir",
                str(preview_dir),
                "--date",
                "2026-12-09",
                env_extra=env,
            )
            deploy_json_path = ws / "10 Projects" / "alpha" / "DEPLOY.json"
            deploy_data = json.loads(deploy_json_path.read_text(encoding="utf-8"))
            self.assertEqual(deploy_data["schemaVersion"], 1)
            self.assertIn("preview", deploy_data)
            self.assertIn("buildDigest", deploy_data["preview"])
            self.assertEqual(deploy_data["preview"]["date"], "2026-12-09")
            self.assertTrue(deploy_data["preview"]["localVerified"])
            self.assertNotIn("pendingHandoff", deploy_data)

            # Reject unsupported future schemaVersion in DEPLOY.json
            saved_deploy_bytes = deploy_json_path.read_bytes()
            deploy_json_path.write_text(json.dumps({"schemaVersion": 99}) + "\n", encoding="utf-8")
            bad_deploy = self._run_cli("check", str(ws), env_extra=env, check=False)
            self.assertNotEqual(bad_deploy.returncode, 0)
            deploy_json_path.write_bytes(saved_deploy_bytes)

            # 3. Skills bundle manifest.json v1 contract
            skill_dir = root / "src-skills" / "demo-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo.\n---\n# Demo\n", encoding="utf-8")
            bundle_dir = root / "bundle-out"
            self._run_cli(
                "skills-bundle",
                "--skill-dir",
                str(skill_dir),
                "--output",
                str(bundle_dir),
                "--revision",
                "1.0.0",
                env_extra=env,
            )
            manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schemaVersion"], 1)
            self.assertIn("bundleDigest", manifest)
            payload = (skill_dir / "SKILL.md").read_bytes()
            self.assertEqual(manifest["files"]["demo-skill/SKILL.md"], {
                "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
            })
            manifest["schemaVersion"] = 99
            (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            rejected = self._run_cli("skills-mirror", str(bundle_dir),
                                     "--output", str(root / "mirror.md"), env_extra=env, check=False)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("schemaVersion", rejected.stderr)

    def test_v05_workspace_upgrade_preserves_user_files_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "legacy-ws"
            state_home = root / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            # Construct a minimal 0.5-style workspace with custom CRLF/UTF-8 user files and custom AGENTS.md
            for folder in ("00 Inbox", "10 Projects", "20 Library", "30 Templates", "90 Archive", "99 System"):
                (ws / folder).mkdir(parents=True, exist_ok=True)
            old_agents = "# Legacy custom AGENTS v0.5\nKeep custom note.\n"
            (ws / "AGENTS.md").write_text(old_agents, encoding="utf-8")

            proj = ws / "10 Projects" / "legacy"
            proj.mkdir()
            project_bytes = b"# Legacy Project\r\nCustom CRLF content \xc3\xa9.\r\n"
            tasks_bytes = (
                b"# Tasks\r\n\r\n"
                b"| Task | Status | Owner | Evidence | Blocker / Next action |\r\n"
                b"| --- | --- | --- | --- | --- |\r\n"
                b"| Keep exact bytes | Open | owner | none | verify |\r\n"
            )
            handoff_bytes = (
                b"# Latest handoff\r\n\r\n"
                b"- Date: 2026-12-09\r\n"
                b"- Last verified result: Preserved legacy state\r\n"
                b"- Evidence: local\r\n"
                b"- Decisions: None.\r\n"
                b"- Open questions or blockers: None.\r\n"
                b"- Next action: Upgrade cleanly\r\n"
            )
            inbox_bytes = b"Inbox note with CRLF\r\n"
            (proj / "PROJECT.md").write_bytes(project_bytes)
            (proj / "TASKS.md").write_bytes(tasks_bytes)
            (proj / "HANDOFF.md").write_bytes(handoff_bytes)
            (ws / "00 Inbox" / "2026-12-09-legacy.md").write_bytes(inbox_bytes)

            # Dry-run first changes nothing
            dry = json.loads(
                self._run_cli("upgrade", str(ws), "--claude-md", "--update-agents", "--dry-run", "--date", "2026-12-09", "--json", env_extra=env).stdout
            )
            self.assertTrue(dry["dryRun"])
            self.assertFalse((ws / "CLAUDE.md").exists())

            # Real upgrade updates AGENTS.md (with archive backup) and creates CLAUDE.md
            upgraded = json.loads(
                self._run_cli("upgrade", str(ws), "--claude-md", "--update-agents", "--date", "2026-12-09", "--json", env_extra=env).stdout
            )
            self.assertTrue(upgraded["updated"])
            self.assertTrue((ws / "CLAUDE.md").is_file())
            self.assertEqual((ws / "90 Archive" / "AGENTS-2026-12-09.md").read_text(encoding="utf-8"), old_agents)

            # All user files preserved byte-for-byte
            self.assertEqual((proj / "PROJECT.md").read_bytes(), project_bytes)
            self.assertEqual((proj / "TASKS.md").read_bytes(), tasks_bytes)
            self.assertEqual((proj / "HANDOFF.md").read_bytes(), handoff_bytes)
            self.assertEqual((ws / "00 Inbox" / "2026-12-09-legacy.md").read_bytes(), inbox_bytes)

            # Upgraded workspace passes check cleanly
            self._run_cli("check", str(ws), env_extra=env)

    def test_packaged_wheel_layout_is_self_contained_outside_repo(self) -> None:
        pyproject_text = PYPROJECT.read_text(encoding="utf-8")
        modules = _parse_py_modules(pyproject_text)
        self.assertIn("aiworkspace", modules)

        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "site-packages"
            stage.mkdir()
            for mod in modules:
                src = REPO_ROOT / f"{mod}.py"
                self.assertTrue(src.is_file(), msg=f"Missing packaged module: {src}")
                shutil.copy2(src, stage / f"{mod}.py")
            shutil.copytree(REPO_ROOT / "templates", stage / "aiwa_templates")

            ws = Path(tmp) / "isolated-ws"
            state_home = Path(tmp) / "isolated-state"
            env = os.environ.copy()
            env["PYTHONPATH"] = str(stage)
            env["AIWORKSPACE_STATE_HOME"] = str(state_home)

            # Run packaged console entry point from /tmp (completely outside the git checkout!)
            for argv in (
                ["--version"],
                ["init", str(ws), "--claude-md"],
                ["new", str(ws), "packaged-demo"],
                ["check", str(ws)],
                ["status-card", str(ws), "packaged-demo", "--json"],
            ):
                proc = subprocess.run(
                    [sys.executable, "-c", "import aiworkspace, sys; raise SystemExit(aiworkspace.main(sys.argv[1:]))", *argv],
                    cwd=tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(proc.returncode, 0)

    def test_schemas_v1_doc_links_resolve(self) -> None:
        text = SCHEMAS_DOC.read_text(encoding="utf-8")
        for token in ("PROJECT_SCHEMA_VERSION", "CHECKOUTS_SCHEMA_VERSION", "DEPLOY_SCHEMA_VERSION", "BUNDLE_SCHEMA_VERSION"):
            self.assertIn(token, text)
        for target in re.findall(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (SCHEMAS_DOC.parent / target).resolve()
            self.assertTrue(resolved.exists(), msg=f"Broken link {target!r} in docs/SCHEMAS-V1.md")


if __name__ == "__main__":
    unittest.main()
