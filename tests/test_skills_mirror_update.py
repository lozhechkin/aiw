import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiwa import skills_bundle
from aiwa import skills_mirror

AIW_CLI = ROOT / "aiworkspace.py"
MIRROR_CLI = ROOT / "aiwa" / "skills_mirror.py"

REV_A = "synthetic-rev-a-1111111111111111111111111111111111111111"
REV_B = "synthetic-rev-b-2222222222222222222222222222222222222222"


def write_synthetic_skill(base_dir: Path, variant: str) -> Path:
    """Create the deterministic synthetic skill tree for revision A or B."""
    if variant not in ("A", "B"):
        raise ValueError(f"Unsupported synthetic variant: {variant}")
    skill_dir = base_dir / "synthetic-mirror-skill"
    (skill_dir / "references").mkdir(parents=True, exist_ok=True)
    # SKILL.md stays identical between A and B so its immutable part can be reused.
    (skill_dir / "SKILL.md").write_text(
        "# Synthetic Mirror Skill\n\n"
        "Verify versioned skills mirror updates and reader recovery offline.\n"
        "Consult `references/checklist.md` for the active synthetic revision marker.\n",
        encoding="utf-8",
        newline="\n",
    )
    # references/checklist.md changes between A and B and exercises nested code fences.
    marker = "SYNTHETIC-MIRROR-REV-A-7F01" if variant == "A" else "SYNTHETIC-MIRROR-REV-B-9D42"
    step_note = (
        "Initial baseline checklist for synthetic revision A."
        if variant == "A"
        else "Updated checklist for synthetic revision B with one changed resource."
    )
    (skill_dir / "references" / "checklist.md").write_text(
        f"# Mirror Verification Checklist ({variant})\n\n"
        f"{step_note}\n\n"
        "```text\n"
        f"{marker}\n"
        "```\n",
        encoding="utf-8",
        newline="\n",
    )
    return skill_dir


class SkillsMirrorUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.env = dict(os.environ, AIWORKSPACE_STATE_HOME=str(self.temp / "state"))

    def run_aiw(self, *args):
        return subprocess.run(
            [sys.executable, str(AIW_CLI), *map(str, args)],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def run_mirror(self, *args):
        env = dict(self.env)
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        return subprocess.run(
            [sys.executable, "-m", "aiwa.skills_mirror", *map(str, args)],
            capture_output=True,
            text=True,
            env=env,
        )

    def _build_ab_bundles(self):
        skill_a = write_synthetic_skill(self.temp / "src-a", "A")
        skill_b = write_synthetic_skill(self.temp / "src-b", "B")
        bundle_a = self.temp / "bundle-a"
        bundle_b = self.temp / "bundle-b"

        res_a = self.run_aiw("skills-bundle", "--skill-dir", skill_a, "--output", bundle_a, "--revision", REV_A, "--json")
        res_b = self.run_aiw("skills-bundle", "--skill-dir", skill_b, "--output", bundle_b, "--revision", REV_B, "--json")
        self.assertEqual(res_a.returncode, 0, res_a.stderr)
        self.assertEqual(res_b.returncode, 0, res_b.stderr)
        return bundle_a, json.loads(res_a.stdout), bundle_b, json.loads(res_b.stdout)

    def test_publish_a_update_b_part_reuse_readback_order_and_zero_write_repeat(self):
        bundle_a, man_a, bundle_b, man_b = self._build_ab_bundles()
        fixture = self.temp / "mirror-ab"

        # 1. Publish synthetic revision A
        pub_a = self.run_mirror("publish", bundle_a, fixture, "--json")
        self.assertEqual(pub_a.returncode, 0, pub_a.stderr)
        pub_a_data = json.loads(pub_a.stdout)
        self.assertTrue(pub_a_data["updated"])
        self.assertEqual(pub_a_data["revision"], REV_A)
        self.assertEqual(pub_a_data["bundleDigest"], man_a["bundleDigest"])
        self.assertEqual(pub_a_data["partWrites"], 2)
        self.assertEqual(pub_a_data["indexWrites"], 1)
        self.assertEqual(pub_a_data["publisherWrites"], 3)
        self.assertEqual(pub_a_data["cumulativeAdapterWrites"], 3)

        # Independently read back A (JSON metadata + rendered single-file mirror)
        read_a_json = self.run_mirror("read", fixture, "--json")
        self.assertEqual(read_a_json.returncode, 0, read_a_json.stderr)
        snap_a = json.loads(read_a_json.stdout)
        self.assertTrue(snap_a["verified"])
        self.assertTrue(snap_a["canonicalIndex"])
        self.assertEqual(snap_a["writesObserved"], 0)
        self.assertEqual(snap_a["cumulativeAdapterWrites"], 3)
        self.assertEqual(snap_a["revision"], REV_A)
        self.assertEqual(snap_a["bundleDigest"], man_a["bundleDigest"])
        for rel, fmeta in man_a["files"].items():
            self.assertEqual(snap_a["files"][rel]["sha256"], fmeta["sha256"])
            self.assertEqual(snap_a["files"][rel]["bytes"], fmeta["bytes"])
            expected_text = (bundle_a / "files" / rel).read_text(encoding="utf-8")
            self.assertEqual(snap_a["files"][rel]["text"], expected_text)
        self.assertIn("SYNTHETIC-MIRROR-REV-A-7F01", snap_a["files"]["synthetic-mirror-skill/references/checklist.md"]["text"])

        read_a_md = self.run_mirror("read", fixture)
        direct_a_md = self.run_aiw("skills-mirror", bundle_a)
        self.assertEqual(read_a_md.returncode, 0, read_a_md.stderr)
        self.assertEqual(read_a_md.stdout, direct_a_md.stdout)

        # 2. Update to revision B via instrumented adapter to prove B is read back BEFORE index switch
        events = []

        class InstrumentedAdapter(skills_mirror.OfflineDocumentAdapter):
            def get_document(self, doc_id):
                res = super().get_document(doc_id)
                events.append(("get", doc_id, res["revision"] if res else None))
                return res

            def read_document(self, doc_id):
                res = super().read_document(doc_id)
                events.append(("read", doc_id, res["revision"]))
                return res

            def write_document(self, doc_id, text, required_revision=None):
                events.append(("write", doc_id, required_revision))
                return super().write_document(doc_id, text, required_revision=required_revision)

        adapter = InstrumentedAdapter(fixture)
        upd_b = skills_mirror.publish_skills_mirror(bundle_b, adapter)
        self.assertTrue(upd_b["updated"])
        self.assertEqual(upd_b["revision"], REV_B)
        self.assertEqual(upd_b["bundleDigest"], man_b["bundleDigest"])
        self.assertEqual(upd_b["reusedParts"], ["synthetic-mirror-skill/SKILL.md"])
        self.assertEqual(upd_b["createdParts"], ["synthetic-mirror-skill/references/checklist.md"])
        self.assertEqual(upd_b["partWrites"], 1)
        self.assertEqual(upd_b["indexWrites"], 1)
        self.assertEqual(upd_b["publisherWrites"], 2)
        self.assertEqual(upd_b["cumulativeAdapterWrites"], 5)
        self.assertEqual(upd_b["observedIndexRevision"], snap_a["indexDocumentRevision"])

        # Verify event order: initial index get -> write new B part -> read back both B parts -> write index with observed revision
        changed_part_id = skills_mirror.compute_part_doc_id(
            "synthetic-mirror-skill/references/checklist.md",
            man_b["files"]["synthetic-mirror-skill/references/checklist.md"]["sha256"],
        )
        unchanged_part_id = skills_mirror.compute_part_doc_id(
            "synthetic-mirror-skill/SKILL.md",
            man_b["files"]["synthetic-mirror-skill/SKILL.md"]["sha256"],
        )
        idx_write_pos = events.index(("write", "skills-mirror-index", snap_a["indexDocumentRevision"]))
        part_write_pos = events.index(("write", changed_part_id, None))
        readback_changed_pos = next(
            i for i, ev in enumerate(events) if i > part_write_pos and ev[0] == "read" and ev[1] == changed_part_id
        )
        readback_unchanged_pos = next(
            i for i, ev in enumerate(events) if i > part_write_pos and ev[0] == "read" and ev[1] == unchanged_part_id
        )
        self.assertLess(part_write_pos, readback_changed_pos)
        self.assertLess(readback_changed_pos, idx_write_pos)
        self.assertLess(readback_unchanged_pos, idx_write_pos)

        # Consumer following the index sees complete version B
        snap_b = json.loads(self.run_mirror("read", fixture, "--json").stdout)
        self.assertEqual(snap_b["revision"], REV_B)
        self.assertEqual(snap_b["bundleDigest"], man_b["bundleDigest"])
        self.assertEqual(snap_b["writesObserved"], 0)
        self.assertIn("SYNTHETIC-MIRROR-REV-B-9D42", snap_b["files"]["synthetic-mirror-skill/references/checklist.md"]["text"])

        # Second delivery of B produces zero writes and leaves files untouched
        state_mtime = (fixture / "state.json").stat().st_mtime_ns
        repeat_b = self.run_mirror("publish", bundle_b, fixture, "--json")
        self.assertEqual(repeat_b.returncode, 0, repeat_b.stderr)
        repeat_data = json.loads(repeat_b.stdout)
        self.assertFalse(repeat_data["updated"])
        self.assertEqual(repeat_data["partWrites"], 0)
        self.assertEqual(repeat_data["indexWrites"], 0)
        self.assertEqual(repeat_data["publisherWrites"], 0)
        self.assertEqual(repeat_data["adapterWritesDelta"], 0)
        self.assertEqual(repeat_data["cumulativeAdapterWrites"], 5)
        self.assertEqual((fixture / "state.json").stat().st_mtime_ns, state_mtime)

    def test_interrupt_before_index_switch_keeps_a_readable_and_resumes_without_duplicate_parts(self):
        bundle_a, man_a, bundle_b, man_b = self._build_ab_bundles()
        fixture = self.temp / "mirror-interrupt"

        self.assertEqual(self.run_mirror("publish", bundle_a, fixture, "--json").returncode, 0)

        # Interrupt update to B before index switch
        interrupted = self.run_mirror("publish", bundle_b, fixture, "--interrupt-before-index-switch", "--json")
        self.assertEqual(interrupted.returncode, 1)
        int_data = json.loads(interrupted.stdout)
        self.assertEqual(int_data["status"], "interrupted_before_index_switch")
        self.assertFalse(int_data["updated"])
        self.assertEqual(int_data["partWrites"], 1)
        self.assertEqual(int_data["indexWrites"], 0)
        self.assertEqual(int_data["cumulativeAdapterWrites"], 4)

        status_mid = json.loads(self.run_mirror("status", fixture, "--json").stdout)
        self.assertEqual(status_mid["partDocumentCount"], 3)

        # Confirm A remains readable and complete
        read_during = json.loads(self.run_mirror("read", fixture, "--json").stdout)
        self.assertTrue(read_during["verified"])
        self.assertEqual(read_during["revision"], REV_A)
        self.assertEqual(read_during["bundleDigest"], man_a["bundleDigest"])
        self.assertEqual(read_during["writesObserved"], 0)
        self.assertIn(
            "SYNTHETIC-MIRROR-REV-A-7F01",
            read_during["files"]["synthetic-mirror-skill/references/checklist.md"]["text"],
        )

        # Resume update to B: zero new part writes, no duplicate parts, switches index cleanly
        resumed = self.run_mirror("publish", bundle_b, fixture, "--json")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        res_data = json.loads(resumed.stdout)
        self.assertTrue(res_data["updated"])
        self.assertEqual(res_data["createdParts"], [])
        self.assertEqual(
            res_data["reusedParts"],
            ["synthetic-mirror-skill/SKILL.md", "synthetic-mirror-skill/references/checklist.md"],
        )
        self.assertEqual(res_data["partWrites"], 0)
        self.assertEqual(res_data["indexWrites"], 1)
        self.assertEqual(res_data["publisherWrites"], 1)
        self.assertEqual(res_data["cumulativeAdapterWrites"], 5)

        status_after = json.loads(self.run_mirror("status", fixture, "--json").stdout)
        self.assertEqual(status_after["partDocumentCount"], 3)
        self.assertEqual(status_after["partDocumentIds"], status_mid["partDocumentIds"])

        read_after = json.loads(self.run_mirror("read", fixture, "--json").stdout)
        self.assertEqual(read_after["revision"], REV_B)
        self.assertEqual(read_after["bundleDigest"], man_b["bundleDigest"])

    def test_concurrent_index_edit_preserved_reports_conflict_and_keeps_previous_version_reachable(self):
        bundle_a, man_a, bundle_b, man_b = self._build_ab_bundles()
        fixture = self.temp / "mirror-conflict"

        pub_a = json.loads(self.run_mirror("publish", bundle_a, fixture, "--json").stdout)
        rev_a_doc = pub_a["indexDocumentRevision"]

        note = "Editorial hold: keep synthetic revision A pinned during audit."
        conflict = self.run_mirror(
            "publish",
            bundle_b,
            fixture,
            "--simulate-concurrent-index-edit",
            note,
            "--json",
        )
        self.assertEqual(conflict.returncode, 1)
        self.assertIn("revision changed", conflict.stderr)
        conf_data = json.loads(conflict.stdout)
        self.assertEqual(conf_data["status"], "revision_conflict")
        self.assertEqual(conf_data["expectedRevision"], rev_a_doc)
        self.assertNotEqual(conf_data["actualRevision"], rev_a_doc)
        self.assertEqual(conf_data["indexWrites"], 0)
        self.assertEqual(conf_data["publisherWrites"], 1)
        self.assertEqual(conf_data["simulatedConcurrentWrites"], 1)
        self.assertEqual(conf_data["adapterWritesDelta"], 2)
        self.assertEqual(conf_data["cumulativeAdapterWrites"], 5)

        # Edit is preserved AND previous complete version A remains reachable via the index
        read_after_conflict = self.run_mirror("read", fixture, "--json")
        self.assertEqual(read_after_conflict.returncode, 0, read_after_conflict.stderr)
        snap = json.loads(read_after_conflict.stdout)
        self.assertTrue(snap["verified"])
        self.assertFalse(snap["canonicalIndex"])
        self.assertIn(note, snap["indexText"])
        self.assertEqual(snap["revision"], REV_A)
        self.assertEqual(snap["bundleDigest"], man_a["bundleDigest"])
        self.assertEqual(snap["writesObserved"], 0)
        self.assertIn(
            "SYNTHETIC-MIRROR-REV-A-7F01",
            snap["files"]["synthetic-mirror-skill/references/checklist.md"]["text"],
        )

        # Subsequent unguarded publish ALSO refuses to overwrite the manual edit (zero writes)
        retry_unguarded = self.run_mirror("publish", bundle_b, fixture, "--json")
        self.assertEqual(retry_unguarded.returncode, 1)
        retry_data = json.loads(retry_unguarded.stdout)
        self.assertEqual(retry_data["status"], "revision_conflict")
        self.assertEqual(retry_data["adapterWritesDelta"], 0)
        self.assertEqual(retry_data["cumulativeAdapterWrites"], 5)

        # Explicit --expected-index-revision after reviewing the edit switches cleanly with 0 part writes
        explicit = self.run_mirror(
            "publish",
            bundle_b,
            fixture,
            "--expected-index-revision",
            conf_data["actualRevision"],
            "--json",
        )
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        exp_data = json.loads(explicit.stdout)
        self.assertTrue(exp_data["updated"])
        self.assertEqual(exp_data["partWrites"], 0)
        self.assertEqual(exp_data["indexWrites"], 1)
        self.assertEqual(exp_data["revision"], REV_B)
        self.assertEqual(exp_data["bundleDigest"], man_b["bundleDigest"])

    def test_lossless_binary_crlf_fences_and_fixture_safety_guards(self):
        # Skill with binary file, CRLF file, no-newline file, multi-newline file, and 4-backtick markdown
        skill_dir = self.temp / "edge-skill" / "edge-case-skill"
        (skill_dir / "assets").mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "# Edge Skill\n\n````markdown\nNested fence example\n````\n\n\n",
            encoding="utf-8",
            newline="",
        )
        raw_bin = b"\x89PNG\r\n\x1a\n\x00\xff\x00AIWA"
        (skill_dir / "assets" / "logo.bin").write_bytes(raw_bin)
        (skill_dir / "assets" / "crlf.txt").write_bytes(b"line1\r\nline2\r\n")
        (skill_dir / "assets" / "no-newline.txt").write_bytes(b"exact-no-lf")
        (skill_dir / "assets" / "empty.txt").write_bytes(b"")
        (skill_dir / "assets" / "blank-lines.txt").write_bytes(b"\n\n")

        bundle_dir = self.temp / "edge-bundle"
        self.assertEqual(
            self.run_aiw("skills-bundle", "--skill-dir", skill_dir, "--output", bundle_dir, "--revision", "edge-v1").returncode,
            0,
        )

        # Read/status on non-existent fixture must not create directories
        missing_fixture = self.temp / "does-not-exist"
        st_missing = self.run_mirror("status", missing_fixture, "--json")
        self.assertEqual(st_missing.returncode, 0, st_missing.stderr)
        self.assertEqual(json.loads(st_missing.stdout)["writeCount"], 0)
        self.assertFalse(missing_fixture.exists())
        rd_missing = self.run_mirror("read", missing_fixture)
        self.assertEqual(rd_missing.returncode, 1)
        self.assertFalse(missing_fixture.exists())

        # Unmanaged directory entries are preserved untouched
        unmanaged = self.temp / "unmanaged-fixture"
        unmanaged.mkdir()
        (unmanaged / "notes.txt").write_text("keep me\n", encoding="utf-8")
        bad_pub = self.run_mirror("publish", bundle_dir, unmanaged)
        self.assertEqual(bad_pub.returncode, 1)
        self.assertIn("unmanaged entries", bad_pub.stderr)
        self.assertEqual((unmanaged / "notes.txt").read_text(encoding="utf-8"), "keep me\n")

        # Overlapping bundle and fixture directories are rejected before writing
        overlap_pub = self.run_mirror("publish", bundle_dir, bundle_dir / "nested-fixture")
        self.assertEqual(overlap_pub.returncode, 1)
        self.assertIn("overlap", overlap_pub.stderr)
        self.assertFalse((bundle_dir / "nested-fixture").exists())

        # Publish and verify exact byte-level round-trip for every edge file
        fixture = self.temp / "edge-fixture"
        self.assertEqual(self.run_mirror("publish", bundle_dir, fixture).returncode, 0)
        adapter = skills_mirror.OfflineDocumentAdapter(fixture)
        snap = skills_mirror.read_skills_mirror(adapter)
        self.assertEqual(
            snap["files"]["edge-case-skill/SKILL.md"]["text"],
            "# Edge Skill\n\n````markdown\nNested fence example\n````\n\n\n",
        )
        self.assertEqual(snap["files"]["edge-case-skill/assets/crlf.txt"]["text"], "line1\r\nline2\r\n")
        self.assertEqual(snap["files"]["edge-case-skill/assets/no-newline.txt"]["text"], "exact-no-lf")
        self.assertEqual(snap["files"]["edge-case-skill/assets/empty.txt"]["text"], "")
        self.assertEqual(snap["files"]["edge-case-skill/assets/blank-lines.txt"]["text"], "\n\n")
        self.assertIsNone(snap["files"]["edge-case-skill/assets/logo.bin"]["text"])
        import base64
        self.assertEqual(
            base64.b64decode(snap["files"]["edge-case-skill/assets/logo.bin"]["contentBase64"]),
            raw_bin,
        )

        # Direct single-file mirror matches reconstructed renderedMirror byte-for-byte
        _, expected_mirror = skills_bundle.render_skills_mirror(bundle_dir)
        self.assertEqual(snap["renderedMirror"], expected_mirror)

        # Failure while persisting state.json rolls back the staged document so the fixture stays readable
        original_atomic_write = skills_mirror._atomic_write_utf8

        def fail_on_state(target_path, content):
            if Path(target_path).name == "state.json":
                raise OSError("simulated state.json write failure")
            return original_atomic_write(target_path, content)

        with unittest.mock.patch.object(skills_mirror, "_atomic_write_utf8", side_effect=fail_on_state):
            with self.assertRaisesRegex(OSError, "simulated state.json write failure"):
                adapter.write_document("part-transient", "# Transient\n", required_revision=None)
            with self.assertRaisesRegex(OSError, "simulated state.json write failure"):
                adapter.write_document(
                    "skills-mirror-index",
                    "# Replaced\n",
                    required_revision=snap["indexDocumentRevision"],
                )
        self.assertFalse((fixture / "documents" / "part-transient.md").exists())
        recovered = skills_mirror.read_skills_mirror(adapter)
        self.assertEqual(recovered["bundleDigest"], snap["bundleDigest"])
        self.assertEqual(recovered["indexDocumentRevision"], snap["indexDocumentRevision"])

        # Tampering with a stored part file on disk is caught by integrity verification
        part_id = snap["files"]["edge-case-skill/assets/no-newline.txt"]["partId"]
        part_path = fixture / "documents" / f"{part_id}.md"
        part_path.write_text(part_path.read_text(encoding="utf-8") + "tamper\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "integrity check"):
            skills_mirror.read_skills_mirror(adapter)

    def test_concurrent_adapter_writers_and_interrupted_state_commit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        fixture = self.temp / "transactional"
        adapter = skills_mirror.OfflineDocumentAdapter(fixture)
        original = adapter.write_document("index", "A")
        barrier = Barrier(2)
        def update(text):
            other = skills_mirror.OfflineDocumentAdapter(fixture)
            barrier.wait(timeout=5)
            try:
                other.write_document("index", text, required_revision=original["revision"])
            except skills_mirror.RevisionConflictError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(update, ["B", "C"])), [False, True])
        before = adapter.read_document("index")
        # A fresh adapter must recover the old revision after process interruption.
        script = """import os, sys
from aiwa import skills_mirror as sm
from pathlib import Path
adapter = sm.OfflineDocumentAdapter(Path(sys.argv[1]))
atomic = sm._atomic_write_utf8
def stop_before_state(path, text):
    if path.name == "state.json":
        os._exit(47)
    atomic(path, text)
sm._atomic_write_utf8 = stop_before_state
adapter.write_document("index", "interrupted", required_revision=sys.argv[2])
"""
        interrupted = subprocess.run([sys.executable, "-c", script, str(fixture), before["revision"]], cwd=ROOT)
        self.assertEqual(interrupted.returncode, 47)
        restored = skills_mirror.OfflineDocumentAdapter(fixture)
        self.assertEqual(restored.read_document("index"), before)
        self.assertEqual(restored.write_count, 2)
        restored.write_document("index", "D", required_revision=before["revision"])
        self.assertEqual(restored.read_document("index")["text"], "D")

    def test_published_evidence_matches_deterministic_synthetic_digests_and_is_owner_neutral(self):
        evidence_path = ROOT / "docs" / "SKILLS-MIRROR-UPDATE-EVIDENCE.md"
        self.assertTrue(evidence_path.is_file(), "Missing docs/SKILLS-MIRROR-UPDATE-EVIDENCE.md")
        evidence_text = evidence_path.read_text(encoding="utf-8")

        bundle_a, man_a, bundle_b, man_b = self._build_ab_bundles()
        meta_a, _ = skills_bundle.render_skills_mirror(bundle_a)
        meta_b, _ = skills_bundle.render_skills_mirror(bundle_b)

        for required_token in (
            REV_A,
            REV_B,
            man_a["bundleDigest"],
            man_b["bundleDigest"],
            meta_a["mirrorDigest"],
            meta_b["mirrorDigest"],
        ):
            self.assertIn(required_token, evidence_text)

        for forbidden_pattern in ("/Users/", "/home/", "C:\\Users\\"):
            self.assertNotIn(forbidden_pattern, evidence_text)


if __name__ == "__main__":
    unittest.main()
