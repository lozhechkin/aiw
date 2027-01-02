import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import aiworkspace
from aiwa import deploy

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


def write_site(root_dir: Path, title: str = "Site") -> None:
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "index.html").write_text(f"<!doctype html><title>{title}</title>\n", encoding="utf-8")


class DeployStatusAndHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / "AIWorkspace"
        self.state_home = self.temp / "state"
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.state_home))

    def call(self, *args: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def test_unconfigured_active_project_resolution_and_project_scoping(self) -> None:
        self.assertEqual(self.call("setup", self.root, "alpha").returncode, 0)

        # Sole project resolves automatically when slug is omitted
        sole = self.call("deploy-status", self.root, "--json")
        self.assertEqual(sole.returncode, 0, sole.stderr)
        sole_data = json.loads(sole.stdout)
        self.assertTrue(sole_data["ok"])
        self.assertFalse(sole_data["configured"])
        self.assertEqual(sole_data["project"], "alpha")
        self.assertEqual(sole_data["state"], "unconfigured")
        self.assertIsNone(sole_data["preview"])
        self.assertIsNone(sole_data["production"])
        self.assertIsNone(sole_data["source"])

        text_unconf = self.call("deploy-status", self.root)
        self.assertEqual(text_unconf.returncode, 0, text_unconf.stderr)
        self.assertIn("Deploy status (alpha): unconfigured", text_unconf.stdout)

        # Add second project with a corrupt DEPLOY.json: scoped deploy-status for alpha still succeeds
        self.assertEqual(self.call("new", self.root, "beta").returncode, 0)
        (self.root / "10 Projects" / "beta" / "DEPLOY.json").write_text("{corrupt", encoding="utf-8")

        # Without active project and without slug, multiple projects require explicit selection
        ambiguous = self.call("deploy-status", self.root)
        self.assertEqual(ambiguous.returncode, 1)
        self.assertIn("Multiple projects exist", ambiguous.stderr)

        # Explicit slug 'alpha' never opens beta's corrupt DEPLOY.json
        scoped_alpha = self.call("deploy-status", self.root, "alpha", "--json")
        self.assertEqual(scoped_alpha.returncode, 0, scoped_alpha.stderr)
        self.assertEqual(json.loads(scoped_alpha.stdout)["project"], "alpha")

        # Active project pointer also resolves without opening beta's corrupt DEPLOY.json
        (self.root / "99 System" / "ACTIVE_PROJECT").write_text("alpha\n", encoding="utf-8")
        via_active = self.call("deploy-status", self.root, "--json")
        self.assertEqual(via_active.returncode, 0, via_active.stderr)
        self.assertEqual(json.loads(via_active.stdout)["project"], "alpha")

        # Querying beta itself rejects the corrupt DEPLOY.json
        bad_beta = self.call("deploy-status", self.root, "beta")
        self.assertEqual(bad_beta.returncode, 1)
        self.assertIn("Invalid JSON in deploy record", bad_beta.stderr)

    def test_lifecycle_states_promotion_preflight_and_shareable_redaction(self) -> None:
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "V1")
        commit_v1 = "1" * 40
        digest_v1 = deploy.build_manifest(build_dir)["buildDigest"]

        # Invalid flag combinations fail fast
        self.assertEqual(self.call("deploy-status", self.root, "site", "--commit", commit_v1).returncode, 1)
        self.assertEqual(self.call("deploy-status", self.root, "site", "--require-promotion-ready").returncode, 1)
        self.assertEqual(
            self.call("deploy-status", self.root, "site", "--check-local", "--shareable").returncode,
            1,
        )

        # Preflight before preview: status ok=True unless --require-promotion-ready is passed
        pre0 = self.call("deploy-status", self.root, "site", "--source", build_dir, "--json")
        self.assertEqual(pre0.returncode, 0, pre0.stderr)
        pre0_data = json.loads(pre0.stdout)
        self.assertFalse(pre0_data["source"]["promotionReady"])
        self.assertIn("run deploy-preview first", pre0_data["source"]["promotionBlockers"][0])

        pre0_gate = self.call(
            "deploy-status", self.root, "site", "--source", build_dir, "--require-promotion-ready", "--json"
        )
        self.assertEqual(pre0_gate.returncode, 1)
        self.assertFalse(json.loads(pre0_gate.stdout)["ok"])

        # Stage local preview + unverified URL
        self.assertEqual(
            self.call(
                "deploy-preview",
                self.root,
                "site",
                "--source",
                build_dir,
                "--preview-dir",
                preview_dir,
                "--preview-url",
                "https://preview.example.invalid/site",
                "--commit",
                commit_v1,
                "--date",
                "2026-12-10",
            ).returncode,
            0,
        )

        # Default deploy-status does NOT probe recorded targetDir on disk unless --check-local is passed
        with patch.object(deploy, "build_manifest", side_effect=AssertionError("unexpected target walk")):
            no_probe = aiworkspace.deploy_status(self.root, "site", check_local=False)
        self.assertEqual(no_probe["state"], "promotion-pending")
        self.assertEqual(no_probe["preview"]["localStatus"], "not_checked")
        self.assertFalse(no_probe["localChecked"])

        # Source preflight without --check-local blocks promotion when local preview target exists
        need_local = json.loads(
            self.call("deploy-status", self.root, "site", "--source", build_dir, "--json").stdout
        )
        self.assertFalse(need_local["source"]["promotionReady"])
        self.assertTrue(
            any("--check-local" in item for item in need_local["source"]["promotionBlockers"])
        )

        # With --check-local and matching --source + --commit, promotionReady and localPromoteEligible are True
        ready = self.call(
            "deploy-status",
            self.root,
            "site",
            "--source",
            build_dir,
            "--commit",
            commit_v1,
            "--check-local",
            "--require-promotion-ready",
            "--json",
        )
        self.assertEqual(ready.returncode, 0, ready.stderr)
        ready_data = json.loads(ready.stdout)
        self.assertTrue(ready_data["ok"])
        self.assertEqual(ready_data["state"], "promotion-pending")
        self.assertTrue(ready_data["source"]["promotionReady"])
        self.assertTrue(ready_data["source"]["localPromoteEligible"])
        self.assertEqual(ready_data["source"]["promotionBlockers"], [])

        # Wrong commit SHA or overlapping source directory blocks promotion readiness
        bad_commit = self.call(
            "deploy-status",
            self.root,
            "site",
            "--source",
            build_dir,
            "--commit",
            "2" * 40,
            "--check-local",
            "--require-promotion-ready",
            "--json",
        )
        self.assertEqual(bad_commit.returncode, 1)
        self.assertFalse(json.loads(bad_commit.stdout)["source"]["promotionReady"])

        overlap_src = self.call(
            "deploy-status",
            self.root,
            "site",
            "--source",
            preview_dir,
            "--check-local",
            "--require-promotion-ready",
            "--json",
        )
        self.assertEqual(overlap_src.returncode, 1)
        self.assertTrue(
            any("overlaps" in b for b in json.loads(overlap_src.stdout)["source"]["promotionBlockers"])
        )

        # Shareable mode redacts targetDir, url, sourceDir, and absolute recordFile in JSON and text
        share_json_res = self.call(
            "deploy-status", self.root, "site", "--source", build_dir, "--shareable", "--json"
        )
        self.assertEqual(share_json_res.returncode, 0, share_json_res.stderr)
        share_raw = share_json_res.stdout
        self.assertNotIn(str(self.temp), share_raw)
        self.assertNotIn("preview.example.invalid", share_raw)
        share_data = json.loads(share_raw)
        self.assertEqual(share_data["recordFile"], "10 Projects/site/DEPLOY.json")
        self.assertIsNone(share_data["preview"]["targetDir"])
        self.assertTrue(share_data["preview"]["hasTargetDir"])
        self.assertIsNone(share_data["preview"]["url"])
        self.assertTrue(share_data["preview"]["hasUrl"])
        self.assertIsNone(share_data["source"]["sourceDir"])

        share_text_res = self.call("deploy-status", self.root, "site", "--source", build_dir, "--shareable")
        self.assertEqual(share_text_res.returncode, 0, share_text_res.stderr)
        self.assertNotIn(str(self.temp), share_text_res.stdout)
        self.assertNotIn("preview.example.invalid", share_text_res.stdout)

        # Promote to production -> recorded-match without --check-local, in-sync with --check-local
        self.assertEqual(
            self.call(
                "deploy-promote",
                self.root,
                "site",
                "--source",
                build_dir,
                "--digest",
                digest_v1,
                "--prod-dir",
                prod_dir,
                "--commit",
                commit_v1,
                "--date",
                "2026-12-10",
            ).returncode,
            0,
        )
        rec_match = json.loads(self.call("deploy-status", self.root, "site", "--json").stdout)
        self.assertEqual(rec_match["state"], "recorded-match")
        self.assertFalse(rec_match["inSync"])
        self.assertTrue(rec_match["recordedDigestsMatch"])

        in_sync = json.loads(self.call("deploy-status", self.root, "site", "--check-local", "--json").stdout)
        self.assertEqual(in_sync["state"], "in-sync")
        self.assertTrue(in_sync["inSync"])
        self.assertTrue(in_sync["ok"])

        # Local drift in production causes --check-local to report state=drifted, exit 1, and block promotionReady
        (prod_dir / "index.html").write_text("<!doctype html><title>Edited</title>\n", encoding="utf-8")
        drifted = self.call("deploy-status", self.root, "site", "--source", build_dir, "--check-local", "--json")
        self.assertEqual(drifted.returncode, 1)
        drifted_data = json.loads(drifted.stdout)
        self.assertEqual(drifted_data["state"], "drifted")
        self.assertFalse(drifted_data["ok"])
        self.assertEqual(drifted_data["production"]["localStatus"], "drifted")
        self.assertFalse(drifted_data["source"]["promotionReady"])

        # Restore prod_dir and verify pendingHandoff recovery-pending exits 1 and blocks cross-stage deploy
        write_site(prod_dir, "V1")
        record_path = self.root / "10 Projects" / "site" / "DEPLOY.json"
        rec_obj = json.loads(record_path.read_text(encoding="utf-8"))
        rec_obj["pendingHandoff"] = {
            "stage": "production",
            "previousHandoffDigest": hashlib.sha256(b"prev-prod").hexdigest(),
        }
        record_path.write_text(json.dumps(rec_obj, indent=2) + "\n", encoding="utf-8")
        blocked_pending_preview = self.call(
            "deploy-preview",
            self.root,
            "site",
            "--source",
            build_dir,
            "--preview-dir",
            preview_dir,
        )
        self.assertEqual(blocked_pending_preview.returncode, 1)
        self.assertIn("interrupted production deploy handoff", blocked_pending_preview.stderr)

        rec_obj["pendingHandoff"] = {
            "stage": "preview",
            "previousHandoffDigest": hashlib.sha256(b"prev").hexdigest(),
        }
        record_path.write_text(json.dumps(rec_obj, indent=2) + "\n", encoding="utf-8")
        pending_res = self.call("deploy-status", self.root, "site", "--json")
        self.assertEqual(pending_res.returncode, 1)
        self.assertEqual(json.loads(pending_res.stdout)["state"], "recovery-pending")
        blocked_pending_promote = self.call(
            "deploy-promote",
            self.root,
            "site",
            "--source",
            build_dir,
            "--digest",
            digest_v1,
            "--prod-dir",
            prod_dir,
        )
        self.assertEqual(blocked_pending_promote.returncode, 1)
        self.assertIn("interrupted preview deploy handoff", blocked_pending_promote.stderr)

        # Clear pendingHandoff and verify source/target overlap guards in deploy-promote
        del rec_obj["pendingHandoff"]
        record_path.write_text(json.dumps(rec_obj, indent=2) + "\n", encoding="utf-8")
        src_overlaps_preview = self.call(
            "deploy-promote",
            self.root,
            "site",
            "--source",
            preview_dir,
            "--digest",
            digest_v1,
            "--prod-dir",
            prod_dir,
        )
        self.assertEqual(src_overlaps_preview.returncode, 1)
        self.assertIn("overlap the recorded preview directory", src_overlaps_preview.stderr)

        nested_prod_overlap = self.call(
            "deploy-promote",
            self.root,
            "site",
            "--source",
            build_dir,
            "--digest",
            digest_v1,
            "--prod-dir",
            prod_dir / "nested",
        )
        self.assertEqual(nested_prod_overlap.returncode, 1)
        self.assertIn("overlap the previously recorded production directory", nested_prod_overlap.stderr)

        # URL-only preview/promote also rejects --source overlapping recorded local targets
        url_overlap_preview = self.call(
            "deploy-preview",
            self.root,
            "site",
            "--source",
            prod_dir,
            "--preview-url",
            "https://preview.example.invalid/site",
            "--verify-url",
        )
        self.assertEqual(url_overlap_preview.returncode, 1)
        self.assertIn("overlap the recorded production directory", url_overlap_preview.stderr)

        url_overlap_promote = self.call(
            "deploy-promote",
            self.root,
            "site",
            "--source",
            prod_dir,
            "--digest",
            digest_v1,
            "--prod-url",
            "https://prod.example.invalid/site",
            "--verify-url",
        )
        self.assertEqual(url_overlap_promote.returncode, 1)
        self.assertIn("overlap the recorded production directory", url_overlap_promote.stderr)

    def test_https_only_preview_preflight_does_not_require_check_local(self) -> None:
        self.assertEqual(self.call("setup", self.root, "remote-site").returncode, 0)
        build_dir = self.temp / "remote-dist"
        write_site(build_dir, "RemoteV1")
        manifest = deploy.build_manifest(build_dir)
        url = "https://preview.example.invalid/remote-site"

        class FakeResponse(io.BytesIO):
            status = 200

            def getcode(self):
                return self.status

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()
                return False

        class FakeOpener:
            def open(self, request, timeout=25):
                if request.full_url == f"{url}/index.html":
                    return FakeResponse((build_dir / "index.html").read_bytes())
                raise OSError("unexpected URL")

        with patch.object(deploy, "build_opener", return_value=FakeOpener()):
            aiworkspace.deploy_preview(
                self.root,
                "remote-site",
                build_dir,
                preview_url=url,
                verify_url=True,
                date_str="2026-12-10",
            )

        res = self.call(
            "deploy-status",
            self.root,
            "remote-site",
            "--source",
            build_dir,
            "--require-promotion-ready",
            "--json",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["source"]["buildDigest"], manifest["buildDigest"])
        self.assertTrue(data["source"]["promotionReady"])
        self.assertFalse(data["source"]["localPromoteEligible"])

    def test_deploy_record_and_recorded_target_dir_hardening(self) -> None:
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)
        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "Hardened")
        digest = deploy.build_manifest(build_dir)["buildDigest"]

        self.assertEqual(
            self.call(
                "deploy-preview",
                self.root,
                "site",
                "--source",
                build_dir,
                "--preview-dir",
                preview_dir,
                "--date",
                "2026-12-10",
            ).returncode,
            0,
        )
        record_file = self.root / "10 Projects" / "site" / "DEPLOY.json"
        valid_record = json.loads(record_file.read_text(encoding="utf-8"))

        # 1. Duplicate JSON keys in DEPLOY.json are rejected
        dup_json = (
            '{"schemaVersion": 1, "slug": "site", "slug": "site", '
            '"preview": null, "production": null}\n'
        )
        record_file.write_text(dup_json, encoding="utf-8")
        self.assertEqual(self.call("check", self.root).returncode, 1)
        self.assertEqual(self.call("deploy-status", self.root, "site").returncode, 1)

        # 2. Impossible calendar date matching YYYY-MM-DD regex is rejected
        bad_date = json.loads(json.dumps(valid_record))
        bad_date["preview"]["date"] = "2026-02-30"
        record_file.write_text(json.dumps(bad_date), encoding="utf-8")
        self.assertEqual(self.call("check", self.root).returncode, 1)

        # 3. Control character in targetDir is rejected
        bad_ctrl = json.loads(json.dumps(valid_record))
        bad_ctrl["preview"]["targetDir"] = f"{preview_dir}\nmalicious"
        record_file.write_text(json.dumps(bad_ctrl), encoding="utf-8")
        self.assertEqual(self.call("check", self.root).returncode, 1)

        # 4. Recorded targetDir pointing inside the workspace or using a relative path is blocked
        inside_ws = self.root / "00 Inbox" / "fake-site"
        write_site(inside_ws, "Hardened")
        for unsafe_target in (str(inside_ws), "relative/preview-target"):
            tampered = json.loads(json.dumps(valid_record))
            tampered["preview"]["targetDir"] = unsafe_target
            record_file.write_text(json.dumps(tampered), encoding="utf-8")

            blocked_promo = self.call(
                "deploy-promote",
                self.root,
                "site",
                "--source",
                build_dir,
                "--digest",
                digest,
                "--prod-dir",
                prod_dir,
            )
            self.assertEqual(blocked_promo.returncode, 1)
            self.assertIn("recorded preview directory failed verification", blocked_promo.stderr)

            doc = self.call("doctor", "--root", self.root)
            self.assertEqual(doc.returncode, 1)
            self.assertIn("deploy target is invalid", doc.stderr)

            st = self.call("deploy-status", self.root, "site", "--check-local", "--json")
            self.assertEqual(st.returncode, 1)
            self.assertEqual(json.loads(st.stdout)["preview"]["localStatus"], "invalid")

        # 5. Symlinked ancestor paths are rejected for CLI --source/--preview-dir/--prod-dir and recorded targetDir
        real_parent = self.temp / "real-parent"
        real_parent.mkdir()
        link_parent = self.temp / "symlink-parent"
        try:
            link_parent.symlink_to(real_parent, target_is_directory=True)
        except (NotImplementedError, OSError):
            self.skipTest("Symlinks unavailable in this test environment")

        record_file.write_text(json.dumps(valid_record, indent=2) + "\n", encoding="utf-8")
        write_site(real_parent / "src", "ViaLink")

        self.assertEqual(
            self.call(
                "deploy-preview",
                self.root,
                "site",
                "--source",
                link_parent / "src",
                "--preview-dir",
                preview_dir,
            ).returncode,
            1,
        )
        self.assertEqual(
            self.call(
                "deploy-preview",
                self.root,
                "site",
                "--source",
                build_dir,
                "--preview-dir",
                link_parent / "preview",
            ).returncode,
            1,
        )
        self.assertEqual(
            self.call(
                "deploy-promote",
                self.root,
                "site",
                "--source",
                build_dir,
                "--digest",
                digest,
                "--prod-dir",
                link_parent / "prod",
            ).returncode,
            1,
        )

        # Recorded preview targetDir passing through symlink-parent is also rejected on promote and --check-local
        write_site(real_parent / "recorded-preview", "Hardened")
        symlink_recorded = json.loads(json.dumps(valid_record))
        symlink_recorded["preview"]["targetDir"] = str(link_parent / "recorded-preview")
        record_file.write_text(json.dumps(symlink_recorded), encoding="utf-8")
        self.assertEqual(
            self.call(
                "deploy-promote",
                self.root,
                "site",
                "--source",
                build_dir,
                "--digest",
                digest,
                "--prod-dir",
                prod_dir,
            ).returncode,
            1,
        )
        st_link = self.call("deploy-status", self.root, "site", "--check-local", "--json")
        self.assertEqual(st_link.returncode, 1)
        self.assertEqual(json.loads(st_link.stdout)["preview"]["localStatus"], "invalid")


if __name__ == "__main__":
    unittest.main()
