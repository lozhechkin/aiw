import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "aiworkspace.py"


class ProjectRestoreTests(unittest.TestCase):
    def _run_cli(
        self,
        *args: str,
        env_extra: dict[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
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

    def _init_workspace(self, base: Path) -> tuple[Path, Path, dict[str, str]]:
        ws = base / "workspace"
        state_home = base / "state"
        env = {"AIWORKSPACE_STATE_HOME": str(state_home)}
        self._run_cli("init", str(ws), env_extra=env)
        return ws, state_home, env

    def _create_git_checkout(self, path: Path, remote_url: str) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", str(path)], capture_output=True, check=True)
        subprocess.run(
            ["git", "-C", str(path), "config", "user.name", "Test Operator"],
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(path), "config", "user.email", "operator@example.invalid"],
            capture_output=True,
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", remote_url],
            capture_output=True,
            check=True,
        )
        (path / "README.md").write_text("# Demo checkout\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(path), "add", "README.md"], capture_output=True, check=True)
        subprocess.run(
            ["git", "-C", str(path), "commit", "-m", "Initial commit"],
            capture_output=True,
            check=True,
        )
        return path

    def test_list_orders_numerically_ignores_standalone_handoffs_and_omits_local_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, _, env = self._init_workspace(base)

            empty = json.loads(
                self._run_cli("project-restore", str(ws), "alpha", "--list", "--json", env_extra=env).stdout
            )
            self.assertEqual(empty["snapshotCount"], 0)
            self.assertFalse(empty["activeExists"])
            empty_text = self._run_cli("project-restore", str(ws), "alpha", "--list", env_extra=env).stdout
            self.assertIn("No archived project snapshots for alpha.", empty_text)

            for idx in (1, 2, 10):
                self._run_cli("new", str(ws), "alpha", env_extra=env)
                self._run_cli(
                    "handoff",
                    str(ws),
                    "alpha",
                    "--date",
                    "2026-12-09",
                    "--result",
                    f"Generation {idx} result",
                    "--evidence",
                    "unit test",
                    "--next-action",
                    "archive",
                    env_extra=env,
                )
                self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)

            # Rename the third snapshot to -10 so we directly compare -2 vs -10 numeric ordering,
            # mutate one snapshot's HANDOFF Date to test sanitization, and add a later date plus rotated handoff.
            archive_dir = ws / "90 Archive" / "alpha"
            (archive_dir / "project-2026-12-09-3").rename(archive_dir / "project-2026-12-09-10")
            handoff_first = archive_dir / "project-2026-12-09" / "HANDOFF.md"
            handoff_first.write_text(
                handoff_first.read_text(encoding="utf-8").replace(
                    "- Date: 2026-12-09", "- Date: 2026-12-09 (/opt/private/date)"
                ),
                encoding="utf-8",
            )

            self._run_cli("new", str(ws), "alpha", "--github", "https://github.com/example/alpha", env_extra=env)
            self._run_cli(
                "handoff",
                str(ws),
                "alpha",
                "--date",
                "2026-12-10",
                "--result",
                "Built local artifact at /opt/private/build and https://user:secret@example.invalid/feed",
                "--evidence",
                "unit test",
                "--next-action",
                "archive",
                env_extra=env,
            )
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-10", env_extra=env)
            (archive_dir / "HANDOFF-2026-12-08.md").write_text("# Rotated handoff\n", encoding="utf-8")

            listing = json.loads(
                self._run_cli("project-restore", str(ws), "alpha", "--list", "--json", env_extra=env).stdout
            )
            self.assertEqual(listing["project"], "alpha")
            self.assertFalse(listing["activeExists"])
            self.assertEqual(
                [item["snapshot"] for item in listing["snapshots"]],
                [
                    "project-2026-12-09",
                    "project-2026-12-09-2",
                    "project-2026-12-09-10",
                    "project-2026-12-10",
                ],
            )
            self.assertEqual([item["sequence"] for item in listing["snapshots"]], [1, 2, 10, 1])
            self.assertIsNone(listing["snapshots"][0]["lastUpdated"])
            self.assertEqual(listing["snapshots"][-1]["lastUpdated"], "2026-12-10")
            self.assertEqual(listing["snapshots"][-1]["repository"], "https://github.com/example/alpha")
            self.assertEqual(listing["snapshots"][-1]["lastVerifiedResult"], "[credentialed URL omitted]")
            self.assertNotIn("/opt/private/build", json.dumps(listing))
            self.assertNotIn("/opt/private/date", json.dumps(listing))
            self.assertNotIn("user:secret", json.dumps(listing))
            for item in listing["snapshots"]:
                self.assertTrue(item["path"].startswith("90 Archive/alpha/project-"))
                self.assertNotIn(str(ws), item["path"])

            text_out = self._run_cli("project-restore", str(ws), "alpha", "--list", env_extra=env).stdout
            self.assertIn("Archived snapshots for alpha (4, no active project):", text_out)
            self.assertNotIn(str(ws), text_out)
            self.assertNotIn("/opt/private/build", text_out)
            self.assertNotIn("user:secret", text_out)

            # Reject combining --list with write/preview flags.
            bad_combo = self._run_cli(
                "project-restore",
                str(ws),
                "alpha",
                "--list",
                "--select",
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(bad_combo.returncode, 0)
            self.assertIn("Pass --list by itself", bad_combo.stderr)

    def test_dry_run_and_restore_roundtrip_preserves_bytes_select_and_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, state_home, env = self._init_workspace(base)
            repo_url = "https://github.com/example/alpha"
            self._run_cli("new", str(ws), "alpha", "--github", repo_url, env_extra=env)
            self._run_cli("select", str(ws), "alpha", env_extra=env)

            alpha_dir = ws / "10 Projects" / "alpha"
            nested = alpha_dir / "artifacts" / "sub"
            nested.mkdir(parents=True)
            crlf_bytes = b"first\r\nsecond\r\n"
            bin_bytes = bytes(range(256))
            (nested / "notes.txt").write_bytes(crlf_bytes)
            (nested / "blob.bin").write_bytes(bin_bytes)

            self._run_cli(
                "handoff",
                str(ws),
                "alpha",
                "--date",
                "2026-12-09",
                "--result",
                "Verified roundtrip setup.",
                "--evidence",
                "unit test",
                "--next-action",
                "Restore when resumed.",
                env_extra=env,
            )
            rotated = ws / "90 Archive" / "alpha" / "HANDOFF-2026-12-08.md"
            rotated.parent.mkdir(parents=True, exist_ok=True)
            rotated.write_text("# Earlier handoff\n", encoding="utf-8")

            checkout = self._create_git_checkout(base / "checkouts" / "alpha", repo_url)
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

            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)
            self.assertFalse(alpha_dir.exists())
            self.assertFalse((ws / "99 System" / "ACTIVE_PROJECT").exists())

            # Dry-run in both JSON and text modes leaves workspace and checkout registry untouched.
            dry_json = json.loads(
                self._run_cli(
                    "project-restore",
                    str(ws),
                    "alpha",
                    "--select",
                    "--checkout",
                    str(checkout),
                    "--dry-run",
                    "--json",
                    env_extra=env,
                ).stdout
            )
            self.assertTrue(dry_json["dryRun"])
            self.assertFalse(dry_json["restored"])
            self.assertEqual(dry_json["snapshot"], "project-2026-12-09")
            self.assertTrue(dry_json["willSelectActiveProject"])
            self.assertTrue(dry_json["willRegisterCheckout"])
            self.assertEqual(dry_json["checkoutPath"], str(checkout.resolve()))

            dry_text = self._run_cli(
                "project-restore",
                str(ws),
                "alpha",
                "--dry-run",
                env_extra=env,
            ).stdout
            self.assertIn("Project restore dry-run (alpha):", dry_text)
            self.assertFalse(alpha_dir.exists())
            self.assertTrue((ws / "90 Archive" / "alpha" / "project-2026-12-09").is_dir())
            self.assertFalse((ws / "99 System" / "ACTIVE_PROJECT").exists())

            # Execute restore with --select and --checkout.
            restored = json.loads(
                self._run_cli(
                    "project-restore",
                    str(ws),
                    "alpha",
                    "--select",
                    "--checkout",
                    str(checkout),
                    "--json",
                    env_extra=env,
                ).stdout
            )
            self.assertFalse(restored["dryRun"])
            self.assertTrue(restored["restored"])
            self.assertTrue(restored["selectedActiveProject"])
            self.assertTrue(restored["checkoutRegistered"])
            self.assertEqual(restored["activeProjectCount"], 1)

            self.assertTrue(alpha_dir.is_dir())
            self.assertFalse((ws / "90 Archive" / "alpha" / "project-2026-12-09").exists())
            self.assertEqual(rotated.read_text(encoding="utf-8"), "# Earlier handoff\n")
            self.assertEqual((alpha_dir / "artifacts" / "sub" / "notes.txt").read_bytes(), crlf_bytes)
            self.assertEqual((alpha_dir / "artifacts" / "sub" / "blob.bin").read_bytes(), bin_bytes)
            self.assertEqual((ws / "99 System" / "ACTIVE_PROJECT").read_text(encoding="utf-8"), "alpha\n")

            recorded_path = self._run_cli("checkout-path", str(ws), "alpha", env_extra=env).stdout.strip()
            self.assertEqual(recorded_path, str(checkout.resolve()))

            doctor_data = json.loads(
                self._run_cli("doctor", "--root", str(ws), "--json", env_extra=env).stdout
            )
            self.assertTrue(doctor_data["ok"])
            self.assertEqual(doctor_data["failures"], [])

    def test_multiple_snapshots_require_snapshot_flag_and_never_overwrite_active_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, _, env = self._init_workspace(base)

            self._run_cli("new", str(ws), "alpha", env_extra=env)
            (ws / "10 Projects" / "alpha" / "GEN.txt").write_text("gen-1\n", encoding="utf-8")
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)

            self._run_cli("new", str(ws), "alpha", env_extra=env)
            (ws / "10 Projects" / "alpha" / "GEN.txt").write_text("gen-2\n", encoding="utf-8")
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)

            ambiguous = self._run_cli("project-restore", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(ambiguous.returncode, 0)
            self.assertIn("Multiple archived snapshots exist for alpha", ambiguous.stderr)
            self.assertIn("project-2026-12-09, project-2026-12-09-2", ambiguous.stderr)
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            text_restore = self._run_cli(
                "project-restore",
                str(ws),
                "alpha",
                "--snapshot",
                "project-2026-12-09-2",
                env_extra=env,
            )
            self.assertIn("Project restored (alpha):", text_restore.stdout)
            self.assertEqual((ws / "10 Projects" / "alpha" / "GEN.txt").read_text(encoding="utf-8"), "gen-2\n")
            self.assertTrue((ws / "90 Archive" / "alpha" / "project-2026-12-09").is_dir())

            # Attempting to restore the remaining snapshot while active project exists must fail cleanly.
            conflict = self._run_cli(
                "project-restore",
                str(ws),
                "alpha",
                "--snapshot",
                "project-2026-12-09",
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(conflict.returncode, 0)
            self.assertIn("Project already exists in 10 Projects: alpha", conflict.stderr)
            self.assertEqual((ws / "10 Projects" / "alpha" / "GEN.txt").read_text(encoding="utf-8"), "gen-2\n")
            self.assertTrue((ws / "90 Archive" / "alpha" / "project-2026-12-09").is_dir())

    def test_restore_repairs_missing_active_project_and_dangling_marker_with_select(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, _, env = self._init_workspace(base)
            self._run_cli("new", str(ws), "alpha", env_extra=env)
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)

            marker = ws / "99 System" / "ACTIVE_PROJECT"
            marker.write_text("ghost\n", encoding="utf-8")

            # Read-only --list still works when ACTIVE_PROJECT points to a missing project.
            listed_with_dangling = json.loads(
                self._run_cli("project-restore", str(ws), "alpha", "--list", "--json", env_extra=env).stdout
            )
            self.assertEqual(listed_with_dangling["snapshotCount"], 1)

            # Without --select, unrelated dangling marker blocks restore before moving snapshot.
            blocked = self._run_cli("project-restore", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("Active project does not exist: ghost", blocked.stderr)
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            # If ACTIVE_PROJECT already points to alpha itself, restore without --select repairs it.
            marker.write_text("alpha\n", encoding="utf-8")
            self._run_cli("project-restore", str(ws), "alpha", env_extra=env)
            self.assertIn(
                "Workspace layout is valid (1 project(s)).",
                self._run_cli("check", str(ws), env_extra=env).stdout,
            )

            # Archive again, set dangling ghost marker, and repair with --select.
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-10", env_extra=env)
            marker.write_text("ghost\n", encoding="utf-8")
            self._run_cli("project-restore", str(ws), "alpha", "--select", env_extra=env)
            self.assertEqual(marker.read_text(encoding="utf-8"), "alpha\n")
            self.assertIn(
                "Workspace layout is valid (1 project(s)).",
                self._run_cli("check", str(ws), env_extra=env).stdout,
            )

    def test_restore_rejects_symlinks_malformed_snapshots_and_invalid_checkout_or_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws, state_home, env = self._init_workspace(base)
            repo_url = "https://github.com/example/alpha"
            self._run_cli("new", str(ws), "alpha", "--github", repo_url, env_extra=env)
            self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)
            snap = ws / "90 Archive" / "alpha" / "project-2026-12-09"

            # Invalid --snapshot argument syntax.
            bad_name = self._run_cli(
                "project-restore", str(ws), "alpha", "--snapshot", "project-2026-12-09-1", env_extra=env, check=False
            )
            self.assertNotEqual(bad_name.returncode, 0)
            self.assertIn("project-YYYY-MM-DD", bad_name.stderr)

            # Malformed project-* sibling directory inside 90 Archive/alpha.
            bad_dir = ws / "90 Archive" / "alpha" / "project-2026-02-30"
            bad_dir.mkdir()
            malformed = self._run_cli("project-restore", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(malformed.returncode, 0)
            self.assertIn("Invalid archived project snapshot directory name", malformed.stderr)
            bad_dir.rmdir()

            # Symlink inside archived snapshot.
            outside = base / "secret.txt"
            outside.write_text("secret\n", encoding="utf-8")
            sym = snap / "escape.txt"
            sym.symlink_to(outside)
            sym_fail = self._run_cli("project-restore", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(sym_fail.returncode, 0)
            self.assertIn("symlink", sym_fail.stderr.lower())
            sym.unlink()

            # Slug mismatch inside project.json in snapshot.
            cfg_path = snap / "project.json"
            orig_cfg = cfg_path.read_text(encoding="utf-8")
            cfg_path.write_text(orig_cfg.replace('"alpha"', '"other"'), encoding="utf-8")
            mismatch = self._run_cli("project-restore", str(ws), "alpha", env_extra=env, check=False)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("slug mismatch", mismatch.stderr)
            cfg_path.write_text(orig_cfg, encoding="utf-8")

            # Checkout inside workspace rejected before moving.
            inside_checkout = ws / "00 Inbox" / "clone"
            inside_checkout.mkdir()
            inside_fail = self._run_cli(
                "project-restore", str(ws), "alpha", "--checkout", str(inside_checkout), env_extra=env, check=False
            )
            self.assertNotEqual(inside_fail.returncode, 0)
            self.assertIn("outside the synced workspace", inside_fail.stderr)
            inside_checkout.rmdir()

            # Checkout with mismatched remote URL rejected before moving.
            wrong_checkout = self._create_git_checkout(
                base / "checkouts" / "wrong", "https://github.com/example/wrong"
            )
            wrong_fail = self._run_cli(
                "project-restore", str(ws), "alpha", "--checkout", str(wrong_checkout), env_extra=env, check=False
            )
            self.assertNotEqual(wrong_fail.returncode, 0)
            self.assertIn("failed Git verification", wrong_fail.stderr)
            self.assertTrue(snap.is_dir())
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            # Corrupt checkout registry or symlinked XDG_CONFIG_HOME rejected before moving.
            good_checkout = self._create_git_checkout(base / "checkouts" / "good", repo_url)
            state_home.mkdir(parents=True, exist_ok=True)
            (state_home / "checkouts.json").write_text("{corrupt", encoding="utf-8")
            corrupt_reg = self._run_cli(
                "project-restore", str(ws), "alpha", "--checkout", str(good_checkout), env_extra=env, check=False
            )
            self.assertNotEqual(corrupt_reg.returncode, 0)
            self.assertTrue(snap.is_dir())
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            real_xdg = base / "real_xdg"
            real_xdg.mkdir()
            (real_xdg / "aiwa").mkdir()
            sym_xdg = base / "sym_xdg"
            sym_xdg.symlink_to(real_xdg, target_is_directory=True)
            sym_env = {"AIWORKSPACE_STATE_HOME": "", "XDG_CONFIG_HOME": str(sym_xdg), "APPDATA": str(sym_xdg)}
            sym_reg = self._run_cli(
                "project-restore", str(ws), "alpha", "--checkout", str(good_checkout), env_extra=sym_env, check=False
            )
            self.assertNotEqual(sym_reg.returncode, 0)
            self.assertIn("symlink", sym_reg.stderr.lower())
            self.assertTrue(snap.is_dir())
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

            # Nested symlink ancestor on workspace root or checkout path rejected before moving.
            sym_ws_parent = base / "sym_ws_parent"
            sym_ws_parent.symlink_to(base, target_is_directory=True)
            sym_ws_fail = self._run_cli(
                "project-restore",
                str(sym_ws_parent / "workspace"),
                "alpha",
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(sym_ws_fail.returncode, 0)
            self.assertIn("symlink", sym_ws_fail.stderr.lower())

            sym_ws_dotdot_fail = self._run_cli(
                "project-restore",
                f"{sym_ws_parent}/../workspace",
                "alpha",
                env_extra=env,
                check=False,
            )
            self.assertNotEqual(sym_ws_dotdot_fail.returncode, 0)
            self.assertIn("symlink", sym_ws_dotdot_fail.stderr.lower())

            sym_parent = base / "sym_checkout_parent"
            sym_parent.symlink_to(base / "checkouts", target_is_directory=True)
            nested_sym_checkout = sym_parent / "good"
            for candidate_co in (str(nested_sym_checkout), f"{sym_parent}/../checkouts/good"):
                sym_co_fail = self._run_cli(
                    "project-restore",
                    str(ws),
                    "alpha",
                    "--checkout",
                    candidate_co,
                    env_extra={"AIWORKSPACE_STATE_HOME": str(base / "clean_state")},
                    check=False,
                )
                self.assertNotEqual(sym_co_fail.returncode, 0)
                self.assertIn("Expected a real checkout directory", sym_co_fail.stderr)
            self.assertTrue(snap.is_dir())
            self.assertFalse((ws / "10 Projects" / "alpha").exists())

    def test_cross_device_exdev_rollback_and_readonly_mode_preservation(self) -> None:
        from aiwa import aiworkspace

        def _restore_readonly_dirs(root_dir: Path) -> None:
            if os.name != "posix" or not root_dir.exists():
                return
            for dirpath, _, _ in os.walk(root_dir):
                p = Path(dirpath)
                if not p.is_symlink():
                    p.chmod(p.stat().st_mode | 0o700)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            try:
                ws, state_home, env = self._init_workspace(base)
                repo_url = "https://github.com/example/alpha"
                self._run_cli("new", str(ws), "alpha", "--github", repo_url, env_extra=env)
                self._run_cli("new", str(ws), "beta", env_extra=env)
                self._run_cli("select", str(ws), "beta", env_extra=env)

                alpha_dir = ws / "10 Projects" / "alpha"
                published_dir = alpha_dir / "published"
                published_dir.mkdir()
                (published_dir / "note.txt").write_bytes(b"immutable snapshot note")
                if os.name == "posix":
                    published_dir.chmod(0o555)

                self._run_cli("project-archive", str(ws), "alpha", "--date", "2026-12-09", env_extra=env)
                snap = ws / "90 Archive" / "alpha" / "project-2026-12-09"
                marker = ws / "99 System" / "ACTIVE_PROJECT"
                marker.write_bytes(b"beta\r\n")
                checkout = self._create_git_checkout(base / "checkouts" / "alpha", repo_url)

                real_rename = os.rename

                def cross_device_rename(src, dst):
                    if Path(src) == snap and Path(dst) == alpha_dir:
                        raise OSError(errno.EXDEV, "Cross-device link")
                    return real_rename(src, dst)

                # Failure during checkout registration rolls back EXDEV restore and exact ACTIVE_PROJECT bytes.
                with patch.dict(os.environ, env), patch.object(
                    aiworkspace.os, "rename", side_effect=cross_device_rename
                ), patch.object(aiworkspace, "_write_checkout_entry", side_effect=OSError("registry disk full")):
                    with self.assertRaisesRegex(OSError, "registry disk full"):
                        aiworkspace.restore_project(ws, "alpha", select=True, checkout=checkout)

                self.assertFalse(alpha_dir.exists())
                self.assertTrue(snap.is_dir())
                self.assertEqual(marker.read_bytes(), b"beta\r\n")
                self.assertEqual(sorted(p.name for p in (ws / "10 Projects").iterdir() if p.name != ".gitkeep"), ["beta"])
                self.assertEqual(sorted(p.name for p in (ws / "90 Archive" / "alpha").iterdir()), ["project-2026-12-09"])

                # Successful EXDEV restore preserves read-only directory mode and leaves no temp dirs behind.
                with patch.dict(os.environ, env), patch.object(
                    aiworkspace.os, "rename", side_effect=cross_device_rename
                ):
                    result = aiworkspace.restore_project(ws, "alpha", select=True, checkout=checkout)

                self.assertTrue(result["restored"])
                self.assertTrue(alpha_dir.is_dir())
                self.assertFalse(snap.exists())
                self.assertEqual((alpha_dir / "published" / "note.txt").read_bytes(), b"immutable snapshot note")
                if os.name == "posix":
                    self.assertEqual((alpha_dir / "published").stat().st_mode & 0o777, 0o555)
                self.assertEqual(sorted(p.name for p in (ws / "10 Projects").iterdir() if p.name != ".gitkeep"), ["alpha", "beta"])
                self.assertEqual(list((ws / "90 Archive" / "alpha").iterdir()), [])
            finally:
                _restore_readonly_dirs(base)


if __name__ == "__main__":
    unittest.main()
