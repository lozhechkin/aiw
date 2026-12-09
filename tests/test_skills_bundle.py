import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "aiworkspace.py"


class PortableSkillsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.temp / "state"))

    def call(self, *args):
        return subprocess.run(
            [sys.executable, str(CLI), *map(str, args)],
            capture_output=True, text=True, env=self.env,
        )

    def _make_synthetic_skill(self, root_dir, version_note="v1"):
        skill_dir = root_dir / "synthetic-handoff-skill"
        (skill_dir / "references").mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            "# Synthetic Handoff Skill\n\n"
            f"Version: {version_note}\n"
            "See `references/checklist.txt` for the verification phrase.\n",
            encoding="utf-8",
        )
        (skill_dir / "references" / "checklist.txt").write_text(
            f"SYNTHETIC-PHRASE-{version_note}-9C42\n",
            encoding="utf-8",
        )
        return skill_dir

    def test_existing_unmanaged_output_is_preserved(self):
        skill = self._make_synthetic_skill(self.temp / "source")
        output = self.temp / "output"
        output.mkdir()
        note = output / "notes.txt"
        note.write_text("work")
        result = self.call("skills-bundle", "--skill-dir", skill, "--output", output)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(note.read_text(), "work")
        self.assertEqual(list(output.iterdir()), [note])

    def test_dev15_dev16_dev17_bundle_install_update_and_markdown_mirror(self):
        src_root = self.temp / "src-skills"
        skill_dir = self._make_synthetic_skill(src_root, "v1")
        bundle_a = self.temp / "bundle-a"
        bundle_b = self.temp / "bundle-b"
        rev1 = "a" * 40

        # DEV-15: Two builds from the same revision have matching digests and exact file SHA-256 map
        res_a = self.call("skills-bundle", "--skill-dir", skill_dir, "--output", bundle_a, "--revision", rev1, "--json")
        res_b = self.call("skills-bundle", "--skill-dir", skill_dir, "--output", bundle_b, "--revision", rev1, "--json")
        self.assertEqual(res_a.returncode, 0, res_a.stderr)
        self.assertEqual(res_b.returncode, 0, res_b.stderr)
        man_a = json.loads(res_a.stdout)
        man_b = json.loads(res_b.stdout)
        self.assertEqual(man_a["bundleDigest"], man_b["bundleDigest"])
        self.assertEqual((bundle_a / "manifest.json").read_bytes(), (bundle_b / "manifest.json").read_bytes())
        self.assertEqual(
            sorted(man_a["files"]),
            ["synthetic-handoff-skill/SKILL.md", "synthetic-handoff-skill/references/checklist.txt"],
        )

        # DEV-16: Dry-run preview, first install, idempotent repeat (writes nothing)
        install_target = self.temp / "installed-skills"
        dry = self.call("skills-install", bundle_a, install_target, "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        dry_data = json.loads(dry.stdout)
        self.assertFalse(dry_data["updated"])
        self.assertEqual(len(dry_data["installed"]), 2)
        self.assertFalse(install_target.exists())

        inst1 = self.call("skills-install", bundle_a, install_target, "--json")
        self.assertEqual(inst1.returncode, 0, inst1.stderr)
        inst1_data = json.loads(inst1.stdout)
        self.assertTrue(inst1_data["updated"])
        self.assertEqual(len(inst1_data["writtenFiles"]), 2)

        installed_skill = install_target / "synthetic-handoff-skill" / "SKILL.md"
        installed_aux = install_target / "synthetic-handoff-skill" / "references" / "checklist.txt"
        state_file = install_target / ".aiwa-skills-state.json"
        mtimes_before = (installed_skill.stat().st_mtime_ns, installed_aux.stat().st_mtime_ns, state_file.stat().st_mtime_ns)

        inst2 = self.call("skills-install", bundle_a, install_target, "--json")
        self.assertEqual(inst2.returncode, 0, inst2.stderr)
        inst2_data = json.loads(inst2.stdout)
        self.assertFalse(inst2_data["updated"])
        self.assertEqual(inst2_data["writtenFiles"], [])
        self.assertEqual(
            (installed_skill.stat().st_mtime_ns, installed_aux.stat().st_mtime_ns, state_file.stat().st_mtime_ns),
            mtimes_before,
        )

        # Checksum mismatch in bundle is rejected BEFORE changing any installed file
        (bundle_b / "files" / "synthetic-handoff-skill" / "SKILL.md").write_text("CORRUPTED\n", encoding="utf-8")
        bad_inst = self.call("skills-install", bundle_b, install_target)
        self.assertEqual(bad_inst.returncode, 1)
        self.assertIn("Checksum mismatch", bad_inst.stderr)
        self.assertIn("Version: v1", installed_skill.read_text(encoding="utf-8"))

        # User modifies installed SKILL.md locally; update to v2 preserves user-modified file and updates untouched aux file
        user_edit = "# User customized SKILL.md\nKeep my local rule.\n"
        installed_skill.write_text(user_edit, encoding="utf-8")

        self._make_synthetic_skill(src_root, "v2")
        bundle_v2 = self.temp / "bundle-v2"
        rev2 = "b" * 40
        self.assertEqual(
            self.call("skills-bundle", "--skill-dir", skill_dir, "--output", bundle_v2, "--revision", rev2).returncode,
            0,
        )
        upd_preview = json.loads(self.call("skills-install", bundle_v2, install_target, "--dry-run", "--json").stdout)
        self.assertEqual(upd_preview["updatedFiles"], ["synthetic-handoff-skill/references/checklist.txt"])
        self.assertEqual([p["path"] for p in upd_preview["preserved"]], ["synthetic-handoff-skill/SKILL.md"])

        upd_apply = json.loads(self.call("skills-install", bundle_v2, install_target, "--json").stdout)
        self.assertTrue(upd_apply["updated"])
        self.assertEqual(upd_apply["writtenFiles"], ["synthetic-handoff-skill/references/checklist.txt"])
        self.assertEqual([p["path"] for p in upd_apply["preserved"]], ["synthetic-handoff-skill/SKILL.md"])
        self.assertEqual(installed_skill.read_text(encoding="utf-8"), user_edit)
        self.assertEqual(installed_aux.read_text(encoding="utf-8"), "SYNTHETIC-PHRASE-v2-9C42\n")

        # DEV-17: Single-file Markdown mirror identifies exact revision, skills, resources, and synthetic phrase deterministically
        mirror_dir = self.temp / "mirror-dir"
        mirror_dir.mkdir()
        mirror_file = mirror_dir / "SKILLS-MIRROR.md"
        m1 = self.call("skills-mirror", bundle_v2, "--output", mirror_file)
        self.assertEqual(m1.returncode, 0, m1.stderr)
        m2 = self.call("skills-mirror", bundle_v2)
        self.assertEqual(m2.returncode, 0, m2.stderr)
        self.assertEqual(m1.stdout, m2.stdout)
        mirror_text = mirror_file.read_text(encoding="utf-8")
        self.assertEqual(mirror_text, m1.stdout)
        self.assertIn(rev2, mirror_text)
        self.assertIn("synthetic-handoff-skill/SKILL.md", mirror_text)
        self.assertIn("synthetic-handoff-skill/references/checklist.txt", mirror_text)
        self.assertIn("SYNTHETIC-PHRASE-v2-9C42", mirror_text)
        bundle_v2_manifest = json.loads((bundle_v2 / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn(bundle_v2_manifest["bundleDigest"], mirror_text)
        self.assertIn(
            bundle_v2_manifest["files"]["synthetic-handoff-skill/references/checklist.txt"]["sha256"],
            mirror_text,
        )

    def test_manifest_skills_consistency_install_state_and_output_guards(self):
        src_root = self.temp / "src-guards"
        skill_dir = self._make_synthetic_skill(src_root, "v1")
        bundle = self.temp / "bundle"
        self.assertEqual(
            self.call("skills-bundle", "--skill-dir", skill_dir, "--output", bundle, "--revision", "r1").returncode,
            0,
        )

        # Omitting a resource from manifest["skills"] while keeping manifest["files"] intact must be rejected
        manifest_file = bundle / "manifest.json"
        original_manifest_bytes = manifest_file.read_bytes()
        tampered = json.loads(original_manifest_bytes.decode("utf-8"))
        tampered["skills"][0]["files"] = ["synthetic-handoff-skill/SKILL.md"]
        manifest_file.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")

        bad_mirror = self.call("skills-mirror", bundle)
        self.assertEqual(bad_mirror.returncode, 1)
        self.assertIn("skills list does not match files map", bad_mirror.stderr)

        bad_install = self.call("skills-install", bundle, self.temp / "unused-target")
        self.assertEqual(bad_install.returncode, 1)
        self.assertIn("skills list does not match files map", bad_install.stderr)

        # Restore valid manifest
        manifest_file.write_bytes(original_manifest_bytes)

        # Symlinked parent directory for install target is rejected
        real_parent = self.temp / "real-parent"
        real_parent.mkdir()
        sym_parent = self.temp / "sym-parent"
        sym_parent.symlink_to(real_parent)
        sym_res = self.call("skills-install", bundle, sym_parent / "skills")
        self.assertEqual(sym_res.returncode, 1)
        self.assertIn("symlink", sym_res.stderr.lower())

        # Non-directory intermediate path in target is rejected even during --dry-run
        blocked_target = self.temp / "blocked-target"
        blocked_target.mkdir()
        (blocked_target / "synthetic-handoff-skill").write_text("blocking file\n", encoding="utf-8")
        dry_blocked = self.call("skills-install", bundle, blocked_target, "--dry-run")
        self.assertEqual(dry_blocked.returncode, 1)
        self.assertIn("not a directory", dry_blocked.stderr)

        # A new nested destination should still support preview without creating parents.
        nested = self.temp / "new-parent" / "new-child" / "installed"
        nested_preview = self.call("skills-install", bundle, nested, "--dry-run")
        self.assertEqual(nested_preview.returncode, 0, nested_preview.stderr)
        self.assertFalse((self.temp / "new-parent").exists())

        # Corrupted .aiwa-skills-state.json is rejected cleanly
        clean_target = self.temp / "clean-target"
        self.assertEqual(self.call("skills-install", bundle, clean_target).returncode, 0)
        (clean_target / ".aiwa-skills-state.json").write_text(
            json.dumps({
                "schemaVersion": 1,
                "revision": "r1",
                "bundleDigest": "a" * 64,
                "installedFiles": {"synthetic-handoff-skill/SKILL.md": "not-a-sha256"},
            }),
            encoding="utf-8",
        )
        bad_state = self.call("skills-install", bundle, clean_target)
        self.assertEqual(bad_state.returncode, 1)
        self.assertIn("Unsupported install state format", bad_state.stderr)

        # skills-mirror --output rejects directory and symlink targets
        existing_dir = self.temp / "mirror-as-dir"
        existing_dir.mkdir()
        dir_mirror = self.call("skills-mirror", bundle, "--output", existing_dir)
        self.assertEqual(dir_mirror.returncode, 1)
        self.assertIn("regular file", dir_mirror.stderr)

        real_mirror = self.temp / "real-mirror.md"
        self.assertEqual(self.call("skills-mirror", bundle, "--output", real_mirror).returncode, 0)
        sym_mirror = self.temp / "sym-mirror.md"
        sym_mirror.symlink_to(real_mirror)
        sym_out = self.call("skills-mirror", bundle, "--output", sym_mirror)
        self.assertEqual(sym_out.returncode, 1)
        self.assertIn("symlink", sym_out.stderr.lower())


if __name__ == "__main__":
    unittest.main()
