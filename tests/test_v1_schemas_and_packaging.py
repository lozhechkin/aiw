from __future__ import annotations

import ast
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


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


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    (path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--quiet",
            "-m",
            "Initial commit",
        ],
        check=True,
    )
    head = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return head.stdout.strip()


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
            self.assertEqual(
                manifest["files"]["demo-skill/SKILL.md"],
                {
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "bytes": len(payload),
                },
            )
            manifest["schemaVersion"] = 99
            (bundle_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            rejected = self._run_cli(
                "skills-mirror",
                str(bundle_dir),
                "--output",
                str(root / "mirror.md"),
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("schemaVersion", rejected.stderr)

    def test_v01_v02_workspaces_without_project_json_migrate_cleanly_via_upgrade_and_setup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "v02-ws"
            state_home = root / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            for folder in ("00 Inbox", "10 Projects", "20 Library", "30 Templates", "90 Archive", "99 System"):
                (ws / folder).mkdir(parents=True, exist_ok=True)
            agents_bytes = b"# Working in this v0.2 workspace\r\nCustom legacy rule.\r\n"
            (ws / "AGENTS.md").write_bytes(agents_bytes)
            inbox_bytes = b"2026-12-01 v0.1 inbox note\r\n"
            (ws / "00 Inbox" / "2026-12-01-note.md").write_bytes(inbox_bytes)
            archive_bytes = b"Archived early note\n"
            (ws / "90 Archive" / "early-note.md").write_bytes(archive_bytes)

            # v0.1 local-only project (no REPOSITORY, no project.json)
            local_proj = ws / "10 Projects" / "local-only"
            local_proj.mkdir()
            local_files = {
                "PROJECT.md": b"# local-only\r\n\r\n## Goal\r\n\r\nKeep local bytes.\r\n",
                "TASKS.md": (
                    b"# Tasks\r\n\r\n"
                    b"| Task | Owner | Evidence of completion | Status | Blocker or next action |\r\n"
                    b"| --- | --- | --- | --- | --- |\r\n"
                    b"| Seed v0.1 task | Owner | Verified | Open | Continue |\r\n"
                ),
                "HANDOFF.md": b"# Latest handoff\r\n\r\n- Last verified result: v0.1 state\r\n- Next action: Upgrade\r\n",
            }
            for name, payload in local_files.items():
                (local_proj / name).write_bytes(payload)

            # v0.2 GitHub-linked project (REPOSITORY present, no project.json)
            linked_proj = ws / "10 Projects" / "linked-v02"
            linked_proj.mkdir()
            linked_files = {
                "PROJECT.md": b"# linked-v02\n\n## Goal\n\nLinked v0.2 project.\n",
                "TASKS.md": local_files["TASKS.md"],
                "HANDOFF.md": b"# Latest handoff\n\n- Last verified result: v0.2 linked\n- Next action: Keep REPOSITORY\n",
                "REPOSITORY": b"https://github.com/example/linked-v02\n",
            }
            for name, payload in linked_files.items():
                (linked_proj / name).write_bytes(payload)

            # Dry-run plans project.json creation for both projects without writing
            dry = json.loads(self._run_cli("upgrade", str(ws), "--dry-run", "--json", env_extra=env).stdout)
            self.assertTrue(dry["dryRun"])
            self.assertFalse((local_proj / "project.json").exists())
            self.assertFalse((linked_proj / "project.json").exists())
            planned_by_slug = {item["project"]: item for item in dry["plannedActions"] if item["action"] == "create-project-json"}
            self.assertIsNone(planned_by_slug["local-only"]["repository"])
            self.assertEqual(planned_by_slug["linked-v02"]["repository"], "https://github.com/example/linked-v02")

            # Apply upgrade and verify v1 project.json backfill + exact byte preservation
            upgraded = json.loads(self._run_cli("upgrade", str(ws), "--json", env_extra=env).stdout)
            self.assertTrue(upgraded["updated"])
            self.assertEqual(
                json.loads((local_proj / "project.json").read_text(encoding="utf-8")),
                {"repository": None, "schemaVersion": 1, "slug": "local-only"},
            )
            self.assertEqual(
                json.loads((linked_proj / "project.json").read_text(encoding="utf-8")),
                {"repository": "https://github.com/example/linked-v02", "schemaVersion": 1, "slug": "linked-v02"},
            )
            self.assertEqual((ws / "AGENTS.md").read_bytes(), agents_bytes)
            self.assertEqual((ws / "00 Inbox" / "2026-12-01-note.md").read_bytes(), inbox_bytes)
            self.assertEqual((ws / "90 Archive" / "early-note.md").read_bytes(), archive_bytes)
            for name, payload in local_files.items():
                self.assertEqual((local_proj / name).read_bytes(), payload)
            for name, payload in linked_files.items():
                self.assertEqual((linked_proj / name).read_bytes(), payload)
            self._run_cli("check", str(ws), env_extra=env)

            # Also verify setup rerun backfills project.json when missing on a v0.2 linked project
            (linked_proj / "project.json").unlink()
            self._run_cli(
                "setup",
                str(ws),
                "linked-v02",
                "--github",
                "https://github.com/example/linked-v02",
                env_extra=env,
            )
            self.assertEqual(
                json.loads((linked_proj / "project.json").read_text(encoding="utf-8")),
                {"repository": "https://github.com/example/linked-v02", "schemaVersion": 1, "slug": "linked-v02"},
            )
            for name, payload in linked_files.items():
                self.assertEqual((linked_proj / name).read_bytes(), payload)

    def test_v04_workspace_and_checkout_registry_preserve_state_and_reject_bad_registry_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "v04-ws"
            state_home = root / "state"
            state_home.mkdir()
            checkout_dir = root / "checkouts" / "alpha"
            _init_git_repo(checkout_dir)
            subprocess.run(
                ["git", "-C", str(checkout_dir), "remote", "add", "origin", "https://github.com/example/alpha"],
                check=True,
            )
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            for folder in ("00 Inbox", "10 Projects", "20 Library", "30 Templates", "90 Archive", "99 System"):
                (ws / folder).mkdir(parents=True, exist_ok=True)
            (ws / "AGENTS.md").write_text("# v0.4 AGENTS\n", encoding="utf-8")
            active_bytes = b"alpha\n"
            (ws / "99 System" / "ACTIVE_PROJECT").write_bytes(active_bytes)

            proj = ws / "10 Projects" / "alpha"
            proj.mkdir()
            proj_bytes = b"# alpha\r\n\r\n## Goal\r\n\r\nv0.4 project.\r\n"
            tasks_bytes = (
                b"# Tasks\r\n\r\n"
                b"| Task | Owner | Evidence of completion | Status | Blocker or next action |\r\n"
                b"| --- | --- | --- | --- | --- |\r\n"
                b"| Keep v0.4 state | AIWA | local | Done | Next |\r\n"
            )
            handoff_bytes = b"# Latest handoff\r\n\r\n- Date: 2026-12-08\r\n- Last verified result: v0.4 ok\r\n- Next action: Continue\r\n"
            (proj / "PROJECT.md").write_bytes(proj_bytes)
            (proj / "TASKS.md").write_bytes(tasks_bytes)
            (proj / "HANDOFF.md").write_bytes(handoff_bytes)
            (proj / "REPOSITORY").write_text("https://github.com/example/alpha\n", encoding="utf-8")
            (proj / "project.json").write_text(
                json.dumps({"repository": "https://github.com/example/alpha", "schemaVersion": 1, "slug": "alpha"}, indent=2) + "\n",
                encoding="utf-8",
            )

            arch_dir = ws / "90 Archive" / "alpha"
            arch_dir.mkdir(parents=True)
            archived_handoff = b"# Archived v0.4 handoff\r\nPreserve CRLF.\r\n"
            (arch_dir / "HANDOFF-2026-12-07.md").write_bytes(archived_handoff)

            reg_path = state_home / "checkouts.json"
            reg_bytes = (
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "checkouts": {f"{ws.resolve()}::alpha": str(checkout_dir.resolve())},
                    },
                    indent=2,
                )
                + "\n"
            ).encode("utf-8")
            reg_path.write_bytes(reg_bytes)

            self._run_cli("upgrade", str(ws), "--claude-md", "--update-agents", "--date", "2026-12-09", env_extra=env)
            self._run_cli(
                "inbox-config",
                str(ws),
                "alpha",
                "--sender",
                "coordinator",
                "--receiver",
                "antigravity",
                "--base",
                "main",
                env_extra=env,
            )

            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_bytes(), active_bytes)
            self.assertEqual((arch_dir / "HANDOFF-2026-12-07.md").read_bytes(), archived_handoff)
            self.assertEqual((proj / "PROJECT.md").read_bytes(), proj_bytes)
            self.assertEqual((proj / "TASKS.md").read_bytes(), tasks_bytes)
            self.assertEqual((proj / "HANDOFF.md").read_bytes(), handoff_bytes)
            self.assertEqual(reg_path.read_bytes(), reg_bytes)

            updated_cfg = json.loads((proj / "project.json").read_text(encoding="utf-8"))
            self.assertEqual(updated_cfg["schemaVersion"], 1)
            self.assertEqual(updated_cfg["slug"], "alpha")
            self.assertEqual(updated_cfg["repository"], "https://github.com/example/alpha")
            self.assertEqual(updated_cfg["inbox"]["receiver"], "antigravity")

            resolved_out = self._run_cli("checkout-path", str(ws), "alpha", env_extra=env).stdout.strip()
            self.assertEqual(Path(resolved_out), checkout_dir.resolve())
            self._run_cli("check", str(ws), env_extra=env)

            # Also verify XDG_CONFIG_HOME fallback (<xdg>/aiwa/checkouts.json) when AIWORKSPACE_STATE_HOME is unset
            xdg_home = root / "xdg"
            xdg_reg = xdg_home / "aiwa" / "checkouts.json"
            xdg_reg.parent.mkdir(parents=True)
            xdg_reg.write_bytes(reg_bytes)
            xdg_out = self._run_cli(
                "checkout-path",
                str(ws),
                "alpha",
                env_extra={"AIWORKSPACE_STATE_HOME": "", "XDG_CONFIG_HOME": str(xdg_home)},
            ).stdout.strip()
            self.assertEqual(Path(xdg_out), checkout_dir.resolve())

            # Unsupported schemaVersion in explicit checkouts.json is rejected explicitly
            reg_path.write_text(json.dumps({"schemaVersion": 99, "checkouts": {}}) + "\n", encoding="utf-8")
            bad_reg = self._run_cli("checkout-path", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(bad_reg.returncode, 0)
            self.assertIn("Invalid checkout registry format", bad_reg.stderr)

    def test_v05_workspace_upgrade_preserves_user_files_and_deploy_evidence_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "legacy-ws"
            state_home = root / "state"
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            # Construct a 0.5-style workspace with custom CRLF/UTF-8 user files, custom AGENTS.md, and DEPLOY.json
            self._run_cli("init", str(ws), env_extra=env)
            self._run_cli("new", str(ws), "legacy", env_extra=env)

            site_src = root / "site-src"
            site_src.mkdir()
            (site_src / "index.html").write_text("<!doctype html><title>v0.5</title>\n", encoding="utf-8")
            preview_res = json.loads(
                self._run_cli(
                    "deploy-preview",
                    str(ws),
                    "legacy",
                    "--source",
                    str(site_src),
                    "--preview-dir",
                    str(root / "preview"),
                    "--date",
                    "2026-12-08",
                    "--json",
                    env_extra=env,
                ).stdout
            )
            self._run_cli(
                "deploy-promote",
                str(ws),
                "legacy",
                "--source",
                str(site_src),
                "--digest",
                preview_res["buildDigest"],
                "--prod-dir",
                str(root / "prod"),
                "--date",
                "2026-12-08",
                env_extra=env,
            )

            # Also include a 0.7 archived project snapshot under 90 Archive/retired/project-2026-12-08/
            self._run_cli("new", str(ws), "retired", env_extra=env)
            retired_bytes = b"# Retired project\r\nExact archived bytes.\r\n"
            (ws / "10 Projects" / "retired" / "PROJECT.md").write_bytes(retired_bytes)
            self._run_cli("project-archive", str(ws), "retired", "--date", "2026-12-08", env_extra=env)
            archived_proj_md = ws / "90 Archive" / "retired" / "project-2026-12-08" / "PROJECT.md"
            self.assertEqual(archived_proj_md.read_bytes(), retired_bytes)

            old_agents = "# Legacy custom AGENTS v0.5\nKeep custom note.\n"
            (ws / "AGENTS.md").write_text(old_agents, encoding="utf-8")

            proj = ws / "10 Projects" / "legacy"
            deploy_bytes = (proj / "DEPLOY.json").read_bytes()
            deploy_parsed = json.loads(deploy_bytes.decode("utf-8"))
            self.assertEqual(deploy_parsed["production"]["previewDigest"], deploy_parsed["preview"]["buildDigest"])

            project_bytes = b"# Legacy Project\r\nCustom CRLF content \xc3\xa9.\r\n"
            tasks_bytes = (
                b"# Tasks\r\n\r\n"
                b"| Task | Status | Owner | Evidence | Blocker / Next action |\r\n"
                b"| --- | --- | --- | --- | --- |\r\n"
                b"| Voice handoff (`voice-20261208-01`): Keep exact bytes | Done | owner | HANDOFF.md | verify |\r\n"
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
                self._run_cli(
                    "upgrade",
                    str(ws),
                    "--claude-md",
                    "--update-agents",
                    "--dry-run",
                    "--date",
                    "2026-12-09",
                    "--json",
                    env_extra=env,
                ).stdout
            )
            self.assertTrue(dry["dryRun"])
            self.assertFalse((ws / "CLAUDE.md").exists())

            # Real upgrade updates AGENTS.md (with archive backup) and creates CLAUDE.md
            upgraded = json.loads(
                self._run_cli(
                    "upgrade",
                    str(ws),
                    "--claude-md",
                    "--update-agents",
                    "--date",
                    "2026-12-09",
                    "--json",
                    env_extra=env,
                ).stdout
            )
            self.assertTrue(upgraded["updated"])
            self.assertTrue((ws / "CLAUDE.md").is_file())
            self.assertEqual((ws / "90 Archive" / "AGENTS-2026-12-09.md").read_text(encoding="utf-8"), old_agents)

            # All user files, archived project snapshots, and DEPLOY.json preserved byte-for-byte
            self.assertEqual((proj / "PROJECT.md").read_bytes(), project_bytes)
            self.assertEqual((proj / "TASKS.md").read_bytes(), tasks_bytes)
            self.assertEqual((proj / "HANDOFF.md").read_bytes(), handoff_bytes)
            self.assertEqual((proj / "DEPLOY.json").read_bytes(), deploy_bytes)
            self.assertEqual((ws / "00 Inbox" / "2026-12-09-legacy.md").read_bytes(), inbox_bytes)
            self.assertEqual(archived_proj_md.read_bytes(), retired_bytes)

            # Upgraded workspace passes check cleanly
            self._run_cli("check", str(ws), env_extra=env)

    def test_v06_skills_install_state_upgrade_preserves_user_modified_files_and_rejects_bad_state_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {"AIWORKSPACE_STATE_HOME": str(root / "state")}

            skill_src = root / "skills-src" / "alpha-skill"
            skill_src.mkdir(parents=True)
            (skill_src / "SKILL.md").write_text("# Alpha v0.6\n", encoding="utf-8")
            (skill_src / "guide.md").write_text("Original guide v0.6\n", encoding="utf-8")

            bundle_v06 = root / "bundle-0.6"
            self._run_cli(
                "skills-bundle",
                "--skill-dir",
                str(skill_src),
                "--output",
                str(bundle_v06),
                "--revision",
                "0.6.0",
                env_extra=env,
            )

            target = root / "installed-skills"
            self._run_cli("skills-install", str(bundle_v06), str(target), env_extra=env)

            # User customizes guide.md with CRLF bytes while leaving SKILL.md clean
            custom_guide_bytes = b"User local customization with CRLF\r\nDo not overwrite.\r\n"
            (target / "alpha-skill" / "guide.md").write_bytes(custom_guide_bytes)

            # Build 1.0.0 bundle updating both files
            (skill_src / "SKILL.md").write_text("# Alpha v1.0\n", encoding="utf-8")
            (skill_src / "guide.md").write_text("Updated guide v1.0\n", encoding="utf-8")
            bundle_v10 = root / "bundle-1.0"
            self._run_cli(
                "skills-bundle",
                "--skill-dir",
                str(skill_src),
                "--output",
                str(bundle_v10),
                "--revision",
                "1.0.0",
                env_extra=env,
            )

            res = json.loads(
                self._run_cli("skills-install", str(bundle_v10), str(target), "--json", env_extra=env).stdout
            )
            self.assertEqual(res["updatedFiles"], ["alpha-skill/SKILL.md"])
            self.assertEqual(len(res["preserved"]), 1)
            self.assertEqual(res["preserved"][0]["path"], "alpha-skill/guide.md")
            self.assertEqual(res["preserved"][0]["reason"], "user-modified")
            self.assertEqual((target / "alpha-skill" / "SKILL.md").read_text(encoding="utf-8"), "# Alpha v1.0\n")
            self.assertEqual((target / "alpha-skill" / "guide.md").read_bytes(), custom_guide_bytes)

            state_file = target / ".aiwa-skills-state.json"
            state_data = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state_data["schemaVersion"], 1)
            self.assertEqual(state_data["revision"], "1.0.0")

            # Unsupported future schemaVersion in .aiwa-skills-state.json is rejected
            state_data["schemaVersion"] = 99
            state_file.write_text(json.dumps(state_data) + "\n", encoding="utf-8")
            bad_state = self._run_cli(
                "skills-install",
                str(bundle_v10),
                str(target),
                "--dry-run",
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(bad_state.returncode, 0)
            self.assertIn("Unsupported install state format", bad_state.stderr)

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
            shutil.copytree(
                REPO_ROOT / "aiwa_eval",
                stage / "aiwa_eval",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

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

    def test_offline_wheel_build_record_digests_and_entry_point_when_available(self) -> None:
        probe = subprocess.run(
            [sys.executable, "-c", "import setuptools.build_meta"],
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest("setuptools.build_meta is not installed in this Python environment")

        pyproject_text = PYPROJECT.read_text(encoding="utf-8")
        modules = _parse_py_modules(pyproject_text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_copy = root / "src"
            src_copy.mkdir()
            for meta_file in ("pyproject.toml", "README.md", "LICENSE"):
                shutil.copy2(REPO_ROOT / meta_file, src_copy / meta_file)
            for mod in modules:
                shutil.copy2(REPO_ROOT / f"{mod}.py", src_copy / f"{mod}.py")
            shutil.copytree(REPO_ROOT / "templates", src_copy / "templates")
            shutil.copytree(
                REPO_ROOT / "aiwa_eval",
                src_copy / "aiwa_eval",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

            dist_dir = root / "dist"
            dist_dir.mkdir()
            build_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import setuptools.build_meta as bm, sys; print(bm.build_wheel(sys.argv[1]))",
                    str(dist_dir),
                ],
                cwd=src_copy,
                capture_output=True,
                text=True,
            )
            if build_proc.returncode != 0 and "invalid command 'bdist_wheel'" in build_proc.stderr:
                self.skipTest("wheel / bdist_wheel command is not available in this setuptools installation")
            self.assertEqual(build_proc.returncode, 0, msg=build_proc.stderr)

            wheel_name = build_proc.stdout.strip().splitlines()[-1]
            wheel_path = dist_dir / wheel_name
            self.assertTrue(wheel_path.is_file())

            unpack_dir = root / "unpacked"
            with zipfile.ZipFile(wheel_path) as zf:
                names = set(zf.namelist())
                for mod in modules:
                    self.assertIn(f"{mod}.py", names)
                for tpl in (REPO_ROOT / "templates").glob("*.md"):
                    self.assertIn(f"aiwa_templates/{tpl.name}", names)
                self.assertIn("aiwa_eval/__init__.py", names)
                self.assertIn("aiwa_eval/suites/starter_suite.json", names)

                entry_points = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
                self.assertEqual(len(entry_points), 1)
                self.assertIn("aiwa = aiworkspace:main", zf.read(entry_points[0]).decode("utf-8"))

                records = [n for n in names if n.endswith(".dist-info/RECORD")]
                self.assertEqual(len(records), 1)
                record_name = records[0]
                record_rows = list(csv.reader(io.StringIO(zf.read(record_name).decode("utf-8"))))
                self.assertGreater(len(record_rows), len(modules))
                self.assertCountEqual([row[0] for row in record_rows], zf.namelist())
                for row_path, row_hash, row_size in record_rows:
                    self.assertIn(row_path, names)
                    if row_path == record_name:
                        self.assertEqual(row_hash, "")
                        continue
                    data = zf.read(row_path)
                    expected_digest = "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
                    self.assertEqual(row_hash, expected_digest, msg=f"RECORD hash mismatch for {row_path}")
                    self.assertEqual(int(row_size), len(data))

                zf.extractall(unpack_dir)

            run_cwd = root / "empty-cwd"
            run_cwd.mkdir()
            ws = root / "wheel-ws"
            env = os.environ.copy()
            env["PYTHONPATH"] = str(unpack_dir)
            env["AIWORKSPACE_STATE_HOME"] = str(root / "wheel-state")

            for argv in (
                ["init", str(ws), "--claude-md"],
                ["new", str(ws), "wheel-demo"],
                ["check", str(ws)],
            ):
                subprocess.run(
                    [sys.executable, "-c", "import aiworkspace, sys; raise SystemExit(aiworkspace.main(sys.argv[1:]))", *argv],
                    cwd=run_cwd,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=True,
                )

    def test_schemas_v1_doc_links_resolve(self) -> None:
        text = SCHEMAS_DOC.read_text(encoding="utf-8")
        for token in (
            "PROJECT_SCHEMA_VERSION",
            "CHECKOUTS_SCHEMA_VERSION",
            "DEPLOY_SCHEMA_VERSION",
            "BUNDLE_SCHEMA_VERSION",
            "STATE_SCHEMA_VERSION",
        ):
            self.assertIn(token, text)
        for target in re.findall(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)", text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (SCHEMAS_DOC.parent / target).resolve()
            self.assertTrue(resolved.exists(), msg=f"Broken link {target!r} in docs/SCHEMAS-V1.md")


if __name__ == "__main__":
    unittest.main()
