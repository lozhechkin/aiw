import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace
from aiwa import deploy

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


def write_site(root_dir, title="Hello"):
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "index.html").write_text(f"<!doctype html><title>{title}</title>\n", encoding="utf-8")
    assets = root_dir / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "site.css").write_text("body { margin: 0; }\n", encoding="utf-8")


class FakeHTTPResponse(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class FakeSiteOpener:
    def __init__(self, mapping):
        self.mapping = mapping

    def open(self, request, timeout=25):
        url = request.full_url
        if url not in self.mapping:
            raise HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
        return FakeHTTPResponse(self.mapping[url], status=200)


class StaticDeployTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True, text=True, env=self.env,
        )

    def test_preview_before_production_gate_idempotency_and_managed_upgrades(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        unmanaged_prod = self.temp / "unmanaged-prod"
        write_site(build_dir, "V1")
        write_site(unmanaged_prod, "KeepUnmanaged")
        unmanaged_html = (unmanaged_prod / "index.html").read_text(encoding="utf-8")

        commit_v1 = "a" * 40
        digest_v1 = deploy.build_manifest(build_dir)["buildDigest"]

        # 1. Production promotion MUST be blocked before any preview is verified
        blocked = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("deploy-preview", blocked.stderr)
        self.assertFalse(prod_dir.exists())

        # 2. Verify and stage preview locally (with unverified remote URL explicitly flagged in HANDOFF.md)
        prev1 = self.call(
            "deploy-preview", self.root, "site",
            "--source", build_dir,
            "--preview-dir", preview_dir,
            "--preview-url", "https://preview.example.com/site",
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(prev1.returncode, 0, prev1.stderr)
        prev1_data = json.loads(prev1.stdout)
        self.assertTrue(prev1_data["verified"])
        self.assertTrue(prev1_data["localVerified"])
        self.assertFalse(prev1_data["urlVerified"])
        self.assertTrue(prev1_data["updated"])
        self.assertTrue(prev1_data["targetChanged"])
        self.assertEqual(prev1_data["buildDigest"], digest_v1)
        self.assertEqual((preview_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V1</title>\n")
        self.assertEqual(self.call("check", self.root).returncode, 0)
        prev_handoff = (self.root / "10 Projects" / "site" / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("Unverified: remote preview URL https://preview.example.com/site was not fetched", prev_handoff)

        # 3. Repeat deploy-preview is idempotent (updated=False, no extra archive)
        prev2 = self.call(
            "deploy-preview", self.root, "site",
            "--source", build_dir,
            "--preview-dir", preview_dir,
            "--preview-url", "https://preview.example.com/site",
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(prev2.returncode, 0, prev2.stderr)
        prev2_data = json.loads(prev2.stdout)
        self.assertFalse(prev2_data["updated"])
        self.assertFalse(prev2_data["targetChanged"])
        self.assertIsNone(prev2_data["archivedHandoff"])

        # 4. Unmanaged non-empty production directory MUST NOT be replaced
        refused_unmanaged = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", unmanaged_prod,
        )
        self.assertEqual(refused_unmanaged.returncode, 1)
        self.assertIn("not managed by DEPLOY.json", refused_unmanaged.stderr)
        self.assertEqual((unmanaged_prod / "index.html").read_text(encoding="utf-8"), unmanaged_html)

        # 5. Wrong digest, wrong commit, modified source, or drifted preview all block promotion
        self.assertEqual(
            self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", "0" * 64, "--prod-dir", prod_dir).returncode,
            1,
        )
        self.assertEqual(
            self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", digest_v1, "--commit", "b" * 40, "--prod-dir", prod_dir).returncode,
            1,
        )

        (build_dir / "index.html").write_text("<!doctype html><title>Tampered</title>\n", encoding="utf-8")
        stale_source = self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", digest_v1, "--prod-dir", prod_dir)
        self.assertEqual(stale_source.returncode, 1)
        self.assertIn("changed after preview", stale_source.stderr)
        write_site(build_dir, "V1")

        (preview_dir / "index.html").write_text("<!doctype html><title>Drifted</title>\n", encoding="utf-8")
        drifted_preview = self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", digest_v1, "--prod-dir", prod_dir)
        self.assertEqual(drifted_preview.returncode, 1)
        self.assertIn("preview directory no longer matches", drifted_preview.stderr)
        write_site(preview_dir, "V1")
        self.assertFalse(prod_dir.exists())

        # 6. Valid promotion to new prod_dir succeeds, archives preview HANDOFF.md, and records DEPLOY.json
        handoff_before = (self.root / "10 Projects" / "site" / "HANDOFF.md").read_text(encoding="utf-8")
        promo1 = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(promo1.returncode, 0, promo1.stderr)
        promo1_data = json.loads(promo1.stdout)
        self.assertTrue(promo1_data["verified"])
        self.assertTrue(promo1_data["localVerified"])
        self.assertFalse(promo1_data["urlVerified"])
        self.assertTrue(promo1_data["updated"])
        self.assertTrue(promo1_data["targetChanged"])
        self.assertEqual(promo1_data["previewDigest"], digest_v1)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V1</title>\n")
        self.assertEqual(Path(promo1_data["archivedHandoff"]).read_text(encoding="utf-8"), handoff_before)
        self.assertEqual(self.call("check", self.root).returncode, 0)

        # 7. Repeat deploy-promote is idempotent
        promo2 = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(promo2.returncode, 0, promo2.stderr)
        promo2_data = json.loads(promo2.stdout)
        self.assertFalse(promo2_data["updated"])
        self.assertFalse(promo2_data["targetChanged"])
        self.assertIsNone(promo2_data["archivedHandoff"])

        # 8. Upgrading managed preview_dir and prod_dir from V1 -> V2 works, unless prod_dir drifted out-of-band
        write_site(build_dir, "V2")
        digest_v2 = deploy.build_manifest(build_dir)["buildDigest"]
        prev_v2 = self.call(
            "deploy-preview", self.root, "site",
            "--source", build_dir,
            "--preview-dir", preview_dir,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(prev_v2.returncode, 0, prev_v2.stderr)

        # Out-of-band edit in managed prod_dir blocks overwrite
        (prod_dir / "manual-note.txt").write_text("keep me\n", encoding="utf-8")
        drifted_prod = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v2,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(drifted_prod.returncode, 1)
        self.assertIn("contents differ from DEPLOY.json", drifted_prod.stderr)
        (prod_dir / "manual-note.txt").unlink()

        # Clean managed V1 -> V2 promotion succeeds
        promo_v2 = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v2,
            "--prod-dir", prod_dir,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(promo_v2.returncode, 0, promo_v2.stderr)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V2</title>\n")

    def test_replay_keeps_promoted_and_unrelated_handoffs(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        source, preview, prod = (self.temp / name for name in ("build", "preview", "prod"))
        write_site(source)
        preview_args = (self.root, "site", source, preview)
        digest = aiworkspace.deploy_preview(*preview_args)["buildDigest"]
        aiworkspace.deploy_promote(self.root, "site", source, digest, prod)
        handoff = self.root / "10 Projects/site/HANDOFF.md"
        archives = self.root / "90 Archive/site"
        with self.assertRaisesRegex(ValueError, "overlap the recorded production"):
            aiworkspace.deploy_preview(self.root, "site", source, prod)
        before = (handoff.read_bytes(), set(archives.iterdir()))
        self.assertFalse(aiworkspace.deploy_preview(*preview_args)["updated"])
        self.assertEqual(before, (handoff.read_bytes(), set(archives.iterdir())))
        handoff.write_text("# Independent milestone\n")
        self.assertFalse(aiworkspace.deploy_preview(*preview_args)["updated"])
        self.assertEqual(handoff.read_text(), "# Independent milestone\n")
        self.assertEqual(before[1], set(archives.iterdir()))

    def test_interrupted_preview_resumes_only_with_original_handoff(self):
        for superseded in (False, True):
            with self.subTest(superseded=superseded):
                slug = "second" if superseded else "first"
                self.assertEqual(self.call("setup", self.root, slug).returncode, 0)
                source, preview = self.temp / "build", self.temp / slug
                write_site(source)
                args = (self.root, slug, source, preview)
                project = self.root / "10 Projects" / slug
                with patch.object(aiworkspace, "_write_deploy_handoff", side_effect=OSError("interrupted")):
                    with self.assertRaisesRegex(OSError, "interrupted"):
                        aiworkspace.deploy_preview(*args)
                self.assertIn("pendingHandoff", json.loads((project / "DEPLOY.json").read_text()))
                handoff = project / "HANDOFF.md"
                if superseded:
                    handoff.write_text("# Later milestone\n")
                self.assertTrue(aiworkspace.deploy_preview(*args)["updated"])
                self.assertNotIn("pendingHandoff", json.loads((project / "DEPLOY.json").read_text()))
                if superseded:
                    self.assertEqual(handoff.read_text(), "# Later milestone\n")
                else:
                    self.assertIn("local directory readback", handoff.read_text())
                self.assertFalse(aiworkspace.deploy_preview(*args)["updated"])

    def test_url_only_requires_https_readback_and_verifies_published_bytes(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        write_site(build_dir, "Published")
        digest = deploy.build_manifest(build_dir)["buildDigest"]

        # URL + local hash without --verify-url MUST be rejected (cannot claim publication verified)
        no_verify = self.call(
            "deploy-preview", self.root, "site",
            "--source", build_dir,
            "--preview-url", "https://preview.example.com/site",
        )
        self.assertEqual(no_verify.returncode, 1)
        self.assertIn("--verify-url", no_verify.stderr)

        # --verify-url with matching remote HTTPS bytes succeeds
        preview_map = {
            "https://preview.example.com/site/index.html": (build_dir / "index.html").read_bytes(),
            "https://preview.example.com/site/assets/site.css": (build_dir / "assets" / "site.css").read_bytes(),
        }
        with patch.object(deploy, "build_opener", return_value=FakeSiteOpener(preview_map)):
            preview_res = aiworkspace.deploy_preview(
                self.root, "site", build_dir,
                preview_url="https://preview.example.com/site",
                verify_url=True,
                date_str="2026-12-09",
            )
        self.assertTrue(preview_res["verified"])
        self.assertFalse(preview_res["localVerified"])
        self.assertTrue(preview_res["urlVerified"])
        self.assertEqual(self.call("check", self.root).returncode, 0)

        prod_dir = self.temp / "local-prod"
        with self.assertRaisesRegex(ValueError, "verified local preview"):
            aiworkspace.deploy_promote(self.root, "site", build_dir, digest, prod_dir=prod_dir)
        self.assertFalse(prod_dir.exists())

        # URL-only promote without --verify-url MUST be rejected
        with self.assertRaisesRegex(ValueError, "URL and local hash alone"):
            aiworkspace.deploy_promote(
                self.root, "site", build_dir, digest,
                prod_url="https://site.example.com",
            )

        # Mismatched remote production bytes MUST fail verification
        bad_prod_map = {
            "https://site.example.com/index.html": b"<!doctype html><title>Stale</title>\n",
            "https://site.example.com/assets/site.css": (build_dir / "assets" / "site.css").read_bytes(),
        }
        with patch.object(deploy, "build_opener", return_value=FakeSiteOpener(bad_prod_map)):
            with self.assertRaisesRegex(ValueError, "mismatch"):
                aiworkspace.deploy_promote(
                    self.root, "site", build_dir, digest,
                    prod_url="https://site.example.com",
                    verify_url=True,
                )

        # Matching remote production bytes pass HTTPS readback and record verified production
        good_prod_map = {
            "https://site.example.com/index.html": (build_dir / "index.html").read_bytes(),
            "https://site.example.com/assets/site.css": (build_dir / "assets" / "site.css").read_bytes(),
        }
        with patch.object(deploy, "build_opener", return_value=FakeSiteOpener(good_prod_map)):
            prod_res = aiworkspace.deploy_promote(
                self.root, "site", build_dir, digest,
                prod_url="https://site.example.com",
                verify_url=True,
                date_str="2026-12-09",
            )
        self.assertTrue(prod_res["verified"])
        self.assertTrue(prod_res["urlVerified"])
        self.assertEqual(self.call("check", self.root).returncode, 0)

    def test_security_guards_rollback_recovery_preservation_and_check_validation(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "Safe")

        # Reject secrets (.env), keys (*.pem), and symlinks in build directory
        for filename, content in ((".env", "SECRET=1\n"), ("private.pem", "KEY\n")):
            bad_file = build_dir / filename
            bad_file.write_text(content, encoding="utf-8")
            self.assertEqual(
                self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
                1,
            )
            bad_file.unlink()

        link_file = build_dir / "leak.txt"
        link_file.symlink_to(self.root / "AGENTS.md")
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            1,
        )
        link_file.unlink()

        # Reject paths inside synced workspace and non-HTTPS / credentialed / Unicode-separator URLs
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", self.root / "preview").returncode,
            1,
        )
        for bad_url in (
            "http://preview.example.com",
            "https://user:pass@preview.example.com",
            "https://preview.example.com\u2028/site",
        ):
            with self.assertRaises(ValueError):
                deploy.validate_https_url(bad_url)

        # Rollback success: post-switch readback failure restores original production directory intact
        write_site(prod_dir, "KeepOriginalProd")
        original_prod_html = (prod_dir / "index.html").read_text(encoding="utf-8")
        managed_digest = deploy.build_manifest(prod_dir)["buildDigest"]
        expected_digest = deploy.build_manifest(build_dir)["buildDigest"]
        real_manifest = deploy.build_manifest
        calls = {"count": 0}

        def flaky_manifest(path):
            calls["count"] += 1
            res = real_manifest(path)
            if path == prod_dir and calls["count"] > 1:
                return dict(res, buildDigest="f" * 64)
            return res

        with patch.object(deploy, "build_manifest", side_effect=flaky_manifest):
            with self.assertRaisesRegex(ValueError, "Post-switch"):
                deploy.mirror_static_site(build_dir, prod_dir, expected_digest, managed_digest=managed_digest)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), original_prod_html)

        # Failed rollback MUST preserve the backup recovery copy on disk and report its path
        calls["count"] = 0
        real_rename = Path.rename

        def fail_restore_rename(self_path, target):
            if self_path.name == "previous":
                raise OSError("simulated rename failure during rollback")
            return real_rename(self_path, target)

        with patch.object(deploy, "build_manifest", side_effect=flaky_manifest), \
             patch.object(Path, "rename", fail_restore_rename):
            with self.assertRaises(ValueError) as ctx:
                deploy.mirror_static_site(build_dir, prod_dir, expected_digest, managed_digest=managed_digest)
        match = re.search(r"recovery copy preserved at: (.+)$", str(ctx.exception))
        self.assertIsNotNone(match, str(ctx.exception))
        recovery_path = Path(match.group(1))
        self.assertTrue(recovery_path.is_dir())
        self.assertEqual((recovery_path / "index.html").read_text(encoding="utf-8"), original_prod_html)

        # check catches tampered DEPLOY.json claiming verified without local or URL readback proof
        deploy_json = self.root / "10 Projects" / "site" / "DEPLOY.json"
        deploy_json.write_text(json.dumps({
            "schemaVersion": 1,
            "slug": "site",
            "preview": {
                "verified": True,
                "localVerified": False,
                "urlVerified": False,
                "date": "2026-12-09",
                "buildDigest": expected_digest,
                "fileCount": 2,
                "totalBytes": 40,
                "commitSha": None,
                "targetDir": None,
                "url": "https://preview.example.com",
            },
            "production": None,
        }), encoding="utf-8")
        bad_check = self.call("check", self.root)
        self.assertEqual(bad_check.returncode, 1)
        self.assertIn("without local directory or HTTPS readback proof", bad_check.stderr)

    def test_concurrent_operator_edit_during_staging_aborts_and_preserves_edits(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"

        # Initial V1 deploy + promote
        write_site(build_dir, "V1")
        digest_v1 = deploy.build_manifest(build_dir)["buildDigest"]
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            0,
        )
        self.assertEqual(
            self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", digest_v1, "--prod-dir", prod_dir).returncode,
            0,
        )

        # Prepare V2 preview
        write_site(build_dir, "V2")
        digest_v2 = deploy.build_manifest(build_dir)["buildDigest"]
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            0,
        )

        # Case 1: Operator edits prod_dir during staging -> switch aborts and restores edits cleanly
        real_copy = deploy._copy_tree_regular
        operator_note = "Emergency hotfix banner\n"

        def copy_with_concurrent_edit(src, dst):
            real_copy(src, dst)
            (prod_dir / "operator-hotfix.txt").write_text(operator_note, encoding="utf-8")

        with patch.object(deploy, "_copy_tree_regular", side_effect=copy_with_concurrent_edit):
            with self.assertRaisesRegex(ValueError, "Target directory changed during staging; aborted switch"):
                deploy.mirror_static_site(build_dir, prod_dir, digest_v2, managed_digest=digest_v1)

        self.assertEqual((prod_dir / "operator-hotfix.txt").read_text(encoding="utf-8"), operator_note)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V1</title>\n")

        # Repeat promote still refuses to overwrite and preserves operator edits
        repeat_blocked = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir, "--digest", digest_v2, "--prod-dir", prod_dir,
        )
        self.assertEqual(repeat_blocked.returncode, 1)
        self.assertEqual((prod_dir / "operator-hotfix.txt").read_text(encoding="utf-8"), operator_note)

        # Case 2: Concurrent edit AND restore rename fails -> recovery copy preserved on disk and on repeat
        (prod_dir / "operator-hotfix.txt").unlink()
        real_rename = Path.rename

        def fail_restore(self_path, target):
            if self_path.name == "previous":
                raise OSError("simulated restore rename failure")
            return real_rename(self_path, target)

        with patch.object(deploy, "_copy_tree_regular", side_effect=copy_with_concurrent_edit), \
             patch.object(Path, "rename", fail_restore):
            with self.assertRaises(ValueError) as ctx:
                deploy.mirror_static_site(build_dir, prod_dir, digest_v2, managed_digest=digest_v1)
        match = re.search(r"edited contents preserved at: (.+)$", str(ctx.exception))
        self.assertIsNotNone(match, str(ctx.exception))
        recovery_path = Path(match.group(1))
        self.assertTrue(recovery_path.is_dir())
        self.assertEqual((recovery_path / "operator-hotfix.txt").read_text(encoding="utf-8"), operator_note)

        # Repeat promote after failed restore leaves the recovery copy untouched
        self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir, "--digest", digest_v2, "--prod-dir", prod_dir,
        )
        self.assertTrue(recovery_path.is_dir())
        self.assertEqual((recovery_path / "operator-hotfix.txt").read_text(encoding="utf-8"), operator_note)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_managed_update_cleans_read_only_retired_tree_and_records_result(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build, target = self.temp / "build", self.temp / "preview"
        write_site(build, "V1")
        args = ("deploy-preview", self.root, "site", "--source", build, "--preview-dir", target)
        self.assertEqual(self.call(*args).returncode, 0)
        (target / "assets").chmod(0o555)
        self.addCleanup(lambda: (target / "assets").chmod(0o700))
        write_site(build, "V2")
        updated = self.call(*args, "--json")
        self.assertEqual(updated.returncode, 0, updated.stderr)
        digest = deploy.build_manifest(build)["buildDigest"]
        project = self.root / "10 Projects" / "site"
        self.assertEqual(json.loads((project / "DEPLOY.json").read_text())["preview"]["buildDigest"], digest)
        self.assertIn(digest, (project / "HANDOFF.md").read_text())
        self.assertEqual(stat.S_IMODE((target / "assets").stat().st_mode), 0o555)
        self.assertEqual(list(self.temp.glob(".aiwa-deploy-backup-*")), [])

    def test_cleanup_warning_does_not_hide_successful_switch(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build, target = self.temp / "build", self.temp / "preview"
        write_site(build, "V1")
        args = (self.root, "site", build, target)
        aiworkspace.deploy_preview(*args)
        write_site(build, "V2")
        with patch.object(deploy, "_remove_retired_backup", side_effect=OSError("busy")), \
             patch.object(sys, "stderr", new_callable=io.StringIO) as diagnostic:
            updated = aiworkspace.deploy_preview(*args)
        backup, = self.temp.glob(".aiwa-deploy-backup-*")
        self.assertIn(str(backup), diagnostic.getvalue())
        self.assertTrue(updated["targetChanged"])
        self.assertEqual(deploy.build_manifest(target)["buildDigest"], updated["buildDigest"])
        record = json.loads(Path(updated["recordFile"]).read_text())
        self.assertEqual(record["preview"]["buildDigest"], updated["buildDigest"])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_managed_update_keeps_operator_mode_changes_and_removal(self):
        build, target = self.temp / "build", self.temp / "site"
        write_site(build, "V1")
        target.mkdir(mode=0o755)
        old = deploy.build_manifest(build)["buildDigest"]
        deploy.mirror_static_site(build, target, old)
        write_site(build, "V2")
        new = deploy.build_manifest(build)["buildDigest"]
        copy = deploy._copy_tree_regular

        def edit_modes(src, dst):
            copy(src, dst)
            (target / "index.html").chmod(0o600)
            (target / "assets").chmod(0o750)

        with patch.object(deploy, "_copy_tree_regular", side_effect=edit_modes):
            deploy.mirror_static_site(build, target, new, managed_digest=old)
        self.assertEqual(stat.S_IMODE((target / "index.html").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((target / "assets").stat().st_mode), 0o750)
        write_site(build, "V3")
        newest = deploy.build_manifest(build)["buildDigest"]
        moved = self.temp / "moved-site"

        def move_target(src, dst):
            copy(src, dst)
            target.rename(moved)

        with patch.object(deploy, "_copy_tree_regular", side_effect=move_target):
            with self.assertRaisesRegex(ValueError, "changed during staging"):
                deploy.mirror_static_site(build, target, newest, managed_digest=new)
        self.assertFalse(target.exists())
        self.assertEqual(deploy.build_manifest(moved)["buildDigest"], new)

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits check")
    def test_posix_serving_permissions_preserved_without_broadening(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"

        # First deploy to a brand-new destination stays restrictive (0700 dir / 0600 files)
        write_site(build_dir, "V1")
        digest_v1 = deploy.build_manifest(build_dir)["buildDigest"]
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            0,
        )
        self.assertEqual(stat.S_IMODE(preview_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((preview_dir / "assets").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((preview_dir / "index.html").stat().st_mode), 0o600)

        # Test restrictive (0700), group-readable (0750), and shared-readable (0755) production targets
        for idx, (dir_mode, expected_file_mode) in enumerate(
            ((0o700, 0o600), (0o750, 0o640), (0o755, 0o644)), start=1
        ):
            with self.subTest(mode=oct(dir_mode)):
                prod_dir = self.temp / f"prod-{idx}"
                prod_dir.mkdir(mode=dir_mode)
                os.chmod(prod_dir, dir_mode)

                # First deploy into pre-created empty destination inherits its serving mode
                write_site(build_dir, f"M{idx}-V1")
                d1 = deploy.build_manifest(build_dir)["buildDigest"]
                self.assertEqual(
                    self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
                    0,
                )
                self.assertEqual(
                    self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", d1, "--prod-dir", prod_dir).returncode,
                    0,
                )
                self.assertEqual(stat.S_IMODE(prod_dir.stat().st_mode), dir_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "assets").stat().st_mode), dir_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "index.html").stat().st_mode), expected_file_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "assets" / "site.css").stat().st_mode), expected_file_mode)

                # Managed update V1 -> V2 preserves exact serving permission bits without broadening
                write_site(build_dir, f"M{idx}-V2")
                d2 = deploy.build_manifest(build_dir)["buildDigest"]
                self.assertEqual(
                    self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
                    0,
                )
                self.assertEqual(
                    self.call("deploy-promote", self.root, "site", "--source", build_dir, "--digest", d2, "--prod-dir", prod_dir).returncode,
                    0,
                )
                self.assertEqual(stat.S_IMODE(prod_dir.stat().st_mode), dir_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "assets").stat().st_mode), dir_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "index.html").stat().st_mode), expected_file_mode)
                self.assertEqual(stat.S_IMODE((prod_dir / "assets" / "site.css").stat().st_mode), expected_file_mode)


if __name__ == "__main__":
    unittest.main()
