import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class ProjectArchiveTests(unittest.TestCase):
    def _run_cli(self, *args: str, env_extra: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=check,
        )

    def _init_workspace_with_project(self, tmp_path: Path, slug: str = "alpha", extra_slug: str | None = None) -> tuple[Path, Path]:
        ws = tmp_path / "workspace"
        state_home = tmp_path / "state"
        self._run_cli("init", str(ws))
        self._run_cli("new", str(ws), slug)
        if extra_slug:
            self._run_cli("new", str(ws), extra_slug)
        return ws, state_home

    def _create_fake_git_repo(self, path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", str(path)], capture_output=True, check=True)
        (path / "README.md").write_text("keep me on disk\n", encoding="utf-8")
        return path

    def test_default_registry_must_be_valid_before_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, _ = self._init_workspace_with_project(base)
            self._run_cli("select", str(ws), "alpha")
            config = base / "config"
            registry = config / "aiwa" / "checkouts.json"
            registry.parent.mkdir(parents=True)
            registry.write_text("unfinished local file")
            env = {"AIWORKSPACE_STATE_HOME": "", "XDG_CONFIG_HOME": str(config), "APPDATA": str(config)}
            result = self._run_cli("project-archive", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((ws / "10 Projects" / "alpha" / "PROJECT.md").is_file())
            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_text().strip(), "alpha")

    def test_cross_device_failure_restores_original_project_and_active_marker(self):
        from aiwa import aiworkspace
        with tempfile.TemporaryDirectory() as tmp:
            ws, state = self._init_workspace_with_project(Path(tmp))
            self._run_cli("select", str(ws), "alpha")
            project = ws / "10 Projects" / "alpha"
            marker = ws / "99 System" / "ACTIVE_PROJECT"
            marker.write_bytes(b"alpha\r\n")
            original = (project / "PROJECT.md").read_bytes()
            rename = os.rename
            def cross_device(src, dst):
                if Path(src) == project and Path(dst).parent.parent == ws / "90 Archive":
                    raise OSError(errno.EXDEV, "different device")
                return rename(src, dst)
            with patch.dict(os.environ, {"AIWORKSPACE_STATE_HOME": str(state)}), patch.object(
                aiworkspace.os, "rename", side_effect=cross_device
            ), patch.object(aiworkspace, "remove_checkout", side_effect=OSError("registry unavailable")):
                with self.assertRaisesRegex(OSError, "registry unavailable"):
                    aiworkspace.archive_project(ws, "alpha")
            self.assertEqual((project / "PROJECT.md").read_bytes(), original)
            self.assertEqual(marker.read_bytes(), b"alpha\r\n")
            self.assertEqual(list((ws / "90 Archive" / "alpha").iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes required")
    def test_cross_device_retired_read_only_child_cleanup_preserves_archive_mode(self):
        from aiwa import aiworkspace
        with tempfile.TemporaryDirectory() as tmp:
            ws, state = self._init_workspace_with_project(Path(tmp))
            project = ws / "10 Projects" / "alpha"
            child = project / "published"
            child.mkdir()
            (child / "notes.txt").write_bytes(b"reviewed notes")
            child.chmod(0o555)
            rename = os.rename
            def cross_device(src, dst):
                if Path(src) == project and Path(dst).parent.parent == ws / "90 Archive":
                    raise OSError(errno.EXDEV, "different device")
                return rename(src, dst)
            with patch.dict(os.environ, {"AIWORKSPACE_STATE_HOME": str(state)}), patch.object(
                aiworkspace.os, "rename", side_effect=cross_device
            ):
                result = aiworkspace.archive_project(ws, "alpha")
            archived_child = Path(result["destination"]) / "published"
            self.assertEqual(archived_child.stat().st_mode & 0o777, 0o555)
            self.assertEqual((archived_child / "notes.txt").read_bytes(), b"reviewed notes")
            self.assertEqual([p for p in project.parent.iterdir() if p.name != ".gitkeep"], [])
            self.assertEqual(result["remainingProjectCount"], 0)
            archived_child.chmod(0o755)

    def test_dry_run_previews_without_modifying_workspace_or_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "alpha")
            self._run_cli("select", str(ws), "alpha")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            checkout = self._create_fake_git_repo(tmp_path / "checkouts" / "alpha")
            state_home.mkdir(parents=True, exist_ok=True)
            (state_home / "checkouts.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "checkouts": {f"{ws.resolve()}::alpha": str(checkout.resolve())},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            proc = self._run_cli(
                "project-archive",
                str(ws),
                "alpha",
                "--date",
                "2026-12-09",
                "--dry-run",
                "--json",
                env_extra=env,
            )
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["dryRun"])
            self.assertFalse(payload["archived"])
            self.assertEqual(payload["project"], "alpha")
            self.assertEqual(payload["date"], "2026-12-09")
            self.assertEqual(payload["destination"], str(ws / "90 Archive" / "alpha" / "project-2026-12-09"))
            self.assertTrue(payload["willClearActiveProject"])
            self.assertTrue(payload["willRemoveCheckoutEntry"])
            self.assertEqual(payload["preservedCheckoutPath"], str(checkout.resolve()))

            # Nothing was mutated.
            self.assertTrue((ws / "10 Projects" / "alpha").is_dir())
            self.assertFalse((ws / "90 Archive" / "alpha").exists())
            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_text(encoding="utf-8"), "alpha\n")

    def test_archive_moves_project_clears_active_and_checkout_entry_preserves_disk_and_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "alpha", extra_slug="beta")
            self._run_cli("select", str(ws), "alpha")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            # Add nested directory, CRLF text, binary file, and prior archived handoff.
            alpha_dir = ws / "10 Projects" / "alpha"
            nested = alpha_dir / "notes" / "sub"
            nested.mkdir(parents=True)
            crlf_bytes = b"line1\r\nline2\r\n"
            bin_bytes = bytes(range(256))
            (nested / "crlf.txt").write_bytes(crlf_bytes)
            (nested / "data.bin").write_bytes(bin_bytes)

            prior_handoff_archive = ws / "90 Archive" / "alpha" / "HANDOFF-2026-12-08.md"
            prior_handoff_archive.parent.mkdir(parents=True, exist_ok=True)
            prior_handoff_archive.write_text("# Old archived handoff\n", encoding="utf-8")

            alpha_checkout = self._create_fake_git_repo(tmp_path / "checkouts" / "alpha")
            beta_checkout = self._create_fake_git_repo(tmp_path / "checkouts" / "beta")
            state_home.mkdir(parents=True, exist_ok=True)
            (state_home / "checkouts.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "checkouts": {
                            f"{ws.resolve()}::alpha": str(alpha_checkout.resolve()),
                            f"{ws.resolve()}::beta": str(beta_checkout.resolve()),
                        },
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            proc = self._run_cli(
                "project-archive",
                str(ws),
                "alpha",
                "--date",
                "2026-12-09",
                "--json",
                env_extra=env,
            )
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["dryRun"])
            self.assertTrue(payload["archived"])
            self.assertTrue(payload["clearedActiveProject"])
            self.assertTrue(payload["checkoutRegistryRemoved"])
            self.assertEqual(payload["preservedCheckoutPath"], str(alpha_checkout.resolve()))
            self.assertEqual(payload["remainingProjectCount"], 1)

            dest = Path(payload["destination"])
            self.assertEqual(dest, ws / "90 Archive" / "alpha" / "project-2026-12-09")
            self.assertFalse(alpha_dir.exists())
            self.assertTrue(dest.is_dir())
            self.assertEqual((dest / "notes" / "sub" / "crlf.txt").read_bytes(), crlf_bytes)
            self.assertEqual((dest / "notes" / "sub" / "data.bin").read_bytes(), bin_bytes)
            self.assertEqual(prior_handoff_archive.read_text(encoding="utf-8"), "# Old archived handoff\n")

            # ACTIVE_PROJECT cleared because it pointed to alpha.
            self.assertFalse((ws / "99 System" / "ACTIVE_PROJECT").exists())

            # Checkout registry removed alpha, preserved beta, and did not delete alpha checkout on disk.
            reg = json.loads((state_home / "checkouts.json").read_text(encoding="utf-8"))
            self.assertNotIn(f"{ws.resolve()}::alpha", reg["checkouts"])
            self.assertEqual(reg["checkouts"][f"{ws.resolve()}::beta"], str(beta_checkout.resolve()))
            self.assertEqual((alpha_checkout / "README.md").read_text(encoding="utf-8"), "keep me on disk\n")

            # Workspace check stays green.
            check_proc = self._run_cli("check", str(ws), env_extra=env)
            self.assertIn("Workspace layout is valid (1 project(s)).", check_proc.stdout)

    def test_archive_preserves_other_active_project_and_increments_suffix_on_same_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "alpha", extra_slug="beta")
            self._run_cli("select", str(ws), "beta")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            first = json.loads(
                self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", "--json", env_extra=env).stdout
            )
            self.assertFalse(first["clearedActiveProject"])
            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_text(encoding="utf-8"), "beta\n")
            self.assertEqual(first["destination"], str(ws / "90 Archive" / "alpha" / "project-2026-12-09"))

            # Recreate alpha and archive again on the same date -> gets -2 suffix without overwriting first archive.
            self._run_cli("new", str(ws), "alpha")
            (ws / "10 Projects" / "alpha" / "MARKER.txt").write_text("second generation\n", encoding="utf-8")
            second = json.loads(
                self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", "--json", env_extra=env).stdout
            )
            self.assertEqual(second["destination"], str(ws / "90 Archive" / "alpha" / "project-2026-12-09-2"))
            self.assertTrue((Path(first["destination"]) / "PROJECT.md").is_file())
            self.assertFalse((Path(first["destination"]) / "MARKER.txt").exists())
            self.assertEqual((Path(second["destination"]) / "MARKER.txt").read_text(encoding="utf-8"), "second generation\n")

    def test_archive_rejects_symlinks_inside_project_or_archive_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "alpha")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            outside = tmp_path / "outside.txt"
            outside.write_text("secret\n", encoding="utf-8")
            link = ws / "10 Projects" / "alpha" / "escape.txt"
            link.symlink_to(outside)

            failed = self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env, check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("symlink", failed.stderr.lower())
            self.assertTrue((ws / "10 Projects" / "alpha").is_dir())
            self.assertFalse((ws / "90 Archive" / "alpha").exists())

            # Remove symlink in project, place symlink at archive target instead.
            link.unlink()
            archive_parent = ws / "90 Archive" / "alpha"
            archive_parent.mkdir(parents=True)
            (archive_parent / "project-2026-12-09").symlink_to(tmp_path)

            failed_dest = self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env, check=False)
            self.assertNotEqual(failed_dest.returncode, 0)
            self.assertIn("symlink", failed_dest.stderr.lower())
            self.assertTrue((ws / "10 Projects" / "alpha").is_dir())

    def test_archive_rejects_missing_project_and_bad_registry_before_moving(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "alpha")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            missing = self._run_cli("project-archive", str(ws), "does-not-exist", env_extra=env, check=False)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("Project does not exist", missing.stderr)

            # Corrupt explicit checkout registry -> must fail before moving project.
            state_home.mkdir(parents=True, exist_ok=True)
            (state_home / "checkouts.json").write_text("{not valid json", encoding="utf-8")
            bad_reg = self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env, check=False)
            self.assertNotEqual(bad_reg.returncode, 0)
            self.assertTrue((ws / "10 Projects" / "alpha").is_dir())
            self.assertFalse((ws / "90 Archive" / "alpha").exists())

    def test_archive_rejects_symlinked_subdirectory_and_supports_sole_project_text_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws, state_home = self._init_workspace_with_project(tmp_path, "solo")
            self._run_cli("select", str(ws), "solo")
            env = {"AIWORKSPACE_STATE_HOME": str(state_home)}

            outside_dir = tmp_path / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "note.txt").write_text("outside\n", encoding="utf-8")
            dir_link = ws / "10 Projects" / "solo" / "linked-dir"
            dir_link.symlink_to(outside_dir, target_is_directory=True)

            failed = self._run_cli("project-archive", str(ws), "solo", "--date", "2026-12-09", env_extra=env, check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("symlink", failed.stderr.lower())
            dir_link.unlink()

            # Dry-run text output
            dry = self._run_cli("project-archive", str(ws), "solo", "--date", "2026-12-09", "--dry-run", env_extra=env)
            self.assertIn("Project archive dry-run (solo):", dry.stdout)

            # Archive sole project (text output) -> 0 remaining projects, check passes
            archived = self._run_cli("project-archive", str(ws), "solo", "--date", "2026-12-09", env_extra=env)
            self.assertIn("Project archived (solo):", archived.stdout)
            check_proc = self._run_cli("check", str(ws), env_extra=env)
            self.assertIn("Workspace layout is valid (0 project(s)).", check_proc.stdout)


if __name__ == "__main__":
    unittest.main()
