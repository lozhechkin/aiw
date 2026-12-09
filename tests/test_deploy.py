import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aiworkspace
import deploy

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


def write_site(root_dir, title="Hello"):
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "index.html").write_text(f"<!doctype html><title>{title}</title>\n", encoding="utf-8")
    assets = root_dir / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "site.css").write_text("body { margin: 0; }\n", encoding="utf-8")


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

    def test_preview_before_production_gate_idempotency_and_tamper_blocks(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "V1")
        write_site(prod_dir, "OldProd")
        old_prod_html = (prod_dir / "index.html").read_text(encoding="utf-8")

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
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), old_prod_html)

        # 2. Verify and stage preview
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
        self.assertTrue(prev1_data["updated"])
        self.assertTrue(prev1_data["targetChanged"])
        self.assertEqual(prev1_data["buildDigest"], digest_v1)
        self.assertEqual((preview_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V1</title>\n")
        self.assertEqual(self.call("check", self.root).returncode, 0)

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

        # 4. Wrong digest or wrong commit SHA blocks promotion without touching production
        wrong_digest = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", "0" * 64,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(wrong_digest.returncode, 1)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), old_prod_html)

        wrong_commit = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--commit", "b" * 40,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(wrong_commit.returncode, 1)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), old_prod_html)

        # 5. Modifying source after preview blocks promotion
        (build_dir / "index.html").write_text("<!doctype html><title>Tampered</title>\n", encoding="utf-8")
        stale_source = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(stale_source.returncode, 1)
        self.assertIn("changed after preview", stale_source.stderr)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), old_prod_html)
        write_site(build_dir, "V1")

        # 6. Tampering with preview output blocks promotion
        (preview_dir / "index.html").write_text("<!doctype html><title>Drifted</title>\n", encoding="utf-8")
        drifted_preview = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
        )
        self.assertEqual(drifted_preview.returncode, 1)
        self.assertIn("preview directory no longer matches", drifted_preview.stderr)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), old_prod_html)
        write_site(preview_dir, "V1")

        # 7. Valid promotion switches production, archives preview HANDOFF.md, and records DEPLOY.json
        handoff_before = (self.root / "10 Projects" / "site" / "HANDOFF.md").read_text(encoding="utf-8")
        promo1 = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
            "--prod-url", "https://site.example.com",
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(promo1.returncode, 0, promo1.stderr)
        promo1_data = json.loads(promo1.stdout)
        self.assertTrue(promo1_data["verified"])
        self.assertTrue(promo1_data["updated"])
        self.assertTrue(promo1_data["targetChanged"])
        self.assertEqual(promo1_data["previewDigest"], digest_v1)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), "<!doctype html><title>V1</title>\n")
        self.assertEqual(Path(promo1_data["archivedHandoff"]).read_text(encoding="utf-8"), handoff_before)
        self.assertEqual(self.call("check", self.root).returncode, 0)

        # Clean reader via summary --json sees promoted digest and URL
        summary_data = json.loads(self.call("summary", self.root, "--json").stdout)
        handoff_fields = summary_data["projects"][0]["handoff"]
        self.assertIn(digest_v1, handoff_fields["Last verified result"])
        self.assertIn("https://site.example.com", handoff_fields["Last verified result"])

        # 8. Repeat deploy-promote is idempotent
        promo2 = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
            "--prod-url", "https://site.example.com",
            "--commit", commit_v1,
            "--date", "2026-12-09",
            "--json",
        )
        self.assertEqual(promo2.returncode, 0, promo2.stderr)
        promo2_data = json.loads(promo2.stdout)
        self.assertFalse(promo2_data["updated"])
        self.assertFalse(promo2_data["targetChanged"])
        self.assertIsNone(promo2_data["archivedHandoff"])

    def test_replay_keeps_promoted_and_unrelated_handoffs(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        source, preview, prod = (self.temp / name for name in ("build", "preview", "prod"))
        write_site(source)
        preview_args = (self.root, "site", source, preview)
        digest = aiworkspace.deploy_preview(*preview_args)["buildDigest"]
        aiworkspace.deploy_promote(self.root, "site", source, digest, prod)
        handoff = self.root / "10 Projects/site/HANDOFF.md"
        archives = self.root / "90 Archive/site"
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
                    self.assertIn("Verified local preview", handoff.read_text())
                self.assertFalse(aiworkspace.deploy_preview(*args)["updated"])

    def test_remote_only_targets_cannot_supply_local_evidence(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        source = self.temp / "build"
        write_site(source)
        digest = deploy.build_manifest(source)["buildDigest"]
        args = [self.root, "site", "--source", source]
        project = self.root / "10 Projects" / "site"
        handoff = (project / "HANDOFF.md").read_bytes()
        preview = self.call("deploy-preview", *args, "--preview-url", "https://example.com")
        self.assertEqual(preview.returncode, 1)
        self.assertFalse((project / "DEPLOY.json").exists())
        self.assertEqual((project / "HANDOFF.md").read_bytes(), handoff)
        self.assertEqual(self.call("deploy-preview", *args, "--preview-dir", self.temp / "preview").returncode, 0)
        promote = ["deploy-promote", *args, "--digest", digest]
        self.assertEqual(self.call(*promote, "--prod-url", "https://example.com").returncode, 1)
        record_file = project / "DEPLOY.json"
        record = json.loads(record_file.read_text())
        record["preview"].update(targetDir=None, url="https://example.com")
        record_file.write_text(json.dumps(record))
        target = self.temp / "production"
        self.assertEqual(self.call(*promote, "--prod-dir", target).returncode, 1)
        self.assertFalse(target.exists())

    def test_failed_switch_and_restore_keep_previous_directory(self):
        source = self.temp / "build"
        target = self.temp / "serve"
        write_site(source, "New")
        write_site(target, "Existing")
        digest = deploy.build_manifest(source)["buildDigest"]
        original = (target / "index.html").read_bytes()
        rename = Path.rename

        def fail_switch_and_restore(path, destination):
            if destination == target:
                raise OSError("simulated rename failure")
            return rename(path, destination)

        with patch.object(Path, "rename", fail_switch_and_restore):
            with self.assertRaisesRegex(OSError, "backup retained"):
                deploy.mirror_static_site(source, target, digest)
        backup, = self.temp.glob(".aiwa-deploy-backup-*")
        self.assertEqual((backup / "index.html").read_bytes(), original)

    def test_non_site_target_is_preserved(self):
        source = self.temp / "build"
        target = self.temp / "other"
        write_site(source)
        target.mkdir()
        notes = target / "notes.txt"
        notes.write_text("keep")
        with self.assertRaisesRegex(ValueError, "index.html"):
            deploy.mirror_static_site(source, target, deploy.build_manifest(source)["buildDigest"])
        self.assertEqual(notes.read_text(), "keep")

    def test_security_guards_and_rollback_and_check_validation(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "Safe")

        # Reject secrets (.env), keys (*.pem), and symlinks in build directory
        env_file = build_dir / ".env"
        env_file.write_text("SECRET=1\n", encoding="utf-8")
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            1,
        )
        env_file.unlink()

        key_file = build_dir / "private.pem"
        key_file.write_text("KEY\n", encoding="utf-8")
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            1,
        )
        key_file.unlink()

        link_file = build_dir / "leak.txt"
        link_file.symlink_to(self.root / "AGENTS.md")
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", preview_dir).returncode,
            1,
        )
        link_file.unlink()

        # Reject deploy paths inside synced workspace and non-HTTPS / credentialed URLs
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-dir", self.root / "preview").returncode,
            1,
        )
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-url", "http://preview.example.com").returncode,
            1,
        )
        self.assertEqual(
            self.call("deploy-preview", self.root, "site", "--source", build_dir, "--preview-url", "https://user:pass@preview.example.com").returncode,
            1,
        )

        # Rollback safety: if post-switch readback fails, existing production directory is restored intact
        write_site(prod_dir, "KeepOriginalProd")
        original_prod_html = (prod_dir / "index.html").read_text(encoding="utf-8")
        expected_digest = deploy.build_manifest(build_dir)["buildDigest"]
        real_manifest = deploy.build_manifest
        calls = {"count": 0}

        def flaky_manifest(path):
            calls["count"] += 1
            res = real_manifest(path)
            if calls["count"] == 3:
                return dict(res, buildDigest="f" * 64)
            return res

        with patch.object(deploy, "build_manifest", side_effect=flaky_manifest):
            with self.assertRaisesRegex(ValueError, "Post-switch"):
                deploy.mirror_static_site(build_dir, prod_dir, expected_digest)
        self.assertEqual((prod_dir / "index.html").read_text(encoding="utf-8"), original_prod_html)

        # check catches tampered DEPLOY.json (production without verified preview)
        deploy_json = self.root / "10 Projects" / "site" / "DEPLOY.json"
        deploy_json.write_text(json.dumps({
            "schemaVersion": 1,
            "slug": "site",
            "preview": None,
            "production": {
                "verified": True,
                "date": "2026-12-09",
                "buildDigest": expected_digest,
                "previewDigest": expected_digest,
                "fileCount": 2,
                "totalBytes": 40,
                "commitSha": None,
                "targetDir": None,
                "url": "https://site.example.com",
            },
        }), encoding="utf-8")
        bad_check = self.call("check", self.root)
        self.assertEqual(bad_check.returncode, 1)
        self.assertIn("without a verified preview", bad_check.stderr)


if __name__ == "__main__":
    unittest.main()
