from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from aiwa import aiworkspace
from aiwa import release_dist


def _wheel_record_digest(data: bytes) -> str:
    b64 = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"sha256={b64}"


def _write_synthetic_wheel(
    dest: Path,
    *,
    dist_info_override: str | None = None,
    corrupt_record: bool = False,
    non_ascii_size: bool = False,
    unrecorded_member: bool = False,
    traversal_member: bool = False,
    symlink_member: bool = False,
) -> None:
    stem_parts = dest.name[:-4].split("-")
    dist_name = stem_parts[0] if len(stem_parts) >= 2 else "aiwa"
    dist_ver = stem_parts[1] if len(stem_parts) >= 2 else "0.5.0"
    dist_info = dist_info_override or f"{dist_name}-{dist_ver}.dist-info"
    files: dict[str, bytes] = {
        "aiworkspace.py": f"VERSION = {dist_ver!r}\n".encode("utf-8"),
        f"{dist_info}/METADATA": f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: {dist_ver}\n".encode("utf-8"),
        f"{dist_info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist_info}/entry_points.txt": b"[console_scripts]\naiwa = aiworkspace:main\n",
    }
    record_path = f"{dist_info}/RECORD"
    record_lines: list[str] = []
    for rel, content in sorted(files.items()):
        digest = _wheel_record_digest(content if not corrupt_record else content + b"x")
        size_token = "\u0661" if (non_ascii_size and rel == "aiworkspace.py") else str(len(content))
        record_lines.append(f"{rel},{digest},{size_token}\n")
    record_lines.append(f"{record_path},,\n")
    files[record_path] = "".join(record_lines).encode("utf-8")
    if unrecorded_member:
        files["sneaky.py"] = b"x = 1\n"

    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in sorted(files.items()):
            info = zipfile.ZipInfo(rel)
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, content)
        if traversal_member:
            zf.writestr("../escape.py", b"bad\n")
        if symlink_member:
            sym_info = zipfile.ZipInfo("link.py")
            sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(sym_info, b"aiworkspace.py")


def _write_synthetic_sdist(
    dest: Path,
    *,
    traversal_member: bool = False,
    symlink_member: bool = False,
) -> None:
    with tarfile.open(dest, "w:gz") as tf:
        for rel, content in (
            ("aiwa-0.5.0/PKG-INFO", b"Metadata-Version: 2.1\nName: aiwa\nVersion: 0.5.0\n"),
            ("aiwa-0.5.0/aiworkspace.py", b"VERSION = '0.5.0'\n"),
        ):
            info = tarfile.TarInfo(rel)
            info.size = len(content)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(content))
        if traversal_member:
            bad = tarfile.TarInfo("../escape.txt")
            bad.size = 3
            tf.addfile(bad, io.BytesIO(b"bad"))
        if symlink_member:
            sym = tarfile.TarInfo("aiwa-0.5.0/sym")
            sym.type = tarfile.SYMTYPE
            sym.linkname = "PKG-INFO"
            tf.addfile(sym)


def _generate_ssh_keypair(key_path: Path, comment: str = "release@example.invalid") -> tuple[str, str]:
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key_path)],
        check=True,
        capture_output=True,
    )
    pub_parts = (key_path.parent / f"{key_path.name}.pub").read_text(encoding="utf-8").strip().split()
    return pub_parts[0], pub_parts[1]


class ReleaseDistributionTests(unittest.TestCase):
    def _run_cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "aiworkspace.py"), *args],
            capture_output=True,
            text=True,
            check=check,
        )

    @unittest.skipUnless(os.name == "posix", "POSIX directory lock")
    def test_producer_directory_lock_is_held_until_exit(self) -> None:
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp)
            fd = os.open(dist, os.O_RDONLY)
            try:
                with release_dist._release_producer_lock(dist):
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)

    @unittest.skipUnless(os.name == "posix", "signing requires inherited descriptors")
    def test_signed_write_restores_pair_after_readback_failure(self) -> None:
        for failing_name in (release_dist.MANIFEST_FILENAME, release_dist.SIGNATURE_FILENAME):
            with self.subTest(failing_name=failing_name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                dist = root / "dist"
                dist.mkdir()
                with zipfile.ZipFile(dist / "example.zip", "w") as archive:
                    archive.writestr("file.txt", "example")
                key = root / "key"
                key.write_bytes(b"-----BEGIN MOCK PRIVATE KEY-----")
                manifest = dist / release_dist.MANIFEST_FILENAME
                signature = dist / release_dist.SIGNATURE_FILENAME
                manifest.write_bytes(b"old manifest")
                signature.write_bytes(b"old signature")
                signature_bytes = b"-----BEGIN SSH SIGNATURE-----\nfixture\n-----END SSH SIGNATURE-----\n"
                def mock_ssh(args, **kwargs):
                    if "sign" in args:
                        descriptor = Path(args[args.index("-f") + 1])
                        self.assertNotEqual(descriptor, key)
                        self.assertTrue(os.path.samefile(descriptor, key))
                        self.assertEqual(kwargs["pass_fds"], (int(descriptor.name),))
                        Path(args[-1] + ".sig").write_bytes(signature_bytes)
                    return subprocess.CompletedProcess(args, 0)
                read = release_dist._read_regular_file_bytes
                original = (dist / failing_name).read_bytes()
                failed = False
                def mock_read(path, **kwargs):
                    nonlocal failed
                    result = read(path, **kwargs)
                    if path == dist / failing_name and result != original and not failed:
                        failed = True
                        raise OSError("simulated readback error")
                    return result
                with patch.object(release_dist, "_run_ssh_keygen", side_effect=mock_ssh), patch.object(
                    release_dist, "_read_regular_file_bytes", side_effect=mock_read
                ):
                    with self.assertRaisesRegex(OSError, "simulated readback error"):
                        release_dist.build_release_manifest(dist, signing_key=key, signer_identity="demo")
                self.assertTrue(failed)
                self.assertEqual(manifest.read_bytes(), b"old manifest")
                self.assertEqual(signature.read_bytes(), b"old signature")

    def test_signed_release_manifest_verify_and_idempotent_rerun(self) -> None:
        if shutil.which("ssh-keygen") is None:
            self.skipTest("ssh-keygen is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            keys = root / "keys"
            trust = root / "trust"
            for folder in (dist, keys, trust):
                folder.mkdir()

            wheel = dist / "aiwa-0.5.0-py3-none-any.whl"
            sdist = dist / "aiwa-0.5.0.tar.gz"
            _write_synthetic_wheel(wheel)
            _write_synthetic_sdist(sdist)

            key_file = keys / "release_ed25519"
            key_type, key_b64 = _generate_ssh_keypair(key_file)
            allowed = trust / "allowed_signers"
            identity = "release@example.invalid"
            allowed.write_text(
                f'# Pinned AIWA release signer\n{identity} namespaces="{release_dist.DEFAULT_NAMESPACE}" {key_type} {key_b64}\n',
                encoding="utf-8",
            )

            created = self._run_cli(
                "release-manifest",
                str(dist),
                "--signing-key",
                str(key_file),
                "--signer-identity",
                identity,
                "--allowed-signers",
                str(allowed),
                "--json",
            )
            data = json.loads(created.stdout)
            self.assertTrue(data["ok"])
            self.assertTrue(data["updated"])
            self.assertTrue(data["signed"])
            self.assertTrue(data["verifiedSignature"])
            self.assertEqual(data["signerIdentity"], identity)
            self.assertEqual(data["artifactCount"], 2)
            self.assertEqual([a["name"] for a in data["artifacts"]], ["aiwa-0.5.0-py3-none-any.whl", "aiwa-0.5.0.tar.gz"])
            self.assertNotIn(str(root), created.stdout)

            manifest_file = dist / "SHA256SUMS"
            sig_file = dist / "SHA256SUMS.ssig"
            self.assertTrue(manifest_file.is_file())
            self.assertTrue(sig_file.is_file())
            sig_bytes_first = sig_file.read_bytes()

            # Rerunning on unchanged artifacts with valid signature is idempotent
            rerun = self._run_cli(
                "release-manifest",
                str(dist),
                "--signing-key",
                str(key_file),
                "--signer-identity",
                identity,
                "--allowed-signers",
                str(allowed),
                "--json",
            )
            rerun_data = json.loads(rerun.stdout)
            self.assertFalse(rerun_data["updated"])
            self.assertEqual(sig_file.read_bytes(), sig_bytes_first)

            # Read-only verification succeeds and exposes no local filesystem paths
            verified = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                "--json",
            )
            vdata = json.loads(verified.stdout)
            self.assertTrue(vdata["ok"])
            self.assertTrue(vdata["verified"])
            self.assertEqual(vdata["manifestSha256"], data["manifestSha256"])
            self.assertNotIn(str(root), verified.stdout)

    def test_tampering_untrusted_signer_namespace_and_unlisted_artifact_rejected(self) -> None:
        if shutil.which("ssh-keygen") is None:
            self.skipTest("ssh-keygen is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            keys = root / "keys"
            trust = root / "trust"
            for folder in (dist, keys, trust):
                folder.mkdir()

            wheel = dist / "aiwa-0.5.0-py3-none-any.whl"
            sdist = dist / "aiwa-0.5.0.tar.gz"
            _write_synthetic_wheel(wheel)
            _write_synthetic_sdist(sdist)

            good_key = keys / "good_ed25519"
            rogue_key = keys / "rogue_ed25519"
            good_type, good_b64 = _generate_ssh_keypair(good_key, "release@example.invalid")
            _generate_ssh_keypair(rogue_key, "rogue@example.invalid")

            identity = "release@example.invalid"
            allowed = trust / "allowed_signers"
            allowed.write_text(f"{identity} {good_type} {good_b64}\n", encoding="utf-8")

            # Unsigned manifest alone must be rejected by release-verify
            self._run_cli("release-manifest", str(dist))
            unsigned_verify = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                check=False,
            )
            self.assertNotEqual(unsigned_verify.returncode, 0)
            self.assertIn("SHA256SUMS.ssig", unsigned_verify.stderr)

            # Sign properly
            self._run_cli(
                "release-manifest",
                str(dist),
                "--signing-key",
                str(good_key),
                "--signer-identity",
                identity,
                "--allowed-signers",
                str(allowed),
            )

            # Refuses to overwrite with an unsigned manifest while SHA256SUMS.ssig exists
            stale_guard = self._run_cli("release-manifest", str(dist), check=False)
            self.assertNotEqual(stale_guard.returncode, 0)
            self.assertIn("SHA256SUMS.ssig is present", stale_guard.stderr)

            # Wrong namespace rejected
            wrong_ns = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                "--namespace",
                "file",
                check=False,
            )
            self.assertNotEqual(wrong_ns.returncode, 0)
            self.assertIn("signature verification failed", wrong_ns.stderr)

            # Unlisted wheel dropped alongside signed wheel rejected
            rogue_wheel = dist / "aiwa-0.5.1-py3-none-any.whl"
            _write_synthetic_wheel(rogue_wheel)
            extra_fail = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                check=False,
            )
            self.assertNotEqual(extra_fail.returncode, 0)
            self.assertIn("Unlisted artifact(s)", extra_fail.stderr)
            rogue_wheel.unlink()

            # Tampered artifact bytes rejected
            orig_sdist = sdist.read_bytes()
            sdist.write_bytes(orig_sdist + b"\x00")
            sha_fail = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                check=False,
            )
            self.assertNotEqual(sha_fail.returncode, 0)
            self.assertIn("SHA-256 mismatch", sha_fail.stderr)

            # Updating SHA256SUMS without valid signature (or signed by rogue key) rejected
            rogue_sign = self._run_cli(
                "release-manifest",
                str(dist),
                "--signing-key",
                str(rogue_key),
                "--signer-identity",
                identity,
                "--allowed-signers",
                str(allowed),
                check=False,
            )
            self.assertNotEqual(rogue_sign.returncode, 0)
            sdist.write_bytes(orig_sdist)

            # Missing listed artifact rejected
            sdist.unlink()
            missing_fail = self._run_cli(
                "release-verify",
                str(dist),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                check=False,
            )
            self.assertNotEqual(missing_fail.returncode, 0)
            self.assertIn("Missing artifact(s)", missing_fail.stderr)

    def test_wildcards_overlap_symlinks_and_unexpected_files_rejected(self) -> None:
        if shutil.which("ssh-keygen") is None:
            self.skipTest("ssh-keygen is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            keys = root / "keys"
            trust = root / "trust"
            for folder in (dist, keys, trust):
                folder.mkdir()

            _write_synthetic_wheel(dist / "aiwa-0.5.0-py3-none-any.whl")
            key_file = keys / "id_ed25519"
            key_type, key_b64 = _generate_ssh_keypair(key_file)

            # Wildcard and cert-authority entries in allowed_signers rejected
            wildcard_allowed = trust / "wildcard_signers"
            wildcard_allowed.write_text(f"* {key_type} {key_b64}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Wildcard or negated principals"):
                release_dist.build_release_manifest(
                    dist,
                    signing_key=key_file,
                    signer_identity="release@example.invalid",
                    allowed_signers=wildcard_allowed,
                )

            ca_allowed = trust / "ca_signers"
            ca_allowed.write_text(f"release@example.invalid cert-authority {key_type} {key_b64}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "cert-authority"):
                release_dist.build_release_manifest(
                    dist,
                    signing_key=key_file,
                    signer_identity="release@example.invalid",
                    allowed_signers=ca_allowed,
                )

            cert_type_allowed = trust / "cert_type_signers"
            cert_type_allowed.write_text(
                f"release@example.invalid ssh-ed25519-cert-v01@openssh.com {key_b64}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "certificate key types are not permitted"):
                release_dist.build_release_manifest(
                    dist,
                    signing_key=key_file,
                    signer_identity="release@example.invalid",
                    allowed_signers=cert_type_allowed,
                )

            # Invalid signer identity (leading '-') rejected
            good_allowed = trust / "allowed_signers"
            good_allowed.write_text(
                f'release@example.invalid namespaces="{release_dist.DEFAULT_NAMESPACE}" {key_type} {key_b64} pinned release key\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "signer identity"):
                release_dist.validate_signer_identity("-oProxyCommand=bad")

            # Placing allowed_signers or signing key inside dist rejected with explicit overlap guidance
            inside_allowed = dist / "allowed_signers"
            inside_allowed.write_text(good_allowed.read_text(encoding="utf-8"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Keep --allowed-signers outside the distribution directory"):
                release_dist.verify_release_dist(
                    dist,
                    allowed_signers=inside_allowed,
                    signer_identity="release@example.invalid",
                )
            inside_allowed.unlink()

            inside_key = dist / "signing_key"
            inside_key.write_bytes(key_file.read_bytes())
            with self.assertRaisesRegex(ValueError, "Keep --signing-key outside the distribution directory"):
                release_dist.build_release_manifest(
                    dist,
                    signing_key=inside_key,
                    signer_identity="release@example.invalid",
                )
            inside_key.unlink()

            # Symlink inside dist rejected
            sym_target = root / "outside.whl"
            _write_synthetic_wheel(sym_target)
            sym_in_dist = dist / "linked-0.5.0-py3-none-any.whl"
            sym_in_dist.symlink_to(sym_target)
            with self.assertRaisesRegex(ValueError, "must not contain symlinks"):
                release_dist.build_release_manifest(dist)
            sym_in_dist.unlink()

            # Public key (.pub) rejected as --signing-key without touching ssh-agent
            pub_key = keys / "id_ed25519.pub"
            with self.assertRaisesRegex(ValueError, "public keys and ssh-agent fallback are not permitted"):
                release_dist.build_release_manifest(
                    dist,
                    signing_key=pub_key,
                    signer_identity="release@example.invalid",
                )

            # Symlinked dist_dir ancestor rejected
            dist_link = root / "dist-link"
            dist_link.symlink_to(dist)
            with self.assertRaisesRegex(ValueError, "symlink"):
                release_dist.build_release_manifest(dist_link)

    def test_corrupt_wheel_record_and_unsafe_archive_members_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            for label, writer in (
                ("corrupt_record", lambda p: _write_synthetic_wheel(p, corrupt_record=True)),
                ("non_ascii_size", lambda p: _write_synthetic_wheel(p, non_ascii_size=True)),
                ("mismatched_dist_info", lambda p: _write_synthetic_wheel(p, dist_info_override="aiwa-0.4.0.dist-info")),
                ("unrecorded_member", lambda p: _write_synthetic_wheel(p, unrecorded_member=True)),
                ("zip_traversal", lambda p: _write_synthetic_wheel(p, traversal_member=True)),
                ("zip_symlink", lambda p: _write_synthetic_wheel(p, symlink_member=True)),
            ):
                with self.subTest(case=label):
                    case_dir = root / label
                    case_dir.mkdir()
                    _write_synthetic_wheel(case_dir / "good-0.5.0-py3-none-any.whl")
                    writer(case_dir / "bad-0.5.0-py3-none-any.whl")
                    with self.assertRaises(ValueError):
                        release_dist.build_release_manifest(case_dir)

            for label, sdist_writer in (
                ("tar_traversal", lambda p: _write_synthetic_sdist(p, traversal_member=True)),
                ("tar_symlink", lambda p: _write_synthetic_sdist(p, symlink_member=True)),
            ):
                with self.subTest(case=label):
                    case_dir = root / label
                    case_dir.mkdir()
                    sdist_writer(case_dir / "bad-0.5.0.tar.gz")
                    with self.assertRaises(ValueError):
                        release_dist.build_release_manifest(case_dir)

    def test_missing_ssh_keygen_reports_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            dist.mkdir()
            _write_synthetic_wheel(dist / "aiwa-0.5.0-py3-none-any.whl")
            key = root / "fake_key"
            key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nplaceholder\n-----END OPENSSH PRIVATE KEY-----\n", encoding="utf-8")

            with patch.object(release_dist.subprocess, "run", side_effect=FileNotFoundError("ssh-keygen")):
                with self.assertRaisesRegex(ValueError, "OpenSSH ssh-keygen is required"):
                    release_dist.build_release_manifest(
                        dist,
                        signing_key=key,
                        signer_identity="release@example.invalid",
                    )

    def test_real_package_sdist_and_wheel_sign_and_verify_when_available(self) -> None:
        if shutil.which("ssh-keygen") is None:
            self.skipTest("ssh-keygen is not installed")
        probe = subprocess.run(
            [sys.executable, "-c", "import setuptools.build_meta"],
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            self.skipTest("setuptools.build_meta is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_copy = root / "src"
            src_copy.mkdir()
            for meta_file in ("pyproject.toml", "README.md", "LICENSE"):
                shutil.copy2(REPO_ROOT / meta_file, src_copy / meta_file)
            for mod_file in REPO_ROOT.glob("*.py"):
                shutil.copy2(mod_file, src_copy / mod_file.name)
            shutil.copytree(
                REPO_ROOT / "aiwa",
                src_copy / "aiwa",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            shutil.copytree(REPO_ROOT / "templates", src_copy / "templates")
            shutil.copytree(
                REPO_ROOT / "aiwa_eval",
                src_copy / "aiwa_eval",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

            dist_dir = root / "dist"
            dist_dir.mkdir()
            sdist_proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import setuptools.build_meta as bm, sys; print(bm.build_sdist(sys.argv[1]))",
                    str(dist_dir),
                ],
                cwd=src_copy,
                capture_output=True,
                text=True,
            )
            self.assertEqual(sdist_proc.returncode, 0, msg=sdist_proc.stderr)

            wheel_proc = subprocess.run(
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
            built_wheel = wheel_proc.returncode == 0
            if not built_wheel and "invalid command 'bdist_wheel'" not in wheel_proc.stderr:
                self.fail(f"Unexpected wheel build failure: {wheel_proc.stderr}")

            keys = root / "keys"
            trust = root / "trust"
            keys.mkdir()
            trust.mkdir()
            key_file = keys / "release_ed25519"
            key_type, key_b64 = _generate_ssh_keypair(key_file)
            identity = "release@example.invalid"
            allowed = trust / "allowed_signers"
            allowed.write_text(
                f'{identity} namespaces="{release_dist.DEFAULT_NAMESPACE}" {key_type} {key_b64}\n',
                encoding="utf-8",
            )

            manifest_res = self._run_cli(
                "release-manifest",
                str(dist_dir),
                "--signing-key",
                str(key_file),
                "--signer-identity",
                identity,
                "--allowed-signers",
                str(allowed),
                "--json",
            )
            mdata = json.loads(manifest_res.stdout)
            self.assertTrue(mdata["ok"])
            self.assertTrue(mdata["signed"])
            self.assertTrue(mdata["verifiedSignature"])
            self.assertEqual(mdata["artifactCount"], 2 if built_wheel else 1)

            verify_res = self._run_cli(
                "release-verify",
                str(dist_dir),
                "--allowed-signers",
                str(allowed),
                "--signer-identity",
                identity,
                "--json",
            )
            vdata = json.loads(verify_res.stdout)
            self.assertTrue(vdata["ok"])
            self.assertTrue(vdata["verified"])
            self.assertEqual(vdata["artifactCount"], mdata["artifactCount"])


if __name__ == "__main__":
    unittest.main()
