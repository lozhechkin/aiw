import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiwa import deploy

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


def write_site(root_dir, title):
    root_dir.mkdir(parents=True, exist_ok=True)
    (root_dir / "index.html").write_text(f"<!doctype html><title>{title}</title>\n", encoding="utf-8")


class DeployVisibilityTests(unittest.TestCase):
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

    def test_deploy_status_in_summary_doctor_and_report(self):
        self.assertEqual(self.call("setup", self.root, "site").returncode, 0)

        # Without DEPLOY.json, configured=False and text summary has no deploy tag
        s0 = json.loads(self.call("summary", self.root, "--json").stdout)
        self.assertFalse(s0["projects"][0]["deploy"]["configured"])
        self.assertNotIn("deploy=", self.call("summary", self.root).stdout)

        build_dir = self.temp / "dist"
        preview_dir = self.temp / "preview-out"
        prod_dir = self.temp / "prod-out"
        write_site(build_dir, "V1")
        digest_v1 = deploy.build_manifest(build_dir)["buildDigest"]

        # Preview with local dir + unverified URL
        prev = self.call(
            "deploy-preview", self.root, "site",
            "--source", build_dir,
            "--preview-dir", preview_dir,
            "--preview-url", "https://preview.example.com/site",
            "--date", "2026-12-09",
        )
        self.assertEqual(prev.returncode, 0, prev.stderr)

        s1 = json.loads(self.call("summary", self.root, "--json").stdout)["projects"][0]["deploy"]
        self.assertTrue(s1["configured"])
        self.assertEqual(s1["preview"]["localStatus"], "verified")
        self.assertFalse(s1["preview"]["urlVerified"])
        self.assertIsNone(s1["production"])
        self.assertFalse(s1["inSync"])
        self.assertIn(f"deploy=preview-only:{digest_v1[:12]}", self.call("summary", self.root).stdout)

        doc1 = self.call("doctor", "--root", self.root)
        self.assertEqual(doc1.returncode, 0, doc1.stderr)
        self.assertIn(f"Deploy preview (site): {digest_v1[:12]} (local=verified, urlVerified=False)", doc1.stdout)

        rep1 = json.loads(self.call("report", self.root, "--date", "2026-12-09", "--json").stdout)
        self.assertTrue(any("local preview deploy verified" in line for line in rep1["verified"]))
        self.assertTrue(any("was not fetched/verified" in line for line in rep1["unverified"]))
        self.assertTrue(any("not yet promoted to production" in line for line in rep1["unverified"]))

        # Promote to production -> inSync=True
        promo = self.call(
            "deploy-promote", self.root, "site",
            "--source", build_dir,
            "--digest", digest_v1,
            "--prod-dir", prod_dir,
            "--date", "2026-12-09",
        )
        self.assertEqual(promo.returncode, 0, promo.stderr)
        s2 = json.loads(self.call("summary", self.root, "--json").stdout)["projects"][0]["deploy"]
        self.assertTrue(s2["inSync"])
        self.assertEqual(s2["production"]["localStatus"], "verified")
        self.assertIn(f"deploy=prod:{digest_v1[:12]}", self.call("summary", self.root).stdout)

        rep2 = json.loads(self.call("report", self.root, "--date", "2026-12-09", "--json").stdout)
        self.assertTrue(any("preview and production digests match" in line for line in rep2["verified"]))
        self.assertEqual(self.call("doctor", "--root", self.root).returncode, 0)

        # Drifted local production directory is flagged by summary, doctor (exit 1), and report
        (prod_dir / "index.html").write_text("<!doctype html><title>Tampered</title>\n", encoding="utf-8")
        s3 = json.loads(self.call("summary", self.root, "--json").stdout)["projects"][0]["deploy"]
        self.assertEqual(s3["production"]["localStatus"], "drifted")
        self.assertFalse(s3["inSync"])
        self.assertTrue(s3["recordedDigestsMatch"])
        self.assertIn("deploy=drifted", self.call("summary", self.root).stdout)

        doc3 = self.call("doctor", "--root", self.root)
        self.assertEqual(doc3.returncode, 1)
        self.assertIn("production deploy target is drifted", doc3.stderr)

        rep3 = json.loads(self.call("report", self.root, "--date", "2026-12-09", "--json").stdout)
        self.assertTrue(any("local production deploy target failed verification (drifted)" in line for line in rep3["unverified"]))

        self.assertFalse(any("preview and production digests match" in line for line in rep3["verified"]))
        self.assertTrue(any("current preview-production parity" in line for line in rep3["unverified"]))

        # Restore prod_dir and test interrupted pendingHandoff visibility
        write_site(prod_dir, "V1")
        record_file = self.root / "10 Projects" / "site" / "DEPLOY.json"
        record = json.loads(record_file.read_text(encoding="utf-8"))
        handoff_digest = hashlib.sha256(b"prior").hexdigest()
        record["pendingHandoff"] = {"stage": "production", "previousHandoffDigest": handoff_digest}
        record_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

        self.assertIn("deploy=recovery-pending(production)", self.call("summary", self.root).stdout)
        doc4 = self.call("doctor", "--root", self.root)
        self.assertEqual(doc4.returncode, 1)
        self.assertIn("pending recovery", doc4.stderr)
        rep4 = json.loads(self.call("report", self.root, "--date", "2026-12-09", "--json").stdout)
        self.assertTrue(any("interrupted production deploy handoff pending recovery" in line for line in rep4["unverified"]))


if __name__ == "__main__":
    unittest.main()
